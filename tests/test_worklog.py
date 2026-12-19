"""Cross-district saves and navigation when building files reuse the same feature IDs."""

import os
import tempfile
import unittest
from unittest.mock import Mock, patch

from qgis.PyQt.QtWidgets import QTreeWidget
from qgis.core import QgsProject

from horus_qc.core.store import BUILDING, ROAD, LocalStore, layer_identity
from horus_qc.core.worklog import WorkTracker
from horus_qc.ui.dock import HorusDock
from tests.fixtures import make_layer, sq


class DistrictLog(unittest.TestCase):
    def setUp(self):
        QgsProject.instance().removeAllMapLayers()
        self.addCleanup(QgsProject.instance().removeAllMapLayers)
        self.west = make_layer("building", {"w": sq(5, 5, 5)}, name="العاشر من رمضان")
        self.east = make_layer("building", {"e": sq(105, 5, 5)}, name="أبو كبير")
        self.road = make_layer("road", {"r": "LINESTRING(0 5, 10 5)"})
        self.grid = make_layer("grid", {"A": sq(0, 0, 40), "B": sq(100, 0, 40)})
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = LocalStore(os.path.join(folder.name, "log.sqlite"))
        self.addCleanup(self.store.close)
        self.work = WorkTracker(self.store, id_field_getter=lambda: "name")
        self.addCleanup(self.work.watch, None, None)
        self.work.watch(self.west, self.road, self.grid, extra_buildings=[self.west, self.east, self.east])

    def save(self, layer):
        self.assertTrue(layer.startEditing())
        fid = next(layer.getFeatures()).id()
        self.assertTrue(layer.changeAttributeValue(fid, 0, "updated"))
        self.assertTrue(layer.commitChanges())

    def test_one_record_per_layer_even_with_matching_fids_and_a_switch_during_save(self):
        self.save(self.east)
        self.west.beforeCommitChanges.connect(
            lambda *_: self.work.watch(self.east, self.road, self.grid, extra_buildings=[self.west]))
        self.save(self.west)
        self.save(self.road)
        rows = self.store.edits_since("", with_layer=True)
        self.assertEqual([r[-2:] for r in rows], [("A", layer_identity(self.road)),
                                                  ("A", layer_identity(self.west)),
                                                  ("B", layer_identity(self.east))])
        self.assertEqual(rows[1][4], rows[2][4])
        self.assertEqual(self.store.edits_since(""), [r[:-1] for r in rows])
        counts = self.store.counts("")
        self.assertEqual((counts[BUILDING]["edited"], counts[ROAD]["edited"]), (2, 1))

    def test_detaching_a_district_stops_logging_it(self):
        self.work.watch(self.west, self.road, self.grid)
        self.save(self.east)
        self.assertEqual(self.store.edits_since(""), [])

    @patch("horus_qc.ui.dock.zoom_to")
    def test_navigation_uses_the_original_source_even_after_rename(self, zoom):
        self.save(self.east)
        self.east.setName("Renamed")
        dock = Mock(store=self.store, log=QTreeWidget())
        dock.buildings.return_value = self.west
        HorusDock._fill_log(dock, "")
        item = dock.log.topLevelItem(0)
        HorusDock._zoom_to_logged(dock, item)
        self.assertEqual(self.east.selectedFeatureCount(), 1)
        QgsProject.instance().removeMapLayer(self.east.id())
        HorusDock._zoom_to_logged(dock, item)
        self.assertEqual(self.west.selectedFeatureCount(), 0)
        zoom.assert_called_once()
        dock.push.assert_called_once()
