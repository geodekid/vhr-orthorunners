
from .i18n import localize_buttons, tr
import csv
import math
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from osgeo import gdal
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QColor, QPen
from qgis.PyQt.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout,
    QGraphicsSimpleTextItem, QLabel, QLineEdit, QMessageBox, QPushButton, QTableWidget,
    QTableWidgetItem, QVBoxLayout,
)
from qgis.core import (
    QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsPointXY,
    QgsDistanceArea, QgsProject, QgsRasterLayer, QgsRectangle,
)
from qgis.gui import (
    QgsMapCanvas, QgsMapToolEmitPoint, QgsMapToolPan, QgsProjectionSelectionWidget,
    QgsVertexMarker,
)

from .engine import open_source
from .gcp import FIELDS


def read_survey(path):
    points = {}
    with open(path, encoding="utf-8-sig", newline="") as stream:
        rows = csv.reader(stream) if Path(path).suffix.lower() == ".csv" else (
            line.split() for line in stream
        )
        for number, row in enumerate(rows, 1):
            fields = [value.strip() for value in row]
            if not fields or [item.lower() for item in fields] == ["id", "x", "y", "z"]:
                continue
            try:
                name, x, y, z = fields
                coords = tuple(map(float, (x, y, z)))
                if not all(map(math.isfinite, coords)) or name in points:
                    raise ValueError
            except ValueError as error:
                raise ValueError(f"Baris {number}: gunakan ID X Y Z dengan ID unik dan angka desimal bertitik.") from error
            points[name] = coords
    if not points:
        raise ValueError(tr('Daftar XYZ kosong.'))
    return points


def write_csv(path, points, observations, transform, roles=None):
    rows = []
    for name, (pixel, line) in observations.items():
        x, y, z = points[name]
        position = transform.transform(QgsPointXY(x, y))
        coords = (position.x(), position.y())
        if not all(map(math.isfinite, coords)) or abs(coords[0]) > 180 or abs(coords[1]) > 90:
            raise ValueError(f'Koordinat titik {name}{tr(' di luar rentang WGS 84.')}')
        rows.append((name, pixel, line, *coords, z, (roles or {}).get(name, "GCP")))
    with open(path, "w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("id", *FIELDS, "role"))
        writer.writerows(rows)



class ResidualItem(QTableWidgetItem):
    def __lt__(self, other):
        def sort_key(value):
            try:
                return 0, float(value)
            except ValueError:
                parts = re.split(r"(\d+)", value.casefold())
                return 1, tuple(int(part) if index % 2 else part for index, part in enumerate(parts))

        return sort_key(self.text()) < sort_key(other.text())


class GcpPicker(QDialog):
    def __init__(self, image, rpc, parent):
        super().__init__(parent)
        self.setWindowTitle(tr('Tandai GCP / ICP pada citra sumber'))
        self.resize(950, 700)
        self.points = {}
        self.observations = {}
        self.markers = {}
        self.roles = {}
        self.bias = None
        self.csv_path = ""
        self.canvas = QgsMapCanvas(self)
        self.canvas.setCanvasColor(QColor("#242424"))
        self.pan = QgsMapToolPan(self.canvas)
        self.capture = QgsMapToolEmitPoint(self.canvas)
        self.capture.canvasClicked.connect(self.record_click)

        layout = QVBoxLayout(self)
        form = QFormLayout()
        layout.addLayout(form)
        self.ground_crs = QgsProjectionSelectionWidget(self)
        self.ground_crs.setCrs(QgsCoordinateReferenceSystem("EPSG:32748"))
        form.addRow(tr('CRS X/Y survei'), self.ground_crs)
        self.ellipsoid = QCheckBox(tr('Saya pastikan Z dalam meter terhadap elipsoid WGS 84'))
        form.addRow(self.ellipsoid)
        tools = QHBoxLayout()
        layout.addLayout(tools)
        load = QPushButton(tr('Impor daftar XYZ'))
        load.clicked.connect(self.load_survey)
        tools.addWidget(load)
        add = QPushButton(tr('Tambah titik XYZ…'))
        add.clicked.connect(self.add_xyz)
        tools.addWidget(add)
        self.point = QComboBox()
        self.point.currentIndexChanged.connect(self.choose_point)
        tools.addWidget(self.point, 1)
        self.role = QComboBox()
        self.role.addItems(["GCP", "ICP"])
        self.role.setToolTip(tr('GCP: kontrol translasi. ICP: cek independen.'))
        self.role.currentTextChanged.connect(self.change_role)
        tools.addWidget(self.role)
        for label, action in (
            (tr('Geser'), lambda: self.canvas.setMapTool(self.pan)),
            (tr('Tandai dengan klik'), self.enable_capture),
            (tr('Tampilkan seluruh citra'), self.reset_extent),
            (tr('Lokasi titik'), self.locate_point),
            (tr('Sebaran GCP'), self.show_all_points),
            (tr('Hapus tanda titik'), self.clear_point),
        ):
            button = QPushButton(label)
            button.clicked.connect(action)
            tools.addWidget(button)
        self.status = QLabel(tr('Impor daftar XYZ atau tambah titik XYZ, lalu klik objek pada citra.'))
        layout.addWidget(self.status)
        layout.addWidget(self.canvas, 1)
        self.quality = QLabel(tr('Belum ada GCP yang diukur.'))
        layout.addWidget(self.quality)
        self.residuals = QTableWidget(0, 6)
        self.residuals.setSortingEnabled(True)
        self.residuals.setHorizontalHeaderLabels(["ID", tr('Peran'), tr('Δ kolom (px)'), tr('Δ baris (px)'), "Residual (px)", "Residual (m)"])
        self.residuals.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.residuals.setMaximumHeight(150)
        layout.addWidget(self.residuals)
        self.ellipsoid.toggled.connect(self.update_residuals)
        self.ground_crs.crsChanged.connect(self.update_residuals)
        bottom = QHBoxLayout()
        layout.addLayout(bottom)
        bottom.addStretch()
        cancel = QPushButton(tr('Batal'))
        cancel.clicked.connect(self.reject)
        bottom.addWidget(cancel)
        save = QPushButton(tr('Simpan dan gunakan CSV'))
        save.clicked.connect(self.save)
        bottom.addWidget(save)

        self.folder = TemporaryDirectory(prefix="ortho_gcp_", ignore_cleanup_errors=True)
        try:
            source, model = open_source(image, rpc)
            self.rpc_view = gdal.GetDriverByName("VRT").CreateCopy("", source)
            if self.rpc_view is None or self.rpc_view.SetMetadata(model, "RPC") != 0:
                raise RuntimeError(tr('Gagal menyiapkan RPC untuk pemilihan GCP.'))
            self.transformer = gdal.Transformer(self.rpc_view, None, ["METHOD=RPC", "RPC_PIXEL_ERROR_THRESHOLD=0.0001"])
            if self.transformer is None:
                raise RuntimeError(tr('Gagal membuka transformasi RPC untuk pemilihan GCP.'))
            self.width, self.height = source.RasterXSize, source.RasterYSize
            preview_path = str(Path(self.folder.name) / "preview.vrt")
            # This private canvas uses raster coordinates as map units.
            preview_crs = QgsCoordinateReferenceSystem("EPSG:3857")
            preview = gdal.GetDriverByName("VRT").CreateCopy(preview_path, source)
            if preview is None:
                raise RuntimeError(tr('Gagal membuat pratinjau citra.'))
            if preview.GetGCPCount():
                preview.SetGCPs([], "")
            preview.SetMetadata({}, "GEOLOCATION")
            preview.SetGeoTransform((0, 1, 0, 0, 0, -1))
            preview.SetProjection(preview_crs.toWkt())
            preview.SetMetadata({}, "RPC")
            preview = source = None
            self.layer = QgsRasterLayer(preview_path, tr('Citra sumber'), "gdal")
            if not self.layer.isValid():
                raise RuntimeError(tr('Pratinjau citra gagal dibuka.'))
            self.canvas.setDestinationCrs(preview_crs)
            self.canvas.setLayers([self.layer])
            self.canvas.setMapTool(self.capture)
            self.reset_extent()
        except Exception:
            self.close_preview()
            raise

    def close_preview(self):
        self.canvas.setLayers([])
        self.canvas.stopRendering()
        self.layer = None
        self.transformer = None
        self.rpc_view = None
        self.folder.cleanup()

    def reset_extent(self):
        self.canvas.setExtent(self.layer.extent())
        self.canvas.refresh()

    def enable_capture(self):
        self.canvas.setMapTool(self.capture)
        self.canvas.setFocus()
        self.update_status()

    def add_xyz(self):
        dialog = QDialog(self)
        dialog.setWindowTitle(tr('Tambah titik survei'))
        form = QFormLayout(dialog)
        fields = [QLineEdit(dialog) for _ in range(4)]
        for label, field in zip((tr('ID titik'), "X", "Y", tr('Z (m, elipsoid WGS 84)')), fields):
            form.addRow(label, field)
        role = QComboBox(dialog)
        role.addItems(["GCP", "ICP"])
        form.addRow(tr('Peran'), role)
        buttons = localize_buttons(QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel))
        form.addRow(buttons)
        buttons.rejected.connect(dialog.reject)

        def commit():
            name = fields[0].text().strip()
            try:
                coords = tuple(float(field.text().strip().replace(",", ".")) for field in fields[1:])
                self.add_point(name, coords, role.currentText())
            except ValueError as error:
                QMessageBox.warning(dialog, tr('Periksa titik'), str(error))
                return
            dialog.accept()

        buttons.accepted.connect(commit)
        dialog.exec()
        dialog.deleteLater()

    def add_point(self, name, coords, role):
        if not name or name in self.points or any(char in name for char in "\t\r\n"):
            raise ValueError(tr('Gunakan ID titik yang unik.'))
        if not all(map(math.isfinite, coords)):
            raise ValueError(tr('Masukkan X, Y, dan Z sebagai angka.'))
        self.points[name] = coords
        self.roles[name] = role
        self.refresh_points(name)

    def load_survey(self):
        path, _ = QFileDialog.getOpenFileName(self, tr('Daftar titik XYZ'), "", "Daftar titik (*.csv *.txt *.xyz *.tsv);;Semua file (*)")
        if not path:
            return
        self.load_survey_file(path)

    def load_survey_file(self, path):
        if self.observations and QMessageBox.question(
            self, tr('Ganti daftar titik'), tr('Ganti daftar dan hapus tanda dari sesi ini?')
        ) != QMessageBox.StandardButton.Yes:
            return
        try:
            points = read_survey(path)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, tr('Daftar titik gagal dibuka'), str(error))
            return
        self.points = points
        self.observations.clear()
        self.roles.clear()
        self.refresh_points()

    def restore_observations(self, path):
        transform = QgsCoordinateTransform(
            QgsCoordinateReferenceSystem("EPSG:4326"), self.ground_crs.crs(), QgsProject.instance(),
        )
        points, observations, roles = {}, {}, {}
        with open(path, encoding="utf-8-sig", newline="") as stream:
            rows = csv.DictReader(stream, strict=True)
            if not set(FIELDS).issubset(rows.fieldnames or []):
                raise ValueError(tr('File pengamatan belum memiliki koordinat piksel dan WGS 84.'))
            for row in rows:
                name = (row.get("id") or str(rows.line_num - 1)).strip()
                col, line, lon, lat, height = (float(row[key]) for key in FIELDS)
                role = (row.get("role") or "GCP").strip().upper()
                if (not all(map(math.isfinite, (col, line, lon, lat, height))) or name in points
                        or role not in ("GCP", "ICP") or not -180 <= lon <= 180 or not -90 <= lat <= 90
                        or not -0.5 <= col < self.width - 0.5 or not -0.5 <= line < self.height - 0.5):
                    raise ValueError(f'{tr('Pengamatan tidak valid pada baris ')}{rows.line_num}.')
                position = transform.transform(QgsPointXY(lon, lat))
                points[name] = (position.x(), position.y(), height)
                observations[name] = (col, line)
                roles[name] = role
        self.points.update(points)
        self.observations.update(observations)
        self.roles.update(roles)
        if observations:
            self.ellipsoid.setChecked(True)
        self.refresh_points()

    def refresh_points(self, selected=""):
        self.point.blockSignals(True)
        self.point.clear()
        self.point.addItems(list(self.points))
        if selected:
            self.point.setCurrentText(selected)
        self.point.blockSignals(False)
        self.canvas.setMapTool(self.capture)
        self.choose_point()

    def record_click(self, position, button):
        name = self.point.currentText()
        if button != Qt.MouseButton.LeftButton:
            return
        if not name:
            self.update_status()
            return
        col, row = position.x(), -position.y()
        if not (0 <= col < self.width and 0 <= row < self.height):
            self.status.setText(tr('Klik di dalam batas citra sumber.'))
            return
        self.observations[name] = (col - 0.5, row - 0.5)
        self.update_status()

    def clear_point(self):
        self.observations.pop(self.point.currentText(), None)
        self.update_status()

    def update_status(self):
        self.update_markers()
        self.update_residuals()
        name = self.point.currentText()
        if not name:
            self.status.setText(tr('Impor daftar XYZ atau pilih Tambah titik XYZ sebelum mengeklik citra.'))
            return
        observed = self.observations.get(name)
        progress = f'{len(self.observations)}/{len(self.points)}{tr(' titik ditandai')}'
        if observed is None:
            self.status.setText(f'{progress}  |  {name}{tr('  |  Klik objek pada citra.')}')
            return
        pixel, line = observed
        self.status.setText(f'{progress}  |  {name}{tr('  |  kolom ')}{pixel:.2f}{tr(', baris ')}{line:.2f}')

    def change_role(self, role):
        name = self.point.currentText()
        if name:
            self.roles[name] = role
            self.update_status()

    def choose_point(self):
        if self.point.currentText():
            self.canvas.setMapTool(self.capture)
        self.role.blockSignals(True)
        self.role.setCurrentText(self.roles.get(self.point.currentText(), "GCP"))
        self.role.blockSignals(False)
        self.update_status()
        if self.observations:
            self.locate_point()

    def show_all_points(self):
        if not self.observations:
            self.reset_extent()
            return
        cols, lines = zip(*self.observations.values())
        pad = max(32, 0.1 * max(max(cols) - min(cols), max(lines) - min(lines)))
        self.canvas.setExtent(QgsRectangle(
            min(cols) + 0.5 - pad, -max(lines) - 0.5 - pad,
            max(cols) + 0.5 + pad, -min(lines) - 0.5 + pad,
        ))
        self.canvas.refresh()

    def update_markers(self):
        selected = self.point.currentText()
        for name in self.markers.keys() - self.observations.keys():
            self.canvas.scene().removeItem(self.markers.pop(name))
        for name, (col, line) in self.observations.items():
            if name not in self.markers:
                marker = QgsVertexMarker(self.canvas)
                marker.setIconSize(13)
                marker.setPenWidth(2)
                label = QGraphicsSimpleTextItem(name, marker)
                label.setBrush(QColor("white"))
                label.setPen(QPen(QColor("#202020"), 0.5))
                label.setPos(9, -16)
                self.markers[name] = marker
            marker = self.markers[name]
            color = "#62b6ff" if self.roles.get(name) == "ICP" else "#4effc2"
            marker.setColor(QColor("#ffde59" if name == selected else color))
            marker.setZValue(2 if name == selected else 1)
            marker.setCenter(QgsPointXY(col + 0.5, -line - 0.5))

    def ground_position(self, name):
        x, y, height = self.points[name]
        transform = QgsCoordinateTransform(
            self.ground_crs.crs(), QgsCoordinateReferenceSystem("EPSG:4326"),
            QgsProject.instance(),
        )
        location = transform.transform(QgsPointXY(x, y))
        return location.x(), location.y(), height

    def predict(self, name):
        ground = self.ground_position(name)
        ok, projected = self.transformer.TransformPoint(True, *ground)
        if not ok or not all(map(math.isfinite, projected[:2])):
            raise ValueError(f"RPC gagal memproyeksikan {name}.")
        return ground, (projected[0] - 0.5, projected[1] - 0.5)

    def update_residuals(self):
        sorting = self.residuals.isSortingEnabled()
        self.residuals.setSortingEnabled(False)
        try:
            self.populate_residuals()
        finally:
            self.residuals.setSortingEnabled(sorting)

    def populate_residuals(self):
        self.residuals.setRowCount(0)
        self.bias = None
        if not self.observations:
            self.quality.setText(tr('Belum ada GCP yang diukur.'))
            return
        if not self.ground_crs.crs().isValid() or not self.ellipsoid.isChecked():
            self.quality.setText(tr('Konfirmasi CRS survei dan tinggi elipsoid untuk menghitung residual.'))
            return
        try:
            records = []
            for name, (col, line) in self.observations.items():
                ground, (pred_col, pred_line) = self.predict(name)
                records.append((name, ground, col, line, col - pred_col, line - pred_line))
            controls = [row for row in records if self.roles.get(row[0], "GCP") == "GCP"]
            dx = math.fsum(record[4] for record in controls) / len(controls) if controls else 0.0
            dy = math.fsum(record[5] for record in controls) / len(controls) if controls else 0.0
            self.bias = (dx, dy)
            self.residuals.setRowCount(len(records))
            distances = QgsDistanceArea()
            distances.setSourceCrs(
                QgsCoordinateReferenceSystem("EPSG:4326"), QgsProject.instance().transformContext()
            )
            distances.setEllipsoid("WGS84")
            errors = {"GCP": ([], []), "ICP": ([], [])}
            for index, (name, ground, col, line, rx, ry) in enumerate(records):
                role = self.roles.get(name, "GCP")
                pixel_errors, ground_errors = errors[role]
                pixel_error = math.hypot(rx - dx, ry - dy)
                pixel_errors.append(pixel_error)
                ok, location = self.transformer.TransformPoint(False, col + 0.5 - dx, line + 0.5 - dy, ground[2])
                meters = None
                if ok and all(map(math.isfinite, location[:2])):
                    value = distances.measureLine(QgsPointXY(*ground[:2]), QgsPointXY(*location[:2]))
                    if math.isfinite(value):
                        meters = value
                        ground_errors.append(value)
                values = (name, role, f"{rx-dx:.3f}", f"{ry-dy:.3f}", f"{pixel_error:.3f}",
                          "—" if meters is None else f"{meters:.3f}")
                for column, value in enumerate(values):
                    self.residuals.setItem(index, column, ResidualItem(value))
            parts = []
            for role, (pixels, meters) in errors.items():
                if not pixels:
                    continue
                n = len(pixels)
                px = math.sqrt(math.fsum(v*v for v in pixels) / n)
                met = f"{math.sqrt(math.fsum(v*v for v in meters) / n):.3f} m" if len(meters) == n else tr('meter tidak lengkap')
                parts.append(f"RMSE {role} (n={n}): {px:.3f} px / {met}")
            self.quality.setText("  |  ".join(parts))
        except Exception as error:
            self.bias = None
            self.residuals.setRowCount(0)
            self.quality.setText(f'{tr('Residual gagal dihitung: ')}{error}')

    def locate_point(self):
        name = self.point.currentText()
        if not name:
            return
        position = self.observations.get(name)
        if position is None:
            if self.bias is None:
                return
            try:
                _, (col, line) = self.predict(name)
                position = (col + self.bias[0], line + self.bias[1])
            except Exception as error:
                self.status.setText(str(error))
                return
        col, line = position
        x, y = col + 0.5, -line - 0.5
        if not (0 <= x < self.width and -self.height < y <= 0):
            self.status.setText(f'{name}{tr(': perkiraan berada di luar citra sumber.')}')
            return
        self.canvas.setExtent(QgsRectangle(x - 128, y - 128, x + 128, y + 128))
        self.canvas.refresh()
        if name not in self.observations:
            self.status.setText(f'{name}{tr(': tampilan dipusatkan pada prediksi RPC + koreksi. Klik objek yang sesuai.')}')

    def save(self):
        source = self.ground_crs.crs()
        if not self.observations or not source.isValid() or not self.ellipsoid.isChecked():
            QMessageBox.warning(self, tr('Periksa GCP'), tr('Tandai titik, pilih CRS survei, dan pastikan Z adalah tinggi elipsoid WGS 84.'))
            return
        path, _ = QFileDialog.getSaveFileName(self, tr('Simpan CSV GCP'), "gcp.csv", "CSV (*.csv)")
        if not path:
            return
        if Path(path).suffix.lower() != ".csv":
            QMessageBox.warning(self, tr('Nama file'), tr('Gunakan ekstensi .csv.'))
            return
        transform = QgsCoordinateTransform(
            source, QgsCoordinateReferenceSystem("EPSG:4326"), QgsProject.instance()
        )
        try:
            write_csv(path, self.points, self.observations, transform, self.roles)
        except Exception as error:
            QMessageBox.warning(self, tr('CSV gagal disimpan'), str(error))
            return
        self.csv_path = path
        self.accept()
