import math
import os
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from osgeo import gdal, ogr, osr
from .i18n import tr

from .gcp import adjust_rpc

SCALARS = (
    "LINE_OFF", "SAMP_OFF", "LAT_OFF", "LONG_OFF", "HEIGHT_OFF",
    "LINE_SCALE", "SAMP_SCALE", "LAT_SCALE", "LONG_SCALE", "HEIGHT_SCALE",
)
COEFFICIENTS = ("LINE_NUM_COEFF", "LINE_DEN_COEFF", "SAMP_NUM_COEFF", "SAMP_DEN_COEFF")
NUMBER = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[EeDd][+-]?\d+)?"


def normalize_key(key):
    key = re.sub(r"([a-z])([A-Z])", r"\1_\2", key).upper()
    key = re.sub(r"(?<=[A-Z])(?=OFFSET)", "_", key)
    return re.sub(r"_COEF(?=_|$)", "_COEFF", key.replace("_OFFSET", "_OFF"))


def validate_rpc(metadata):
    rpc = {}
    for key in SCALARS + COEFFICIENTS:
        count = 20 if key in COEFFICIENTS else 1
        values = metadata.get(key, "").split()
        if len(values) != count:
            raise ValueError(f"RPC perlu {count} nilai untuk {key}.")
        numbers = [float(value.replace("D", "E").replace("d", "e")) for value in values]
        if not all(math.isfinite(number) for number in numbers):
            raise ValueError(f"Nilai RPC {key} harus berupa angka berhingga.")
        if key.endswith("_SCALE") and numbers[0] <= 0:
            raise ValueError(f"Skala RPC {key} harus positif.")
        if key.endswith("_DEN_COEFF") and not any(numbers):
            raise ValueError(f"Penyebut RPC {key} tidak boleh seluruhnya nol.")
        rpc[key] = " ".join(map(str, numbers))
    return rpc


def read_sidecar(path):
    data = Path(path).read_text(encoding="utf-8-sig")
    entries = {}
    for key, raw in re.findall(
        r"^\s*([a-zA-Z][\w]*)\s*[:=]\s*(\([^)]*\)|[^\r\n;]*)", data, re.M
    ):
        normalized = normalize_key(key)
        if normalized in entries:
            raise ValueError(f"RPC memuat field ganda: {normalized}.")
        entries[normalized] = " ".join(re.findall(NUMBER, raw))
    for key in COEFFICIENTS:
        if key not in entries:
            entries[key] = " ".join(entries.get(f"{key}_{i}", "") for i in range(1, 21))
    return validate_rpc(entries)


def open_raster(path, label):
    # Suppress GDAL stderr while retaining a diagnostic for QGIS.
    gdal.ErrorReset()
    gdal.PushErrorHandler("CPLQuietErrorHandler")
    try:
        raster = gdal.OpenEx(path, gdal.OF_RASTER | gdal.OF_READONLY)
    finally:
        gdal.PopErrorHandler()
    if raster is None:
        raise ValueError(f"{label} gagal dibuka. {gdal.GetLastErrorMsg()}")
    return raster


def open_source(path, sidecar):
    source = open_raster(path, "Citra atau DIMAP")
    if source.GetSubDatasets() and source.RasterCount == 0:
        raise ValueError("Paket berisi beberapa komponen. Pilih DIM_*.XML untuk PAN atau MS yang diinginkan.")
    if not source.RasterCount:
        raise ValueError("Input tidak memiliki band raster.")
    if sidecar:
        return source, read_sidecar(sidecar)
    try:
        rpc = validate_rpc(source.GetMetadata("RPC"))
    except ValueError as error:
        raise ValueError(
            f"{error} Untuk Pléiades pilih DIM_*.XML. Untuk raster lain pilih RPB atau RPC TXT yang sesuai."
        ) from error
    return source, rpc


def stage_cutline(folder, wkt):
    geometry = ogr.CreateGeometryFromWkt(wkt)
    if (geometry is None or geometry.GetGeometryName() not in ("POLYGON", "MULTIPOLYGON")
            or geometry.IsEmpty() or not geometry.IsValid() or geometry.GetArea() <= 0):
        raise ValueError("Poligon area ortho tidak valid.")
    path = str(Path(folder) / "ortho_clip.gpkg")
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(4326)
    dataset = ogr.GetDriverByName("GPKG").CreateDataSource(path)
    if dataset is None:
        raise RuntimeError("Tidak dapat menyiapkan poligon area ortho.")
    layer = dataset.CreateLayer("clip", srs, geometry.GetGeometryType())
    feature = ogr.Feature(layer.GetLayerDefn())
    feature.SetGeometry(geometry)
    if layer.CreateFeature(feature) != 0:
        raise RuntimeError("Tidak dapat menyimpan poligon area ortho.")
    feature = layer = dataset = None
    return {"cutlineDSName": path, "cutlineLayer": "clip", "cropToCutline": True}


def orthorectify(settings, progress):
    image, sidecar, dem_path, target_crs, resolution, resample, output, ellipsoid, gcp_path, *report_settings = settings
    projection = osr.SpatialReference()
    if (not target_crs or projection.SetFromUserInput(target_crs) != 0 or not projection.IsProjected()
            or not math.isclose(projection.GetLinearUnits(), 1.0, rel_tol=0, abs_tol=1e-10)):
        raise ValueError(tr("Pilih CRS keluaran terproyeksi dengan satuan meter, misalnya zona UTM area citra."))
    report_unit = report_settings[0] if report_settings and gcp_path else None
    shift = report_settings[1] if len(report_settings) > 1 else (0.0, 0.0)
    use_control = report_settings[2] if len(report_settings) > 2 else True
    zero_nodata = report_settings[3] if len(report_settings) > 3 else False
    clip = report_settings[4] if len(report_settings) > 4 else ""
    output = Path(output)
    if output.exists():
        raise ValueError("File keluaran sudah ada. Pilih nama baru.")
    report_path = output.with_name(output.stem + "_residual.txt")
    if report_unit and report_path.exists():
        raise ValueError("Laporan residual sudah ada. Pilih nama keluaran baru.")
    dem = open_raster(dem_path, "DEM")
    if dem.RasterCount != 1 or not dem.GetSpatialRef() or dem.GetGeoTransform(can_return_null=True) is None:
        raise ValueError("DEM harus memiliki satu band, geotransform dan CRS.")
    vertical_crs = bool(dem.GetSpatialRef().IsCompound() or dem.GetSpatialRef().GetAxesCount() == 3)
    dem = None
    if not ellipsoid and not vertical_crs:
        raise ValueError(
            "DEM belum memiliki CRS vertikal eksplisit. Gunakan DEM dengan CRS vertikal "
            "dan grid geoid yang sesuai, atau centang opsi elipsoid jika tinggi DEM memang elipsoid."
        )
    source, rpc = open_source(image, sidecar)
    with TemporaryDirectory(prefix="qgis_ortho_", dir=output.parent) as folder:
        temporary_output = Path(folder) / "ortho.tif"
        vrt = gdal.GetDriverByName("VRT").CreateCopy("", source)
        if vrt is None or vrt.SetMetadata(rpc, "RPC") != 0:
            raise RuntimeError("Gagal memasang RPC pada raster virtual.")
        quality = {"ORTHO_MODE": "RPC_DEM"}
        report = None
        try:
            if gcp_path:
                adjusted, metrics, report = adjust_rpc(vrt, rpc, gcp_path, report_unit, shift, use_control)
                if vrt.SetMetadata(adjusted, "RPC") != 0:
                    raise RuntimeError("Gagal memasang RPC hasil koreksi GCP.")
                if metrics["ORTHO_GCP_COUNT"] != "0":
                    mode = "RPC_DEM_GCP_SHIFT"
                else:
                    mode = "RPC_DEM_ICP" if metrics["ORTHO_ICP_COUNT"] != "0" else "RPC_DEM"
                quality.update(metrics, ORTHO_MODE=mode)
            elif any(shift):
                adjusted = {**rpc, "SAMP_OFF": str(float(rpc["SAMP_OFF"]) + shift[0]),
                            "LINE_OFF": str(float(rpc["LINE_OFF"]) + shift[1])}
                if vrt.SetMetadata(adjusted, "RPC") != 0:
                    raise RuntimeError("Gagal memasang translasi RPC blok.")
            if any(shift):
                quality.update(ORTHO_MODE="RPC_DEM_BLOCK_SHIFT",
                               ORTHO_BLOCK_SAMPLE_PX=str(shift[0]), ORTHO_BLOCK_LINE_PX=str(shift[1]))
            creation = ["TILED=YES", "COMPRESS=DEFLATE", "BIGTIFF=IF_SAFER"]
            options = gdal.WarpOptions(
                format="VRT" if clip else "GTiff", dstSRS=target_crs, rpc=True, errorThreshold=0,
                  xRes=resolution, yRes=resolution, resampleAlg=resample,
                srcNodata=0 if zero_nodata else None,
                dstNodata=0 if zero_nodata else None,
                transformerOptions=[
                    f"RPC_DEM={dem_path}",
                    f"RPC_DEM_APPLY_VDATUM={'NO' if ellipsoid else 'YES'}",
                ],
                creationOptions=None if clip else creation,
                dstAlpha=bool(clip),
                warpOptions=["NUM_THREADS=2"],
                copyMetadata=False,
                callback=progress,
                **(stage_cutline(folder, clip) if clip else {}),
            )
            if clip:
                cropped = gdal.Warp(str(Path(folder) / "clipped.vrt"), vrt, options=options)
                if cropped is None:
                    raise RuntimeError(f"GDAL gagal menerapkan area ortho. {gdal.GetLastErrorMsg()}")
                # Store coverage in the GeoTIFF mask while retaining one data band for PAN.
                previous = gdal.GetThreadLocalConfigOption("GDAL_TIFF_INTERNAL_MASK")
                gdal.SetThreadLocalConfigOption("GDAL_TIFF_INTERNAL_MASK", "YES")
                try:
                    alpha = cropped.RasterCount
                    source_has_alpha = source.GetRasterBand(source.RasterCount).GetColorInterpretation() == gdal.GCI_AlphaBand
                    bands = list(range(1, alpha + (1 if source_has_alpha else 0)))
                    result = gdal.Translate(
                        str(temporary_output), cropped, format="GTiff", creationOptions=creation,
                        bandList=bands, maskBand=alpha, callback=progress,
                    )
                finally:
                    gdal.SetThreadLocalConfigOption("GDAL_TIFF_INTERNAL_MASK", previous)
                    cropped = None
            else:
                result = gdal.Warp(str(temporary_output), vrt, options=options)
            if result is None:
                raise RuntimeError(f"GDAL gagal melakukan ortorektifikasi. {gdal.GetLastErrorMsg()}")
            try:
                result.SetMetadata({}, "RPC")
                result.SetMetadata(quality)
                result.FlushCache()
                if hasattr(result, "Close") and result.Close() not in (0, None):
                    raise RuntimeError("GDAL gagal menutup GeoTIFF keluaran.")
            finally:
                result = None
        finally:
            vrt = None
            source = None
        if not progress(1.0, "", None):
            return False
        staged_report = Path(folder) / "residual.txt"
        if report is not None:
            staged_report.write_text(
                f"Citra: {image}\nGeoTIFF: {output}\nDEM: {dem_path}\n\n" + report,
                encoding="utf-8",
            )
            publish(staged_report, report_path)
        try:
            publish(temporary_output, output)
        except OSError:
            if report is not None:
                report_path.unlink()
            raise
    return True


def publish(source, destination):
    # Keep existing outputs untouched, including concurrent runs.
    if os.name == "nt":
        source.rename(destination)
    else:
        os.link(source, destination)
