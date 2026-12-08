"""Your grids: field detection, dates and expiry, building counts from the grid table or counted."""

import datetime
import os
import tempfile
import unittest

from qgis.PyQt.QtCore import QDate, QDateTime, QTime
from qgis.core import (
    QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsFeature, QgsGeometry, QgsProject, QgsVectorLayer,
)

from horus_qc.core.grids import count_buildings, detect_fields, my_cells, start_of, time_left_text
from horus_qc.core.store import BUILDING, LocalStore
from tests.fixtures import make_layer, sq

NOW = datetime.datetime(2026, 11, 30, 12, 0, 0)


def grid_layer(rows, fields="field=grid_no:integer&field=assigned:datetime&field=buildings:integer",
               crs="EPSG:32636"):
    """rows: (grid number, QDateTime or None, buildings or None, wkt)."""
    lyr = QgsVectorLayer("Polygon?crs=%s&%s" % (crs, fields), "grids", "memory")
    feats = []
    for no, when, count, wkt in rows:
        f = QgsFeature(lyr.fields())
        f.setAttributes([no, when, count][:lyr.fields().count()])
        f.setGeometry(QgsGeometry.fromWkt(wkt))
        feats.append(f)
    lyr.dataProvider().addFeatures(feats)
    QgsProject.instance().addMapLayer(lyr)
    return lyr


def at(hours_ago):
    t = NOW - datetime.timedelta(hours=hours_ago)
    return QDateTime(QDate(t.year, t.month, t.day), QTime(t.hour, t.minute, t.second))


class Fields(unittest.TestCase):
    def test_detected_from_names_and_types(self):
        lyr = grid_layer([])
        self.assertEqual(detect_fields(lyr), ("grid_no", "assigned", "buildings"))
        ar = QgsVectorLayer("Polygon?crs=EPSG:32636&field=رقم_الشبكة:string&field=عدد_المباني:integer"
                            "&field=التاريخ:string", "g", "memory")
        self.assertEqual(detect_fields(ar), ("رقم_الشبكة", "التاريخ", "عدد_المباني"))
        plain = QgsVectorLayer("Polygon?crs=EPSG:32636&field=name:string&field=day:date&field=bldg_no:integer",
                               "g", "memory")
        self.assertEqual(detect_fields(plain), ("name", "day", "bldg_no"))  # a date field found by its type
        no_count = QgsVectorLayer("Polygon?crs=EPSG:32636&field=grid_id:integer&field=date:date&field=note:string",
                                  "g", "memory")
        self.assertEqual(detect_fields(no_count), ("grid_id", "date", ""))

    def test_dates_kept_as_text_are_found_by_their_values(self):
        lyr = QgsVectorLayer("Polygon?crs=EPSG:32636&field=zone:string&field=handed:string&field=cnt:integer",
                             "g", "memory")
        f = QgsFeature(lyr.fields())
        f.setAttributes(["Z1", "05/12/2026 08:00", 300])
        f.setGeometry(QgsGeometry.fromWkt(sq(0, 0, 10)))
        lyr.dataProvider().addFeatures([f])
        self.assertEqual(detect_fields(lyr)[1:], ("handed", "cnt"))  # no date-like name: its values tell
        # among several date fields, the one named like a hand-out date wins over a creation stamp
        two = QgsVectorLayer("Polygon?crs=EPSG:32636&field=created:datetime&field=grid_date:date&field=no:integer",
                             "g", "memory")
        self.assertEqual(detect_fields(two)[1], "grid_date")

    def test_chosen_fields_win_and_missing_ones_are_ignored(self):
        lyr = grid_layer([])
        self.assertEqual(detect_fields(lyr, "buildings", "assigned", "grid_no"), ("buildings", "assigned", "grid_no"))
        self.assertEqual(detect_fields(lyr, "gone", "gone", "gone"), ("grid_no", "assigned", "buildings"))
        self.assertEqual(detect_fields(None), ("", "", ""))

    def test_dates(self):
        self.assertEqual(start_of(QDate(2026, 11, 30)), datetime.datetime(2026, 11, 30))
        self.assertEqual(start_of(QDateTime(QDate(2026, 11, 30), QTime(8, 30))), datetime.datetime(2026, 11, 30, 8, 30))
        for text in ("2026-11-30 08:30:00", "2026-11-30T08:30", "30/11/2026 08:30"):
            self.assertEqual(start_of(text), datetime.datetime(2026, 11, 30, 8, 30), text)
        self.assertEqual(start_of("30/11/2026"), datetime.datetime(2026, 11, 30))
        for bad in (None, "", "NULL", "tomorrow", QDate()):
            self.assertIsNone(start_of(bad), bad)

    def test_time_left(self):
        self.assertEqual(time_left_text(datetime.timedelta(hours=5, minutes=20)), "5 h 20 min")
        self.assertEqual(time_left_text(datetime.timedelta(minutes=35)), "35 min")
        self.assertEqual(time_left_text(datetime.timedelta(minutes=-5)), "expired")
        self.assertEqual(time_left_text(None), "")


class Cells(unittest.TestCase):
    def setUp(self):
        QgsProject.instance().removeAllMapLayers()
        self.grid = grid_layer([
            (101, at(2), 640, sq(0, 0, 100)),  # handed out 2 h ago: 22 h left
            (102, at(30), None, sq(100, 0, 100)),  # expired 6 h ago, still listed; its count is empty
            (103, at(72), 500, sq(200, 0, 100)),  # three days old: gone
            (104, None, 300, sq(300, 0, 100)),  # no date: never active
        ])
        self.b = make_layer("building", {"in1": sq(10, 10, 10), "in2": sq(50, 50, 10), "border": sq(95, 10, 10),
                                         "in102": sq(150, 10, 10), "out": sq(500, 10, 10)})

    def cells(self, count_field="buildings"):
        cells = my_cells(self.grid, "grid_no", "assigned", 24, NOW, count_field=count_field)
        count_buildings(cells, self.grid.crs(), self.b)
        return cells

    def test_active_and_recently_expired_cells_soonest_first(self):
        cells = self.cells()
        self.assertEqual([c.label for c, _g in cells], ["102", "101"])
        by = {c.label: c for c, _g in cells}
        self.assertEqual(time_left_text(by["101"].left(NOW)), "22 h 00 min")
        self.assertEqual(time_left_text(by["102"].left(NOW)), "expired")

    def test_count_comes_from_the_grid_table(self):
        by = {c.label: c for c, _g in self.cells()}
        self.assertEqual((by["101"].buildings, by["101"].from_table), (640, True))
        self.assertEqual((by["102"].buildings, by["102"].from_table), (2, False))  # empty field: counted

    def test_counted_buildings_are_counted_once(self):
        by = {c.label: c.buildings for c, _g in self.cells(count_field="")}
        # 'border' has its centre exactly on the shared edge: it goes to one cell only
        self.assertEqual(by["101"] + by["102"], 4)
        self.assertEqual(by, {"101": 3, "102": 1})

    def test_buildings_in_another_crs(self):
        ct = QgsCoordinateTransform(QgsCoordinateReferenceSystem("EPSG:32636"), QgsCoordinateReferenceSystem("EPSG:4326"),
                                    QgsProject.instance())
        wkts = {}
        for f in self.b.getFeatures():
            g = QgsGeometry(f.geometry())
            g.transform(ct)
            wkts[f["name"]] = g.asWkt(12)
        self.b = make_layer("building", wkts, crs="EPSG:4326")
        self.assertEqual(sum(c.buildings for c, _g in self.cells(count_field="")), 4)

    def test_counts_follow_unsaved_edits(self):
        before = {c.label: c.buildings for c, _g in self.cells(count_field="")}["101"]
        self.b.startEditing()
        f = QgsFeature(self.b.fields())
        g = QgsGeometry.fromWkt(sq(30, 30, 5))
        g.convertToMultiType()
        f.setGeometry(g)
        self.b.addFeature(f)
        self.assertEqual({c.label: c.buildings for c, _g in self.cells(count_field="")}["101"], before + 1)
        self.b.rollBack()

    def test_without_a_date_field_the_map_view_decides(self):
        undated = grid_layer([(1, None, None, sq(0, 0, 100)), (2, None, None, sq(1000, 0, 100))],
                             fields="field=grid_no:integer&field=note:string")
        view = undated.extent()
        view.setXMaximum(150)
        cells = my_cells(undated, "grid_no", "", 24, NOW, view_rect=view)
        self.assertEqual([c.label for c, _g in cells], ["1"])
        self.assertIsNone(cells[0][0].left(NOW))


class EditedPerGrid(unittest.TestCase):
    def test_counts_different_buildings_since_the_grid_was_handed_out(self):
        store = LocalStore(os.path.join(tempfile.mkdtemp(), "s.sqlite"))
        rows = [("2026-11-29 09:00:00", "B", BUILDING, "pk:1", "changed", "101"),  # before the grid: not counted
                ("2026-11-30 10:30:00", "B", BUILDING, "pk:2", "changed", "101"),
                ("2026-11-30 11:00:00", "B", BUILDING, "pk:2", "changed", "101"),  # same building again
                ("2026-11-30 11:10:00", "B", BUILDING, "pk:3", "added", "101"),
                ("2026-11-30 11:20:00", "R", "road", "pk:3", "changed", "101"),  # roads aren't buildings
                ("2026-11-30 11:30:00", "B", BUILDING, "pk:4", "changed", "102")]
        store.log_edits([(t, "me", layer, kind, "n", feat, action, grid) for t, layer, kind, feat, action, grid in rows])
        self.assertEqual(store.edited_in_grid("101", "2026-11-30 10:00:00"), 2)
        self.assertEqual(store.edited_in_grid("101"), 3)
        self.assertEqual(store.edited_in_grid("999", "2026-11-30 10:00:00"), 0)
        store.close()


if __name__ == "__main__":
    unittest.main()
