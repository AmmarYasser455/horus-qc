"""Match the district polygons in sec to loaded building layers, independently of the Check tab."""

import hashlib
import re
import unicodedata
from collections import defaultdict

from qgis.core import QgsFeatureRequest, QgsGeometry, QgsProject, QgsVectorLayer

from ..compat import GEOM_POLYGON
from .geomutils import safe_point, transformer

REFERENCE_NAMES = ("open_build", "open build", "openbuild", "overture", "reference", "مرجع")
_LABELS = {"building", "buildings", "bldg", "bldgs", "footprints", "مباني", "المباني", "مركز", "قسم",
           "district", "sec", "markaz"}
_LETTERS = str.maketrans("أإآٱى٠١٢٣٤٥٦٧٨٩", "ااااي0123456789", "ـ")


def _key(value):
    """Comparable name/code, e.g. 'مبانى_أبو_كبير.shp' and 'مركز ابو كبير'."""
    text = unicodedata.normalize("NFKC", str(value)).casefold().translate(_LETTERS)
    text = "".join(c for c in text if not unicodedata.combining(c))
    words = re.findall(r"[^\W_]+", re.sub(r"\.shp$", "", text.strip()))
    return "".join(w for w in words if w not in _LABELS)


def _aliases(feature):
    for field, value in zip(feature.fields(), feature.attributes()):
        if value is None or str(value).strip().upper() in ("", "NULL"):
            continue
        if isinstance(value, float):
            if not value.is_integer():
                continue
            value = int(value)
        key = _key(value)
        # Avoid matching arbitrary numeric fields (area, population, row number, ...).
        if key and (not key.isdecimal() or re.search(r"code|sec|district|markaz|كود|رمز", field.name(), re.I)):
            yield key


def _polygon(layer):
    return isinstance(layer, QgsVectorLayer) and layer.isValid() and layer.geometryType() == GEOM_POLYGON


def sec_layer():
    layers = [layer for layer in QgsProject.instance().mapLayers().values()
              if layer.name().strip().casefold() in ("sec", "sec.shp") and _polygon(layer)]
    return layers[0] if len(layers) == 1 else None


class Districts:
    """Index district boundaries and building layers without scanning building tables."""

    def __init__(self, sec, grid):
        self.crs = sec.crs()
        self.shapes = {}
        self.candidates = {}
        self.layers = {}  # district fid -> building layer id
        self._links = {}
        aliases = defaultdict(set)
        for f in sec.getFeatures():
            if f.hasGeometry():
                self.shapes[f.id()] = f.geometry()
                for key in _aliases(f):
                    aliases[key].add(f.id())

        matches = defaultdict(list)
        for layer in QgsProject.instance().mapLayers().values():
            name = layer.name().casefold()
            if layer in (sec, grid) or not _polygon(layer) or any(k in name for k in REFERENCE_NAMES):
                continue
            self.candidates[layer.id()] = layer
            fids = aliases.get(_key(name), set())
            if len(fids) == 1:
                matches[next(iter(fids))].append(layer.id())

        for fid, shape in self.shapes.items():
            # A changed boundary or a reloaded layer with a different ID must not inherit a stale link.
            digest = hashlib.sha256(bytes(shape.asWkb())).hexdigest()[:24]
            path = "districts/sec_%s/d_%s" % (sec.id(), digest)
            chosen, linked = QgsProject.instance().readEntry("horus_qc", path, "")
            self._links[fid] = (path, linked)
            if linked:
                if chosen in self.candidates:
                    self.layers[fid] = chosen
            elif len(matches[fid]) == 1:
                self.layers[fid] = matches[fid][0]

    def is_linked(self, fid):
        return self._links[fid][1]

    def link(self, fid, layer):
        """Explicit user choice for this project only. None restores automatic matching."""
        path = self._links[fid][0]
        if layer is None:
            QgsProject.instance().removeEntry("horus_qc", path)
        elif layer.id() in self.candidates:
            QgsProject.instance().writeEntry("horus_qc", path, layer.id())

    def buildings(self):
        return [self.candidates[lid] for lid in set(self.layers.values())]

    def district(self, cell, crs):
        """Use one point inside the grid so panning within a border grid doesn't keep switching layers."""
        try:
            point = transformer(crs, self.crs)(safe_point(cell))
        except Exception:  # an invalid coordinate must not change the active layer
            return None
        if point.isEmpty():
            return None
        matches = [fid for fid, shape in self.shapes.items()
                   if shape.boundingBox().contains(point.asPoint()) and shape.contains(point)]
        return matches[0] if len(matches) == 1 else None

    def current(self, grid, canvas):
        """The selected cells, otherwise the cell under the map centre. Never guess across districts."""
        if grid is None:
            return None
        if grid.selectedFeatureCount():
            cells = grid.getSelectedFeatures()
        else:
            try:
                tx = transformer(canvas.mapSettings().destinationCrs(), grid.crs())
                centre = tx(QgsGeometry.fromPointXY(canvas.center()))
            except Exception:
                return None
            req = QgsFeatureRequest().setFilterRect(centre.boundingBox()).setNoAttributes()
            cells = (f for f in grid.getFeatures(req) if f.hasGeometry() and f.geometry().intersects(centre))
        found = set()
        for f in cells:
            found.add(self.district(f.geometry(), grid.crs()))
            if len(found) > 1 or None in found:
                return None
        return next(iter(found), None)
