"""Horizontal accuracy report for independent checks on a delivered raster."""

from .accuracy_export import export_accuracy
from .i18n import tr

import csv
import math
from pathlib import Path

from osgeo import gdal
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import (QComboBox, QDialog, QDoubleSpinBox, QFileDialog, QHBoxLayout, QLabel, QMessageBox, QPushButton, QVBoxLayout)
from qgis.core import (QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsDistanceArea, QgsPointXY, QgsProject, QgsRasterLayer, QgsUnitTypes)
from qgis.gui import QgsMapCanvas, QgsMapToolEmitPoint, QgsMapToolPan, QgsVertexMarker
from qgis.PyQt.QtGui import QColor

CE90_FACTOR = 1.5175


def minimum_check_points(area):
    limits = (12, 20, 25, 30, 35, 40, 45, 50, 55, 60)
    return next((count for i, count in enumerate(limits, 1) if area <= 250 * i),
                60 + 5 * math.ceil(max(0, area - 2500) / 500))


def accuracy_summary(rows):
    n = len(rows)
    if not n:
        raise ValueError(tr('Ukur sekurangnya satu ICP pada produk.'))
    x = math.sqrt(math.fsum(dx * dx for _, dx, _ in rows) / n)
    y = math.sqrt(math.fsum(dy * dy for _, _, dy in rows) / n)
    radial = math.hypot(x, y)
    return x, y, radial, CE90_FACTOR * radial


def independent_points(paths):
    candidates = {}
    controls = set()
    control_positions = set()
    conflicts = set()
    for path in set(paths):
        with open(path, encoding="utf-8-sig", newline="") as stream:
            for row in csv.DictReader(stream):
                name = (row.get("id") or "").strip()
                x, y = float(row["longitude"]), float(row["latitude"])
                if not name or not (-180 <= x <= 180 and -90 <= y <= 90):
                    raise ValueError(f'{tr('ID atau koordinat titik tidak valid pada ')}{path}.')
                position = round(x, 8), round(y, 8)
                if (row.get("role") or "GCP").strip().upper() == "ICP":
                    if name in candidates and candidates[name] != position:
                        conflicts.add(name)
                    candidates[name] = position
                else:
                    controls.add(name)
                    control_positions.add(position)
    eligible = {}
    seen = set(control_positions)
    for name, xy in sorted(candidates.items()):
        if name not in controls | conflicts and xy not in seen:
            eligible[name] = xy
            seen.add(xy)
    return eligible


class AccuracyDialog(QDialog):
    def __init__(self, parent, path, points):
        super().__init__(parent)
        self.setWindowTitle(tr('Uji CE90 pada produk akhir'))
        self.resize(880, 620)
        self.observations = {}
        self.markers = {}
        self.product = QgsRasterLayer(path, Path(path).stem)
        if not self.product.isValid() or not self.product.crs().isValid():
            raise ValueError(tr('Produk GeoTIFF tidak mempunyai CRS yang valid.'))
        self.raster = gdal.Open(path)
        transform = self.raster.GetGeoTransform(can_return_null=True) if self.raster else None
        self.inverse = gdal.InvGeoTransform(transform) if transform else None
        if not self.inverse:
            raise ValueError(tr('Grid produk GeoTIFF tidak valid.'))
        self.reference = QgsCoordinateTransform(QgsCoordinateReferenceSystem("EPSG:4326"),
                                                self.product.crs(), QgsProject.instance())
        extent = self.product.extent()
        self.points = {name: xy for name, xy in points.items()
                       if extent.contains(self.reference.transform(QgsPointXY(*xy)))}
        if not self.points:
            raise ValueError(tr('Tidak ada ICP tersedia di dalam cakupan GeoTIFF ini.'))
        self.to_wgs = QgsCoordinateTransform(self.product.crs(), QgsCoordinateReferenceSystem("EPSG:4326"),
                                              QgsProject.instance())
        self.canvas = QgsMapCanvas(self)
        self.canvas.setDestinationCrs(self.product.crs())
        self.canvas.setLayers([self.product])
        self.canvas.setExtent(self.product.extent())
        self.capture = QgsMapToolEmitPoint(self.canvas)
        self.capture.canvasClicked.connect(self.observe)
        self.pan = QgsMapToolPan(self.canvas)
        self.canvas.setMapTool(self.capture)
        layout = QVBoxLayout(self)
        hint = QLabel(tr('Pilih ICP, lalu klik objek yang sama pada GeoTIFF. Titik survei terpilih ditandai magenta. Pengamatan klik berwarna kuning.'))
        hint.setWordWrap(True)
        layout.addWidget(hint)
        area_row = QHBoxLayout()
        layout.addLayout(area_row)
        area_row.addWidget(QLabel(tr('Luas wilayah uji')))
        self.area = QDoubleSpinBox()
        self.area.setRange(0, 100000000)
        self.area.setDecimals(3)
        self.area.setSuffix(" km²")
        self.area.setSpecialValueText(tr('Belum diisi'))
        area_row.addWidget(self.area)
        area_row.addStretch()
        row = QHBoxLayout()
        layout.addLayout(row)
        self.choice = QComboBox()
        row.addWidget(self.choice, 1)
        for label, action in (
            (tr('Geser'), lambda: self.canvas.setMapTool(self.pan)),
            (tr('Tandai'), lambda: self.canvas.setMapTool(self.capture)),
            (tr('Hapus pengamatan'), self.remove),
            (tr('Simpan laporan CE90…'), self.report),
        ):
            button = QPushButton(label)
            button.clicked.connect(action)
            row.addWidget(button)
        self.status = QLabel()
        layout.addWidget(self.status)
        layout.addWidget(self.canvas, 1)
        self.target = QgsVertexMarker(self.canvas)
        self.target.setColor(QColor("#f07ef2"))
        self.target.setIconSize(16)
        self.choice.addItems(list(self.points))
        self.choice.currentIndexChanged.connect(self.locate)
        self.locate()

    def locate(self):
        name = self.choice.currentText()
        xy = self.reference.transform(QgsPointXY(*self.points[name]))
        self.target.setCenter(xy)
        self.target.setVisible(self.product.extent().contains(xy))
        if self.product.extent().contains(xy):
            self.canvas.setCenter(xy)
        self.canvas.setMapTool(self.capture)
        self.canvas.refresh()
        self.update_status()

    def observe(self, position, button):
        if button != Qt.MouseButton.LeftButton or not self.product.extent().contains(position):
            return
        x, y = gdal.ApplyGeoTransform(self.inverse, position.x(), position.y())
        x, y = math.floor(x), math.floor(y)
        if not (0 <= x < self.raster.RasterXSize and 0 <= y < self.raster.RasterYSize):
            return
        last = self.raster.GetRasterBand(self.raster.RasterCount)
        mask = last if last.GetColorInterpretation() == gdal.GCI_AlphaBand else self.raster.GetRasterBand(1).GetMaskBand()
        if not mask.ReadAsArray(x, y, 1, 1)[0, 0]:
            self.status.setText(tr('Lokasi klik berada di area NoData. Pilih objek di area valid.'))
            return
        name = self.choice.currentText()
        self.observations[name] = QgsPointXY(position)
        if name not in self.markers:
            marker = QgsVertexMarker(self.canvas)
            marker.setColor(QColor("#ffdf55"))
            marker.setIconSize(12)
            self.markers[name] = marker
        self.markers[name].setCenter(position)
        self.update_status()

    def remove(self):
        name = self.choice.currentText()
        self.observations.pop(name, None)
        marker = self.markers.pop(name, None)
        if marker:
            self.canvas.scene().removeItem(marker)
        self.update_status()

    def update_status(self):
        self.status.setText(f'{len(self.observations)}{tr(' dari ')}{len(self.points)}{tr(' ICP diukur pada produk.')}')

    def report(self):
        try:
            distances = QgsDistanceArea()
            distances.setSourceCrs(QgsCoordinateReferenceSystem("EPSG:4326"), QgsProject.instance().transformContext())
            distances.setEllipsoid("WGS84")
            rows = []
            details = []
            metric = self.product.crs().mapUnits() == QgsUnitTypes.DistanceUnit.DistanceMeters and not self.product.crs().isGeographic()
            for name, observed in self.observations.items():
                truth = QgsPointXY(*self.points[name])
                measured = self.to_wgs.transform(observed)
                if metric:
                    check = self.reference.transform(truth)
                    dx, dy = observed.x() - check.x(), observed.y() - check.y()
                    coords = (observed.x(), check.x(), observed.y(), check.y())
                else:
                    radius = distances.measureLine(truth, measured)
                    azimuth = distances.bearing(truth, measured) if radius else 0
                    dx, dy = radius * math.sin(azimuth), radius * math.cos(azimuth)
                    coords = (measured.x(), truth.x(), measured.y(), truth.y())
                rows.append((name, dx, dy))
                details.append((name, *coords, dx, dy, dx * dx, dy * dy, dx * dx + dy * dy))
            x, y, radial, ce90 = accuracy_summary(rows)
            area = self.area.value()
            required = minimum_check_points(area)
            coverage = (tr('Luas wilayah uji belum diisi.')
                        if not area else f'{tr('Luas ')}{area:g} km² | minimum {required} ICP (Tabel 8) | '
                        + (tr('jumlah cukup') if len(rows) >= required else tr('jumlah belum cukup')))
            title = ["UJI AKURASI HORIZONTAL ICP PADA PRODUK", f"Produk: {self.product.source()}",
                     tr('Metode: CE90 = 1.5175 × RMSE horizontal (adaptasi SNI 8202:2019).'),
                     f'{tr('Selisih X/Y dalam meter pada ')}{self.product.crs().authid()}.' if metric
                     else tr('Selisih timur/utara dihitung dari jarak dan azimut elipsoid WGS 84.'),
                     f"ICP diukur: {len(rows)}/{len(self.points)}",
                     coverage, f"RMSE X: {x:.4f} m | RMSE Y: {y:.4f} m",
                     f"RMSE horizontal: {radial:.4f} m | CE90: {ce90:.4f} m",
                     tr('Periksa sebaran dan mutu referensi ICP sebelum menetapkan pemenuhan standar.'),
                     "", "ID\tX_produk\tX_survei\tY_produk\tY_survei\tdX_m\tdY_m\tdX²_m²\tdY²_m²\tdR²_m²"]
            title.extend(name + "\t" + "\t".join(f"{value:.8f}" for value in values)
                         for name, *values in details)
            formats = {"Excel (*.xlsx)": ".xlsx", "CSV (*.csv)": ".csv", "TXT (*.txt)": ".txt"}
            path, selected = QFileDialog.getSaveFileName(
                self, tr('Simpan laporan CE90'), "akurasi_CE90", ";;".join(formats))
            if path:
                destination = Path(path)
                if destination.suffix.lower() not in formats.values():
                    destination = destination.with_name(destination.name + formats.get(selected, ".xlsx"))
                summary = [
                    (tr("Produk"), self.product.source()),
                    (tr("CRS koordinat"), self.product.crs().authid() if metric else "EPSG:4326"),
                    (tr("Satuan koordinat"), "m" if metric else tr("derajat")),
                    (tr("Metode"), tr("CE90 = 1.5175 x RMSE horizontal (adaptasi SNI 8202:2019).")),
                    (tr("ICP diukur"), len(rows)),
                    (tr("ICP tersedia"), len(self.points)),
                    (tr("Luas wilayah uji (km²)"), area or None),
                    (tr("Jumlah minimum ICP"), required if area else None),
                    (tr("Status jumlah ICP"), coverage),
                    ("RMSE X (m)", x),
                    ("RMSE Y (m)", y),
                    (tr("RMSE horizontal (m)"), radial),
                    ("CE90 (m)", ce90),
                    (tr("Catatan"), tr("Periksa sebaran dan mutu referensi ICP sebelum menetapkan pemenuhan standar.")),
                ]
                header = ("ID", tr("X citra"), tr("X survei"), tr("Y citra"), tr("Y survei"),
                          "dX (m)", "dY (m)", "dX² (m²)", "dY² (m²)", "dR² (m²)")
                export_accuracy(destination, "\n".join(title) + "\n", summary, [header, *details])
                self.status.setText(f'CE90 {ce90:.4f}{tr(' m. Laporan tersimpan.')}')
        except (OSError, ValueError, RuntimeError) as error:
            QMessageBox.warning(self, tr('Uji CE90'), str(error))
