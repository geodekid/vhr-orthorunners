import csv
from dataclasses import dataclass
import itertools
import math
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view
from osgeo import gdal

from .engine import open_raster, open_source, publish
from .gcp import adjust_rpc

FIELDS = ("scene_a", "pixel_a", "line_a", "scene_b", "pixel_b", "line_b",
          "longitude_a", "latitude_a", "longitude_b", "latitude_b",
          "correlation", "preview_pixel_deg", "search_radius_px")
@dataclass(frozen=True)
class MatchSettings:
    radius: int = 24
    patch: int = 15
    correlation: float = 0.75
    minimum: int = 5
    target: int = 40
    ambiguity: float = 0.04
    preview_size: int = 1600

    def validate(self):
        if not (2 <= self.radius <= 96 and 7 <= self.patch <= 31 and self.patch % 2):
            raise ValueError("Radius 2–96 dan ukuran kernel ganjil 7–31 piksel.")
        if not (0.5 <= self.correlation <= 0.99 and 0 <= self.ambiguity <= 0.20):
            raise ValueError("Periksa ambang korelasi dan selisih kandidat.")
        if not (3 <= self.minimum <= self.target <= 150 and 600 <= self.preview_size <= 2400):
            raise ValueError("Periksa jumlah tie point dan ukuran pratinjau.")


class MatchingCancelled(Exception):
    pass


class RpcScene:
    def __init__(self, settings, preview=True):
        self.path, sidecar, dem_path, _, _, _, _, ellipsoid, gcp_path, *_ = settings
        dem = open_raster(dem_path, "DEM untuk tie point")
        srs = dem.GetSpatialRef()
        if dem.RasterCount != 1 or not srs or dem.GetGeoTransform(can_return_null=True) is None:
            raise ValueError(f"{Path(self.path).name}: DEM perlu satu band, CRS dan geotransform.")
        if not ellipsoid and not (srs.IsCompound() or srs.GetAxesCount() == 3):
            raise ValueError(f"{Path(self.path).name}: acuan tinggi DEM perlu dikonfirmasi.")
        self.source, model = open_source(self.path, sidecar)
        self.view = gdal.GetDriverByName("VRT").CreateCopy("", self.source)
        if self.view is None or self.view.SetMetadata(model, "RPC") != 0:
            raise ValueError(f"{Path(self.path).name}: RPC gagal dipasang.")
        self.controlled = False
        self.control_shift = (0.0, 0.0)
        if gcp_path:
            adjusted, metrics, _ = adjust_rpc(
                self.view, model, gcp_path, use_control=settings[11] if len(settings) > 11 else True,
            )
            self.controlled = metrics["ORTHO_GCP_COUNT"] != "0"
            self.control_shift = (float(metrics["ORTHO_GCP_SHIFT_SAMPLE_PX"]),
                                  float(metrics["ORTHO_GCP_SHIFT_LINE_PX"]))
            if self.view.SetMetadata(adjusted, "RPC") != 0:
                raise RuntimeError("RPC hasil koreksi GCP gagal dipasang.")
        self.options = [
            f"RPC_DEM={dem_path}",
            f"RPC_DEM_APPLY_VDATUM={'NO' if ellipsoid else 'YES'}",
        ]
        self.transform = gdal.Transformer(self.view, None, ["METHOD=RPC", *self.options])
        if self.transform is None:
            raise RuntimeError(f"Transformasi RPC gagal dibuka: {self.path}")
        self.preview = self.warp_preview() if preview else None

    def warp_preview(self):
        name = f"/vsimem/ortho_ties_{uuid4().hex}.vrt"
        vrt = None
        try:
            vrt = gdal.Warp(
                name, self.view, format="VRT", dstSRS="EPSG:4326",
                rpc=True, errorThreshold=0, transformerOptions=self.options,
            )
            if vrt is None:
                raise ValueError(f"Jejak citra RPC/DEM gagal dihitung: {self.path}")
            left, dx, _, top, _, dy = vrt.GetGeoTransform()
            right, bottom = left + dx * vrt.RasterXSize, top + dy * vrt.RasterYSize
            if not dx > 0 or not dy < 0 or not all(map(math.isfinite, (left, bottom, right, top, dx, dy))):
                raise ValueError(f"Grid RPC tidak valid: {self.path}")
            return left, bottom, right, top, max(dx, -dy)
        finally:
            vrt = None
            gdal.Unlink(name)

    def thumbnail(self, extent, width, height, progress):
        def callback(*_):
            return progress()
        data = gdal.Warp(
            "", self.view, format="MEM", dstSRS="EPSG:4326", outputBounds=extent,
            width=width, height=height, dstNodata=float("nan"), outputType=gdal.GDT_Float32,
            resampleAlg="bilinear", rpc=True, errorThreshold=0, transformerOptions=self.options,
            callback=callback,
        )
        if not progress():
            raise MatchingCancelled
        if data is None:
            raise RuntimeError(f"Pratinjau matching gagal dibuat: {self.path}")
        return data.GetRasterBand(1).ReadAsArray()

    def source_pixel(self, lon, lat):
        ok, position = self.transform.TransformPoint(True, lon, lat, 0)
        x, y = position[:2]
        if (ok and math.isfinite(x) and math.isfinite(y)
                and 0 <= x < self.source.RasterXSize and 0 <= y < self.source.RasterYSize):
            return x - 0.5, y - 0.5
        return None


def grid_intersection(first, second, max_size=1200):
    a, b = first.preview, second.preview
    left, bottom, right, top = max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])
    if right <= left or top <= bottom:
        return None
    step = max(a[4], b[4], (right - left) / max_size, (top - bottom) / max_size)
    width, height = int((right - left) / step), int((top - bottom) / step)
    return (left, top - height * step, left + width * step, top), step, width, height


def search_patch(reference, reference_x, reference_y, search, near_x, near_y, config, radius):
    p = config.patch // 2
    template = reference[reference_y-p:reference_y+p+1, reference_x-p:reference_x+p+1]
    if template.shape != (2*p+1, 2*p+1) or not np.isfinite(template).all():
        return None
    target = template.astype(np.float64).ravel()
    target -= target.mean()
    target_norm = np.linalg.norm(target)
    if target_norm <= 1e-8:
        return None
    height, width = search.shape
    left, right = max(p, near_x-radius), min(width-p-1, near_x+radius)
    top, bottom = max(p, near_y-radius), min(height-p-1, near_y+radius)
    if right < left or bottom < top:
        return None
    windows = sliding_window_view(search[top-p:bottom+p+1, left-p:right+p+1], (2*p+1, 2*p+1))
    scores = np.full(windows.shape[:2], -1.0)
    # Process strips so a large search radius does not allocate the entire stack.
    for start in range(0, scores.shape[0], 8):
        strip = windows[start:start+8]
        candidates = strip.reshape(-1, target.size).astype(np.float64)
        valid = np.isfinite(candidates).all(axis=1)
        candidates[~valid] = 0
        candidates -= candidates.mean(axis=1, keepdims=True)
        norms = np.sqrt(np.einsum("ij,ij->i", candidates, candidates))
        good = valid & (norms > 1e-8)
        result = scores[start:start+8].ravel()
        result[good] = np.einsum("ij,j->i", candidates[good], target) / (norms[good] * target_norm)
    y, x = np.unravel_index(scores.argmax(), scores.shape)
    score = float(scores[y, x])
    if score < config.correlation:
        return None
    scores[max(0,y-1):y+2, max(0,x-1):x+2] = -1.0
    if score - scores.max() < config.ambiguity:
        return None
    return int(left + x), int(top + y), score


def match_thumbnails(a, b, config, progress):
    height, width = a.shape
    p = config.patch // 2
    # The search clips at the image border. A large search radius must not
    # eliminate all candidates in a narrow overlap.
    margin = p + 1
    grid = min(25, max(4, math.ceil(math.sqrt(4 * config.target))))
    cols = max(2, min(grid, width // config.patch))
    rows = max(2, min(grid, height // config.patch))
    ys = np.unique(np.linspace(margin, height - margin - 1, rows, dtype=int))
    xs = np.unique(np.linspace(margin, width - margin - 1, cols, dtype=int))
    matches = []
    tried = 0
    forward_count = 0
    seen = set()
    for y in ys:
        for x in xs:
            if not progress():
                raise MatchingCancelled
            tried += 1
            forward = search_patch(a, x, y, b, x, y, config, config.radius)
            if forward is None:
                continue
            forward_count += 1
            bx, by, score = forward
            if (bx, by) in seen:
                continue
            reverse = search_patch(b, bx, by, a, bx, by, config, config.radius)
            if reverse and abs(reverse[0]-x) <= 1 and abs(reverse[1]-y) <= 1:
                matches.append((x, y, bx, by, min(score, reverse[2])))
                seen.add((bx, by))
    if not matches:
        return [], tried, forward_count, 0
    offsets = np.array([(bx-x, by-y) for x,y,bx,by,_ in matches])
    residual = np.linalg.norm(offsets - np.median(offsets, axis=0), axis=1)
    threshold = max(2.5, 3 * float(np.median(residual)))
    stable = [match for match, error in zip(matches, residual) if error <= threshold]
    return stable, tried, forward_count, len(matches)


def generate_tie_points(jobs, target, radius, progress):
    target = Path(target)
    if target.exists():
        raise ValueError("CSV tie point keluaran sudah ada.")
    if len(jobs) < 2 or len({job[0] for job in jobs}) != len(jobs):
        raise ValueError("Pilih minimal dua scene dengan file sumber yang berbeda.")
    config = radius if isinstance(radius, MatchSettings) else MatchSettings(radius=radius)
    config.validate()
    scenes = []
    for job in jobs:
        if not progress(0):
            raise MatchingCancelled
        scenes.append(RpcScene(job))
    pairs = list(itertools.combinations(scenes, 2))
    rows = []
    matched_pairs = 0
    skipped = []
    for index, (a, b) in enumerate(pairs):
        def active():
            return progress(index / len(pairs))

        if not active():
            raise MatchingCancelled
        pair = f"{Path(a.path).name} / {Path(b.path).name}"
        grid = grid_intersection(a, b, config.preview_size)
        if grid is None or min(grid[2:]) <= config.patch + 2:
            skipped.append(f"{pair}: overlap tidak cukup pada grid pencocokan")
            continue
        extent, step, width, height = grid
        a_image = a.thumbnail(extent, width, height, active)
        b_image = b.thumbnail(extent, width, height, active)
        matches, tried, forward_count, reciprocal = match_thumbnails(a_image, b_image, config, active)
        found = []
        for x,y,bx,by,score in matches:
            ag = (extent[0] + (x+0.5)*step, extent[3] - (y+0.5)*step)
            bg = (extent[0] + (bx+0.5)*step, extent[3] - (by+0.5)*step)
            ap, bp = a.source_pixel(*ag), b.source_pixel(*bg)
            if ap is not None and bp is not None:
                found.append((a.path, *ap, b.path, *bp, *ag, *bg, score, step, config.radius))
        if len(found) >= config.minimum:
            # Keep coverage by sampling the accepted grid order if over target.
            chosen = np.linspace(0, len(found)-1, min(len(found), config.target), dtype=int)
            rows.extend(found[index] for index in chosen)
            matched_pairs += 1
        else:
            skipped.append(
                f"{pair}: overlap {width}×{height} px; kandidat {tried}, korelasi {forward_count}, "
                f"bolak-balik {reciprocal}, lolos {len(found)} / minimum {config.minimum}"
            )
    if not rows:
        raise ValueError("Tidak ada tie point yang lolos. " + " | ".join(skipped[:5]))
    with TemporaryDirectory(prefix="qgis_ties_", dir=target.parent) as folder:
        staged = Path(folder) / "tie_points.csv"
        with staged.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.writer(stream)
            writer.writerow(FIELDS)
            writer.writerows(rows)
        if not progress(1):
            raise MatchingCancelled
        publish(staged, target)
    return len(rows), matched_pairs, skipped
