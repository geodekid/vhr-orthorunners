"""Plugin language, independent of the QGIS interface language."""

import json
from pathlib import Path

from qgis.PyQt.QtCore import QSettings
from qgis.PyQt.QtWidgets import QAbstractButton, QComboBox, QDialogButtonBox, QGroupBox, QInputDialog, QLabel, QLineEdit, QTabWidget

KEY = "VHR_Orthorunners/language"
ENGLISH = json.loads(Path(__file__).with_name("language_en.json").read_text(encoding="utf-8"))
INDONESIAN = {value: key for key, value in ENGLISH.items()}


def language():
    return "en" if QSettings().value(KEY, "id", type=str) == "en" else "id"


def tr(text, locale=None):
    return ENGLISH.get(text, text) if (locale or language()) == "en" else text


def choose_language(parent, first_only=False):
    settings = QSettings()
    if first_only and settings.contains(KEY):
        return False
    labels = ("Bahasa Indonesia", "English")
    value, accepted = QInputDialog.getItem(
        parent, "Bahasa / Language", "Pilih bahasa / Choose language", labels,
        1 if language() == "en" else 0, False,
    )
    if not accepted:
        return False
    settings.setValue(KEY, "en" if value == "English" else "id")
    return True


def localize_buttons(box):
    for role, title in ((box.StandardButton.Ok, "OK"), (box.StandardButton.Cancel, "Batal"), (box.StandardButton.Close, "Tutup"),
                        (box.StandardButton.Yes, "Ya"), (box.StandardButton.No, "Tidak"), (box.StandardButton.Save, "Simpan")):
        button = box.button(role)
        if button is not None:
            button.setText(tr(title))
    return box


def retranslate_widget(root, previous):
    current = language()
    if current == previous:
        return

    def translate(text):
        if not text:
            return text
        source = INDONESIAN.get(text, text) if previous == "en" else text
        return tr(source, current)

    root.setWindowTitle(translate(root.windowTitle()))
    for widget in root.findChildren(QLabel):
        if not widget.property("vhr_dynamic"):
            widget.setText(translate(widget.text()))
    for widget in root.findChildren(QAbstractButton):
        widget.setText(translate(widget.text()))
    for widget in root.findChildren(QGroupBox):
        widget.setTitle(translate(widget.title()))
    for widget in root.findChildren(QLineEdit):
        widget.setPlaceholderText(translate(widget.placeholderText()))
    for widget in root.findChildren(QComboBox):
        if not widget.property("vhr_dynamic"):
            previous_block = widget.blockSignals(True)
            for i in range(widget.count()):
                widget.setItemText(i, translate(widget.itemText(i)))
            widget.blockSignals(previous_block)
    for widget in root.findChildren(QTabWidget):
        for i in range(widget.count()):
            widget.setTabText(i, translate(widget.tabText(i)))
