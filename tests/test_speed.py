"""Private edit log, saved-edit counting per grid, Google Earth files, settings upgrade, and the no-table-change guard."""

import ast
import os
import re
import sqlite3
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET  # nosec B405 - tests parse KML Horus wrote

from qgis.PyQt.QtCore import QCoreApplication, QSettings
from qgis.core import (
    QgsCoordinateReferenceSystem, QgsFeature, QgsGeometry, QgsProject, QgsRasterLayer, QgsRectangle,
    QgsVectorFileWriter, QgsVectorLayer,
)
from qgis.gui import QgsMapCanvas

from horus_qc.core.jobs import SCOPE_ALL
from horus_qc.core.settings import COUNT_SINCE, OBSOLETE, PREFIX, QcSettings, count_since, start_new_count
from horus_qc.core.store import BUILDING, ROAD, LocalStore, keys_for, layer_identity
from horus_qc.core.worklog import WorkTracker, today_text
from horus_qc.ui.earth import HISTORY_NEWEST, EarthSync, _features_kml, camera_for, geometry_kml
from tests.fixtures import fid_of, make_layer, sq

PKG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "horus_qc")


def spin(seconds):
    end = time.time() + seconds
    while time.time() < end:
        QCoreApplication.processEvents()
        time.sleep(0.01)


def gpkg(wkts, folder, kind="building", name="b"):
    mem = make_layer(kind, wkts)
    path = os.path.join(folder, name + ".gpkg")
    opts = QgsVectorFileWriter.SaveVectorOptions()
    opts.layerName = name
    QgsVectorFileWriter.writeAsVectorFormatV3(mem, path, QgsProject.instance().transformContext(), opts)
    QgsProject.instance().removeMapLayer(mem.id())
    lyr = QgsVectorLayer(path + "|layername=" + name, name, "ogr")
    assert lyr.isValid()
    QgsProject.instance().addMapLayer(lyr)
    return lyr


class DatabaseGuard(unittest.TestCase):
    """The user's data is off limits: Horus only reads layers. It never edits, saves or changes a table."""

    FORBIDDEN = {
        "addAttribute", "addAttributes", "deleteAttribute", "deleteAttributes", "renameAttribute", "renameAttributes",
        "changeAttributeValue", "changeAttributeValues", "commitChanges", "createAttributeIndex", "createSpatialIndex",
        "truncate", "executeSql", "executeSQL", "createConnection", "createVectorTable", "dropVectorTable", "setDataSource",
        "setSubsetString", "deleteFeature", "deleteFeatures", "addFeature", "addFeatures", "changeGeometryValues",
        "changeFeatures", "setTransactionMode", "setAutoTransaction", "importLayer", "exportLayer",
        # Horus only reads: it never edits a feature, even undoably
        "changeGeometry", "startEditing", "beginEditCommand", "endEditCommand", "rollBack",
    }
    # the in-memory layer built only to export the problem list, and the QgsSpatialIndex used while checking
    ALLOWED = {("ui/markers.py", "addFeatures"), ("core/engine.py", "addFeature"),
               ("ui/reference.py", "addFeatures")}  # Horus's own temporary layer of reference footprints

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

    def test_export_layer_is_memory_only(self):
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
            dock.chk_live.setChecked(True)
            spin(0.3)
            lyr.startEditing()
            g = QgsGeometry(lyr.getFeature(1).geometry())
            g.translate(15, 0)  # onto building b: a live problem
            lyr.changeGeometry(1, g)
            spin(0.8)
            self.assertIn("b_overlap", [e.check for e in dock.errors])
            self.assertEqual(rows(), before)  # the move waits in the edit buffer, nothing was saved
            lyr.rollBack()
            dock.chk_live.setChecked(False)
            plugin.unload()
            self.assertEqual((dump(), rows()), (schema, before))
            QgsProject.instance().removeAllMapLayers()


class Store(unittest.TestCase):
    def setUp(self):
        QgsProject.instance().removeAllMapLayers()
        self.dir = tempfile.mkdtemp()
        self.store = LocalStore(os.path.join(self.dir, "s", "review.sqlite"))
        self.midnight = today_text() + " 00:00:00"

    def tearDown(self):
        self.store.close()

    def log(self, *rows):
        self.store.log_edits([(today_text() + " " + t, "me", layer, kind, "name", feat, action, grid)
                              for t, layer, kind, feat, action, grid in rows])

    def test_survives_restart_and_counts_each_feature_once(self):
        self.log(("08:00:00", "B", BUILDING, "pk:1", "changed", "A1"),
                 ("09:00:00", "B", BUILDING, "pk:1", "changed", "A1"),
                 ("09:10:00", "B", BUILDING, "pk:2", "added", "A1"),
                 ("09:20:00", "B", BUILDING, "pk:2", "changed", "A1"),  # new then changed: one new building
                 ("09:30:00", "B", BUILDING, "pk:3", "changed", "A2"),
                 ("09:40:00", "B", BUILDING, "pk:3", "deleted", "A2"),  # changed then deleted: deleted
                 ("10:00:00", "R", ROAD, "pk:1", "added", "A1"))
        again = LocalStore(self.store.path)
        t = again.counts(self.midnight)
        self.assertEqual(t[BUILDING], {"added": 1, "changed": 1, "deleted": 1, "edited": 3})
        self.assertEqual(t[ROAD], {"added": 1, "changed": 0, "deleted": 0, "edited": 1})
        self.assertEqual(again.by_grid(self.midnight), {"A1": {BUILDING: 2, ROAD: 1}, "A2": {BUILDING: 1, ROAD: 0}})
        rows = again.edits_since(self.midnight)
        self.assertEqual(len(rows), 7)
        self.assertEqual(rows[0][0], today_text() + " 10:00:00")  # newest first
        self.assertEqual(again.counts("2999-01-01 00:00:00")[BUILDING]["edited"], 0)
        self.assertEqual(again.counts(today_text() + " 09:15:00")[BUILDING]["edited"], 2)  # pk:2 and pk:3 after 09:15
        again.close()

    def test_the_count_runs_across_midnight(self):
        self.store.log_edits([("2026-03-01 23:30:00", "me", "B", BUILDING, "b", "pk:1", "changed", ""),
                              ("2026-03-02 00:30:00", "me", "B", BUILDING, "b", "pk:2", "changed", ""),
                              ("2026-03-02 01:00:00", "me", "B", BUILDING, "b", "pk:3", "added", "")])
        self.store.set_grid_done("2026-03-02 00:45:00", "G", "pk:5")
        night = self.store.counts("2026-03-01 20:00:00")  # a night shift started at 20:00
        self.assertEqual((night[BUILDING]["edited"], night["grids"]), (3, 1))
        self.assertEqual(len(self.store.edits_since("2026-03-01 20:00:00")), 3)
        after = self.store.counts("2026-03-02 00:40:00")  # Start new count pressed at 00:40
        self.assertEqual((after[BUILDING]["edited"], after["grids"]), (1, 1))

    def test_grids(self):
        self.store.set_grid_done("2026-01-01 10:00:00", "G", "pk:5")
        self.assertTrue(self.store.grid_done("G", "pk:5"))
        self.assertEqual(self.store.counts("2026-01-01 00:00:00")["grids"], 1)
        self.assertEqual(self.store.counts("2026-01-01 11:00:00")["grids"], 0)
        self.store.set_grid_done("2026-01-01 10:00:00", "G", "pk:5", False)
        self.assertEqual(self.store.counts("2026-01-01 00:00:00")["grids"], 0)

    def test_grids_done_before_2_1_keep_counting(self):
        path = os.path.join(self.dir, "v20.sqlite")
        LocalStore(path).close()
        db = sqlite3.connect(path)
        db.execute("INSERT INTO grids VALUES (?,?,?)", (today_text(), "G", "pk:9"))  # 2.0 saved the date only
        db.commit()
        db.close()
        s = LocalStore(path)
        self.assertEqual(s.counts(self.midnight)["grids"], 1)
        s.close()

    def test_logs_from_two_computers_add_up_once(self):
        other = LocalStore(os.path.join(self.dir, "usb", "horus_log_me.sqlite"))
        self.log(("08:00:00", "B", BUILDING, "pk:1", "changed", "A1"))
        other.log_edits([(today_text() + " 08:00:00", "me", "B", BUILDING, "name", "pk:1", "changed", "A1"),
                         (today_text() + " 09:00:00", "me", "B", BUILDING, "name", "pk:2", "added", "A1")])
        other.set_grid_done(today_text() + " 10:00:00", "G", "pk:5")
        other.set_meta("count_since", self.midnight)
        self.assertEqual(self.store.merge_from(other.path), 1)  # the shared edit is not added twice
        self.assertEqual(self.store.merge_from(other.path), 0)  # safe to repeat
        t = self.store.counts(self.midnight)
        self.assertEqual((t[BUILDING]["edited"], t["grids"]), (2, 1))
        self.assertEqual(other.meta("count_since"), self.midnight)
        self.assertEqual(self.store.merge_from(os.path.join(self.dir, "missing.sqlite")), 0)
        other.close()
        with self.assertRaises(Exception):
            LocalStore(os.path.join(self.dir, "s", "review.sqlite", "x", "y.sqlite"), strict=True)

    def test_unwritable_place_falls_back_to_memory(self):
        blocker = os.path.join(self.dir, "file")
        open(blocker, "w").close()
        s = LocalStore(os.path.join(blocker, "review.sqlite"))
        self.assertFalse(s.persistent)
        s.log_edits([(today_text() + " 08:00:00", "me", "L", BUILDING, "b", "pk:1", "changed", "")])
        self.assertEqual(s.counts(self.midnight)[BUILDING]["changed"], 1)
        s.close()

    def test_saved_buildings_from_1x_are_kept(self):
        path = os.path.join(self.dir, "old.sqlite")
        db = sqlite3.connect(path)
        db.executescript("""
            CREATE TABLE status (layer TEXT, feat TEXT, status TEXT, reviewer TEXT, time TEXT, PRIMARY KEY (layer, feat));
            CREATE TABLE work (day TEXT, layer TEXT, feat TEXT, kind TEXT, PRIMARY KEY (day, layer, feat, kind));
            CREATE TABLE grids (day TEXT, layer TEXT, cell TEXT, PRIMARY KEY (layer, cell));""")
        db.executemany("INSERT INTO work VALUES (?,?,?,?)", [(today_text(), "B", "pk:1", "changed"),
                                                             (today_text(), "B", "pk:2", "added")])
        db.execute("INSERT INTO grids VALUES (?,?,?)", (today_text(), "G", "pk:9"))
        db.commit()
        db.close()
        s = LocalStore(path)
        t = s.counts(self.midnight)
        self.assertEqual((t[BUILDING]["edited"], t["grids"]), (2, 1))
        s.close()
        s = LocalStore(path)  # opening again doesn't count them twice
        self.assertEqual(s.counts(self.midnight)[BUILDING]["edited"], 2)
        s.close()

    def test_identity_ignores_login_and_filter_and_hides_the_server(self):
        src = "dbname='%s' host=srv.internal port=5432 user='%s' password='%s' key='gid' type=Polygon table=\"%s\".\"b\" (geom)%s"
        a = QgsVectorLayer(src % ("d", "u1", "secret", "public", ""), "a", "postgres")
        b = QgsVectorLayer(src % ("d", "u2", "other", "public", " sql=grid = 4"), "b", "postgres")
        c = QgsVectorLayer(src % ("d", "u1", "secret", "archive", ""), "c", "postgres")
        self.assertEqual(layer_identity(a), layer_identity(b))
        self.assertNotEqual(layer_identity(a), layer_identity(c))
        self.store.log_edits([(today_text() + " 08:00:00", "me", layer_identity(a), BUILDING, "b", "pk:1", "changed", "")])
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
        self.roads = gpkg({"r1": "LINESTRING(0 30, 50 30)", "r2": "LINESTRING(0 40, 50 40)"}, self.dir, "road", "r")
        self.grid = make_layer("grid", {"West": "POLYGON((-10 -10, 25 -10, 25 50, -10 50, -10 -10))",
                                        "East": "POLYGON((25 -10, 100 -10, 100 50, 25 50, 25 -10))"})
        self.grid.setDisplayExpression('"name"')
        self.w = WorkTracker(self.store, lambda: "Mona")
        self.w.watch(self.lyr, self.roads, self.grid)

    def tearDown(self):
        self.w.watch(None, None)
        for lyr in (self.lyr, self.roads):
            if lyr.isEditable():
                lyr.rollBack()
        QgsProject.instance().removeAllMapLayers()
        self.store.close()

    def counts(self, kind=BUILDING):
        t = self.store.counts(today_text() + " 00:00:00")[kind]
        return t["added"], t["changed"], t["deleted"]

    def move(self, label, dx=1, lyr=None):
        lyr = lyr or self.lyr
        fid = fid_of(lyr, label)
        g = QgsGeometry(lyr.getFeature(fid).geometry())
        g.translate(dx, 0)
        self.assertTrue(lyr.changeGeometry(fid, g))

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

    def test_roads_are_logged_too_with_their_grid_cell_and_editor(self):
        self.roads.startEditing()
        self.move("r1", 0.5, self.roads)
        self.assertTrue(self.roads.commitChanges())
        self.lyr.startEditing()
        self.move("a")
        self.move("c")
        self.assertTrue(self.lyr.commitChanges())
        self.assertEqual(self.counts(ROAD), (0, 1, 0))
        self.assertEqual(self.counts(), (0, 2, 0))
        rows = self.store.edits_since(today_text() + " 00:00:00")
        self.assertEqual({(r[2], r[6]) for r in rows}, {(ROAD, "West"), (BUILDING, "West"), (BUILDING, "East")})
        self.assertEqual({r[1] for r in rows}, {"Mona"})
        self.assertEqual(self.store.by_grid(today_text() + " 00:00:00"), {"West": {BUILDING: 1, ROAD: 1}, "East": {BUILDING: 1, ROAD: 0}})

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
        self.assertEqual(self.store.counts(today_text() + " 00:00:00")[BUILDING]["edited"], 1)

    def test_logging_failure_never_stops_saving(self):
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
            for lyr in (self.lyr, self.roads):
                if lyr.isEditable():
                    lyr.rollBack()
            try:
                p.setTransactionMode(Qgis.TransactionMode.Disabled)
            except AttributeError:
                p.setAutoTransaction(False)

    def test_keys_come_from_the_primary_key(self):
        self.assertTrue(self.lyr.primaryKeyAttributes())
        ks = keys_for(self.lyr, self.lyr.primaryKeyAttributes(), [f.id() for f in self.lyr.getFeatures()])
        self.assertTrue(all(k.startswith("pk:") for k in ks.values()), ks)


class Earth(unittest.TestCase):
    def setUp(self):
        self.canvas = QgsMapCanvas()
        self.canvas.resize(800, 600)
        self.canvas.setDestinationCrs(QgsCoordinateReferenceSystem("EPSG:32631"))
        self.opened = []
        self.e = EarthSync(self.canvas, os.path.join(tempfile.mkdtemp(), "e"), lambda p: self.opened.append(p) or True,
                           pid_of=lambda: -1)  # tests don't depend on a Google Earth running on this computer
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
        spin(2.5)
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

    def test_without_layers_only_a_camera_is_sent(self):
        self.e.set_on(True)
        for p in (self.e.view_path, self.e.link_path, self.e.layers_path):
            with open(p, encoding="utf-8") as fh:
                text = fh.read()
            ET.fromstring(text.encode("utf-8"))  # well-formed KML
            self.assertNotRegex(text, r"<(Polygon|Point|LineString|Placemark|coordinates)")
            self.assertNotIn("http://1", text)
        with open(self.e.link_path, encoding="utf-8") as fh:
            link = fh.read()
        self.assertEqual(link.count("<NetworkLink>"), 1)  # one link to sync.kml, never rewritten
        self.assertIn("<href>sync.kml</href>", link)
        with open(self.e.sync_path, encoding="utf-8") as fh:
            sync = fh.read()
        ET.fromstring(sync.encode("utf-8"))
        self.assertEqual(sync.count("<NetworkLink>"), 2)  # the view, and your layers
        self.assertIn("<refreshInterval>0.3</refreshInterval>", sync)  # faster than the 1 s of 2.1

    def test_history_date_goes_with_the_view(self):
        self.e.set_on(True)
        self.assertNotIn("gx:", self.view())  # Google Earth decides, as before
        self.e.set_history("2019-06-01")
        v = self.view()
        ET.fromstring(v.encode("utf-8"))
        self.assertIn("<gx:TimeStamp><when>2019-06-01</when></gx:TimeStamp>", v)
        self.assertIn('name="historicalimagery" enabled="1"', v)
        self.assertLess(v.index("gx:TimeStamp"), v.index("<longitude>"))  # where KML wants it
        self.e.set_history(HISTORY_NEWEST)
        self.assertIn('name="historicalimagery" enabled="0"', self.view())
        self.assertNotIn("TimeStamp", self.view())
        self.e.set_history("")
        self.assertNotIn("gx:", self.view())

    def test_geometries_become_kml(self):
        poly = geometry_kml(QgsGeometry.fromWkt("POLYGON((31 30, 31.1 30, 31.1 30.1, 31 30, 31 30),"
                                                "(31.02 30.01, 31.03 30.01, 31.03 30.02, 31.02 30.01))"))
        self.assertIn("<outerBoundaryIs>", poly)
        self.assertIn("<innerBoundaryIs>", poly)
        self.assertIn("31.00000000,30.00000000,0", poly)
        multi = geometry_kml(QgsGeometry.fromWkt("MULTIPOLYGON(((0 0, 1 0, 1 1, 0 0)),((5 5, 6 5, 6 6, 5 5)))"))
        self.assertEqual(multi.count("<Polygon>"), 2)
        self.assertTrue(multi.startswith("<MultiGeometry>"))
        self.assertIn("<LineString>", geometry_kml(QgsGeometry.fromWkt("LINESTRING(0 0, 1 1)")))
        self.assertIn("<Point>", geometry_kml(QgsGeometry.fromWkt("POINT(1 2)")))
        curve = geometry_kml(QgsGeometry.fromWkt("CIRCULARSTRING(0 0, 1 1, 2 0)"))
        self.assertGreater(curve.count(",0 "), 3)  # straightened into many points
        for empty in (None, QgsGeometry(), QgsGeometry.fromWkt("POLYGON EMPTY")):
            self.assertEqual(geometry_kml(empty), "")

    def test_google_earth_is_opened_again_when_it_was_closed(self):
        pid = {"now": None}  # Google Earth not running
        self.e.pid_of = lambda: pid["now"]
        self.e.set_on(True)
        self.assertEqual(len(self.opened), 1)  # started Google Earth with the link
        pid["now"] = 501  # it came up
        self.e._check_earth()
        self.assertEqual(len(self.opened), 1)  # it opened the link itself: no duplicate
        self.e.set_on(False)
        self.e.set_on(True)
        self.assertEqual(len(self.opened), 1)  # same Google Earth still has it
        pid["now"] = None  # closed by the user...
        self.e.set_on(False)
        self.e.set_on(True)
        self.assertEqual(len(self.opened), 2)  # ...pressing the button opens it again (the reported bug)
        pid["now"] = 777
        self.e._check_earth()
        self.assertEqual(len(self.opened), 2)
        pid["now"] = 900  # closed and opened again by hand while the sync is on
        self.e._check_earth()
        self.assertEqual(len(self.opened), 3)
        self.e._check_earth()
        self.assertEqual(len(self.opened), 3)

    def test_where_google_earth_cant_be_seen_it_opens_once(self):
        from horus_qc.ui.earth import UNKNOWN

        self.e.pid_of = lambda: UNKNOWN
        self.e.set_on(True)
        self.e.set_on(False)
        self.e.set_on(True)
        self.assertEqual(len(self.opened), 1)

    def test_too_many_features_ask_to_zoom_in(self):
        lyr = make_layer("building", {"a": sq(500000, 0, 10), "b": sq(500050, 0, 10), "c": sq(500100, 0, 10)},
                         crs="EPSG:32631")
        folder, n = _features_kml(lyr, self.canvas, "building", "Buildings", limit=2)
        self.assertEqual(n, 0)
        self.assertIn("zoom in", folder)
        folder, n = _features_kml(lyr, self.canvas, "building", "Buildings", limit=10)
        self.assertEqual(n, 3)
        QgsProject.instance().removeMapLayer(lyr.id())


    def sync_text(self):
        with open(self.e.sync_path, encoding="utf-8") as fh:
            return fh.read()

    def test_stuck_links_are_healed_while_the_map_moves(self):
        clock = {"t": 1000.0}
        self.e.clock = lambda: clock["t"]
        self.e.set_on(True)
        first = self.sync_text()
        with open(self.e.link_path, encoding="utf-8") as fh:
            link = fh.read()
        self.canvas.setExtent(QgsRectangle(500100, 0, 500500, 300))
        spin(0.3)
        self.assertEqual(self.sync_text(), first)  # not yet: fresh links at most every half minute
        clock["t"] += 31
        self.canvas.setExtent(QgsRectangle(500200, 0, 500600, 300))
        spin(0.3)
        self.assertNotEqual(self.sync_text(), first)  # Google Earth rebuilds its links: a stuck one works again
        with open(self.e.link_path, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), link)  # the file opened in Google Earth never changes
        before = len(self.opened)
        self.e.reopen()
        self.assertEqual(len(self.opened), before + 1)

    def test_unchanged_files_are_not_written_again(self):
        self.e.layers_source = lambda limit: "<name>same</name>"
        self.e.set_on(True)
        stamp = os.stat(self.e.layers_path).st_mtime_ns
        os.utime(self.e.layers_path, ns=(1, 1))
        self.e._write_layers()
        self.assertEqual(os.stat(self.e.layers_path).st_mtime_ns, 1)  # same text: left alone
        self.e.layers_source = lambda limit: "<name>changed</name>"
        self.e._write_layers()
        self.assertNotEqual(os.stat(self.e.layers_path).st_mtime_ns, 1)
        self.assertTrue(stamp)

    def test_light_mode_for_a_slow_computer(self):
        limits = []
        self.e.layers_source = lambda limit: limits.append(limit) or ""
        self.e.set_on(True)
        self.assertIn("<refreshInterval>0.3</refreshInterval>", self.sync_text())
        self.e.set_speed("light")
        sync = self.sync_text()
        self.assertIn("<refreshInterval>1.0</refreshInterval>", sync)  # the camera once a second
        self.assertIn("<refreshInterval>6.0</refreshInterval>", sync)
        self.e._write_layers()
        self.assertEqual((limits[0], limits[-1]), (1500, 400))  # fewer features to draw
        self.assertGreaterEqual(self.e._hold.interval(), 3000)  # a slow Google Earth still gets the camera
        self.e.set_speed("normal")
        self.assertIn("<refreshInterval>0.3</refreshInterval>", self.sync_text())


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
        from horus_qc.ui.markers import ErrorMarks, problems_layer

        QgsProject.instance().removeAllMapLayers()
        lyr = make_layer("building", {"a": sq(0, 0, 10)}, crs="EPSG:4326")
        mk = lambda fid, wkt: QcError("b_null", lyr.id(), "b", fid, QgsGeometry.fromWkt(wkt), "m")  # noqa: E731
        errors = [mk(1, "POINT(31 30)"), mk(2, "POINT(31 9000)"), mk(3, "POINT(31.1 30)")]
        canvas = QgsMapCanvas()
        canvas.setDestinationCrs(QgsCoordinateReferenceSystem("EPSG:32636"))
        marks = ErrorMarks(canvas)
        marks.rebuild(errors)
        self.assertEqual(marks.count, 2)
        self.assertEqual(problems_layer(errors, QgsCoordinateReferenceSystem("EPSG:32636")).featureCount(), 2)
        self.assertEqual(len(QgsProject.instance().mapLayers()), 1)  # only the building layer: no marker layer
        marks.cleanup()


class SavedSettings(unittest.TestCase):
    KEYS = ("enabled_checks", "known_checks", "reviewer", "editor", "target_counts", "nudge_m", "stats/2026-01-01",
            "count_since")

    def setUp(self):
        s = QSettings()
        self.keep = {k: s.value(PREFIX + k) for k in self.KEYS}

    def tearDown(self):
        s = QSettings()
        for k, v in self.keep.items():
            s.remove(PREFIX + k) if v is None else s.setValue(PREFIX + k, v)

    def test_upgrade_from_1x_keeps_choices_and_forgets_the_rest(self):
        s = QSettings()
        for k in ("editor", "known_checks"):
            s.remove(PREFIX + k)
        s.setValue(PREFIX + "enabled_checks", "b_null,b_overlap,b_tiny,c_new")  # as saved by 1.2
        s.setValue(PREFIX + "reviewer", "Ahmed")
        s.setValue(PREFIX + "target_counts", "worked")
        s.setValue(PREFIX + "nudge_m", 0.5)
        s.setValue(PREFIX + "stats/2026-01-01", "{}")
        got = QcSettings.load()
        self.assertEqual(got.enabled_checks, {"b_null", "b_overlap"})
        self.assertEqual((got.editor, got.target_counts), ("Ahmed", "buildings"))
        for name in OBSOLETE + ("stats/2026-01-01",):
            self.assertFalse(s.contains(PREFIX + name), name)
        got.save()
        self.assertEqual(QcSettings.load().editor, "Ahmed")

    def test_the_count_start_stays_until_start_new_count(self):
        s = QSettings()
        s.remove(COUNT_SINCE)
        first = count_since()
        self.assertEqual(first, today_text() + " 00:00:00")  # an update from 2.0 keeps today's edits counted
        s.setValue(COUNT_SINCE, "2026-03-01 20:00:00")  # a count started last night
        self.assertEqual(count_since(), "2026-03-01 20:00:00")  # not moved by the date changing
        moved = start_new_count()
        self.assertEqual(count_since(), moved)
        self.assertGreaterEqual(moved, today_text())
        s.setValue(COUNT_SINCE, "garbage")
        self.assertEqual(count_since(), today_text() + " 00:00:00")


class AlleyHelpers(unittest.TestCase):
    def setUp(self):
        from osgeo import gdal

        QgsProject.instance().removeAllMapLayers()
        self.dir = tempfile.mkdtemp()
        self.rasters = []
        for name in ("top", "under"):
            path = os.path.join(self.dir, name + ".tif")
            ds = gdal.GetDriverByName("GTiff").Create(path, 4, 4, 3)
            ds.SetGeoTransform((500000, 1, 0, 300, 0, -1))
            ds = None
            lyr = QgsRasterLayer(path, name)
            QgsProject.instance().addMapLayer(lyr)
            self.rasters.append(lyr)
        # Layers-panel order: "top" above "under"
        root = QgsProject.instance().layerTreeRoot()
        node = root.findLayer(self.rasters[0].id())
        clone = node.clone()
        root.insertChildNode(0, clone)
        node.parent().removeChildNode(node)

    def tearDown(self):
        QgsProject.instance().removeAllMapLayers()

    def test_shadow_boost_and_back(self):
        from horus_qc.ui.alleys import ORIGINAL, ShadowBoost, restore_left_boosts

        b = ShadowBoost()
        b.set_on(True)
        for lyr in self.rasters:
            f = lyr.brightnessFilter()
            self.assertEqual((f.contrast(), f.brightness()), (45, -12))
        later = QgsRasterLayer(self.rasters[0].source(), "added later")
        QgsProject.instance().addMapLayer(later)
        self.assertEqual(later.brightnessFilter().contrast(), 45)  # new imagery is boosted too
        b.set_on(False)
        for lyr in self.rasters + [later]:
            f = lyr.brightnessFilter()
            self.assertEqual((f.contrast(), f.brightness()), (0, 0))
            self.assertEqual(lyr.customProperty(ORIGINAL, ""), "")
        # a project saved with the boost on comes back normal
        f = self.rasters[1].brightnessFilter()
        f.setContrast(55)
        f.setBrightness(-2)
        self.rasters[1].setCustomProperty(ORIGINAL, "10,10")
        restore_left_boosts()
        self.assertEqual((f.contrast(), f.brightness()), (10, 10))
        b.cleanup()

    def test_blink_switches_the_top_imagery(self):
        from horus_qc.ui.alleys import Blink

        bl = Blink()
        msgs = []
        bl.message.connect(lambda text, _lvl: msgs.append(text))
        bl.set_on(True)
        self.assertTrue(bl.on)
        self.assertIn("top ↔ under", msgs[-1])
        top = self.rasters[0]
        bl.set_on(False)
        top.setOpacity(0.8)  # the user's own opacity is given back afterwards
        bl.set_on(True)
        node = QgsProject.instance().layerTreeRoot().findLayer(top.id())
        states = set()
        end = time.time() + 2.0
        while time.time() < end:
            QCoreApplication.processEvents()
            states.add(top.opacity())
            time.sleep(0.02)
        self.assertEqual(states & {0.0, 1.0}, {0.0, 1.0})  # it blinked
        self.assertTrue(node.itemVisibilityChecked())  # the tick never changes: no white flashes
        bl.set_on(False)
        self.assertAlmostEqual(top.opacity(), 0.8)
        # a project saved mid-blink comes back with its opacity
        from horus_qc.ui.alleys import BLINK_ORIGINAL, restore_left_boosts

        top.setOpacity(0.0)
        top.setCustomProperty(BLINK_ORIGINAL, "0.8")
        restore_left_boosts()
        self.assertAlmostEqual(top.opacity(), 0.8)
        QgsProject.instance().layerTreeRoot().findLayer(self.rasters[1].id()).setItemVisibilityChecked(False)
        bl.set_on(True)  # only one imagery ticked: nothing to compare
        self.assertFalse(bl.on)
        self.assertIn("needs two imagery layers", msgs[-1])
        bl.cleanup()

    def test_winter_date(self):
        import datetime

        from horus_qc.ui.earth import winter_date

        self.assertEqual(winter_date(datetime.date(2026, 12, 4)), "2026-01-15")
        self.assertEqual(winter_date(datetime.date(2026, 1, 10)), "2025-01-15")
