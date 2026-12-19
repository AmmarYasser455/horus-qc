"""Grid coverage is a union of viewed samples, independent of the canvas orientation or CRS."""

import unittest

from qgis.core import QgsCoordinateReferenceSystem, QgsGeometry, QgsPointXY

from horus_qc.core.coverage import Coverage
from horus_qc.core.geomutils import is_metric
from tests.fixtures import sq

UTM = QgsCoordinateReferenceSystem("EPSG:32636")
WGS = QgsCoordinateReferenceSystem("EPSG:4326")


def box(x, y, w, h=None):
    return QgsGeometry.fromWkt(sq(x, y, w, h))


class CoverageTest(unittest.TestCase):
    def test_tile_order_clipping_and_area_weights(self):
        c = Coverage(box(0, 0, 100, 25), UTM)
        self.assertEqual(c.states, [0] * 30)
        self.assertEqual(c.percent, 0)
        self.assertEqual(c.tiles[0].boundingBox().center(), QgsPointXY(5, 20))
        self.assertEqual(c.tiles[9].boundingBox().center(), QgsPointXY(95, 20))
        self.assertEqual(c.tiles[10].boundingBox().center(), QgsPointXY(5, 10))
        self.assertEqual(sum(t.area() for t in c.tiles), 2500)
        self.assertTrue(c.visit(box(0, 0, 100, 5), UTM))
        self.assertEqual(c.states, [0] * 20 + [2] * 10)
        self.assertEqual(c.percent, 20)

    def test_revisits_and_targets_track_only_new_samples(self):
        c = Coverage(box(0, 0, 100), UTM)
        half = box(0, 90, 5, 10)
        self.assertTrue(c.visit(half, UTM))
        self.assertEqual(c.states, [1] + [0] * 99)
        self.assertFalse(c.visit(half, UTM))
        self.assertFalse(c.visit(box(1, 92, 2), UTM))
        target = c.target(0)
        self.assertTrue(c.tiles[0].contains(target))
        self.assertFalse(half.contains(target))
        self.assertTrue(c.visit(box(4, 90, 6, 10), UTM))
        self.assertEqual(c.target(0), QgsPointXY(5, 95))
        self.assertEqual(c.states[0], 2)
        self.assertEqual(c.percent, 1)

    def test_almost_complete_never_rounds_to_complete(self):
        shape = box(0, 0, 100)
        c = Coverage(shape, UTM)
        self.assertTrue(c.visit(shape.difference(box(0, 0, 1)), UTM))
        self.assertEqual(c.percent, 99)
        self.assertEqual(c.states.count(1), 1)
        self.assertTrue(box(0, 0, 1).contains(c.target(90)))
        self.assertTrue(c.visit(box(0, 0, 1), UTM))
        self.assertEqual(c.states, [2] * 100)
        self.assertEqual(c.percent, 100)
        self.assertFalse(c.visit(shape, UTM))

    def test_rotated_view_excludes_corners(self):
        c = Coverage(box(0, 0, 100), UTM)
        diamond = QgsGeometry.fromWkt("POLYGON((0 50,50 100,100 50,50 0,0 50))")
        self.assertTrue(c.visit(diamond, UTM))
        self.assertEqual([c.states[i] for i in (0, 9, 90, 99)], [0] * 4)
        self.assertIn(1, c.states)
        self.assertEqual(c.states[44], 2)
        self.assertAlmostEqual(c.percent, 50, delta=2)

    def test_holes_and_small_disconnected_islands(self):
        shape = box(0, 0, 100).difference(box(20, 20, 60))
        shape = shape.combine(box(40, 40, 2)).combine(box(49, 49, 0.01))
        c = Coverage(shape, UTM)
        self.assertAlmostEqual(sum(t.area() for t in c.tiles), shape.area())
        self.assertFalse(c.visit(box(55, 55, 20), UTM))
        self.assertTrue(c.visit(box(40, 40, 2), UTM))
        i = c.states.index(1)
        self.assertTrue(box(49, 49, 0.01).contains(c.target(i)))
        self.assertTrue(c.visit(shape, UTM))
        self.assertEqual(c.percent, 100)
        for i, tile in enumerate(c.tiles):
            self.assertTrue(tile.contains(c.target(i)))

    def test_geographic_grid_and_views(self):
        shape = box(31.5, 30.5, 0.01)
        original = shape.asWkt()
        c = Coverage(shape, WGS)
        self.assertTrue(is_metric(c.crs))
        self.assertEqual(c.crs, UTM)
        self.assertTrue(c.visit(box(31.5, 30.5, 0.005, 0.01), WGS))
        self.assertAlmostEqual(c.percent, 50, delta=2)
        self.assertTrue(c.visit(c.shape, UTM))
        self.assertEqual(c.percent, 100)
        self.assertEqual(shape.asWkt(), original)

    def test_masks_round_trip_reset_and_reject_bad_data(self):
        c = Coverage(box(0, 0, 100), UTM)
        empty = c.dump()
        c.visit(box(0, 0, 47, 100), UTM)
        saved = c.dump()
        restored = Coverage(box(0, 0, 100), UTM)
        self.assertTrue(restored.restore(saved))
        self.assertEqual((restored.states, restored.percent), (c.states, c.percent))
        self.assertFalse(restored.visit(box(0, 0, 47, 100), UTM))
        for bad in (None, 42, "", saved + ".0", saved[:-1], saved + "f" * 64, saved[:-1] + "-1"):
            self.assertFalse(restored.restore(bad))
            self.assertEqual(restored.dump(), saved)
        self.assertFalse(Coverage(box(10, 10, 100), UTM).restore(saved))
        self.assertTrue(restored.visit(box(47, 0, 53, 100), UTM))
        self.assertEqual(restored.percent, 100)
        restored.reset()
        self.assertEqual(restored.dump(), empty)
        self.assertEqual(restored.percent, 0)

    def test_empty_and_outside_views_have_no_effect(self):
        c = Coverage(box(0, 0, 100), UTM)
        for footprint in (None, QgsGeometry(), box(200, 200, 10), box(100, 0, 10)):
            self.assertFalse(c.visit(footprint, UTM))
        self.assertFalse(c.visit(c.shape, QgsCoordinateReferenceSystem()))
        self.assertEqual(c.percent, 0)
        with self.assertRaises(ValueError):
            Coverage(QgsGeometry(), UTM)
