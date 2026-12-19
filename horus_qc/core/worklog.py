"""The edit log: every saved edit to a building or a road, with its grid cell.

Only edits that are really saved are logged: undone or discarded work never counts.
Each row holds the time, the editor, the layer, the feature's key, what happened
(added / changed / deleted) and the label of the grid cell it lies in. No geometry
or coordinates are stored.
"""

import datetime

from qgis.PyQt import sip
from qgis.PyQt.QtCore import QObject, pyqtSignal
from qgis.core import (
    QgsCoordinateTransform,
    QgsExpression,
    QgsExpressionContext,
    QgsExpressionContextUtils,
    QgsFeatureRequest,
    QgsProject,
    QgsRectangle,
)

from .geomutils import safe_point
from .grids import cell_label
from .store import ADDED, BUILDING, CHANGED, DELETED, ROAD, key_of, keys_for, layer_identity


def now_text():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def today_text():
    return datetime.date.today().isoformat()


def _in_grid_crs(geometry, tx):
    """A point of ``geometry`` in the grid CRS, or None (no geometry, or one the grid CRS can't hold)."""
    if geometry is None or geometry.isNull() or geometry.isEmpty():
        return None
    p = safe_point(geometry)
    try:
        p.transform(tx)
    except Exception:
        return None
    return p


class GridLabels:
    """Label of the grid cell holding a geometry: its grid ID, else the grid's display name, else its feature id."""

    def __init__(self, grid, id_field=""):
        self.grid = grid
        self.id_field = id_field

    def label_for(self, geometries, crs):
        """{key: label} for {key: geometry in ``crs``}; '' where no cell holds it."""
        if self.grid is None or not geometries:
            return {k: "" for k in geometries}
        tx = QgsCoordinateTransform(crs, self.grid.crs(), QgsProject.instance())
        points = {}
        for k, g in geometries.items():
            p = _in_grid_crs(g, tx)
            if p is not None:
                points[k] = p
        if not points:
            return {k: "" for k in geometries}
        rect = QgsRectangle()
        rect.setMinimal()
        for p in points.values():
            rect.combineExtentWith(p.boundingBox())
        cells = [c for c in self.grid.getFeatures(QgsFeatureRequest().setFilterRect(rect)) if c.hasGeometry()]
        expr = QgsExpression(self.grid.displayExpression())
        ctx = QgsExpressionContext(QgsExpressionContextUtils.globalProjectLayerScopes(self.grid))
        names, out = {}, {}
        for k in geometries:
            p = points.get(k)
            cell = next((c for c in cells if p is not None and c.geometry().intersects(p)), None)
            if cell is None:
                out[k] = ""
                continue
            if cell.id() not in names and self.id_field:
                names[cell.id()] = cell_label(cell, self.id_field)
            elif cell.id() not in names:
                ctx.setFeature(cell)
                value = expr.evaluate(ctx)
                ok = value not in (None, "") and not expr.hasEvalError()
                names[cell.id()] = str(value) if ok else "#%d" % cell.id()
            out[k] = names[cell.id()]
        return out


class _LayerLog:
    """Snapshots one layer's edit buffer just before a save and logs it after the save."""

    def __init__(self, tracker, layer, kind):
        self.tracker = tracker
        self.layer = layer
        self.kind = kind
        self.pending = None
        self.wiring = ((layer.beforeCommitChanges, self._before), (layer.committedFeaturesAdded, self._added),
                       (layer.afterCommitChanges, self._after), (layer.afterRollBack, self._discard))
        for sig, slot in self.wiring:
            sig.connect(slot)

    def disconnect(self):
        if sip.isdeleted(self.layer):  # cached PyQt signals are unsafe once QGIS has removed their sender
            return
        try:
            for sig, slot in self.wiring:
                sig.disconnect(slot)
        except (TypeError, RuntimeError):  # the layer is already gone
            pass

    def _before(self, *_):
        try:
            self.pending = self._snapshot()
        except Exception:  # logging must never get in the way of saving
            self.pending = None

    def _snapshot(self):
        """{(feature key, action): geometry} of the edits about to be saved."""
        buf = self.layer.editBuffer()
        if buf is None:
            return None
        pk = self.layer.primaryKeyAttributes()
        deleted = set(buf.deletedFeatureIds())
        changed_geoms = buf.changedGeometries()
        changed = {f for f in set(changed_geoms) | set(buf.changedAttributeValues()) if f >= 0} - deleted
        provider = self.layer.dataProvider()
        # asked from the provider: deleted features are already gone from the layer
        keys = keys_for(provider, pk, changed | deleted)
        geoms = {}
        stored = list((changed - set(changed_geoms)) | deleted)
        if stored:
            for f in provider.getFeatures(QgsFeatureRequest().setFilterFids(stored).setNoAttributes()):
                geoms[f.id()] = f.geometry()
        geoms.update({fid: g for fid, g in changed_geoms.items() if fid in changed})
        rows = {}
        for fid in changed:
            rows[(keys.get(fid, "fid:%d" % fid), CHANGED)] = geoms.get(fid)
        for fid in deleted:
            rows[(keys.get(fid, "fid:%d" % fid), DELETED)] = geoms.get(fid)
        # with transaction groups new features already have their final id and no committed signal follows
        for f in buf.addedFeatures().values():
            if f.id() >= 0:
                rows[(key_of(f, pk), ADDED)] = f.geometry()
        return rows

    def _added(self, _layer_id, features):
        if self.pending is not None:
            pk = self.layer.primaryKeyAttributes()
            for f in features:
                self.pending[(key_of(f, pk), ADDED)] = f.geometry()

    def _after(self, *_):
        rows, self.pending = self.pending, None
        if rows:
            self.tracker.record(self, rows)

    def _discard(self, *_):
        self.pending = None


class WorkTracker(QObject):
    """Logs saved edits on the building layers and the roads layer."""

    saved = pyqtSignal()

    def __init__(self, store, editor_getter=lambda: "", id_field_getter=lambda: ""):
        super().__init__()
        self.store = store
        self.editor = editor_getter
        self.id_field = id_field_getter
        self.grid = None
        self._logs = []

    def watch(self, buildings, roads, grid=None, extra_buildings=()):
        """Follow each project layer once, even when Check selects a district already watched."""
        self.grid = grid
        wanted = {lyr: BUILDING for lyr in (buildings, *extra_buildings) if lyr is not None}
        if roads is not None:
            wanted[roads] = ROAD
        # Keep pending snapshots if the selection changes during a save.
        previous = {(log.layer, log.kind): log for log in self._logs}
        self._logs = [previous.pop((lyr, kind), None) or _LayerLog(self, lyr, kind)
                      for lyr, kind in wanted.items()]
        for log in previous.values():
            log.disconnect()

    def record(self, log, rows):
        try:
            cells = GridLabels(self.grid, self.id_field()).label_for(rows, log.layer.crs())
            when, who = now_text(), self.editor()
            layer_key, name = layer_identity(log.layer), log.layer.name()
            self.store.log_edits([(when, who, layer_key, log.kind, name, feat, action, cells.get((feat, action), ""))
                                  for feat, action in sorted(rows)])
        except Exception:  # the edits are already safe; only the log entry is lost
            return
        self.saved.emit()
