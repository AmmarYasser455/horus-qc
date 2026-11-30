"""Geometry helpers shared by the checks and the live checker."""

from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsGeometry,
    QgsPointXY,
    QgsProject,
    QgsRectangle,
)

from ..compat import GEOM_LINE, GEOM_POINT, GEOM_POLYGON, METERS

WGS84 = QgsCoordinateReferenceSystem("EPSG:4326")


# ---------------------------------------------------------------- CRS helpers
def is_metric(crs):
    return crs.isValid() and not crs.isGeographic() and crs.mapUnits() == METERS


def utm_for_lonlat(lon, lat):
    if lat > 84:
        return QgsCoordinateReferenceSystem("EPSG:32661")
    if lat < -80:
        return QgsCoordinateReferenceSystem("EPSG:32761")
    zone = max(1, min(60, int((lon + 180) // 6) + 1))
    epsg = (32600 if lat >= 0 else 32700) + zone
    return QgsCoordinateReferenceSystem("EPSG:%d" % epsg)


def choose_metric_crs(crs, extent, context=None):
    """Return a CRS in metres for measuring around ``extent`` (given in ``crs``).

    Projected metre CRSs are used as-is; otherwise the matching UTM zone.
    """
    if is_metric(crs):
        return crs
    context = context or QgsProject.instance().transformContext()
    center = extent.center() if not extent.isNull() else QgsPointXY(0, 0)
    try:
        ct = QgsCoordinateTransform(crs, WGS84, context)
        ll = ct.transform(center)
    except Exception:
        ll = center
    return utm_for_lonlat(ll.x(), ll.y())


def transformer(src, dst, context=None):
    """Callable that returns a transformed *copy* of a geometry (identity if same CRS)."""
    if src == dst:
        return lambda g: QgsGeometry(g)
    ct = QgsCoordinateTransform(src, dst, context or QgsProject.instance().transformContext())

    def _tx(g):
        out = QgsGeometry(g)
        if not out.isNull():
            out.transform(ct)
        return out

    return _tx


def metres_to_units(metres, crs):
    """Rough conversion of a distance in metres to map units of ``crs``."""
    if crs.isGeographic():
        return metres / 111320.0
    return metres


def expand(rect, d):
    r = QgsRectangle(rect)
    r.grow(d)
    return r


# ---------------------------------------------------------------- parts
def polygon_parts(geom):
    """List of single-polygon QgsGeometry parts (non-polygon parts dropped)."""
    if geom is None or geom.isNull() or geom.isEmpty():
        return []
    out = []
    for part in geom.asGeometryCollection():
        if part.type() == GEOM_POLYGON:
            out.extend(part.asGeometryCollection() if part.isMultipart() else [part])
    return out


def line_parts(geom):
    if geom is None or geom.isNull() or geom.isEmpty():
        return []
    out = []
    for part in geom.asGeometryCollection():
        if part.type() == GEOM_LINE:
            out.extend(part.asGeometryCollection() if part.isMultipart() else [part])
    return out


def point_parts(geom):
    if geom is None or geom.isNull() or geom.isEmpty():
        return []
    return [p for p in geom.asGeometryCollection() if p.type() == GEOM_POINT]


def polygonal_area(geom):
    return sum(p.area() for p in polygon_parts(geom))


def polygonal(geom):
    """Collapse a geometry to its polygon parts (multipolygon or empty)."""
    parts = polygon_parts(geom)
    if not parts:
        return QgsGeometry()
    if len(parts) == 1:
        return parts[0]
    return QgsGeometry.collectGeometry(parts)


def part_count(geom):
    if geom is None or geom.isNull():
        return 0
    if not geom.isMultipart():
        return 1
    return geom.constGet().numGeometries()


def safe_point(geom):
    """A representative point that never throws on invalid geometry."""
    if geom is None or geom.isNull() or geom.isEmpty():
        return QgsGeometry()
    p = geom.pointOnSurface()  # null, not an exception, if the geometry is too broken
    if not p.isNull() and not p.isEmpty():
        return p
    return QgsGeometry.fromPointXY(geom.boundingBox().center())


# ---------------------------------------------------------------- lines
def segment_intersection(p1, p2, p3, p4):
    """Intersection point of segments p1p2 and p3p4, or None."""
    d = (p2.x() - p1.x()) * (p4.y() - p3.y()) - (p2.y() - p1.y()) * (p4.x() - p3.x())
    if abs(d) < 1e-15:
        return None
    t = ((p3.x() - p1.x()) * (p4.y() - p3.y()) - (p3.y() - p1.y()) * (p4.x() - p3.x())) / d
    u = ((p3.x() - p1.x()) * (p2.y() - p1.y()) - (p3.y() - p1.y()) * (p2.x() - p1.x())) / d
    if 0.0 <= t <= 1.0 and 0.0 <= u <= 1.0:
        return QgsPointXY(p1.x() + t * (p2.x() - p1.x()), p1.y() + t * (p2.y() - p1.y()))
    return None


def self_crossing_point(line_geom, max_segments=4000):
    """First point where a (multi)line crosses itself, or None."""
    segs = []
    for pi, part in enumerate(line_parts(line_geom)):
        pts = part.asPolyline()
        for i in range(len(pts) - 1):
            segs.append((pi, i, pts[i], pts[i + 1]))
    if len(segs) > max_segments:
        return None
    for a in range(len(segs)):
        pa, ia, a1, a2 = segs[a]
        for b in range(a + 1, len(segs)):
            pb, ib, b1, b2 = segs[b]
            if pa == pb and abs(ia - ib) <= 1:
                continue
            ip = segment_intersection(a1, a2, b1, b2)
            if ip is not None:
                # ignore closed rings touching at their start/end
                if pa == pb and ip.compare(a1, 1e-9) and ip.compare(b2, 1e-9):
                    continue
                return ip
    return None


def endpoints(line_geom):
    """[(part_index, 'start'|'end', QgsPointXY)] for every open line part."""
    out = []
    for pi, part in enumerate(line_parts(line_geom)):
        pts = part.asPolyline()
        if len(pts) < 2:
            continue
        if pts[0].compare(pts[-1], 1e-9):
            continue  # closed loop: no ends
        out.append((pi, "start", pts[0]))
        out.append((pi, "end", pts[-1]))
    return out
