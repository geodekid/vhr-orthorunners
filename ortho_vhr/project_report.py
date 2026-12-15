"""Self-contained project report with observation and cutline maps."""

import csv
import math
from html import escape
from pathlib import Path

from osgeo import gdal, ogr, osr

from .clip import measured_points
from .i18n import tr


def table(columns, rows):
    head = "".join(f"<th>{escape(col)}</th>" for col in columns)
    body = "".join("<tr>" + "".join(f"<td>{escape(str(value))}</td>" for value in row) + "</tr>"
                   for row in rows)
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def cutline_report(path):
    if not path or not Path(path).is_file():
        return [], []
    database = ogr.Open(path)
    layer = database.GetLayerByName("cutlines") if database else None
    if layer is None:
        raise ValueError("GeoPackage tidak berisi layer cutlines.")
    source_crs = layer.GetSpatialRef()
    if source_crs is None:
        raise ValueError("CRS GeoPackage cutline tidak tersedia.")
    source_crs = source_crs.Clone()
    source_crs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    target = osr.SpatialReference()
    target.ImportFromEPSG(4326)
    target.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    transform = osr.CoordinateTransformation(source_crs, target)
    rows, shapes = [], []
    for feature in layer:
        original = feature.GetGeometryRef()
        if original is None:
            continue
        extent = original.GetEnvelope()
        geometry = original.Clone()
        if geometry.Transform(transform) != 0:
            raise ValueError("Koordinat cutline gagal ditransformasikan.")
        shapes.append(geometry)
        area = f"{original.GetArea() * source_crs.GetLinearUnits() ** 2 / 1e6:.6f}" if source_crs.IsProjected() else "—"
        method = feature.GetField("method") if feature.GetFieldIndex("method") >= 0 else ""
        rows.append((feature.GetFID(), Path(feature.GetField("source")).name, method or "—",
                     area, ", ".join(f"{value:.6f}" for value in extent), source_crs.GetName()))
    return rows, shapes


def rings(geometry):
    if geometry.GetGeometryName() == "POLYGON":
        return [geometry.GetGeometryRef(i).GetPoints() for i in range(geometry.GetGeometryCount())]
    return [ring for part in geometry for ring in rings(part)]


def overview_map(points, shapes, locale="id"):
    all_rings = [rings(geometry) for geometry in shapes]
    vertices = [(x, y) for role in points.values() for x, y in role]
    vertices.extend((p[0], p[1]) for shape in all_rings for ring in shape for p in ring)
    if not vertices:
        return "<p>" + escape(tr("Belum ada titik atau cutline tersimpan.", locale)) + "</p>"
    xs, ys = zip(*vertices)
    x0, x1 = min(xs), max(xs)
    y0, y1 = min(ys), max(ys)
    lon_factor = max(0.01, math.cos(math.radians((y0+y1)/2)))
    scale = min(900 / max(1e-9, (x1-x0)*lon_factor), 480 / max(1e-9, y1-y0))
    def xy(x, y):
        return 35 + (x - x0) * scale * lon_factor, 30 + (y1 - y) * scale

    width = max(500, round((x1-x0)*scale*lon_factor)+75)
    height = max(180, round((y1-y0)*scale)+75)
    label = escape(tr("Sebaran titik dan cutline", locale))
    svg = [f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="{label}">']
    for shape in all_rings:
        path = " ".join("M " + " L ".join(f"{x:.2f},{y:.2f}" for x, y in map(lambda p: xy(*p[:2]), ring)) + " Z"
                        for ring in shape if ring)
        svg.append(f'<path d="{path}" fill="#0f92ae" fill-opacity=".07" stroke="#137388" stroke-width="1" fill-rule="evenodd"/>')
    for role, color in (("GCP", "#167047"), ("ICP", "#a01f86")):
        for (lon, lat), name in points[role].items():
            x, y = xy(lon, lat)
            svg.append(f'<circle cx="{x:.2f}" cy="{y:.2f}" r="4" fill="{color}" stroke="#fff"><title>{escape(name)}</title></circle>')
            if sum(map(len, points.values())) <= 65:
                svg.append(f'<text x="{x+6:.2f}" y="{y-5:.2f}" fill="{color}" font-size="10">{escape(name)}</text>')
    svg.append("</svg>")
    return "".join(svg)


def scene_observations(scenes):
    rows = []
    for scene in scenes:
        for kind in ("pan", "ms"):
            if not scene.get(kind + "_gcp"):
                continue
            with open(scene[kind + "_gcp"], encoding="utf-8-sig", newline="") as stream:
                for row in csv.DictReader(stream):
                    rows.append((scene["name"], kind.upper(), row.get("id", ""), row.get("role") or "GCP",
                                 row.get("longitude", ""), row.get("latitude", ""), row.get("height_m", ""),
                                 row.get("pixel", ""), row.get("line", "")))
    return rows


def build_report(scenes, results, observations, cutlines, settings, locale="id"):
    def t(value):
        return tr(value, locale)

    def heading(value):
        return f"<h2>{escape(t(value))}</h2>"

    def localized_table(headers, rows):
        return table(tuple(t(value) for value in headers), rows)
    points = measured_points(observations)
    cut_rows, shapes = cutline_report(cutlines)
    checks = scene_observations(scenes)
    products = []
    for scene in scenes:
        for kind in ("pan", "ms", "fusi"):
            source = results.get(scene["id"], {}).get(kind)
            raster = gdal.Open(source) if source and Path(source).is_file() else None
            if raster is None:
                continue
            gt = raster.GetGeoTransform()
            crs = raster.GetSpatialRef()
            quality = raster.GetMetadata()
            residual = Path(source).with_name(f"{Path(source).stem}_residual.txt")
            products.append((scene["name"], t(kind.upper()), scene.get(kind, "—"),
                             scene.get(kind + "_rpc") or t("RPC internal / —"),
                             source, f"{raster.RasterXSize} × {raster.RasterYSize}", f"{abs(gt[1]):.6g} × {abs(gt[5]):.6g}",
                             crs.GetName() if crs else "—", quality.get("ORTHO_MODE", "—"),
                             quality.get("ORTHO_GCP_COUNT", "—"), quality.get("ORTHO_ICP_COUNT", "—"),
                             residual.name if residual.is_file() else "—"))
    summary = [(t(key), t(value) if isinstance(value, str) and key == "Area klip" else value)
               for key, value in settings.items()]
    title = escape(t("Laporan VHR Orthorunners"))
    header = f'<!doctype html><html lang="{locale}"><head><meta charset="utf-8"><title>{title}</title>'
    style = """
<style>body{font:15px system-ui;margin:2rem;color:#193441}h1,h2{color:#125263}table{border-collapse:collapse;width:100%;margin:1rem 0}
th,td{padding:.42rem;border:1px solid #d0dee3;text-align:left;overflow-wrap:anywhere}th{background:#e5f1f3}
tr:nth-child(even){background:#f4f8f9}svg{background:#f4fafb;width:100%;max-width:1100px;border:1px solid #d0dee3}</style></head>"""
    legend = t("GCP hijau ({gcp}). ICP magenta ({icp}). Cutline sian. Koordinat peta ringkas menggunakan WGS 84.").format(
        gcp=len(points["GCP"]), icp=len(points["ICP"]))
    return header + style + f"<body><h1>{title}</h1>" + heading("Peta sebaran GCP, ICP, dan cutline") + (
        f"<p>{escape(legend)}</p>" + overview_map(points, shapes, locale) +
        heading("Pengamatan GCP dan ICP") +
        localized_table(("Scene", "Komponen", "ID", "Peran", "Longitude", "Latitude", "Z elipsoid (m)", "Kolom", "Baris"), checks) +
        heading("Cutline tersimpan") + localized_table(("FID", "Produk sumber", "Metode", "Luas bidang (km²)", "BBox Xmin, Xmax, Ymin, Ymax", "CRS"), cut_rows) +
        heading("Produk ortho dan fusi") +
        localized_table(("Scene", "Produk", "Citra sumber", "RPC", "GeoTIFF", "Ukuran", "Piksel (satuan CRS)", "CRS", "Mode model",
               "GCP", "ICP", "Laporan residual"), products) +
        heading("Setelan proyek saat laporan dibuat") + localized_table(("Parameter", "Nilai"), summary) + "</body></html>"
    )
