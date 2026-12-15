
from .i18n import localize_buttons, tr
from pathlib import Path
from tempfile import TemporaryDirectory

from osgeo import gdal, osr
from qgis.PyQt.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QLabel, QMessageBox, QPushButton,
)

from .engine import open_raster, publish


def mosaic(settings, progress):
    sources, output_file, *options = settings
    demnas = bool(options and options[0])
    geographic = osr.SpatialReference()
    geographic.SetFromUserInput("EPSG:4326")
    geographic.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    demnas_crs = osr.SpatialReference()
    demnas_crs.SetFromUserInput("EPSG:4326+3855")
    demnas_crs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    target_nodata = -32767 if demnas else "nan"
    if len(sources) < 2 or len(set(sources)) != len(sources):
        raise ValueError(tr('Pilih minimal dua file DEM yang berbeda.'))
    output = Path(output_file)
    if output.exists():
        raise ValueError(tr('Nama GeoTIFF mosaik sudah dipakai.'))
    with TemporaryDirectory(prefix="qgis_dem_", dir=output.parent) as folder:
        native_vrts = []
        reference = None
        for index, path in enumerate(sources):
            if not progress(0, "", None):
                return False
            raster = open_raster(path, tr('Tile DEM'))
            crs = raster.GetSpatialRef()
            gt = raster.GetGeoTransform(can_return_null=True)
            label = Path(path).name
            if raster.RasterCount != 1:
                raise ValueError(f"{label}: DEM harus satu band. Ditemukan {raster.RasterCount} band.")
            if gt is None:
                raise ValueError(f"{label}: geotransform atau world file tidak terbaca. Menetapkan CRS saja belum cukup.")
            if gt[2] or gt[4] or gt[1] <= 0 or gt[5] >= 0:
                raise ValueError(f"{label}: grid tidak north-up. Geotransform: {gt}.")
            if demnas and (not crs or crs.IsSame(geographic)):
                x, dx, _, y, _, dy = gt
                if not (-180 <= x < x + dx*raster.RasterXSize <= 180
                        and -90 <= y + dy*raster.RasterYSize < y <= 90):
                    raise ValueError(f"{label}: cakupan tidak tampak seperti bujur/lintang WGS 84 dalam derajat.")
                crs = demnas_crs
            if not crs:
                raise ValueError(f"{label}: CRS tidak terbaca. Jika data DEMNAS BIG, aktifkan preset DEMNAS.")
            if demnas and not crs.IsSame(demnas_crs):
                raise ValueError(f"{label}: metadata CRS tidak sesuai dengan WGS 84 + EGM2008.")
            if reference is None:
                reference = crs
            elif not reference.IsSame(crs):
                raise ValueError(f"{Path(path).name}: CRS horizontal atau vertikal berbeda dari tile pertama.")
            native_path = Path(folder) / f"tile_{index}.vrt"
            translate = {"outputSRS": crs.ExportToWkt()}
            if demnas and raster.GetRasterBand(1).GetNoDataValue() is None:
                translate["noData"] = -32767
            vrt = gdal.Translate(str(native_path), raster, format="VRT", outputType=gdal.GDT_Float32, **translate)
            if vrt is None:
                raise RuntimeError(f"Tile DEM gagal dibaca: {Path(path).name}")
            vrt.FlushCache()
            vrt = raster = None
            native_vrts.append(str(native_path))
        built = gdal.BuildVRT(
            str(Path(folder) / "mosaic.vrt"), native_vrts,
            options=gdal.BuildVRTOptions(resolution="highest", VRTNodata=target_nodata, strict=True),
        )
        if built is None:
            raise RuntimeError(f"VRT mosaik DEM gagal dibuat. {gdal.GetLastErrorMsg()}")
        staged = Path(folder) / "mosaic.tif"
        result = gdal.Translate(
            str(staged), built, format="GTiff",
            creationOptions=["TILED=YES", "COMPRESS=DEFLATE", "BIGTIFF=IF_SAFER"],
            callback=progress,
        )
        if not progress(1, "", None):
            return False
        if result is None:
            raise RuntimeError(f"GeoTIFF mosaik gagal disimpan. {gdal.GetLastErrorMsg()}")
        if result.SetSpatialRef(reference) != 0:
            raise RuntimeError(tr('CRS DEM gagal disimpan.'))
        result.FlushCache()
        if hasattr(result, "Close") and result.Close() not in (0, None):
            raise RuntimeError(tr('GeoTIFF mosaik DEM gagal ditutup.'))
        result = built = None
        publish(staged, output)
    return True


class MosaicDialog(QDialog):
    def __init__(self, parent, file_row):
        super().__init__(parent)
        self.setWindowTitle(tr('Mosaik tile DEM'))
        self.setMinimumWidth(560)
        self.sources = ()
        self.file_row = file_row.__get__(self, type(self))
        form = QFormLayout(self)
        hint = QLabel(tr('Pilih DEM dengan CRS dan acuan tinggi yang sama. Area kosong disimpan sebagai NoData.'))
        hint.setWordWrap(True)
        form.addRow(hint)
        self.demnas = QCheckBox(tr('DEMNAS BIG: WGS 84 + tinggi EGM2008, NoData -32767'))
        self.demnas.setToolTip("Tetapkan CRS bila tile tanpa CRS atau hanya EPSG:4326. Gunakan untuk tile DEMNAS yang sudah dipastikan.")
        form.addRow(self.demnas)
        self.tiles = QPushButton(tr('Pilih beberapa tile DEM…'))
        self.tiles.clicked.connect(self.select_tiles)
        form.addRow(tr('Tile DEM'), self.tiles)
        self.output = self.file_row(form, tr('GeoTIFF keluaran'), "GeoTIFF (*.tif *.tiff)", True)
        controls = localize_buttons(QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel))
        controls.button(QDialogButtonBox.StandardButton.Ok).setText(tr('Jalankan'))
        controls.accepted.connect(self.check_inputs)
        controls.rejected.connect(self.reject)
        form.addRow(controls)

    def select_tiles(self):
        paths, _ = QFileDialog.getOpenFileNames(self, tr('Pilih tile DEM'), "", "Raster (*.tif *.tiff *.vrt *.img);;Semua file (*)")
        if paths:
            self.sources = tuple(dict.fromkeys(str(Path(path).resolve()) for path in paths))
            self.tiles.setText(f"{len(self.sources)} tile DEM dipilih")
            self.tiles.setToolTip("\n".join(self.sources))

    def check_inputs(self):
        output = self.output.text().strip()
        if len(self.sources) < 2 or not output:
            QMessageBox.warning(self, tr('Periksa masukan'), tr('Pilih minimal dua tile DEM dan nama keluaran.'))
            return
        path = Path(output).resolve()
        if not path.suffix:
            path = path.with_suffix(".tif")
        if path.suffix.lower() not in (".tif", ".tiff") or path.exists() or not path.parent.is_dir():
            QMessageBox.warning(self, tr('Periksa keluaran'), tr('Pilih nama GeoTIFF baru dalam folder yang tersedia.'))
            return
        self.settings = (self.sources, str(path), self.demnas.isChecked())
        self.accept()
