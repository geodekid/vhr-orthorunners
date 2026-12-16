"""Open a CE90 test directly from a delivered raster and an ICP table."""
import csv
import math

from qgis.PyQt.QtWidgets import QDialog, QFileDialog, QMessageBox
from qgis.core import (
    QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsPointXY, QgsProject,
)
from qgis.gui import QgsProjectionSelectionDialog

from .accuracy import AccuracyDialog
from .i18n import tr


def read_icp_table(path, projected_to_wgs):
    with open(path, encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        if not reader.fieldnames:
            raise ValueError(tr("Tabel ICP kosong."))
        reader.fieldnames = [name.strip().lower() for name in reader.fieldnames]
        fields = set(reader.fieldnames)
        geographic = {"longitude", "latitude"}.issubset(fields)
        columns = ("longitude", "latitude") if geographic else ("x", "y")
        if not {"id", *columns}.issubset(fields):
            raise ValueError(tr("Gunakan kolom id,x,y,z atau id,longitude,latitude pada CSV ICP."))
        transform = None if geographic else projected_to_wgs()
        if not geographic and transform is None:
            return None
        points, locations = {}, set()
        for row in reader:
            if "role" in fields and (row.get("role") or "ICP").strip().upper() != "ICP":
                continue
            name = (row["id"] or "").strip()
            xy = tuple(float(row[column]) for column in columns)
            if transform is not None:
                measured = transform.transform(QgsPointXY(*xy))
                xy = measured.x(), measured.y()
            if (not name or name in points or xy in locations or not all(map(math.isfinite, xy))
                    or abs(xy[0]) > 180 or abs(xy[1]) > 90):
                raise ValueError(f"{tr('Periksa ID dan koordinat ICP pada baris')} {reader.line_num}.")
            points[name] = xy
            locations.add(xy)
        if not points:
            raise ValueError(tr("Tabel ICP kosong."))
    return points


def standalone_ce90(parent):
    image, _ = QFileDialog.getOpenFileName(parent, tr("Pilih GeoTIFF untuk uji ICP"), "", "GeoTIFF (*.tif *.tiff)")
    if not image:
        return
    table, _ = QFileDialog.getOpenFileName(parent, tr("Pilih CSV ICP"), "", "CSV (*.csv)")
    if not table:
        return
    wgs = QgsCoordinateReferenceSystem("EPSG:4326")

    def select_crs():
        dialog = QgsProjectionSelectionDialog(parent)
        dialog.setWindowTitle(tr("Pilih CRS koordinat tabel ICP"))
        dialog.setCrs(wgs)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        crs = dialog.crs()
        if not crs.isValid():
            raise ValueError(tr("CRS koordinat ICP tidak valid."))
        return QgsCoordinateTransform(crs, wgs, QgsProject.instance())

    try:
        points = read_icp_table(table, select_crs)
        if points is None:
            return
        dialog = AccuracyDialog(parent, image, points)
        try:
            dialog.exec()
        finally:
            dialog.canvas.setLayers([])
            dialog.deleteLater()
    except (csv.Error, OSError, TypeError, ValueError, RuntimeError) as error:
        QMessageBox.warning(parent, tr("Uji CE90"), str(error))
