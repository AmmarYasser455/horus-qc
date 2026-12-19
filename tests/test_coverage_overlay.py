"""Validate the visible coverage tint using an offscreen QGIS map canvas."""

import unittest
from types import SimpleNamespace

from qgis.PyQt.QtCore import QPointF, Qt
from qgis.core import QgsCoordinateReferenceSystem, QgsGeometry, QgsRectangle
from qgis.gui import QgsMapCanvas

from horus_qc.ui.coverage_overlay import CoverageOverlay
from tests.fixtures import sq


class CoverageCanvasTest(unittest.TestCase):
    def setUp(self):
        self.canvas = QgsMapCanvas()
        self.addCleanup(self.canvas.close)
        crs = QgsCoordinateReferenceSystem("EPSG:32636")
        self.canvas.setDestinationCrs(crs)
        self.canvas.setExtent(QgsRectangle(-40, -40, 100, 100))
        self.before = len(self.canvas.scene().items())
        self.overlay = CoverageOverlay(self.canvas)
        self.addCleanup(self.overlay.cleanup)
        self.model = SimpleNamespace(crs=crs, states=[0, 1, 2], tiles=[
            QgsGeometry.fromWkt("MULTIPOLYGON(((0 0,0 20,20 20,20 0,0 0),"
                                "(5 5,15 5,15 15,5 15,5 5)),((25 0,25 5,30 5,30 0,25 0)))"),
            QgsGeometry.fromWkt(sq(30, 0, 20)),
            QgsGeometry.fromWkt(sq(50, 0, 20)),
        ])

    def pixel(self, x, y):
        p = self.canvas.getCoordinateTransform().transform(x, y)
        return QPointF(p.x(), p.y())

    def test_pan_and_rotation_preserve_holes_and_multipart(self):
        self.overlay.show(self.model, 25)
        first, part, viewed = self.overlay._items
        self.assertEqual(first.acceptedMouseButtons(), Qt.MouseButton.NoButton)
        for angle in (0, 37, 135):
            self.canvas.setExtent(QgsRectangle(-5, -5, 80, 40))
            self.canvas.setRotation(angle)
            self.assertTrue(first.path().contains(self.pixel(3, 3)))
            self.assertFalse(first.path().contains(self.pixel(10, 10)))
            self.assertTrue(first.path().contains(self.pixel(27, 3)))
            self.assertTrue(part.path().contains(self.pixel(45, 10)))
            self.assertTrue(viewed.path().contains(self.pixel(55, 10)))

    def test_update_reuses_items_and_clear_removes_everything(self):
        self.overlay.show(self.model, 15)
        first, _, viewed = self.overlay._items
        self.assertAlmostEqual(first.brush().color().alphaF(), .15, places=2)
        self.model.states[0] = 2
        self.overlay.show(self.model, 35)
        self.assertTrue(first.path().isEmpty())
        self.assertTrue(viewed.path().contains(self.pixel(3, 3)))
        self.assertAlmostEqual(viewed.brush().color().alphaF(), .35, places=2)
        self.assertEqual(len(self.canvas.scene().items()), self.before + 3)
        self.overlay.clear()
        self.assertEqual(len(self.canvas.scene().items()), self.before)
        self.overlay.show(self.model, 35)
        self.overlay.cleanup()
        self.assertEqual(len(self.canvas.scene().items()), self.before)

    def test_reproject_to_geographic_canvas(self):
        self.canvas.setDestinationCrs(QgsCoordinateReferenceSystem("EPSG:4326"))
        self.canvas.setExtent(QgsRectangle(32.999, -.001, 33.001, .001))
        self.model.tiles = [QgsGeometry.fromWkt(sq(500000, 0, 20))]
        self.model.states = [0]
        self.overlay.show(self.model, 25)
        first = self.overlay._items[0]
        self.assertTrue(first.path().contains(self.pixel(33.0001, .0001)))
        self.assertFalse(first.path().contains(self.pixel(32.9999, .0001)))
