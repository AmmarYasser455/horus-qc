"""Private review file, saved-edit counts, block moves, Google Earth files, candidates, and the no-table-change guard."""

import ast
import os
import re
import sqlite3
import tempfile
import time
import unittest

from qgis.PyQt.QtCore import QCoreApplication, Qt
from qgis.core import (
    QgsCoordinateReferenceSystem, QgsFeature, QgsGeometry, QgsPointXY, QgsProject, QgsRectangle, QgsVectorFileWriter,
    QgsVectorLayer,
)
from qgis.gui import QgsMapCanvas

from horus_qc.core.block import grow_block
from horus_qc.core.engine import run_job
from horus_qc.core.jobs import SCOPE_ALL, SCOPE_EXTENT, SCOPE_GRID_SELECTED, SCOPE_SELECTED, build_job
from horus_qc.core.review import today_text
from horus_qc.core.settings import PREFIX, QcSettings
from horus_qc.core.store import LocalStore, keys_for, layer_identity
from horus_qc.core.worklog import WorkTracker
from horus_qc.ui.earth import EarthSync, camera_for
from tests.fixtures import fid_of, make_layer, sq

PKG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "horus_qc")


def spin(seconds):
    end = time.time() + seconds
    while time.time() < end:
        QCoreApplication.processEvents()
        time.sleep(0.01)


def gpkg(wkts, folder):
    mem = make_layer("building", wkts)
    path = os.path.join(folder, "b.gpkg")
    opts = QgsVectorFileWriter.SaveVectorOptions()
    opts.layerName = "b"
    QgsVectorFileWriter.writeAsVectorFormatV3(mem, path, QgsProject.instance().transformContext(), opts)
    QgsProject.instance().removeMapLayer(mem.id())
    lyr = QgsVectorLayer(path + "|layername=b", "b", "ogr")
    assert lyr.isValid()
    QgsProject.instance().addMapLayer(lyr)
    return lyr


class DatabaseGuard(unittest.TestCase):
    """The user's database is off limits: Horus may read layers and edit the normal, undoable edit buffer. Nothing else."""

    FORBIDDEN = {
        "addAttribute", "addAttributes", "deleteAttribute", "deleteAttributes", "renameAttribute", "renameAttributes",
        "changeAttributeValue", "changeAttributeValues", "commitChanges", "createAttributeIndex", "createSpatialIndex",
        "truncate", "executeSql", "executeSQL", "createConnection", "createVectorTable", "dropVectorTable", "setDataSource",
        "setSubsetString", "deleteFeature", "deleteFeatures", "addFeature", "addFeatures", "changeGeometryValues",
        "changeFeatures", "setTransactionMode", "setAutoTransaction", "importLayer", "exportLayer",
    }
    # Horus's own in-memory marker layer, and the QgsSpatialIndex used while checking
    ALLOWED = {("ui/markers.py", "addFeatures"), ("ui/markers.py", "deleteFeatures"), ("core/engine.py", "addFeature")}

    def sources(self):
        for folder, _d, files in os.walk(PKG):
            for n in files:
                if n.endswith(".py"):
                    p = os.path.join(folder, n)
                    with open(p, encoding="utf-8") as fh:
                        yield os.path.relpath(p, PKG).replace(os.sep, "/"), fh.read()

    def test_no_call_can_change_a_table_or_save(self):
        bad = []
        for rel, src in self.sources():
            for node in ast.walk(ast.parse(src)):
                if isinstance(node, ast.Attribute) and node.attr in self.FORBIDDEN and (rel, node.attr) not in self.ALLOWED:
                    bad.append("%s:%d %s" % (rel, node.lineno, node.attr))
        self.assertEqual(bad, [])

    def test_marker_layer_is_memory_only(self):
        src = dict(self.sources())["ui/markers.py"]
        self.assertIn('"memory"', src)
        self.assertNotRegex(src, r'"(postgres|ogr|mssql|oracle|spatialite)"')

    def test_no_database_driver_or_network_module(self):
        for rel, src in self.sources():
            self.assertNotRegex(src, r"(?m)^\s*(import|from)\s+(psycopg|psycopg2|requests|urllib|socket|http)\b", rel)
            for m in re.findall(r"\bsqlite3\b", src):
                self.assertEqual(rel, "core/store.py")

    def test_layer_structure_and_file_untouched_by_a_full_session(self):
        from qgis.testing.mocked import get_iface
        from horus_qc.plugin import HorusQcPlugin

        QgsProject.instance().removeAllMapLayers()
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            lyr = gpkg({"a": sq(0, 0, 10), "b": sq(20, 0, 10)}, d)
            lyr.setName("buildings")
            dump = lambda: sqlite3.connect(os.path.join(d, "b.gpkg")).execute(  # noqa: E731
                "SELECT sql FROM sqlite_master WHERE type IN ('table','index','trigger') ORDER BY name").fetchall()
            rows = lambda: sqlite3.connect(os.path.join(d, "b.gpkg")).execute("SELECT * FROM b ORDER BY fid").fetchall()  # noqa: E731
            schema, before = dump(), rows()
            iface = get_iface()
            iface.mapCanvas().setDestinationCrs(lyr.crs())
            plugin = HorusQcPlugin(iface)
            plugin.initGui()
            plugin.toggle_panel(True)
            dock = plugin.dock
            dock.cb_buildings.setLayer(lyr)
            dock.cb_area.setCurrentIndex(dock.cb_area.findData(SCOPE_ALL))
            self.assertTrue(dock.start_review())
            rc = dock.review
            rc.on_key(Qt.Key.Key_Right, Qt.KeyboardModifier.NoModifier)
            rc.on_key(Qt.Key.Key_A, Qt.KeyboardModifier.NoModifier)
            rc.on_key(Qt.Key.Key_F, Qt.KeyboardModifier.NoModifier)
            self.assertTrue(lyr.isModified())  # the move waits in the edit buffer...
            self.assertEqual(rows(), before)  # ...and nothing was saved for the user
            lyr.rollBack()
            plugin.unload()
            self.assertEqual((dump(), rows()), (schema, before))
            QgsProject.instance().removeAllMapLayers()


class Store(unittest.TestCase):
    def setUp(self):
        QgsProject.instance().removeAllMapLayers()
        self.dir = tempfile.mkdtemp()
        self.store = LocalStore(os.path.join(self.dir, "s", "review.sqlite"))

    def tearDown(self):
        self.store.close()

    def test_survives_restart_and_counts_once(self):
        day = today_text()
        self.store.set_status("L", ["pk:1", "pk:2"], "approved", "me", day + " 08:00:00")
        self.store.set_status("L", ["pk:1"], "approved", "me", day + " 09:00:00")
        self.store.set_status("L", ["pk:3"], "flagged", "me", "2000-01-01 09:00:00")
        again = LocalStore(self.store.path)
        self.assertEqual(again.statuses("L"), {"pk:1": "approved", "pk:2": "approved", "pk:3": "flagged"})
        t = again.today(day)
        self.assertEqual((t["approved"], t["flagged"], t["reviewed"]), (2, 0, 2))
        again.close()

    def test_worked_is_the_union_and_new_then_changed_is_one(self):
        day = today_text()
        self.store.set_status("L", ["pk:1"], "approved", "me", day + " 08:00:00")
        self.store.add_work(day, "L", "changed", ["pk:1", "pk:2", "pk:9"])
        self.store.add_work(day, "L", "added", ["pk:9"])
        t = self.store.today(day)
        self.assertEqual((t["added"], t["changed"], t["edited"], t["worked"]), (1, 2, 3, 3))

    def test_grids(self):
        self.store.set_grid_done("2026-01-01", "G", "pk:5")
        self.assertTrue(self.store.grid_done("G", "pk:5"))
        self.assertEqual(self.store.today("2026-01-01")["grids"], 1)
        self.store.set_grid_done("2026-01-01", "G", "pk:5", False)
        self.assertEqual(self.store.today("2026-01-01")["grids"], 0)

    def test_unwritable_place_falls_back_to_memory(self):
        blocker = os.path.join(self.dir, "file")
        open(blocker, "w").close()
        s = LocalStore(os.path.join(blocker, "review.sqlite"))
        self.assertFalse(s.persistent)
        s.set_status("L", ["pk:1"], "approved", "me", today_text() + " 08:00:00")
        self.assertEqual(s.today(today_text())["approved"], 1)
        s.close()

    def test_identity_ignores_login_and_filter_and_hides_the_server(self):
        src = "dbname='%s' host=srv.internal port=5432 user='%s' password='%s' key='gid' type=Polygon table=\"%s\".\"b\" (geom)%s"
        a = QgsVectorLayer(src % ("d", "u1", "secret", "public", ""), "a", "postgres")
        b = QgsVectorLayer(src % ("d", "u2", "other", "public", " sql=grid = 4"), "b", "postgres")
        c = QgsVectorLayer(src % ("d", "u1", "secret", "archive", ""), "c", "postgres")
        self.assertEqual(layer_identity(a), layer_identity(b))
        self.assertNotEqual(layer_identity(a), layer_identity(c))
        self.store.set_status(layer_identity(a), ["pk:1"], "approved", "me", today_text() + " 08:00:00")
        with open(self.store.path, "rb") as fh:
            raw = fh.read()
        for secret in (b"srv.internal", b"secret", b"u1", b"5432"):
            self.assertNotIn(secret, raw)


class SavedEdits(unittest.TestCase):
    def setUp(self):
        QgsProject.instance().removeAllMapLayers()
        self.dir = tempfile.mkdtemp()
        self.store = LocalStore(os.path.join(self.dir, "review.sqlite"))
        self.lyr = gpkg({"a": sq(0, 0, 10), "b": sq(20, 0, 10), "c": sq(40, 0, 10)}, self.dir)
        self.w = WorkTracker(self.store)
        self.w.watch(self.lyr)

    def tearDown(self):
        self.w.watch(None)
        if self.lyr.isEditable():
            self.lyr.rollBack()
        QgsProject.instance().removeAllMapLayers()
        self.store.close()

    def counts(self):
        t = self.store.today(today_text())
        return t["added"], t["changed"], t["deleted"]

    def move(self, label, dx=1):
        fid = fid_of(self.lyr, label)
        g = QgsGeometry(self.lyr.getFeature(fid).geometry())
        g.translate(dx, 0)
        self.assertTrue(self.lyr.changeGeometry(fid, g))

    def add(self):
        f = QgsFeature(self.lyr.fields())
        g = QgsGeometry.fromWkt(sq(80, 0, 10))
        g.convertToMultiType()
        f.setGeometry(g)
        self.assertTrue(self.lyr.addFeature(f))

    def test_only_saved_edits_count(self):
        self.lyr.startEditing()
        self.move("a")
        self.assertEqual(self.counts(), (0, 0, 0))
        self.lyr.rollBack()
        self.assertEqual(self.counts(), (0, 0, 0))
        self.lyr.startEditing()
        self.move("a")
        self.lyr.undoStack().undo()
        self.lyr.commitChanges(False)
        self.assertEqual(self.counts(), (0, 0, 0))
        self.move("a")
        self.add()
        self.lyr.deleteFeature(fid_of(self.lyr, "c"))
        self.assertTrue(self.lyr.commitChanges(False))
        self.assertEqual(self.counts(), (1, 1, 1))
        self.move("a")  # the same building again
        self.lyr.commitChanges()
        self.assertEqual(self.counts(), (1, 1, 1))

    def test_editing_a_building_added_today_is_still_one_building(self):
        self.lyr.startEditing()
        self.add()
        self.lyr.commitChanges(False)
        fid = max(f.id() for f in self.lyr.getFeatures())
        g = QgsGeometry(self.lyr.getFeature(fid).geometry())
        g.translate(1, 0)
        self.lyr.changeGeometry(fid, g)
        self.lyr.commitChanges()
        self.assertEqual(self.counts(), (1, 0, 0))
        self.assertEqual(self.store.today(today_text())["edited"], 1)

    def test_counting_failure_never_stops_saving(self):
        self.store.close()
        self.lyr.startEditing()
        self.move("a", 3)
        self.assertTrue(self.lyr.commitChanges())
        x = self.lyr.getFeature(fid_of(self.lyr, "a")).geometry().boundingBox().xMinimum()
        self.assertAlmostEqual(x, 3)
        self.store = LocalStore(os.path.join(self.dir, "r2.sqlite"))

    def test_project_wide_transaction_mode(self):
        from qgis.core import Qgis

        p = QgsProject.instance()
        try:
            p.setTransactionMode(Qgis.TransactionMode.AutomaticGroups)
        except AttributeError:
            p.setAutoTransaction(True)
        try:
            self.lyr.startEditing()
            self.move("a")
            self.add()
            self.lyr.deleteFeature(fid_of(self.lyr, "c"))
            self.assertTrue(self.lyr.commitChanges())
            self.assertEqual(self.counts(), (1, 1, 1))
        finally:
            if self.lyr.isEditable():
                self.lyr.rollBack()
            try:
                p.setTransactionMode(Qgis.TransactionMode.Disabled)
            except AttributeError:
                p.setAutoTransaction(False)

    def test_keys_come_from_the_primary_key(self):
        self.assertTrue(self.lyr.primaryKeyAttributes())
        ks = keys_for(self.lyr, self.lyr.primaryKeyAttributes(), [f.id() for f in self.lyr.getFeatures()])
        self.assertTrue(all(k.startswith("pk:") for k in ks.values()), ks)


class Block(unittest.TestCase):
    # a row of similar houses, one much bigger, one across a wide street
    W = {"a": sq(0, 0, 10), "b": sq(14, 0, 10), "c": sq(28, 0, 11), "big": sq(0, 14, 40), "far": sq(80, 0, 10)}

    def setUp(self):
        QgsProject.instance().removeAllMapLayers()

    def names(self, lyr, fids):
        return sorted(lyr.getFeature(f)["name"] for f in fids)

    def check(self, crs="EPSG:32636", wkts=None):
        lyr = make_layer("building", wkts or self.W, crs=crs)
        allowed = {f.id() for f in lyr.getFeatures()}
        seed = fid_of(lyr, "a")
        one = grow_block(lyr, seed, {seed}, allowed, 6, 2)
        self.assertEqual(self.names(lyr, one), ["a", "b"])
        two = grow_block(lyr, seed, one, allowed, 6, 2)
        self.assertEqual(self.names(lyr, two), ["a", "b", "c"])
        self.assertEqual(grow_block(lyr, seed, two, allowed, 6, 2), two)
        self.assertEqual(self.names(lyr, grow_block(lyr, seed, {seed}, allowed - {fid_of(lyr, "b")}, 6, 2)), ["a"])

    def test_metric(self):
        self.check()

    def test_degrees(self):
        from qgis.core import QgsCoordinateTransform

        ct = QgsCoordinateTransform(QgsCoordinateReferenceSystem("EPSG:32636"), QgsCoordinateReferenceSystem("EPSG:4326"),
                                    QgsProject.instance())
        out = {}
        for k, w in self.W.items():
            g = QgsGeometry.fromWkt(w)
            g.translate(500000, 3300000)
            g.transform(ct)
            out[k] = g.asWkt(12)
        self.check("EPSG:4326", out)

    def test_different_floors_stay_out(self):
        lyr = QgsVectorLayer("Polygon?crs=EPSG:32636&field=name:string&field=floors:integer", "b", "memory")
        for name, x, fl in (("a", 0, 2), ("b", 14, 2), ("c", 28, 5)):
            f = QgsFeature(lyr.fields())
            f.setAttributes([name, fl])
            f.setGeometry(QgsGeometry.fromWkt(sq(x, 0, 10)))
            lyr.dataProvider().addFeature(f)
        allowed = {f.id() for f in lyr.getFeatures()}
        self.assertEqual(self.names(lyr, grow_block(lyr, fid_of(lyr, "a"), set(), allowed, 50, 2)), ["a", "b"])


class Earth(unittest.TestCase):
    def setUp(self):
        self.canvas = QgsMapCanvas()
        self.canvas.resize(800, 600)
        self.canvas.setDestinationCrs(QgsCoordinateReferenceSystem("EPSG:32631"))
        self.opened = []
        self.e = EarthSync(self.canvas, os.path.join(tempfile.mkdtemp(), "e"), lambda p: self.opened.append(p) or True)
        self.canvas.setExtent(QgsRectangle(500000, 0, 500400, 300))

    def tearDown(self):
        self.e.cleanup()

    def view(self):
        with open(self.e.view_path, encoding="utf-8") as fh:
            return fh.read()

    def test_camera_matches_the_map(self):
        lon, lat, heading, rng = camera_for(self.canvas)
        self.assertAlmostEqual(lon, 3.0018, places=3)
        self.assertAlmostEqual(lat, 0.00136, places=3)
        self.assertEqual(heading, 0)
        self.assertAlmostEqual(rng, 400 / (2 * 0.57735), delta=8)

    def test_sends_then_lets_go_and_cleans_up(self):
        self.e.set_on(True)
        self.assertEqual(self.opened, [self.e.link_path])
        self.assertIn("<LookAt>", self.view())
        spin(2.8)
        self.assertNotIn("<LookAt>", self.view())  # Google Earth is free again
        self.canvas.setExtent(QgsRectangle(500100, 0, 500500, 300))
        spin(0.6)
        self.assertIn("<LookAt>", self.view())
        self.e.set_on(False)
        self.assertNotIn("<LookAt>", self.view())
        self.canvas.setExtent(QgsRectangle(500900, 0, 501300, 300))
        spin(0.6)
        self.assertNotIn("<LookAt>", self.view())  # off means off
        self.e.set_on(True)
        self.assertEqual(len(self.opened), 1)  # no second link in Google Earth
        self.e.reopen()
        self.assertEqual(len(self.opened), 2)
        folder = self.e.folder
        self.e.cleanup()
        self.assertFalse(os.path.exists(folder))

    def test_files_hold_only_a_camera(self):
        self.e.set_on(True)
        for p in (self.e.view_path, self.e.link_path):
            with open(p, encoding="utf-8") as fh:
                text = fh.read()
            self.assertNotRegex(text, r"<(Polygon|Point|LineString|Placemark|coordinates)")
            self.assertNotIn("http://1", text)


class Candidates(unittest.TestCase):
    def setUp(self):
        QgsProject.instance().removeAllMapLayers()
        self.b = make_layer("building", {"same": sq(0, 0, 10), "shifted": sq(50, 0, 10), "gone": sq(100, 0, 10)})
        self.ref = make_layer("building", {"r_same": sq(0, 0, 10), "r_shifted": sq(63, 0, 10), "r_new": sq(200, 0, 10),
                                           "r_tiny": sq(300, 0, 1)}, name="open_buildings")
        self.g = make_layer("grid", {"cell": "POLYGON((-50 -50, 250 -50, 250 50, -50 50, -50 -50))"})

    def found(self, scope=SCOPE_ALL, ref=True, **kw):
        s = QcSettings()
        job = build_job(s, self.b, None, self.g, scope, ref and kw.get("canvas"), reference=self.ref if ref else None)
        out = {}
        for e in run_job(job):
            if e.check.startswith("c_"):
                lyr = self.ref if e.check == "c_new" else self.b
                self.assertEqual(e.layer_id, lyr.id())
                out.setdefault(e.check, []).append(lyr.getFeature(e.fid)["name"])
        return out

    def test_points_at_new_and_removed(self):
        self.g.selectAll()
        self.assertEqual(self.found(SCOPE_GRID_SELECTED), {"c_new": ["r_new"], "c_removed": ["gone"]})

    def test_small_offset_is_the_same_building(self):
        # r_shifted starts 3 m from "shifted": inside the 5 m tolerance, so neither is reported
        self.g.selectAll()
        f = self.found(SCOPE_GRID_SELECTED)
        self.assertNotIn("shifted", f["c_removed"])
        self.assertNotIn("r_shifted", f["c_new"])

    def test_other_areas(self):
        self.assertEqual(self.found(SCOPE_ALL)["c_removed"], ["gone"])
        self.b.selectByIds([fid_of(self.b, "gone")])
        self.assertEqual(self.found(SCOPE_SELECTED), {"c_removed": ["gone"]})
        canvas = QgsMapCanvas()
        canvas.resize(800, 600)
        canvas.setDestinationCrs(self.b.crs())
        canvas.setExtent(QgsRectangle(150, -50, 250, 50))
        self.assertEqual(self.found(SCOPE_EXTENT, canvas=canvas), {"c_new": ["r_new"]})

    def test_off_without_a_reference(self):
        self.assertEqual(self.found(SCOPE_ALL, ref=False), {})


class BrokenData(unittest.TestCase):
    def test_safe_point_never_raises(self):
        from horus_qc.core.geomutils import safe_point

        for wkt in ("POLYGON((0 0, 10 10, 10 0, 0 10, 0 0))", "POLYGON((0 0, 1 1, 0 0))", "POLYGON((0 0, 0 0, 0 0, 0 0))",
                    "POLYGON((0 0, 4 0, 4 4, 0 4, 0 0),(9 9, 11 9, 11 11, 9 11, 9 9))", "POLYGON EMPTY", "LINESTRING(1 1, 1 1)",
                    "MULTIPOLYGON(((0 0, 1 0, 1 1, 0 0)),((0 0, 1 0, 1 1, 0 0)))"):
            safe_point(QgsGeometry.fromWkt(wkt))
        for g in (None, QgsGeometry(), QgsGeometry.fromWkt("POLYGON((0 0, 1e308 0, 1e308 1e308, 0 0))")):
            safe_point(g)

    def test_marker_that_cannot_be_projected_is_skipped(self):
        from horus_qc.core.engine import QcError
        from horus_qc.ui.markers import ErrorLayer

        QgsProject.instance().removeAllMapLayers()
        lyr = make_layer("building", {"a": sq(0, 0, 10)}, crs="EPSG:4326")
        mk = lambda fid, wkt: QcError("b_tiny", lyr.id(), "b", fid, QgsGeometry.fromWkt(wkt), "m")  # noqa: E731
        layer = ErrorLayer()
        layer.rebuild([mk(1, "POINT(31 30)"), mk(2, "POINT(31 9000)"), mk(3, "POINT(31.1 30)")], QgsCoordinateReferenceSystem("EPSG:32636"))
        self.assertEqual(layer.layer().featureCount(), 2)
        layer.clear()


class SavedSettings(unittest.TestCase):
    def test_upgrade_turns_new_checks_on_and_keeps_choices(self):
        from qgis.PyQt.QtCore import QSettings

        s = QSettings()
        keep = {k: s.value(PREFIX + k) for k in ("enabled_checks", "known_checks")}
        try:
            s.remove(PREFIX + "known_checks")
            s.setValue(PREFIX + "enabled_checks", "b_null,b_overlap")  # as saved by 1.1.0
            got = QcSettings.load()
            self.assertEqual(got.enabled_checks, {"b_null", "b_overlap", "c_new", "c_removed"})
            got.enabled_checks.discard("c_new")
            got.save()
            self.assertEqual(QcSettings.load().enabled_checks, {"b_null", "b_overlap", "c_removed"})
        finally:
            for k, v in keep.items():
                s.remove(PREFIX + k) if v is None else s.setValue(PREFIX + k, v)
