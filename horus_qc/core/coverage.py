"""Approximate map coverage of a grid cell. Only a bit mask per tile is saved."""

import hashlib
import math
import re

from qgis.core import QgsCsException, QgsGeometry, QgsPoint, QgsPointXY, QgsRectangle

from ..compat import GEOM_POLYGON
from .geomutils import choose_metric_crs, polygonal, safe_point, transformer

_TILES = 10
_SAMPLES = 8


def _tiles(shape):
    """Clip squares in reading order, starting at the north-west corner."""
    bounds = shape.boundingBox()
    size = max(bounds.width(), bounds.height()) / _TILES
    # Use identical boundaries for adjacent squares, including at large map coordinates.
    xs = [bounds.xMinimum() + col * size for col in range(_TILES)]
    ys = [bounds.yMaximum() - row * size for row in range(_TILES)]
    xs = [x for x in xs if x < bounds.xMaximum()] + [bounds.xMaximum()]
    ys = [y for y in ys if y > bounds.yMinimum()] + [bounds.yMinimum()]
    for top, bottom in zip(ys, ys[1:]):
        for left, right in zip(xs, xs[1:]):
            square = QgsGeometry.fromRect(QgsRectangle(left, bottom, right, top))
            tile = polygonal(shape.intersection(square))
            if tile.area() > 0:
                yield tile


def _samples(tile):
    """One point per subcell centre inside the tile, with a fallback for every thin island."""
    box = tile.boundingBox()
    dx, dy = box.width() / _SAMPLES, box.height() / _SAMPLES
    points = []
    for part in tile.asGeometryCollection():
        engine = QgsGeometry.createGeometryEngine(part.constGet())
        engine.prepareGeometry()
        start = len(points)
        for row in range(_SAMPLES):
            y = box.yMaximum() - (row + 0.5) * dy
            for col in range(_SAMPLES):
                p = QgsPoint(box.xMinimum() + (col + 0.5) * dx, y)
                if engine.contains(p):
                    points.append(p)
        if len(points) == start:
            points.append(QgsPoint(safe_point(part).asPoint()))
    # Start navigation near the centre and move to the remaining gaps as the user pans.
    center = box.center()
    points.sort(key=lambda p: center.sqrDist(p.x(), p.y()))
    return points


class Coverage:
    """The tiles, navigation targets and grid outline all share a local metric CRS."""

    def __init__(self, geometry, crs):
        if (geometry is None or geometry.isEmpty() or geometry.type() != GEOM_POLYGON
                or crs is None or not crs.isValid()):
            raise ValueError("Choose a polygon grid with a valid CRS.")
        self.crs = choose_metric_crs(crs, geometry.boundingBox())
        self.shape = transformer(crs, self.crs)(geometry)
        if not self.shape.isGeosValid():
            self.shape = polygonal(self.shape.makeValid())
        area = self.shape.area()
        if not math.isfinite(area) or area <= 0:
            raise ValueError("The grid has no usable area.")
        self.tiles = list(_tiles(self.shape))
        if not self.tiles:
            raise ValueError("The grid has no usable tiles.")
        self._points = [_samples(tile) for tile in self.tiles]
        self._full = [(1 << len(points)) - 1 for points in self._points]
        self._sample_area = [tile.area() / len(points) for tile, points in zip(self.tiles, self._points)]
        self._total = area
        # Never apply old masks to a changed boundary, even one with the same number of tiles.
        self._prefix = "1:" + hashlib.sha256(bytes(self.shape.asWkb())).hexdigest()[:16] + ":"
        self.reset()

    def _set_masks(self, masks):
        self._masks = masks
        self.states = [0 if not m else 2 if m == full else 1 for m, full in zip(masks, self._full)]
        if not any(masks):
            self.percent = 0
        elif masks == self._full:
            self.percent = 100
        else:
            # A clipped edge tile contributes only its share of the grid area.
            seen = sum(bin(m).count("1") * area for m, area in zip(masks, self._sample_area))
            self.percent = min(99, max(1, round(100 * seen / self._total)))

    def reset(self):
        self._set_masks([0] * len(self.tiles))

    def visit(self, footprint, crs):
        """Add newly visible samples using the actual viewport, including any rotation."""
        if (self.percent == 100 or footprint is None or footprint.isEmpty()
                or footprint.type() != GEOM_POLYGON or crs is None or not crs.isValid()):
            return False
        try:
            view = transformer(crs, self.crs)(footprint)
        except QgsCsException:
            return False
        bounds = view.boundingBox()
        if not bounds.intersects(self.shape.boundingBox()):
            return False
        engine = QgsGeometry.createGeometryEngine(view.constGet())
        engine.prepareGeometry()
        masks = self._masks.copy()
        for i, tile in enumerate(self.tiles):
            if masks[i] == self._full[i] or not bounds.intersects(tile.boundingBox()):
                continue
            if engine.contains(tile.constGet()):
                masks[i] = self._full[i]
                continue
            for j, point in enumerate(self._points[i]):
                if not masks[i] & (1 << j) and engine.intersects(point):
                    masks[i] |= 1 << j
        if masks == self._masks:
            return False
        self._set_masks(masks)
        return True

    def target(self, index):
        """An unseen sample, or an interior centre for a finished tile."""
        missing = self._full[index] ^ self._masks[index]
        if missing:
            first = (missing & -missing).bit_length() - 1
            return QgsPointXY(self._points[index][first])
        tile = self.tiles[index]
        center = tile.boundingBox().center()
        return center if tile.contains(center) else safe_point(tile).asPoint()

    def dump(self):
        return self._prefix + ".".join(format(mask, "x") for mask in self._masks)

    def restore(self, value):
        """Reject invalid or stale data without overwriting current progress."""
        if not isinstance(value, str) or not value.startswith(self._prefix):
            return False
        fields = value[len(self._prefix):].split(".", len(self.tiles))
        if len(fields) != len(self.tiles):
            return False
        masks = []
        for text, full in zip(fields, self._full):
            if len(text) > (full.bit_length() + 3) // 4 or not re.fullmatch("[0-9a-f]+", text):
                return False
            mask = int(text, 16)
            if mask > full:
                return False
            masks.append(mask)
        self._set_masks(masks)
        return True
