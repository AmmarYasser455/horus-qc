"""Google Earth Pro follows the QGIS map, through two small KML files on this computer.

Horus itself makes no network request: Google Earth reads the files. The camera is
written only when the map moves and removed a moment later, so Google Earth can still
be panned and its history slider used freely while the QGIS map stands still.
"""

import math
import os
import tempfile

from qgis.PyQt.QtCore import QObject, QTimer, QUrl, pyqtSignal
from qgis.PyQt.QtGui import QDesktopServices
from qgis.core import QgsCoordinateTransform, QgsDistanceArea, QgsPointXY, QgsProject

from ..core.geomutils import WGS84

LINK_KML = """<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2"><NetworkLink><name>Horus QC live view</name><flyToView>1</flyToView>
<Link><href>view.kml</href><refreshMode>onInterval</refreshMode><refreshInterval>1</refreshInterval></Link>
</NetworkLink></kml>
"""
VIEW_KML = """<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2"><Document>%s</Document></kml>
"""
LOOK_AT = ("<LookAt><longitude>%.7f</longitude><latitude>%.7f</latitude><altitude>0</altitude><heading>%.2f</heading>"
           "<tilt>0</tilt><range>%.1f</range><altitudeMode>clampToGround</altitudeMode></LookAt>")
SETTLE_MS = 250  # wait for panning to stop
HOLD_MS = 2400  # longer than two refreshes of Google Earth
FOV = math.radians(60)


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


class EarthSync(QObject):
    toggled = pyqtSignal(bool)
    message = pyqtSignal(str, int)

    def __init__(self, canvas, folder=None, opener=None):
        super().__init__()
        self.canvas = canvas
        self.folder = folder or os.path.join(tempfile.gettempdir(), "horus_qc_earth_%d" % os.getpid())
        self.opener = opener or (lambda path: QDesktopServices.openUrl(QUrl.fromLocalFile(path)))
        self.on = False
        self._opened = False
        self._settle, self._hold = QTimer(self), QTimer(self)
        for t, ms, fn in ((self._settle, SETTLE_MS, self._send), (self._hold, HOLD_MS, self._release)):
            t.setSingleShot(True)
            t.setInterval(ms)
            t.timeout.connect(fn)

    @property
    def link_path(self):
        return os.path.join(self.folder, "Horus_QC_live_view.kml")

    @property
    def view_path(self):
        return os.path.join(self.folder, "view.kml")

    def _write(self, path, text):
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(text)
        try:
            os.replace(tmp, path)
            return True
        except OSError:  # Google Earth is reading it this very moment
            return False

    def set_on(self, on):
        on = bool(on)
        if on == self.on:
            return
        if on:
            try:
                os.makedirs(self.folder, exist_ok=True)
                self._write(self.link_path, LINK_KML)
            except OSError as e:
                self.message.emit("Couldn't start the Google Earth sync: %s" % e, 1)
                self.toggled.emit(False)
                return
            self.on = True
            self.canvas.extentsChanged.connect(self._moved)
            self._send()
            if not self._opened:
                self._open()
        else:
            self.on = False
            self.canvas.extentsChanged.disconnect(self._moved)
            self._settle.stop()
            self._hold.stop()
            self._release()
        self.toggled.emit(self.on)

    def reopen(self):
        """Open the link in Google Earth again, for example after Google Earth was closed."""
        self._opened = False
        if self.on:
            self._open()
        else:
            self.set_on(True)

    def _open(self):
        self._opened = bool(self.opener(self.link_path))
        if self._opened:
            self.message.emit("Google Earth now follows the map. It downloads imagery of this area from Google.", 0)
        else:
            self.message.emit("No program is set to open KML files. Install Google Earth Pro, then try again.", 1)

    def _moved(self, *_):
        self._settle.start()

    def _send(self):
        if not self.on:
            return
        try:
            kml = LOOK_AT % camera_for(self.canvas)
        except Exception:  # nothing sensible to show (no project CRS, off the map)
            return
        if self._write(self.view_path, VIEW_KML % kml):
            self._hold.start()
        else:
            self._settle.start()

    def _release(self):
        if not self._write(self.view_path, VIEW_KML % "") and self.on:
            self._hold.start()

    def cleanup(self):
        self.set_on(False)
        for path in (self.view_path, self.link_path, self.view_path + ".tmp", self.link_path + ".tmp"):
            try:
                os.remove(path)
            except OSError:
                pass
        try:
            os.rmdir(self.folder)
        except OSError:
            pass
