"""Interactive matching of image coordinates across a pair of scenes."""
import csv
import math
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from osgeo import gdal
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import (
    QComboBox, QDialog, QFileDialog, QHBoxLayout, QLabel, QMessageBox, QPushButton, QWidget,
    QVBoxLayout,
)
from qgis.core import QgsCoordinateReferenceSystem, QgsPointXY, QgsRasterLayer
from qgis.gui import QgsMapCanvas, QgsMapToolEmitPoint, QgsMapToolPan, QgsVertexMarker

from .i18n import tr


class TieCanvas(QWidget):
    def __init__(self, scenes, cache, callback, parent):
        super().__init__(parent)
        self.scenes, self.cache = scenes, cache
        self.callback = callback
        self.key = None
        layout = QVBoxLayout(self)
        row = QHBoxLayout()
        layout.addLayout(row)
        self.scene = QComboBox()
        for key, (label, _) in self.scenes.items():
            self.scene.addItem(label, key)
        row.addWidget(self.scene, 1)
        self.canvas = QgsMapCanvas(self)
        self.canvas.setDestinationCrs(QgsCoordinateReferenceSystem("EPSG:3857"))
        layout.addWidget(self.canvas, 1)
        self.canvas.setMinimumHeight(260)
        self.capture = QgsMapToolEmitPoint(self.canvas)
        self.capture.canvasClicked.connect(self.click)
        self.pan = QgsMapToolPan(self.canvas)
        for label, tool in ((tr("Geser"), self.pan), (tr("Tandai"), self.capture)):
            button = QPushButton(label)
            button.clicked.connect(lambda checked=False, tool=tool: self.canvas.setMapTool(tool))
            row.addWidget(button)
        self.marker = QgsVertexMarker(self.canvas)
        self.marker.setColor(QColor("#ffcf53"))
        self.marker.setIconSize(14)
        self.marker.hide()
        self.scene.currentIndexChanged.connect(self.select_scene)
        self.canvas.setMapTool(self.capture)

    def select_scene(self):
        key = self.scene.currentData()
        if key != self.key:
            self.set_scene(key)
            self.callback(None)

    def set_scene(self, key):
        if self.scene.currentData() != key:
            self.scene.blockSignals(True)
            self.scene.setCurrentIndex(self.scene.findData(key))
            self.scene.blockSignals(False)
        if self.key == key:
            return
        self.key = None
        self.marker.hide()
        self.canvas.setLayers([])
        try:
            layer = self.cache(key, self.scenes[key][1])
        except (OSError, ValueError, RuntimeError) as error:
            QMessageBox.warning(self, tr("Tie point"), str(error))
            return
        self.key = key
        self.canvas.setLayers([layer])
        self.canvas.setExtent(layer.extent())
        self.canvas.refresh()

    def show_position(self, xy):
        self.marker.setVisible(xy is not None and self.key is not None)
        if xy is not None and self.key is not None:
            position = QgsPointXY(xy[0] + 0.5, -xy[1] - 0.5)
            self.marker.setCenter(position)
            self.canvas.setCenter(position)
            self.canvas.refresh()

    def click(self, point, button):
        if button != Qt.MouseButton.LeftButton or self.key is None:
            return
        layer = self.cache(self.key, self.scenes[self.key][1])
        extent = layer.extent()
        if 0 <= point.x() < extent.xMaximum() and 0 <= -point.y() < -extent.yMinimum():
            self.marker.setCenter(point)
            self.marker.show()
            self.callback((point.x() - 0.5, -point.y() - 0.5))


TIE_COLUMNS = ("scene_a", "pixel_a", "line_a", "scene_b", "pixel_b", "line_b")


class TieEditor(QDialog):
    def __init__(self, parent, scenes, source=""):
        super().__init__(parent)
        self.setWindowTitle(tr("Editor tie point"))
        self.resize(1100, 620)
        self.scenes = scenes
        scene_paths = {os.path.normcase(str(Path(path).resolve())): path for path in scenes}
        self.rows = []
        self.fields = list(TIE_COLUMNS) + ["correlation", "longitude_a", "latitude_a"]
        if source:
            with open(source, encoding="utf-8-sig", newline="") as stream:
                reader = csv.DictReader(stream, strict=True)
                if not set(TIE_COLUMNS).issubset(reader.fieldnames or ()):
                    raise ValueError(tr("Kolom CSV tie point tidak lengkap."))
                self.fields = list(dict.fromkeys([*reader.fieldnames, *self.fields]))
                for row in reader:
                    if None in row:
                        raise ValueError(f"{tr('Baris CSV tie point tidak valid')} {reader.line_num}.")
                    for side in ("a", "b"):
                        field = f"scene_{side}"
                        key = str(Path(row[field]).resolve())
                        if os.path.normcase(key) not in scene_paths:
                            raise ValueError(f"{tr('Scene CSV tidak cocok dengan referensi proyek')} {key}.")
                        row[field] = scene_paths[os.path.normcase(key)]
                    self.rows.append(row)

        self.source = source
        self.output = ""
        self.folder = TemporaryDirectory(prefix="vhr_ties_", ignore_cleanup_errors=True)
        self.layers = {}
        self.positions = [None, None]
        layout = QVBoxLayout(self)
        note = QLabel(tr("Pilih pasangan dari daftar, atau mulai pasangan baru. Klik objek yang sama pada kedua citra."))
        note.setWordWrap(True)
        layout.addWidget(note)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        self.selection = QComboBox()
        actions.addWidget(self.selection, 1)
        self.selection.currentIndexChanged.connect(self.select_row)
        for label, action in (
            (tr("Pasangan baru"), self.new_pair),
            (tr("Simpan pasangan"), self.apply_pair),
            (tr("Hapus pasangan"), self.remove_pair),
        ):
            button = QPushButton(label)
            button.clicked.connect(action)
            actions.addWidget(button)
        pair = QHBoxLayout()
        layout.addLayout(pair, 1)
        self.views = [TieCanvas(scenes, self.layer_for, lambda xy, n=n: self.record(n, xy), self)
                      for n in range(2)]
        for view in self.views:
            pair.addWidget(view, 1)
        self.status = QLabel()
        layout.addWidget(self.status)
        footer = QHBoxLayout()
        layout.addLayout(footer)
        footer.addStretch()
        for label, action in ((tr("Batal"), self.reject), (tr("Simpan dan gunakan CSV"), self.save)):
            button = QPushButton(label)
            button.clicked.connect(action)
            footer.addWidget(button)
        self.refresh(1 if self.rows else 0)

    def layer_for(self, key, path):
        if key not in self.layers:
            source = gdal.Open(path)
            if source is None:
                raise ValueError(tr("Pratinjau citra gagal dibuka."))
            preview_path = str(Path(self.folder.name) / f"scene_{len(self.layers)}.vrt")
            preview = gdal.GetDriverByName("VRT").CreateCopy(preview_path, source)
            if preview is None:
                raise RuntimeError(tr("Gagal membuat pratinjau citra."))
            if preview.GetGCPCount():
                preview.SetGCPs([], "")
            preview.SetGeoTransform((0, 1, 0, 0, 0, -1))
            preview.SetProjection(QgsCoordinateReferenceSystem("EPSG:3857").toWkt())
            for domain in ("RPC", "GEOLOCATION"):
                preview.SetMetadata({}, domain)
            preview = source = None
            layer = QgsRasterLayer(preview_path, self.scenes[key][0], "gdal")
            if not layer.isValid():
                raise RuntimeError(tr("Pratinjau citra gagal dibuka."))
            self.layers[key] = layer
        return self.layers[key]

    def record(self, index, xy):
        self.positions[index] = xy
        self.status.setText(" | ".join(f"{value[0]:.2f}, {value[1]:.2f}" if value else "—"
                                       for value in self.positions))

    def refresh(self, selected):
        self.selection.blockSignals(True)
        self.selection.clear()
        self.selection.addItem(tr("Pasangan baru"))
        for index, row in enumerate(self.rows, 1):
            label = " / ".join(self.scenes[row[f"scene_{side}"]][0] for side in ("a", "b"))
            self.selection.addItem(f"{index}. {label} | {row.get('correlation') or tr('manual')}")
        self.selection.setCurrentIndex(selected)
        self.selection.blockSignals(False)
        self.select_row()

    def new_pair(self):
        self.selection.setCurrentIndex(0)
        self.select_row()

    def select_row(self):
        index = self.selection.currentIndex() - 1
        row = self.rows[index] if index >= 0 else None
        for n, (view, side) in enumerate(zip(self.views, ("a", "b"))):
            if row:
                view.set_scene(row[f"scene_{side}"])
                try:
                    xy = float(row[f"pixel_{side}"]), float(row[f"line_{side}"])
                    if not all(map(math.isfinite, xy)):
                        xy = None
                except (TypeError, ValueError):
                    xy = None
            else:
                keys = list(self.scenes)
                view.set_scene(view.key or keys[n])
                xy = None
            view.show_position(xy)
            self.record(n, xy)

    def apply_pair(self):
        if any(xy is None for xy in self.positions) or any(view.key is None for view in self.views):
            QMessageBox.warning(self, tr("Tie point"), tr("Tandai posisi pada kedua citra."))
            return
        if self.views[0].key == self.views[1].key:
            QMessageBox.warning(self, tr("Tie point"), tr("Pilih dua scene berbeda."))
            return
        index = self.selection.currentIndex() - 1
        values = {}
        for view, side, xy in zip(self.views, ("a", "b"), self.positions):
            values.update({f"scene_{side}": view.key, f"pixel_{side}": f"{xy[0]:.8f}",
                           f"line_{side}": f"{xy[1]:.8f}"})
        if index >= 0:
            row = self.rows[index]
            same = all(row[key] == value if key.startswith("scene_") else
                       math.isclose(float(row[key]), float(value), abs_tol=1e-7)
                       for key, value in values.items())
            if not same:
                self.rows[index] = values
        else:
            self.rows.append(values)
            index = len(self.rows) - 1
        self.refresh(index + 1)

    def remove_pair(self):
        index = self.selection.currentIndex() - 1
        if index >= 0:
            self.rows.pop(index)
            self.refresh(min(index + 1, len(self.rows)))

    def save(self):
        if not self.rows:
            QMessageBox.warning(self, tr("Tie point"), tr("Tambahkan dan simpan minimal satu pasangan."))
            return
        destination = Path(self.source).with_name("tie_points_edit.csv") if self.source else Path("tie_points_manual.csv")
        path, _ = QFileDialog.getSaveFileName(self, tr("Simpan tie point"), str(destination), "CSV (*.csv)")
        if not path:
            return
        output = Path(path)
        if output.suffix.lower() != ".csv":
            output = output.with_name(output.name + ".csv")
        try:
            with output.open("x", encoding="utf-8", newline="") as stream:
                writer = csv.DictWriter(stream, self.fields)
                writer.writeheader()
                writer.writerows(self.rows)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, tr("Tie point"), str(error))
            return
        self.output = str(output)
        self.accept()

    def release(self):
        for view in self.views:
            view.canvas.stopRendering()
            view.canvas.setLayers([])
        self.layers.clear()
        self.folder.cleanup()
