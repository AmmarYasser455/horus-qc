"""Live checks: the problem list follows your edits, without pressing Check.

A moment after each edit, the edited buildings and roads (and the buildings next to an
edited road) are re-checked with every enabled check that only needs the features
around an edit. The panel then swaps their old problems for the new ones.
"""

from qgis.PyQt.QtCore import QObject, QTimer, pyqtSignal
from qgis.core import QgsFeatureRequest

from ..compat import MSG_WARNING
from ..core.geomutils import expand, metres_to_units, transformer
from ..core.jobs import live_check

DELAY_MS = 400


class LiveChecker(QObject):
    """Emits ``updated(checked, errors, gone)`` after edits.

    ``checked`` and ``gone`` map a layer id to feature ids: ``checked`` were re-checked
    and ``errors`` are all their open problems; ``gone`` no longer exist.
    """

    updated = pyqtSignal(dict, list, dict)

    def __init__(self, iface, settings_getter, ignored_getter, area_getter):
        super().__init__()
        self.iface = iface
        self.settings = settings_getter
        self.ignored = ignored_getter
        self.area = area_getter  # work-area grid cells (grid CRS), or []
        self.buildings = self.roads = self.grid = None
        self._pending = {}  # layer id -> fids to re-check
        self._gone = {}  # layer id -> deleted fids
        self._touched = {}  # layer id -> fids edited since the last save or rollback
        self._wiring = []
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(DELAY_MS)
        self._timer.timeout.connect(self._run)

    @property
    def active(self):
        return bool(self.settings().live_check)

    def watch(self, buildings, roads, grid):
        self.stop()
        self.buildings, self.roads, self.grid = buildings, roads, grid
        for layer in (buildings, roads):
            if layer is None:
                continue
            lid = layer.id()
            wiring = (
                (layer.geometryChanged, lambda fid, _g, i=lid: self._queue(i, fid)),
                (layer.featureAdded, lambda fid, i=lid: self._queue(i, fid)),
                (layer.featureDeleted, lambda fid, i=lid: self._deleted(i, fid)),
                (layer.committedFeaturesAdded, lambda _lid, feats, i=lid: self._saved_new(i, feats)),
                (layer.afterRollBack, lambda i=lid: self._rolled_back(i)),
            )
            for sig, slot in wiring:
                sig.connect(slot)
            self._wiring += wiring

    def stop(self):
        for sig, slot in self._wiring:
            try:
                sig.disconnect(slot)
            except (TypeError, RuntimeError):  # the layer is already gone
                pass
        self._wiring = []
        self._pending, self._gone, self._touched = {}, {}, {}
        self._timer.stop()

    # ------------------------------------------------------------------ edits
    def _queue(self, layer_id, fid):
        if not self.active:
            return
        self._pending.setdefault(layer_id, set()).add(fid)
        self._touched.setdefault(layer_id, set()).add(fid)
        self._timer.start()

    def _deleted(self, layer_id, fid):
        if not self.active:
            return
        self._pending.get(layer_id, set()).discard(fid)
        self._gone.setdefault(layer_id, set()).add(fid)
        self._timer.start()

    def _saved_new(self, layer_id, features):
        """New features get their final ids when saved: their problems move to the new ids."""
        if not self.active:
            return
        touched = self._touched.pop(layer_id, set())
        self._gone.setdefault(layer_id, set()).update(f for f in touched if f < 0)
        self._pending.setdefault(layer_id, set()).update(f.id() for f in features)
        self._timer.start()

    def _rolled_back(self, layer_id):
        """Edits thrown away: features are back as they were saved and new ones are gone."""
        if not self.active:
            return
        touched = self._touched.pop(layer_id, set())
        self._gone.setdefault(layer_id, set()).update(f for f in touched if f < 0)
        self._pending.setdefault(layer_id, set()).update(f for f in touched if f >= 0)
        self._timer.start()

    # ------------------------------------------------------------------ checking
    def _buildings_near_roads(self, road_fids):
        """Buildings next to edited roads: their 'Building on road' result may change."""
        if self.buildings is None or self.roads is None or not road_fids:
            return set()
        to_buildings = transformer(self.roads.crs(), self.buildings.crs())
        s = self.settings()
        # buildings a road edit can concern: on its corridor, or newly reached by it (a new alley)
        reach = metres_to_units(max(s.road_buffer_m, getattr(s, "road_access_m", 0.0)) + 1.0, self.buildings.crs())
        out = set()
        for f in self.roads.getFeatures(QgsFeatureRequest().setFilterFids(list(road_fids)).setNoAttributes()):
            if f.hasGeometry():
                rect = expand(to_buildings(f.geometry()).boundingBox(), reach)
                req = QgsFeatureRequest().setFilterRect(rect).setNoAttributes()
                out.update(b.id() for b in self.buildings.getFeatures(req))
        return out

    def check(self, layer_fids):
        """Re-check {layer id: fids} now; returns (checked, errors)."""
        b_id = self.buildings.id() if self.buildings is not None else None
        r_id = self.roads.id() if self.roads is not None else None
        roads = set(layer_fids.get(r_id, ())) if r_id else set()
        buildings = set(layer_fids.get(b_id, ())) if b_id else set()
        buildings |= self._buildings_near_roads(roads)
        checked = {lid: fids for lid, fids in ((b_id, buildings), (r_id, roads)) if lid and fids}
        if not checked:
            return {}, []
        errors = live_check(self.settings(), self.buildings, self.roads, self.grid, buildings, roads,
                            self.ignored(), self.area())
        return checked, errors

    def _run(self):
        pending, gone = self._pending, self._gone
        self._pending, self._gone = {}, {}
        try:
            checked, errors = self.check(pending)
        except Exception as e:  # never let a live check break editing
            self.iface.messageBar().pushMessage("Horus QC", "Live check failed: %s" % e, MSG_WARNING, 5)
            return
        if checked or gone:
            self.updated.emit(checked, errors, gone)
