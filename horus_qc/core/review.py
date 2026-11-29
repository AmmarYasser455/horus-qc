"""Review workflow state: review queue order and daily move counter."""

import datetime
import json

from qgis.PyQt.QtCore import QSettings
from qgis.core import QgsFeatureRequest

from .geomutils import choose_metric_crs, safe_point, transformer

APPROVED = "approved"
FLAGGED = "flagged"
SHIFTED = "shifted"
NEW = "new"


def now_text():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def today_text():
    return datetime.date.today().isoformat()


def serpentine_order(layer, fids, band_m=40.0):
    """Order buildings in rows (north to south), alternating direction like mowing a lawn,
    so consecutive buildings are neighbours and the map hardly moves."""
    fids = list(fids)
    if not fids:
        return []
    req = QgsFeatureRequest().setFilterFids(fids).setNoAttributes()
    pts = {}
    for f in layer.getFeatures(req):
        if not f.hasGeometry():
            continue
        p = safe_point(f.geometry())
        if p.isNull():
            continue
        pts[f.id()] = p
    if not pts:
        return []
    metric = choose_metric_crs(layer.crs(), layer.extent())
    tx = transformer(layer.crs(), metric)
    coords = {fid: tx(p).asPoint() for fid, p in pts.items()}
    top = max(c.y() for c in coords.values())
    band_m = max(band_m, 1.0)

    def key(fid):
        c = coords[fid]
        row = int((top - c.y()) // band_m)
        return (row, c.x() if row % 2 == 0 else -c.x())

    return sorted(coords, key=key)


class DailyStats:
    """Per-day counters kept in QSettings (survives QGIS restarts)."""

    KEYS = ("approved", "flagged", "shifted", "added")

    def __init__(self, day=None):
        self.day = day or today_text()
        self.counts = {k: 0 for k in self.KEYS}
        raw = QSettings().value("horus_qc/stats/" + self.day, "")
        if raw:
            try:
                self.counts.update({k: int(v) for k, v in json.loads(raw).items() if k in self.KEYS})
            except (ValueError, TypeError):
                pass

    def bump(self, key, n=1):
        if self.day != today_text():  # midnight rollover
            self.__init__()
        self.counts[key] = self.counts.get(key, 0) + n
        QSettings().setValue("horus_qc/stats/" + self.day, json.dumps(self.counts))

    @property
    def reviewed(self):
        return self.counts["approved"] + self.counts["flagged"]
