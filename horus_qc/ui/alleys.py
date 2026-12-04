"""Seeing alleys between village houses: shadow boost and blink compare.

In dense villages an alley is often only a dark line of shadow between roofs. Two helpers
change only how QGIS draws your imagery (never the imagery files, never your data):

* **Shadow boost** raises the contrast and darkens the imagery a little, so shadow lines stand
  out. Turning it off puts every layer back as it was, also after QGIS was closed with it on.
* **Blink compare** makes your top imagery layer see-through and back every 0.8 s, so you see
  the imagery under it in turn: an alley clear in one source shows up at once. It changes the
  layer's opacity rather than its tick, so QGIS keeps both drawn and nothing flashes white.
"""

from qgis.PyQt.QtCore import QObject, QTimer, pyqtSignal
from qgis.core import QgsProject, QgsRasterLayer

BOOST_CONTRAST = 45
BOOST_BRIGHTNESS = -12
ORIGINAL = "horus_qc/boost_original"  # "contrast,brightness" before the boost, kept on the layer
BLINK_ORIGINAL = "horus_qc/blink_opacity"  # the top layer's opacity before blinking
BLINK_MS = 800


def _imagery_layers(visible_only=True):
    """Raster layers in Layers-panel order, top first (only the ticked ones by default)."""
    root = QgsProject.instance().layerTreeRoot()
    out = []
    for node in root.findLayers():
        layer = node.layer()
        if isinstance(layer, QgsRasterLayer) and (node.isVisible() or not visible_only):
            out.append(layer)
    return out


def _filter(layer):
    return layer.brightnessFilter() if hasattr(layer, "brightnessFilter") else None


class ShadowBoost(QObject):
    changed = pyqtSignal(bool)

    def __init__(self):
        super().__init__()
        self.on = False
        QgsProject.instance().layersAdded.connect(self._added)
        restore_left_boosts()

    def set_on(self, on):
        self.on = bool(on)
        for layer in _imagery_layers(visible_only=False):
            self._boost(layer) if self.on else _restore(layer)
        self.changed.emit(self.on)

    def _added(self, layers):
        if self.on:
            for layer in layers:
                if isinstance(layer, QgsRasterLayer):
                    self._boost(layer)

    @staticmethod
    def _boost(layer):
        f = _filter(layer)
        if f is None or layer.customProperty(ORIGINAL, ""):
            return
        layer.setCustomProperty(ORIGINAL, "%d,%d" % (f.contrast(), f.brightness()))
        f.setContrast(max(-100, min(100, f.contrast() + BOOST_CONTRAST)))
        f.setBrightness(max(-255, min(255, f.brightness() + BOOST_BRIGHTNESS)))
        layer.triggerRepaint()

    def cleanup(self):
        self.set_on(False)
        try:
            QgsProject.instance().layersAdded.disconnect(self._added)
        except (TypeError, RuntimeError):
            pass


def _restore(layer):
    raw = layer.customProperty(ORIGINAL, "")
    f = _filter(layer)
    if not raw or f is None:
        return
    try:
        contrast, brightness = (int(v) for v in str(raw).split(","))
    except ValueError:
        contrast, brightness = 0, 0
    f.setContrast(contrast)
    f.setBrightness(brightness)
    layer.removeCustomProperty(ORIGINAL)
    layer.triggerRepaint()


def restore_left_boosts():
    """A project saved while the boost or the blink was on: put its imagery back as it was."""
    for layer in _imagery_layers(visible_only=False):
        _restore(layer)
        _restore_opacity(layer)


def _restore_opacity(layer):
    raw = layer.customProperty(BLINK_ORIGINAL, "")
    if raw == "" or raw is None:
        return
    try:
        layer.setOpacity(float(raw))
    except (TypeError, ValueError):
        layer.setOpacity(1.0)
    layer.removeCustomProperty(BLINK_ORIGINAL)
    layer.triggerRepaint()


class Blink(QObject):
    """Makes the top ticked imagery layer see-through and back, to compare it with the one under it."""

    changed = pyqtSignal(bool)
    message = pyqtSignal(str, int)

    def __init__(self):
        super().__init__()
        self.on = False
        self.layer = None
        self._timer = QTimer(self)
        self._timer.setInterval(BLINK_MS)
        self._timer.timeout.connect(self._flip)
        QgsProject.instance().layersWillBeRemoved.connect(self._removing)

    def set_on(self, on):
        if on:
            layers = _imagery_layers()
            if len(layers) < 2:
                self.message.emit("Blink compare needs two imagery layers ticked in the Layers panel: add a second "
                                  "one from Imagery (for example Esri World Imagery under your Google layer).", 1)
                self.changed.emit(False)
                return
            self.layer = layers[0]
            self.layer.setCustomProperty(BLINK_ORIGINAL, str(self.layer.opacity()))
            self.on = True
            self._timer.start()
            self.message.emit("Blink compare: %s ↔ %s. Press again to stop." % (layers[0].name(), layers[1].name()), 0)
        else:
            self._stop()
        self.changed.emit(self.on)

    def _flip(self):
        if self.layer is None:
            self._stop()
            self.changed.emit(False)
            return
        try:
            self.layer.setOpacity(0.0 if self.layer.opacity() > 0.5 else 1.0)
            self.layer.triggerRepaint()
        except RuntimeError:  # the layer is gone
            self.layer = None

    def _stop(self):
        self._timer.stop()
        if self.layer is not None:
            try:
                _restore_opacity(self.layer)
            except RuntimeError:
                pass
        self.layer, self.on = None, False

    def _removing(self, ids):
        if self.layer is not None and self.layer.id() in ids:
            self.layer = None
            self._stop()
            self.changed.emit(False)

    def cleanup(self):
        self._stop()
        try:
            QgsProject.instance().layersWillBeRemoved.disconnect(self._removing)
        except (TypeError, RuntimeError):
            pass
