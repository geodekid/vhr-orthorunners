"""Build editable polygon cutlines and render a project image mosaic."""

import math
from itertools import combinations
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from osgeo import gdal, ogr

from .engine import open_raster, publish
from .feather import band_order, compose


def polygon(points):
    ring = ogr.Geometry(ogr.wkbLinearRing)
    for x, y in points:
        ring.AddPoint_2D(x, y)
    ring.CloseRings()
    result = ogr.Geometry(ogr.wkbPolygon)
    result.AddGeometry(ring)
    return result


def valid_footprint(raster):
    band = raster.GetRasterBand(1)
    if raster.GetRasterBand(raster.RasterCount).GetColorInterpretation() == gdal.GCI_AlphaBand:
        band = raster.GetRasterBand(raster.RasterCount)
    else:
        band = band.GetMaskBand()
    factor = min(1, 1200 / max(raster.RasterXSize, raster.RasterYSize))
    width, height = max(1, round(raster.RasterXSize * factor)), max(1, round(raster.RasterYSize * factor))
    values = band.ReadAsArray(buf_xsize=width, buf_ysize=height)
    mask = gdal.GetDriverByName("MEM").Create("", width, height, 1, gdal.GDT_Byte)
    x, dx, _, y, _, dy = raster.GetGeoTransform()
    mask.SetGeoTransform((x, dx * raster.RasterXSize / width, 0,
                          y, 0, dy * raster.RasterYSize / height))
    mask_band = mask.GetRasterBand(1)
    mask_band.WriteArray((values > 0).astype("uint8"))
    data = ogr.GetDriverByName("Memory").CreateDataSource("")
    layer = data.CreateLayer("footprint", geom_type=ogr.wkbPolygon)
    if gdal.Polygonize(mask_band, mask_band, layer, -1, []) != 0:
        raise RuntimeError("Jejak piksel valid gagal dibentuk.")
    regions = ogr.Geometry(ogr.wkbMultiPolygon)
    for feature in layer:
        regions.AddGeometry(feature.GetGeometryRef())
    shape = regions.UnionCascaded()
    if shape is None or shape.IsEmpty():
        raise ValueError("Citra tidak memiliki piksel valid.")
    return shape


def inspect(sources, check_bands=True):
    if len(set(sources)) < 2 or len(set(sources)) != len(sources):
        raise ValueError("Mosaik memerlukan sekurangnya dua produk berbeda.")
    rasters = [open_raster(path, "Produk ortho") for path in sources]
    reference = rasters[0].GetSpatialRef()
    if reference is None or not reference.IsProjected():
        raise ValueError("Gunakan produk ortho dalam CRS proyeksi yang sama.")
    bands = None
    for path, dataset in zip(sources, rasters):
        crs, gt = dataset.GetSpatialRef(), dataset.GetGeoTransform(can_return_null=True)
        if crs is None or not crs.IsSame(reference) or not gt or gt[1] <= 0 or gt[5] >= 0 or gt[2] or gt[4]:
            raise ValueError(f"Grid/CRS produk mosaik tidak sesuai: {Path(path).name}")
        signature = tuple(dataset.GetRasterBand(i).DataType for i in range(1, dataset.RasterCount + 1)
                          if dataset.GetRasterBand(i).GetColorInterpretation() != gdal.GCI_AlphaBand)
        if check_bands and bands is not None and signature != bands:
            raise ValueError("Semua produk mosaik harus memiliki jumlah dan tipe band yang sama.")
        bands = signature
    return rasters, reference


def sample_overlap(raster, reference, bounds, width, height, progress):
    preview = gdal.Warp(
        "", raster, format="MEM", dstSRS=reference.ExportToWkt(), outputBounds=bounds,
        width=width, height=height, resampleAlg="bilinear", outputType=gdal.GDT_Float32,
        dstNodata=float("nan"), dstAlpha=True, callback=progress,
    )
    if preview is None:
        return None
    values = preview.ReadAsArray()
    valid = (values[-1] > 0) & np.isfinite(values[:-1]).all(axis=0)
    return values[:-1], valid


def difference_seam(rasters, reference, footprints, centers, progress):
    """Return a low-difference seam partition over a two-scene overlap."""
    overlap = footprints[0].Intersection(footprints[1])
    if overlap is None or overlap.IsEmpty():
        return None
    left, right, bottom, top = overlap.GetEnvelope()
    if right <= left or top <= bottom:
        return None
    pixel = max(max(ds.GetGeoTransform()[1], -ds.GetGeoTransform()[5]) for ds in rasters)
    step = max(pixel, (right - left) / 640, (top - bottom) / 640)
    width, height = max(1, round((right - left) / step)), max(1, round((top - bottom) / step))
    if min(width, height) < 8:
        return None
    previews = []
    for raster in rasters:
        preview = sample_overlap(raster, reference, (left, bottom, right, top),
                                 width, height, lambda *_: progress(0.55, "", None))
        if preview is None:
            return None
        values, valid = preview
        previews.append((values[:3], valid))
    (first, a_valid), (second, b_valid) = previews
    valid = a_valid & b_valid
    if valid.sum() < 64:
        return None
    difference = first - second
    bias = np.median(difference[:, valid], axis=1)
    cost = np.mean(np.abs(difference - bias[:, None, None]), axis=0)
    cost /= max(1, float(np.median(cost[valid])))
    vertical = abs(centers[0][0] - centers[1][0]) >= abs(centers[0][1] - centers[1][1])
    if not vertical:
        cost = cost.T
        valid = valid.T
    rows, columns = cost.shape
    central = np.abs(np.arange(columns) - (columns - 1) / 2) / columns
    cost = np.where(valid, cost + central, np.inf)
    lines = np.flatnonzero(valid.any(axis=1))
    start, stop = int(lines[0]), int(lines[-1])
    if stop - start < 5:
        return None
    parents = np.zeros((rows, columns), dtype=np.int16)
    accumulated = cost[start].copy()
    positions = np.arange(columns)
    offsets = np.array([-2, -1, 0, 1, 2])
    candidates = positions[None, :] + offsets[:, None]
    legal = (candidates >= 0) & (candidates < columns)
    for row in range(start + 1, stop + 1):
        if row % 24 == 0 and not progress(0.65, "", None):
            return None
        previous = accumulated[np.clip(candidates, 0, columns - 1)]
        options = np.where(legal, previous + 0.12 * np.abs(offsets[:, None]), np.inf)
        best = np.argmin(options, axis=0)
        parents[row] = candidates[best, positions]
        accumulated = cost[row] + options[best, positions]
    column = int(np.argmin(accumulated))
    if not np.isfinite(accumulated[column]):
        return None
    path = []
    for row in range(stop, start - 1, -1):
        across, along = (column + 0.5) / columns, (row + 0.5) / rows
        fx, fy = (across, along) if vertical else (along, across)
        path.append((left + fx * (right - left), top - fy * (top - bottom)))
        if row > start:
            column = int(parents[row, column])
    if vertical:
        leading = 0 if centers[0][0] <= centers[1][0] else 1
        boundary = polygon([(left, bottom), (path[0][0], bottom), *path,
                            (path[-1][0], top), (left, top)])
    else:
        leading = 0 if centers[0][1] >= centers[1][1] else 1
        boundary = polygon([(right, top), (right, path[0][1]), *path,
                            (left, path[-1][1]), (left, top)])
    retained = overlap.Intersection(boundary)
    trailing = overlap.Difference(retained)
    if retained.IsEmpty() or trailing.IsEmpty():
        return None
    removals = (trailing, retained) if leading == 0 else (retained, trailing)
    return [shape.Difference(removal) for shape, removal in zip(footprints, removals)]


def create_cutlines(sources, destination, progress, content_aware=False):
    rasters, reference = inspect(sources)
    footprints = []
    for index, raster in enumerate(rasters):
        if not progress(index / (2 * len(rasters)), "", None):
            return False
        footprints.append(valid_footprint(raster))
    centers = [geometry.Centroid().GetPoint_2D() for geometry in footprints]
    optimized = None
    if content_aware and len(rasters) == 2:
        optimized = difference_seam(rasters, reference, footprints, centers, progress)
    envelopes = [geometry.GetEnvelope() for geometry in footprints]
    span = 4 * max(max(e[1] for e in envelopes) - min(e[0] for e in envelopes),
                   max(e[3] for e in envelopes) - min(e[2] for e in envelopes))
    with TemporaryDirectory(prefix="vhr_cutline_", dir=Path(destination).parent) as directory:
        staged = Path(directory) / "cutlines.gpkg"
        data = ogr.GetDriverByName("GPKG").CreateDataSource(str(staged))
        layer = data.CreateLayer("cutlines", srs=reference, geom_type=ogr.wkbMultiPolygon)
        layer.CreateField(ogr.FieldDefn("source", ogr.OFTString))
        layer.CreateField(ogr.FieldDefn("method", ogr.OFTString))
        inputs = data.CreateLayer("cutline_inputs", geom_type=ogr.wkbNone)
        inputs.CreateField(ogr.FieldDefn("source", ogr.OFTString))
        for source in sources:
            feature = ogr.Feature(inputs.GetLayerDefn())
            feature.SetField("source", source)
            if inputs.CreateFeature(feature) != 0:
                raise RuntimeError("Daftar produk mosaik gagal disimpan.")
        feature = None
        inputs = None
        for i, (source, footprint) in enumerate(zip(sources, footprints)):
            if not progress(0.7 + 0.3 * i / len(sources), "", None):
                return False
            shape = optimized[i] if optimized is not None else footprint.Clone()
            for j, other in enumerate(footprints if optimized is None else []):
                if i == j or not shape.Intersects(other):
                    continue
                ax, ay = centers[i]
                bx, by = centers[j]
                distance = math.hypot(bx - ax, by - ay)
                if distance == 0:
                    if i > j:
                        shape = shape.Difference(other)
                    continue
                mx, my = (ax + bx) / 2, (ay + by) / 2
                ux, uy = (bx - ax) / distance, (by - ay) / distance
                p = (mx - span * uy, my + span * ux)
                q = (mx + span * uy, my - span * ux)
                half = polygon([p, q, (q[0] + span * ux, q[1] + span * uy),
                                (p[0] + span * ux, p[1] + span * uy)])
                overlap = other.Intersection(half)
                if overlap and not overlap.IsEmpty():
                    shape = shape.Difference(overlap)
            if shape is None:
                raise RuntimeError(f"Garis potong gagal dibentuk untuk {Path(source).name}.")
            if not shape.IsEmpty():
                feature = ogr.Feature(layer.GetLayerDefn())
                feature.SetField("source", str(source))
                feature.SetField("method", "minimum_difference" if optimized is not None else "nearest_center")
                feature.SetGeometry(ogr.ForceToMultiPolygon(shape))
                if layer.CreateFeature(feature) != 0:
                    raise RuntimeError("Gagal menyimpan poligon cutline.")
                feature = None
        layer = None
        data = None
        if not progress(1, "", None):
            return False
        publish(staged, Path(destination))
    return True


def overlap_corrections(rasters, reference, progress, preferred_anchor=0, midpoint=False):
    """Estimate per-band contrast and brightness from coincident overlap samples."""
    def extent(raster):
        x, dx, _, y, _, dy = raster.GetGeoTransform()
        return x, y + dy * raster.RasterYSize, x + dx * raster.RasterXSize, y

    extents = [extent(raster) for raster in rasters]
    bands = rasters[0].RasterCount
    if rasters[0].GetRasterBand(bands).GetColorInterpretation() == gdal.GCI_AlphaBand:
        bands -= 1
    records = [[] for _ in range(bands)]
    pairs = list(combinations(range(len(rasters)), 2))
    for pair, (a, b) in enumerate(pairs):
        def callback(*_):
            return progress(0.2 * pair / len(pairs), "", None)

        if not callback():
            return None
        left_a, bottom_a, right_a, top_a = extents[a]
        left_b, bottom_b, right_b, top_b = extents[b]
        left, bottom = max(left_a, left_b), max(bottom_a, bottom_b)
        right, top = min(right_a, right_b), min(top_a, top_b)
        if left >= right or bottom >= top:
            continue
        step = max((right - left) / 320, (top - bottom) / 320,
                   rasters[a].GetGeoTransform()[1], rasters[b].GetGeoTransform()[1])
        width, height = max(1, round((right - left) / step)), max(1, round((top - bottom) / step))
        if width * height < 64:
            continue
        bounds = left, bottom, right, top
        previews = [sample_overlap(rasters[i], reference, bounds, width, height, callback) for i in (a, b)]
        if any(preview is None for preview in previews):
            if not callback():
                return None
            raise RuntimeError("Sampel overlap untuk penyeimbangan warna gagal dibaca.")
        (values_a, valid_a), (values_b, valid_b) = previews
        for band, observations in enumerate(records):
            va, vb = values_a[band], values_b[band]
            mask = valid_a & valid_b & np.isfinite(va) & np.isfinite(vb)
            if mask.sum() < 64:
                continue
            low_a, center_a, high_a = np.percentile(va[mask], (15, 50, 85))
            low_b, center_b, high_b = np.percentile(vb[mask], (15, 50, 85))
            spread_a, spread_b = high_a - low_a, high_b - low_b
            ratio = math.log(spread_a / spread_b) if min(spread_a, spread_b) > 1e-6 else 0.0
            observations.append((a, b, ratio, center_a, center_b))

    gains = np.ones((len(rasters), bands))
    offsets = np.zeros_like(gains)
    if not any(records):
        raise ValueError("Penyeimbangan warna memerlukan piksel valid yang bertampalan.")
    for band, observations in enumerate(records):
        neighbors = [set() for _ in rasters]
        for a, b, *_ in observations:
            neighbors[a].add(b)
            neighbors[b].add(a)
        unseen = set(range(len(rasters)))
        while unseen:
            anchor = preferred_anchor if preferred_anchor in unseen else min(unseen)
            group = {anchor}
            frontier = [anchor]
            while frontier:
                pending = neighbors[frontier.pop()] - group
                group.update(pending)
                frontier.extend(pending)
            unseen.difference_update(group)
            if len(group) == 1:
                continue
            variables = {scene: i for i, scene in enumerate(sorted(group - {anchor}))}
            equations = [record for record in observations if record[0] in group]
            matrix = np.zeros((len(equations), len(variables)))
            for row, (a, b, *_) in enumerate(equations):
                if a != anchor:
                    matrix[row, variables[a]] = -1
                if b != anchor:
                    matrix[row, variables[b]] = 1
            solution = np.linalg.lstsq(matrix, [record[2] for record in equations], rcond=None)[0]
            indices = sorted(group)
            for scene, index in variables.items():
                gains[scene, band] = math.exp(float(np.clip(solution[index], -math.log(16), math.log(16))))
            differences = [gains[a, band] * median_a - gains[b, band] * median_b
                           for a, b, _, median_a, median_b in equations]
            solution = np.linalg.lstsq(matrix, differences, rcond=None)[0]
            for scene, index in variables.items():
                offsets[scene, band] = solution[index]
            if midpoint:
                inverse_gains = 1 / gains[indices, band]
                mean_gain = np.mean(inverse_gains)
                mean_offset = -np.mean(offsets[indices, band] * inverse_gains)
                gains[indices, band] *= mean_gain
                offsets[indices, band] = offsets[indices, band] * mean_gain + mean_offset
    return gains, offsets


def render_mosaic(sources, cutlines, destination, blend, preview, progress, balance=False,
                  order="", preview_sources=None, edited=None, preview_extent=None, preview_orders=None,
                  overviews=False):
    rasters, reference = inspect(sources)
    dataset = ogr.Open(cutlines)
    layer = dataset.GetLayerByName("cutlines") if dataset else None
    if layer is None or layer.GetFeatureCount() < 1:
        raise ValueError("GeoPackage belum memiliki layer cutlines yang dapat dibaca.")
    inputs = dataset.GetLayerByName("cutline_inputs")
    if inputs is not None and {feature.GetField("source") for feature in inputs} != set(sources):
        raise ValueError("Pilihan scene telah berubah. Buat cutline untuk pilihan scene saat ini.")
    inputs = None
    assigned = {}
    rows = ((feature.GetField("source"), feature.GetGeometryRef().ExportToWkt())
            for feature in layer if feature.GetGeometryRef() is not None) if edited is None else edited
    for source, wkt in rows:
        if source not in sources:
            raise ValueError("Cutline berasal dari kumpulan produk lain.")
        geom = ogr.CreateGeometryFromWkt(wkt)
        if geom is None or not geom.IsValid():
            raise ValueError("Periksa geometri poligon cutline.")
        assigned[source] = assigned[source].Union(geom) if source in assigned else geom
    layer = dataset = None
    geometry = [assigned.get(path) for path in sources]
    xres = min(r.GetGeoTransform()[1] for r in rasters)
    yres = min(-r.GetGeoTransform()[5] for r in rasters)
    if preview_sources:
        rasters, preview_crs = inspect(preview_sources, check_bands=not preview_orders)
        if not preview_crs.IsSame(reference):
            raise ValueError("CRS ortho MS dan produk mosaik harus sama.")
        if preview_orders:
            rasters = [preview_band_view(raster, indices) for raster, indices in zip(rasters, preview_orders)]
            signatures = [tuple(raster.GetRasterBand(i).DataType for i in range(1, raster.RasterCount + 1)
                                if raster.GetRasterBand(i).GetColorInterpretation() != gdal.GCI_AlphaBand)
                          for raster in rasters]
            if any(signature != signatures[0] for signature in signatures[1:]):
                raise ValueError("Susunan dan jumlah band preview belum seragam.")
        sources = preview_sources
        blend *= xres / min(r.GetGeoTransform()[1] for r in rasters)
        xres = min(r.GetGeoTransform()[1] for r in rasters)
        yres = min(-r.GetGeoTransform()[5] for r in rasters)
    bounds = None
    if preview:
        left = min(r.GetGeoTransform()[0] for r in rasters)
        right = max(r.GetGeoTransform()[0] + r.GetGeoTransform()[1] * r.RasterXSize for r in rasters)
        top = max(r.GetGeoTransform()[3] for r in rasters)
        bottom = min(r.GetGeoTransform()[3] + r.GetGeoTransform()[5] * r.RasterYSize for r in rasters)
        if preview_extent:
            x0, y0, x1, y1 = preview_extent
            overlap = max(left, x0), max(bottom, y0), min(right, x1), min(top, y1)
            if overlap[0] < overlap[2] and overlap[1] < overlap[3]:
                left, bottom, right, top = bounds = overlap
        width, height = right - left, top - bottom
        maximum = 850 if preview_sources else 1600
        scale = max(1, width / xres / maximum, height / yres / maximum)
        xres *= scale
        yres *= scale
        blend = blend / scale
    strength, anchor = balance if isinstance(balance, tuple) else (float(balance), 0)
    gains = offsets = None
    if strength:
        correction = overlap_corrections(rasters, reference, progress, anchor or 0, anchor is None)
        if correction is None:
            return False
        gains, offsets = correction
        gains = 1 + strength * (gains - 1)
        offsets *= strength
    with TemporaryDirectory(prefix="vhr_mosaik_", dir=Path(destination).parent) as directory:
        staged = []
        for index, (source, raster) in enumerate(zip(sources, rasters)):
            input_path = raster if preview_orders else source
            if gains is not None and (not np.allclose(gains[index], 1)
                                      or not np.allclose(offsets[index], 0)):
                corrected = str(Path(directory) / f"gain_{index}.vrt")
                scales = [[0, 1, float(offset), float(gain + offset)]
                          for gain, offset in zip(gains[index], offsets[index])]
                scales.extend([[0, 1, 0, 1]] * (raster.RasterCount - len(scales)))
                vrt = gdal.Translate("" if preview_orders else corrected, raster, format="VRT", scaleParams=scales)
                if vrt is None:
                    raise RuntimeError(f"Penyeimbangan warna gagal untuk {Path(source).name}.")
                input_path = vrt if preview_orders else corrected
                vrt = None
            staged.append(input_path)
        output = Path(directory) / "mosaic.tif"
        build_pyramid = overviews and not preview
        render_fraction = 0.7 if build_pyramid else 0.8
        if not compose(staged, geometry, output, reference, xres, yres, blend, order,
                       lambda fraction, message, data: progress(0.2 + render_fraction * fraction, message, data), bounds):
            return False
        if build_pyramid and not build_mosaic_overviews(output, progress):
            return False
        publish(output, Path(destination))
    return True


def build_mosaic_overviews(path, progress):
    """Build internal GeoTIFF overview levels before publishing."""
    raster = gdal.Open(str(path), gdal.GA_Update)
    if raster is None:
        raise RuntimeError("GeoTIFF mosaik gagal dibuka untuk membuat piramida.")
    longest = max(raster.RasterXSize, raster.RasterYSize)
    levels = []
    level = 2
    while longest > 256 * (level // 2):
        levels.append(level)
        level *= 2
    if levels:
        def callback(fraction, message, data):
            return progress(0.9 + 0.1 * fraction, message, data)

        if not callback(0, "", None):
            return False
        try:
            error = raster.BuildOverviews("AVERAGE", levels, callback=callback)
        except RuntimeError:
            if not callback(1, "", None):
                return False
            raise
        if not callback(1, "", None):
            return False
        if error != gdal.CE_None:
            raise RuntimeError("Gagal membangun piramida GeoTIFF mosaik.")
    raster = None
    return progress(1, "", None)


def preview_band_view(raster, order):
    if not order:
        return raster
    data, alpha = [], []
    for index in range(1, raster.RasterCount + 1):
        group = alpha if raster.GetRasterBand(index).GetColorInterpretation() == gdal.GCI_AlphaBand else data
        group.append(index)
    bands = [data[index - 1] for index in band_order(order, len(data))]
    view = gdal.Translate("", raster, format="VRT", bandList=bands + alpha)
    if view is None:
        raise ValueError("Gagal menyusun band preview MS.")
    if len(bands) == 3:
        for index, color in enumerate((gdal.GCI_RedBand, gdal.GCI_GreenBand, gdal.GCI_BlueBand), 1):
            view.GetRasterBand(index).SetColorInterpretation(color)
    return view
