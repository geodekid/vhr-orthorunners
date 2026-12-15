"""Live, downsampled MS preview driven by the QGIS cutline edit buffer."""

from .i18n import tr

from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from qgis.PyQt.QtCore import QObject, QTimer
from qgis.PyQt.QtGui import QColor
from qgis.core import QgsApplication, QgsCoordinateTransform, QgsFillSymbol, QgsGeometry, QgsProject, QgsRasterLayer, QgsSingleSymbolRenderer, QgsTask, QgsWkbTypes
from qgis.gui import QgsRubberBand
from qgis.core import QgsMessageLog

from .image_mosaic import render_mosaic
from .reshape import ReshapeTool, line_parts, polygon_boundary


class LiveCutline(QObject):
    def __init__(self, dock, layer, sources, preview_sources, cutlines, blend, balance, order,
                 kind="ms", preview_orders=None):
        super().__init__(dock)
        self.dock, self.layer = dock, layer
        self.sources, self.preview_sources, self.cutlines = sources, preview_sources, cutlines
        self.kind = kind
        self.preview_orders = preview_orders
        self.canvas = dock.plugin.iface.mapCanvas()
        self.previous_tool = self.canvas.mapTool()
        self.tool = ReshapeTool(self.canvas, layer, dock.status.setText, dock.warn)
        self.boundary = QgsRubberBand(self.canvas, QgsWkbTypes.GeometryType.LineGeometry)
        self.boundary.setColor(QColor("#39d9e2"))
        self.boundary.setWidth(2)
        self.blend, self.balance, self.order = blend, balance, order
        self.folder = TemporaryDirectory(prefix="ortho_ms_live_", ignore_cleanup_errors=True)
        self.task = None
        self.preview = None
        self.shown_path = None
        self.revision = 0
        self.open = True
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.render)
        self.signals = (layer.geometryChanged, layer.featureAdded, layer.featureDeleted, layer.attributeValueChanged)
        for signal in self.signals:
            signal.connect(self.queue)
        layer.editingStopped.connect(self.stop)
        project = QgsProject.instance()
        root = project.layerTreeRoot()
        node = root.findLayer(layer.id())
        if node:
            copy = node.clone()
            root.insertChildNode(0, copy)
            node.parent().removeChildNode(node)
            copy.setItemVisibilityChecked(True)
        self.original_renderer = layer.renderer().clone()
        layer.setRenderer(QgsSingleSymbolRenderer(QgsFillSymbol.createSimple({"style": "no", "outline_style": "no"})))
        layer.triggerRepaint()
        if self.kind == "pan":
            self.canvas.extentsChanged.connect(self.queue)
        self.queue()
        self.activate()

    def activate(self):
        self.canvas.setMapTool(self.tool)

    def queue(self, *_):
        if self.open:
            self.revision += 1
            self.timer.start(250)

    def render(self):
        if self.task is not None or not self.open:
            return
        edited = tuple((feature["source"], feature.geometry().asWkt())
                       for feature in self.layer.getFeatures() if feature.hasGeometry())
        boundaries = [polygon_boundary(QgsGeometry.fromWkt(wkt)) for _, wkt in edited]
        shared = [QgsGeometry.fromPolylineXY(part) for i, first in enumerate(boundaries)
                  for second in boundaries[i+1:] for part in line_parts(first.intersection(second))]
        self.boundary.reset(QgsWkbTypes.GeometryType.LineGeometry)
        if shared:
            self.boundary.setToGeometry(QgsGeometry.unaryUnion(shared), self.layer)
        extent = None
        if self.kind == "pan":
            transform = QgsCoordinateTransform(self.canvas.mapSettings().destinationCrs(), self.layer.crs(),
                                               QgsProject.instance())
            try:
                area = transform.transformBoundingBox(self.canvas.extent())
                extent = area.xMinimum(), area.yMinimum(), area.xMaximum(), area.yMaximum()
            except RuntimeError as error:
                QgsMessageLog.logMessage(
                    f"Preview extent transform failed ({type(error).__name__}). Using full coverage.",
                    "VHR Orthorunners",
                )
        revision = self.revision
        output = str(Path(self.folder.name) / f"{uuid4().hex}.tif")

        def run(task):
            return render_mosaic(self.sources, self.cutlines, output, self.blend, True,
                                 lambda part, *_: not task.isCanceled(), self.balance,
                                 self.order if self.kind == "ms" else "", self.preview_sources, edited, extent,
                                 self.preview_orders)

        def finish(error, result=None):
            self.dock.plugin.tasks.discard(task)
            self.task = None
            if not self.open:
                self.folder.cleanup()
                return
            if result and revision == self.revision:
                self.show_preview(output)
            else:
                Path(output).unlink(missing_ok=True)
            if error and revision == self.revision:
                self.dock.status.setText(f"Preview {self.kind.upper()} gagal: {error}")
            if revision != self.revision:
                self.timer.start(0)

        task = QgsTask.fromFunction(f"Preview cutline {self.kind.upper()}", run, on_finished=finish)
        self.task = task
        self.dock.plugin.tasks.add(task)
        QgsApplication.taskManager().addTask(task)

    def show_preview(self, path):
        preview = QgsRasterLayer(path, f"Preview reshape · {self.kind.upper()}")
        if not preview.isValid():
            return
        project = QgsProject.instance()
        root = project.layerTreeRoot()
        node = root.findLayer(self.layer.id())
        if node is None:
            self.stop()
            return
        group = node.parent()
        project.addMapLayer(preview, False)
        group.insertLayer(group.children().index(node) + 1, preview)
        if self.preview:
            project.removeMapLayer(self.preview)
            try:
                Path(self.shown_path).unlink(missing_ok=True)
            except OSError as error:
                QgsMessageLog.logMessage(
                    f"Could not remove the previous preview ({type(error).__name__}).",
                    "VHR Orthorunners",
                )
        self.preview, self.shown_path = preview.id(), path
        self.dock.status.setText(tr('Preview diperbarui. Sketsa batas baru dengan klik, lalu klik kanan. Simpan edit layer untuk ekspor.'))

    def stop(self):
        if not self.open:
            return
        self.open = False
        self.timer.stop()
        for signal in self.signals:
            signal.disconnect(self.queue)
        self.layer.editingStopped.disconnect(self.stop)
        project = QgsProject.instance()
        if self.kind == "pan":
            self.canvas.extentsChanged.disconnect(self.queue)
        if self.canvas.mapTool() == self.tool:
            if self.previous_tool is None:
                self.canvas.unsetMapTool(self.tool)
            else:
                self.canvas.setMapTool(self.previous_tool)
        self.boundary.reset(QgsWkbTypes.GeometryType.LineGeometry)
        self.canvas.scene().removeItem(self.boundary)
        self.canvas.scene().removeItem(self.tool.band)
        self.layer.setRenderer(self.original_renderer)
        self.layer.triggerRepaint()
        if self.preview:
            project.removeMapLayer(self.preview)
        if self.task:
            self.task.cancel()
        else:
            self.folder.cleanup()
