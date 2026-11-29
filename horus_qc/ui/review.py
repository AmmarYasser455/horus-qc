"""Review mode: a keyboard-driven map tool for the daily building review.

Keys, along the home row (they win over QGIS shortcuts only while this tool is active):
  A approve + next (Shift = whole block)   S skip   D back   F flag + next
  G grow a group of similar neighbours (Shift = drop it)   H same move again
  J Google Earth follows the map   K pick the roof->base lean   L remove the review mark
  1-9 move to base by N floors   arrows small move (Shift = bigger)
  ] / [ next / previous QC error   C check this building now   Esc cancel
"""

import json
import math

from qgis.PyQt.QtCore import QEvent, QObject, Qt, pyqtSignal
from qgis.core import (
    QgsCoordinateTransform,
    QgsFeatureRequest,
    QgsGeometry,
    QgsPointXY,
    QgsProject,
    QgsRectangle,
)
from qgis.gui import QgsMapTool

from ..core.geomutils import choose_metric_crs, safe_point, transformer
from ..core.editing import EditError, ensure_editable
from ..core.block import MAX_BLOCK, grow_block
from ..core.review import APPROVED, FLAGGED, DailyStats, now_text, serpentine_order
from ..core.store import keys_for, layer_identity
from .markers import centre_on

PROJECT_SCOPE = "horus_qc"
VECTORS_KEY = "shift_vectors"


class ReviewController(QObject):
    changed = pyqtSignal()  # queue position, stats or vector changed
    message = pyqtSignal(str, int)  # text, level (0 info, 1 warning, 3 success)
    error_nav = pyqtSignal(int)  # +1 / -1 : next / previous QC error
    check_now = pyqtSignal(object)  # building fid to live-check
    tool_toggled = pyqtSignal(bool)
    earth_key = pyqtSignal()

    def __init__(self, iface, highlighter, settings_getter, store):
        super().__init__()
        self.iface = iface
        self.canvas = iface.mapCanvas()
        self.hl = highlighter
        self.settings = settings_getter
        self.layer = None
        self.grid = None
        self.queue = []
        self.pos = -1
        self.current = None
        self.store = store
        self._layer_key = ""
        self._keys = {}  # fid -> stable key
        self._status = {}  # key -> status
        self._grid_cache = {}  # fid -> lean key
        self.stats = DailyStats()
        self.vectors = {}
        self.last_mult = 1
        self.ref_floors = 1
        self.only_unreviewed = True
        self._pick = 0
        self._roof = None
        self.tool = ReviewTool(self.canvas, self)
        self.load_vectors()

    # ------------------------------------------------------------- setup
    def set_layers(self, buildings, grid):
        if buildings is not self.layer:
            self.queue, self.pos, self.current = [], -1, None
            self.hl.show_current(None, None)
            if self.layer is not None:
                try:
                    self.layer.geometryChanged.disconnect(self._on_geometry_changed)
                except (TypeError, RuntimeError):
                    pass
            if buildings is not None:
                # keep the highlight on the building after undo/redo or edits by other tools
                buildings.geometryChanged.connect(self._on_geometry_changed)
        self.layer = buildings
        self.grid = grid
        self._keys, self._grid_cache = {}, {}
        self._layer_key = layer_identity(buildings) if buildings is not None else ""
        self.reload_status()
        self.changed.emit()

    def reload_status(self):
        self._status = self.store.statuses(self._layer_key) if self._layer_key else {}

    def key(self, fid):
        if fid not in self._keys:
            self._keys.update(keys_for(self.layer, self.layer.primaryKeyAttributes(), [fid]))
        return self._keys.get(fid, "fid:%d" % fid)

    def _on_geometry_changed(self, fid, _geom):
        self._grid_cache.pop(fid, None)
        if fid == self.current:
            self.refresh_highlight()

    def set_queue(self, fids):
        s = self.settings()
        self.queue = serpentine_order(self.layer, fids, s.serpentine_band_m) if self.layer else []
        self.pos = -1
        self.current = None
        self._grid_cache = {}
        if self.layer is not None:  # one request for the whole queue instead of one per building
            self._keys = keys_for(self.layer, self.layer.primaryKeyAttributes(), self.queue)
        self.reload_status()
        self.changed.emit()
        return len(self.queue)

    def activate(self):
        self.canvas.setMapTool(self.tool)
        self.canvas.setFocus()
        if self.current is None and self.queue:
            self.go(+1)

    def deactivate(self):
        if self.canvas.mapTool() is self.tool:
            self.canvas.unsetMapTool(self.tool)

    def on_tool_deactivated(self):
        self._pick = 0
        self.hl.clear_pick()
        self.tool_toggled.emit(False)

    # ------------------------------------------------------------- status
    def status(self, fid):
        return self._status.get(self.key(fid), "")

    def remaining(self):
        return sum(1 for f in self.queue if self.status(f) not in (APPROVED, FLAGGED))

    # ------------------------------------------------------------- navigation
    def go(self, step):
        if not self.queue:
            self.message.emit("Press Start review on the Review tab first.", 1)
            return
        i = self.pos
        for _ in range(len(self.queue)):
            i += step
            if i < 0 or i >= len(self.queue):
                break
            if step < 0 or not self.only_unreviewed or self.status(self.queue[i]) not in (APPROVED, FLAGGED):
                self._set_current(self.queue[i], i)
                return
        self.message.emit("No more buildings in this direction." if step < 0 else
                          "All buildings in the queue are reviewed. Well done!", 3 if step > 0 else 0)

    def _set_current(self, fid, pos=None):
        if fid != self.current and self.layer is not None and self.layer.selectedFeatureCount():
            self.layer.removeSelection()  # or the next number key would move the previous block again
        self.current = fid
        if pos is not None:
            self.pos = pos
        elif fid in self.queue:
            self.pos = self.queue.index(fid)
        self.hl.show_current(self.layer, fid)
        s = self.settings()
        f = self.layer.getFeature(fid) if self.layer else None
        if f is not None and f.isValid() and f.hasGeometry() and s.auto_zoom:
            centre_on(self.canvas, f.geometry(), self.layer.crs(), s.zoom_scale)
        self.changed.emit()

    def refresh_highlight(self):
        self.hl.show_current(self.layer, self.current)

    def select_at(self, map_point):
        if self.layer is None:
            return
        ct = QgsCoordinateTransform(self.canvas.mapSettings().destinationCrs(), self.layer.crs(), QgsProject.instance())
        try:
            p = ct.transform(map_point)
        except Exception:
            return
        tol = self.canvas.mapUnitsPerPixel() * 6
        tol = ct.transformBoundingBox(QgsRectangle(map_point.x() - tol, map_point.y() - tol,
                                                   map_point.x() + tol, map_point.y() + tol))
        pg = QgsGeometry.fromPointXY(p)
        best = None
        req = QgsFeatureRequest().setFilterRect(tol).setNoAttributes()
        for f in self.layer.getFeatures(req):
            g = f.geometry()
            inside = g.contains(pg)
            d = 0.0 if inside else g.distance(pg)
            rank = (0 if inside else 1, g.area() if inside else d)
            if best is None or rank < best[0]:
                best = (rank, f.id())
        if best is not None:
            self._set_current(best[1])

    # ------------------------------------------------------------- review actions
    def mark(self, status, fids=None):
        if self.current is None or self.layer is None:
            self.message.emit("No building selected. Press S or click a building.", 1)
            return
        keys = [self.key(f) for f in (fids or [self.current])]
        try:
            self.store.set_status(self._layer_key, keys, status, self.settings().reviewer, now_text())
        except Exception as e:  # disk full, profile on a lost drive...
            self.message.emit("Couldn't save the review mark on this computer: %s" % e, 1)
            return
        self._status.update({k: status for k in keys})
        self.layer.removeSelection()
        self.go(+1)
        self.changed.emit()

    def approve(self, block=False):
        targets = self._targets() if block else None
        self.mark(APPROVED, targets)
        if targets and len(targets) > 1:
            self.message.emit("%d buildings approved." % len(targets), 3)

    def flag(self):
        self.mark(FLAGGED)

    def unmark(self):
        if self.current is None:
            return
        k = self.key(self.current)
        try:
            self.store.clear_status(self._layer_key, [k])
        except Exception as e:
            self.message.emit("Couldn't save the review mark on this computer: %s" % e, 1)
            return
        self._status.pop(k, None)
        self.changed.emit()
        self.message.emit("Review mark removed.", 0)

    # ------------------------------------------------------------- blocks
    def grow(self):
        if self.current is None or self.layer is None:
            self.message.emit("No building selected. Press S or click a building.", 1)
            return
        s = self.settings()
        sel = set(self.layer.selectedFeatureIds())
        before = sel if self.current in sel else {self.current}
        block = grow_block(self.layer, self.current, before, set(self.queue), s.block_gap_m, s.block_ratio)
        self.layer.selectByIds(sorted(block))
        n = len(block)
        if n >= MAX_BLOCK:
            self.message.emit("%d buildings selected: that's the largest block." % n, 1)
        elif n == len(before):
            self.message.emit("No more similar neighbours (%d selected)." % n, 0)
        else:
            self.message.emit("%d buildings selected. Check the outlines: 1-9 and the arrows now move all of them." % n, 0)

    def drop_block(self):
        if self.layer is not None:
            self.layer.removeSelection()

    # ------------------------------------------------------------- shifting
    def _targets(self):
        if self.layer is None:
            return []
        sel = list(self.layer.selectedFeatureIds())
        if sel and (self.current is None or self.current in sel):
            return sel
        return [self.current] if self.current is not None else []

    def grid_key(self, geom_layer_crs=None):
        if self.grid is None or geom_layer_crs is None:
            return "default"
        p = safe_point(geom_layer_crs)
        tx = transformer(self.layer.crs(), self.grid.crs())
        p = tx(p)
        if p.isNull():
            return "default"
        pt = p.asPoint()
        req = QgsFeatureRequest().setFilterRect(QgsRectangle(pt.x(), pt.y(), pt.x(), pt.y())).setNoAttributes()
        for f in self.grid.getFeatures(req):
            if f.geometry().intersects(p):
                return "%s:%s" % (self.grid.id(), f.id())
        return "default"

    def vector_for(self, fid):
        key = self._grid_cache.get(fid)
        if key is None:
            geom = None
            if fid is not None and self.layer is not None:
                f = self.layer.getFeature(fid)
                geom = f.geometry() if f.isValid() else None
            key = self.grid_key(geom)
            self._grid_cache[fid] = key
        return self.vectors.get(key) or self.vectors.get("default"), key

    def translate(self, fids, dx_m, dy_m, label):
        if not fids:
            self.message.emit("No building selected. Press S or click a building.", 1)
            return 0
        try:
            ensure_editable(self.layer)
        except EditError as e:
            self.message.emit(str(e), 1)
            return 0
        self.layer.beginEditCommand("Horus QC: %s" % label)
        moved = 0
        for fid in fids:
            f = self.layer.getFeature(fid)
            if not f.isValid() or not f.hasGeometry():
                continue
            g = f.geometry()
            metric = choose_metric_crs(self.layer.crs(), g.boundingBox())
            gm = transformer(self.layer.crs(), metric)(g)
            gm.translate(dx_m, dy_m)
            self.layer.changeGeometry(fid, transformer(metric, self.layer.crs())(gm))
            moved += 1
        self.layer.endEditCommand()
        self.layer.triggerRepaint()
        self.refresh_highlight()
        return moved

    def shift(self, mult=None):
        mult = self.last_mult if mult is None else mult
        vec, _key = self.vector_for(self.current)
        if not vec:
            self.message.emit("No lean yet: press K, click a roof corner, then the same corner at the base.", 1)
            return
        n = self.translate(self._targets(), vec[0] * mult, vec[1] * mult, "shift to base x%d" % mult)
        if n:
            self.last_mult = mult
            self.stats.bump("shifted", n)
            self.changed.emit()

    def nudge(self, dx, dy, big=False):
        s = self.settings()
        step = s.nudge_big_m if big else s.nudge_m
        self.translate(self._targets(), dx * step, dy * step, "nudge")

    # ------------------------------------------------------------- vector picking
    def start_pick(self):
        self._pick = 1
        self._roof = None
        if self.canvas.mapTool() is not self.tool:
            self.activate()
        self.message.emit("Click a ROOF corner of a building…", 0)

    def on_click(self, map_point):
        if self._pick == 1:
            self._roof = QgsPointXY(map_point)
            self._pick = 2
            self.message.emit("…now click the SAME corner at the BASE of the building.", 0)
            return
        if self._pick == 2:
            self._finish_pick(QgsPointXY(map_point))
            return
        self.select_at(map_point)

    def on_move(self, map_point):
        if self._pick == 2 and self._roof is not None:
            self.hl.show_pick(self._roof, QgsPointXY(map_point), self.canvas.mapSettings().destinationCrs())

    def _finish_pick(self, base):
        self._pick = 0
        self.hl.clear_pick()
        crs = self.canvas.mapSettings().destinationCrs()
        rect = QgsRectangle(self._roof, base)
        metric = choose_metric_crs(crs, rect)
        tx = transformer(crs, metric)
        a = tx(QgsGeometry.fromPointXY(self._roof)).asPoint()
        b = tx(QgsGeometry.fromPointXY(base)).asPoint()
        floors = max(1, int(self.ref_floors))
        dx, dy = (b.x() - a.x()) / floors, (b.y() - a.y()) / floors
        base_layer = None
        if self.layer is not None:
            base_layer = transformer(crs, self.layer.crs())(QgsGeometry.fromPointXY(base))
        key = self.grid_key(base_layer)
        self.vectors[key] = [dx, dy]
        self.vectors["default"] = [dx, dy]
        self.save_vectors()
        self.message.emit("Lean saved: %s per floor. Now press 1-9 to move buildings to their base." % describe_vector([dx, dy]), 3)
        self.changed.emit()

    def cancel_pick(self):
        if self._pick:
            self._pick = 0
            self.hl.clear_pick()
            self.message.emit("Vector picking cancelled.", 0)
            return True
        return False

    def clear_vectors(self):
        self.vectors = {}
        self.save_vectors()
        self.changed.emit()

    def load_vectors(self):
        raw, ok = QgsProject.instance().readEntry(PROJECT_SCOPE, VECTORS_KEY, "")
        try:
            self.vectors = json.loads(raw) if raw else {}
        except ValueError:
            self.vectors = {}

    def save_vectors(self):
        QgsProject.instance().writeEntry(PROJECT_SCOPE, VECTORS_KEY, json.dumps(self.vectors))

    # ------------------------------------------------------------- keyboard
    def action_for(self, key, modifiers):
        """The function a key runs, or None if Horus doesn't use it."""
        if modifiers & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier | Qt.KeyboardModifier.MetaModifier):
            return None
        big = bool(modifiers & Qt.KeyboardModifier.ShiftModifier)
        K = Qt.Key
        digits = {getattr(K, "Key_%d" % d): d for d in range(1, 10)}
        if key in digits:
            return lambda: self.shift(digits[key])
        return {
            K.Key_A: lambda: self.approve(big),
            K.Key_S: lambda: self.go(+1),
            K.Key_D: lambda: self.go(-1),
            K.Key_F: self.flag,
            K.Key_G: self.drop_block if big else self.grow,
            K.Key_H: lambda: self.shift(None),
            K.Key_J: self.earth_key.emit,
            K.Key_K: self.start_pick,
            K.Key_L: self.unmark,
            K.Key_Up: lambda: self.nudge(0, 1, big),
            K.Key_Down: lambda: self.nudge(0, -1, big),
            K.Key_Left: lambda: self.nudge(-1, 0, big),
            K.Key_Right: lambda: self.nudge(1, 0, big),
            K.Key_BracketRight: lambda: self.error_nav.emit(1),
            K.Key_BracketLeft: lambda: self.error_nav.emit(-1),
            K.Key_C: lambda: self.check_now.emit(self.current),
            K.Key_Escape: self.cancel_pick,
        }.get(key)

    def on_key(self, key, modifiers):
        fn = self.action_for(key, modifiers)
        if fn is None:
            return False
        fn()
        return True


class KeyFilter(QObject):
    """While review runs, Horus's keys beat QGIS shortcuts (S is snapping) and the map's own arrow panning."""

    def __init__(self, controller):
        super().__init__()
        self.ctrl = controller

    def eventFilter(self, _obj, e):  # noqa: N802
        if e.type() == QEvent.Type.ShortcutOverride:
            if self.ctrl.action_for(e.key(), e.modifiers() & ~Qt.KeyboardModifier.KeypadModifier) is not None:
                e.accept()  # send it on as a normal key press instead of a QGIS shortcut
                return True
        elif e.type() == QEvent.Type.KeyPress:
            return self.ctrl.on_key(e.key(), e.modifiers() & ~Qt.KeyboardModifier.KeypadModifier)
        return False


def describe_vector(vec):
    if not vec:
        return "not set"
    dx, dy = vec
    dist = math.hypot(dx, dy)
    bearing = (math.degrees(math.atan2(dx, dy)) + 360.0) % 360.0
    names = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
    return "%.2f m towards %s (%.0f°)" % (dist, names[int((bearing + 22.5) // 45) % 8], bearing)


class ReviewTool(QgsMapTool):
    def __init__(self, canvas, controller):
        super().__init__(canvas)
        self.ctrl = controller
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.keys = KeyFilter(controller)

    def canvasReleaseEvent(self, e):  # noqa: N802
        if e.button() == Qt.MouseButton.LeftButton:
            self.ctrl.on_click(e.mapPoint())

    def canvasMoveEvent(self, e):  # noqa: N802
        self.ctrl.on_move(e.mapPoint())

    def keyPressEvent(self, e):  # noqa: N802
        if self.ctrl.on_key(e.key(), e.modifiers()):
            e.accept()
        else:
            e.ignore()

    def activate(self):
        super().activate()
        self.canvas().installEventFilter(self.keys)
        self.ctrl.tool_toggled.emit(True)

    def deactivate(self):
        self.canvas().removeEventFilter(self.keys)
        self.ctrl.on_tool_deactivated()
        super().deactivate()
