"""Why didn't my layer save? Horus explains a save that QGIS or the database refused.

QGIS can refuse to save a layer and only say "Could not commit changes": its own geometry
checks found overlaps, or the database refused a new, changed or deleted building (a rule
of the table, a lock, another editor, a lost connection). A moment after a refused save
Horus checks the unsaved buildings for what usually blocks a save (overlaps, duplicates,
buildings across the grid edge, broken outlines) and puts QGIS's own reason in plain words.

Horus only explains: it never saves, discards or changes your edits.
"""

import copy
import datetime

from qgis.PyQt.QtCore import QObject, QTimer, pyqtSignal

from ..core.jobs import live_check

WAIT_MS = 2500  # QGIS may check the geometries first and save a moment later by itself
NUDGE_MINUTES = 15  # unsaved edits this old get a reminder on the panel
# what usually blocks a save of buildings, checked whatever you switched on in Settings
SAVE_CHECKS = frozenset({"b_null", "b_invalid", "b_self_intersection", "b_duplicate", "b_contained", "b_overlap",
                         "b_shared_wall", "b_crosses_grid", "b_outside_grid"})

# (words in QGIS's message, what it means, what to do)
REASONS = (
    (("server closed", "connection", "timeout", "timed out", "could not connect", "no connection"),
     "The connection to the database was lost while your edits waited unsaved.",
     "Copy your new buildings (Edit › Copy Features) to be safe, close editing without saving, open the layer "
     "again and paste them. Save more often."),
    (("lock", "busy", "deadlock"),
     "Another person or program was saving the same table at that moment.",
     "Wait a few seconds and save again."),
    (("permission denied", "not allowed", "read-only", "readonly", "insufficient privilege"),
     "You aren't allowed to change this table.",
     "Ask your team leader for edit rights, or check you opened the right layer."),
    (("duplicate key", "unique"),
     "A building with the same ID is already in the table.",
     "Give the new building its own ID, or delete the extra copy."),
    (("not null", "null value", "notnull"),
     "A field that must be filled is empty on a new or changed building.",
     "Open the attribute table, fill the empty required field and save again."),
    (("violates", "constraint", "check constraint", "foreign key", "trigger"),
     "A rule of the table refused the edit (for example no overlap, or the building must stay inside its grid).",
     "Look at the problems Horus lists below, fix them and save again."),
    (("does not exist", "0 rows", "conflict", "modified by", "changed by another", "has been deleted"),
     "Someone else changed or deleted these buildings since you opened the layer.",
     "Reload the layer after saving what you can, and check the buildings again."),
    (("not added",), "New buildings were refused by the table.", ""),
    (("not removed", "not deleted"), "Deleted buildings could not be removed from the table.", ""),
    (("geometr",), "Changed outlines were refused by the table.", ""),
    (("attribute",), "Changed attribute values were refused by the table.", ""),
)


def plain_reasons(errors):
    """[(what it means, what to do)] for QGIS's commit errors, most specific first, without repeats."""
    text = " ".join(str(e) for e in errors).lower()
    out = []
    for words, meaning, todo in REASONS:
        if any(w in text for w in words) and meaning not in [m for m, _t in out]:
            out.append((meaning, todo))
    return out


def unsaved_buildings(layer):
    """Feature ids of the new and reshaped buildings in the edit buffer (deleted ones are gone)."""
    buf = layer.editBuffer() if layer is not None else None
    if buf is None:
        return set()
    deleted = set(buf.deletedFeatureIds())
    return (set(buf.addedFeatures()) | set(buf.changedGeometries())) - deleted


def unsaved_count(layer):
    buf = layer.editBuffer() if layer is not None else None
    if buf is None:
        return 0
    return len(set(buf.addedFeatures()) | set(buf.changedGeometries()) | set(buf.changedAttributeValues())
               | set(buf.deletedFeatureIds()))


class SaveWatch(QObject):
    """Emits ``refused(layer, problems, reasons, qgis_errors)`` when saving the buildings or roads layer fails."""

    refused = pyqtSignal(object, list, list, list)

    def __init__(self, settings_getter, ignored_getter, area_getter, wait_ms=WAIT_MS):
        super().__init__()
        self.settings = settings_getter
        self.ignored = ignored_getter
        self.area = area_getter
        self.buildings = self.roads = self.grid = None
        self._wiring = []
        self._pending = {}  # layer id -> QTimer waiting to see if the save went through
        self._first_edit = {}  # layer id -> when the oldest unsaved edit was made
        self.wait_ms = wait_ms

    def watch(self, buildings, roads, grid):
        self.stop()
        self.buildings, self.roads, self.grid = buildings, roads, grid
        for layer in (buildings, roads):
            if layer is None:
                continue
            wiring = ((layer.beforeCommitChanges, lambda *_a, lyr=layer: self._saving(lyr)),
                      (layer.afterCommitChanges, lambda lyr=layer: self._saved(lyr)),
                      (layer.afterRollBack, lambda lyr=layer: self._saved(lyr)),
                      (layer.layerModified, lambda lyr=layer: self._modified(lyr)))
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
        for t in self._pending.values():
            t.stop()
        self._pending, self._first_edit = {}, {}

    # ------------------------------------------------------------------ unsaved for a while
    def _modified(self, layer):
        if layer.isModified():
            self._first_edit.setdefault(layer.id(), datetime.datetime.now())
        else:
            self._first_edit.pop(layer.id(), None)

    def unsaved_minutes(self, layer, now=None):
        """Minutes since the oldest unsaved edit of ``layer`` (0 when everything is saved)."""
        if layer is None or not layer.isModified():
            return 0
        start = self._first_edit.get(layer.id())
        if start is None:
            return 0
        return int(((now or datetime.datetime.now()) - start).total_seconds() // 60)

    # ------------------------------------------------------------------ saving
    def _saving(self, layer):
        timer = self._pending.get(layer.id())
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(lambda lyr=layer: self._check(lyr))
            self._pending[layer.id()] = timer
        timer.start(self.wait_ms)

    def _saved(self, layer):
        timer = self._pending.pop(layer.id(), None)
        if timer is not None:
            timer.stop()
        self._first_edit.pop(layer.id(), None)

    def _check(self, layer):
        self._pending.pop(layer.id(), None)
        try:
            if not layer.isEditable() or not layer.isModified():
                return  # it was saved (or the edits were thrown away)
        except RuntimeError:  # the layer was removed meanwhile
            return
        qgis_errors = [str(e) for e in layer.commitErrors() if "SUCCESS" not in str(e).upper()]
        problems = []
        if layer is self.buildings:
            try:
                problems = self.explain(layer)
            except Exception:  # explaining must never get in the way: QGIS's own reason is still shown
                problems = []
        self.refused.emit(layer, problems, plain_reasons(qgis_errors), qgis_errors)

    def explain(self, layer=None):
        """Problems in the unsaved buildings that usually block a save."""
        layer = layer or self.buildings
        fids = unsaved_buildings(layer)
        if not fids:
            return []
        settings = copy.copy(self.settings())
        settings.enabled_checks = set(SAVE_CHECKS)
        return live_check(settings, layer, None, self.grid, fids, set(), self.ignored(), self.area())
