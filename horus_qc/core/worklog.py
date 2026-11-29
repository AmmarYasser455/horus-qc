"""Counts buildings whose edits were really saved. Undone or discarded edits never count."""

from qgis.PyQt.QtCore import QObject, pyqtSignal

from .review import today_text
from .store import ADDED, CHANGED, DELETED, key_of, keys_for, layer_identity


class WorkTracker(QObject):
    saved = pyqtSignal()

    def __init__(self, store):
        super().__init__()
        self.store = store
        self.layer = None
        self._pending = None

    def watch(self, layer):
        if layer is self.layer:
            return
        if self.layer is not None:
            try:
                for sig, slot in self._wiring(self.layer):
                    sig.disconnect(slot)
            except (TypeError, RuntimeError):  # the layer is already gone
                pass
        self.layer = layer
        self._pending = None
        if layer is not None:
            for sig, slot in self._wiring(layer):
                sig.connect(slot)

    def _wiring(self, layer):
        return ((layer.beforeCommitChanges, self._before), (layer.committedFeaturesAdded, self._added),
                (layer.afterCommitChanges, self._after), (layer.afterRollBack, self._discard))

    def _before(self, *_):
        try:
            self._snapshot()
        except Exception:  # counting must never get in the way of saving
            self._pending = None

    def _snapshot(self):
        buf = self.layer.editBuffer()
        if buf is None:
            self._pending = None
            return
        deleted = set(buf.deletedFeatureIds())
        changed = set(buf.changedGeometries())
        changed |= set(buf.changedAttributeValues())
        changed = {f for f in changed if f >= 0} - deleted
        pk = self.layer.primaryKeyAttributes()
        # asked from the provider: deleted buildings are already gone from the layer
        keys = keys_for(self.layer.dataProvider(), pk, changed | deleted)
        name = lambda fid: keys.get(fid, "fid:%d" % fid)  # noqa: E731
        # with transaction groups new buildings already have their final id and no committed signal follows
        added = {key_of(f, pk) for f in buf.addedFeatures().values() if f.id() >= 0}
        self._pending = {ADDED: added, CHANGED: {name(f) for f in changed}, DELETED: {name(f) for f in deleted}}

    def _added(self, _layer_id, features):
        if self._pending is not None:
            pk = self.layer.primaryKeyAttributes()
            self._pending[ADDED] |= {key_of(f, pk) for f in features}

    def _after(self, *_):
        p, self._pending = self._pending, None
        if p is None:
            return
        day, layer_key = today_text(), layer_identity(self.layer)
        try:
            for kind in (ADDED, CHANGED, DELETED):
                self.store.add_work(day, layer_key, kind, p[kind])
            self.store.forget_unsaved(layer_key)
        except Exception:  # the edits are already safe; only the count is lost
            return
        self.saved.emit()

    def _discard(self, *_):
        self._pending = None
        self.store.forget_unsaved(layer_identity(self.layer))
        self.saved.emit()
