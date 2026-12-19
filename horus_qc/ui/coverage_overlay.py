"""Read-only canvas tint for the grid being explored. No project layers or map tools."""

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QBrush, QColor, QPainterPath, QPen
from qgis.PyQt.QtWidgets import QGraphicsPathItem
from qgis.core import QgsCsException

from ..core.geomutils import polygon_parts, transformer


COLORS = ("#DF665C", "#E8A536", "#169D86")  # unseen, partial, viewed


def polygon_path(geometry):
    """Keep multipart boundaries and holes in the same coordinate space as the geometry."""
    path = QPainterPath()
    path.setFillRule(Qt.FillRule.OddEvenFill)
    for poly in polygon_parts(geometry):
        for ring in poly.asPolygon():
            if ring:
                path.moveTo(ring[0].x(), ring[0].y())
                for point in ring[1:]:
                    path.lineTo(point.x(), point.y())
                path.closeSubpath()
    return path


class CoverageOverlay:
    """One vector item per colour, below QC markers. Only the map-to-pixel transform changes on pan."""

    def __init__(self, canvas):
        self.canvas = canvas
        self._items = []
        self._paths = []
        self._key = None
        self.canvas.extentsChanged.connect(self._position)

    def show(self, model, opacity):
        if model is None or not model.tiles or opacity <= 0:
            self.clear()
            return
        dest = self.canvas.mapSettings().destinationCrs()
        key = (model, tuple(model.states), dest)
        if self._key != key:
            paths = [QPainterPath() for _ in COLORS]
            try:
                project = transformer(model.crs, dest)
                for tile, state in zip(model.tiles, model.states):
                    paths[state].addPath(polygon_path(project(tile)))
            except QgsCsException:
                self.clear()
                return
            self._paths = paths
            self._key = key
            if not self._items:
                for _ in COLORS:
                    item = QGraphicsPathItem()
                    item.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
                    item.setZValue(-1)
                    self.canvas.scene().addItem(item)
                    self._items.append(item)
            self._position()

        for item, color in zip(self._items, COLORS):
            fill = QColor(color)
            fill.setAlphaF(min(1.0, opacity / 100))
            item.setBrush(QBrush(fill))
            edge = QColor(color)
            edge.setAlphaF(min(0.85, 1.6 * opacity / 100))
            pen = QPen(edge)
            pen.setWidthF(0.75)
            item.setPen(pen)

    def _position(self):
        if self._items:
            # The canvas transform includes rotation. Projecting the paths rather than
            # scaling the items keeps outlines thin at every zoom level.
            tx = self.canvas.getCoordinateTransform().transform()
            for item, path in zip(self._items, self._paths):
                item.setPath(tx.map(path))

    def clear(self):
        for item in self._items:
            try:
                self.canvas.scene().removeItem(item)
            except RuntimeError:  # QGIS already disposed of the scene
                pass
        self._items = []
        self._paths = []
        self._key = None

    def cleanup(self):
        self.clear()
        try:
            self.canvas.extentsChanged.disconnect(self._position)
        except (TypeError, RuntimeError):
            pass
