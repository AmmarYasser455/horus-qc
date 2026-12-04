"""Reference building footprints: Google Open Buildings and Microsoft's, around your grid.

The source is the combined Google + Microsoft footprints by VIDA on Source Cooperative, one
GeoParquet file per country. GDAL reads only the parts of it that cover the tiles you need
(about 2 km each), so a grid cell takes seconds, not a download of the whole country. Each
tile is kept on this computer, so loading it again is instant and works offline.

This is the one place where Horus asks a server for data, and only when you press Reference
buildings and agree: the request tells the server roughly which area you look at. The
footprints are a second opinion to compare with, drawn by AI from imagery of 2023-2024.
"""

import math
import os

from qgis.core import QgsApplication

SOURCE = ("/vsicurl/https://data.source.coop/vida/google-microsoft-open-buildings/geoparquet/by_country/"
          "country_iso={iso}/{iso}.parquet")
SOURCE_PAGE = "https://source.coop/repositories/vida/google-microsoft-open-buildings"
DATA_DATE = "September 2024"
LICENCE = "Google Open Buildings: CC BY 4.0 · Microsoft Building Footprints: ODbL"
TILE_DEG = 0.02  # about 2.2 km in Egypt
MAX_TILES = 30


def cache_dir(iso):
    base = os.environ.get("HORUS_QC_REFERENCE_CACHE") or os.path.join(
        QgsApplication.qgisSettingsDirPath(), "horus_qc", "reference")
    return os.path.join(base, iso.upper())


def tiles_for(xmin, ymin, xmax, ymax):
    """Tiles (ix, iy) covering a lon/lat rectangle."""
    x0, x1 = int(math.floor(xmin / TILE_DEG)), int(math.floor(xmax / TILE_DEG))
    y0, y1 = int(math.floor(ymin / TILE_DEG)), int(math.floor(ymax / TILE_DEG))
    return [(ix, iy) for ix in range(x0, x1 + 1) for iy in range(y0, y1 + 1)]


def tile_rect(tile):
    ix, iy = tile
    return ix * TILE_DEG, iy * TILE_DEG, (ix + 1) * TILE_DEG, (iy + 1) * TILE_DEG


def tile_path(iso, tile):
    return os.path.join(cache_dir(iso), "%d_%d.gpkg" % tile)


def missing_tiles(iso, tiles):
    return [t for t in tiles if not os.path.exists(tile_path(iso, t))]


def parquet_supported():
    """True if this QGIS's GDAL can read GeoParquet (QGIS 3.34+ from the official installers usually can)."""
    from osgeo import ogr

    return ogr.GetDriverByName("Parquet") is not None


NO_PARQUET = ("This QGIS can't read the reference buildings file: its GDAL has no GeoParquet support. "
              "QGIS 3.34 or newer from qgis.org (OSGeo4W or the standalone installer) can.")


def proxy_options(settings=None):
    """GDAL options for the proxy set in QGIS › Settings › Options › Network (main thread only)."""
    from qgis.core import QgsSettings

    s = settings or QgsSettings()
    if str(s.value("proxy/proxyEnabled", False)).lower() not in ("1", "true", "yes"):
        return {}
    kind = str(s.value("proxy/proxyType", "") or "")
    host, port = str(s.value("proxy/proxyHost", "") or ""), str(s.value("proxy/proxyPort", "") or "")
    if not host or kind not in ("HttpProxy", "HttpCachingProxy", "Socks5Proxy"):
        return {}  # the system's proxy: libcurl reads it from the environment
    address = ("socks5://" if kind == "Socks5Proxy" else "") + host + (":" + port if port else "")
    out = {"GDAL_HTTP_PROXY": address}
    user = str(s.value("proxy/proxyUser", "") or "")
    if user:
        out["GDAL_HTTP_PROXYUSERPWD"] = "%s:%s" % (user, str(s.value("proxy/proxyPassword", "") or ""))
    return out


def _field(defn, *names):
    for n in names:
        i = defn.GetFieldIndex(n)
        if i >= 0:
            return i
    return -1


def fetch_tiles(iso, tiles, source=None, progress=None, cancelled=None, options=None):
    """Download the footprints of ``tiles`` into the cache. Returns {tile: buildings}.

    A building goes to the tile that holds its centre, so tiles never share one. A tile is
    written to a temporary file first and renamed when complete: a stopped download leaves
    no half tile behind. Raises RuntimeError with a readable message.
    """
    from osgeo import gdal, ogr

    path = source or SOURCE.format(iso=iso.upper())
    if path.endswith(".parquet") and ogr.GetDriverByName("Parquet") is None:
        raise RuntimeError(NO_PARQUET)
    settings = {"GDAL_HTTP_TIMEOUT": "60", "GDAL_HTTP_MAX_RETRY": "3", "GDAL_HTTP_RETRY_DELAY": "2"}
    settings.update(options or {})
    for key, value in settings.items():
        gdal.SetThreadLocalConfigOption(key, value)
    try:
        return _download(path, iso, tiles, progress, cancelled)
    finally:
        for key in ("GDAL_HTTP_PROXY", "GDAL_HTTP_PROXYUSERPWD"):  # don't leave a password in this thread
            gdal.SetThreadLocalConfigOption(key, None)


def _download(path, iso, tiles, progress, cancelled):
    from osgeo import ogr, osr

    src = ogr.Open(path)
    if src is None:
        raise RuntimeError("Couldn't reach the reference buildings (%s). Check the internet connection; at work a "
                           "firewall or proxy may block it. Horus uses the proxy set in QGIS › Settings › Options › "
                           "Network." % SOURCE_PAGE)
    lyr = src.GetLayer(0)
    defn = lyr.GetLayerDefn()
    i_src, i_conf, i_area = _field(defn, "bf_source", "source"), _field(defn, "confidence"), \
        _field(defn, "area_in_meters", "area_m2")
    os.makedirs(cache_dir(iso), exist_ok=True)
    wgs84 = osr.SpatialReference()
    wgs84.ImportFromEPSG(4326)
    wgs84.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    driver = ogr.GetDriverByName("GPKG")
    counts = {}
    for k, tile in enumerate(tiles):
        if cancelled is not None and cancelled():
            break
        if progress is not None:
            progress(100.0 * k / max(1, len(tiles)))
        x0, y0, x1, y1 = tile_rect(tile)
        final = tile_path(iso, tile)
        tmp = final + ".part"
        if os.path.exists(tmp):
            driver.DeleteDataSource(tmp)
        out = driver.CreateDataSource(tmp)
        olyr = out.CreateLayer("buildings", wgs84, ogr.wkbMultiPolygon)
        for name, kind in (("source", ogr.OFTString), ("confidence", ogr.OFTReal), ("area_m2", ogr.OFTReal)):
            olyr.CreateField(ogr.FieldDefn(name, kind))
        lyr.SetSpatialFilterRect(x0, y0, x1, y1)
        lyr.ResetReading()
        n = 0
        olyr.StartTransaction()
        for f in lyr:
            g = f.GetGeometryRef()
            if g is None:
                continue
            c = g.Centroid()
            if not (x0 <= c.GetX() < x1 and y0 <= c.GetY() < y1):
                continue  # its centre is in the next tile
            o = ogr.Feature(olyr.GetLayerDefn())
            o.SetGeometry(ogr.ForceToMultiPolygon(g.Clone()))
            o.SetField("source", f.GetField(i_src) if i_src >= 0 else "")
            if i_conf >= 0 and f.IsFieldSetAndNotNull(i_conf):
                o.SetField("confidence", f.GetField(i_conf))
            if i_area >= 0 and f.IsFieldSetAndNotNull(i_area):
                o.SetField("area_m2", f.GetField(i_area))
            olyr.CreateFeature(o)
            n += 1
            if n % 2000 == 0 and cancelled is not None and cancelled():
                break
        olyr.CommitTransaction()
        out = None
        if cancelled is not None and cancelled():
            driver.DeleteDataSource(tmp)
            break
        os.replace(tmp, final)
        counts[tile] = n
    src = None
    return counts


def read_tiles(iso, tiles):
    """Yield (WKB, source, confidence, area) of the cached footprints of ``tiles``."""
    from osgeo import ogr

    for tile in tiles:
        path = tile_path(iso, tile)
        if not os.path.exists(path):
            continue
        ds = ogr.Open(path)
        if ds is None:
            continue
        lyr = ds.GetLayer(0)
        for f in lyr:
            g = f.GetGeometryRef()
            if g is None:
                continue
            conf = f.GetField("confidence") if f.IsFieldSetAndNotNull("confidence") else None
            area = f.GetField("area_m2") if f.IsFieldSetAndNotNull("area_m2") else None
            yield bytes(g.ExportToWkb()), f.GetField("source") or "", conf, area
        ds = None
