"""Draw a clip polygon using scene footprints and surveyed observations."""

from .i18n import localize_buttons, tr

import csv

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import (
    QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QMessageBox, QPushButton, QVBoxLayout,
)
from qgis.core import (
    QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsFeature, QgsFillSymbol, QgsGeometry, QgsMarkerSymbol,
    QgsPalLayerSettings, QgsPointXY, QgsProject, QgsRasterLayer, QgsRectangle, QgsTextBufferSettings,
    QgsTextFormat, QgsVectorLayer, QgsVectorLayerSimpleLabeling, QgsWkbTypes,
)
from qgis.gui import QgsMapCanvas, QgsMapToolEmitPoint, QgsMapToolPan, QgsRubberBand


def measured_points(paths):
    points = {"GCP": {}, "ICP": {}}
    for path in sorted(set(paths)):
        with open(path, encoding="utf-8-sig", newline="") as stream:
            rows = csv.DictReader(stream)
            if not {"longitude", "latitude"}.issubset(rows.fieldnames or []):
                raise ValueError(f'{tr('CSV pengamatan belum memuat longitude dan latitude: ')}{path}')
            for row in rows:
                role = (row.get("role") or "GCP").strip().upper()
                try:
                    x, y = float(row["longitude"]), float(row["latitude"])
                    if role not in points or not (-180 <= x <= 180 and -90 <= y <= 90):
                        raise ValueError()
                except (TypeError, ValueError) as error:
                    raise ValueError(f'{tr('Pengamatan tidak valid pada baris ')}{rows.line_num}: {path}') from error
                points[role][x, y] = (row.get("id") or "").strip()
    return points


def polygon_shapefile(path):
    layer = QgsVectorLayer(path, tr('Area klip'), "ogr")
    if not layer.isValid() or not layer.crs().isValid() or layer.geometryType() != QgsWkbTypes.GeometryType.PolygonGeometry:
        raise ValueError(tr('Pilih shapefile poligon yang memiliki CRS valid.'))
    transform = QgsCoordinateTransform(layer.crs(), QgsCoordinateReferenceSystem("EPSG:4326"), QgsProject.instance())
    geometries = []
    for feature in layer.getFeatures():
        if not feature.hasGeometry() or feature.geometry().isEmpty() or not feature.geometry().isGeosValid():
            raise ValueError(f'{tr('Periksa geometri fitur ')}{feature.id()}{tr(' di shapefile.')}')
        geometry = feature.geometry()
        geometry.transform(transform)
        bounds = geometry.boundingBox()
        if not (-180 <= bounds.xMinimum() <= bounds.xMaximum() <= 180
                and -90 <= bounds.yMinimum() <= bounds.yMaximum() <= 90):
            raise ValueError(f'{tr('Hasil transformasi fitur ')}{feature.id()}{tr(' di luar rentang WGS 84.')}')
        geometries.append(geometry)
    dissolved = QgsGeometry.unaryUnion(geometries)
    if dissolved.isEmpty() or not dissolved.isGeosValid() or dissolved.area() <= 0:
        raise ValueError(tr('Tidak ada area poligon yang valid pada shapefile.'))
    return dissolved.asWkt()


class ClipDialog(QDialog):
    def __init__(self, parent, coverage, points, current, base_layers):
        super().__init__(parent)
        self.setWindowTitle(tr('Area ortho PAN dan MS'))
        self.resize(950, 690)
        self.vertices = []
        self.geometry = None
        self.clip = current
        layout = QVBoxLayout(self)
        instructions = QLabel(
            tr('Klik sudut area lalu klik kanan untuk menutup poligon. GCP berwarna hijau, ICP berwarna magenta, dan bingkai sian menunjukkan perkiraan cakupan scene.')
        )
        instructions.setWordWrap(True)
        layout.addWidget(instructions)
        self.canvas = QgsMapCanvas(self)
        self.canvas.setCanvasColor(QColor("#28343b"))
        self.canvas.setDestinationCrs(QgsCoordinateReferenceSystem("EPSG:4326"))
        layout.addWidget(self.canvas)
        boundary = QgsVectorLayer("Polygon?crs=EPSG:4326&field=scene:string", tr('Cakupan scene'), "memory")
        boundary.renderer().setSymbol(QgsFillSymbol.createSimple({
            "style": "no", "outline_color": "#6dddf0", "outline_width": "0.55",
        }))
        extent = None
        features = []
        for name, rectangle in coverage:
            rect = QgsRectangle(*rectangle)
            if extent is None:
                extent = QgsRectangle(rect)
            else:
                extent.combineExtentWith(rect)
            feature = QgsFeature(boundary.fields())
            feature.setAttributes([name])
            feature.setGeometry(QgsGeometry.fromRect(rect))
            features.append(feature)
        boundary.dataProvider().addFeatures(features)
        boundary.updateExtents()
        self.layers = []
        for role, color in (("GCP", "#55e893"), ("ICP", "#f07ef2")):
            layer = QgsVectorLayer("Point?crs=EPSG:4326&field=id:string", role, "memory")
            layer.renderer().setSymbol(QgsMarkerSymbol.createSimple({
                "name": "circle" if role == "GCP" else "diamond", "color": color,
                "outline_color": "#161616", "size": "4",
            }))
            labels = QgsPalLayerSettings()
            labels.fieldName = "id"
            fmt = QgsTextFormat()
            fmt.setColor(QColor(color))
            buffer = QgsTextBufferSettings()
            buffer.setEnabled(True)
            buffer.setColor(QColor("#181818"))
            buffer.setSize(0.65)
            fmt.setBuffer(buffer)
            labels.setFormat(fmt)
            layer.setLabeling(QgsVectorLayerSimpleLabeling(labels))
            layer.setLabelsEnabled(True)
            features = []
            for (x, y), name in points[role].items():
                feature = QgsFeature(layer.fields())
                feature.setAttributes([name])
                feature.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(x, y)))
                features.append(feature)
            layer.dataProvider().addFeatures(features)
            layer.updateExtents()
            self.layers.append(layer)
        self.layers += [boundary, *(layer for layer in base_layers if isinstance(layer, QgsRasterLayer))]
        self.canvas.setLayers(self.layers)
        self.full_extent = extent
        self.reset_extent()
        self.band = QgsRubberBand(self.canvas, QgsWkbTypes.GeometryType.PolygonGeometry)
        self.band.setColor(QColor("#ffbf49"))
        self.band.setFillColor(QColor(255, 191, 73, 48))
        self.band.setWidth(2)
        if current:
            self.geometry = QgsGeometry.fromWkt(current)
            self.band.setToGeometry(self.geometry, None)
        self.capture = QgsMapToolEmitPoint(self.canvas)
        self.capture.canvasClicked.connect(self.add_vertex)
        self.pan = QgsMapToolPan(self.canvas)
        self.canvas.setMapTool(self.capture)
        tools = QHBoxLayout()
        layout.addLayout(tools)
        for name, handler in (
            (tr('Gambar ulang'), self.redraw), (tr('Geser peta'), lambda: self.canvas.setMapTool(self.pan)),
            (tr('Lanjutkan gambar'), lambda: self.canvas.setMapTool(self.capture)), (tr('Cakupan penuh'), self.reset_extent),
            (tr('Gunakan area penuh'), self.clear_clip),
        ):
            button = QPushButton(name)
            button.clicked.connect(handler)
            tools.addWidget(button)
        buttons = localize_buttons(QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel))
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText(tr('Pakai area ini'))
        buttons.accepted.connect(self.accept_area)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def reset_extent(self):
        if self.full_extent is not None:
            extent = QgsRectangle(self.full_extent)
            extent.scale(1.12)
            self.canvas.setExtent(extent)
            self.canvas.refresh()

    def redraw(self):
        self.vertices.clear()
        self.geometry = None
        self.band.reset(QgsWkbTypes.GeometryType.PolygonGeometry)
        self.canvas.setMapTool(self.capture)

    def add_vertex(self, point, button):
        if button == Qt.MouseButton.LeftButton:
            if self.geometry is not None:
                self.redraw()
            self.vertices.append(QgsPointXY(point))
            self.band.addPoint(point)
        elif button == Qt.MouseButton.RightButton and self.vertices:
            self.close_polygon()

    def close_polygon(self):
        if len(self.vertices) < 3:
            return False
        area = QgsGeometry.fromPolygonXY([self.vertices + [self.vertices[0]]])
        if area.isEmpty() or not area.isGeosValid() or area.area() <= 0:
            QMessageBox.warning(self, tr('Area tidak valid'), tr('Gambar ulang poligon tanpa garis yang berpotongan.'))
            return False
        self.geometry = area
        self.band.setToGeometry(area, None)
        return True

    def accept_area(self):
        if self.geometry is None and not self.close_polygon():
            return
        self.clip = self.geometry.asWkt()
        self.accept()

    def clear_clip(self):
        self.clip = ""
        self.accept()
