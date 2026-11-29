"""Grow a block of similar neighbouring buildings, so one key can move them together."""

from qgis.core import QgsFeatureRequest, QgsGeometry, QgsRectangle

from .geomutils import choose_metric_crs, expand, metres_to_units, transformer

MAX_BLOCK = 200
FLOOR_FIELDS = ("floors", "floor", "floors_no", "no_floors", "num_floors", "levels", "building:levels", "storeys",
                "stories", "height", "الادوار", "الأدوار", "عدد_الادوار", "عدد_الأدوار")


def floor_field(layer):
    names = {n.lower(): layer.fields().indexOf(n) for n in layer.fields().names()}
    return next((names[n] for n in FLOOR_FIELDS if n in names), -1)


def _value(feature, idx):
    v = feature.attribute(idx) if idx >= 0 else None
    return None if v is None or str(v) in ("", "NULL") else str(v)


def grow_block(layer, seed, block, allowed, gap_m=15.0, ratio=2.0):
    """One step outwards from ``block``: neighbours within ``gap_m`` whose footprint is within
    ``ratio`` times the seed's and, if the layer has a floors field, with the same floors."""
    block = set(block) | {seed}
    own = {f.id(): f for f in layer.getFeatures(QgsFeatureRequest().setFilterFids(list(block))) if f.hasGeometry()}
    if seed not in own:
        return set()
    rect = QgsRectangle()
    rect.setMinimal()
    for f in own.values():
        rect.combineExtentWith(f.geometry().boundingBox())
    metric = choose_metric_crs(layer.crs(), rect)
    tx = transformer(layer.crs(), metric)
    idx = floor_field(layer)
    floors = _value(own[seed], idx)
    size = tx(own[seed].geometry()).area() or 1e-9
    shapes = QgsGeometry.collectGeometry([tx(f.geometry()) for f in own.values()])
    margin = metres_to_units(gap_m, layer.crs()) * (1.3 if layer.crs().isGeographic() else 1.0)
    near = []
    for f in layer.getFeatures(QgsFeatureRequest().setFilterRect(expand(rect, margin))):
        if f.id() in block or f.id() not in allowed or not f.hasGeometry():
            continue
        if floors is not None and _value(f, idx) != floors:
            continue
        g = tx(f.geometry())
        area = g.area() or 1e-9
        if not 1.0 / ratio <= area / size <= ratio:
            continue
        d = g.distance(shapes)
        if 0 <= d <= gap_m:
            near.append((d, f.id()))
    for _d, fid in sorted(near)[: max(0, MAX_BLOCK - len(block))]:
        block.add(fid)
    return block
