"""Project panel for multi-scene orthorectification."""

from .i18n import localize_buttons

import csv
import json
import re
from pathlib import Path
from uuid import uuid4

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDockWidget, QDoubleSpinBox,
    QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QMessageBox, QPushButton, QScrollArea, QSpinBox, QTabWidget, QTextBrowser, QVBoxLayout, QWidget,
)
from qgis.core import (
    QgsApplication, QgsCoordinateReferenceSystem, QgsFeature, QgsGeometry, QgsMarkerSymbol, QgsPointXY,
    QgsProject, QgsRasterLayer, QgsRectangle, QgsTask, QgsVectorLayer,
)
from qgis.gui import QgsProjectionSelectionWidget
from qgis.core import QgsMessageLog

from .accuracy import AccuracyDialog, independent_points
from .block import solve_block, transfer_shift
from .clip import ClipDialog, measured_points, polygon_shapefile
from .engine import orthorectify
from .feather import export_bands
from .fusion import pansharpen
from .image_mosaic import create_cutlines, render_mosaic
from .live_cutline import LiveCutline
from .i18n import language, tr
from .metric import metric_crs, scene_utm
from .output_dialogs import BandOrderDialog, OutputNames, choose_output
from .project_report import build_report
from .picker import GcpPicker
from .tie_editor import TieEditor
from .ties import MatchSettings, MatchingCancelled, RpcScene, generate_tie_points


RASTER = "Raster (*.tif *.tiff *.xml *.dim *.jp2 *.ntf *.vrt *.img);;Semua file (*)"
CSV = "CSV (*.csv);;Semua file (*)"
PROJECT = "Proyek VHR Orthorunners (*.json)"
FIELDS = (
    ("name", "Nama scene", ""), ("pan", "PAN / DIMAP", RASTER),
    ("pan_rpc", "RPC PAN (jika terpisah)", "RPC (*.rpb *.txt *.rpc);;Semua file (*)"),
    ("pan_gcp", "Pengamatan PAN (CSV)", CSV), ("ms", "MS / DIMAP", RASTER),
    ("ms_rpc", "RPC MS (jika terpisah)", "RPC (*.rpb *.txt *.rpc);;Semua file (*)"),
    ("ms_gcp", "Pengamatan MS (CSV)", CSV),
)


def output_stem(scene):
    name = re.sub(r"[^\w.-]+", "_", scene["name"]).strip("._")[:48]
    return f"{scene['id']}_{name}" if name else scene["id"]


def file_row(parent, form, label, filters="", folder=False):
    edit = QLineEdit()
    if not filters and not folder:
        form.addRow(label, edit)
        return edit
    row = QWidget()
    layout = QHBoxLayout(row)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.addWidget(edit)
    button = QPushButton(tr('Pilih…'))
    layout.addWidget(button)

    def choose():
        if folder:
            path = QFileDialog.getExistingDirectory(parent, label, edit.text())
        else:
            path, _ = QFileDialog.getOpenFileName(parent, label, edit.text(), filters)
        if path:
            edit.setText(path)

    button.clicked.connect(choose)
    form.addRow(label, row)
    return edit


def number(form, label, low, high, value, decimals=0):
    field = QDoubleSpinBox() if decimals else QSpinBox()
    if decimals:
        field.setDecimals(decimals)
    field.setRange(low, high)
    field.setValue(value)
    form.addRow(label, field)
    return field


class SceneDialog(QDialog):
    def __init__(self, parent, values):
        super().__init__(parent)
        self.setWindowTitle(tr('Data scene'))
        self.resize(720, 260)
        form = QFormLayout(self)
        self.fields = {}
        for key, label, filters in FIELDS:
            self.fields[key] = file_row(self, form, label, filters)
            self.fields[key].setText(values.get(key, ""))
        self.reference = QComboBox()
        self.reference.addItem(tr('PAN (gunakan MS jika PAN kosong)'), "pan")
        self.reference.addItem("MS", "ms")
        self.reference.setCurrentIndex(max(0, self.reference.findData(values.get("reference", "pan"))))
        form.addRow(tr('Referensi matching dan blok'), self.reference)
        buttons = localize_buttons(QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel))
        buttons.accepted.connect(self.validate)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def validate(self):
        values = {key: field.text().strip() for key, field in self.fields.items()}
        if not (values["pan"] or values["ms"]):
            QMessageBox.warning(self, tr('Data scene'), tr('Pilih PAN, MS, atau keduanya.'))
            return
        for key, value in values.items():
            if key != "name" and value:
                if not Path(value).is_file():
                    QMessageBox.warning(self, tr('Data scene'), f"File tidak tersedia: {value}")
                    return
                values[key] = str(Path(value).resolve())
        values["name"] = values["name"] or Path(values["pan"] or values["ms"]).stem
        values["reference"] = self.reference.currentData() if values["ms"] else "pan"
        self.values = values
        self.accept()


class ProjectDock(QDockWidget):
    def __init__(self, plugin, standalone=False):
        super().__init__(tr('Proyek VHR Orthorunners'), plugin.iface.mainWindow())
        self.setObjectName("OrthoVhrProject")
        self.plugin = plugin
        self.scenes = []
        self.results = {}
        self.prepared_bands = {}
        self.mosaic_omissions = {}
        self.shifts = {}
        self.model_signature = None
        self.task = None
        self.project_file = ""
        self.clip = ""
        self.live_cutline = None
        self.control_layers = []
        panel = QWidget()
        outer = QVBoxLayout(panel)
        self.setWidget(panel)
        self.tabs = QTabWidget()
        outer.addWidget(self.tabs)

        project = self.tab(tr('1 Proyek'))
        self.buttons(project, (tr('Buka proyek…'), self.load), (tr('Simpan proyek…'), self.save),
                     (tr('Opsi'), plugin.open_options), (tr('Bantuan'), self.help))
        project = self.section(project, tr('1.1 Siapkan scene dan DEM'))
        form = QFormLayout()
        project.addLayout(form)
        self.folder = file_row(self, form, tr('Folder keluaran'), folder=True)
        self.dem = file_row(self, form, "DEM", RASTER)
        self.ellipsoid = QCheckBox(tr('Tinggi DEM terhadap elipsoid WGS 84'))
        form.addRow(self.ellipsoid)
        self.crs = QgsProjectionSelectionWidget()
        crs = QgsProject.instance().crs()
        if metric_crs(crs) and crs.authid() != "EPSG:3857":
            self.crs.setCrs(crs)
        else:
            self.crs.setCrs(QgsCoordinateReferenceSystem())
        form.addRow(tr('CRS ortho (meter)'), self.crs)
        self.resample = QComboBox()
        for name, value in (("Bilinear", "bilinear"), ("Cubic", "cubic"), ("Nearest", "near")):
            self.resample.addItem(name, value)
        form.addRow("Resampling", self.resample)
        self.pan_resolution = number(form, tr('Ukuran piksel PAN (0 = otomatis)'), 0, 100000, 0, 5)
        self.ms_resolution = number(form, tr('Ukuran piksel MS (0 = otomatis)'), 0, 100000, 0, 5)
        self.crs.crsChanged.connect(self.update_pixel_units)
        self.update_pixel_units()
        self.zero_nodata = QCheckBox(tr('Gunakan nilai 0 sebagai NoData citra'))
        form.addRow(self.zero_nodata)
        self.buttons(project, (tr('Mosaik DEM…'), lambda: plugin.open_mosaic(self.dem.setText)))
        self.items = QListWidget()
        project.addWidget(self.items)
        self.buttons(project, (tr('Tambah scene…'), lambda: self.edit_scene(True)),
                     ("Edit…", lambda: self.edit_scene(False)), (tr('Keluarkan'), self.remove_scene))
        self.buttons(project, (tr('Tampilkan cakupan scene'), self.overview))
        self.buttons(project, (tr('Simpan laporan proyek…'), self.project_report))

        points = self.tab(tr('2 Titik dan model'))
        entry = self.section(points, tr('2.1 Masukkan pengamatan'))
        form = QFormLayout()
        entry.addLayout(form)
        self.survey = file_row(self, form, tr('Daftar XYZ survei'), "Titik (*.csv *.txt *.xyz *.tsv);;Semua file (*)")
        self.survey_crs = QgsProjectionSelectionWidget()
        self.survey_crs.setCrs(QgsCoordinateReferenceSystem("EPSG:32748"))
        form.addRow(tr('CRS survei'), self.survey_crs)
        self.mode = QComboBox()
        self.mode.addItem(tr('Tanpa GCP (ICP opsional)'), False)
        self.mode.addItem(tr('Dengan GCP'), True)
        form.addRow("Mode", self.mode)
        self.report = QComboBox()
        for label, data in ((tr('Piksel dan meter'), "both"), (tr('Piksel'), "px"), (tr('Meter'), "m"), (tr('Tanpa TXT'), None)):
            self.report.addItem(label, data)
        form.addRow(tr('Laporan titik'), self.report)
        self.point_scene = QComboBox()
        self.point_scene.setProperty("vhr_dynamic", True)
        form.addRow(tr('Scene pengamatan'), self.point_scene)
        self.buttons(entry, (tr('Tandai PAN…'), lambda: self.pick("pan")), (tr('Tandai MS…'), lambda: self.pick("ms")))
        points = self.section(points, tr('2.2 Model dan pemeriksaan'))
        form = QFormLayout()
        points.addLayout(form)
        self.ties = file_row(self, form, tr('CSV tie point'), CSV)
        tie_controls = QWidget()
        tie_row = QHBoxLayout(tie_controls)
        tie_row.setContentsMargins(0, 0, 0, 0)
        for label, existing in ((tr("Buat tie point manual"), False), (tr("Edit CSV tie point"), True)):
            button = QPushButton(label)
            button.clicked.connect(lambda checked=False, existing=existing: self.edit_ties(existing))
            tie_row.addWidget(button)
        form.addRow(tie_controls)
        self.radius = number(form, tr('Radius pencarian (px pratinjau)'), 2, 96, 24)
        self.score = number(form, tr('Korelasi minimum'), 0.50, 0.99, 0.75, 2)
        self.target = number(form, tr('Target titik per pasangan'), 5, 150, 40)
        self.buttons(points, (tr('Cari tie point'), self.match), (tr('Hitung model blok'), self.adjust))
        self.buttons(points, (tr('Tampilkan sebaran tie point'), self.show_ties))
        self.buttons(points, (tr('Sebaran GCP dan ICP'), self.show_control),
                     (tr('Uji CE90 produk…'), self.test_accuracy))
        self.model = QLabel(tr('CSV tie point opsional untuk scene tanpa overlap.'))
        self.model.setWordWrap(True)
        points.addWidget(self.model)
        points.addStretch()

        products = self.tab(tr('3 Produk'))
        clip_group = self.section(products, tr('3.1 Area klip'))
        self.buttons(clip_group, (tr('Gambar / lihat area clip…'), self.select_clip),
                     (tr('Clip dari SHP…'), self.import_clip))
        self.clip_status = QLabel(tr('Area ortho: seluruh cakupan scene'))
        clip_group.addWidget(self.clip_status)
        production = self.section(products, tr('3.2 Ortho dan fusi'))
        self.buttons(production, (tr('Ortho PAN dan MS'), self.ortho), (tr('Pansharpen hasil ortho'), self.fuse))
        bands = self.section(products, tr('3.3 Ekspor dan susun band'))
        self.buttons(bands, (tr('Ekspor dan susun band…'), lambda: self.product_band_export(False)),
                     (tr('Siapkan band untuk mosaik…'), lambda: self.product_band_export(True)))
        self.buttons(bands, (tr('Gunakan kembali raster asli untuk mosaik…'), self.restore_original_bands))
        band_help = QLabel(tr('Ekspor band untuk produk tunggal. Siapkan band per scene untuk menentukan raster yang dipakai di tahap Mosaik.'))
        band_help.setWordWrap(True)
        bands.addWidget(band_help)
        self.normalize_pan = QCheckBox(tr('Normalisasi intensitas PAN saat pansharpen'))
        production.addWidget(self.normalize_pan)
        self.products = QListWidget()
        products.addWidget(self.products)

        mosaic = self.tab(tr('4 Mosaik'))
        sources = self.section(mosaic, tr('4.1 Sumber dan cutline'))
        form = QFormLayout()
        sources.addLayout(form)
        if standalone:
            import_sources = QPushButton(tr("Pilih GeoTIFF sumber"))
            import_sources.clicked.connect(self.load_mosaic_files)
            form.addRow(import_sources)
        self.mosaic_kind = QComboBox()
        for name, key in ((tr('Hasil pansharpen'), "fusi"), (tr('Ortho PAN'), "pan"), (tr('Ortho MS'), "ms")):
            if not standalone or key == 'fusi':
                self.mosaic_kind.addItem(name, key)
        if not standalone:
            form.addRow(tr('Produk sumber'), self.mosaic_kind)
        self.mosaic_items = QListWidget()
        self.mosaic_items.setMaximumHeight(115)
        form.addRow(tr('Scene dalam mosaik'), self.mosaic_items)
        self.mosaic_kind.currentIndexChanged.connect(self.refresh_mosaic)
        self.mosaic_items.itemChanged.connect(self.update_mosaic_selection)
        self.cutlines = file_row(self, form, tr('Cutline yang digunakan'), "GeoPackage (*.gpkg)")
        self.content_aware = QCheckBox(tr('Cari beda piksel minimum untuk dua scene'))
        self.content_aware.setChecked(True)
        form.addRow(self.content_aware)
        self.blend = number(form, tr('Radius blending cutline (px produk)'), 0, 250, 64)
        self.band_order = QLineEdit()
        self.band_order.setPlaceholderText(tr('Mis. 3,2,1 untuk Red, Green, Blue'))
        self.buttons(sources, (tr('Buat cutline'), self.make_cutlines), (tr('Buka di QGIS'), self.open_cutlines))
        editing = self.section(mosaic, tr('4.2 Edit cutline'))
        if standalone:
            self.buttons(editing, (tr("Reshape citra sumber"), lambda: self.start_live_cutline("fusi")),
                         (tr("Simpan cutline"), self.save_cutline_edits))
        else:
            self.buttons(editing, ("Reshape · MS", lambda: self.start_live_cutline("ms")),
                         ("Reshape · PAN", lambda: self.start_live_cutline("pan")),
                         (tr('Simpan cutline'), self.save_cutline_edits))
        color = self.section(mosaic, tr('4.3 Penyeimbangan warna'))
        color_form = QFormLayout()
        color.addLayout(color_form)
        self.balance = QCheckBox(tr('Seimbangkan warna dari overlap'))
        self.balance.setChecked(True)
        color_form.addRow(self.balance)
        self.balance_strength = QSpinBox()
        self.balance_strength.setRange(0, 100)
        self.balance_strength.setValue(100)
        self.balance_strength.setSuffix(" %")
        color_form.addRow(tr('Kekuatan koreksi'), self.balance_strength)
        self.balance_reference = QLineEdit()
        self.balance_reference.setReadOnly(True)
        color_form.addRow(tr('Scene acuan warna'), self.balance_reference)
        self.balance_source = ""
        self.balance_target = QComboBox()
        self.balance_target.addItem(tr("Seimbangkan ke tengah"), "midpoint")
        self.balance_target.addItem(tr("Ikuti scene acuan"), "reference")
        color_form.addRow(tr("Target penyeimbangan"), self.balance_target)
        self.balance_reference_button = QPushButton(tr("Pilih scene acuan"))
        self.balance_reference_button.clicked.connect(self.choose_color_reference)
        color.addWidget(self.balance_reference_button)
        self.balance_target.currentIndexChanged.connect(self.update_color_reference)
        self.update_color_reference()
        note = QLabel(tr('Samakan kanal RGB setiap scene pada tahap Produk. Periksa warna pada preview mosaik sebelum ekspor.'))
        note.setWordWrap(True)
        color.addWidget(note)
        output = self.section(mosaic, tr('4.4 Preview dan ekspor'))
        export_form = QFormLayout()
        output.addLayout(export_form)
        export_form.addRow(tr("Urutan band ekspor"), self.band_order)
        self.mosaic_overviews = QCheckBox(tr("Buat piramida internal GeoTIFF"))
        self.mosaic_overviews.setChecked(True)
        export_form.addRow(self.mosaic_overviews)
        self.buttons(output, (tr('Lihat dan susun band mosaik…'), self.configure_mosaic_bands))
        self.buttons(output, (tr('Preview mosaik'), lambda: self.render(True)), (tr('Ekspor mosaik'), lambda: self.render(False)))
        self.buttons(output, (tr('Ekspor ulang band GeoTIFF…'), self.reorder_export))
        instructions = QLabel(tr('Reshape: mulai dan akhiri pada garis sian yang sama, lalu klik kanan. Kosongkan urutan band untuk mempertahankan susunan asli.'))
        instructions.setWordWrap(True)
        mosaic.addWidget(instructions)
        mosaic.addStretch()

        self.status = QLabel()
        self.status.setWordWrap(True)
        outer.addWidget(self.status)
        self.cancel = QPushButton(tr('Batalkan proses'))
        self.cancel.setEnabled(False)
        self.cancel.clicked.connect(self.cancel_task)
        outer.addWidget(self.cancel)
        if standalone:
            self.setWindowTitle(tr("Mosaik citra mandiri"))
            for index in range(self.tabs.count() - 1):
                self.tabs.setTabVisible(index, False)
            self.tabs.setCurrentIndex(self.tabs.count() - 1)
        self.refresh()

    def tab(self, title):
        page = QWidget()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(page)
        self.tabs.addTab(scroll, tr(title))
        return QVBoxLayout(page)

    def update_pixel_units(self):
        valid = metric_crs(self.crs.crs())
        for field in (self.pan_resolution, self.ms_resolution):
            field.setSuffix(" m")
            field.setEnabled(valid)
            field.setToolTip(tr("Ukuran piksel dalam meter. Gunakan 0 untuk otomatis.") if valid
                             else tr("Pilih CRS keluaran terproyeksi dengan satuan meter, misalnya zona UTM area citra."))

    def section(self, parent, title):
        group = QGroupBox(tr(title))
        parent.addWidget(group)
        return QVBoxLayout(group)

    def help(self):
        dialog = QDialog(self)
        dialog.setWindowTitle(tr('Panduan VHR Orthorunners'))
        dialog.resize(760, 650)
        layout = QVBoxLayout(dialog)
        reader = QTextBrowser(dialog)
        filename = "README_EN.md" if language() == "en" else "README.md"
        reader.setMarkdown(Path(__file__).with_name(filename).read_text(encoding="utf-8-sig"))
        layout.addWidget(reader)
        button = localize_buttons(QDialogButtonBox(QDialogButtonBox.StandardButton.Close))
        button.rejected.connect(dialog.reject)
        layout.addWidget(button)
        dialog.exec()

    def buttons(self, parent, *actions):
        row = QHBoxLayout()
        parent.addLayout(row)
        for name, handler in actions:
            button = QPushButton(tr(name))
            button.clicked.connect(handler)
            row.addWidget(button)
        row.addStretch()

    def refresh(self):
        index = max(self.items.currentRow(), self.point_scene.currentIndex(), 0)
        self.items.clear()
        self.point_scene.clear()
        self.products.clear()
        for scene in self.scenes:
            components = " + ".join(kind.upper() for kind in ("pan", "ms") if scene.get(kind))
            self.items.addItem(f"{scene['name']} | {components}")
            self.point_scene.addItem(scene["name"])
            for label, path in self.results.get(scene["id"], {}).items():
                self.products.addItem(f"{scene['name']} | {label.upper()} | {path}")
                prepared = self.prepared_product(scene["id"], label)
                if prepared:
                    self.products.addItem(f"    Mosaik {label.upper()} | Band {prepared['order']} | {prepared['path']}")
        self.items.setCurrentRow(min(index, len(self.scenes) - 1))
        self.point_scene.setCurrentIndex(min(index, len(self.scenes) - 1))
        self.refresh_mosaic()

    def refresh_mosaic(self):
        self.mosaic_items.blockSignals(True)
        self.mosaic_items.clear()
        key = self.mosaic_kind.currentData()
        omitted = self.mosaic_omissions.get(key, [])
        for scene in self.scenes:
            identifier = scene["id"]
            path = self.product_for_mosaic(identifier, key)
            prepared = self.prepared_product(identifier, key)
            if path and (prepared or Path(path).is_file()):
                text = f'{scene['name']}{tr(' · Band siap ')}{prepared['order']}' if prepared else scene["name"]
                if prepared and not Path(path).is_file():
                    text += tr(' · file hilang')
                item = QListWidgetItem(text)
                item.setToolTip(path)
                item.setData(Qt.ItemDataRole.UserRole, identifier)
                item.setCheckState(Qt.CheckState.Unchecked if identifier in omitted else Qt.CheckState.Checked)
                self.mosaic_items.addItem(item)
        self.mosaic_items.blockSignals(False)

    def update_mosaic_selection(self, item):
        identifier = item.data(Qt.ItemDataRole.UserRole)
        current = set(self.mosaic_omissions.get(self.mosaic_kind.currentData(), []))
        if item.checkState() == Qt.CheckState.Checked:
            current.discard(identifier)
        else:
            current.add(identifier)
        self.mosaic_omissions[self.mosaic_kind.currentData()] = sorted(current)

    def edit_scene(self, create):
        index = self.items.currentRow()
        if not create and index < 0:
            return
        dialog = SceneDialog(self, {} if create else self.scenes[index])
        if dialog.exec() == QDialog.DialogCode.Accepted:
            if create:
                self.scenes.append({"id": uuid4().hex[:8], **dialog.values})
            else:
                scene_id = self.scenes[index]["id"]
                self.scenes[index] = {"id": scene_id, **dialog.values}
                self.results.pop(scene_id, None)
            self.suggest_output_crs()
            self.refresh()

    def suggest_output_crs(self):
        if metric_crs(self.crs.crs()):
            return
        for scene in self.scenes:
            for kind in ("pan", "ms"):
                if scene.get(kind):
                    try:
                        candidate = scene_utm(scene[kind], scene.get(kind + "_rpc", ""))
                    except (RuntimeError, ValueError, OSError, KeyError) as error:
                        QgsMessageLog.logMessage(
                            f"Could not suggest an output CRS from a {kind.upper()} input ({type(error).__name__}).",
                            "VHR Orthorunners",
                        )
                    else:
                        if metric_crs(candidate):
                            self.crs.setCrs(candidate)
                            self.status.setText(tr("CRS ortho dipilih dari lokasi scene pertama: {crs}").format(crs=candidate.authid()))
                            return

    def remove_scene(self):
        index = self.items.currentRow()
        if index >= 0:
            removed = self.scenes.pop(index)["id"]
            self.results.pop(removed, None)
            self.prepared_bands.pop(removed, None)
            self.refresh()

    def pick(self, kind):
        index = self.point_scene.currentIndex()
        if index < 0 or not self.scenes[index].get(kind):
            self.warn(tr('Pilih scene yang memiliki ') + kind.upper() + ".")
            return
        scene = self.scenes[index]
        try:
            picker = GcpPicker(scene[kind], scene[kind + "_rpc"], self)
        except Exception as error:
            self.warn(str(error))
            return
        try:
            picker.ground_crs.setCrs(self.survey_crs.crs())
            if self.survey.text().strip():
                picker.load_survey_file(self.survey.text().strip())
            if scene.get(kind + "_gcp"):
                try:
                    picker.restore_observations(scene[kind + "_gcp"])
                except (OSError, ValueError, TypeError, csv.Error) as error:
                    self.warn(f"Pengamatan sebelumnya gagal dimuat: {error}")
                    return
            if picker.exec() == QDialog.DialogCode.Accepted:
                scene[kind + "_gcp"] = picker.csv_path
                self.results.pop(scene["id"], None)
                self.refresh()
        finally:
            picker.close_preview()

    def settings(self):
        return {"folder": self.folder.text().strip(), "dem": self.dem.text().strip(),
                "survey": self.survey.text().strip(), "survey_crs": self.survey_crs.crs().toWkt(),
                "ellipsoid": self.ellipsoid.isChecked(),
                "zero_nodata": self.zero_nodata.isChecked(), "normalize_pan": self.normalize_pan.isChecked(),
                "crs": self.crs.crs().toWkt(), "mode": self.mode.currentIndex(),
                "report": self.report.currentIndex(), "resample": self.resample.currentIndex(),
                "pan_resolution": self.pan_resolution.value(), "ms_resolution": self.ms_resolution.value(),
                "ties": self.ties.text().strip(), "radius": self.radius.value(),
                "score": self.score.value(), "target": self.target.value(),
                "cutlines": self.cutlines.text().strip(), "blend": self.blend.value(), "clip": self.clip,
                "content_aware": self.content_aware.isChecked(),
                "balance": self.balance.isChecked(), "balance_strength": self.balance_strength.value(),
                "balance_source": self.balance_source, "balance_target": self.balance_target.currentData(),
                "band_order": self.band_order.text().strip(),
                "mosaic_kind": self.mosaic_kind.currentIndex(),
                "mosaic_overviews": self.mosaic_overviews.isChecked()}

    def save(self):
        path, _ = QFileDialog.getSaveFileName(self, tr('Simpan proyek VHR Orthorunners'), self.project_file, PROJECT)
        if not path:
            return
        destination = Path(path)
        if destination.suffix.lower() != ".json":
            self.warn(tr('Gunakan ekstensi .json untuk proyek.'))
            return
        staged = destination.with_name(f".{uuid4().hex}.json")
        try:
            data = {"version": 1, "settings": self.settings(), "scenes": self.scenes,
                    "results": self.results, "mosaic_omissions": self.mosaic_omissions,
                    "prepared_bands": self.prepared_bands}
            staged.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            staged.replace(destination)
            self.project_file = str(destination)
            self.status.setText(f'{tr('Proyek disimpan di ')}{destination}')
        except OSError as error:
            self.warn(str(error))
        finally:
            staged.unlink(missing_ok=True)

    def load(self):
        path, _ = QFileDialog.getOpenFileName(self, tr('Buka proyek VHR Orthorunners'), self.project_file, PROJECT)
        if not path:
            return
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            if data.get("version") != 1:
                raise ValueError(tr('Versi proyek tidak didukung.'))
            settings, scenes, results = data["settings"], data["scenes"], data["results"]
            prepared = data.get("prepared_bands", {})
            if (not isinstance(prepared, dict)
                    or any(not isinstance(products, dict) or any(
                        not isinstance(item, dict) or any(not isinstance(item.get(field), str)
                                                          for field in ("source", "path", "order"))
                        for item in products.values())
                        for products in prepared.values())):
                raise ValueError(tr('Daftar raster dengan band siap mosaik tidak valid.'))
            ids = {scene["id"] for scene in scenes}
            if len(ids) != len(scenes) or not isinstance(results, dict):
                raise ValueError(tr('Daftar scene atau keluaran tidak valid.'))
            for scene in scenes:
                if not all(isinstance(scene[key], str) for key, *_ in FIELDS):
                    raise ValueError(tr('Data scene tidak valid.'))
            for key in self.settings():
                if key not in settings and key not in ("clip", "band_order"):
                    raise ValueError(f"Setelan proyek belum lengkap: {key}")
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            self.warn(str(error))
            return
        for key in ("folder", "dem", "survey", "ties", "cutlines"):
            getattr(self, key).setText(settings[key])
        for key in ("mode", "report", "resample", "mosaic_kind"):
            getattr(self, key).setCurrentIndex(settings[key])
        for key in ("pan_resolution", "ms_resolution", "radius", "score", "target", "blend"):
            getattr(self, key).setValue(settings[key])
        self.ellipsoid.setChecked(settings["ellipsoid"])
        self.zero_nodata.setChecked(settings["zero_nodata"])
        self.normalize_pan.setChecked(settings["normalize_pan"])
        self.content_aware.setChecked(settings["content_aware"])
        self.balance.setChecked(settings["balance"])
        self.balance_strength.setValue(settings.get("balance_strength", 100))
        self.balance_source = settings.get("balance_source", "")
        target = settings.get("balance_target", "reference")
        self.balance_target.setCurrentIndex(max(0, self.balance_target.findData(target)))
        self.update_color_reference()
        self.band_order.setText(settings.get("band_order", ""))
        self.mosaic_overviews.setChecked(settings.get("mosaic_overviews", True))
        crs = QgsCoordinateReferenceSystem()
        crs.createFromWkt(settings["crs"])
        self.crs.setCrs(crs)
        survey_crs = QgsCoordinateReferenceSystem()
        survey_crs.createFromWkt(settings["survey_crs"])
        self.survey_crs.setCrs(survey_crs)
        self.project_file = path
        self.scenes, self.results = scenes, results
        self.prepared_bands = prepared
        old_angular = crs.isValid() and not metric_crs(crs)
        if old_angular:
            self.pan_resolution.setValue(0)
            self.ms_resolution.setValue(0)
        self.suggest_output_crs()
        self.set_clip(settings.get("clip", ""))
        self.mosaic_omissions = data.get("mosaic_omissions", {})
        self.model_signature = None
        self.shifts = {}
        self.model.setText(tr('Hitung ulang model blok sebelum menjalankan ortho dengan tie point.'))
        self.refresh()
        self.status.setText(tr("CRS proyek lama memakai satuan selain meter. Ukuran piksel dikembalikan ke otomatis. Pilih CRS ortho jika diperlukan.")
                            if old_angular else tr("Proyek dibuka dari {path}").format(path=path))

    def warn(self, message):
        QMessageBox.warning(self, tr('Proyek VHR Orthorunners'), message)

    def output_folder(self):
        folder = self.folder.text().strip()
        if not folder or not Path(folder).is_dir():
            raise ValueError(tr('Pilih folder keluaran yang tersedia.'))
        return Path(folder).resolve()

    def gcp_csv(self, scene, kind):
        return scene.get(kind + "_gcp", "")

    def job(self, scene, kind, output="", shift=(0., 0.)):
        path = scene[kind]
        rpc = scene[kind + "_rpc"]
        dem = self.dem.text().strip()
        gcp = self.gcp_csv(scene, kind)
        if not all(Path(item).is_file() for item in (path, dem, *(item for item in (rpc, gcp) if item))):
            raise ValueError(f'{tr('Periksa citra, RPC, DEM dan CSV titik untuk ')}{scene['name']} ({kind.upper()}).')
        crs = self.crs.crs()
        return (path, rpc, str(Path(dem).resolve()), crs.toWkt(),
                getattr(self, kind + "_resolution").value() or None, self.resample.currentData(),
                str(output), self.ellipsoid.isChecked(), gcp, self.report.currentData(), shift,
                bool(self.mode.currentData()), self.zero_nodata.isChecked())

    def set_clip(self, area):
        self.clip = area
        label = tr('poligon pilihan (PAN dan MS)') if area else tr('seluruh cakupan scene')
        self.clip_status.setText(tr('Area ortho: ') + label)

    def import_clip(self):
        path, _ = QFileDialog.getOpenFileName(self, tr('Pilih shapefile area ortho'), self.folder.text(),
                                              tr('Shapefile poligon (*.shp)'))
        if not path:
            return
        try:
            self.set_clip(polygon_shapefile(path))
            self.status.setText(f'{tr('Area klip dari ')}{Path(path).name}{tr(' aktif untuk ortho PAN dan MS.')}')
        except (ValueError, RuntimeError, OSError) as error:
            self.warn(str(error))

    def select_clip(self):
        try:
            if not self.scenes:
                raise ValueError(tr('Tambahkan scene sebelum menentukan area ortho.'))
            jobs = [(scene["name"], self.job(scene, kind))
                    for scene in self.scenes for kind in ("pan", "ms") if scene.get(kind)]
            observations = [job[8] for _, job in jobs if job[8]]
            base_layers = self.plugin.iface.mapCanvas().layers()
        except (OSError, ValueError) as error:
            self.warn(str(error))
            return

        def run(task):
            coverage = []
            for index, (name, job) in enumerate(jobs):
                if task.isCanceled():
                    return None
                coverage.append((name, RpcScene(job).preview[:4]))
                task.setProgress(100 * (index + 1) / len(jobs))
            return coverage, measured_points(observations)

        def finish(result):
            coverage, points = result
            dialog = ClipDialog(self, coverage, points, self.clip, base_layers)
            try:
                if dialog.exec() == QDialog.DialogCode.Accepted:
                    self.set_clip(dialog.clip)
            finally:
                dialog.canvas.setLayers([])
                dialog.deleteLater()
            return self.clip_status.text()

        self.start(tr('Siapkan peta clipping'), run, finish)

    def reference_jobs(self):
        if len(self.scenes) < 2:
            raise ValueError(tr('Tambahkan minimal dua scene.'))
        jobs = tuple(self.job(scene, scene.get("reference", "pan") if scene.get("pan") else "ms")
                     for scene in self.scenes)
        if len({job[0] for job in jobs}) != len(jobs):
            raise ValueError(tr('Gunakan file referensi yang berbeda untuk setiap scene.'))
        return jobs

    def observation_files(self):
        return [scene[kind + "_gcp"] for scene in self.scenes for kind in ("pan", "ms")
                if scene.get(kind + "_gcp")]

    def show_control(self):
        try:
            points = measured_points(self.observation_files())
            if not any(points.values()):
                raise ValueError(tr('Simpan pengamatan GCP/ICP dari jendela Tandai PAN atau MS terlebih dahulu.'))
        except (ValueError, OSError) as error:
            self.warn(str(error))
            return
        project = QgsProject.instance()
        for identifier in self.control_layers:
            if project.mapLayer(identifier):
                project.removeMapLayer(identifier)
        self.control_layers = []
        for role, color in (("GCP", "#46da92"), ("ICP", "#f078ed")):
            if not points[role]:
                continue
            layer = QgsVectorLayer("Point?crs=EPSG:4326&field=id:string", f"VHR Orthorunners · {role}", "memory")
            layer.renderer().setSymbol(QgsMarkerSymbol.createSimple({
                "name": "circle" if role == "GCP" else "diamond",
                "color": color, "outline_color": "#161616", "size": "4",
            }))
            features = []
            for xy, name in points[role].items():
                point = QgsFeature(layer.fields())
                point.setAttributes([name])
                point.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(*xy)))
                features.append(point)
            layer.dataProvider().addFeatures(features)
            layer.updateExtents()
            project.addMapLayer(layer)
            self.control_layers.append(layer.id())
        self.status.setText(f'{tr('Sebaran ditampilkan. GCP: ')}{len(points['GCP'])} | ICP: {len(points['ICP'])}')

    def test_accuracy(self):
        try:
            points = independent_points(self.observation_files())
            if not points:
                raise ValueError(tr('Belum ada ICP independen dengan ID dan koordinat yang konsisten.'))
            path, _ = QFileDialog.getOpenFileName(self, tr('Pilih GeoTIFF untuk uji ICP'), self.folder.text(),
                                                  "GeoTIFF (*.tif *.tiff)")
            if not path:
                return
            dialog = AccuracyDialog(self, path, points)
        except (ValueError, OSError, KeyError, TypeError, RuntimeError) as error:
            self.warn(str(error))
            return
        try:
            dialog.exec()
        finally:
            dialog.canvas.setLayers([])
            dialog.deleteLater()

    def overview(self):
        try:
            jobs = [(scene["name"], self.job(scene, scene.get("reference", "pan") if scene["pan"] else "ms"))
                    for scene in self.scenes]
            if not jobs:
                raise ValueError(tr('Tambahkan scene terlebih dahulu.'))
        except (ValueError, OSError) as error:
            self.warn(str(error))
            return

        def run(task):
            coverage = []
            for index, (name, job) in enumerate(jobs):
                if task.isCanceled():
                    return None
                coverage.append((name, RpcScene(job).preview[:4]))
                task.setProgress(100 * (index + 1) / len(jobs))
            return coverage

        def finish(coverage):
            layer = QgsVectorLayer("Polygon?crs=EPSG:4326&field=scene:string", tr('Cakupan perkiraan scene'), "memory")
            features = []
            for name, rectangle in coverage:
                feature = QgsFeature(layer.fields())
                feature.setAttributes([name])
                feature.setGeometry(QgsGeometry.fromRect(QgsRectangle(*rectangle)))
                features.append(feature)
            layer.dataProvider().addFeatures(features)
            layer.updateExtents()
            QgsProject.instance().addMapLayer(layer)
            return f'{tr('Cakupan perkiraan ')}{len(features)}{tr(' scene ditambahkan ke QGIS.')}'

        self.start(tr('Hitung cakupan scene'), run, finish)

    def edit_ties(self, existing):
        try:
            if len(self.scenes) < 2:
                raise ValueError(tr("Tambahkan minimal dua scene."))
            sources = {}
            for scene in self.scenes:
                kind = scene.get("reference", "pan") if scene.get("pan") else "ms"
                path = str(Path(scene[kind]).resolve())
                sources[path] = (scene["name"], path)
            if len(sources) != len(self.scenes):
                raise ValueError(tr("Gunakan file referensi yang berbeda untuk setiap scene."))
            source = self.ties.text().strip() if existing else ""
            if existing and not source:
                source, _ = QFileDialog.getOpenFileName(self, tr("Pilih CSV tie point"), self.folder.text(), CSV)
                if not source:
                    return
            dialog = TieEditor(self, sources, source)
            try:
                if dialog.exec() == QDialog.DialogCode.Accepted:
                    self.ties.setText(dialog.output)
                    self.model_signature = None
                    self.model.setText(tr("CSV tie point diperbarui. Hitung kembali model blok."))
            finally:
                dialog.release()
                dialog.deleteLater()
        except (OSError, ValueError, RuntimeError, TypeError, csv.Error) as error:
            self.warn(str(error))

    def show_ties(self):
        path = self.ties.text().strip()
        try:
            with open(path, encoding="utf-8-sig", newline="") as stream:
                rows = list(csv.DictReader(stream, strict=True))
            layer = QgsVectorLayer(
                "Point?crs=EPSG:4326&field=passangan:string&field=skor:double", tr('Sebaran tie point'), "memory",
            )
            features = []
            for row in rows:
                if not row.get("longitude_a") or not row.get("latitude_a"):
                    continue
                x = float(row["longitude_a"])
                y = float(row["latitude_a"])
                if not (-180 <= x <= 180 and -90 <= y <= 90):
                    raise ValueError(tr('Koordinat geografis tie point tidak valid.'))
                feature = QgsFeature(layer.fields())
                feature.setAttributes([f"{Path(row['scene_a']).name} / {Path(row['scene_b']).name}",
                                       float(row["correlation"]) if row.get("correlation") else None])
                feature.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(x, y)))
                features.append(feature)
            if not features:
                raise ValueError(tr('CSV tidak memuat tie point.'))
            layer.dataProvider().addFeatures(features)
            layer.updateExtents()
            QgsProject.instance().addMapLayer(layer)
        except (OSError, ValueError, KeyError, TypeError, csv.Error) as error:
            self.warn(f'{tr('Gunakan CSV dengan lokasi geografis dan skor matching. ')}{error}')

    def match(self):
        try:
            jobs = self.reference_jobs()
            target = choose_output(self, tr('Simpan tie point'), self.output_folder() / "tie_points.csv", ".csv")
            if not target:
                return
            config = MatchSettings(radius=self.radius.value(), correlation=self.score.value(), target=self.target.value())
        except (ValueError, OSError) as error:
            self.warn(str(error))
            return

        def run(task):
            def progress(fraction):
                task.setProgress(fraction * 100)
                return not task.isCanceled()
            try:
                return generate_tie_points(jobs, target, config, progress)
            except MatchingCancelled:
                return None

        def finish(result):
            count, pairs, skipped = result
            self.ties.setText(str(target))
            self.model_signature = None
            self.model.setText(f'{count}{tr(' titik dari ')}{pairs} pasangan. ' + "\n".join(skipped[:5]))
            return tr('Pencocokan selesai. Jalankan Hitung model blok untuk menggunakan CSV ini.')

        self.start(tr('Pencocokan tie point'), run, finish)

    def block_inputs(self):
        jobs = self.reference_jobs()
        filename = Path(self.ties.text().strip())
        if not filename.is_file():
            raise ValueError(tr('Pilih CSV tie point dari scene proyek ini.'))
        paths = [filename]
        paths.extend(Path(path) for job in jobs for path in (job[0], job[1], job[2], job[8]) if path)
        stamp = tuple((str(path), path.stat().st_mtime_ns, path.stat().st_size) for path in paths)
        return jobs, str(filename.resolve()), (jobs, stamp)

    def adjust(self):
        try:
            jobs, filename, signature = self.block_inputs()
        except (ValueError, OSError) as error:
            self.warn(str(error))
            return

        def finish(result):
            self.shifts, summary = result
            self.model_signature = signature
            self.model.setText(summary)
            return tr('Model blok siap digunakan untuk ortho.')

        self.start(tr('Penyesuaian blok RPC'), lambda task: solve_block(jobs, filename, lambda: not task.isCanceled()), finish)

    def select_processing_scenes(self, scenes, title):
        if len(scenes) < 2:
            return scenes
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel(tr('Centang scene yang akan diproses.')))
        choices = QListWidget(dialog)
        layout.addWidget(choices)
        for index, scene in enumerate(scenes):
            item = QListWidgetItem(scene["name"], choices)
            item.setData(Qt.ItemDataRole.UserRole, index)
            item.setCheckState(Qt.CheckState.Checked)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        layout.addWidget(buttons)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        localize_buttons(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return []
        return [scenes[item.data(Qt.ItemDataRole.UserRole)] for index in range(choices.count())
                if (item := choices.item(index)).checkState() == Qt.CheckState.Checked]

    def ortho(self):
        try:
            folder = self.output_folder()
            if not self.scenes:
                raise ValueError(tr("Tambahkan scene terlebih dahulu."))
            self.suggest_output_crs()
            if not metric_crs(self.crs.crs()):
                raise ValueError(tr("Pilih CRS keluaran terproyeksi dengan satuan meter, misalnya zona UTM area citra."))
            shifts = {}
            if self.ties.text().strip():
                _, _, signature = self.block_inputs()
                if signature != self.model_signature:
                    raise ValueError(tr('Hitung model blok terlebih dahulu setelah memilih CSV atau mengubah input.'))
                shifts = self.shifts
            jobs = []
            component_pairs = {}
            run_id = uuid4().hex[:8]
            scenes = self.select_processing_scenes(self.scenes, tr("Pilih scene untuk ortho"))
            if not scenes:
                return
            for scene in scenes:
                component_jobs = {}
                for kind in ("pan", "ms"):
                    if scene.get(kind):
                        output = folder / f"{output_stem(scene)}_{kind}_ortho_{run_id}.tif"
                        job = (*self.job(scene, kind, output, shifts.get(scene[kind], (0., 0.))), self.clip)
                        component_jobs[kind] = job
                        jobs.append((scene["id"], kind, str(output), job))
                if len(component_jobs) == 2:
                    reference = scene.get("reference", "pan")
                    companion = "ms" if reference == "pan" else "pan"
                    component_pairs[scene["id"], companion] = component_jobs[reference]
            if self.mode.currentData():
                controlled = False
                for *_, job in jobs:
                    if job[8]:
                        with open(job[8], encoding="utf-8-sig", newline="") as stream:
                            controlled |= any((row.get("role") or "GCP").strip().upper() == "GCP"
                                              for row in csv.DictReader(stream))
                if not controlled:
                    raise ValueError(tr('Mode dengan GCP memerlukan minimal satu pengamatan berperan GCP.'))
        except (ValueError, OSError) as error:
            self.warn(str(error))
            return
        named = self.name_products(jobs, 6)
        if named:
            self.run_products("Orthorektifikasi", named, orthorectify, component_pairs)

    def fuse(self):
        try:
            folder = self.output_folder()
            jobs = []
            run_id = uuid4().hex[:8]
            candidates = [scene for scene in self.scenes if all(
                (path := self.results.get(scene["id"], {}).get(kind)) and Path(path).is_file()
                for kind in ("pan", "ms"))]
            if not candidates:
                raise ValueError(tr("Jalankan ortho PAN dan MS dari scene yang sama terlebih dahulu."))
            scenes = self.select_processing_scenes(candidates, tr("Pilih scene untuk pansharpen"))
            if not scenes:
                return
            for scene in scenes:
                products = self.results.get(scene["id"], {})
                pan, ms = products.get("pan"), products.get("ms")
                if pan and ms and Path(pan).is_file() and Path(ms).is_file():
                    output = str(folder / f"{output_stem(scene)}_fusi_{run_id}.tif")
                    jobs.append((scene["id"], "fusi", output,
                                 (pan, ms, "", False, output, self.normalize_pan.isChecked())))
            if not jobs:
                raise ValueError(tr('Jalankan ortho PAN dan MS dari scene yang sama terlebih dahulu.'))
        except (OSError, ValueError) as error:
            self.warn(str(error))
            return
        named = self.name_products(jobs, 4)
        if named:
            self.run_products(tr('Pansharpen ortho'), named, pansharpen)

    def name_products(self, jobs, index):
        dialog = OutputNames(self, jobs, {scene["id"]: scene["name"] for scene in self.scenes})
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        return [(identifier, kind, path, (*values[:index], path, *values[index+1:]))
                for (identifier, kind, _, values), path in zip(jobs, dialog.paths)]

    def run_products(self, label, jobs, operation, component_pairs=None):
        component_pairs = component_pairs or {}
        def run(task):
            done, failed = [], []
            for index, (scene_id, key, output, job) in enumerate(jobs):
                if task.isCanceled():
                    break

                def progress(fraction, message, data):
                    task.setProgress(100 * (index + fraction) / len(jobs))
                    return not task.isCanceled()

                try:
                    reference = component_pairs.get((scene_id, key))
                    if reference and (any(reference[10]) or (reference[8] and reference[11])):
                        shift = transfer_shift(reference, job)
                        job = (*job[:10], shift, *job[11:])
                    if operation(job, progress):
                        done.append((scene_id, key, output))
                except Exception as error:
                    if not task.isCanceled():
                        failed.append(f"{Path(output).name}: {error}")
            return done, failed

        def finish(result):
            done, failed = result
            if operation is orthorectify and done:
                for scene_id in {item[0] for item in done}:
                    self.results.pop(scene_id, None)
                    self.prepared_bands.pop(scene_id, None)
            for scene_id, key, output in done:
                if key in ("pan", "ms"):
                    self.results.setdefault(scene_id, {}).pop("fusi", None)
                self.results.setdefault(scene_id, {})[key] = output
                self.prepared_bands.get(scene_id, {}).pop(key, None)
                self.add_raster(output)
            self.refresh()
            if failed:
                self.warn("\n".join(failed))
            return f'{len(done)}/{len(jobs)}{tr(' produk selesai. Simpan proyek untuk melanjutkan nanti.')}'

        self.start(label, run, finish)

    def add_raster(self, path):
        layer = QgsRasterLayer(path, Path(path).stem)
        if layer.isValid():
            QgsProject.instance().addMapLayer(layer)

    def update_color_reference(self):
        name = Path(self.balance_source).name if self.balance_source else tr('Otomatis')
        use_reference = self.balance_target.currentData() == "reference"
        self.balance_reference.setText(name if use_reference else "")
        self.balance_reference.setEnabled(use_reference)
        self.balance_reference_button.setEnabled(use_reference)

    def choose_color_reference(self):
        try:
            sources = self.mosaic_sources()
        except ValueError as error:
            self.warn(str(error))
            return
        choices = {tr('Otomatis'): ""}
        choices.update({f"{index}. {Path(path).name}": path for index, path in enumerate(sources, 1)})
        selected = next((index for index, path in enumerate(choices.values())
                         if path == self.balance_source), 0)
        name, accepted = QInputDialog.getItem(self, tr('Pilih scene acuan'), tr('Scene acuan warna'),
                                              list(choices), selected, False)
        if accepted:
            self.balance_source = choices[name]
            self.update_color_reference()

    def color_balance_settings(self, sources):
        strength = self.balance_strength.value() / 100
        if not self.balance.isChecked() or not strength:
            return False
        if self.balance_target.currentData() == "midpoint":
            return strength, None
        if self.balance_source and self.balance_source not in sources:
            raise ValueError(tr('Scene acuan warna tidak ada dalam sumber mosaik. Pilih ulang scene acuan atau gunakan Otomatis.'))
        anchor = sources.index(self.balance_source) if self.balance_source else 0
        return strength, anchor

    def load_mosaic_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self, tr("Pilih GeoTIFF sumber"), self.folder.text(),
                                               "GeoTIFF (*.tif *.tiff)")
        paths = list(dict.fromkeys(paths))
        if not paths:
            return
        if len(paths) < 2:
            self.warn(tr("Pilih minimal dua GeoTIFF untuk mosaik."))
            return
        if self.cancel.isEnabled():
            self.warn(tr("Tunggu proses mosaik yang sedang berjalan."))
            return
        if self.live_cutline:
            self.live_cutline.stop()
        self.scenes = [{"id": uuid4().hex[:8], "name": Path(path).stem} for path in paths]
        self.results = {scene["id"]: {"fusi": path} for scene, path in zip(self.scenes, paths)}
        self.prepared_bands = {}
        self.mosaic_omissions = {}
        self.cutlines.clear()
        self.balance_source = ""
        self.update_color_reference()
        self.folder.setText(str(Path(paths[0]).parent))
        self.refresh()

    def mosaic_sources(self):
        key = self.mosaic_kind.currentData()
        omitted = self.mosaic_omissions.get(key, [])
        sources = []
        for scene in self.scenes:
            identifier = scene["id"]
            if identifier in omitted:
                continue
            prepared = self.prepared_product(identifier, key)
            if prepared and not Path(prepared["path"]).is_file():
                raise ValueError(f"Raster band siap mosaik untuk {scene['name']} hilang. "
                                 "Siapkan kembali atau gunakan raster asli dari tahap Produk.")
            sources.append(self.product_for_mosaic(identifier, key))
        existing = [path for path in sources if path and Path(path).is_file()]
        if len(existing) < 2:
            raise ValueError(tr('Mosaik memerlukan hasil dari minimal dua scene dengan jenis produk yang sama.'))
        return tuple(existing)

    def make_cutlines(self):
        try:
            sources = self.mosaic_sources()
            destination = choose_output(self, tr('Nama GeoPackage cutline'), self.output_folder() / "cutline.gpkg", ".gpkg")
            if not destination:
                return
            content_aware = self.content_aware.isChecked()
        except ValueError as error:
            self.warn(str(error))
            return

        def finish(result):
            if result:
                self.cutlines.setText(destination)
                self.open_cutlines()
                return f'{tr('Cutline tersimpan di ')}{destination}'
            return tr('Pembuatan cutline dibatalkan.')

        self.start(tr('Buat cutline'), lambda task: create_cutlines(
            sources, destination, self.progress(task), content_aware), finish)

    def open_cutlines(self):
        path = self.cutlines.text().strip()
        if not Path(path).is_file():
            self.warn(tr('Pilih atau buat GeoPackage cutline.'))
            return
        source = path + "|layername=cutlines"
        existing = next((layer for layer in QgsProject.instance().mapLayers().values()
                         if layer.source() == source), None)
        if existing is not None:
            return existing
        layer = QgsVectorLayer(source, Path(path).stem, "ogr")
        if layer.isValid():
            QgsProject.instance().addMapLayer(layer)
            return layer
        else:
            self.warn(tr('Layer cutlines tidak ditemukan dalam GeoPackage.'))

    def start_live_cutline(self, kind):
        try:
            if self.live_cutline and self.live_cutline.open:
                if self.live_cutline.kind == kind:
                    self.live_cutline.activate()
                    return
                self.live_cutline.stop()
            sources = self.mosaic_sources()
            key = self.mosaic_kind.currentData()
            mapping = {self.product_for_mosaic(scene["id"], key): scene["id"]
                       for scene in self.scenes if self.results.get(scene["id"], {}).get(key)}
            identifiers = [mapping[path] for path in sources]
            preview = tuple(self.product_for_mosaic(identifier, kind) if kind == key
                            else self.results.get(identifier, {}).get(kind) for identifier in identifiers)
            preview_orders = None
            if kind == "ms" and key == "fusi":
                orders = tuple(self.prepared_product(identifier, "fusi").get("order", "")
                               for identifier in identifiers)
                preview_orders = orders if any(orders) else None
            if any(not path or not Path(path).is_file() for path in preview):
                raise ValueError(f"Siapkan ortho {kind.upper()} untuk semua scene yang dipilih.")
            layer = self.open_cutlines()
            if layer is None:
                return
            if not layer.isEditable() and not layer.startEditing():
                raise ValueError(tr('Layer cutline tidak dapat diedit.'))
            self.plugin.iface.setActiveLayer(layer)
            self.live_cutline = LiveCutline(self, layer, sources, preview, self.cutlines.text().strip(),
                                            self.blend.value(), self.color_balance_settings(sources), self.band_order.text(),
                                            kind, preview_orders)
            self.status.setText(tr('Mode reshape aktif. Klik awal, jalur baru, dan akhir pada batas bersama, lalu klik kanan.'))
        except (ValueError, OSError) as error:
            self.warn(str(error))

    def save_cutline_edits(self):
        layer = self.open_cutlines()
        if layer is not None and layer.isEditable():
            if layer.commitChanges():
                self.status.setText(tr('Cutline tersimpan pada GeoPackage proyek.'))
            else:
                self.warn("\n".join(layer.commitErrors()))

    def render(self, preview):
        try:
            sources = self.mosaic_sources()
            cutlines = self.cutlines.text().strip()
            if not Path(cutlines).is_file():
                raise ValueError(tr('Buat atau pilih GeoPackage cutline lebih dahulu.'))
            for layer in QgsProject.instance().mapLayers().values():
                if isinstance(layer, QgsVectorLayer) and layer.source().split("|")[0] == cutlines and layer.isModified():
                    raise ValueError("Simpan perubahan poligon cutline di QGIS sebelum merender.")
            name = "preview" if preview else "mosaik"
            output = choose_output(self, tr('Simpan ') + name, self.output_folder() / f"{name}.tif", ".tif")
            if not output:
                return
            blend = self.blend.value()
            balance = self.color_balance_settings(sources)
            order = self.band_order.text()
            overviews = self.mosaic_overviews.isChecked()
        except ValueError as error:
            self.warn(str(error))
            return

        def finish(result):
            if result:
                if not preview and self.live_cutline and self.live_cutline.open:
                    self.live_cutline.stop()
                self.add_raster(output)
                root = QgsProject.instance().layerTreeRoot()
                for layer in QgsProject.instance().mapLayers().values():
                    if isinstance(layer, QgsVectorLayer) and layer.source().split("|")[0] == cutlines:
                        node = root.findLayer(layer.id())
                        if node:
                            node.setItemVisibilityChecked(False)
                return f'{tr('GeoTIFF tersimpan di ')}{output}'
            return tr('Render mosaik dibatalkan.')

        self.start(tr('Render mosaik'), lambda task: render_mosaic(
            sources, cutlines, output, blend, preview, self.progress(task), balance, order,
            overviews=overviews), finish)

    def prepared_product(self, scene_id, kind):
        original = self.results.get(scene_id, {}).get(kind)
        prepared = self.prepared_bands.get(scene_id, {}).get(kind, {})
        path = prepared.get("path")
        if original and prepared.get("source") == original and path:
            return prepared
        return {}

    def product_for_mosaic(self, scene_id, kind):
        return self.prepared_product(scene_id, kind).get("path") or self.results.get(scene_id, {}).get(kind)

    def choose_product(self, title, prepared_only=False):
        candidates = {}
        for number, scene in enumerate(self.scenes, 1):
            identifier = scene["id"]
            for kind, source in self.results.get(identifier, {}).items():
                if kind not in ("pan", "ms", "fusi") or not Path(source).is_file():
                    continue
                prepared = self.prepared_product(identifier, kind)
                if prepared_only and not prepared:
                    continue
                suffix = f" · urutan mosaik {prepared['order']}" if prepared else ""
                label = f"{number}. {scene['name']} · {kind.upper()} · {Path(source).name}{suffix}"
                candidates[label] = (identifier, kind, source)
        if not candidates:
            self.warn(tr('Belum ada produk dengan susunan band khusus.') if prepared_only
                      else tr('Jalankan ortho atau pansharpen agar ada GeoTIFF produk.'))
            return None
        label, accepted = QInputDialog.getItem(self, title, tr('Pilih produk'), list(candidates), 0, False)
        return candidates[label] if accepted else None

    def product_band_export(self, for_mosaic):
        title = tr('Siapkan band untuk mosaik') if for_mosaic else tr('Ekspor band produk')
        product = self.choose_product(title)
        if product is None:
            return
        scene_id, kind, source = product
        try:
            previous = self.prepared_product(scene_id, kind).get("order", "")
            dialog = BandOrderDialog(self, source, previous)
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            suffix = "band_mosaik" if for_mosaic else "band"
            output = choose_output(self, title, Path(source).with_name(f"{Path(source).stem}_{suffix}.tif"), ".tif")
            if not output:
                return
        except (ValueError, OSError, RuntimeError) as error:
            self.warn(str(error))
            return
        order = dialog.order

        def finish(result):
            if not result:
                return tr('Ekspor band dibatalkan.')
            if for_mosaic:
                self.prepared_bands.setdefault(scene_id, {})[kind] = {"source": source, "path": output, "order": order}
                self.refresh()
            self.add_raster(output)
            return f'{tr('Band ')}{order}{tr(' siap untuk mosaik: ')}{output}' if for_mosaic else f"GeoTIFF tersimpan: {output}"

        self.start(title, lambda task: export_bands(source, output, order, self.progress(task)), finish)

    def restore_original_bands(self):
        product = self.choose_product(tr('Gunakan kembali raster asli'), prepared_only=True)
        if product is None:
            return
        scene_id, kind, _ = product
        self.prepared_bands[scene_id].pop(kind)
        if not self.prepared_bands[scene_id]:
            del self.prepared_bands[scene_id]
        self.refresh()
        self.status.setText(tr('Raster asli kembali digunakan sebagai sumber mosaik.'))

    def reorder_export(self):
        source, _ = QFileDialog.getOpenFileName(self, tr('Pilih GeoTIFF sumber'), self.folder.text(),
                                                "GeoTIFF (*.tif *.tiff)")
        if not source:
            return
        try:
            dialog = BandOrderDialog(self, source, self.band_order.text())
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            order = dialog.order
            output = choose_output(self, tr('Simpan GeoTIFF dengan urutan baru'),
                                   self.output_folder() / f"{Path(source).stem}_band.tif", ".tif")
            if not output:
                return
        except (ValueError, OSError, RuntimeError) as error:
            self.warn(str(error))
            return

        def finish(result):
            if not result:
                return tr('Ekspor band dibatalkan.')
            self.add_raster(output)
            return f'{tr('GeoTIFF tersimpan di ')}{output}'

        self.start(tr('Ekspor urutan band'), lambda task: export_bands(
            source, output, order, self.progress(task)), finish)

    def configure_mosaic_bands(self):
        try:
            dialog = BandOrderDialog(self, self.mosaic_sources()[0], self.band_order.text())
            if dialog.exec() == QDialog.DialogCode.Accepted:
                self.band_order.setText(dialog.order)
        except (ValueError, OSError, RuntimeError) as error:
            self.warn(str(error))

    def project_report(self):
        try:
            path = choose_output(self, tr('Nama laporan proyek'), self.output_folder() / "Laporan_Ortho_VHR.html", ".html")
            if not path:
                return
            cutlines = self.cutlines.text().strip()
            if any(isinstance(layer, QgsVectorLayer) and layer.source().split("|")[0] == cutlines and layer.isModified()
                   for layer in QgsProject.instance().mapLayers().values()):
                raise ValueError(tr('Simpan edit cutline agar laporan sesuai dengan geometri terakhir.'))
        except (ValueError, OSError) as error:
            self.warn(str(error))
            return
        scenes = [dict(scene) for scene in self.scenes]
        results = {key: dict(value) for key, value in self.results.items()}
        observations = self.observation_files()
        report_language = language()
        options = {
            "DEM": self.dem.text(), tr('CRS keluaran'): self.crs.crs().description(),
            tr('Mode ortho'): self.mode.currentText(), tr('Piksel PAN'): self.pan_resolution.text(),
            tr('Piksel MS'): self.ms_resolution.text(), "Resampling": self.resample.currentText(),
            tr('Area klip'): tr('Poligon aktif') if self.clip else tr('Seluruh scene'),
            "Cutline": cutlines or "—", tr('Radius blending'): self.blend.value(),
            tr('Urutan band ekspor'): self.band_order.text() or tr('asli'),
        }

        def write(task):
            html = build_report(scenes, results, observations, cutlines, options, report_language)
            if task.isCanceled():
                return None
            with Path(path).open("x", encoding="utf-8") as stream:
                stream.write(html)
            return path

        self.start(tr('Buat laporan proyek'), write, lambda result: f'{tr('Laporan proyek tersimpan di ')}{result}')

    @staticmethod
    def progress(task):
        def update(fraction, message, data):
            task.setProgress(100 * fraction)
            return not task.isCanceled()
        return update

    def start(self, label, operation, on_result):
        def finish(error, result=None):
            self.plugin.tasks.discard(task)
            self.task = None
            if not self.plugin.active:
                return
            self.tabs.setEnabled(True)
            self.cancel.setEnabled(False)
            if error and not task.isCanceled():
                self.status.setText(f"{label} gagal.")
                self.warn(str(error))
            elif result is not None:
                self.status.setText(on_result(result))
            else:
                self.status.setText(f"{label} dibatalkan.")

        task = QgsTask.fromFunction(label, operation, on_finished=finish)
        self.task = task
        self.plugin.tasks.add(task)
        self.tabs.setEnabled(False)
        self.cancel.setEnabled(True)
        self.status.setText(f'{label}{tr(' sedang berjalan.')}')
        QgsApplication.taskManager().addTask(task)

    def cancel_task(self):
        if self.task:
            self.task.cancel()
