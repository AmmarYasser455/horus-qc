"""Private edit log: saved edits to buildings and roads, and finished grids.

Lives in the QGIS user profile on this computer, or in a folder you choose (a USB stick
or a shared drive) so your count follows you to another computer. Counts run from the moment you last
pressed *Start new count* (a time, not a day), so night work isn't cut at midnight. Horus never adds fields to a layer
and never saves edits by itself, so a shared database is left alone. The file holds no
geometry, no coordinates and no connection details: layers are stored as a hash
of where they come from, features by their primary key and grid cells by their label.
"""

import hashlib
import os
import re
import sqlite3

from qgis.core import QgsApplication, QgsDataSourceUri, QgsFeatureRequest, QgsProviderRegistry

DATABASE_PROVIDERS = {"postgres", "postgresraster", "mssql", "oracle", "hana", "WFS", "wfs"}

ADDED, CHANGED, DELETED = "added", "changed", "deleted"
ACTIONS = (ADDED, CHANGED, DELETED)
BUILDING, ROAD = "building", "road"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS edits (time TEXT, day TEXT, editor TEXT, layer TEXT, kind TEXT, layer_name TEXT,
                                  feat TEXT, action TEXT, grid TEXT);
CREATE INDEX IF NOT EXISTS edits_day ON edits (day);
CREATE INDEX IF NOT EXISTS edits_time ON edits (time);
CREATE TABLE IF NOT EXISTS grids (day TEXT, layer TEXT, cell TEXT, PRIMARY KEY (layer, cell));
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""
# grids.day holds when a grid was marked done ('YYYY-MM-DD HH:MM:SS'); up to 2.0 it held the date only
_GRID_TIMES = "UPDATE grids SET day = day || ' 00:00:00' WHERE length(day) = 10;"
# Horus 1.x kept saved buildings per day in "work"; they become log rows once.
_UPGRADE = """
INSERT INTO edits (time, day, editor, layer, kind, layer_name, feat, action, grid)
SELECT day || ' 00:00:00', day, '', layer, 'building', '', feat, kind, '' FROM work;
DROP TABLE work;
"""


def default_path():
    return os.environ.get("HORUS_QC_STORE") or os.path.join(
        QgsApplication.qgisSettingsDirPath(), "horus_qc", "review.sqlite")  # 1.x name: the log carries over


def log_file_in(folder, editor):
    """Your log file in a chosen folder: one file per editor, so a team can share one folder."""
    safe = re.sub(r"[^\w.-]+", "_", (editor or "editor").strip(), flags=re.UNICODE).strip("._") or "editor"
    return os.path.join(folder, "horus_log_%s.sqlite" % safe)


def layer_identity(layer):
    """Stable across sessions, filters and logins; contains no host, path or password."""
    kind = layer.providerType()
    if kind == "memory":
        parts = [kind, layer.id()]
    elif kind in DATABASE_PROVIDERS:
        u = QgsDataSourceUri(layer.source())
        parts = [kind, u.service() or u.host(), u.port(), u.database(), u.schema(), u.table(), u.geometryColumn()]
    else:
        d = QgsProviderRegistry.instance().decodeUri(kind, layer.source())
        path = d.get("path") or layer.source().split("|")[0]
        parts = [kind, os.path.normcase(os.path.normpath(str(path))), str(d.get("layerName") or "")]
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()[:24]


def key_of(feature, pk):
    """Primary key text: unlike a feature id it survives restarts on any database table."""
    if feature.id() < 0:
        return "new:%d" % feature.id()  # not saved yet
    if pk:
        return "pk:" + "\x1f".join(str(feature.attribute(i)) for i in pk)
    return "fid:%d" % feature.id()


def keys_for(source, pk, fids):
    """fid -> key in one request. ``source`` is a layer or a data provider."""
    fids = list(fids)
    if not fids:
        return {}
    req = QgsFeatureRequest().setFilterFids(fids).setSubsetOfAttributes(list(pk))
    req.setFlags(_no_geometry())
    return {f.id(): key_of(f, pk) for f in source.getFeatures(req)}


def _no_geometry():
    from qgis.core import Qgis

    try:
        return Qgis.FeatureRequestFlag.NoGeometry
    except AttributeError:
        return QgsFeatureRequest.NoGeometry


class LocalStore:
    def __init__(self, path=None, strict=False):
        """``strict``: raise when the file can't be opened instead of keeping the log in memory."""
        self.error = ""
        self.persistent = True
        path = path or default_path()
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            self.db = self._open(path)
        except (OSError, sqlite3.Error) as e:
            if strict:
                raise
            self.error, self.persistent = str(e), False
            self.db = self._open(":memory:")
        self.path = path

    @staticmethod
    def _open(path):
        db = sqlite3.connect(path, timeout=3, isolation_level=None)
        db.executescript(_SCHEMA)
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='work'").fetchone():
            db.executescript("BEGIN;" + _UPGRADE + "COMMIT;")
        db.execute(_GRID_TIMES)
        return db

    def close(self):
        self.db.close()

    # ---------------------------------------------------------- carried with the log
    def meta(self, key, default=""):
        rows = self._rows("SELECT value FROM meta WHERE key=?", (key,))
        return rows[0][0] if rows and rows[0][0] is not None else default

    def set_meta(self, key, value):
        try:
            self.db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, value))
        except sqlite3.Error:  # a lost drive must not interrupt editing
            pass

    def merge_from(self, path):
        """Add the edits and finished grids of the log at ``path`` that this one doesn't have yet.

        Safe to repeat: a row already here is never added twice. Returns the number of edits added.
        """
        if not path or not os.path.exists(path) or os.path.abspath(path) == os.path.abspath(self.path):
            return 0
        before = self.db.execute("SELECT COUNT(*) FROM edits").fetchone()[0]
        self.db.execute("ATTACH DATABASE ? AS other", (path,))
        try:
            self.db.execute("BEGIN")
            self.db.execute(
                "INSERT INTO edits SELECT o.* FROM other.edits o WHERE NOT EXISTS (SELECT 1 FROM edits e "
                "WHERE e.time=o.time AND e.layer=o.layer AND e.feat=o.feat AND e.action=o.action AND e.kind=o.kind)")
            self.db.execute("INSERT OR IGNORE INTO grids SELECT * FROM other.grids")
            self.db.execute("COMMIT")
        except sqlite3.Error:
            self.db.execute("ROLLBACK")
            raise
        finally:
            self.db.execute("DETACH DATABASE other")
        return self.db.execute("SELECT COUNT(*) FROM edits").fetchone()[0] - before

    def _rows(self, sql, args=()):
        try:
            return self.db.execute(sql, args).fetchall()
        except sqlite3.Error:  # busy or lost drive: show nothing rather than interrupt editing
            return []

    # ---------------------------------------------------------- saved edits
    def log_edits(self, rows):
        """rows: (time, editor, layer key, building|road, layer name, feature key, action, grid label)."""
        self.db.executemany("INSERT INTO edits VALUES (?,?,?,?,?,?,?,?,?)",
                            [(t, t[:10], who, layer, kind, name, feat, action, grid)
                             for t, who, layer, kind, name, feat, action, grid in rows])

    def edits_since(self, since, with_layer=False):
        """The log since ``since`` ('YYYY-MM-DD HH:MM:SS'), newest first:
        (time, editor, kind, layer name, feature key, action, grid), optionally followed by the layer key."""
        rows = self._rows("SELECT time, editor, kind, layer_name, feat, action, grid, layer FROM edits "
                          "WHERE time>=? ORDER BY time DESC, rowid DESC", (since,))
        return rows if with_layer else [row[:-1] for row in rows]

    # ---------------------------------------------------------- grids
    def finished_grids(self, layer_key):
        """Feature key -> time marked done for one grid layer."""
        return dict(self._rows("SELECT cell, day FROM grids WHERE layer=?", (layer_key,)))

    def grid_done(self, layer_key, cell):
        return bool(self._rows("SELECT 1 FROM grids WHERE layer=? AND cell=?", (layer_key, cell)))

    def set_grid_done(self, when, layer_key, cell, done=True):
        """``when``: 'YYYY-MM-DD HH:MM:SS', so it counts in the count running at that moment."""
        self.db.execute("DELETE FROM grids WHERE layer=? AND cell=?", (layer_key, cell))
        if done:
            self.db.execute("INSERT INTO grids VALUES (?,?,?)", (when, layer_key, cell))

    # ---------------------------------------------------------- the running count
    def counts(self, since):
        """Counts since ``since`` ('YYYY-MM-DD HH:MM:SS') of *different* features, so editing the
        same one twice counts once.

        A feature added and changed the same day is one new feature; one deleted is
        counted as deleted, whatever was done to it before.
        """
        acts = {(k, a): set() for k in (BUILDING, ROAD) for a in ACTIONS}
        for layer, kind, feat, action in self._rows(
                "SELECT layer, kind, feat, action FROM edits WHERE time>=?", (since,)):
            if (kind, action) in acts:
                acts[(kind, action)].add((layer, feat))
        out = {"grids": len(self._rows("SELECT cell FROM grids WHERE day>=?", (since,)))}
        for kind in (BUILDING, ROAD):
            deleted = acts[(kind, DELETED)]
            added = acts[(kind, ADDED)] - deleted
            changed = acts[(kind, CHANGED)] - added - deleted
            out[kind] = {ADDED: len(added), CHANGED: len(changed), DELETED: len(deleted),
                         "edited": len(added | changed | deleted)}
        return out

    def edited_in_grid(self, grid, since=""):
        """Different buildings edited in grid cell ``grid`` since ``since`` ('YYYY-MM-DD HH:MM:SS', '' = ever)."""
        rows = self._rows("SELECT COUNT(DISTINCT layer || '|' || feat) FROM edits WHERE kind=? AND grid=? AND time>=?",
                          (BUILDING, grid, since))
        return rows[0][0] if rows else 0

    def by_grid(self, since):
        """{grid label: {building: n, road: n}} of different features edited since ``since``."""
        seen = {}
        for kind, layer, feat, grid in self._rows(
                "SELECT DISTINCT kind, layer, feat, grid FROM edits WHERE time>=?", (since,)):
            seen.setdefault(grid or "", {BUILDING: set(), ROAD: set()}).setdefault(kind, set()).add((layer, feat))
        return {g: {k: len(v) for k, v in kinds.items()} for g, kinds in seen.items()}
