
from .i18n import localize_buttons
from pathlib import Path

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import (
    QAction, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QDoubleSpinBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel,
    QLineEdit, QListWidget, QMessageBox, QPushButton, QSpinBox, QVBoxLayout, QWidget,
)
from qgis.core import QgsApplication, QgsCoordinateReferenceSystem, QgsProject, QgsRasterLayer, QgsTask
from qgis.gui import QgsProjectionSelectionWidget

from qgis.core import QgsMessageLog

from .engine import orthorectify
from .picker import GcpPicker
from .fusion import PanDialog, ortho_then_fuse, pansharpen, pansharpen_with_preview, preview_path
from .ties import MatchSettings, MatchingCancelled, generate_tie_points
from .dem_mosaic import MosaicDialog, mosaic
from .standalone_ce90 import standalone_ce90
from .workflow import ProjectDock
from .i18n import choose_language, language, retranslate_widget, tr
from .metric import metric_crs, scene_utm


class OrthoDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Orthorektifikasi Citra Satelit VHR")
        self.setMinimumWidth(580)
        form = QFormLayout(self)
        intro = QLabel(
            "Gunakan citra geometri sensor dengan RPC yang sesuai dan DEM yang mencakup area citra. "
            "Untuk Pléiades, pilih DIM_*.XML dalam folder produk."
        )
        intro.setWordWrap(True)
        form.addRow(intro)
        self.image = self.file_row(form, tr('Citra / DIMAP'), "Citra (*.tif *.tiff *.jp2 *.ntf *.xml *.dim);;Semua file (*)")
        self.rpc = self.file_row(form, tr('RPC tambahan (opsional)'), "RPC (*.rpb *.RPB *.txt *.TXT);;Semua file (*)")
        self.mode = QComboBox()
        self.mode.addItem(tr('Tanpa GCP (RPC + DEM)'), False)
        self.mode.addItem(tr('Dengan GCP/ICP (translasi dan cek RPC)'), True)
        form.addRow(tr('Mode ortho'), self.mode)
        self.report_unit = QComboBox()
        for label, unit in ((tr('Piksel dan meter'), "both"), (tr('Piksel'), "px"), (tr('Meter'), "m"), (tr('Tanpa laporan'), None)):
            self.report_unit.addItem(label, unit)
        self.report_unit.setEnabled(False)
        self.mode.currentIndexChanged.connect(lambda: self.report_unit.setEnabled(bool(self.mode.currentData())))
        form.addRow(tr('Laporan residual TXT'), self.report_unit)
        self.gcp = self.file_row(form, "GCP (CSV)", "CSV (*.csv);;Semua file (*)")
        capture = QPushButton(tr('Tandai GCP pada citra…'))
        self.gcp.parentWidget().layout().addWidget(capture)
        capture.clicked.connect(self.pick_gcps)
        self.gcp.parentWidget().setEnabled(False)
        self.mode.currentIndexChanged.connect(
            lambda: self.gcp.parentWidget().setEnabled(bool(self.mode.currentData()))
        )
        self.gcp.setToolTip("pixel,line,longitude,latitude,height_m. Piksel pusat berbasis nol, WGS 84, tinggi elipsoid.")
        self.dem = self.file_row(form, "DEM", "Raster (*.tif *.tiff *.vrt *.img);;Semua file (*)")
        self.ellipsoid = QCheckBox(tr('Tinggi DEM sudah mengacu pada elipsoid WGS 84'))
        form.addRow(self.ellipsoid)
        self.crs = QgsProjectionSelectionWidget()
        project_crs = QgsProject.instance().crs()
        if metric_crs(project_crs) and project_crs.authid() != "EPSG:3857":
            self.crs.setCrs(project_crs)
        else:
            self.crs.setCrs(QgsCoordinateReferenceSystem())
        form.addRow(tr('CRS keluaran'), self.crs)
        self.resolution = QDoubleSpinBox()
        self.resolution.setDecimals(5)
        self.resolution.setRange(0, 100000)
        self.resolution.setSuffix(" m")
        self.resolution.setSpecialValueText(tr('Otomatis (GDAL)'))
        form.addRow(tr("Ukuran piksel (m)"), self.resolution)
        self.resample = QComboBox()
        for label, method in (("Bilinear", "bilinear"), ("Nearest neighbour", "near"), ("Cubic", "cubic")):
            self.resample.addItem(label, method)
        form.addRow("Resampling", self.resample)
        self.output = self.file_row(form, tr('GeoTIFF keluaran'), "GeoTIFF (*.tif *.tiff)", True)
        controls = localize_buttons(QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel))
        controls.button(QDialogButtonBox.StandardButton.Ok).setText(tr('Jalankan'))
        controls.accepted.connect(self.check_inputs)
        controls.rejected.connect(self.reject)
        form.addRow(controls)

    def file_row(self, form, label, filters, save=False):
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        edit = QLineEdit()
        button = QPushButton(tr('Pilih…'))

        def browse():
            chooser = QFileDialog.getSaveFileName if save else QFileDialog.getOpenFileName
            path, _ = chooser(self, label, edit.text(), filters)
            if path:
                edit.setText(path)

        button.clicked.connect(browse)
        layout.addWidget(edit)
        layout.addWidget(button)
        form.addRow(label, row)
        return edit

    def pick_gcps(self):
        image, rpc = self.image.text().strip(), self.rpc.text().strip()
        if not Path(image).is_file() or (rpc and not Path(rpc).is_file()):
            QMessageBox.warning(self, tr('Pilih citra dahulu'), tr('Pilih citra sumber dan file RPC jika diperlukan.'))
            return
        try:
            picker = GcpPicker(str(Path(image).resolve()), str(Path(rpc).resolve()) if rpc else "", self)
        except Exception as error:
            QMessageBox.warning(self, tr('Pratinjau gagal dibuka'), str(error))
            return
        try:
            if picker.exec() == QDialog.DialogCode.Accepted:
                self.gcp.setText(picker.csv_path)
        finally:
            picker.close_preview()

    def check_inputs(self):
        image, rpc, dem, output = (
            field.text().strip() for field in (self.image, self.rpc, self.dem, self.output)
        )
        gcp = self.gcp.text().strip() if self.mode.currentData() else ""
        crs = self.crs.crs()
        if not metric_crs(crs) and Path(image).is_file():
            try:
                candidate = scene_utm(image, rpc)
                if metric_crs(candidate):
                    self.crs.setCrs(candidate)
                    crs = candidate
            except (RuntimeError, ValueError, OSError, KeyError) as error:
                QgsMessageLog.logMessage(
                    f"Could not suggest an output CRS from the selected image ({type(error).__name__}).",
                    "VHR Orthorunners",
                )
        if not Path(image).is_file() or not Path(dem).is_file() or (rpc and not Path(rpc).is_file()):
            message = tr('Pilih citra, DEM, dan file RPC yang tersedia jika diperlukan.')
        elif self.mode.currentData() and not Path(gcp).is_file():
            message = tr('Pilih file CSV GCP untuk mode Dengan GCP.')
        elif not metric_crs(crs):
            message = tr("Pilih CRS keluaran terproyeksi dengan satuan meter, misalnya zona UTM area citra.")
        elif not output:
            message = tr('Tentukan nama GeoTIFF keluaran.')
        else:
            destination = Path(output).resolve()
            if not destination.suffix:
                destination = destination.with_suffix(".tif")
            if destination.suffix.lower() not in (".tif", ".tiff"):
                message = tr('Gunakan ekstensi .tif atau .tiff untuk keluaran.')
            elif destination.exists() or not destination.parent.is_dir():
                message = tr('Pilih folder yang tersedia dan nama GeoTIFF baru.')
            else:
                self.settings = (
                    str(Path(image).resolve()), str(Path(rpc).resolve()) if rpc else "",
                    str(Path(dem).resolve()), crs.toWkt(), self.resolution.value() or None,
                    self.resample.currentData(), str(destination), self.ellipsoid.isChecked(),
                    str(Path(gcp).resolve()) if gcp else "", self.report_unit.currentData(),
                )
                self.accept()
                return
        QMessageBox.warning(self, tr('Periksa input'), message)


class BatchDialog(QDialog):
    MATCH = 2

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle(tr('Ortho beberapa scene'))
        self.resize(620, 350)
        self.jobs = []
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(tr('Tambahkan setiap scene beserta RPC, DEM, titik, dan nama keluaran masing-masing.')))
        self.items = QListWidget()
        layout.addWidget(self.items)
        self.radius = QSpinBox()
        self.radius.setRange(2, 96)
        self.radius.setValue(24)
        self.radius.setSuffix(" px pratinjau")
        matching = QHBoxLayout()
        layout.addLayout(matching)
        matching.addWidget(QLabel(tr('Radius pencarian tie point')))
        matching.addWidget(self.radius)
        self.settings_button = QPushButton(tr('Parameter matching…'))
        self.settings_button.clicked.connect(self.configure_matching)
        matching.addWidget(self.settings_button)
        self.match_options = MatchSettings()
        matching.addStretch()
        self.match_button = QPushButton(tr('Buat Tie Point Otomatis…'))
        self.match_button.setEnabled(False)
        self.match_button.clicked.connect(self.save_tie_path)
        matching.addWidget(self.match_button)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        for label, handler in ((tr('Tambah scene'), self.add_scene), (tr('Hapus dari antrean'), self.remove_scene)):
            button = QPushButton(label)
            button.clicked.connect(handler)
            actions.addWidget(button)
        actions.addStretch()
        controls = localize_buttons(QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel))
        self.run_button = controls.button(QDialogButtonBox.StandardButton.Ok)
        self.run_button.setText(tr('Jalankan antrean'))
        self.run_button.setEnabled(False)
        controls.accepted.connect(self.accept)
        controls.rejected.connect(self.reject)
        layout.addWidget(controls)

    def add_scene(self):
        dialog = OrthoDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        job = dialog.settings
        if any(other[6] == job[6] for other in self.jobs):
            QMessageBox.warning(self, tr('Periksa keluaran'), tr('Nama GeoTIFF sudah dipakai pada antrean.'))
            return
        self.jobs.append(job)
        self.items.addItem(f"{Path(job[0]).name} → {job[6]}")
        self.run_button.setEnabled(True)
        self.match_button.setEnabled(len({job[0] for job in self.jobs}) >= 2)

    def remove_scene(self):
        index = self.items.currentRow()
        if index >= 0:
            self.items.takeItem(index)
            self.jobs.pop(index)
        self.run_button.setEnabled(bool(self.jobs))
        self.match_button.setEnabled(len({job[0] for job in self.jobs}) >= 2)

    def configure_matching(self):
        dialog = QDialog(self)
        dialog.setWindowTitle(tr('Parameter tie point'))
        form = QFormLayout(dialog)
        description = QLabel("Satuan radius dan kernel mengikuti grid pratinjau. Mulai dari setelan seimbang, lalu periksa jumlah dan sebaran hasil.")
        description.setWordWrap(True)
        form.addRow(description)
        widgets = {}
        for attr, label, low, high, step in (
            ("patch", tr('Ukuran kernel (px, ganjil)'), 7, 31, 2),
            ("minimum", tr('Minimum lolos per pasangan'), 3, 150, 1),
            ("target", tr('Target maksimum per pasangan'), 3, 150, 1),
            ("preview_size", tr('Sisi maksimum pratinjau (px)'), 600, 2400, 100),
            ("correlation", "Korelasi minimum (%)", 50, 99, 1),
            ("ambiguity", "Selisih dua kandidat terbaik (%)", 0, 20, 1),
        ):
            field = QSpinBox(dialog)
            field.setRange(low, high)
            field.setSingleStep(step)
            value = getattr(self.match_options, attr)
            field.setValue(round(value*100) if attr in ("correlation", "ambiguity") else value)
            widgets[attr] = field
            form.addRow(label, field)
        controls = localize_buttons(QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel))
        controls.accepted.connect(dialog.accept)
        controls.rejected.connect(dialog.reject)
        form.addRow(controls)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        values = {attr: field.value() for attr, field in widgets.items()}
        for attr in ("correlation", "ambiguity"):
            values[attr] /= 100
        config = MatchSettings(radius=self.radius.value(), **values)
        try:
            config.validate()
        except ValueError as error:
            QMessageBox.warning(self, tr('Periksa parameter matching'), str(error))
            return
        self.match_options = config

    def save_tie_path(self):
        path, _ = QFileDialog.getSaveFileName(self, tr('Simpan tie point'), "tie_points.csv", "CSV (*.csv)")
        if not path:
            return
        target = Path(path).resolve()
        if not target.suffix:
            target = target.with_suffix(".csv")
        if target.suffix.lower() != ".csv" or target.exists() or not target.parent.is_dir():
            QMessageBox.warning(self, tr('Periksa keluaran'), tr('Pilih nama CSV baru dalam folder yang tersedia.'))
            return
        self.tie_path = str(target)
        self.done(self.MATCH)


class OrthoPlugin:
    def __init__(self, iface):
        self.iface = iface
        self.action = None
        self.pan_action = None
        self.batch_action = None
        self.mosaic_action = None
        self.tasks = set()
        self.active = False
        self.project_dock = None
        self.image_mosaic_dock = None

    def initGui(self):
        self.active = True
        self.action = QAction(QIcon(str(Path(__file__).with_name("icon.svg"))), tr('Proyek VHR Orthorunners'), self.iface.mainWindow())
        self.action.triggered.connect(self.open_project)
        self.iface.addPluginToRasterMenu("VHR Orthorunners", self.action)
        self.iface.addRasterToolBarIcon(self.action)
        self.pan_action = QAction(QIcon(str(Path(__file__).with_name("fusion.svg"))), tr('Pansharpen PAN dan multispektral'), self.iface.mainWindow())
        self.pan_action.triggered.connect(self.open_pansharpen)
        self.iface.addPluginToRasterMenu("VHR Orthorunners", self.pan_action)
        self.iface.addRasterToolBarIcon(self.pan_action)
        self.image_mosaic_action = self.add_product_action("image-mosaic.svg", tr("Mosaik citra mandiri"),
                                                          self.open_image_mosaic)
        self.ce90_action = self.add_product_action("ce90.svg", tr("Uji CE90 mandiri"), self.open_ce90)
        self.batch_action = QAction(QIcon(str(Path(__file__).with_name("batch.svg"))), tr('Ortho beberapa scene dan tie point'), self.iface.mainWindow())
        self.batch_action.triggered.connect(self.open_batch)
        self.iface.addPluginToRasterMenu("VHR Orthorunners", self.batch_action)
        self.mosaic_action = QAction(QIcon(str(Path(__file__).with_name("dem.svg"))), tr('Mosaik DEM'), self.iface.mainWindow())
        self.mosaic_action.triggered.connect(self.open_mosaic)
        self.iface.addPluginToRasterMenu("VHR Orthorunners", self.mosaic_action)
        self.single_action = QAction("Orthorektifikasi satu citra", self.iface.mainWindow())
        self.single_action.triggered.connect(self.open_dialog)
        self.iface.addPluginToRasterMenu("VHR Orthorunners", self.single_action)
        self.help_action = QAction(tr('Bantuan VHR Orthorunners'), self.iface.mainWindow())
        self.help_action.triggered.connect(self.open_help)
        self.iface.addPluginToRasterMenu("VHR Orthorunners", self.help_action)
        self.options_action = QAction(tr("Opsi"), self.iface.mainWindow())
        self.options_action.triggered.connect(self.open_options)
        self.iface.addPluginToRasterMenu("VHR Orthorunners", self.options_action)

    def add_product_action(self, icon, title, handler):
        action = QAction(QIcon(str(Path(__file__).with_name(icon))), title, self.iface.mainWindow())
        action.triggered.connect(handler)
        self.iface.addPluginToRasterMenu("VHR Orthorunners", action)
        self.iface.addRasterToolBarIcon(action)
        return action

    def unload(self):
        self.active = False
        self.iface.removePluginRasterMenu("VHR Orthorunners", self.action)
        self.iface.removeRasterToolBarIcon(self.action)
        self.action.deleteLater()
        for action in (self.pan_action, self.image_mosaic_action, self.ce90_action):
            self.iface.removePluginRasterMenu("VHR Orthorunners", action)
            self.iface.removeRasterToolBarIcon(action)
            action.deleteLater()
        self.iface.removePluginRasterMenu("VHR Orthorunners", self.batch_action)
        self.batch_action.deleteLater()
        self.iface.removePluginRasterMenu("VHR Orthorunners", self.mosaic_action)
        self.mosaic_action.deleteLater()
        self.iface.removePluginRasterMenu("VHR Orthorunners", self.single_action)
        self.single_action.deleteLater()
        self.iface.removePluginRasterMenu("VHR Orthorunners", self.help_action)
        self.help_action.deleteLater()
        self.iface.removePluginRasterMenu("VHR Orthorunners", self.options_action)
        self.options_action.deleteLater()
        for dock in (self.project_dock, self.image_mosaic_dock):
            if dock is not None:
                if dock.live_cutline:
                    dock.live_cutline.stop()
                self.iface.removeDockWidget(dock)
                dock.deleteLater()
        self.project_dock = self.image_mosaic_dock = None
        for task in tuple(self.tasks):
            task.cancel()

    def open_project(self):
        if self.project_dock is None:
            self.ensure_language()
            self.project_dock = ProjectDock(self)
            self.iface.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.project_dock)
        self.project_dock.show()
        self.project_dock.raise_()

    def open_image_mosaic(self):
        if self.image_mosaic_dock is None:
            self.ensure_language()
            self.image_mosaic_dock = ProjectDock(self, standalone=True)
            self.iface.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.image_mosaic_dock)
        self.image_mosaic_dock.show()
        self.image_mosaic_dock.raise_()

    def open_ce90(self):
        self.ensure_language()
        standalone_ce90(self.iface.mainWindow())

    def ensure_language(self):
        if choose_language(self.iface.mainWindow(), first_only=True):
            self.update_language()

    def open_options(self):
        previous = language()
        if choose_language(self.iface.mainWindow()):
            self.update_language()
            if self.image_mosaic_dock is not None:
                retranslate_widget(self.image_mosaic_dock, previous)
                self.image_mosaic_dock.update_color_reference()
            if self.project_dock is not None:
                retranslate_widget(self.project_dock, previous)
                self.project_dock.update_pixel_units()
                self.project_dock.set_clip(self.project_dock.clip)

    def update_language(self):
        for action, label in (
            (self.action, tr('Proyek VHR Orthorunners')),
            (self.pan_action, tr('Pansharpen PAN dan multispektral')),
            (self.image_mosaic_action, tr('Mosaik citra mandiri')),
            (self.ce90_action, tr('Uji CE90 mandiri')),
            (self.batch_action, tr('Ortho beberapa scene dan tie point')),
            (self.mosaic_action, tr('Mosaik DEM')),
            (self.single_action, tr('Ortorektifikasi satu citra')),
            (self.help_action, tr('Bantuan VHR Orthorunners')),
            (self.options_action, tr('Opsi')),
        ):
            action.setText(tr(label))

    def open_help(self):
        self.open_project()
        self.project_dock.help()

    def open_dialog(self):
        self.ensure_language()
        dialog = OrthoDialog(self.iface.mainWindow())
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        settings = dialog.settings
        self.start_task("Orthorektifikasi", settings[0], settings[6],
                        lambda progress: orthorectify(settings, progress))

    def open_batch(self):
        self.ensure_language()
        dialog = BatchDialog(self.iface.mainWindow())
        result = dialog.exec()
        jobs = tuple(dialog.jobs)
        if result == BatchDialog.MATCH:
            from dataclasses import replace
            config = replace(dialog.match_options, radius=dialog.radius.value())
            self.start_matching(jobs, dialog.tie_path, config)
            return
        if result != QDialog.DialogCode.Accepted or not jobs:
            return
        outputs = []
        failures = []

        def run(task):
            for index, settings in enumerate(jobs):
                if task.isCanceled():
                    break

                def progress(fraction, message, data):
                    task.setProgress(100.0 * (index + fraction) / len(jobs))
                    return not task.isCanceled()

                try:
                    if orthorectify(settings, progress):
                        outputs.append(settings[6])
                except Exception as error:
                    if not task.isCanceled():
                        failures.append(f"{Path(settings[0]).name}: {error}")
            return True

        def finished(error, complete=None):
            self.tasks.discard(task)
            if not self.active:
                return
            for output in outputs:
                layer = QgsRasterLayer(output, Path(output).stem)
                if layer.isValid():
                    QgsProject.instance().addMapLayer(layer)
            status = f"{len(outputs)}/{len(jobs)} scene menghasilkan GeoTIFF."
            if error:
                failures.append(str(error))
            if failures:
                QMessageBox.warning(self.iface.mainWindow(), tr('Hasil antrean ortho'), status + "\n\n" + "\n".join(failures))
            elif task.isCanceled():
                self.iface.messageBar().pushWarning(tr('Antrean dihentikan'), status)
            else:
                self.iface.messageBar().pushSuccess(tr('Antrean ortho selesai'), status)

        task = QgsTask.fromFunction(tr('Ortho beberapa scene'), run, on_finished=finished)
        self.tasks.add(task)
        QgsApplication.taskManager().addTask(task)

    def start_matching(self, jobs, target, radius):
        def run(task):
            def progress(fraction):
                task.setProgress(fraction * 100.0)
                return not task.isCanceled()
            try:
                return generate_tie_points(jobs, target, radius, progress)
            except MatchingCancelled:
                return None

        def finished(error, result=None):
            self.tasks.discard(task)
            if not self.active:
                return
            if error and not task.isCanceled():
                QMessageBox.warning(self.iface.mainWindow(), tr('Tie point gagal'), str(error))
            elif result:
                count, pairs, skipped = result
                message = f"{count} tie point dari {pairs} pasangan scene.\n{target}"
                if skipped:
                    message += "\n\nPasangan yang dilewati:\n" + "\n".join(skipped[:10])
                QMessageBox.information(self.iface.mainWindow(), tr('Tie point selesai'), message)

        task = QgsTask.fromFunction(tr('Pencocokan tie point antarscene'), run, on_finished=finished)
        self.tasks.add(task)
        QgsApplication.taskManager().addTask(task)

    def open_mosaic(self, on_success=None):
        self.ensure_language()
        dialog = MosaicDialog(self.iface.mainWindow(), OrthoDialog.file_row)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        settings = dialog.settings
        self.start_task(tr('Mosaik DEM'), settings[0][0], settings[1],
                        lambda progress: mosaic(settings, progress), on_success=on_success)

    def open_pansharpen(self):
        self.ensure_language()
        dialog = PanDialog(self.iface.mainWindow(), OrthoDialog.file_row)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        settings = dialog.settings
        if dialog.auto:
            process = ortho_then_fuse
        elif settings[3]:
            process = pansharpen_with_preview
        else:
            process = pansharpen
        display = str(preview_path(settings[4])) if settings[3] else settings[4]
        self.start_task("Pansharpen", settings[0], display, lambda progress: process(settings, progress))

    def start_task(self, label, source, output, process, add_layer=True, on_success=None):
        def run(task):
            def progress(fraction, message, data):
                if label == "Pansharpen" and message:
                    QgsMessageLog.logMessage(f"{Path(source).name} | {message}", "VHR Orthorunners")
                task.setProgress(fraction * 100.0)
                return not task.isCanceled()
            return process(progress)

        def finished(error, complete=None):
            self.tasks.discard(task)
            if not self.active or (task.isCanceled() and not complete):
                return
            bar = self.iface.messageBar()
            if error:
                bar.pushCritical(f"{label} gagal", str(error))
            elif complete:
                if callable(on_success):
                    on_success(output)
                if not add_layer:
                    bar.pushSuccess(f"{label} selesai", f"{Path(output).name} siap dipilih sebagai input ortho.")
                    return
                layer = QgsRasterLayer(output, Path(output).stem)
                if layer.isValid():
                    QgsProject.instance().addMapLayer(layer)
                    bar.pushSuccess(f"{label} selesai", Path(output).name)
                else:
                    bar.pushWarning("GeoTIFF tersimpan", f"QGIS gagal memuat {output}")

        task = QgsTask.fromFunction(
            f"{label} {Path(source).name}", run, on_finished=finished
        )
        self.tasks.add(task)
        QgsApplication.taskManager().addTask(task)
