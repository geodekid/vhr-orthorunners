import csv
import math

from osgeo import gdal
from qgis.core import (
    QgsCoordinateReferenceSystem, QgsCoordinateTransformContext, QgsDistanceArea, QgsPointXY,
)

FIELDS = ("pixel", "line", "longitude", "latitude", "height_m")


def adjust_rpc(dataset, rpc, path, unit=None, extra_shift=(0.0, 0.0), use_control=True):
    """Estimate a constant image-space translation from ground control."""
    transformer = gdal.Transformer(dataset, None, ["METHOD=RPC", "RPC_PIXEL_ERROR_THRESHOLD=0.0001"])
    if transformer is None:
        raise ValueError("GDAL gagal membuat transformasi RPC untuk GCP.")
    residuals = []
    points = []
    seen = set()
    with open(path, encoding="utf-8-sig", newline="") as stream:
        rows = csv.DictReader(stream, strict=True)
        headers = rows.fieldnames or []
        if len(headers) != len(set(headers)) or not set(FIELDS).issubset(headers):
            raise ValueError("Header CSV GCP harus memuat " + ", ".join(FIELDS) + ".")
        for row in rows:
            number = rows.line_num
            role = (row.get("role") or "GCP").strip().upper()
            if role == "GCP" and not use_control:
                continue
            try:
                if None in row:
                    raise ValueError
                col, line, lon, lat, height = (float(row[key]) for key in FIELDS)
                if not all(map(math.isfinite, (col, line, lon, lat, height))):
                    raise ValueError
            except (ValueError, TypeError) as error:
                raise ValueError(f"Nilai GCP tidak valid pada baris {number}.") from error
            if not (-0.5 <= col < dataset.RasterXSize - 0.5
                    and -0.5 <= line < dataset.RasterYSize - 0.5
                    and -180 <= lon <= 180 and -90 <= lat <= 90):
                raise ValueError(f"Koordinat GCP di luar batas pada baris {number}.")
            if (col, line) in seen:
                raise ValueError(f"Posisi piksel GCP berulang pada baris {number}.")
            seen.add((col, line))
            if role not in ("GCP", "ICP"):
                raise ValueError(f"Peran pada baris {number} harus GCP atau ICP.")
            name = (row.get("id") or str(number - 1)).strip()
            if not name or any(ch in name for ch in "\t\r\n"):
                raise ValueError(f"ID titik tidak valid pada baris {number}.")
            success, predicted = transformer.TransformPoint(True, lon, lat, height)
            if not success or not all(map(math.isfinite, predicted[:2])):
                raise ValueError(f"RPC gagal memproyeksikan GCP pada baris {number}.")
            # CSV refers to pixel centers; GDAL transformer uses corner-based coordinates.
            error_x, error_y = col + 0.5 - predicted[0], line + 0.5 - predicted[1]
            points.append((name, role, col, line, lon, lat, height, error_x, error_y))
            if role == "GCP":
                residuals.append((error_x, error_y))
    if not points and use_control:
        raise ValueError("CSV GCP/ICP tidak berisi titik.")
    count = len(residuals)
    dx = math.fsum(x for x, _ in residuals) / count if count else 0.0
    dy = math.fsum(y for _, y in residuals) / count if count else 0.0
    dx += extra_shift[0]
    dy += extra_shift[1]
    before = rms([math.hypot(x, y) for x, y in residuals])
    after = rms([math.hypot(x-dx, y-dy) for x, y in residuals])
    adjusted = {**rpc, "SAMP_OFF": str(float(rpc["SAMP_OFF"]) + dx),
                "LINE_OFF": str(float(rpc["LINE_OFF"]) + dy)}
    metadata = {
        "ORTHO_GCP_COUNT": str(count),
        "ORTHO_ICP_COUNT": str(len(points) - count),
        "ORTHO_GCP_SHIFT_SAMPLE_PX": f"{dx:.8f}",
        "ORTHO_GCP_SHIFT_LINE_PX": f"{dy:.8f}",
    }
    if count:
        metadata["ORTHO_GCP_RMSE_BEFORE_PX"] = f"{before:.8f}"
        metadata["ORTHO_GCP_RMSE_AFTER_PX"] = f"{after:.8f}"
    report = make_report(transformer, points, dx, dy, unit) if unit and points else None
    return adjusted, metadata, report


def rms(values):
    return math.sqrt(math.fsum(value * value for value in values) / len(values)) if values else None


def make_report(transformer, points, dx, dy, unit):
    lines = [
        "RESIDUAL RPC + DEM",
        f"Koreksi RPC: kolom {dx:.6f} px; baris {dy:.6f} px",
        "GCP menyesuaikan translasi. ICP hanya mengevaluasi model.",
        "Residual dievaluasi pada pengamatan citra sumber dan tinggi elipsoid survei.",
        "Untuk menguji produk raster secara langsung, ukur ulang ICP pada GeoTIFF.",
        "",
    ]
    distance = QgsDistanceArea()
    distance.setSourceCrs(QgsCoordinateReferenceSystem("EPSG:4326"), QgsCoordinateTransformContext())
    distance.setEllipsoid("WGS84")
    pixel_units = unit in ("px", "both")
    meter_units = unit in ("m", "both")
    headers = ["ID", "Peran"]
    if pixel_units:
        headers += ["DKolom_px", "DBaris_px", "Residual_px"]
    if meter_units:
        headers.append("Residual_horizontal_m")
    lines.append("\t".join(headers))
    totals = {"GCP": ([], []), "ICP": ([], [])}
    for name, role, col, line, lon, lat, height, rx, ry in points:
        ex, ey = rx - dx, ry - dy
        pixel_error = math.hypot(ex, ey)
        values = [name, role]
        if pixel_units:
            values.extend(f"{value:.6f}" for value in (ex, ey, pixel_error))
            totals[role][0].append(pixel_error)
        if meter_units:
            ok, estimate = transformer.TransformPoint(False, col + 0.5 - dx, line + 0.5 - dy, height)
            meters = None
            if ok and all(map(math.isfinite, estimate[:2])):
                meters = distance.measureLine(QgsPointXY(lon, lat), QgsPointXY(*estimate[:2]))
                if not math.isfinite(meters):
                    meters = None
            values.append("NA" if meters is None else f"{meters:.6f}")
            totals[role][1].append(meters)
        lines.append("\t".join(values))
    lines.append("")
    for role, (pixels, meters) in totals.items():
        count = sum(point[1] == role for point in points)
        lines.append(f"RMSE total {role} | n={count}")
        for enabled, values, suffix in ((pixel_units, pixels, "px"), (meter_units, meters, "m")):
            if enabled:
                valid = [value for value in values if value is not None]
                value = rms(valid)
                number = "NA" if value is None else f"{value:.6f}"
                lines.append(f"  {number} {suffix} (n valid={len(valid)}/{count})")
                if role == "ICP" and suffix == "m" and value is not None:
                    lines.append(f"  Estimasi CE90 model RPC: {1.5175 * value:.6f} m (1.5175 × RMSE horizontal)")
    return "\n".join(lines) + "\n"
