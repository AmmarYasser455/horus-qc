"""Reference buildings: tiles fetched once and kept, the read-only layer, and the two Check hints.

The online source is replaced by a small local file with the same columns, so this runs offline.
"""

import os
import tempfile
import time
import unittest

from qgis.PyQt.QtCore import QCoreApplication, QSettings
from qgis.core import QgsGeometry, QgsProject, QgsRectangle, QgsCoordinateReferenceSystem

from horus_qc.core.catalog import CHECKS
from horus_qc.core.engine import run_job
from horus_qc.core.jobs import SCOPE_ALL, build_job
from horus_qc.core.reference import fetch_tiles, missing_tiles, read_tiles, tile_path, tiles_for
from horus_qc.core.settings import QcSettings
from tests.fixtures import make_layer

W, H = 0.0001, 0.00009  # about 10 x 10 m at 30° N


def box(x, y, w=W, h=H):
    return "POLYGON((%r %r, %r %r, %r %r, %r %r, %r %r))" % (x, y, x + w, y, x + w, y + h, x, y + h, x, y)


# (source, confidence, geometry): A alone, B and C side by side, D a weak Google guess, E a Microsoft one
REF = {
    "A": ("google", 0.9, box(31.2050, 30.0050)),
    "B": ("google", 0.85, box(31.2060, 30.0050)),
    "C": ("google", 0.8, box(31.2061, 30.0050)),
    "D": ("google", 0.5, box(31.2070, 30.0050)),
    "E": ("microsoft", None, box(31.2080, 30.0050)),
}


def write_source(path):
    from osgeo import ogr, osr

    srs = osr.SpatialReference()
    srs.ImportFromEPSG(4326)
    srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    ds = ogr.GetDriverByName("GPKG").CreateDataSource(path)
    lyr = ds.CreateLayer("buildings", srs, ogr.wkbPolygon)
    for name, kind in (("bf_source", ogr.OFTString), ("confidence", ogr.OFTReal), ("area_in_meters", ogr.OFTReal)):
        lyr.CreateField(ogr.FieldDefn(name, kind))
    for source, conf, wkt in REF.values():
        f = ogr.Feature(lyr.GetLayerDefn())
        f.SetGeometry(ogr.CreateGeometryFromWkt(wkt))
        f.SetField("bf_source", source)
        if conf is not None:
            f.SetField("confidence", conf)
        f.SetField("area_in_meters", 96.0)
        lyr.CreateFeature(f)
    ds = None


def wait_for(cond, timeout=20.0):
    end = time.time() + timeout
    while time.time() < end:
        QCoreApplication.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    return False


class ReferenceTest(unittest.TestCase):
    def setUp(self):
        QgsProject.instance().removeAllMapLayers()
        self.dir = tempfile.mkdtemp()
        os.environ["HORUS_QC_REFERENCE_CACHE"] = os.path.join(self.dir, "cache")
        self.source = os.path.join(self.dir, "source.gpkg")
        write_source(self.source)
        self.keep = QSettings().value("horus_qc/reference_consent")
        self.s = QcSettings()
        self.s.enabled_checks = set(CHECKS)

    def tearDown(self):
        os.environ.pop("HORUS_QC_REFERENCE_CACHE", None)
        QSettings().setValue("horus_qc/reference_consent", self.keep) if self.keep is not None else \
            QSettings().remove("horus_qc/reference_consent")
        QgsProject.instance().removeAllMapLayers()

    def test_tiles_are_fetched_once_and_kept(self):
        tiles = tiles_for(31.2045, 30.0045, 31.2090, 30.0060)
        self.assertEqual(len(tiles), 1)
        self.assertEqual(missing_tiles("EGY", tiles), tiles)
        counts = fetch_tiles("EGY", tiles, self.source)
        self.assertEqual(counts[tiles[0]], 5)
        self.assertTrue(os.path.exists(tile_path("EGY", tiles[0])))
        self.assertEqual(missing_tiles("EGY", tiles), [])
        rows = list(read_tiles("EGY", tiles))
        self.assertEqual(sorted(r[1] for r in rows), ["google"] * 4 + ["microsoft"])
        # a building belongs to the tile holding its centre: the next tile doesn't repeat it
        nxt = [(tiles[0][0] + 1, tiles[0][1])]
        self.assertEqual(fetch_tiles("EGY", nxt, self.source)[nxt[0]], 0)

    def reference(self, ask=lambda: True):
        from horus_qc.ui.reference import ReferenceBuildings

        ref = ReferenceBuildings(lambda: self.s, source=self.source)
        msgs = []
        ref.message.connect(lambda text, _lvl: msgs.append(text))
        rect = QgsRectangle(31.2045, 30.0045, 31.2090, 30.0060)
        started = ref.load(rect, QgsCoordinateReferenceSystem("EPSG:4326"), ask)
        return ref, started, msgs

    def test_asks_first_then_shows_a_read_only_layer(self):
        from horus_qc.ui.reference import reference_layer, set_consent

        set_consent(False)
        ref, started, msgs = self.reference(ask=lambda: False)
        self.assertFalse(started)
        self.assertIsNone(reference_layer())  # said no: nothing downloaded
        self.assertFalse(os.path.exists(os.environ["HORUS_QC_REFERENCE_CACHE"]))
        ref, started, msgs = self.reference(ask=lambda: True)
        self.assertTrue(started)
        self.assertTrue(wait_for(lambda: reference_layer() is not None))
        layer = reference_layer()
        self.assertEqual(layer.featureCount(), 5)
        self.assertTrue(layer.readOnly())
        self.assertIn("Google + Microsoft", layer.name())
        self.assertIn("CC BY 4.0", layer.metadata().rights()[0])
        # the weak Google guess isn't drawn
        self.assertIn('"confidence" >= 0.7', ref.filter_expression())
        # loading again uses the kept tile: no question, no download
        asked = []
        ref2, started, _ = self.reference(ask=lambda: asked.append(1) or True)
        self.assertTrue(started)
        self.assertEqual(asked, [])
        self.assertEqual(len([lyr for lyr in QgsProject.instance().mapLayers().values()
                              if lyr.customProperty("horus_qc/reference", "")]), 1)
        ref2.off()
        self.assertIsNone(reference_layer())

    def test_too_large_an_area_is_refused(self):
        from horus_qc.ui.reference import ReferenceBuildings

        ref = ReferenceBuildings(lambda: self.s, source=self.source)
        self.assertFalse(ref.load(QgsRectangle(31.0, 30.0, 31.5, 30.5), QgsCoordinateReferenceSystem("EPSG:4326"),
                                  lambda: True))

    def test_check_hints(self):
        from horus_qc.ui.reference import reference_layer, set_consent

        set_consent(True)
        self.reference()
        self.assertTrue(wait_for(lambda: reference_layer() is not None))
        # you drew B and C as one building, and nothing at A, D or E
        mine = make_layer("building", {"BC": box(31.2060, 30.0050, 2 * W, H)}, crs="EPSG:4326")
        errs = run_job(build_job(self.s, mine, None, None, SCOPE_ALL))
        missing = sorted(reference_layer().getFeature(e.fid)["source"] + "/%.2f" % (e.value or 0)
                         for e in errs if e.check == "b_ref_missing")
        self.assertEqual(len(missing), 2)  # A (google 0.9) and E (microsoft); D is below the confidence
        split = [e for e in errs if e.check == "b_ref_split"]
        self.assertEqual(len(split), 1)
        self.assertIn("2 buildings inside this one", split[0].message)
        a = next(e for e in errs if e.check == "b_ref_missing" and "confidence 0.90" in e.message)
        self.assertEqual(a.layer_id, reference_layer().id())
        # without the reference layer, the hints stay silent
        QgsProject.instance().removeMapLayer(reference_layer().id())
        errs = run_job(build_job(self.s, mine, None, None, SCOPE_ALL))
        self.assertFalse([e for e in errs if e.check.startswith("b_ref_")])

    def test_proxy_from_qgis_settings(self):
        from horus_qc.core.reference import proxy_options

        class Settings(dict):
            def value(self, key, default=None):
                return self.get(key, default)

        self.assertEqual(proxy_options(Settings()), {})
        http = Settings({"proxy/proxyEnabled": "true", "proxy/proxyType": "HttpProxy", "proxy/proxyHost": "proxy.lan",
                         "proxy/proxyPort": "8080", "proxy/proxyUser": "me", "proxy/proxyPassword": "pw"})
        self.assertEqual(proxy_options(http), {"GDAL_HTTP_PROXY": "proxy.lan:8080", "GDAL_HTTP_PROXYUSERPWD": "me:pw"})
        socks = Settings({"proxy/proxyEnabled": True, "proxy/proxyType": "Socks5Proxy", "proxy/proxyHost": "s",
                          "proxy/proxyPort": "1080"})
        self.assertEqual(proxy_options(socks), {"GDAL_HTTP_PROXY": "socks5://s:1080"})
        system = Settings({"proxy/proxyEnabled": "true", "proxy/proxyType": "DefaultProxy", "proxy/proxyHost": "x"})
        self.assertEqual(proxy_options(system), {})  # the system proxy reaches libcurl through the environment

    def test_a_qgis_without_geoparquet_says_so(self):
        from unittest import mock

        from horus_qc.core.reference import NO_PARQUET

        with mock.patch("osgeo.ogr.GetDriverByName", return_value=None):
            with self.assertRaises(RuntimeError) as cm:
                fetch_tiles("EGY", [(0, 0)], "/vsicurl/https://example.invalid/EGY.parquet")
        self.assertEqual(str(cm.exception), NO_PARQUET)
        self.assertIn("QGIS 3.34 or newer", NO_PARQUET)

    def test_switched_off_in_settings_or_by_the_organisation(self):
        from horus_qc.core.settings import reference_allowed

        self.s.reference_allowed = False
        ref, started, msgs = self.reference()
        self.assertFalse(started)
        self.assertIn("switched off in ⚙ Settings", msgs[-1])
        self.assertFalse(os.path.exists(os.environ["HORUS_QC_REFERENCE_CACHE"]))
        self.s.reference_allowed = True
        os.environ["HORUS_QC_NO_NETWORK"] = "1"
        try:
            self.assertFalse(reference_allowed(self.s))
            ref, started, msgs = self.reference()
            self.assertFalse(started)
            self.assertIn("by your organisation", msgs[-1])
        finally:
            os.environ.pop("HORUS_QC_NO_NETWORK")
        self.assertTrue(reference_allowed(self.s))
