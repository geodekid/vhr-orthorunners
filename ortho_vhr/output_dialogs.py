"""Output names and band ordering for project products."""

from .i18n import localize_buttons, tr

from pathlib import Path

from osgeo import gdal
from qgis.PyQt.QtWidgets import (
    QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMessageBox, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
)
from qgis.PyQt.QtCore import Qt

from .engine import open_raster


OUTPUT_TYPES = {".tif": "GeoTIFF (*.tif *.tiff)", ".csv": "CSV (*.csv)",
                ".gpkg": "GeoPackage (*.gpkg)", ".html": "Laporan HTML (*.html)"}


def choose_output(parent, title, suggestion, suffix):
    path, _ = QFileDialog.getSaveFileName(parent, title, str(suggestion), OUTPUT_TYPES[suffix])
    if not path:
        return ""
    destination = Path(path)
    if not destination.suffix:
        destination = destination.with_suffix(suffix)
    if destination.suffix.lower() not in ((".tif", ".tiff") if suffix == ".tif" else (suffix,)):
        raise ValueError(f'{tr('Gunakan ekstensi ')}{suffix}.')
    if destination.exists():
        raise ValueError(tr('File keluaran sudah ada. Gunakan nama baru.'))
    if not destination.parent.is_dir():
        raise ValueError(tr('Folder keluaran tidak tersedia.'))
    return str(destination.resolve())


class OutputNames(QDialog):
    def __init__(self, parent, jobs, scene_names):
        super().__init__(parent)
        self.setWindowTitle(tr('Nama GeoTIFF keluaran'))
        self.resize(820, 370)
        self.suggestions = jobs
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(tr('Klik dua kali nama untuk mengubahnya, atau pilih lokasi file melalui tombol di bawah.')))
        self.table = QTableWidget(len(jobs), 2)
        self.table.setHorizontalHeaderLabels([tr('Produk'), tr('Nama dan lokasi GeoTIFF')])
        self.table.horizontalHeader().setStretchLastSection(True)
        for row, (identifier, kind, path, _) in enumerate(jobs):
            label = QTableWidgetItem(f"{scene_names[identifier]} · {kind.upper()}")
            label.setFlags(label.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.table.setItem(row, 0, label)
            self.table.setItem(row, 1, QTableWidgetItem(path))
        layout.addWidget(self.table)
        button = QPushButton(tr('Pilih lokasi baris terpilih…'))
        button.clicked.connect(self.choose)
        layout.addWidget(button)
        controls = localize_buttons(QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel))
        controls.accepted.connect(self.commit)
        controls.rejected.connect(self.reject)
        layout.addWidget(controls)

    def choose(self):
        row = self.table.currentRow()
        if row < 0:
            return
        try:
            out = choose_output(self, tr('Nama GeoTIFF'), self.table.item(row, 1).text(), ".tif")
            if out:
                self.table.item(row, 1).setText(out)
        except ValueError as error:
            QMessageBox.warning(self, tr('Periksa nama file'), str(error))

    def commit(self):
        paths = []
        try:
            for row, original in enumerate(self.suggestions):
                name = self.table.item(row, 1).text().strip()
                if not name:
                    raise ValueError(tr('Isi nama setiap keluaran.'))
                out = Path(name)
                if not out.is_absolute():
                    out = Path(original[2]).parent / out
                if not out.suffix:
                    out = out.with_suffix(".tif")
                out = out.resolve()
                if out.exists() or not out.parent.is_dir() or out.suffix.lower() not in (".tif", ".tiff"):
                    raise ValueError(f'{tr('Gunakan nama GeoTIFF baru pada folder yang tersedia: ')}{out}')
                paths.append(out)
            if len(set(paths)) != len(paths):
                raise ValueError(tr('Gunakan nama keluaran yang berbeda untuk setiap produk.'))
        except (ValueError, OSError) as error:
            QMessageBox.warning(self, tr('Periksa nama file'), str(error))
            return
        self.paths = list(map(str, paths))
        self.accept()


def raster_bands(path):
    data = open_raster(path, "GeoTIFF sumber")
    rows = []
    data_index = 0
    for n in range(1, data.RasterCount + 1):
        band = data.GetRasterBand(n)
        color = band.GetColorInterpretation()
        if color != gdal.GCI_AlphaBand:
            data_index += 1
        label = gdal.GetColorInterpretationName(color)
        description = band.GetDescription().strip() or tr('tanpa nama')
        metadata = {**band.GetMetadata("IMAGERY"), **band.GetMetadata()}
        hints = [str(value) for key, value in metadata.items()
                 if key.casefold() in {"name", "bandname", "wavelength", "central_wavelength_um", "common_name"} and value]
        text = f'{tr('Band fisik ')}{n} · {description} · {label}'
        if hints:
            text += " · " + ", ".join(hints)
        rows.append((data_index if color != gdal.GCI_AlphaBand else None, text))
    return rows


class BandOrderDialog(QDialog):
    def __init__(self, parent, path, current=""):
        super().__init__(parent)
        self.setWindowTitle(tr('Susun urutan band GeoTIFF'))
        self.resize(660, 520)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(Path(path).name))
        available = raster_bands(path)
        self.labels = {idx: label for idx, label in available if idx is not None}
        self.source = QListWidget()
        self.output = QListWidget()
        for idx, label in available:
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, idx)
            if idx is None:
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEnabled)
            self.source.addItem(item)
        layout.addWidget(QLabel(tr('Urutan asli pada file sumber (Alpha dipakai sebagai mask)')))
        layout.addWidget(self.source)
        layout.addWidget(QLabel(tr('Urutan keluaran dari atas ke bawah. Tiga band ditandai R, G, B.')))
        layout.addWidget(self.output)
        commands = QHBoxLayout()
        layout.addLayout(commands)
        for text, action in ((tr('Tambah'), self.add), (tr('Hapus'), self.remove),
                             (tr('Naik'), lambda: self.move(-1)), (tr('Turun'), lambda: self.move(1)),
                             (tr('Urutan asli'), lambda: self.fill(list(self.labels)))):
            button = QPushButton(text)
            button.clicked.connect(action)
            commands.addWidget(button)
        try:
            wanted = [int(value.strip()) for value in current.split(",")] if current.strip() else list(self.labels)
            if len(set(wanted)) != len(wanted) or any(value not in self.labels for value in wanted):
                wanted = list(self.labels)
        except ValueError:
            wanted = list(self.labels)
        self.fill(wanted)
        self.source.itemDoubleClicked.connect(lambda _: self.add())
        buttons = localize_buttons(QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel))
        buttons.accepted.connect(self.commit)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def fill(self, wanted):
        self.output.clear()
        for idx in wanted:
            item = QListWidgetItem(self.labels[idx])
            item.setData(Qt.ItemDataRole.UserRole, idx)
            self.output.addItem(item)
        self.output.setCurrentRow(0)
        self.label_output()

    def label_output(self):
        for row in range(self.output.count()):
            item = self.output.item(row)
            prefix = ("R", "G", "B")[row] if self.output.count() == 3 else str(row + 1)
            item.setText(f"{prefix} → {self.labels[item.data(Qt.ItemDataRole.UserRole)]}")

    def add(self):
        item = self.source.currentItem()
        if item is None or item.data(Qt.ItemDataRole.UserRole) is None:
            return
        idx = item.data(Qt.ItemDataRole.UserRole)
        chosen = [self.output.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.output.count())]
        if idx not in chosen:
            self.fill(chosen + [idx])
            self.output.setCurrentRow(self.output.count() - 1)

    def remove(self):
        if self.output.currentRow() >= 0:
            self.output.takeItem(self.output.currentRow())
            self.label_output()

    def move(self, step):
        row = self.output.currentRow()
        if row < 0 or not 0 <= row + step < self.output.count():
            return
        item = self.output.takeItem(row)
        self.output.insertItem(row + step, item)
        self.output.setCurrentRow(row + step)
        self.label_output()

    def commit(self):
        if not self.output.count():
            QMessageBox.warning(self, tr('Urutan band'), tr('Pilih minimal satu band.'))
            return
        self.order = ",".join(str(self.output.item(i).data(Qt.ItemDataRole.UserRole)) for i in range(self.output.count()))
        self.accept()
