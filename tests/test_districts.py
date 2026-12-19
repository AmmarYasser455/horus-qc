"""Map-centred district switching in QGIS, including saves after leaving a grid."""

import os
import tempfile
import time
import unittest
from unittest.mock import patch

from qgis.PyQt.QtCore import QCoreApplication
from qgis.PyQt.QtWidgets import QMessageBox
from qgis.core import QgsProject, QgsRectangle

from horus_qc.core.districts import Districts, sec_layer
from horus_qc.plugin import HorusQcPlugin
from tests.fixtures import fid_of, make_layer, sq


class DistrictsTest(unittest.TestCase):
    def setUp(self):
        self.project = QgsProject.instance()
        self.project.removeAllMapLayers()
        self.addCleanup(self.project.removeAllMapLayers)
        self.grid = make_layer("grid", {"G1": sq(0, 0, 50), "G2": sq(100, 0, 50)})
        self.sec = make_layer("grid", {"العاشر من رمضان": sq(-10, -10, 80), "مركز أبو كبير": sq(90, -10, 80)},
                              name="SEC")
        self.west = make_layer("building", {"A": sq(5, 5, 5)}, name="العاشر من رمضان")
        self.east = make_layer("building", {"B": sq(105, 5, 5), "C": sq(130, 5, 5)}, name="مبانى_ابو_كبير")
        self.ref = make_layer("building", {"D": sq(105, 5, 5)}, name="Reference Buildings ابو كبير")

    def panel(self):
        from qgis.testing.mocked import get_iface

        iface = get_iface()
        self.canvas = iface.mapCanvas()
        self.canvas.setDestinationCrs(self.grid.crs())
        self.canvas.setExtent(QgsRectangle(0, 0, 50, 50))
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        env = patch.dict(os.environ, HORUS_QC_STORE=os.path.join(folder.name, "log.sqlite"))
        env.start()
        self.addCleanup(env.stop)
        plugin = HorusQcPlugin(iface)
        plugin.initGui()
        self.addCleanup(plugin.unload)
        plugin.toggle_panel(True)
        self.d = plugin.dock
        self.assertIs(self.d.grid(), self.grid)
        self.assertIs(self.d.buildings(), self.west)

    def pan(self, x, expected):
        self.canvas.setExtent(QgsRectangle(x, 0, x + 50, 50))
        end = time.monotonic() + 3
        while self.d._follow.isActive() and time.monotonic() < end:
            QCoreApplication.processEvents()
            time.sleep(.01)
        self.assertIs(self.d.buildings(), expected)

    def test_pan_and_save_both_districts_without_selection(self):
        self.panel()
        self.west.startEditing()
        self.west.changeAttributeValue(fid_of(self.west, "A"), 0, "updated")
        self.pan(100, self.east)
        self.assertEqual(self.grid.selectedFeatureCount(), 0)
        self.assertTrue(self.west.commitChanges())
        self.east.startEditing()
        self.east.changeAttributeValue(fid_of(self.east, "B"), 0, "updated")
        self.pan(0, self.west)
        self.assertTrue(self.east.commitChanges())
        self.assertEqual([(r[3], r[6]) for r in self.d.store.edits_since("")],
                         [(self.east.name(), "G2"), (self.west.name(), "G1")])
        self.canvas.setExtent(QgsRectangle(-10, -10, 170, 60))
        self.d.refresh_grids()
        self.assertEqual([(c.label, c.buildings, c.edited) for c, _ in self.d.cells],
                         [("G1", 1, 1), ("G2", 2, 1)])
        self.assertEqual(self.d.pb_today.value(), 2)

    def test_selection_and_manual_pause(self):
        self.panel()
        self.grid.selectByIds([fid_of(self.grid, "G2")])
        self.assertIs(self.d.buildings(), self.east)
        self.grid.selectAll()
        self.assertIs(self.d.buildings(), self.east)
        self.grid.removeSelection()
        self.assertIs(self.d.buildings(), self.west)
        self.d.chk_sec.setChecked(False)
        self.pan(100, self.west)
        self.d.chk_sec.setChecked(True)
        self.assertIs(self.d.buildings(), self.east)

    def test_ambiguous_names_and_explicit_project_link(self):
        duplicate = make_layer("building", {}, name="أبو كبير")
        self.panel()
        self.pan(100, self.west)
        self.assertIn("No match", self.d.lbl_sec.text())
        self.d.cb_buildings.setLayer(duplicate)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            self.d.btn_link.click()
            self.pan(0, self.west)
            self.pan(100, duplicate)
            self.assertCountEqual(Districts(self.sec, self.grid).buildings(), [self.west, duplicate])
            self.d.btn_link.click()
        self.assertCountEqual(Districts(self.sec, self.grid).buildings(), [self.west])

    def test_loading_and_removing_layers(self):
        self.project.removeMapLayer(self.east.id())
        self.panel()
        self.pan(100, self.west)
        east = make_layer("building", {}, name="أبو كبير")
        self.assertIs(self.d.buildings(), east)
        self.project.removeMapLayer(self.west.id())
        self.assertEqual(self.d.districts.buildings(), [east])
        self.project.removeMapLayer(self.sec.id())
        self.assertIsNone(self.d.districts)
        self.assertTrue(self.d.sec_row.isHidden())

    def test_boundary_point_and_multiple_sec_layers(self):
        self.assertIs(sec_layer(), self.sec)
        districts = Districts(self.sec, self.grid)
        self.assertIsNone(districts.district(next(make_layer("grid", {"edge": sq(65, 5, 10)}).getFeatures())
                                             .geometry(), self.grid.crs()))
        make_layer("grid", {}, name="sec")
        self.assertIsNone(sec_layer())

    def test_different_crs_and_unknown_column_name(self):
        from horus_qc.core.geomutils import transformer

        sec = make_layer("grid", {"أبو كبير": sq(31, 30, 1)}, crs="EPSG:4326", name="other")
        sec.startEditing()
        sec.renameAttribute(0, "custom_txt")
        sec.commitChanges()
        cell = transformer(sec.crs(), self.grid.crs())(next(sec.getFeatures()).geometry())
        districts = Districts(sec, self.grid)
        fid = districts.district(cell, self.grid.crs())
        self.assertEqual(districts.layers[fid], self.east.id())

    def test_daily_list_switches_on_double_click_and_skips_finished_and_expired(self):
        from qgis.PyQt.QtCore import QDateTime
        from tests.test_grids import grid_layer

        self.panel()
        now = QDateTime.currentDateTime()
        daily = grid_layer([(99, now.addSecs(-26 * 3600), 10, sq(25, 25, 10)),
                            (41, now.addSecs(-7200), 30, sq(0, 0, 25)),
                            (77, now.addSecs(-3600), 40, sq(100, 0, 25)),
                            (55, now.addSecs(-1200), 60, sq(125, 0, 25))])
        d = self.d
        d.cb_grid.setLayer(daily)
        item = d.grids.topLevelItem
        self.assertEqual([(item(i).text(0), item(i).text(1)) for i in range(5)],
                         [("1", "99"), ("2", "41"), ("3", "77"), ("4", "55"), ("", "Total (3)")])
        self.assertIn(self.east.name(), item(2).toolTip(1))
        d.grids.itemDoubleClicked.emit(item(2), 1)
        self.assertIs(d.buildings(), self.east)
        self.assertEqual(d.grids.currentItem().text(1), "77")
        d.btn_grid.click()
        self.assertFalse(item(2).icon(0).isNull())
        d.grids.itemDoubleClicked.emit(item(1), 0)
        self.assertIs(d.buildings(), self.west)
        d.btn_next_grid.click()
        self.assertIs(d.buildings(), self.east)
        self.assertEqual(d.grids.currentItem().text(1), "55")
        d.btn_grid.click()
        d.btn_next_grid.click()
        self.assertEqual(d.grids.currentItem().text(1), "41")
        self.assertFalse(d.btn_next_grid.isEnabled())
        d.btn_grid.click()
        self.assertIn("Grids done: 3", d.lbl_grids.text())
        d.btn_grid.click()
        self.assertTrue(item(1).icon(0).isNull())

    def test_shapefile_switch_and_late_save(self):
        from qgis.core import QgsVectorFileWriter, QgsVectorLayer

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        def shapefile(layer, filename):
            path = os.path.join(folder.name, filename + ".shp")
            opts = QgsVectorFileWriter.SaveVectorOptions()
            opts.driverName = "ESRI Shapefile"
            opts.fileEncoding = "UTF-8"
            result = QgsVectorFileWriter.writeAsVectorFormatV3(layer, path, self.project.transformContext(), opts)
            self.assertEqual(result[0], QgsVectorFileWriter.WriterError.NoError, result)
            saved = QgsVectorLayer(path, layer.name(), "ogr")
            self.assertTrue(saved.isValid())
            self.project.removeMapLayer(layer.id())
            self.project.addMapLayer(saved)
            return saved

        self.addCleanup(self.project.removeAllMapLayers)
        self.west = shapefile(self.west, "first")
        self.east = shapefile(self.east, "second")
        self.sec = shapefile(self.sec, "sec")
        self.panel()
        self.west.startEditing()
        self.west.changeAttributeValue(fid_of(self.west, "A"), 0, "updated")
        self.pan(100, self.east)
        self.assertTrue(self.west.commitChanges())
        self.east.startEditing()
        self.east.changeAttributeValue(fid_of(self.east, "B"), 0, "updated")
        self.assertTrue(self.east.commitChanges())
        self.assertEqual([(r[3], r[6]) for r in self.d.store.edits_since("")],
                         [(self.east.name(), "G2"), (self.west.name(), "G1")])
        self.assertEqual(self.d.pb_today.value(), 2)

    def test_small_undated_list_stays_numbered_through_zoom_and_removal(self):
        self.panel()
        d = self.d
        self.assertEqual(d.grids.topLevelItemCount(), 2)
        d.grids.itemDoubleClicked.emit(d.grids.topLevelItem(1), 0)
        d.refresh_grids()
        self.assertEqual(d.grids.currentItem().text(0), "2")
        self.assertEqual(d.grids.currentItem().text(1), "G2")
        self.assertEqual(d.lbl_grid_layer.text(), self.east.name())
        self.project.removeMapLayer(self.east.id())
        QCoreApplication.processEvents()
        self.assertIsNot(d.buildings(), self.east)
        self.project.removeAllMapLayers()
        self.assertIsNone(d.districts)

    def test_code_and_duplicate_aliases(self):
        coded = make_layer("grid", {"١٢": sq(0, 0, 10), "١٣": sq(15, 0, 10)}, name="codes")
        coded.startEditing()
        coded.renameAttribute(0, "sec_code")
        coded.commitChanges()
        code = make_layer("building", {}, name="buildings_13")
        self.assertEqual(Districts(coded, self.grid).buildings(), [code])
        duplicate = make_layer("grid", {"أبو كبير": sq(0, 0, 5), "ابو كبير": sq(15, 0, 5)}, name="duplicates")
        self.assertEqual(Districts(duplicate, self.grid).buildings(), [])
