"""Output CRS helpers for metre-based orthorectification."""

import math
from osgeo import osr
from qgis.core import QgsCoordinateReferenceSystem, QgsUnitTypes

from .engine import open_source


def metric_crs(crs):
    if not crs.isValid() or crs.isGeographic() or crs.mapUnits() != QgsUnitTypes.DistanceUnit.DistanceMeters:
        return False
    srs = osr.SpatialReference()
    return srs.SetFromUserInput(crs.toWkt()) == 0 and bool(srs.IsProjected())


def scene_utm(path, sidecar=""):
    _, rpc = open_source(path, sidecar)
    longitude, latitude = float(rpc["LONG_OFF"]), float(rpc["LAT_OFF"])
    if not (math.isfinite(longitude) and math.isfinite(latitude)
            and -180 <= longitude <= 180 and -90 <= latitude <= 90):
        return QgsCoordinateReferenceSystem()
    if latitude > 84 or latitude < -80:
        code = 32661 if latitude >= 0 else 32761
    else:
        zone = min(60, max(1, int((longitude + 180) // 6) + 1))
        code = (32600 if latitude >= 0 else 32700) + zone
    return QgsCoordinateReferenceSystem(f"EPSG:{code}")
