
from .i18n import localize_buttons, tr
import math
from pathlib import Path
from uuid import uuid4
from tempfile import TemporaryDirectory
from html import escape

import numpy as np
from osgeo import gdal, osr
from qgis.core import QgsProject
from qgis.gui import QgsProjectionSelectionWidget
from qgis.PyQt.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLabel, QMessageBox,
)

from .engine import open_raster, open_source, orthorectify, publish, validate_rpc


def rpc_ms_grid(pan, ms, pan_model, nominal, ms_model=None):
    """Estimate a north-up MS grid in PAN pixel coordinates, if RPC supports it."""
    try:
        ms_model = ms_model or validate_rpc(ms.GetMetadata("RPC"))
        ms_view = gdal.GetDriverByName("VRT").CreateCopy("", ms)
        if ms_view is None or ms_view.SetMetadata(ms_model, "RPC") != 0:
            return None
        pan_view = gdal.GetDriverByName("VRT").CreateCopy("", pan)
        if pan_view is None or pan_view.SetMetadata(pan_model, "RPC") != 0:
            return None
        options = ["METHOD=RPC", "RPC_PIXEL_ERROR_THRESHOLD=0.01"]
        pan_rpc = gdal.Transformer(pan_view, None, options)
        ms_rpc = gdal.Transformer(ms_view, None, options)
        if pan_rpc is None or ms_rpc is None:
            return None
        height = float(pan_model["HEIGHT_OFF"])
        samples = []
        for u in (0.15, 0.5, 0.85):
            for v in (0.15, 0.5, 0.85):
                col, row = u * pan.RasterXSize, v * pan.RasterYSize
                ok, (lon, lat, _) = pan_rpc.TransformPoint(False, col, row, height)
                if not ok:
                    return None
                ok, (mx, my, _) = ms_rpc.TransformPoint(True, lon, lat, height)
                if not ok or not all(math.isfinite(value) for value in (mx, my)):
                    return None
                samples.append((col, row, mx, my))

        def fit(source, target):
            n = len(samples)
            mean_source = math.fsum(point[source] for point in samples) / n
            mean_target = math.fsum(point[target] for point in samples) / n
            variance = math.fsum((point[source] - mean_source)**2 for point in samples)
            if variance <= 0:
                return None
            scale = math.fsum(
                (point[source] - mean_source) * (point[target] - mean_target) for point in samples
            ) / variance
            offset = mean_target - scale * mean_source
            error = max(abs(point[target] - offset - scale * point[source]) for point in samples)
            if error > max(0.5, nominal * 0.20) or abs(scale - nominal) > 0.03 * nominal:
                return None
            return offset, scale

        x, y = fit(2, 0), fit(3, 1)
        if x is None or y is None:
            return None
        x0, sx = x
        y0, sy = y
        edges = (abs(x0), abs(y0), abs(x0 + sx * ms.RasterXSize - pan.RasterXSize),
                 abs(y0 + sy * ms.RasterYSize - pan.RasterYSize))
        if max(edges) > 4 * nominal:
            return None
        return x0, sx, 0, -y0, 0, -sy
    except (ValueError, RuntimeError):
        return None


def sensor_grids(pan, ms, model, ms_model=None):
    pw, ph = pan.RasterXSize, pan.RasterYSize
    mw, mh = ms.RasterXSize, ms.RasterYSize
    dimensions = f"PAN {pw}×{ph}; MS {mw}×{mh}"
    if pw <= mw or ph <= mh:
        raise ValueError(f"PAN harus beresolusi lebih tinggi pada kedua sumbu. {dimensions}.")
    pan_grid = (0, 1, 0, 0, 0, -1)
    if pw * mh == ph * mw:
        return pan_grid, (0, pw / mw, 0, 0, 0, -ph / mh), "DIMENSI_PROPORSIONAL"
    ratios = (pw / mw, ph / mh)
    nominal = round(math.fsum(ratios) / 2)
    if nominal < 2:
        nominal = math.fsum(ratios) / 2
    if max(abs(ratio - nominal) for ratio in ratios) > 0.05 * nominal:
        nominal = math.fsum(ratios) / 2
    if abs(ratios[0] - ratios[1]) <= 0.08 * nominal:
        estimated = rpc_ms_grid(pan, ms, model, nominal, ms_model)
        if estimated is not None:
            return pan_grid, estimated, "REGISTRASI_RPC_PAN_MS"

    common_scale = round(nominal, 10)
    # Prefer a single nominal scale. Partial border pixels do not change the interior grid.
    if (max(abs(pw - common_scale * mw), abs(ph - common_scale * mh)) <= 2 * common_scale
            and common_scale > 1.0):
        return pan_grid, (0, common_scale, 0, 0, 0, -common_scale), "SKALA_TUNGGAL_ORIGIN_KIRI_ATAS"
    raise ValueError(
        f"Grid PAN dan MS tidak cocok untuk fusi mentah. {dimensions}; rasio kolom "
        f"{ratios[0]:.6f}, rasio baris {ratios[1]:.6f}. Pilih komponen DIM PAN dan MS "
        "dari produk yang sama atau gunakan alur ortho PAN/MS lalu fusi."
    )


def register_rpc_on_pan(pan, ms, pan_model, ms_model, destination):
    """Model MS-to-PAN at a single reference height, keeping the PAN grid unchanged."""
    def scene_transform(dataset, model):
        model = model or validate_rpc(dataset.GetMetadata("RPC"))
        view = gdal.GetDriverByName("VRT").CreateCopy("", dataset)
        if view is None or view.SetMetadata(model, "RPC") != 0:
            raise RuntimeError("Gagal memasang RPC untuk registrasi tanpa DEM.")
        transform = gdal.Transformer(view, None, ["METHOD=RPC", "RPC_PIXEL_ERROR_THRESHOLD=0.01"])
        if transform is None:
            raise RuntimeError("Gagal menyiapkan transformasi RPC untuk registrasi tanpa DEM.")
        return view, transform

    pan_view, pan_rpc = scene_transform(pan, pan_model)
    ms_view, ms_rpc = scene_transform(ms, ms_model)
    rows = 7
    height = float(pan_model["HEIGHT_OFF"])
    controls = []
    projected = []
    for iy in range(rows):
        sy = 0.5 + (ms.RasterYSize - 1) * iy / (rows - 1)
        for ix in range(rows):
            sx = 0.5 + (ms.RasterXSize - 1) * ix / (rows - 1)
            valid, (lon, lat, _) = ms_rpc.TransformPoint(False, sx, sy, height)
            if not valid:
                raise ValueError("RPC MS gagal memproyeksikan sampel registrasi.")
            valid, (x, y, _) = pan_rpc.TransformPoint(True, lon, lat, height)
            if not valid or not (math.isfinite(x) and math.isfinite(y)):
                raise ValueError("RPC PAN gagal memproyeksikan sampel registrasi.")
            projected.append((x,y))
            controls.append(gdal.GCP(x, -y, 0, sx, sy))
    xs, ys = zip(*projected)
    pw, ph = pan.RasterXSize, pan.RasterYSize
    cover_x = min(pw, max(xs)) - max(0, min(xs))
    cover_y = min(ph, max(ys)) - max(0, min(ys))
    if cover_x < .25*pw or cover_y < .25*ph:
        raise ValueError("RPC PAN/MS menunjukkan overlap terlalu kecil untuk registrasi fusi mentah.")
    # A coded local grid is needed only inside GDAL. The final GeoTIFF carries PAN RPC.
    reference = osr.SpatialReference()
    reference.ImportFromEPSG(3857)
    wkt = reference.ExportToWkt()
    control_path = destination.with_name("ms_rpc_controls.vrt")
    source = gdal.GetDriverByName("VRT").CreateCopy(str(control_path), ms)
    if source is None or source.SetGCPs(controls, wkt) != 0:
        raise RuntimeError("Gagal membuat grid kontrol RPC antarkomponen.")
    source.SetMetadata({}, "RPC")
    source.FlushCache()
    source = None
    aligned = gdal.Warp(
        str(destination), str(control_path), format="VRT", tps=True, dstSRS=wkt,
        outputBounds=(0, -ph, pw, 0), width=pw, height=ph, resampleAlg="cubic",
        errorThreshold=0,
    )
    if aligned is None:
        raise RuntimeError(f"Registrasi MS tanpa DEM gagal. {gdal.GetLastErrorMsg()}")
    aligned.SetProjection("")
    aligned.FlushCache()
    aligned = None
    return height


def native_grid(path, raster, geotransform):
    view = gdal.GetDriverByName("VRT").CreateCopy(str(path), raster)
    if view is None:
        raise RuntimeError("Gagal menyiapkan grid PAN/MS.")
    if view.GetGCPCount():
        view.SetGCPs([], "")
    view.SetMetadata({}, "GEOLOCATION")
    view.SetMetadata({}, "RPC")
    view.SetProjection("")
    if view.SetGeoTransform(geotransform) != 0:
        raise RuntimeError("Grid sementara PAN/MS gagal dipasang.")
    view.FlushCache()


def make_vrt(pan_path, ms_path, bands, native):
    # The VRT structure is fixed. File paths are escaped as XML text nodes.
    pan = escape(str(pan_path))
    ms = escape(str(ms_path))
    extent = "NoneWithoutWarning" if native else "Intersection"
    spectral = "".join(
        f'<SpectralBand dstBand="{index}">'
        f'<SourceFilename relativeToVRT="0">{ms}</SourceFilename>'
        f"<SourceBand>{index}</SourceBand></SpectralBand>"
        for index in range(1, bands + 1)
    )
    return (
        '<VRTDataset subClass="VRTPansharpenedDataset"><PansharpeningOptions>'
        "<Algorithm>WeightedBrovey</Algorithm><NumThreads>2</NumThreads>"
        "<Resampling>Cubic</Resampling>"
        f"<SpatialExtentAdjustment>{extent}</SpatialExtentAdjustment>"
        f'<PanchroBand><SourceFilename relativeToVRT="0">{pan}</SourceFilename>'
        "<SourceBand>1</SourceBand></PanchroBand>"
        f"{spectral}</PansharpeningOptions></VRTDataset>"
    )


def validate_ortho(pan, ms):
    a, b = pan.GetSpatialRef(), ms.GetSpatialRef()
    if not a or not b or not a.IsSame(b):
        raise ValueError("PAN dan MS ortho harus menggunakan CRS yang sama.")
    pan_gt = pan.GetGeoTransform(can_return_null=True)
    ms_gt = ms.GetGeoTransform(can_return_null=True)
    for gt in (pan_gt, ms_gt):
        if gt is None or gt[2] or gt[4] or gt[1] <= 0 or gt[5] >= 0:
            raise ValueError("PAN dan MS ortho memerlukan grid north-up.")
    if pan_gt[1] >= ms_gt[1] or abs(pan_gt[5]) >= abs(ms_gt[5]):
        raise ValueError("Gunakan PAN yang memiliki piksel lebih kecil dari MS.")
    for axis, scale, size in ((0, 1, "RasterXSize"), (3, 5, "RasterYSize")):
        a0, a1 = sorted((pan_gt[axis], pan_gt[axis] + pan_gt[scale] * getattr(pan, size)))
        b0, b1 = sorted((ms_gt[axis], ms_gt[axis] + ms_gt[scale] * getattr(ms, size)))
        if min(a1, b1) - max(a0, b0) < abs(pan_gt[scale]):
            raise ValueError("Cakupan PAN dan MS tidak memiliki area tumpang tindih yang cukup.")


def normalize_pan(pan_path, ms_path, target, progress):
    pan = open_raster(str(pan_path), "PAN untuk normalisasi")
    ms = open_raster(str(ms_path), "MS untuk normalisasi")
    datasets = (pan, ms)

    def extent_of(ds):
        x, dx, _, y, _, dy = ds.GetGeoTransform()
        return x, y + ds.RasterYSize * dy, x + ds.RasterXSize * dx, y

    a, b = map(extent_of, datasets)
    area = (max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3]))
    if area[0] >= area[2] or area[1] >= area[3]:
        return pan_path, 1.0

    # Read small windows at geographically corresponding points. A single average
    # over the full scene can scan the entire nested MS warp for each band.
    gt_pan, gt_ms = pan.GetGeoTransform(), ms.GetGeoTransform()
    rx = 6 * max(gt_pan[1], gt_ms[1])
    ry = 6 * max(-gt_pan[5], -gt_ms[5])
    rx = min(rx, (area[2] - area[0]) / 8)
    ry = min(ry, (area[3] - area[1]) / 8)
    xs = np.linspace(area[0] + rx, area[2] - rx, 6)
    ys = np.linspace(area[1] + ry, area[3] - ry, 6)

    def sample(ds, x, y):
        ox, dx, _, oy, _, dy = ds.GetGeoTransform()
        i = max(0, math.floor((x - rx - ox) / dx))
        j = max(0, math.floor((y + ry - oy) / dy))
        r = min(ds.RasterXSize, math.ceil((x + rx - ox) / dx))
        b = min(ds.RasterYSize, math.ceil((y - ry - oy) / dy))
        data = ds.ReadAsArray(i, j, r-i, b-j, buf_xsize=4, buf_ysize=4,
                              buf_type=gdal.GDT_Float32, resample_alg=gdal.GRIORA_Average)
        if data is None:
            raise RuntimeError("Gagal membaca sampel radiometrik PAN/MS.")
        bands = data[None, :, :] if data.ndim == 2 else data
        for index, band in enumerate(bands, 1):
            nodata = ds.GetRasterBand(index).GetNoDataValue()
            if nodata is not None:
                band[band == nodata] = np.nan
        return np.mean(bands, axis=0).ravel()

    intensities, spectra = [], []
    for y in ys:
        for x in xs:
            if not progress(0.15 + 0.20 * len(intensities) / (len(xs)*len(ys)), "", None):
                return None, None
            intensities.append(sample(pan, x, y))
            spectra.append(sample(ms, x, y))
    intensity, spectral = np.concatenate(intensities), np.concatenate(spectra)
    valid = np.isfinite(intensity) & np.isfinite(spectral) & (intensity > 0) & (spectral > 0)
    if valid.sum() < 64:
        return pan_path, 1.0
    gain = float(np.median(spectral[valid] / intensity[valid]))
    if not math.isfinite(gain) or gain <= 0:
        return pan_path, 1.0
    normalized = gdal.Translate(
        str(target), str(pan_path), format="VRT", outputType=gdal.GDT_Float32,
        scaleParams=[[0, 1, 0, gain]],
    )
    if normalized is None:
        raise RuntimeError("Gagal menormalisasi intensitas PAN.")
    normalized.FlushCache()
    normalized = None
    return target, gain


def pansharpen(settings, progress):
    import os

    pan_file, ms_file, rpc_file, raw, output_file, *extras = settings
    normalize = extras[0] if extras else False
    ms_rpc_file = extras[1] if len(extras) > 1 else ""
    output = Path(output_file)
    if output.exists():
        raise ValueError("GeoTIFF keluaran sudah ada.")
    if not progress(0.02, tr('Membuka PAN dan MS'), None):
        return False
    if raw:
        pan, model = open_source(pan_file, rpc_file)
    else:
        pan = open_raster(pan_file, "PAN")
        model = None
    ms, ms_model = open_source(ms_file, ms_rpc_file) if raw and ms_rpc_file else (
        open_raster(ms_file, "Multispektral"), None
    )
    if pan.RasterCount != 1 or ms.RasterCount < 2:
        raise ValueError("Pilih PAN satu band dan citra multispektral yang memiliki sedikitnya dua band.")
    if raw:
        try:
            pan_grid, ms_grid, alignment = sensor_grids(pan, ms, model, ms_model)
        except ValueError as grid_error:
            if pan.RasterXSize <= ms.RasterXSize or pan.RasterYSize <= ms.RasterYSize:
                raise
            try:
                ms_model = ms_model or validate_rpc(ms.GetMetadata("RPC"))
            except ValueError as rpc_error:
                raise ValueError(f"{grid_error} RPC MS diperlukan untuk menyelaraskan grid berbeda tanpa DEM.") from rpc_error
            pan_grid = (0, 1, 0, 0, 0, -1)
            alignment = "RPC_TPS_TINGGI_TETAP"
    else:
        validate_ortho(pan, ms)

    with TemporaryDirectory(prefix="qgis_fusi_", dir=output.parent) as temporary:
        folder = Path(temporary)
        if not progress(0.08, tr('Menyiapkan registrasi PAN/MS'), None):
            return False
        if raw:
            pan_file, ms_file = folder / "pan.vrt", folder / "ms.vrt"
            native_grid(pan_file, pan, pan_grid)
            if alignment == "RPC_TPS_TINGGI_TETAP":
                ms_file = folder / "ms_rpc_aligned.vrt"
                reference_height = register_rpc_on_pan(pan, ms, model, ms_model, ms_file)
            else:
                native_grid(ms_file, ms, ms_grid)
            if alignment not in ("DIMENSI_PROPORSIONAL", "RPC_TPS_TINGGI_TETAP"):
                # Pad or clip MS to the PAN grid without changing the registration.
                # GDAL's pansharpen RasterIO may request a window outside shorter inputs.
                aligned_path = folder / "ms_on_pan.vrt"
                aligned = gdal.Warp(
                    str(aligned_path), str(ms_file), format="VRT",
                    outputBounds=(0, -pan.RasterYSize, pan.RasterXSize, 0),
                    width=pan.RasterXSize, height=pan.RasterYSize,
                    resampleAlg="cubic", transformerOptions=["SRC_METHOD=GEOTRANSFORM"],
                )
                if aligned is None:
                    raise RuntimeError(f"Gagal menyelaraskan cakupan MS: {gdal.GetLastErrorMsg()}")
                aligned.FlushCache()
                aligned = None
                ms_file = aligned_path
        if not progress(0.15, tr('Membaca sampel kecerahan PAN/MS') if normalize else tr('Menyiapkan Weighted Brovey'), None):
            return False
        gain = 1.0
        if normalize:
            pan_file, gain = normalize_pan(pan_file, ms_file, folder / "pan_normalized.vrt", progress)
            if pan_file is None:
                return False
        if not progress(0.35, tr('Menulis GeoTIFF fusi'), None):
            return False

        def write_progress(fraction, message, data):
            return progress(0.35 + 0.61 * fraction, "", data)
        vrt = gdal.Open(make_vrt(pan_file, ms_file, ms.RasterCount, raw))
        if vrt is None:
            raise RuntimeError(f"GDAL gagal membuat fusi. {gdal.GetLastErrorMsg()}")
        prepared = folder / "result.tif"
        result = None
        try:
            if raw:
                vrt.SetProjection("")
                vrt.SetGeoTransform((0, 1, 0, 0, 0, 1))
            result = gdal.GetDriverByName("GTiff").CreateCopy(
                str(prepared), vrt, options=["TILED=YES", "COMPRESS=DEFLATE", "BIGTIFF=IF_SAFER"],
                callback=write_progress,
            )
            if result is None:
                raise RuntimeError(f"GDAL gagal menyimpan fusi. {gdal.GetLastErrorMsg()}")
            if model and result.SetMetadata(model, "RPC") != 0:
                raise RuntimeError("RPC PAN gagal disalin ke fusi.")
            if raw:
                result.SetMetadataItem("PANSHARP_NATIVE_ALIGNMENT", alignment)
                if alignment == "RPC_TPS_TINGGI_TETAP":
                    result.SetMetadataItem("PANSHARP_RPC_REFERENCE_HEIGHT_M", str(reference_height))
            result.SetMetadataItem("PANSHARP_PAN_GAIN", f"{gain:.8f}")
            result.FlushCache()
            if hasattr(result, "Close") and result.Close() not in (0, None):
                raise RuntimeError("GeoTIFF gagal ditutup.")
        finally:
            result = vrt = None
        if raw:
            check = open_raster(str(prepared), "GeoTIFF fusi")
            if (not check.GetMetadata("RPC") or check.GetSpatialRef()
                    or (check.RasterXSize, check.RasterYSize) != (pan.RasterXSize, pan.RasterYSize)):
                check = None
                raise RuntimeError("Hasil fusi gagal mempertahankan geometri asli dan RPC PAN.")
            check = None
        if not progress(1.0, "", None):
            return False
        if os.name == "nt":
            prepared.rename(output)
        else:
            os.link(prepared, output)
    return True


def preview_path(raw_path):
    raw = Path(raw_path)
    return raw.with_name(raw.stem + "_preview_rpc.vrt")


def create_rpc_preview(raw, target):
    source = open_raster(str(raw), tr('Fusi dengan RPC'))
    model = validate_rpc(source.GetMetadata("RPC"))
    staged = target.with_name(f".rpc_preview_{uuid4().hex}.vrt")
    try:
        view = gdal.Warp(
            str(staged), source, format="VRT", rpc=True, dstSRS="EPSG:4326",
            transformerOptions=[f"RPC_HEIGHT={model['HEIGHT_OFF']}"],
            errorThreshold=0, resampleAlg="bilinear", copyMetadata=False,
        )
        if view is None:
            raise RuntimeError(f"GDAL gagal memproyeksikan pratinjau RPC. {gdal.GetLastErrorMsg()}")
        view.SetMetadata({}, "RPC")
        view.SetMetadataItem("RPC_PREVIEW_HEIGHT_M", model["HEIGHT_OFF"])
        view.FlushCache()
        view = source = None
        publish(staged, target)
    finally:
        staged.unlink(missing_ok=True)


def pansharpen_with_preview(settings, progress):
    raw = Path(settings[4])
    target = preview_path(raw)
    if target.exists():
        raise ValueError("Pratinjau RPC sudah ada. Pilih nama keluaran fusi baru.")
    def fusion_progress(fraction, message, data):
        return progress(0.93 * fraction, message, data)

    if not pansharpen(settings, fusion_progress):
        return False
    if not progress(0.95, tr('Membuat pratinjau peta RPC; GeoTIFF sudah tersimpan'), None):
        return False
    try:
        create_rpc_preview(raw, target)
        progress(1.0, tr('Pratinjau RPC tersimpan'), None)
    except Exception as error:
        raise RuntimeError(f"GeoTIFF fusi tersimpan di {raw}, tetapi pratinjau RPC gagal: {error}") from error
    return True


def ortho_then_fuse(settings, progress):
    pan, ms, pan_rpc, _, output, normalize, ms_rpc, dem, crs, ellipsoid = settings
    with TemporaryDirectory(prefix="qgis_ortho_fusi_", dir=Path(output).parent) as folder:
        outputs = []
        for index, (source, rpc) in enumerate(((pan, pan_rpc), (ms, ms_rpc))):
            dst = str(Path(folder) / f"component_{index}.tif")

            def stage(fraction, message, data):
                return progress((index + fraction) / 3, message, data)

            if not orthorectify((source, rpc, dem, crs, None, "bilinear", dst, ellipsoid, ""), stage):
                return False
            outputs.append(dst)

        def stage(fraction, message, data):
            return progress((2 + fraction) / 3, message, data)

        return pansharpen((*outputs, "", False, output, normalize), stage)


class PanDialog(QDialog):
    def __init__(self, parent, file_row):
        super().__init__(parent)
        self.setWindowTitle(tr('Pansharpen PAN dan multispektral'))
        self.setMinimumWidth(630)
        self.file_row = file_row.__get__(self, type(self))
        form = QFormLayout(self)
        self.mode = QComboBox()
        self.mode.addItem(tr('Ortho PAN dan MS mentah → fusi (RPC + DEM)'), "auto")
        self.mode.addItem(tr('PAN dan MS sudah diortho'), "ortho")
        self.mode.addItem(tr('Fusi tanpa DEM (grid PAN untuk ortho berikutnya)'), "raw")
        form.addRow("Mode", self.mode)
        raster_filter = "Citra (*.tif *.tiff *.jp2 *.ntf *.xml *.dim);;Semua file (*)"
        self.pan = self.file_row(form, "PAN", raster_filter)
        self.ms = self.file_row(form, "Multispektral", raster_filter)
        self.rpc = self.file_row(form, "RPC PAN (opsional)", "RPC (*.rpb *.txt);;Semua file (*)")
        self.ms_rpc = self.file_row(form, "RPC MS (opsional)", "RPC (*.rpb *.txt);;Semua file (*)")
        self.dem = self.file_row(form, tr('DEM hasil mosaik / tile'), raster_filter)
        self.ellipsoid = QCheckBox(tr('Tinggi DEM terhadap elipsoid WGS 84'))
        form.addRow(self.ellipsoid)
        self.crs = QgsProjectionSelectionWidget(self)
        self.crs.setCrs(QgsProject.instance().crs())
        form.addRow("CRS GeoTIFF ortho", self.crs)
        self.normalize = QCheckBox(tr('Seimbangkan kecerahan PAN terhadap intensitas MS'))
        self.normalize.setChecked(True)
        form.addRow(self.normalize)
        text = QLabel(tr('Weighted Brovey dengan bobot sama untuk band MS.'))
        text.setWordWrap(True)
        form.addRow(text)
        self.alignment = QCheckBox(tr('Saya telah memastikan PAN/MS berasal dari scene yang sama.'))
        self.alignment.setToolTip(tr('Untuk grid berbeda, sediakan RPC keduanya. Registrasi memakai tinggi tetap sebelum ortho.'))
        form.addRow(self.alignment)
        self.output = self.file_row(form, tr('GeoTIFF keluaran'), "GeoTIFF (*.tif *.tiff)", True)
        controls = localize_buttons(QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel))
        controls.button(QDialogButtonBox.StandardButton.Ok).setText(tr('Jalankan'))
        controls.accepted.connect(self.check_inputs)
        controls.rejected.connect(self.reject)
        form.addRow(controls)
        self.mode.currentIndexChanged.connect(self.change_mode)
        self.change_mode()

    def change_mode(self):
        mode = self.mode.currentData()
        self.rpc.parentWidget().setEnabled(mode != "ortho")
        self.ms_rpc.parentWidget().setEnabled(mode != "ortho")
        self.alignment.setEnabled(mode == "raw")
        self.dem.parentWidget().setEnabled(mode == "auto")
        self.ellipsoid.setEnabled(mode == "auto")
        self.crs.setEnabled(mode == "auto")

    def check_inputs(self):
        pan, ms, rpc, output = (field.text().strip() for field in (self.pan, self.ms, self.rpc, self.output))
        mode = self.mode.currentData()
        native = mode == "raw"
        rpc = rpc if mode != "ortho" else ""
        ms_rpc = self.ms_rpc.text().strip() if mode != "ortho" else ""
        dem = self.dem.text().strip()
        crs = self.crs.crs()
        if not Path(pan).is_file() or not Path(ms).is_file() or any(
            rpc_path and not Path(rpc_path).is_file() for rpc_path in (rpc, ms_rpc)
        ):
            message = tr('Pilih raster PAN, MS dan RPC PAN yang tersedia jika diperlukan.')
        elif native and not self.alignment.isChecked():
            message = "Pastikan pasangan mentah memang berasal dari scene yang sama."
        elif mode == "auto" and (not Path(dem).is_file() or not crs.isValid()):
            message = tr('Pilih DEM dan CRS GeoTIFF yang valid.')
        elif not output:
            message = tr('Tentukan nama GeoTIFF keluaran.')
        else:
            path = Path(output).resolve()
            if not path.suffix:
                path = path.with_suffix(".tif")
            if path.suffix.lower() not in (".tif", ".tiff") or path.exists() or not path.parent.is_dir():
                message = "Pilih nama GeoTIFF baru pada folder yang tersedia."
            else:
                self.settings = (
                    str(Path(pan).resolve()), str(Path(ms).resolve()), str(Path(rpc).resolve()) if rpc else "",
                    native, str(path), self.normalize.isChecked(),
                    str(Path(ms_rpc).resolve()) if ms_rpc else "",
                )
                self.auto = mode == "auto"
                if self.auto:
                    self.settings += (str(Path(dem).resolve()), crs.toWkt(), self.ellipsoid.isChecked())
                self.accept()
                return
        QMessageBox.warning(self, tr('Periksa input'), message)
