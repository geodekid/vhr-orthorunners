"""Export ICP accuracy results as spreadsheet data."""
import csv
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZipFile


SHEET_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
DOCUMENT_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PACKAGE_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
CONTENT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"


def worksheet(rows):
    result = []
    for row_index, row in enumerate(rows, 1):
        cells = []
        for column, value in enumerate(row):
            if value is None:
                continue
            reference = f"{chr(ord('A') + column)}{row_index}"
            if isinstance(value, (float, int)):
                cell = f'<c r="{reference}"><v>{value}</v></c>'
            else:
                text = escape(str(value))
                cell = f'<c r="{reference}" t="inlineStr"><is><t xml:space="preserve">{text}</t></is></c>'
            cells.append(cell)
        result.append(f'<row r="{row_index}">{"".join(cells)}</row>')
    return (f'<worksheet xmlns="{SHEET_NS}"><cols>'
            '<col min="1" max="1" width="24" customWidth="1"/>'
            '<col min="2" max="12" width="18" customWidth="1"/>'
            f'</cols><sheetData>{"".join(result)}</sheetData></worksheet>')


def write_xlsx(path, sheets):
    book_sheets, relationships, types = [], [], []
    with ZipFile(path, "w", ZIP_DEFLATED) as archive:
        for index, (name, rows) in enumerate(sheets, 1):
            sheet = f"worksheets/sheet{index}.xml"
            archive.writestr("xl/" + sheet, worksheet(rows))
            book_sheets.append(f'<sheet name="{escape(name)}" sheetId="{index}" r:id="rId{index}"/>')
            relationships.append(f'<Relationship Id="rId{index}" Type="{DOCUMENT_NS}/worksheet" Target="{sheet}"/>')
            types.append(f'<Override PartName="/xl/{sheet}" ContentType="application/vnd.openxmlformats-'
                         'officedocument.spreadsheetml.worksheet+xml"/>')
        archive.writestr("xl/workbook.xml",
                         f'<workbook xmlns="{SHEET_NS}" xmlns:r="{DOCUMENT_NS}">'
                         f'<sheets>{"".join(book_sheets)}</sheets></workbook>')
        archive.writestr("xl/_rels/workbook.xml.rels",
                         f'<Relationships xmlns="{PACKAGE_NS}">{"".join(relationships)}</Relationships>')
        archive.writestr("_rels/.rels", f'<Relationships xmlns="{PACKAGE_NS}">'
                         f'<Relationship Id="rId1" Type="{DOCUMENT_NS}/officeDocument" Target="xl/workbook.xml"/>'
                         '</Relationships>')
        archive.writestr("[Content_Types].xml", f'<Types xmlns="{CONTENT_NS}">'
                         '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                         '<Default Extension="xml" ContentType="application/xml"/>'
                         '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-'
                         f'officedocument.spreadsheetml.sheet.main+xml"/>{"".join(types)}</Types>')


def export_accuracy(path, text, summary, details):
    destination = Path(path)
    with TemporaryDirectory(prefix="vhr_ce90_", dir=destination.parent) as directory:
        staged = Path(directory) / destination.name
        if destination.suffix.lower() == ".xlsx":
            write_xlsx(staged, (("CE90", summary), ("ICP", details)))
        elif destination.suffix.lower() == ".csv":
            with staged.open("w", encoding="utf-8-sig", newline="") as stream:
                writer = csv.writer(stream)
                width = len(details[0])
                for row in (*summary, (), *details):
                    safe = [("'" + value) if isinstance(value, str) and value.startswith(("=", "+", "-", "@"))
                            else value for value in row]
                    writer.writerow(safe + [""] * (width - len(safe)))
        else:
            staged.write_text(text, encoding="utf-8")
        staged.replace(destination)
