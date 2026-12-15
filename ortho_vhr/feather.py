"""Blend valid observations across editable mosaic seams in bounded tiles."""

import math
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from osgeo import gdal, ogr


def band_order(text, count):
    if not text.strip():
        return list(range(1, count + 1))
    try:
        order = [int(value.strip()) for value in text.split(",")]
    except ValueError as error:
        raise ValueError("Isi urutan band dengan angka dipisah koma, misalnya 3,2,1.") from error
    if not order or len(set(order)) != len(order) or any(not 1 <= i <= count for i in order):
        raise ValueError(f"Pilih band data unik dalam rentang 1–{count}.")
    return order


def feather_weights(mask, radius):
    if radius <= 0 or not mask.any() or mask.all():
        return mask.astype(np.float32)
    height, width = mask.shape
    rasters = gdal.GetDriverByName("MEM")
    source = rasters.Create("", width, height, 1, gdal.GDT_Byte)
    output = rasters.Create("", width, height, 1, gdal.GDT_Float32)
    source.GetRasterBand(1).WriteArray(mask.astype(np.uint8))
    distance = output.GetRasterBand(1)
    signed = np.empty(mask.shape, dtype=np.float32)
    for value, inside, sign in ((0, mask, 1), (1, ~mask, -1)):
        if gdal.ComputeProximity(source.GetRasterBand(1), distance,
                                 [f"VALUES={value}", f"MAXDIST={radius}", f"NODATA={radius}"]) != 0:
            raise RuntimeError("Jarak blending gagal dihitung.")
        signed[inside] = sign * distance.ReadAsArray()[inside]
    weight = np.clip(0.5 + signed / (2 * radius), 0, 1)
    return weight * weight * (3 - 2 * weight)


def compose(paths, geometries, destination, crs, xres, yres, radius, order_text, progress, bounds=None):
    inputs = [path if isinstance(path, gdal.Dataset) else gdal.Open(path) for path in paths]
    left = min(ds.GetGeoTransform()[0] for ds in inputs)
    top = max(ds.GetGeoTransform()[3] for ds in inputs)
    right = max(ds.GetGeoTransform()[0] + ds.GetGeoTransform()[1] * ds.RasterXSize for ds in inputs)
    bottom = min(ds.GetGeoTransform()[3] + ds.GetGeoTransform()[5] * ds.RasterYSize for ds in inputs)
    if bounds is not None:
        left, bottom, right, top = bounds
    left, right = math.floor(left / xres) * xres, math.ceil(right / xres) * xres
    bottom, top = math.floor(bottom / yres) * yres, math.ceil(top / yres) * yres
    width, height = round((right - left) / xres), round((top - bottom) / yres)
    grid = (left, xres, 0, top, 0, -yres)
    vrt_list = []
    for src in inputs:
        vrt = gdal.Warp("", src, format="VRT", dstSRS=crs.ExportToWkt(),
                        outputBounds=(left, bottom, right, top), width=width, height=height,
                        dstAlpha=True, resampleAlg="bilinear")
        if vrt is None:
            raise RuntimeError("Grid mosaik gagal dibuat.")
        vrt_list.append(vrt)
    data_count = vrt_list[0].RasterCount - 1
    order = band_order(order_text, data_count)
    sample_type = vrt_list[0].GetRasterBand(1).DataType
    result = gdal.GetDriverByName("GTiff").Create(
        str(destination), width, height, len(order) + 1, sample_type,
        ["TILED=YES", "COMPRESS=DEFLATE", "BIGTIFF=IF_SAFER"],
    )
    if result is None:
        raise RuntimeError("GeoTIFF mosaik gagal dibuat.")
    result.SetGeoTransform(grid)
    result.SetProjection(crs.ExportToWkt())
    for i, src_band in enumerate(order, 1):
        band = result.GetRasterBand(i)
        band.SetDescription(vrt_list[0].GetRasterBand(src_band).GetDescription() or f"Band sumber {src_band}")
        label = (gdal.GCI_RedBand, gdal.GCI_GreenBand, gdal.GCI_BlueBand)[i-1] if len(order) == 3 and order_text.strip() else vrt_list[0].GetRasterBand(src_band).GetColorInterpretation()
        band.SetColorInterpretation(label)
    result.GetRasterBand(len(order)+1).SetColorInterpretation(gdal.GCI_AlphaBand)
    maximum = {gdal.GDT_UInt16:65535, gdal.GDT_UInt32:4294967295, gdal.GDT_Int16:32767,
               gdal.GDT_Int32:2147483647}.get(sample_type,255)
    tile = 384
    pad = math.ceil(radius) + 2 if radius else 0
    count = math.ceil(width / tile) * math.ceil(height / tile)
    done = 0
    for y in range(0, height, tile):
        for x in range(0, width, tile):
            if not progress(done / count, "", None):
                result = None
                return False
            done += 1
            w, h = min(tile, width-x), min(tile, height-y)
            gx, gy = max(0, x-pad), max(0, y-pad)
            gw, gh = min(width, x+w+pad)-gx, min(height, y+h+pad)-gy
            sums = np.zeros((len(order), h, w), dtype=np.float64)
            total = np.zeros((h, w), dtype=np.float32)
            fallback = np.zeros((len(order), h, w), dtype=np.float64)
            any_valid = np.zeros((h,w), bool)
            for raster, geometry in zip(vrt_list, geometries):
                valid = raster.GetRasterBand(data_count+1).ReadAsArray(x,y,w,h) > 0
                if not valid.any():
                    continue
                raw = raster.ReadAsArray(x,y,w,h,band_list=order)
                values = raw[None, :, :] if len(order) == 1 else raw
                valid &= np.isfinite(values).all(axis=0)
                values = np.where(valid, values, 0)
                fallback[:, valid & ~any_valid] = values[:, valid & ~any_valid]
                any_valid |= valid
                if geometry is None or geometry.IsEmpty():
                    continue
                mask = gdal.GetDriverByName("MEM").Create("", gw, gh, 1, gdal.GDT_Byte)
                mask.SetGeoTransform((left+gx*xres,xres,0,top-gy*yres,0,-yres))
                mask.SetProjection(crs.ExportToWkt())
                data = ogr.GetDriverByName("Memory").CreateDataSource("")
                layer = data.CreateLayer("tile", crs)
                feature = ogr.Feature(layer.GetLayerDefn())
                feature.SetGeometry(geometry)
                layer.CreateFeature(feature)
                if gdal.RasterizeLayer(mask, [1], layer, burn_values=[1]) != 0:
                    raise RuntimeError("Cutline gagal dirasterkan.")
                weights = feather_weights(mask.ReadAsArray() > 0, radius)
                weight = weights[y-gy:y-gy+h, x-gx:x-gx+w] * valid
                sums += values * weight
                total += weight
            blended = np.divide(sums, total, out=fallback, where=total > 0)
            if sample_type not in (gdal.GDT_Float32, gdal.GDT_Float64):
                blended = np.rint(blended)
            for index, data in enumerate(blended, 1):
                result.GetRasterBand(index).WriteArray(data, x, y)
            result.GetRasterBand(len(order)+1).WriteArray(any_valid.astype(np.float64)*maximum,x,y)
    result.FlushCache()
    result = None
    return progress(1, "", None)


def export_bands(source, output, order_text, progress):
    from .engine import open_raster, publish

    destination = Path(output)
    raster = open_raster(source, "Citra sumber ekspor")
    logical = [i for i in range(1, raster.RasterCount + 1)
               if raster.GetRasterBand(i).GetColorInterpretation() != gdal.GCI_AlphaBand]
    order = band_order(order_text, len(logical))
    bands = [logical[i - 1] for i in order]
    alpha = next((i for i in range(1, raster.RasterCount + 1) if i not in logical), None)
    mask = alpha or "auto"
    with TemporaryDirectory(prefix="vhr_rgb_", dir=destination.parent) as folder:
        staged = Path(folder) / "export.tif"
        previous = gdal.GetThreadLocalConfigOption("GDAL_TIFF_INTERNAL_MASK")
        gdal.SetThreadLocalConfigOption("GDAL_TIFF_INTERNAL_MASK", "YES")
        try:
            result = gdal.Translate(str(staged), raster, format="GTiff", bandList=bands, maskBand=mask,
                                    creationOptions=["TILED=YES", "COMPRESS=DEFLATE", "BIGTIFF=IF_SAFER"],
                                    callback=progress)
            if not progress(1, "", None):
                return False
            if result is None:
                raise RuntimeError("Ekspor urutan band gagal.")
            if len(order) == 3 and order_text.strip():
                for i, color in enumerate((gdal.GCI_RedBand, gdal.GCI_GreenBand, gdal.GCI_BlueBand), 1):
                    result.GetRasterBand(i).SetColorInterpretation(color)
            result = None
        finally:
            gdal.SetThreadLocalConfigOption("GDAL_TIFF_INTERNAL_MASK", previous)
        publish(staged, destination)
    return True
