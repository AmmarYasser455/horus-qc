"""Map display: problem dots drawn on the canvas (no layer), highlight rubber bands and zoom helpers."""

from qgis.PyQt.QtCore import Qt, QTimer
from qgis.PyQt.QtGui import QColor
from qgis.core import (
    QgsCoordinateTransform,
    QgsCsException,
    QgsFeature,
    QgsGeometry,
    QgsProject,
    QgsRectangle,
    QgsVectorLayer,
)
from qgis.gui import QgsRubberBand, QgsVertexMarker

from ..compat import GEOM_LINE, GEOM_POINT, GEOM_POLYGON, rubber_icon
from ..core.catalog import CHECKS, SEVERITY_COLORS
from ..core.geomutils import metres_to_units, safe_point

# the layer Horus 2.0 and earlier added to the project; removed on sight
OLD_GROUP_NAME = "Horus QC"
OLD_LAYER_NAME = "Horus QC errors"


def _tx(src, dst):
    return QgsCoordinateTransform(src, dst, QgsProject.instance())


_CIRCLE = getattr(getattr(QgsVertexMarker, "IconType", QgsVertexMarker), "ICON_CIRCLE")


def _error_points(errors, crs):
    """[(error index, severity, point in ``crs``)] of the open problems that have a place on the map."""
    out, cache = [], {}
    for i, err in enumerate(errors):
        if err.status != "open" or err.geometry is None or err.geometry.isNull():
            continue
        src = QgsProject.instance().mapLayer(err.layer_id)
        src_crs = src.crs() if src is not None else crs
        key = src_crs.authid() or src_crs.toWkt()
        if key not in cache:
            cache[key] = _tx(src_crs, crs)
        p = safe_point(err.geometry)
        if p.isNull():
            continue
        try:
            p.transform(cache[key])
        except QgsCsException:  # outside the map projection: no mark, still in the list
            continue
        out.append((i, err.severity, p))
    return out


class ErrorMarks:
    """One dot per open problem, coloured by severity, drawn on the map canvas.

    Like Topology Checker Pro, nothing is added to the Layers panel or the project:
    the dots are canvas items that go away with the panel and can be hidden.
    """

    def __init__(self, canvas):
        self.canvas = canvas
        self.visible = True
        self._errors = []
        self._skip = set()  # error indexes no longer marked (ignored)
        self._items = []  # one vertex marker per problem
        self.count = 0
        canvas.destinationCrsChanged.connect(self.redraw)

    def rebuild(self, errors):
        self._errors, self._skip = list(errors), set()
        self.redraw()

    def remove(self, index):
        self._skip.add(index)
        self.redraw()

    def set_visible(self, on):
        self.visible = bool(on)
        for m in self._items:
            m.setVisible(self.visible)

    def redraw(self, *_):
        self._drop()
        crs = self.canvas.mapSettings().destinationCrs()
        by_sev = {}
        for i, sev, p in _error_points(self._errors, crs):
            if i not in self._skip:
                by_sev.setdefault(sev, []).append(p.asPoint())
        for sev in reversed(list(SEVERITY_COLORS)):  # the most serious drawn last, on top
            for p in by_sev.get(sev, ()):
                m = QgsVertexMarker(self.canvas)
                m.setIconType(_CIRCLE)
                m.setIconSize(11)
                m.setPenWidth(1)
                m.setColor(QColor("#ffffff"))
                m.setFillColor(QColor(SEVERITY_COLORS[sev]))
                m.setCenter(p)
                m.setVisible(self.visible)
                self._items.append(m)
        self.count = len(self._items)

    def _drop(self):
        for m in self._items:
            try:
                self.canvas.scene().removeItem(m)
            except RuntimeError:  # the canvas is already gone
                pass
        self._items = []
        self.count = 0

    def clear(self):
        self._errors, self._skip = [], set()
        self._drop()

    def cleanup(self):
        self.clear()
        try:
            self.canvas.destinationCrsChanged.disconnect(self.redraw)
        except (TypeError, RuntimeError):
            pass


def problems_layer(errors, crs):
    """A point layer of the open problems, for exporting (never added to the project)."""
    lyr = QgsVectorLayer(
        "Point?field=severity:string(10)&field=check:string(30)&field=title:string(60)"
        "&field=layer:string(80)&field=feature_id:integer&field=message:string(250)",
        "horus_qc_problems", "memory")
    lyr.setCrs(crs)
    feats = []
    for i, _sev, p in _error_points(errors, crs):
        err = errors[i]
        f = QgsFeature(lyr.fields())
        f.setGeometry(p)
        f.setAttributes([err.severity, err.check, CHECKS[err.check].title, err.layer_name, int(err.fid), err.message])
        feats.append(f)
    lyr.dataProvider().addFeatures(feats)
    return lyr


def remove_old_error_layer():
    """Horus up to 2.0 put a "Horus QC errors" layer in a "Horus QC" group: take it out of projects."""
    project = QgsProject.instance()
    old = [lyr.id() for lyr in project.mapLayersByName(OLD_LAYER_NAME) if lyr.providerType() == "memory"]
    if old:
        project.removeMapLayers(old)
    root = project.layerTreeRoot()
    group = root.findGroup(OLD_GROUP_NAME)
    if group is not None and not group.children():
        root.removeChildNode(group)
    return len(old)


class Highlighter:
    """Rubber bands for the selected error and for flashes of new problems."""

    def __init__(self, canvas):
        self.canvas = canvas
        self.error_bands = []

    # ------------------------------------------------------------- primitives
    def _band(self, geom, crs, color, width=3, fill_alpha=0, dashed=False, icon_size=18):
        if geom is None or geom.isNull() or geom.isEmpty():
            return None
        gtype = geom.type()
        if gtype not in (GEOM_POINT, GEOM_LINE, GEOM_POLYGON):
            return None
        rb = QgsRubberBand(self.canvas, gtype)
        c = QColor(color)
        rb.setStrokeColor(c)
        fill = QColor(c)
        fill.setAlpha(fill_alpha)
        rb.setFillColor(fill)
        rb.setWidth(width)
        if gtype == GEOM_POINT:
            rb.setIcon(rubber_icon("circle"))
            rb.setIconSize(icon_size)
        if dashed:
            rb.setLineStyle(Qt.PenStyle.DashLine)
        rb.setToGeometry(QgsGeometry(geom), crs)
        rb.show()
        return rb

    def _drop(self, bands):
        for rb in bands:
            try:
                rb.reset()
                self.canvas.scene().removeItem(rb)
            except RuntimeError:
                pass
        bands.clear()

    def clear(self):
        self._drop(self.error_bands)

    # ------------------------------------------------------------- errors
    def show_error(self, err):
        self._drop(self.error_bands)
        project = QgsProject.instance()
        layer = project.mapLayer(err.layer_id)
        if layer is not None:
            f = layer.getFeature(err.fid)
            if f.isValid() and f.hasGeometry():
                self.error_bands.append(self._band(f.geometry(), layer.crs(), "#ff8c00", 3))
            if err.fid2 is not None:
                other = project.mapLayer(err.other_layer_id) if err.other_layer_id else layer
                if other is not None:
                    f2 = other.getFeature(err.fid2)
                    if f2.isValid() and f2.hasGeometry():
                        self.error_bands.append(self._band(f2.geometry(), other.crs(), "#d633ff", 2, dashed=True))
            if err.geometry is not None and not err.geometry.isNull():
                self.error_bands.append(self._band(err.geometry, layer.crs(), "#ffe600", 4, fill_alpha=110))
        self.error_bands = [b for b in self.error_bands if b is not None]

    def flash(self, items, ms=4000):
        """Briefly draw (geometry, crs) pairs in red (used by the live check)."""
        bands = [self._band(g, crs, "#ff1744", 4, fill_alpha=90) for g, crs in items]
        bands = [b for b in bands if b is not None]
        if bands:
            QTimer.singleShot(ms, lambda: self._drop(bands))


# ------------------------------------------------------------------ zooming
def zoom_to(canvas, geom, crs, min_size_m=25.0):
    if geom is None or geom.isNull():
        return
    dest = canvas.mapSettings().destinationCrs()
    try:
        rect = _tx(crs, dest).transformBoundingBox(geom.boundingBox())
    except Exception:
        return
    m = metres_to_units(min_size_m, dest)
    if rect.width() < m and rect.height() < m:
        c = rect.center()
        rect = QgsRectangle(c.x() - m / 2, c.y() - m / 2, c.x() + m / 2, c.y() + m / 2)
    rect.scale(1.5)
    canvas.setExtent(rect)
    canvas.refresh()

