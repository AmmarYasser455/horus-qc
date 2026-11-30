"""Satellite imagery under your layers: Esri World Imagery, or any tile connection saved in QGIS.

Horus ships one imagery source, Esri World Imagery (free with attribution). Google, Bing or
your organisation's imagery come from the XYZ tile connections saved in QGIS (Browser ›
XYZ Tiles), so their use stays under the terms your team accepted for them. Horus shows
one imagery layer at a time, at the bottom of the layer list, and makes no request itself:
QGIS downloads the tiles of the area on screen.
"""

from qgis.PyQt.QtCore import QObject, QUrl, pyqtSignal
from qgis.core import QgsLayerMetadata, QgsProject, QgsRasterLayer, QgsSettings

PROPERTY = "horus_qc/imagery"  # marks the imagery layer Horus added
ESRI = "Esri World Imagery"
ESRI_SOURCE = {
    "url": "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
    "zmin": "0",
    "zmax": "19",
    "attribution": "Tiles © Esri. Source: Esri, Maxar, Earthstar Geographics, and the GIS User Community",
}
# where QGIS keeps saved XYZ connections: 3.30 and later, then earlier versions
CONNECTION_GROUPS = ("connections/xyz/items", "qgis/connections-xyz")


def _flag(value):
    return str(value).lower() in ("1", "true", "yes")


def saved_connections():
    """{name: source} of the XYZ tile connections saved in QGIS (hidden ones left out)."""
    s = QgsSettings()
    out = {}
    for group in CONNECTION_GROUPS:
        s.beginGroup(group)
        names = s.childGroups()
        s.endGroup()
        for name in names:
            key = "%s/%s/" % (group, name)
            url = s.value(key + "url", "")
            if not url or name in out or _flag(s.value(key + "hidden", False)):
                continue
            out[name] = {
                "url": str(url),
                "zmin": str(s.value(key + "zmin", "") or ""),
                "zmax": str(s.value(key + "zmax", "") or ""),
                "authcfg": str(s.value(key + "authcfg", "") or ""),
                "username": str(s.value(key + "username", "") or ""),
                "password": str(s.value(key + "password", "") or ""),
                "referer": str(s.value(key + "referer", "") or s.value(key + "http-header/referer", "") or ""),
            }
    return out


def sources():
    """[(name, source)]: Esri World Imagery first, then the connections saved in QGIS."""
    saved = saved_connections()
    return [(ESRI, ESRI_SOURCE)] + [(n, saved[n]) for n in sorted(saved, key=str.lower) if n != ESRI]


def layer_uri(source):
    """XYZ data source text for QgsRasterLayer(..., 'wms')."""
    parts = ["type=xyz", "url=" + bytes(QUrl.toPercentEncoding(source["url"])).decode("ascii")]
    for key in ("zmin", "zmax", "authcfg", "username", "password", "referer"):
        if source.get(key):
            parts.append("%s=%s" % (key, bytes(QUrl.toPercentEncoding(source[key])).decode("ascii")))
    return "&".join(parts)


class Imagery(QObject):
    """Shows one imagery source at a time, under all your layers."""

    changed = pyqtSignal(str)  # name of the imagery shown, '' when off
    message = pyqtSignal(str, int)

    def current(self):
        layer = self._layer()
        return layer.customProperty(PROPERTY, "") if layer is not None else ""

    def _layer(self):
        for layer in QgsProject.instance().mapLayers().values():
            if layer.customProperty(PROPERTY, ""):
                return layer
        return None

    def show(self, name):
        source = dict(sources()).get(name)
        if source is None:
            self.message.emit("'%s' isn't a saved tile connection any more." % name, 1)
            return False
        layer = QgsRasterLayer(layer_uri(source), "Imagery: %s" % name, "wms")
        if not layer.isValid():
            self.message.emit("QGIS couldn't open '%s'. Check the connection in Browser › XYZ Tiles." % name, 1)
            return False
        layer.setCustomProperty(PROPERTY, name)
        if source.get("attribution"):
            md = QgsLayerMetadata()
            md.setRights([source["attribution"]])
            layer.setMetadata(md)
        project = QgsProject.instance()
        root = project.layerTreeRoot()
        old = self._layer()
        index = len(root.children())
        if old is not None:
            node = root.findLayer(old.id())
            parent = node.parent() if node is not None else None
            if parent is root:
                index = root.children().index(node)
            project.removeMapLayer(old.id())
            index = min(index, len(root.children()))
        project.addMapLayer(layer, False)
        root.insertLayer(index, layer)
        self.changed.emit(name)
        return True

    def off(self):
        old = self._layer()
        if old is not None:
            QgsProject.instance().removeMapLayer(old.id())
        self.changed.emit("")

    def next(self):
        """Switch to the next imagery source, to compare them over the same spot."""
        names = [n for n, _s in sources()]
        now = self.current()
        name = names[(names.index(now) + 1) % len(names)] if now in names else names[0]
        if self.show(name):
            self.message.emit("Imagery: %s" % name, 0)
