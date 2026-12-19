"""Exercise the coverage tab with real QGIS map, project and plugin signals."""

import unittest
from unittest.mock import patch

from qgis.core import QgsProject, QgsRectangle
from qgis.PyQt.QtCore import QSettings, Qt
from qgis.PyQt.QtTest import QTest
from qgis.PyQt.QtWidgets import QMessageBox

from horus_qc.plugin import HorusQcPlugin
from horus_qc.ui.coverage import PREF
from tests.fixtures import make_layer, sq, fid_of
from tests.test_ui import wait_for


class CoverageUiTest(unittest.TestCase):
    def setUp(self):
        from qgis.testing.mocked import get_iface
        project = QgsProject.instance()
        project.removeAllMapLayers()
        self.addCleanup(project.removeAllMapLayers)
        self.grid = make_layer("grid", {"G1": sq(0, 0, 1000), "G2": sq(1000, 0, 1000)}, name="grid")
        self.iface = get_iface()
        self.canvas = self.iface.mapCanvas()
        self.canvas.setDestinationCrs(self.grid.crs())
        self.canvas.resize(680, 420)
        self.canvas.setExtent(QgsRectangle(0, 0, 1000, 1000))
        self.canvas.setLayers([self.grid])
        self.canvas.window().show()
        self.addCleanup(self.canvas.window().hide)
        self.canvas.show()
        self.addCleanup(self.canvas.hide)
        self.addCleanup(QSettings().remove, PREF.rstrip("/"))
        self.open_panel()
        self.addCleanup(lambda: self.plugin.unload())

    def open_panel(self):
        self.plugin = HorusQcPlugin(self.iface)
        self.plugin.initGui()
        self.plugin.toggle_panel(True)
        self.d = self.plugin.dock
        self.c = self.d.coverage
        self.d.tabs.setCurrentWidget(self.c)
        self.c.scale.setCurrentIndex(self.c.scale.findData(1000))
        QTest.qWait(50)

    def select(self, label):
        self.grid.selectByIds([fid_of(self.grid, label)])
        self.assertIs(self.d.grid(), self.grid, self.c.status.text())
        self.assertEqual(self.c.title.text(), "Grid " + label)

    def test_selection_legend_click_and_overlay(self):
        c = self.c
        self.assertIsNone(c.model)
        self.assertFalse(c.track.isEnabled())
        self.select("G1")
        self.assertEqual(c.model.percent, 0)
        self.assertEqual(len(c.overlay._items), 3)
        c.show_map.click()
        self.assertFalse(c.overlay._items)
        c.show_map.click()
        c.opacity.setValue(32)
        self.assertAlmostEqual(c.overlay._items[0].brush().color().alphaF(), .32, places=2)
        pos = c.mini._fit().map(c.mini.paths[28]).boundingRect().center().toPoint()
        QTest.mouseClick(c.mini, Qt.MouseButton.LeftButton, pos=pos)
        self.assertTrue(c.model.tiles[28].contains(self.canvas.center()))
        self.assertLessEqual(self.canvas.scale(), 1000)
        self.assertFalse(c.timer.isActive())
        self.grid.selectAll()
        self.assertIsNone(c.model)
        self.assertFalse(c.overlay._items)
        self.assertFalse(c.next.isEnabled())

    def test_dwell_zoom_pause_switch_and_reopen(self):
        self.select("G1")
        c = self.c
        c.track.click()
        self.assertFalse(c.timer.isActive())
        self.assertIn("Zoom in", c.status.text())
        c.next.click()
        self.assertTrue(c.model.tiles[0].contains(self.canvas.center()))
        QTest.qWait(250)
        self.assertEqual(c.model.percent, 0)
        self.d.tabs.setCurrentIndex(1)
        self.assertTrue(wait_for(lambda: c.model.percent > 0, 3), c.status.text())
        self.assertLess(c.model.percent, 100)
        saved = c.model.dump()
        self.select("G2")
        self.assertEqual(c.model.percent, 0)
        c.next.click()
        self.d.hide()
        QTest.qWait(1150)
        self.assertFalse(c.timer.isActive())
        self.assertEqual(c.model.percent, 0)
        self.d.show()
        c.track.click()
        self.assertFalse(c.timer.isActive())
        self.select("G1")
        self.assertEqual(c.model.dump(), saved)
        self.plugin.unload()
        self.open_panel()
        self.assertEqual(self.c.model.dump(), saved)
        self.assertFalse(self.c.track.isChecked())

    def test_reset_is_confirmed_and_does_not_touch_edits_or_grid_done(self):
        self.select("G1")
        c = self.c
        self.d.toggle_grid_done()
        counts = self.d.store.counts("")
        c.track.click()
        c.next.click()
        self.assertTrue(wait_for(lambda: c.model.percent > 0, 3))
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
            c.reset.click()
        self.assertGreater(c.model.percent, 0)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            c.reset.click()
        self.assertFalse(c.track.isChecked())
        self.assertEqual(c.model.percent, 0)
        self.assertFalse(QSettings().contains(c.key))
        self.assertEqual(counts, self.d.store.counts(""))
        self.d.toggle_grid_done()

    def test_next_unseen_cycles_and_finds_the_last_partial_tile(self):
        from qgis.core import QgsGeometry

        self.select("G1")
        c = self.c
        c.next.click()
        self.assertTrue(c.model.tiles[0].contains(self.canvas.center()))
        c.next.click()
        self.assertTrue(c.model.tiles[1].contains(self.canvas.center()))
        hole = QgsGeometry.fromRect(QgsRectangle(420, 420, 470, 470))
        c.model.visit(c.model.shape.difference(hole), c.model.crs)
        c._summary()
        self.assertNotIn(0, c.model.states)
        c.next.click()
        self.assertTrue(hole.contains(self.canvas.center()))
        c.model.visit(c.model.shape, c.model.crs)
        c._summary()
        self.assertFalse(c.next.isEnabled())
        self.assertEqual(c.bar.value(), 100)

    def test_reassigned_grid_starts_fresh(self):
        from qgis.PyQt.QtCore import QDateTime
        from tests.test_grids import grid_layer

        now = QDateTime.currentDateTime()
        dated = grid_layer([(4, now.addSecs(-3600), 100, sq(0, 0, 1000))])
        self.d.cb_grid.setLayer(dated)
        dated.selectAll()
        c = self.c
        key = c.key
        c.model.visit(c.model.shape, c.model.crs)
        QSettings().setValue(key, c.model.dump())
        dated.startEditing()
        dated.changeAttributeValue(dated.selectedFeatureIds()[0], 1, now)
        self.d.refresh_grids()
        self.assertNotEqual(key, c.key)
        self.assertEqual(c.model.percent, 0)
        dated.rollBack()
        self.d.refresh_grids()
        self.assertEqual(c.model.percent, 100)
