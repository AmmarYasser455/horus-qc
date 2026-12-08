"""Google Earth Pro follows the QGIS map, through small KML files on this computer.

Horus itself makes no network request: Google Earth reads the files. Two network links
point at them:

* the **view**: the camera, written only when the map moves and removed a moment later, so
  Google Earth can still be panned and its history slider used freely while the QGIS map
  stands still. It can also carry a history date, to show Google Earth's imagery of that day;
* your **layers**: the buildings, roads, grid cells and problems around the map view, so you
  can compare your outlines with Google Earth's imagery. Only what you switch on is written,
  and the file stays in a temporary folder on this computer.

Google Earth stops refreshing a network link for good after one failed read (a file
being scanned by the antivirus, or replaced at that very moment), until you refresh it
by hand. So the file opened in Google Earth never changes: it holds one link to
``sync.kml``, which holds the two links above. Rewriting ``sync.kml`` makes Google Earth
build fresh links, which heals a stuck one. Horus does that every half minute while the
map moves. Files that didn't change are never written again, and a light mode reads
less often for slow computers.
"""

import html
import math
import os
import sys
import tempfile
import time

from qgis.PyQt.QtCore import QObject, QTimer, QUrl, pyqtSignal
from qgis.PyQt.QtGui import QDesktopServices
from qgis.core import (
    QgsCoordinateTransform,
    QgsDistanceArea,
    QgsFeatureRequest,
    QgsGeometry,
    QgsPointXY,
    QgsProject,
    QgsWkbTypes,
)

from ..compat import GEOM_LINE, GEOM_POINT, GEOM_POLYGON
from ..core.catalog import CHECKS, SEVERITY_COLORS
from ..core.geomutils import WGS84, safe_point
from ..core.grids import cell_label


def escape(text):
    """Text made safe for KML (XML)."""
    return html.escape(str(text), quote=True)

KML_HEAD = ('<?xml version="1.0" encoding="UTF-8"?>\n<kml xmlns="http://www.opengis.net/kml/2.2" '
            'xmlns:gx="http://www.google.com/kml/ext/2.2">')
SYNC_REFRESH_S = 4  # how often Google Earth looks for fresh links (a tiny file, rarely changed)
# (camera read every, layers read every, camera kept for, layers written after, features per layer)
SPEEDS = {
    "normal": (0.3, 2.0, 2000, 1000, 1500),
    "light": (1.0, 6.0, 3500, 3000, 400),  # slow computers: Google Earth and QGIS both work less
}
LINK_KML = KML_HEAD + """<Document><name>Horus QC</name>
<NetworkLink><name>Horus QC</name><open>1</open><flyToView>0</flyToView>
<Link><href>sync.kml</href><refreshMode>onInterval</refreshMode><refreshInterval>%s</refreshInterval></Link></NetworkLink>
</Document></kml>
""" % SYNC_REFRESH_S
SYNC_KML = KML_HEAD + """<Document><name>Horus QC</name><description>%s</description>
<NetworkLink><name>Horus QC live view</name><flyToView>1</flyToView>
<Link><href>view.kml</href><refreshMode>onInterval</refreshMode><refreshInterval>%s</refreshInterval></Link></NetworkLink>
<NetworkLink><name>Horus QC: your layers</name><flyToView>0</flyToView>
<Link><href>layers.kml</href><refreshMode>onInterval</refreshMode><refreshInterval>%s</refreshInterval></Link></NetworkLink>
</Document></kml>
"""
DOC_KML = KML_HEAD + "<Document>%s</Document></kml>\n"
LOOK_AT = ("<LookAt>%s<longitude>%.7f</longitude><latitude>%.7f</latitude><altitude>0</altitude>"
           "<heading>%.2f</heading><tilt>0</tilt><range>%.1f</range><altitudeMode>clampToGround</altitudeMode></LookAt>")
SETTLE_MS = 80  # wait for panning to stop
HEAL_S = 30  # while the map moves, fresh links this often
WATCH_MS = 5000  # is Google Earth still the one with our link?
FOV = math.radians(60)

HISTORY_AUTO = ""  # Google Earth decides (its own history slider)
HISTORY_NEWEST = "newest"  # history off: the newest imagery
LAYER_KINDS = ("buildings", "roads", "grid", "problems")
MAX_FEATURES = 1500  # per layer, around the view
VIEW_MARGIN = 1.3  # send a little more than the map view, so short pans need no rewrite
PROBLEM_ICON = "http://maps.google.com/mapfiles/kml/shapes/placemark_circle.png"  # Google Earth's own icon


def camera_for(canvas):
    """(lon, lat, heading, range in metres) showing the same area as the QGIS map."""
    crs = canvas.mapSettings().destinationCrs()
    ct = QgsCoordinateTransform(crs, WGS84, QgsProject.instance().transformContext())
    ext = canvas.mapSettings().visibleExtent()
    c = ct.transform(ext.center())
    west = ct.transform(QgsPointXY(ext.xMinimum(), ext.center().y()))
    east = ct.transform(QgsPointXY(ext.xMaximum(), ext.center().y()))
    da = QgsDistanceArea()
    da.setEllipsoid("WGS84")
    width = da.measureLine(west, east)
    return c.x(), c.y(), -canvas.rotation() % 360.0, max(30.0, width / (2 * math.tan(FOV / 2)))


def history_kml(history):
    """KML for the view's imagery date: '' (Google Earth decides), newest, or 'YYYY[-MM[-DD]]'."""
    if not history:
        return ""
    if history == HISTORY_NEWEST:
        return '<gx:ViewerOptions><gx:option name="historicalimagery" enabled="0"/></gx:ViewerOptions>'
    return ('<gx:TimeStamp><when>%s</when></gx:TimeStamp>'
            '<gx:ViewerOptions><gx:option name="historicalimagery" enabled="1"/></gx:ViewerOptions>' % escape(history))


def winter_date(today=None):
    """The latest 15 January not after ``today``: low winter sun, long shadows that show narrow alleys."""
    import datetime

    today = today or datetime.date.today()
    year = today.year if (today.month, today.day) >= (1, 15) else today.year - 1
    return "%d-01-15" % year


# ------------------------------------------------------------------ your layers as KML
def kml_color(hex_rgb, alpha=255):
    """'#rrggbb' -> KML 'aabbggrr'."""
    h = hex_rgb.lstrip("#")
    return "%02x%s%s%s" % (alpha, h[4:6], h[2:4], h[0:2])


STYLES = {
    "building": "<LineStyle><color>%s</color><width>1.6</width></LineStyle><PolyStyle><fill>0</fill></PolyStyle>"
                % kml_color("#00e5ff"),
    "road": "<LineStyle><color>%s</color><width>2.5</width></LineStyle>" % kml_color("#ff9e40"),
    "grid": "<LineStyle><color>%s</color><width>3</width></LineStyle><PolyStyle><fill>0</fill></PolyStyle>"
            % kml_color("#ffee00"),
    "gridlabel": "<IconStyle><scale>0</scale></IconStyle><LabelStyle><color>%s</color><scale>1.1</scale></LabelStyle>"
                 % kml_color("#ffee00"),
    "selected": "<LineStyle><color>%s</color><width>4</width></LineStyle><PolyStyle><fill>0</fill></PolyStyle>"
                % kml_color("#ff8c00"),
    "other": "<LineStyle><color>%s</color><width>3</width></LineStyle><PolyStyle><fill>0</fill></PolyStyle>"
             % kml_color("#d633ff"),
    "spot": "<LineStyle><color>%s</color><width>3</width></LineStyle><PolyStyle><color>%s</color></PolyStyle>"
            % (kml_color("#ffe600"), kml_color("#ffe600", 110)),
}
for _sev, _hex in SEVERITY_COLORS.items():
    STYLES["problem_" + _sev] = ("<IconStyle><color>%s</color><scale>0.9</scale><Icon><href>%s</href></Icon></IconStyle>"
                                 "<LabelStyle><scale>0</scale></LabelStyle>" % (kml_color(_hex), PROBLEM_ICON))


def _coords(points):
    return " ".join("%.8f,%.8f,0" % (p.x(), p.y()) for p in points)


def _ring(points):
    return "<LinearRing><coordinates>%s</coordinates></LinearRing>" % _coords(points)


def geometry_kml(geom):
    """KML geometry of a QgsGeometry in WGS84 (curves are straightened), or '' for nothing drawable."""
    if geom is None or geom.isNull() or geom.isEmpty():
        return ""
    g = QgsGeometry(geom)
    if QgsWkbTypes.isCurvedType(g.wkbType()):
        g = QgsGeometry(g.constGet().segmentize())
    parts = []
    gtype = g.type()
    multi = QgsWkbTypes.isMultiType(g.wkbType())
    if gtype == GEOM_POLYGON:
        for poly in (g.asMultiPolygon() if multi else [g.asPolygon()]):
            if poly and len(poly[0]) >= 4:
                inner = "".join("<innerBoundaryIs>%s</innerBoundaryIs>" % _ring(r) for r in poly[1:] if len(r) >= 4)
                parts.append("<Polygon><tessellate>1</tessellate><outerBoundaryIs>%s</outerBoundaryIs>%s</Polygon>"
                             % (_ring(poly[0]), inner))
    elif gtype == GEOM_LINE:
        for line in (g.asMultiPolyline() if multi else [g.asPolyline()]):
            if len(line) >= 2:
                parts.append("<LineString><tessellate>1</tessellate><coordinates>%s</coordinates></LineString>"
                             % _coords(line))
    elif gtype == GEOM_POINT:
        for p in (g.asMultiPoint() if multi else [g.asPoint()]):
            parts.append("<Point><coordinates>%s</coordinates></Point>" % _coords([p]))
    if not parts:
        return ""
    return parts[0] if len(parts) == 1 else "<MultiGeometry>%s</MultiGeometry>" % "".join(parts)


def _placemark(name, style, geometry, description=""):
    if not geometry:
        return ""
    desc = "<description>%s</description>" % escape(description) if description else ""
    return "<Placemark><name>%s</name>%s<styleUrl>#%s</styleUrl>%s</Placemark>" % (escape(name), desc, style, geometry)


def _view_rect(canvas, crs):
    """The map view (a little larger) in ``crs``, or None if it can't be transformed."""
    ext = canvas.mapSettings().visibleExtent()
    ext.scale(VIEW_MARGIN)
    try:
        return QgsCoordinateTransform(canvas.mapSettings().destinationCrs(), crs,
                                      QgsProject.instance()).transformBoundingBox(ext)
    except Exception:
        return None


def _to_wgs84(layer):
    return QgsCoordinateTransform(layer.crs(), WGS84, QgsProject.instance())


def _moved_copy(geom, tx):
    """A copy of ``geom`` transformed with ``tx``, or None when it can't be (it is then left out)."""
    g = QgsGeometry(geom)
    try:
        g.transform(tx)
    except Exception:
        return None
    return g


def _features_kml(layer, canvas, style, label, name_of=None, limit=MAX_FEATURES):
    """(folder KML, count) of ``layer``'s features around the view; an empty folder says to zoom in past ``limit``."""
    rect = _view_rect(canvas, layer.crs())
    if rect is None:
        return "", 0
    req = QgsFeatureRequest().setFilterRect(rect).setLimit(limit + 1)
    if name_of is None:
        req.setNoAttributes()
    feats = [f for f in layer.getFeatures(req) if f.hasGeometry()]
    if len(feats) > limit:
        return "<Folder><name>%s: more than %d here, zoom in to see them</name></Folder>" % (escape(label), limit), 0
    tx = _to_wgs84(layer)
    marks = []
    for f in feats:
        g = _moved_copy(f.geometry(), tx)
        if g is None:  # can't be shown in Google Earth
            continue
        marks.append(_placemark(name_of(f) if name_of else "#%d" % f.id(), style, geometry_kml(g)))
    return "<Folder><name>%s (%d)</name>%s</Folder>" % (escape(label), len(marks), "".join(marks)), len(marks)


def _grid_kml(grid, id_field, canvas):
    rect = _view_rect(canvas, grid.crs())
    if rect is None:
        return ""
    tx = _to_wgs84(grid)
    marks = []
    for f in grid.getFeatures(QgsFeatureRequest().setFilterRect(rect).setLimit(200)):
        g = _moved_copy(f.geometry(), tx) if f.hasGeometry() else None
        if g is None:
            continue
        name = cell_label(f, id_field)
        marks.append(_placemark(name, "grid", geometry_kml(g)))
        centre = g.pointOnSurface()
        marks.append(_placemark(name, "gridlabel", geometry_kml(centre)))
    return "<Folder><name>Grid</name>%s</Folder>" % "".join(marks)


def _problems_kml(errors, canvas):
    project = QgsProject.instance()
    cache, marks = {}, []
    for e in errors:
        if e.status != "open" or e.geometry is None or e.geometry.isNull():
            continue
        layer = project.mapLayer(e.layer_id)
        if layer is None:
            continue
        if e.layer_id not in cache:
            cache[e.layer_id] = (_to_wgs84(layer), _view_rect(canvas, layer.crs()))
        tx, rect = cache[e.layer_id]
        p = safe_point(e.geometry)
        if p.isNull() or rect is None or not rect.contains(p.asPoint()):
            continue
        p = _moved_copy(p, tx)
        if p is None:
            continue
        title = CHECKS[e.check].title
        marks.append(_placemark(title, "problem_" + e.severity, geometry_kml(p), "#%s: %s" % (e.fid, e.message)))
    return "<Folder><name>Problems (%d)</name>%s</Folder>" % (len(marks), "".join(marks))


def _selected_kml(err):
    """The selected problem: its feature in orange, the other one of a pair in purple, the spot in yellow."""
    if err is None:
        return ""
    project = QgsProject.instance()
    layer = project.mapLayer(err.layer_id)
    if layer is None:
        return ""
    marks = []
    tx = _to_wgs84(layer)

    def add(lyr, fid, style, t):
        f = lyr.getFeature(fid)
        g = _moved_copy(f.geometry(), t) if f.isValid() and f.hasGeometry() else None
        if g is not None:
            marks.append(_placemark("#%s" % fid, style, geometry_kml(g)))

    add(layer, err.fid, "selected", tx)
    if err.fid2 is not None:
        other = project.mapLayer(err.other_layer_id) if err.other_layer_id else layer
        if other is not None:
            add(other, err.fid2, "other", _to_wgs84(other))
    if err.geometry is not None and not err.geometry.isNull():
        g = _moved_copy(err.geometry, tx)
        if g is not None:
            marks.append(_placemark(CHECKS[err.check].title, "spot", geometry_kml(g), err.message))
    return "<Folder><name>Selected problem</name>%s</Folder>" % "".join(marks)


def layers_kml(canvas, show, buildings=None, roads=None, grid=None, grid_id_field="", errors=(), selected=None,
               limit=MAX_FEATURES):
    """The KML document body for "your layers": only the kinds in ``show``, around the map view."""
    styles = "".join('<Style id="%s">%s</Style>' % (k, v) for k, v in STYLES.items())
    body = []
    if "grid" in show and grid is not None:
        body.append(_grid_kml(grid, grid_id_field, canvas))
    if "buildings" in show and buildings is not None:
        body.append(_features_kml(buildings, canvas, "building", "Buildings", limit=limit)[0])
    if "roads" in show and roads is not None:
        body.append(_features_kml(roads, canvas, "road", "Roads", limit=limit)[0])
    if "problems" in show:
        body.append(_problems_kml(errors, canvas))
        body.append(_selected_kml(selected))
    return "<name>Horus QC: your layers</name>" + styles + "".join(body)


# ------------------------------------------------------------------ is Google Earth running?
UNKNOWN = -1  # can't tell on this system


def earth_pid():
    """Process id of the running Google Earth Pro, None when it isn't running, UNKNOWN when we can't tell.

    Windows only, read from the system's own process list (nothing is started or sent).
    """
    if sys.platform != "win32":
        return UNKNOWN
    try:
        import ctypes
        from ctypes import wintypes

        class Entry(ctypes.Structure):
            _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                        ("th32DefaultHeapID", ctypes.c_void_p), ("th32ModuleID", wintypes.DWORD),
                        ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                        ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
                        ("szExeFile", ctypes.c_wchar * 260)]

        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        k.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        k.Process32FirstW.argtypes = k.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        snap = k.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
        if not snap or snap == ctypes.c_void_p(-1).value:
            return UNKNOWN
        found = None
        try:
            e = Entry()
            e.dwSize = ctypes.sizeof(Entry)
            ok = k.Process32FirstW(snap, ctypes.byref(e))
            while ok:
                if e.szExeFile.lower() == "googleearth.exe":
                    found = int(e.th32ProcessID)
                    break
                ok = k.Process32NextW(snap, ctypes.byref(e))
        finally:
            k.CloseHandle(snap)
        return found
    except Exception:
        return UNKNOWN


# ------------------------------------------------------------------ the sync
class EarthSync(QObject):
    toggled = pyqtSignal(bool)
    message = pyqtSignal(str, int)

    def __init__(self, canvas, folder=None, opener=None, pid_of=earth_pid, speed="normal", clock=None):
        super().__init__()
        self.pid_of = pid_of
        self._link_pid = None  # the Google Earth that has our link loaded
        self._launched = False  # we started Google Earth and wait to learn its process id
        self.canvas = canvas
        self.folder = folder or os.path.join(tempfile.gettempdir(), "horus_qc_earth_%d" % os.getpid())
        self.opener = opener or (lambda path: QDesktopServices.openUrl(QUrl.fromLocalFile(path)))
        self.clock = clock or time.monotonic
        self.on = False
        self.history = HISTORY_AUTO
        self.layers_source = None  # callable(limit) -> KML document body of your layers, or None
        self.speed = speed if speed in SPEEDS else "normal"
        self.generation = 0  # bumped to give Google Earth fresh links
        self._healed_at = 0.0
        self._written = {}  # path -> text last written, so an unchanged file is never written again
        self._opened = False
        self._settle, self._hold, self._layers = QTimer(self), QTimer(self), QTimer(self)
        self._watch = QTimer(self)
        self._watch.setInterval(WATCH_MS)  # a Google Earth closed and opened again gets the link again
        self._watch.timeout.connect(self._check_earth)
        for t, fn in ((self._settle, self._send), (self._hold, self._release), (self._layers, self._write_layers)):
            t.setSingleShot(True)
            t.timeout.connect(fn)
        self._settle.setInterval(SETTLE_MS)
        self._apply_speed()

    # ------------------------------------------------------------------ files
    @property
    def link_path(self):
        return os.path.join(self.folder, "Horus_QC_live_view.kml")

    @property
    def sync_path(self):
        return os.path.join(self.folder, "sync.kml")

    @property
    def view_path(self):
        return os.path.join(self.folder, "view.kml")

    @property
    def layers_path(self):
        return os.path.join(self.folder, "layers.kml")

    @property
    def feature_limit(self):
        return SPEEDS[self.speed][4]

    def _write(self, path, text, force=False):
        """Write ``text`` unless the file already holds it. False when Google Earth held the file: try again."""
        if not force and self._written.get(path) == text and os.path.exists(path):
            return True
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(text)
        try:
            os.replace(tmp, path)
        except OSError:  # Google Earth is reading it this very moment
            return False
        self._written[path] = text
        return True

    def _sync_kml(self):
        view_s, layers_s = SPEEDS[self.speed][:2]
        return SYNC_KML % ("links %d, %s" % (self.generation, self.speed), view_s, layers_s)

    def heal(self):
        """Give Google Earth fresh links: a link stuck after a failed read works again within seconds."""
        self.generation += 1
        self._healed_at = self.clock()
        try:
            return self._write(self.sync_path, self._sync_kml())
        except OSError:
            return False

    def _apply_speed(self):
        _v, _l, hold_ms, layers_ms, _n = SPEEDS[self.speed]
        self._hold.setInterval(hold_ms)
        self._layers.setInterval(layers_ms)

    def set_speed(self, speed):
        """'normal', or 'light' for slow computers (Google Earth reads less often, fewer features are sent)."""
        self.speed = speed if speed in SPEEDS else "normal"
        self._apply_speed()
        if self.on:
            self.heal()  # new reading intervals reach Google Earth with the fresh links
            self._layers.start()

    # ------------------------------------------------------------------ on / off
    def set_on(self, on):
        on = bool(on)
        if on == self.on:
            return
        if on:
            try:
                os.makedirs(self.folder, exist_ok=True)
                self._write(self.link_path, LINK_KML)
                if not self.heal():
                    raise OSError("the sync file is busy")
            except OSError as e:
                self.message.emit("Couldn't start the Google Earth sync: %s" % e, 1)
                self.toggled.emit(False)
                return
            self.on = True
            self.canvas.extentsChanged.connect(self._moved)
            self._send()
            self._write_layers()
            self._ensure_open()
            self._watch.start()
        else:
            self.on = False
            self.canvas.extentsChanged.disconnect(self._moved)
            for t in (self._settle, self._hold, self._layers, self._watch):
                t.stop()
            self._release()
            self._write_layers()  # empty: your layers leave Google Earth too
        self.toggled.emit(self.on)

    def set_history(self, history):
        """Imagery date for Google Earth: HISTORY_AUTO, HISTORY_NEWEST or 'YYYY[-MM[-DD]]'. Applied at once."""
        self.history = history or HISTORY_AUTO
        if self.on:
            self._send()

    def refresh_layers(self):
        """Your layers or problems changed: rewrite them shortly (several changes give one write)."""
        if self.on and not self._layers.isActive():
            self._layers.start()

    def reopen(self):
        """Open the link in Google Earth again, for example after Google Earth was closed."""
        self._opened = False
        if self.on:
            self.heal()
            self._open()
        else:
            self.set_on(True)

    def _ensure_open(self):
        """Open Google Earth with the link unless the running Google Earth already has it."""
        pid = self.pid_of()
        if pid == UNKNOWN:  # can't tell: open once per session, as before
            if not self._opened:
                self._open()
        elif pid is None or pid != self._link_pid:
            self._open()

    def _check_earth(self):
        if not self.on:
            return
        pid = self.pid_of()
        if pid == UNKNOWN or pid is None or pid == self._link_pid:
            return
        if self._launched:  # the Google Earth we started is up: it opened the link itself
            self._launched, self._link_pid = False, pid
        else:  # Google Earth was opened again by hand: give it the link
            self._open()

    def _open(self):
        pid = self.pid_of()
        self._opened = bool(self.opener(self.link_path))
        if self._opened and pid not in (None, UNKNOWN):
            self._link_pid, self._launched = pid, False
        elif self._opened:
            self._link_pid, self._launched = None, pid is None
        if self._opened:
            self.message.emit("Google Earth now follows the map. It downloads imagery of this area from Google.", 0)
        else:
            self.message.emit("No program is set to open KML files. Install Google Earth Pro, then try again.", 1)

    # ------------------------------------------------------------------ the camera
    def _moved(self, *_):
        self._settle.start()

    def _send(self):
        if not self.on:
            return
        try:
            kml = LOOK_AT % ((history_kml(self.history),) + tuple(camera_for(self.canvas)))
        except Exception:  # nothing sensible to show (no project CRS, off the map)
            return
        if self._write(self.view_path, DOC_KML % kml, force=True):
            self._hold.start()
            self._layers.start()  # the view moved: send the layers around it
            if self.clock() - self._healed_at >= HEAL_S:
                self.heal()
        else:
            self._settle.start()

    def _release(self):
        if not self._write(self.view_path, DOC_KML % "") and self.on:
            self._hold.start()

    def _write_layers(self):
        body = ""
        if self.on and self.layers_source is not None:
            try:
                body = self.layers_source(self.feature_limit) or ""
            except Exception as e:  # the camera keeps working without the layers
                self.message.emit("Couldn't send your layers to Google Earth: %s" % e, 1)
                body = ""
        try:
            if not self._write(self.layers_path, DOC_KML % body) and self.on:
                self._layers.start()
        except OSError:
            pass

    def cleanup(self):
        self.set_on(False)
        for path in (self.view_path, self.link_path, self.layers_path, self.sync_path):
            for p in (path, path + ".tmp"):
                try:
                    os.remove(p)
                except OSError:
                    pass
        try:
            os.rmdir(self.folder)
        except OSError:
            pass
