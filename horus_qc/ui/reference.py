"""Reference buildings in QGIS: a read-only layer of Google + Microsoft footprints around your grid.

Loading runs in the background (QGIS stays usable); the layer sits just above your imagery,
dashed, and is rebuilt from the tiles kept on this computer. Horus never copies these
footprints into your data.
"""

from qgis.PyQt.QtCore import QObject, QSettings, pyqtSignal
from qgis.core import (
    QgsApplication,
    QgsCoordinateTransform,
    QgsFeature,
    QgsFillSymbol,
    QgsGeometry,
    QgsLayerMetadata,
    QgsProject,
    QgsRasterLayer,
    QgsRuleBasedRenderer,
    QgsTask,
    QgsVectorLayer,
)

from ..core.geomutils import WGS84
from ..core.reference import (DATA_DATE, LICENCE, MAX_TILES, NO_PARQUET, SOURCE_PAGE, fetch_tiles, missing_tiles,
                              parquet_supported, proxy_options, read_tiles, tiles_for)
from ..core.settings import network_forbidden, reference_allowed

PROPERTY = "horus_qc/reference"  # marks the layer Horus made
CONSENT_KEY = "horus_qc/reference_consent"
LAYER_NAME = "Reference buildings (Google + Microsoft, %s)" % DATA_DATE[-4:]
STYLE_COLOR = "#ff2bd6"


LAYER_URI = "MultiPolygon?crs=EPSG:4326&field=source:string(12)&field=confidence:double&field=area_m2:double"


def reference_layer():
    for layer in QgsProject.instance().mapLayers().values():
        if layer.customProperty(PROPERTY, ""):
            return layer
    return None


def consented():
    return str(QSettings().value(CONSENT_KEY, "false")).lower() in ("1", "true", "yes")


def set_consent(on=True):
    QSettings().setValue(CONSENT_KEY, bool(on))


def _fetch_task(task, iso, tiles, source, options):
    return fetch_tiles(iso, tiles, source, progress=task.setProgress, cancelled=task.isCanceled, options=options)


class ReferenceBuildings(QObject):
    changed = pyqtSignal(bool)  # shown or not
    busy = pyqtSignal(bool)
    message = pyqtSignal(str, int)

    def __init__(self, settings_getter, source=None):
        super().__init__()
        self.settings = settings_getter
        self.source = source  # a local file in tests; None = the online source
        self.task = None
        self.tiles = []  # tiles in the layer now

    @property
    def iso(self):
        return (getattr(self.settings(), "reference_country", "") or "EGY").upper()

    def shown(self):
        return reference_layer() is not None

    # ------------------------------------------------------------- loading
    def load(self, rect, crs, ask=None):
        """Show the footprints of ``rect`` (in ``crs``), downloading the tiles not kept yet.

        ``ask`` is called before the first download ever; it returns True to go on.
        """
        if self.task is not None:
            return False
        if not reference_allowed(self.settings()):
            self.message.emit("Reference buildings are switched off%s." % (
                " by your organisation (HORUS_QC_NO_NETWORK)" if network_forbidden() else " in ⚙ Settings"), 1)
            return False
        try:
            r = QgsCoordinateTransform(crs, WGS84, QgsProject.instance()).transformBoundingBox(rect)
        except Exception:
            self.message.emit("Couldn't work out where this area is on Earth.", 1)
            return False
        tiles = tiles_for(r.xMinimum(), r.yMinimum(), r.xMaximum(), r.yMaximum())
        if len(tiles) > MAX_TILES:
            self.message.emit("That area is too large for reference buildings: select your grid cell, or zoom in.", 1)
            return False
        wanted = sorted(set(self.tiles) | set(tiles))
        missing = missing_tiles(self.iso, tiles)
        if not missing:
            self._show(wanted)
            return True
        if self.source is None and not parquet_supported():
            self.message.emit(NO_PARQUET, 1)
            self.changed.emit(self.shown())
            return False
        if not consented():
            if ask is None or not ask():
                self.message.emit("Reference buildings not loaded.", 0)
                self.changed.emit(self.shown())
                return False
            set_consent(True)
        self.busy.emit(True)
        self.message.emit("Loading reference buildings for %d tile%s in the background…"
                          % (len(missing), "" if len(missing) == 1 else "s"), 0)
        options = proxy_options() if self.source is None else {}
        self.task = QgsTask.fromFunction("Horus QC reference buildings", _fetch_task, self.iso, missing, self.source,
                                         options,
                                         on_finished=lambda exc, result=None: self._done(exc, result, wanted))
        QgsApplication.taskManager().addTask(self.task)
        return True

    def _done(self, exception, result, wanted):
        self.task = None
        self.busy.emit(False)
        if exception is not None:
            self.message.emit(str(exception) if isinstance(exception, RuntimeError)
                              else "Couldn't load the reference buildings: %s" % exception, 1)
            self.changed.emit(self.shown())
            return
        if result is None:  # stopped
            self.changed.emit(self.shown())
            return
        self._show(wanted)

    def cancel(self):
        if self.task is not None:
            self.task.cancel()

    # ------------------------------------------------------------- showing
    def _show(self, tiles):
        """(Re)build the layer from the kept tiles, in the same place in the Layers panel."""
        project = QgsProject.instance()
        root = project.layerTreeRoot()
        old = reference_layer()
        index = self._above_imagery(root)
        if old is not None:
            node = root.findLayer(old.id())
            if node is not None and node.parent() is root:
                index = root.children().index(node)
            project.removeMapLayer(old.id())
        layer = QgsVectorLayer(LAYER_URI, LAYER_NAME, "memory")
        layer.setCustomProperty(PROPERTY, "1")
        md = QgsLayerMetadata()
        md.setRights([LICENCE])
        layer.setMetadata(md)
        feats = []
        for wkb, source, conf, area in read_tiles(self.iso, tiles):
            f = QgsFeature(layer.fields())
            g = QgsGeometry()
            g.fromWkb(wkb)
            f.setGeometry(g)
            f.setAttributes([source, conf, area])
            feats.append(f)
        layer.dataProvider().addFeatures(feats)  # Horus's own temporary layer, never your data
        layer.updateExtents()
        layer.setReadOnly(True)
        self._style(layer)
        project.addMapLayer(layer, False)
        root.insertLayer(min(index, len(root.children())), layer)
        self.tiles = list(tiles)
        self.message.emit("Reference buildings: %d footprints (Google + Microsoft, %s). They are a guide: "
                          "compare, don't copy." % (len(feats), DATA_DATE), 3)
        self.changed.emit(True)

    @staticmethod
    def _above_imagery(root):
        """Just above the first imagery layer, so your own layers stay on top."""
        for i, node in enumerate(root.children()):
            layer = getattr(node, "layer", lambda: None)()
            if isinstance(layer, QgsRasterLayer):
                return i
        return len(root.children())

    def _style(self, layer):
        symbol = QgsFillSymbol.createSimple({"color": "0,0,0,0", "outline_color": STYLE_COLOR,
                                             "outline_width": "0.5", "outline_style": "dash"})
        root = QgsRuleBasedRenderer.Rule(None)
        rule = QgsRuleBasedRenderer.Rule(symbol, 0, 0, self.filter_expression(), "Reference building")
        root.appendChild(rule)
        layer.setRenderer(QgsRuleBasedRenderer(root))

    def filter_expression(self):
        conf = float(getattr(self.settings(), "reference_min_confidence", 0.7))
        return "\"source\" <> 'google' OR \"confidence\" IS NULL OR \"confidence\" >= %g" % conf

    def restyle(self):
        layer = reference_layer()
        if layer is not None:
            self._style(layer)
            layer.triggerRepaint()

    def off(self):
        layer = reference_layer()
        if layer is not None:
            QgsProject.instance().removeMapLayer(layer.id())
        self.tiles = []
        self.changed.emit(False)

    def cleanup(self):
        self.cancel()

    @staticmethod
    def ask_text():
        return ("Horus will download Google and Microsoft building footprints (%s) for this area from %s, "
                "and keep them on this computer.\n\n"
                "• The request tells that server roughly which area you are looking at. If your work area is "
                "sensitive, check with your organisation first.\n"
                "• Licences: %s. Horus only shows them as a guide; it never copies them into your data.\n"
                "• They come from AI on imagery of 2023-2024: newer houses are missing, and attached houses are "
                "sometimes merged or split.\n\n"
                "Download reference buildings? Horus won't ask again." % (DATA_DATE, SOURCE_PAGE, LICENCE))
