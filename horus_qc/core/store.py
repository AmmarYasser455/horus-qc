"""Private review file: who reviewed what, saved edits and finished grids.

Lives in the QGIS user profile on this computer. Horus never adds fields to a layer
and never saves edits by itself, so a shared database is left alone. The file holds no
geometry, no coordinates and no connection details: layers are stored as a hash
of where they come from, features by their primary key.
"""

import hashlib
import os
import sqlite3

from qgis.core import QgsApplication, QgsDataSourceUri, QgsFeatureRequest, QgsProviderRegistry

DATABASE_PROVIDERS = {"postgres", "postgresraster", "mssql", "oracle", "hana", "WFS", "wfs"}

ADDED, CHANGED, DELETED = "added", "changed", "deleted"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS status (layer TEXT, feat TEXT, status TEXT, reviewer TEXT, time TEXT,
                                   PRIMARY KEY (layer, feat));
CREATE TABLE IF NOT EXISTS work (day TEXT, layer TEXT, feat TEXT, kind TEXT, PRIMARY KEY (day, layer, feat, kind));
CREATE TABLE IF NOT EXISTS grids (day TEXT, layer TEXT, cell TEXT, PRIMARY KEY (layer, cell));
"""


def default_path():
    return os.environ.get("HORUS_QC_STORE") or os.path.join(
        QgsApplication.qgisSettingsDirPath(), "horus_qc", "review.sqlite")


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
    def __init__(self, path=None):
        self.error = ""
        self.persistent = True
        self._unsaved = {}  # reviews of buildings that aren't saved in the layer yet
        path = path or default_path()
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            self.db = self._open(path)
        except (OSError, sqlite3.Error) as e:
            self.error, self.persistent = str(e), False
            self.db = self._open(":memory:")
        self.path = path

    @staticmethod
    def _open(path):
        db = sqlite3.connect(path, timeout=3, isolation_level=None)
        db.executescript(_SCHEMA)
        return db

    def close(self):
        self.db.close()

    def _rows(self, sql, args=()):
        try:
            return self.db.execute(sql, args).fetchall()
        except sqlite3.Error:  # busy or lost drive: show nothing rather than interrupt editing
            return []

    # ---------------------------------------------------------- reviews
    def statuses(self, layer_key):
        out = dict(self._rows("SELECT feat, status FROM status WHERE layer=?", (layer_key,)))
        out.update(self._unsaved.get(layer_key, {}))
        return out

    def set_status(self, layer_key, feats, status, reviewer, time):
        for feat in feats:
            if feat.startswith("new:"):
                self._unsaved.setdefault(layer_key, {})[feat] = status
            else:
                self.db.execute("INSERT OR REPLACE INTO status VALUES (?,?,?,?,?)",
                                (layer_key, feat, status, reviewer, time))

    def clear_status(self, layer_key, feats):
        for feat in feats:
            self._unsaved.get(layer_key, {}).pop(feat, None)
            self.db.execute("DELETE FROM status WHERE layer=? AND feat=?", (layer_key, feat))

    def forget_unsaved(self, layer_key):
        self._unsaved.pop(layer_key, None)

    def reviewed_on(self, day, layer_key=None):
        sql = "SELECT layer, feat, status, reviewer, time FROM status WHERE time LIKE ?"
        args = [day + "%"]
        if layer_key:
            sql += " AND layer=?"
            args.append(layer_key)
        return self._rows(sql + " ORDER BY time", args)

    # ---------------------------------------------------------- saved edits
    def add_work(self, day, layer_key, kind, feats):
        self.db.executemany("INSERT OR IGNORE INTO work VALUES (?,?,?,?)",
                            [(day, layer_key, f, kind) for f in feats])

    # ---------------------------------------------------------- grids
    def grid_done(self, layer_key, cell):
        return bool(self._rows("SELECT 1 FROM grids WHERE layer=? AND cell=?", (layer_key, cell)))

    def set_grid_done(self, day, layer_key, cell, done=True):
        self.db.execute("DELETE FROM grids WHERE layer=? AND cell=?", (layer_key, cell))
        if done:
            self.db.execute("INSERT INTO grids VALUES (?,?,?)", (day, layer_key, cell))

    # ---------------------------------------------------------- today
    def today(self, day):
        """Counts of *different* buildings, so doing the same one twice counts once."""
        reviewed = {(r[0], r[1]): r[2] for r in self.reviewed_on(day)}
        for layer_key, d in self._unsaved.items():
            reviewed.update({(layer_key, f): s for f, s in d.items()})
        kinds = {ADDED: set(), CHANGED: set(), DELETED: set()}
        for layer_key, feat, kind in self._rows("SELECT layer, feat, kind FROM work WHERE day=?", (day,)):
            kinds[kind].add((layer_key, feat))
        kinds[CHANGED] -= kinds[ADDED] | kinds[DELETED]
        edited = kinds[ADDED] | kinds[CHANGED] | kinds[DELETED]
        values = list(reviewed.values())
        return {
            "approved": values.count("approved"), "flagged": values.count("flagged"), "reviewed": len(values),
            "added": len(kinds[ADDED]), "changed": len(kinds[CHANGED]), "deleted": len(kinds[DELETED]),
            "edited": len(edited), "worked": len(edited | set(reviewed)),
            "grids": len(self._rows("SELECT cell FROM grids WHERE day=?", (day,))),
        }
