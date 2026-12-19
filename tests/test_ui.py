"""Smoke-test the real plugin UI headless: panel, background check, list, live checks, edit log, settings."""

import datetime
import os
import tempfile
import time
import unittest

from qgis.PyQt.QtCore import QCoreApplication, Qt
from qgis.core import QgsCoordinateReferenceSystem, QgsFeature, QgsGeometry, QgsProject, QgsRectangle

from horus_qc.core.jobs import SCOPE_ALL, SCOPE_EXTENT, SCOPE_GRID_SELECTED
from tests.fixtures import BUILDINGS, GRID, ROADS, fid_of, make_layer, sq


def wait_for(cond, timeout=20.0):
    end = time.time() + timeout
    while time.time() < end:
        QCoreApplication.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    return False


class UiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from qgis.testing.mocked import get_iface

        cls.iface = get_iface()

    def setUp(self):
        QgsProject.instance().removeAllMapLayers()
        self.b = make_layer("building", BUILDINGS, name="buildings")
        self.r = make_layer("road", ROADS, name="roads")
        self.g = make_layer("grid", GRID, name="grid zones")
        canvas = self.iface.mapCanvas()
        canvas.setDestinationCrs(QgsCoordinateReferenceSystem("EPSG:32636"))
        canvas.setExtent(QgsRectangle(-300, -100, 1100, 600))
        from horus_qc.plugin import HorusQcPlugin

        self.plugin = HorusQcPlugin(self.iface)
        self.plugin.initGui()
        self.plugin.toggle_panel(True)
        self.dock = self.plugin.dock

    def tearDown(self):
        self.dock.chk_live.setChecked(False)
        self.plugin.unload()
        for lyr in (self.b, self.r):
            if lyr.isEditable():
                lyr.rollBack()

    def set_area(self, scope):
        self.dock.cb_area.setCurrentIndex(self.dock.cb_area.findData(scope))

    def run_checks(self):
        d = self.dock
        d.run_checks()
        self.assertTrue(wait_for(lambda: d.task is None), "task did not finish")
        return d.errors

    def test_check_edit_log_and_coverage(self):
        d = self.dock
        self.assertEqual([d.tabs.tabText(i).split() for i in range(d.tabs.count())],
                         [["1", "Check"], ["2", "Edit", "log"], ["3", "Coverage"]])
        for gone in ("btn_fix", "review", "btn_review"):
            self.assertFalse(hasattr(d, gone), gone)
        for module in ("horus_qc.core.fixes", "horus_qc.ui.review", "horus_qc.core.review", "horus_qc.core.block"):
            with self.assertRaises(ImportError):
                __import__(module)

    def test_autodetect_and_auto_area(self):
        d = self.dock
        self.assertIs(d.buildings(), self.b)
        self.assertIs(d.roads(), self.r)
        self.assertIs(d.grid(), self.g)
        self.assertEqual(d.current_scope(), SCOPE_EXTENT)  # nothing selected in the grid
        self.assertIn("map", d.lbl_area.text())
        self.g.selectAll()
        self.assertEqual(d.current_scope(), SCOPE_GRID_SELECTED)
        self.assertIn("1 selected grid cell", d.lbl_area.text())

    def test_check_groups_navigation_ignore_export(self):
        d = self.dock
        self.set_area(SCOPE_ALL)
        errors = self.run_checks()
        self.assertGreater(len(errors), 20)
        # one group per problem type, children = problems
        self.assertEqual(d.tree.topLevelItemCount(), len({e.check for e in errors if e.status == "open"}))
        self.assertEqual(len(d.order), sum(1 for e in errors if e.status == "open"))
        self.assertEqual(d.marks.count, sum(1 for e in errors if not e.geometry.isNull()))
        self.assertEqual(QgsProject.instance().mapLayersByName("Horus QC errors"), [])  # dots only, no layer
        self.assertIsNone(QgsProject.instance().layerTreeRoot().findGroup("Horus QC"))
        # first problem is selected, with guidance and no fix wording
        i0, e0 = d.selected_error()
        self.assertEqual(i0, d.order[0])
        self.assertIn("What to do", d.guide.toPlainText())
        self.assertNotIn("fix", d.guide.toPlainText().lower())
        d.step_error(1)
        self.assertEqual(d.selected_error()[0], d.order[1])
        d.step_error(-1)
        # ignore removes it from the list and remembers it
        n = len(d.order)
        marked = d.marks.count
        d.ignore_selected()
        self.assertEqual(len(d.order), n - 1)
        self.assertEqual(d.marks.count, marked - 1)
        self.assertIn(e0.key, d.ignored_keys())
        errors = self.run_checks()
        self.assertNotIn(e0.key, [errors[i].key for i in d.order])
        out = tempfile.mkdtemp()
        d._export_csv(os.path.join(out, "e.csv"))
        d._export_gpkg(os.path.join(out, "e.gpkg"))
        self.assertTrue(os.path.getsize(os.path.join(out, "e.csv")) > 100)
        self.assertTrue(os.path.exists(os.path.join(out, "e.gpkg")))

    def live(self, on=True):
        self.dock.chk_live.setChecked(on)
        self.assertTrue(wait_for(lambda: self.dock.task is None), "first check did not finish")

    def moved(self, label, dx, dy=0.0, layer=None):
        layer = layer or self.b
        fid = fid_of(layer, label)
        g = QgsGeometry(layer.getFeature(fid).geometry())
        g.translate(dx, dy)
        layer.changeGeometry(fid, g)
        return fid

    def problems(self, fid, layer=None):
        layer = layer or self.b
        same_layer = lambda e: e.other_layer_id in ("", e.layer_id)  # noqa: E731
        return sorted(e.check for e in self.dock.errors if e.status == "open" and e.layer_id == layer.id()
                      and (e.fid == fid or (e.fid2 == fid and same_layer(e))))

    def test_live_checks_update_the_list_while_editing(self):
        d = self.dock
        self.set_area(SCOPE_ALL)
        self.live()
        self.assertTrue(d.area_checked)  # switching on lists what is already wrong
        self.assertIn("b_duplicate", [e.check for e in d.errors])
        extent = self.iface.mapCanvas().extent()
        self.b.startEditing()
        fid = self.moved("clean", 1201, 5)  # onto the road at x=1000
        self.assertTrue(wait_for(lambda: "b_on_road" in self.problems(fid), 5), "live check did not add it")
        self.assertEqual(self.iface.mapCanvas().extent(), extent)  # the map stays where you edit
        self.moved("clean", -1201, -5)  # back where it was: the problem goes away
        self.assertTrue(wait_for(lambda: not self.problems(fid), 5), self.problems(fid))
        # deleting one of a duplicate pair clears the pair
        a, b = fid_of(self.b, "dup_a"), fid_of(self.b, "dup_b")
        self.assertIn("b_duplicate", self.problems(a))
        self.b.deleteFeature(b)
        self.assertTrue(wait_for(lambda: "b_duplicate" not in self.problems(a), 5))
        # undo brings it back
        self.b.undoStack().undo()
        self.assertTrue(wait_for(lambda: "b_duplicate" in self.problems(a), 5))

    def test_editing_a_road_rechecks_the_buildings_next_to_it(self):
        self.set_area(SCOPE_ALL)
        self.live()
        on_road = fid_of(self.b, "onroad")
        self.assertIn("b_on_road", self.problems(on_road))
        self.r.startEditing()
        self.moved("through", 0, 30, self.r)  # the road moves away from the building
        self.assertTrue(wait_for(lambda: "b_on_road" not in self.problems(on_road), 5))

    def test_new_building_problems_follow_it_through_save(self):
        self.set_area(SCOPE_ALL)
        self.live()
        self.b.startEditing()
        f = QgsFeature(self.b.fields())
        g = QgsGeometry.fromWkt(sq(-200, 0, 10))  # on top of "clean"
        g.convertToMultiType()
        f.setGeometry(g)
        f["name"] = "copy"
        self.b.addFeature(f)
        self.assertTrue(wait_for(lambda: any(e.fid < 0 for e in self.dock.errors), 5))
        self.assertTrue(self.b.commitChanges())
        new = fid_of(self.b, "copy")
        self.assertTrue(wait_for(lambda: "b_duplicate" in self.problems(new), 5))
        self.assertFalse(any(e.fid < 0 or (e.fid2 is not None and e.fid2 < 0) for e in self.dock.errors))

    def test_live_off_leaves_the_list_alone(self):
        d = self.dock
        self.set_area(SCOPE_ALL)
        self.run_checks()
        before = [e.key for e in d.errors]
        self.b.startEditing()
        self.moved("clean", 1201, 5)
        wait_for(lambda: False, 0.8)
        self.assertEqual([e.key for e in d.errors], before)

    def test_edit_log_shows_saved_buildings_and_roads(self):
        d = self.dock
        self.g.setDisplayExpression('"name"')
        self.b.startEditing()
        self.moved("clean", 1)
        self.assertTrue(self.b.commitChanges())
        short = fid_of(self.r, "short")
        self.r.startEditing()
        self.r.deleteFeature(short)
        self.assertTrue(self.r.commitChanges())
        rows = [[d.log.topLevelItem(i).text(c) for c in range(4)] for i in range(d.log.topLevelItemCount())]
        self.assertEqual([r[1:] for r in rows], [["Road #%d" % short, "deleted", ""],
                                                  ["Building #%d" % fid_of(self.b, "clean"), "changed", "cell"]])
        self.assertIn("Buildings: 0 new · 1 changed", d.lbl_stats.text())
        self.assertIn("Roads: 0 new · 0 changed · 1 deleted", d.lbl_stats.text())
        self.assertEqual(d.pb_today.value(), 1)
        # the fixture grid has no date field: the grid on the map view is listed, its buildings counted
        rows = [[d.grids.topLevelItem(i).text(c) for c in range(1, 6)] for i in range(d.grids.topLevelItemCount())]
        self.assertEqual(rows, [["cell", str(cells_inside(self.b)), "1", str(cells_inside(self.b) - 1), ""]])
        self.assertIn("No date field", d.lbl_grid_fields.text())
        d._zoom_to_logged(d.log.topLevelItem(1))
        self.assertEqual(self.b.selectedFeatureIds(), [fid_of(self.b, "clean")])
        out = os.path.join(tempfile.mkdtemp(), "r.csv")
        d.write_report(out)
        with open(out, encoding="utf-8-sig") as fh:
            self.assertIn("changed", fh.read())
        with open(out.replace(".csv", "_summary.csv"), encoding="utf-8-sig") as fh:
            self.assertIn("TOTAL", fh.read())

    def test_your_grids_from_the_daily_grid_table(self):
        import datetime

        from qgis.PyQt.QtCore import QDateTime
        from qgis.core import QgsVectorLayer

        d = self.dock
        grids = QgsVectorLayer("Polygon?crs=EPSG:32636&field=grid_no:integer&field=assigned:datetime"
                               "&field=buildings:integer", "today grids", "memory")
        now = QDateTime.currentDateTime()
        rows = ((7, now.addSecs(-3600), 640, "POLYGON((-250 -50, 950 -50, 950 50, -250 50, -250 -50))"),
                (8, now.addSecs(-3 * 86400), 500, "POLYGON((0 150, 100 150, 100 250, 0 250, 0 150))"))
        feats = []
        for no, when, count, wkt in rows:
            f = QgsFeature(grids.fields())
            f.setAttributes([no, when, count])
            f.setGeometry(QgsGeometry.fromWkt(wkt))
            feats.append(f)
        grids.dataProvider().addFeatures(feats)
        QgsProject.instance().addMapLayer(grids)
        d.cb_grid.setLayer(grids)
        table = lambda: [[d.grids.topLevelItem(i).text(c) for c in range(1, 6)]  # noqa: E731
                         for i in range(d.grids.topLevelItemCount())]
        self.assertEqual([r[:4] for r in table()], [["7", "640", "0", "640"], ["Total (1)", "640", "0", "640"]])
        # grid 8 is three days old; the target is the buildings of your grids, no calculator needed
        self.assertTrue(d.pb_today.format().endswith("/ 640 buildings (your 1 grid)"), d.pb_today.format())
        self.assertRegex(table()[0][4], r"^22 h 5\d min$|^23 h 00 min$")
        self.assertIn("buildings: buildings", d.lbl_grid_fields.text())
        # saved edits inside grid 7 count as edited
        self.b.startEditing()
        for label in ("clean", "dup_a"):
            fid = fid_of(self.b, label)
            g = QgsGeometry(self.b.getFeature(fid).geometry())
            g.translate(0.5, 0)
            self.b.changeGeometry(fid, g)
        self.assertTrue(self.b.commitChanges())
        self.assertEqual([r[:4] for r in table()], [["7", "640", "2", "638"], ["Total (1)", "640", "2", "638"]])
        # a second grid handed out: both are added up
        f = QgsFeature(grids.fields())
        f.setAttributes([9, now.addSecs(-600), 260])
        f.setGeometry(QgsGeometry.fromWkt("POLYGON((2000 0, 2100 0, 2100 100, 2000 100, 2000 0))"))
        grids.dataProvider().addFeatures([f])
        d.refresh_grids()
        self.assertEqual(table()[-1][:4], ["Total (2)", "900", "2", "898"])
        self.assertEqual(d.target(), (900, "2 grids"))
        d.settings.target_from_grids = False  # the number in Settings instead
        self.assertEqual(d.target(), (max(1, d.settings.daily_target), ""))
        d.settings.target_from_grids = True
        grids.dataProvider().deleteFeatures([f.id() for f in grids.getFeatures() if f["grid_no"] == 9])
        d.refresh_grids()
        newest = self.dock.store.edits_since(datetime.date.today().isoformat())[:2]  # this test's two saved edits
        self.assertEqual([r[6] for r in newest], ["7", "7"])  # logged with the grid's ID
        # the daily table changes: Horus follows it by itself
        grids.startEditing()
        grids.changeAttributeValue(1, 2, 700)
        self.assertTrue(wait_for(lambda: table() and table()[0][1] == "700", 5))
        grids.rollBack()
        d._zoom_to_grid(d.grids.topLevelItem(0))
        self.assertEqual(grids.selectedFeatureIds(), [1])

    def test_grid_done_button(self):
        d = self.dock
        self.g.selectAll()
        d.toggle_grid_done()
        self.assertIn("Grids done: 1", d.lbl_grids.text())
        d.toggle_grid_done()
        self.assertIn("Grids done: 0", d.lbl_grids.text())
        self.g.removeSelection()
        self.iface.mapCanvas().setCenter(QgsGeometry.fromWkt("POINT(0 0)").asPoint())
        d.toggle_grid_done()  # the cell at the map centre
        self.assertIn("Grids done: 1", d.lbl_grids.text())
        d.toggle_grid_done()

    def test_google_earth_button(self):
        d = self.dock
        opened = []
        d.earth.opener = lambda p: opened.append(p) or True
        d.btn_earth.setChecked(True)
        self.assertTrue(d.earth.on)
        self.plugin.act_earth.trigger()
        self.assertFalse(d.btn_earth.isChecked())
        self.assertEqual(len(opened), 1)

    def test_google_earth_shows_your_layers_and_problems(self):
        import xml.etree.ElementTree as ET  # nosec B405 - tests parse KML Horus wrote

        from horus_qc.core.settings import EARTH_HISTORY, EARTH_LAYERS
        from qgis.PyQt.QtCore import QSettings

        d = self.dock
        keep = {k: QSettings().value(k) for k in (EARTH_LAYERS, EARTH_HISTORY)}
        try:
            QSettings().remove(EARTH_LAYERS)  # all four by default
            self.set_area(SCOPE_ALL)
            self.run_checks()
            self.iface.mapCanvas().setExtent(QgsRectangle(-300, -100, 1100, 600))  # the check zoomed to one problem
            d.earth.opener = lambda p: True
            d.btn_earth.setChecked(True)
            layers = lambda: open(d.earth.layers_path, encoding="utf-8").read()  # noqa: E731
            wait_for(lambda: False, 1.3)
            kml = layers()
            ET.fromstring(kml.encode("utf-8"))
            for folder in ("<name>Grid</name>", "<name>Buildings (", "<name>Roads (", "<name>Problems ("):
                self.assertIn(folder, kml)
            self.assertIn("<name>cell</name>", kml)  # the grid cell's label
            self.assertGreater(kml.count('styleUrl>#problem_'), 5)
            self.assertIn('styleUrl>#selected<', kml)  # the first problem is selected
            # what you edit shows up without saving
            before = kml.count("<Placemark>")
            self.b.startEditing()
            f = QgsFeature(self.b.fields())
            f.setGeometry(QgsGeometry.fromWkt(sq(300, 300, 8)))
            self.b.addFeature(f)
            wait_for(lambda: False, 1.3)
            self.assertGreater(layers().count("<Placemark>"), before)
            # switch kinds off from the menu
            d._fill_earth_menu()
            labels = [a.text() for a in d.earth_menu.actions()]
            self.assertIn("My buildings", labels)
            self.assertIn("Newest imagery", labels)
            d.set_earth_layer("buildings", False)
            wait_for(lambda: False, 1.3)
            self.assertNotIn("<name>Buildings (", layers())
            self.assertIn("<name>Roads (", layers())
            # the imagery date, kept for next time
            d.set_earth_history("2018-03-01")
            self.assertIn("2018-03-01", open(d.earth.view_path, encoding="utf-8").read())
            self.assertEqual(QSettings().value(EARTH_HISTORY), "2018-03-01")
            # off: your layers leave Google Earth
            d.btn_earth.setChecked(False)
            self.assertNotIn("<Placemark>", layers())
        finally:
            for k, v in keep.items():
                QSettings().setValue(k, v) if v is not None else QSettings().remove(k)
            d.earth.history = ""

    def test_hide_marks_sits_next_to_live_and_base_hint_is_gone(self):
        d = self.dock
        tab = d.tabs.widget(0)
        self.assertLess(d.btn_marks.mapTo(tab, d.btn_marks.rect().topLeft()).y(),
                        d.tree.mapTo(tab, d.tree.rect().topLeft()).y())  # above the list, not in the bottom corner
        self.assertFalse(hasattr(d, "btn_hint"))
        self.assertFalse(any("Base hint" in a.text() for a in self.plugin.actions))

    def test_a_refused_save_is_explained(self):
        d = self.dock
        d.saves.wait_ms = 50
        self.b.startEditing()
        f = QgsFeature(self.b.fields())
        g = QgsGeometry.fromWkt(sq(-195, 2, 10))  # half on top of the "clean" building
        g.convertToMultiType()
        f.setGeometry(g)
        self.b.addFeature(f)
        edge = QgsFeature(self.b.fields())
        g = QgsGeometry.fromWkt(sq(-120, 40, 10, 20))  # across the grid cell's edge
        g.convertToMultiType()
        edge.setGeometry(g)
        self.b.addFeature(edge)
        seen = []
        d.saves.refused.connect(lambda *a: seen.append(a))
        self.b.beforeCommitChanges.emit(False)  # QGIS starts saving... and refuses: nothing is committed
        self.assertTrue(wait_for(lambda: seen, 5))
        layer, problems, reasons, _errors = seen[0]
        self.assertIs(layer, self.b)
        checks = {e.check for e in problems}
        self.assertIn("b_overlap", checks)
        self.assertIn("b_crosses_grid", checks)
        self.assertTrue(all(e.fid < 0 for e in problems))  # only the unsaved buildings
        self.assertTrue({e.check for e in d.errors} >= checks)  # now on the Check tab
        self.assertEqual(d.tabs.currentIndex(), 0)
        text = d.refused_text(self.b, problems, reasons)
        self.assertIn("wasn't saved", text)
        self.assertIn("overlapping buildings", text)
        self.assertIn("building crosses grid edge", text)
        self.assertTrue(self.b.isEditable() and self.b.isModified())  # Horus never touches the edits
        # a save that goes through says nothing
        seen.clear()
        self.b.beforeCommitChanges.emit(False)
        self.b.afterCommitChanges.emit()  # (signals only: the shared test log stays clean)
        wait_for(lambda: False, 0.3)
        self.assertEqual(seen, [])
        self.b.rollBack()

    def test_qgis_reasons_in_plain_words(self):
        from horus_qc.ui.saveguard import plain_reasons

        said = ["ERROR: 1 feature(s) not added.", "Provider errors:",
                "  PostGIS error while adding features: ERROR:  new row violates check constraint \"no_overlap\""]
        meanings = [m for m, _t in plain_reasons(said)]
        self.assertTrue(meanings[0].startswith("A rule of the table refused the edit"))
        self.assertIn("New buildings were refused by the table.", meanings)
        lost = plain_reasons(["ERROR: 1 feature(s) not removed.", "server closed the connection unexpectedly"])
        self.assertIn("connection to the database was lost", lost[0][0])
        self.assertEqual(plain_reasons([]), [])

    def test_unsaved_for_long_gets_a_reminder(self):
        d = self.dock
        self.b.startEditing()
        fid = fid_of(self.b, "clean")
        g = QgsGeometry(self.b.getFeature(fid).geometry())
        g.translate(0.5, 0)
        self.b.changeGeometry(fid, g)
        d._update_unsaved()
        self.assertTrue(d.lbl_unsaved.isHidden())
        d.saves._first_edit[self.b.id()] -= datetime.timedelta(minutes=20)
        d._update_unsaved()
        self.assertFalse(d.lbl_unsaved.isHidden())
        self.assertIn("1 unsaved building edit for 20 min", d.lbl_unsaved.text())
        self.b.rollBack()
        d._update_unsaved()
        self.assertTrue(d.lbl_unsaved.isHidden())

    def test_log_in_a_folder_follows_you_to_another_computer(self):
        from horus_qc.core.settings import LOG_FILE, count_since
        from horus_qc.core.store import LocalStore, default_path, log_file_in
        from qgis.PyQt.QtCore import QSettings

        d = self.dock
        folder = tempfile.mkdtemp()
        here = d.store.path
        try:
            d.store.log_edits([("2026-12-01 09:00:00", "me", "L", "building", "b", "pk:1", "added", "7")])
            path = log_file_in(folder, "Ammar Y")
            self.assertEqual(os.path.basename(path), "horus_log_Ammar_Y.sqlite")
            self.assertTrue(d.use_log_file(path))
            self.assertEqual(d.store.path, path)
            self.assertEqual(QSettings().value(LOG_FILE), path)
            self.assertTrue(d.store.edits_since("2026-12-01 00:00:00"))  # this computer's log came along
            d.settings.daily_target = 345
            d.settings.save()  # settings are written into the log file too
            started = count_since(d.store)
            # "another computer": a fresh profile pointing at the same file
            other = LocalStore(path)
            self.assertIn('"daily_target": 345', other.meta("settings"))
            self.assertEqual(other.meta("count_since"), started)
            other.close()
            # back to this computer: nothing is lost
            self.assertTrue(d.use_log_file(""))
            self.assertEqual(d.store.path, default_path())
            self.assertTrue(d.store.edits_since("2026-12-01 00:00:00"))
            self.assertEqual(QSettings().value(LOG_FILE), "")
        finally:
            d.use_log_file("")
            QSettings().remove(LOG_FILE)
            self.assertEqual(d.store.path, here)

    def test_settings_show_the_grid_fields_found(self):
        from horus_qc.ui.settings_dialog import SettingsDialog
        from qgis.core import QgsVectorLayer

        grids = QgsVectorLayer("Polygon?crs=EPSG:32636&field=grid_no:integer&field=assigned:datetime"
                               "&field=buildings:integer", "today grids", "memory")
        QgsProject.instance().addMapLayer(grids)
        self.dock.cb_grid.setLayer(grids)
        for name in ("grid_id_field", "grid_date_field", "grid_count_field"):
            setattr(self.dock.settings, name, "")
        dlg = SettingsDialog(self.dock)
        self.assertEqual((dlg.cb_id.currentField(), dlg.cb_date.currentField(), dlg.cb_count.currentField()),
                         ("grid_no", "assigned", "buildings"))  # filled in, nothing to choose
        self.assertEqual(self.dock.settings.grid_id_field, "")  # and not frozen: a new table is read again
        dlg.close()

    def test_alley_helpers_are_in_the_menus(self):
        d = self.dock
        d._fill_imagery_menu()
        names = [a.text() for a in d.imagery_menu.actions()]
        self.assertIn("Shadow boost: stronger contrast", names)
        self.assertIn("Blink compare: top imagery off and on", names)
        d._fill_earth_menu()
        self.assertTrue(any(a.text().startswith("Winter imagery, long shadows") for a in d.earth_menu.actions()))
        self.plugin.act_boost.trigger()
        self.assertTrue(d.boost.on)
        self.plugin.act_boost.trigger()
        self.assertFalse(d.boost.on)
        self.plugin.act_blink.trigger()  # no imagery in the test project: refused, stays off
        self.assertFalse(d.blink.on)

    def test_reference_button_hidden_when_switched_off(self):
        d = self.dock
        self.assertFalse(d.btn_reference.isHidden())
        d.settings.reference_allowed = False
        try:
            d._apply_reference_allowed()
            self.assertTrue(d.btn_reference.isHidden())
        finally:
            d.settings.reference_allowed = True
            d._apply_reference_allowed()
        self.assertFalse(d.btn_reference.isHidden())

    def test_imagery_menu_and_next_action(self):
        d = self.dock
        d._fill_imagery_menu()
        names = [a.text() for a in d.imagery_menu.actions() if a.text()]
        self.assertEqual(names[0], "Esri World Imagery")
        self.assertIn("No imagery", names)
        self.plugin.act_imagery.trigger()
        self.assertEqual(d.btn_imagery.text(), "Imagery: Esri World Imagery")
        layer = next(lyr for lyr in QgsProject.instance().mapLayers().values() if lyr.name().startswith("Imagery: "))
        QgsProject.instance().removeMapLayer(layer.id())  # removed by hand in the Layers panel
        self.assertEqual(d.btn_imagery.text(), "Imagery")

    def test_reference_layer_is_never_picked_for_editing(self):
        QgsProject.instance().removeAllMapLayers()
        make_layer("building", BUILDINGS, name="open_buildings_v3")
        mine = self.b = make_layer("building", BUILDINGS, name="my buildings")
        self.r = make_layer("road", ROADS, name="roads")
        self.dock._autodetect_layers()
        self.assertIs(self.dock.buildings(), mine)

    def test_settings_dialog_applies_changes(self):
        from horus_qc.ui.settings_dialog import SettingsDialog

        dlg = SettingsDialog(self.dock)
        dlg.spins["undershoot_m"].setValue(7.5)
        self.assertEqual(self.dock.settings.undershoot_m, 7.5)
        dlg.sp_target.setValue(450)
        self.assertEqual(self.dock.pb_today.maximum(), 450)
        dlg.cb_counts.setCurrentIndex(dlg.cb_counts.findData("all"))
        self.assertIn("buildings and roads", self.dock.pb_today.format())
        top = dlg.tree.topLevelItem(0)
        first = top.child(0)
        key0 = first.data(0, Qt.ItemDataRole.UserRole)
        first.setCheckState(0, Qt.CheckState.Unchecked)
        self.assertNotIn(key0, self.dock.settings.enabled_checks)
        dlg._reset()
        self.assertEqual(self.dock.settings.undershoot_m, 3.0)
        self.assertEqual(self.dock.settings.target_counts, "buildings")
        first.setCheckState(0, Qt.CheckState.Checked)
        dlg.close()

    def test_hide_and_show_the_problem_marks(self):
        d = self.dock
        self.set_area(SCOPE_ALL)
        self.run_checks()
        bands = lambda: d.marks._items  # noqa: E731
        self.assertTrue(bands() and all(b.isVisible() for b in bands()))
        self.assertEqual(d.btn_marks.text(), "Hide marks")
        try:
            d.btn_marks.click()
            self.assertFalse(d.marks.visible)
            self.assertTrue(all(not b.isVisible() for b in bands()))
            self.assertEqual(d.hl.error_bands, [])  # the selected problem's highlight goes too
            self.assertEqual(d.btn_marks.text(), "Show marks")
            self.run_checks()  # a new check keeps them hidden
            self.assertTrue(bands() and all(not b.isVisible() for b in bands()))
            # remembered when QGIS opens the panel again
            self.plugin.unload()
            self.plugin.initGui()
            self.plugin.toggle_panel(True)
            d = self.dock = self.plugin.dock
            self.assertFalse(d.marks.visible)
            self.assertTrue(d.btn_marks.isChecked())
            self.plugin.act_marks.trigger()  # the menu action, which can get a shortcut
            self.assertTrue(d.marks.visible)
            self.assertFalse(d.btn_marks.isChecked())
            self.assertEqual(d.btn_marks.text(), "Hide marks")
        finally:
            self.dock.set_marks_visible(True)

    def test_the_count_only_restarts_when_asked(self):
        d = self.dock
        from horus_qc.core.settings import COUNT_SINCE, start_new_count
        from qgis.PyQt.QtCore import QSettings

        keep = QSettings().value(COUNT_SINCE)
        try:
            start_new_count(datetime.datetime.now() - datetime.timedelta(hours=30))  # started yesterday
            d.refresh()
            self.assertTrue(d.grp_count.title().startswith("Since "))
            self.b.startEditing()
            self.moved("clean", 1)
            self.assertTrue(self.b.commitChanges())
            self.assertGreaterEqual(d.pb_today.value(), 1)
            self.g.selectAll()
            d.toggle_grid_done()
            self.assertIn("Grids done: 1", d.lbl_grids.text())
            time.sleep(1.1)  # the log keeps whole seconds: an edit saved in the very second of the reset still counts
            self.assertTrue(d.start_new_count(confirm=False))
            self.assertEqual(d.pb_today.value(), 0)
            self.assertEqual(d.log.topLevelItemCount(), 0)
            self.assertIn("Grids done: 0", d.lbl_grids.text())
            self.assertRegex(d.grp_count.title(), r"^Since \d+ \w{3} \d\d:\d\d$")
            self.b.startEditing()
            self.moved("clean", 1)
            self.assertTrue(self.b.commitChanges())
            self.assertEqual(d.pb_today.value(), 1)
        finally:
            self.g.removeSelection()
            QSettings().setValue(COUNT_SINCE, keep) if keep else QSettings().remove(COUNT_SINCE)

    def test_layer_left_by_horus_2_0_is_removed(self):
        from qgis.core import QgsVectorLayer

        project = QgsProject.instance()
        old = QgsVectorLayer("Point?crs=EPSG:32636", "Horus QC errors", "memory")
        project.addMapLayer(old, False)
        group = project.layerTreeRoot().insertGroup(0, "Horus QC")
        group.addLayer(old)
        mine = QgsVectorLayer("Point?crs=EPSG:32636", "Horus QC errors", "ogr")  # same name, not Horus's: kept
        project.addMapLayer(mine)
        self.dock._on_read_project()
        self.assertEqual([lyr.providerType() for lyr in project.mapLayersByName("Horus QC errors")], ["ogr"])
        self.assertIsNone(project.layerTreeRoot().findGroup("Horus QC"))

    def test_live_switch_is_remembered(self):
        self.dock.chk_live.setChecked(True)
        self.plugin.unload()
        self.plugin.initGui()
        self.plugin.toggle_panel(True)
        self.dock = self.plugin.dock
        self.assertTrue(self.dock.chk_live.isChecked())
        self.plugin.act_live.trigger()
        self.assertFalse(self.dock.settings.live_check)


def cells_inside(buildings):
    """Buildings whose centre lies in the fixture grid cell."""
    cell = QgsGeometry.fromWkt(GRID["cell"])
    return sum(1 for f in buildings.getFeatures() if cell.intersects(f.geometry().pointOnSurface()))


if __name__ == "__main__":
    unittest.main()
