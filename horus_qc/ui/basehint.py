"""Base hint: a dashed "ghost" of the selected building, shifted from its roof to where its base should be.

In satellite imagery a building leans away from the satellite: the roof you see is shifted
from the base, by the same direction everywhere in one image and by roughly the same
distance per floor. Pick that lean once (a roof corner, then the same corner at the base)
and Horus draws the ghost of any selected building.

In villages, where every house has its own height, the **floor ladder** shows the ghosts for
1, 2, 3… floors at once, numbered: the one that sits on the base in the imagery tells the
floors, without counting them. The chosen floors (menu, or the one-floor-more/less keys) is
the highlighted rung.

It is only a guide drawn on the map: Horus never moves a building. Move it yourself with
the QGIS tools if the ghost matches the base in the imagery.
"""

import json
import math

from qgis.PyQt.QtCore import QObject, QPointF, QRectF, QSettings, Qt, pyqtSignal
from qgis.PyQt.QtGui import QColor, QFont, QFontMetrics, QPainterPath, QPen
from qgis.core import QgsCoordinateTransform, QgsGeometry, QgsPointXY, QgsProject, QgsRectangle
from qgis.gui import QgsMapCanvasItem, QgsMapTool, QgsRubberBand

from ..compat import GEOM_LINE, GEOM_POLYGON
from ..core.geomutils import choose_metric_crs, transformer

PROJECT_SCOPE = "horus_qc"
LEAN_KEY = "base_lean"  # {"dx": m, "dy": m} per floor, east and north
MAX_GHOSTS = 30
MAX_LADDER_BUILDINGS = 10
MAX_FLOORS = 12
LADDER_KEY = "horus_qc/base_ladder"  # 0: one ghost; n: the ladder up to n floors
LADDER_CHOICES = (3, 5, 8)
DEFAULT_LADDER = 5
GHOST_COLOR = "#39ff14"


def ladder_size():
    try:
        n = int(QSettings().value(LADDER_KEY, DEFAULT_LADDER))
    except (TypeError, ValueError):
        n = DEFAULT_LADDER
    return max(0, min(MAX_FLOORS, n))


def set_ladder_size(n):
    QSettings().setValue(LADDER_KEY, int(n))


def describe(dx, dy):
    """'1.20 m towards SW (225°)' for a shift of dx east, dy north (metres)."""
    dist = math.hypot(dx, dy)
    bearing = (math.degrees(math.atan2(dx, dy)) + 360.0) % 360.0
    names = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
    return "%.2f m towards %s (%.0f°)" % (dist, names[int((bearing + 22.5) // 45) % 8], bearing)


def lean_between(roof, base, crs, floors=1):
    """(dx, dy) in metres per floor from a roof point to the same point at the base (both in ``crs``)."""
    metric = choose_metric_crs(crs, QgsRectangle(roof, base))
    tx = transformer(crs, metric)
    a = tx(QgsGeometry.fromPointXY(QgsPointXY(roof))).asPoint()
    b = tx(QgsGeometry.fromPointXY(QgsPointXY(base))).asPoint()
    floors = max(1, int(floors))
    return (b.x() - a.x()) / floors, (b.y() - a.y()) / floors


def ghosts_of(geometry, crs, lean, floors_list):
    """[(floors, ghost in ``crs``)] for each number of floors in ``floors_list``."""
    if geometry is None or geometry.isNull() or geometry.isEmpty() or lean is None:
        return []
    metric = choose_metric_crs(crs, geometry.boundingBox())
    base = transformer(crs, metric)(geometry)
    if base.isNull():
        return []
    back = transformer(metric, crs)
    out = []
    for n in floors_list:
        g = QgsGeometry(base)
        g.translate(lean[0] * n, lean[1] * n)
        g = back(g)
        if not g.isNull():
            out.append((n, g))
    return out


def ghost_of(geometry, crs, lean, floors):
    """A copy of ``geometry`` (in ``crs``) shifted by ``floors`` times ``lean`` (metres), or None."""
    ladder = ghosts_of(geometry, crs, lean, [floors])
    return ladder[0][1] if ladder else None


def leading_corner(geometry, lean):
    """The vertex of ``geometry`` furthest in the lean's direction: where a rung's number goes."""
    best, score = None, None
    for v in geometry.vertices():
        s = v.x() * lean[0] + v.y() * lean[1]
        if score is None or s > score:
            best, score = QgsPointXY(v.x(), v.y()), s
    return best


class FloorLabel(QgsMapCanvasItem):
    """A floor number drawn on the map next to a ladder rung."""

    def __init__(self, canvas, point, text, strong, direction):
        super().__init__(canvas)
        self.point, self.text, self.strong = QgsPointXY(point), text, strong
        length = math.hypot(*direction) or 1.0
        self.offset = QPointF(11 * direction[0] / length, -11 * direction[1] / length)  # screen y goes down
        self.font = QFont()
        self.font.setBold(True)
        self.font.setPointSize(10 if strong else 8)
        self.setZValue(10)
        self.updatePosition()

    def boundingRect(self):  # noqa: N802
        return QRectF(-22, -18, 44, 36)

    def paint(self, painter, *_):
        m = QFontMetrics(self.font)
        w = m.horizontalAdvance(self.text) if hasattr(m, "horizontalAdvance") else m.width(self.text)
        path = QPainterPath()
        path.addText(QPointF(self.offset.x() - w / 2.0, self.offset.y() + m.ascent() / 2.5), self.font, self.text)
        painter.setRenderHint(painter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(0, 0, 0, 210), 3))
        painter.drawPath(path)
        painter.fillPath(path, QColor("#ffffff") if self.strong else QColor(GHOST_COLOR))

    def updatePosition(self):  # noqa: N802
        self.setPos(self.toCanvasCoordinates(self.point))


class LeanPicker(QgsMapTool):
    """Two clicks: a roof corner, then the same corner at the base. Esc cancels."""

    def __init__(self, canvas, done, cancelled):
        super().__init__(canvas)
        self.done, self.cancelled = done, cancelled
        self.roof = None
        self.band = None
        self.setCursor(Qt.CursorShape.CrossCursor)

    def canvasReleaseEvent(self, e):  # noqa: N802
        if e.button() != Qt.MouseButton.LeftButton:
            return
        p = QgsPointXY(e.mapPoint())
        if self.roof is None:
            self.roof = p
            self.band = QgsRubberBand(self.canvas(), GEOM_LINE)
            self.band.setStrokeColor(QColor(GHOST_COLOR))
            self.band.setWidth(2)
            self._line(p)
            return
        roof, self.roof = self.roof, None
        self._drop()
        self.done(roof, p)

    def canvasMoveEvent(self, e):  # noqa: N802
        if self.roof is not None and self.band is not None:
            self._line(QgsPointXY(e.mapPoint()))

    def _line(self, end):
        self.band.reset(GEOM_LINE)
        self.band.addPoint(self.roof, False)
        self.band.addPoint(end, True)

    def keyPressEvent(self, e):  # noqa: N802
        if e.key() == Qt.Key.Key_Escape:
            self.roof = None
            self._drop()
            self.cancelled()
            e.accept()
        else:
            e.ignore()

    def deactivate(self):
        self.roof = None
        self._drop()
        super().deactivate()

    def _drop(self):
        if self.band is not None:
            try:
                self.band.reset()
                self.canvas().scene().removeItem(self.band)
            except RuntimeError:
                pass
            self.band = None


class BaseHint(QObject):
    """Draws the ghosts of the selected buildings: the ladder of floors, or the chosen floors only."""

    changed = pyqtSignal()
    message = pyqtSignal(str, int)

    def __init__(self, canvas, layer_getter):
        super().__init__()
        self.canvas = canvas
        self.layer = layer_getter
        self.on = False
        self.floors = 1
        self.lean = None
        self.ladder = ladder_size()
        self._bands = []
        self._labels = []
        self._watched = None
        self._picker = None
        self._previous_tool = None
        self.floors_asker = None
        canvas.destinationCrsChanged.connect(self.redraw)
        self.load()

    # ------------------------------------------------------------- the lean, kept in the project
    def load(self):
        raw, _ok = QgsProject.instance().readEntry(PROJECT_SCOPE, LEAN_KEY, "")
        try:
            d = json.loads(raw) if raw else None
            self.lean = (float(d["dx"]), float(d["dy"])) if d else None
        except (ValueError, KeyError, TypeError):
            self.lean = None
        self.redraw()
        self.changed.emit()

    def set_lean(self, dx, dy):
        self.lean = (float(dx), float(dy))
        QgsProject.instance().writeEntry(PROJECT_SCOPE, LEAN_KEY, json.dumps({"dx": self.lean[0], "dy": self.lean[1]}))
        self.redraw()
        self.changed.emit()

    def clear_lean(self):
        self.lean = None
        QgsProject.instance().removeEntry(PROJECT_SCOPE, LEAN_KEY)
        self.redraw()
        self.changed.emit()

    def lean_text(self):
        return describe(*self.lean) + " per floor" if self.lean else "not picked yet"

    # ------------------------------------------------------------- picking
    def start_pick(self, floors_asker=None):
        """Let the user click a roof corner and the same corner at the base."""
        self.floors_asker = floors_asker
        if self._picker is None:
            self._picker = LeanPicker(self.canvas, self._picked, self._pick_cancelled)
        current = self.canvas.mapTool()
        if current is not self._picker:
            self._previous_tool = current
        self.canvas.setMapTool(self._picker)
        self.message.emit("Base hint: click a ROOF corner of a building, then the SAME corner at its BASE. "
                          "Esc cancels.", 0)

    def _picked(self, roof, base):
        floors = self.floors_asker() if self.floors_asker else 1
        self._restore_tool()
        if not floors:
            self.message.emit("Lean not changed.", 0)
            return
        dx, dy = lean_between(roof, base, self.canvas.mapSettings().destinationCrs(), floors)
        self.set_lean(dx, dy)
        self.set_on(True)
        self.message.emit("Lean saved: %s. Select a building to see where its base should be." % self.lean_text(), 3)

    def _pick_cancelled(self):
        self._restore_tool()
        self.message.emit("Picking the lean cancelled.", 0)

    def _restore_tool(self):
        if self._previous_tool is not None:
            try:
                self.canvas.setMapTool(self._previous_tool)
            except RuntimeError:  # that tool is gone
                self.canvas.unsetMapTool(self._picker)
            self._previous_tool = None
        elif self._picker is not None:
            self.canvas.unsetMapTool(self._picker)

    # ------------------------------------------------------------- showing
    def set_on(self, on):
        self.on = bool(on)
        self.watch(self.layer())
        self.redraw()
        self.changed.emit()

    def set_floors(self, floors):
        self.floors = max(1, min(MAX_FLOORS, int(floors)))
        self.redraw()
        self.changed.emit()

    def set_ladder(self, n):
        """Show the ladder up to ``n`` floors (0: only the ghost for the chosen floors). Remembered."""
        self.ladder = max(0, min(MAX_FLOORS, int(n)))
        set_ladder_size(self.ladder)
        self.redraw()
        self.changed.emit()

    def watch(self, layer):
        """Follow the selection and edits of the buildings layer."""
        if layer is self._watched:
            return
        self._unwatch()
        self._watched = layer
        if layer is not None:
            for sig in (layer.selectionChanged, layer.geometryChanged, layer.afterRollBack, layer.featureDeleted):
                sig.connect(self.redraw)

    def _unwatch(self):
        if self._watched is not None:
            for sig in ("selectionChanged", "geometryChanged", "afterRollBack", "featureDeleted"):
                try:
                    getattr(self._watched, sig).disconnect(self.redraw)
                except (TypeError, RuntimeError):
                    pass
        self._watched = None

    def ghosts(self):
        """[(fid, floors, ghost geometry in the layer CRS, highlighted)] for the selected buildings.

        With the ladder on, every floor from 1 up to the ladder size (and the chosen floors, if
        higher) has its ghost; the chosen floors is highlighted. Without it, only that one.
        """
        layer = self._watched
        if not self.on or self.lean is None or layer is None:
            return []
        if self.ladder:
            floors_list = list(range(1, max(self.ladder, self.floors) + 1))
            limit = MAX_LADDER_BUILDINGS
        else:
            floors_list, limit = [self.floors], MAX_GHOSTS
        out, buildings = [], 0
        for f in layer.getSelectedFeatures():
            if buildings >= limit:
                break
            rungs = ghosts_of(f.geometry() if f.hasGeometry() else None, layer.crs(), self.lean, floors_list)
            if rungs:
                buildings += 1
                out.extend((f.id(), n, g, n == self.floors) for n, g in rungs)
        return out

    def redraw(self, *_):
        self._drop()
        layer = self._watched
        ghosts = self.ghosts()
        if not ghosts:
            return
        to_map = QgsCoordinateTransform(layer.crs(), self.canvas.mapSettings().destinationCrs(), QgsProject.instance())
        for _fid, n, g, strong in ghosts:
            rb = QgsRubberBand(self.canvas, GEOM_POLYGON)
            c = QColor(GHOST_COLOR)
            if not strong:
                c.setAlpha(150)
            rb.setStrokeColor(c)
            fill = QColor(c)
            fill.setAlpha(35 if strong else 0)
            rb.setFillColor(fill)
            rb.setWidth(2.5 if strong else 1)
            rb.setLineStyle(Qt.PenStyle.DashLine)
            rb.setToGeometry(g, layer.crs())
            rb.show()
            self._bands.append(rb)
            if self.ladder:
                self._label(to_map, g, n, strong)

    def _label(self, to_map, ghost, n, strong):
        corner = leading_corner(ghost, self.lean)
        if corner is None:
            return
        try:
            corner = to_map.transform(corner)
        except Exception:  # a number off the map projection is simply not drawn
            return
        self._labels.append(FloorLabel(self.canvas, corner, str(n), strong, self.lean))

    def _drop(self):
        for rb in self._bands:
            try:
                rb.reset()
                self.canvas.scene().removeItem(rb)
            except RuntimeError:
                pass
        for item in self._labels:
            try:
                self.canvas.scene().removeItem(item)
            except RuntimeError:
                pass
        self._bands, self._labels = [], []

    def cleanup(self):
        self._drop()
        self._unwatch()
        if self._picker is not None and self.canvas.mapTool() is self._picker:
            self._restore_tool()
        try:
            self.canvas.destinationCrsChanged.disconnect(self.redraw)
        except (TypeError, RuntimeError):
            pass
