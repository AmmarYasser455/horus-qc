"""User-tunable thresholds, persisted in QSettings under ``horus_qc/``."""

import datetime
import getpass
import json
from dataclasses import dataclass, field, fields

from qgis.PyQt.QtCore import QSettings

from .catalog import CHECKS, DEFAULT_ENABLED

PREFIX = "horus_qc/"
TARGETS = [("buildings", "edited buildings"), ("all", "edited buildings and roads")]
# saved by Horus 1.x for the Review mode and shape checks removed in 2.0, and the base hint removed in 2.3
OBSOLETE = ("min_area_m2", "max_area_m2", "square_min_dev_deg", "square_max_dev_deg", "spike_angle_deg",
            "road_setback_m", "min_road_length_m", "nudge_m", "nudge_big_m", "auto_zoom", "zoom_scale",
            "serpentine_band_m", "block_gap_m", "block_ratio", "ref_tolerance_m", "reviewer", "base_ladder")


COUNT_SINCE = PREFIX + "count_since"
SETTINGS_META = "settings"
COUNT_SINCE_META = "count_since"
LOG_FILE = PREFIX + "log_file"  # your log in a folder you chose; blank: in the QGIS profile
SHOW_MARKS = PREFIX + "show_marks"
TIME_FORMAT = "%Y-%m-%d %H:%M:%S"


def count_since(store=None):
    """When the running edit count started ('YYYY-MM-DD HH:MM:SS').

    It only moves when you press *Start new count*, never at midnight. The first time
    (or after an update from 2.0, which counted per day) it starts at today's midnight,
    so what you saved today keeps counting. A log file in a folder you chose carries its
    own start, so the count goes on on another computer.
    """
    s = QSettings()
    if store is not None:
        raw = str(store.meta(COUNT_SINCE_META) or "")
        if _valid_time(raw):
            s.setValue(COUNT_SINCE, raw)
            return raw
    raw = str(s.value(COUNT_SINCE, "") or "")
    if _valid_time(raw):
        if store is not None:
            store.set_meta(COUNT_SINCE_META, raw)
        return raw
    return start_new_count(datetime.datetime.combine(datetime.date.today(), datetime.time()), store)


def _valid_time(text):
    try:
        datetime.datetime.strptime(text, TIME_FORMAT)
        return True
    except ValueError:
        return False


def start_new_count(when=None, store=None):
    """Start counting from 0 at ``when`` (default: now). Returns the saved start."""
    text = (when or datetime.datetime.now()).strftime(TIME_FORMAT)
    QSettings().setValue(COUNT_SINCE, text)
    if store is not None:
        store.set_meta(COUNT_SINCE_META, text)
    return text


def marks_shown():
    return str(QSettings().value(SHOW_MARKS, "true")).lower() in ("1", "true", "yes")


def set_marks_shown(on):
    QSettings().setValue(SHOW_MARKS, bool(on))


EARTH_LAYERS = PREFIX + "earth_layers"
EARTH_HISTORY = PREFIX + "earth_history"


def earth_layers():
    """What Horus sends to Google Earth besides the camera: buildings, roads, grid, problems (all by default)."""
    raw = QSettings().value(EARTH_LAYERS, None)
    if raw is None:
        return {"buildings", "roads", "grid", "problems"}
    items = raw if isinstance(raw, (list, tuple)) else str(raw).split(",")
    return {k for k in items if k in ("buildings", "roads", "grid", "problems")}


def set_earth_layers(kinds):
    QSettings().setValue(EARTH_LAYERS, ",".join(sorted(kinds)))


EARTH_SPEED = PREFIX + "earth_speed"


def earth_speed():
    """'normal', or 'light' for slow computers."""
    return "light" if str(QSettings().value(EARTH_SPEED, "normal")) == "light" else "normal"


def set_earth_speed(speed):
    QSettings().setValue(EARTH_SPEED, "light" if speed == "light" else "normal")


def earth_history():
    """'' (Google Earth decides), 'newest', or a date 'YYYY-MM-DD'."""
    return str(QSettings().value(EARTH_HISTORY, "") or "")


def set_earth_history(value):
    QSettings().setValue(EARTH_HISTORY, value or "")


def network_forbidden():
    """True when the organisation set HORUS_QC_NO_NETWORK=1: Horus then never downloads anything."""
    import os

    return os.environ.get("HORUS_QC_NO_NETWORK", "").strip().lower() in ("1", "true", "yes")


def reference_allowed(settings):
    return bool(getattr(settings, "reference_allowed", True)) and not network_forbidden()


def _default_editor():
    try:
        return getpass.getuser()
    except Exception:
        return "editor"


@dataclass
class QcSettings:
    # building overlaps
    min_overlap_m2: float = 0.05
    duplicate_ratio: float = 0.95
    contained_ratio: float = 0.95
    partial_ratio: float = 0.15
    gap_tolerance_m: float = 0.5
    # building vs road / grid
    road_buffer_m: float = 1.0
    road_min_overlap_m2: float = 0.5
    road_access_m: float = 6.0  # "No road reaches this building" beyond this distance
    # reference buildings (Google + Microsoft footprints)
    reference_allowed: bool = True  # an organisation can switch the only download off
    reference_country: str = "EGY"
    reference_min_confidence: float = 0.7
    grid_edge_m: float = 5.0
    # roads
    connect_tolerance_m: float = 0.05
    undershoot_m: float = 3.0
    overshoot_m: float = 3.0
    road_overlap_min_m: float = 1.0
    isolated_max_length_m: float = 300.0
    # edit log and daily target
    editor: str = field(default_factory=_default_editor)
    daily_target: int = 600  # used when no grid with a date is listed
    target_from_grids: bool = True  # the target is the buildings of your grids, added up
    target_counts: str = "buildings"  # buildings | all
    grid_target: int = 0
    # your grids: blank field names are detected from the grid layer
    grid_id_field: str = ""
    grid_date_field: str = ""
    grid_count_field: str = ""
    grid_hours: float = 24.0
    # problems appear in the list while you edit
    live_check: bool = False
    enabled_checks: set = field(default_factory=lambda: set(DEFAULT_ENABLED))

    @classmethod
    def load(cls):
        s = QSettings()
        obj = cls()
        for f in fields(cls):
            key = PREFIX + f.name
            if not s.contains(key):
                continue
            raw = s.value(key)
            try:
                if f.name == "enabled_checks":
                    items = raw if isinstance(raw, (list, tuple)) else str(raw).split(",")
                    obj.enabled_checks = {k for k in items if k in CHECKS}
                elif f.type in (bool, "bool"):
                    obj.__setattr__(f.name, str(raw).lower() in ("1", "true", "yes"))
                elif f.type in (int, "int"):
                    obj.__setattr__(f.name, int(float(raw)))
                elif f.type in (float, "float"):
                    obj.__setattr__(f.name, float(raw))
                else:
                    obj.__setattr__(f.name, str(raw))
            except (TypeError, ValueError):
                pass
        # checks added since the settings were saved start in their default state
        known = s.value(PREFIX + "known_checks", None)
        known = set(str(known).split(",")) if known else set(CHECKS)
        obj.enabled_checks |= {k for k in DEFAULT_ENABLED if k not in known}
        obj._upgrade_from_1x(s)
        return obj

    def _upgrade_from_1x(self, s):
        """Carry over what still applies from Horus 1.x and forget the rest."""
        if not s.contains(PREFIX + "editor") and s.contains(PREFIX + "reviewer"):
            self.editor = str(s.value(PREFIX + "reviewer")) or self.editor
        if self.target_counts not in dict(TARGETS):
            self.target_counts = "buildings"  # 1.x counted reviewed or edited buildings
        for name in OBSOLETE:
            s.remove(PREFIX + name)
        s.remove(PREFIX + "stats")  # 1.x review counters per day

    def save(self):
        s = QSettings()
        for name, val in self.as_dict().items():
            s.setValue(PREFIX + name, val)
        s.setValue(PREFIX + "known_checks", ",".join(sorted(CHECKS)))
        if self.store is not None:  # your settings travel with your log file
            self.store.set_meta(SETTINGS_META, json.dumps(self.as_dict(), sort_keys=True))
            self.store.set_meta("known_checks", ",".join(sorted(CHECKS)))

    store = None  # the edit log carrying these settings to another computer (set by the panel)

    def as_dict(self):
        out = {}
        for f in fields(self):
            val = getattr(self, f.name)
            out[f.name] = ",".join(sorted(val)) if f.name == "enabled_checks" else val
        return out

    @staticmethod
    def adopt_from(store):
        """Copy the settings saved in a log file (from another computer) into this computer's settings."""
        raw = store.meta(SETTINGS_META) if store is not None else ""
        try:
            saved = json.loads(raw) if raw else {}
        except ValueError:
            return False
        if not isinstance(saved, dict) or not saved:
            return False
        s = QSettings()
        names = {f.name for f in fields(QcSettings)}
        for name, val in saved.items():
            if name in names:
                s.setValue(PREFIX + name, val)
        known = store.meta("known_checks")
        if known:
            s.setValue(PREFIX + "known_checks", known)
        return True


# (attribute, label, min, max, step, decimals, group) for the Settings tab
SETTING_SPECS = [
    ("min_overlap_m2", "Ignore overlaps smaller than (m²)", 0.0, 10.0, 0.05, 2, "Building overlaps"),
    ("duplicate_ratio", "Duplicate if overlap ≥ (share of larger)", 0.5, 1.0, 0.01, 2, "Building overlaps"),
    ("contained_ratio", "Inside another if overlap ≥ (share of smaller)", 0.5, 1.0, 0.01, 2, "Building overlaps"),
    ("partial_ratio", "Real overlap if ≥ (share of smaller), else shared wall", 0.01, 0.9, 0.01, 2, "Building overlaps"),
    ("gap_tolerance_m", "Hairline gap tolerance (m)", 0.0, 5.0, 0.05, 2, "Building overlaps"),
    ("road_buffer_m", "Road half-width buffer (m)", 0.0, 30.0, 0.25, 2, "Buildings vs roads & grids"),
    ("road_min_overlap_m2", "Min building-on-road area (m²)", 0.0, 50.0, 0.1, 2, "Buildings vs roads & grids"),
    ("road_access_m", "No road reaches a building in a block farther than (m)", 1.0, 15.0, 0.5, 1,
     "Buildings vs roads & grids"),
    ("grid_edge_m", "Ignore road ends within (m) of grid edge", 0.0, 100.0, 1.0, 1, "Buildings vs roads & grids"),
    ("connect_tolerance_m", "Roads connected if closer than (m)", 0.0, 2.0, 0.01, 2, "Roads"),
    ("undershoot_m", "Undershoot search distance (m)", 0.0, 50.0, 0.5, 1, "Roads"),
    ("overshoot_m", "Overshoot max tail length (m)", 0.0, 50.0, 0.5, 1, "Roads"),
    ("road_overlap_min_m", "Flag shared road length ≥ (m)", 0.0, 50.0, 0.5, 1, "Roads"),
    ("isolated_max_length_m", "Isolated network piece if total ≤ (m)", 0.0, 1e5, 50.0, 0, "Roads"),
]
