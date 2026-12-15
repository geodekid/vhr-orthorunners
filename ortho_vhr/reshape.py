"""Reshape a shared cutline once and apply it to both adjacent polygons."""

from .i18n import tr

import math

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QColor
from qgis.core import QgsGeometry, QgsPointXY, QgsWkbTypes
from qgis.gui import QgsMapToolEmitPoint, QgsRubberBand


def polygon_boundary(geometry):
    return QgsGeometry(geometry.constGet().boundary())


def line_parts(geometry):
    if geometry.isEmpty():
        return []
    if QgsWkbTypes.geometryType(geometry.wkbType()) == QgsWkbTypes.GeometryType.LineGeometry:
        return geometry.asMultiPolyline() if geometry.isMultipart() else [geometry.asPolyline()]
    return [part for geom in geometry.asGeometryCollection() for part in line_parts(geom)] if geometry.isMultipart() else []


def changed_partition(first, second, stroke, tolerance):
    bound_a, bound_b = map(polygon_boundary, (first, second))
    common = bound_a.intersection(bound_b)
    if common.isEmpty():
        raise ValueError(tr('Pilih sambungan yang dipakai bersama oleh dua scene.'))
    parts = line_parts(common.mergeLines())
    if not parts:
        raise ValueError(tr('Sambungan kedua scene tidak memiliki batas garis bersama.'))
    start, end = (QgsGeometry.fromPointXY(point) for point in (stroke[0], stroke[-1]))
    lines = [QgsGeometry.fromPolylineXY(part) for part in parts]
    line = min(lines, key=lambda item: item.distance(start) + item.distance(end))
    if max(line.distance(start), line.distance(end)) > tolerance:
        raise ValueError(tr('Titik awal dan akhir harus berada pada batas bersama yang sama.'))
    lo, hi = line.lineLocatePoint(start), line.lineLocatePoint(end)
    if lo > hi:
        lo, hi = hi, lo
        stroke = list(reversed(stroke))
    if lo < 0 or hi - lo <= max(tolerance * 1e-3, 1e-9):
        raise ValueError(tr('Pilih dua posisi berbeda sepanjang sambungan.'))
    start_xy = QgsPointXY(line.interpolate(lo).asPoint())
    end_xy = QgsPointXY(line.interpolate(hi).asPoint())
    vertices = line.asPolyline()
    travel, before, after = 0., [vertices[0]], []
    for a, b in zip(vertices, vertices[1:]):
        travel += a.distance(b)
        if travel < lo:
            before.append(b)
        elif travel > hi:
            after.append(b)
    replacement = []
    for point in [*before, start_xy, *stroke[1:-1], end_xy, *after]:
        if not replacement or point != replacement[-1]:
            replacement.append(point)
    changed = QgsGeometry.fromPolylineXY(replacement)
    if not changed.isGeosValid() or not changed.isSimple():
        raise ValueError(tr('Garis reshape harus sederhana dan tidak memotong dirinya.'))
    union = first.combine(second)
    eps = max(union.area() * 1e-9, 1e-9)
    if first.intersection(second).area() > eps:
        raise ValueError(tr('Cutline lama saling tumpang tindih. Buat ulang cutline otomatis dahulu.'))
    remainder = changed.difference(union)
    if remainder.length() > max(tolerance * 1e-4, 1e-9):
        raise ValueError(tr('Garis reshape harus berada di dalam cakupan dua poligon ini.'))
    all_edges = [polygon_boundary(union), changed, *[other for other in lines if not other.equals(line)]]
    network = QgsGeometry.unaryUnion(all_edges)
    patches = QgsGeometry.polygonize([network]).asGeometryCollection()
    patches = [patch for patch in patches if union.intersects(patch.pointOnSurface())]
    if len(patches) < 2 or abs(sum(part.area() for part in patches) - union.area()) > eps:
        raise ValueError(tr('Sketsa tidak bisa membagi cakupan menjadi poligon yang utuh.'))
    groups = [[], []]
    if len(patches) == 2:
        direct = patches[0].intersection(first).area() + patches[1].intersection(second).area()
        reverse = patches[0].intersection(second).area() + patches[1].intersection(first).area()
        groups = [[patches[0]], [patches[1]]] if direct >= reverse else [[patches[1]], [patches[0]]]
    else:
        for part in patches:
            owner = 0 if part.intersection(first).area() >= part.intersection(second).area() else 1
            groups[owner].append(part)
    result = [QgsGeometry.unaryUnion(parts) for parts in groups]
    if any(part.isEmpty() or not part.isGeosValid() for part in result):
        raise ValueError(tr('Reshape tidak menghasilkan dua sisi yang valid.'))
    if result[0].intersection(result[1]).area() > eps or union.symDifference(result[0].combine(result[1])).area() > eps:
        raise ValueError(tr('Reshape menghasilkan perubahan cakupan total.'))
    for part in result:
        part.convertToMultiType()
    return result


class ReshapeTool(QgsMapToolEmitPoint):
    def __init__(self, canvas, layer, status, error):
        super().__init__(canvas)
        self.layer = layer
        self.status, self.error = status, error
        self.points = []
        self.band = QgsRubberBand(canvas, QgsWkbTypes.GeometryType.LineGeometry)
        self.band.setColor(QColor("#ffca4d"))
        self.band.setWidth(3)
        self.canvasClicked.connect(self.click)

    def reset(self):
        self.points.clear()
        self.band.reset(QgsWkbTypes.GeometryType.LineGeometry)

    def deactivate(self):
        self.reset()
        super().deactivate()

    def click(self, point, button):
        if button == Qt.MouseButton.LeftButton:
            self.points.append(point)
            self.band.addPoint(point)
            return
        if button != Qt.MouseButton.RightButton:
            return
        if len(self.points) < 3:
            self.reset()
            self.status(tr('Klik awal pada sambungan, gambar jalur baru, klik akhir pada sambungan, lalu klik kanan.'))
            return
        try:
            points = [self.toLayerCoordinates(self.layer, p) for p in self.points]
            distance = self.toLayerCoordinates(self.layer, QgsPointXY(self.points[0].x() + self.canvas().mapUnitsPerPixel() * 14,
                                                                    self.points[0].y()))
            tolerance = max(points[0].distance(distance), 1e-10)
            origin = QgsGeometry.fromPointXY(points[0])
            features = [feature for feature in self.layer.getFeatures()
                        if feature.hasGeometry() and feature.geometry().distance(origin) <= tolerance]
            pairs = []
            end = QgsGeometry.fromPointXY(points[-1])
            for i, first in enumerate(features):
                for second in features[i+1:]:
                    intersection = polygon_boundary(first.geometry()).intersection(polygon_boundary(second.geometry()))
                    if intersection.length() > 0 and max(intersection.distance(origin), intersection.distance(end)) <= tolerance:
                        pairs.append((intersection.distance(origin) + intersection.distance(end), first, second))
            if not pairs:
                raise ValueError(tr('Mulai dan akhiri sketsa pada garis yang dipakai bersama oleh dua scene.'))
            _, first, second = min(pairs, key=lambda item: item[0])
            a, b = changed_partition(first.geometry(), second.geometry(), points, tolerance)
            self.layer.beginEditCommand(tr('Reshape batas bersama'))
            try:
                if not self.layer.changeGeometry(first.id(), a) or not self.layer.changeGeometry(second.id(), b):
                    raise RuntimeError(tr('Perubahan kedua poligon gagal diterapkan.'))
                method = self.layer.fields().indexFromName("method")
                if method >= 0:
                    self.layer.changeAttributeValue(first.id(), method, "reshape")
                    self.layer.changeAttributeValue(second.id(), method, "reshape")
                self.layer.endEditCommand()
            except Exception:
                self.layer.destroyEditCommand()
                raise
            self.layer.triggerRepaint()
            self.status(tr('Batas bersama diperbarui. Preview akan dimuat ulang. Simpan edit layer untuk ekspor.'))
        except (ValueError, RuntimeError) as error:
            self.error(str(error))
        finally:
            self.reset()
