"""The Horus QC panel: 1 Check (topology problems, live while you edit), 2 Edit log, 3 Coverage, Google Earth, ⚙ Settings."""

import csv
import datetime
import html
import json
import os

from qgis.PyQt.QtCore import Qt, QTimer
from qgis.PyQt.QtGui import QBrush, QColor, QFont, QIcon, QPainter, QPixmap
from qgis.PyQt.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDockWidget,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QStyle,
    QTabWidget,
    QTextBrowser,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qgis.core import (
    QgsApplication,
    QgsCoordinateTransform,
    QgsExpression,
    QgsFeatureRequest,
    QgsGeometry,
    QgsProject,
    QgsRectangle,
    QgsTask,
    QgsVectorFileWriter,
    QgsVectorLayer,
)
from qgis.gui import QgsMapLayerComboBox

from ..compat import GEOM_LINE, GEOM_POLYGON, MSG_CRITICAL, MSG_INFO, MSG_SUCCESS, MSG_WARNING, QAction, layer_filter
from ..core.catalog import CHECKS, CRITICAL, HIGH, LIVE_CHECKS, LOW, MEDIUM, SEVERITY_COLORS, SEVERITY_RANK
from ..core.districts import Districts, REFERENCE_NAMES, sec_layer
from ..core.engine import Cancelled, run_job
from ..core.grids import MAX_UNDATED, count_buildings, counted_cells, detect_fields, my_cells, next_open, time_left_text
from ..core.jobs import SCOPE_ALL, SCOPE_EXTENT, SCOPE_GRID_SELECTED, SCOPE_SELECTED, ScopeError, build_job
from ..core.settings import (
    LOG_FILE, QcSettings, count_since, earth_history, earth_layers, earth_speed, marks_shown, set_earth_history,
    set_earth_layers, set_earth_speed, set_marks_shown, start_new_count,
)
from ..core.store import (
    ADDED, BUILDING, CHANGED, DELETED, ROAD, LocalStore, default_path, keys_for, layer_identity, log_file_in,
)
from ..core.worklog import WorkTracker, now_text
from .alleys import Blink, ShadowBoost, restore_left_boosts
from .reference import ReferenceBuildings, reference_layer
from ..core.settings import reference_allowed
from .coverage import CoveragePanel
from .earth import HISTORY_AUTO, HISTORY_NEWEST, MAX_FEATURES, EarthSync, layers_kml, winter_date
from .imagery import ESRI, Imagery, sources
from .live import LiveChecker
from .saveguard import NUDGE_MINUTES, SaveWatch, unsaved_count
from .markers import ErrorMarks, Highlighter, problems_layer, remove_old_error_layer, zoom_to

PROJECT_SCOPE = "horus_qc"
IGNORED_KEY = "ignored"
LEVELS = {0: MSG_INFO, 1: MSG_WARNING, 2: MSG_CRITICAL, 3: MSG_SUCCESS}
KEYWORDS = {
    "buildings": ("build", "bldg", "footprint", "house", "مبان", "مبنى"),
    "roads": ("road", "street", "way", "track", "طرق", "شارع"),
    "grid": ("grid", "zone", "block", "tile", "sheet", "cell", "شبك"),
}
AREA_AUTO = "auto"
AREA_CHOICES = [
    (AREA_AUTO, "Auto: my selected grid cells, else the map view"),
    (SCOPE_GRID_SELECTED, "Selected grid cells"),
    (SCOPE_EXTENT, "Current map view"),
    (SCOPE_SELECTED, "Selected features"),
    (SCOPE_ALL, "Whole layer"),
]
ACTION_LABELS = {ADDED: "new", CHANGED: "changed", DELETED: "deleted"}
KIND_LABELS = {BUILDING: "Building", ROAD: "Road"}
BIG_BUTTON = "QPushButton { font-weight: bold; font-size: 11pt; padding: 8px; }"


def severity_icon(sev, size=12):
    pm = QPixmap(size, size)
    pm.fill(QColor(0, 0, 0, 0))
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setBrush(QBrush(QColor(SEVERITY_COLORS[sev])))
    p.setPen(QColor("#ffffff"))
    p.drawEllipse(1, 1, size - 2, size - 2)
    p.end()
    return QIcon(pm)


def _task_fn(task, job):
    try:
        return run_job(job, progress=lambda v, _m: task.setProgress(v), is_cancelled=task.isCanceled)
    except Cancelled:
        return None


def _sort_key(e):
    return SEVERITY_RANK[e.severity], e.check, e.layer_name, e.fid


class HorusDock(QDockWidget):
    def __init__(self, iface, plugin_dir):
        super().__init__("Horus QC")
        self.setObjectName("HorusQcDock")
        self.iface = iface
        self.canvas = iface.mapCanvas()
        self.plugin_dir = plugin_dir
        self.settings = QcSettings.load()
        self.errors = []
        self.order = []  # error indexes in list order (for Prev / Next)
        self.items = {}  # error index -> tree item
        self.groups = {}  # check key -> group tree item
        self.task = None
        self.area_checked = False  # the list holds a full check, not only live results
        self._grid_watch = None
        self.districts = None
        self._district = None
        self._follow = QTimer(self)
        self._follow.setSingleShot(True)
        self._follow.setInterval(250)
        self._follow.timeout.connect(self._follow_district)
        self._closed = False
        self.store, store_problem = self._open_store()
        self.work = WorkTracker(self.store, lambda: self.settings.editor, lambda: self.grid_fields()[0])
        self.cells = []  # [(GridCell, geometry in grid CRS)] shown in "Your grids"
        self._grid_wiring = []
        self._recount = QTimer(self)
        self._recount.setSingleShot(True)
        self._recount.setInterval(800)
        self._recount.timeout.connect(self.refresh_grids)
        self._clock = QTimer(self)
        self._clock.setInterval(60000)  # time left, and grids whose date passed
        self._clock.timeout.connect(self.refresh_grids)
        self._clock.timeout.connect(self._update_unsaved)
        self._clock.start()
        self.marks = ErrorMarks(self.canvas)
        self.marks.set_visible(marks_shown())
        self.hl = Highlighter(self.canvas)
        self.boost = ShadowBoost()
        self.reference = ReferenceBuildings(lambda: self.settings)
        self.blink = Blink()
        self.earth = EarthSync(self.canvas, speed=earth_speed())
        self.earth.history = earth_history()
        self.earth.layers_source = self._earth_layers
        self.imagery = Imagery()
        self.live = LiveChecker(iface, lambda: self.settings, self.ignored_keys, self._live_area)
        self.saves = SaveWatch(lambda: self.settings, self.ignored_keys, self._live_area)

        root = QWidget()
        lay = QVBoxLayout(root)
        lay.setContentsMargins(6, 6, 6, 6)
        top = QHBoxLayout()
        title = QLabel("<b style='font-size:12pt'>Horus QC</b>")
        self.btn_earth = QToolButton()
        self.btn_earth.setText("Google Earth")
        self.btn_earth.setCheckable(True)
        self.btn_earth.setToolTip("Google Earth Pro moves with the QGIS map and shows your buildings, roads, grid and "
                                  "problems around it. While the map stands still you can pan it and use its history. "
                                  "The arrow chooses what to show and the imagery date.")
        self.btn_earth.toggled.connect(lambda on: self.earth.set_on(on))
        self.btn_earth.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        self.earth_menu = QMenu(self.btn_earth)
        self.earth_menu.aboutToShow.connect(self._fill_earth_menu)
        self.btn_earth.setMenu(self.earth_menu)
        self.btn_imagery = QToolButton()
        self.btn_imagery.setText("Imagery")
        self.btn_imagery.setToolTip("Satellite imagery under your layers: Esri World Imagery, or Google, Bing and any "
                                    "other tile connection saved in QGIS (Browser › XYZ Tiles)")
        self.btn_imagery.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.imagery_menu = QMenu(self.btn_imagery)
        self.imagery_menu.aboutToShow.connect(self._fill_imagery_menu)
        self.btn_imagery.setMenu(self.imagery_menu)
        self.btn_settings = QToolButton()
        self.btn_settings.setText("⚙ Settings")
        self.btn_settings.clicked.connect(self.open_settings)
        top.addWidget(title)
        top.addStretch(1)
        top.addWidget(self.btn_imagery)
        top.addWidget(self.btn_earth)
        top.addWidget(self.btn_settings)
        lay.addLayout(top)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_check_tab(), "1  Check")
        self.tabs.addTab(self._build_log_tab(), "2  Edit log")
        self.coverage = CoveragePanel(self)
        self.tabs.addTab(self.coverage, "3  Coverage")
        lay.addWidget(self.tabs, 1)
        self.setWidget(root)

        self.blink.message.connect(lambda text, lvl: self.push(text, lvl, 6))
        self.reference.message.connect(lambda text, lvl: self.push(text, lvl, 8))
        self.reference.changed.connect(self._on_reference)
        self.reference.busy.connect(self._on_reference_busy)
        self._on_reference(reference_layer() is not None)
        self._apply_reference_allowed()
        self.earth.toggled.connect(self._on_earth)
        self.earth.message.connect(lambda text, lvl: self.push(text, lvl, 8))
        self.imagery.changed.connect(self._on_imagery)
        self.imagery.message.connect(lambda text, lvl: self.push(text, lvl, 4))
        self.live.updated.connect(self.merge_live)
        self.saves.refused.connect(self._on_save_refused)
        self.work.saved.connect(self.refresh)
        QgsProject.instance().cleared.connect(self._on_project_cleared)
        QgsProject.instance().readProject.connect(self._on_read_project)
        QgsProject.instance().layersAdded.connect(self._reload_districts)
        QgsProject.instance().layersRemoved.connect(self._layers_removed)

        remove_old_error_layer()
        self._autodetect_layers()
        self._reload_districts()
        self._layers_changed()
        self._on_imagery(self.imagery.current())
        if store_problem:
            self.push(store_problem, 1, 12)
        elif not self.store.persistent:
            self.push("The edit log can't be saved on this computer and lasts until QGIS closes: %s"
                      % self.store.error, 1, 10)

    # ================================================================ helpers
    def push(self, text, level=0, duration=5):
        self.iface.messageBar().pushMessage("Horus QC", text, LEVELS.get(level, MSG_INFO), duration)

    # ---------------------------------------------------------------- where the log lives
    def log_file(self):
        """Your log in a folder you chose (or your organisation set with HORUS_QC_LOG_FOLDER); '' = this computer."""
        from qgis.PyQt.QtCore import QSettings

        chosen = str(QSettings().value(LOG_FILE, "") or "")
        if chosen:
            return chosen
        folder = os.environ.get("HORUS_QC_LOG_FOLDER", "").strip()
        return log_file_in(folder, self.settings.editor) if folder else ""

    def _open_store(self):
        """(store, problem): your log file in its folder, with what this computer logged added to it."""
        path = self.log_file()
        if path:
            try:
                if not os.path.isdir(os.path.dirname(path)):
                    raise OSError("the folder isn't there")
                store = LocalStore(path, strict=True)
            except Exception as e:
                problem = ("Your log folder can't be reached (%s): %s. Edits are logged on this computer for now "
                           "and are added to your log file the next time QGIS starts with the folder there."
                           % (os.path.dirname(path), e))
                store = LocalStore()
                self._attach_settings(store, adopt=False)
                return store, problem
            problem = ""
            try:
                store.merge_from(default_path())  # edits logged here while the folder was away
            except Exception as e:  # nothing is lost: they stay on this computer and are added next time
                problem = "Couldn't add the edits logged on this computer to your log file yet: %s" % e
            self._attach_settings(store, adopt=True)
            return store, problem
        store = LocalStore()
        self._attach_settings(store, adopt=False)
        return store, ""

    def _attach_settings(self, store, adopt):
        """Your settings and count start go with the log file: from it when it came from another computer."""
        if adopt and QcSettings.adopt_from(store):
            self.settings = QcSettings.load()
        self.settings.store = store
        if not store.meta("settings"):
            self.settings.save()
        count_since(store)

    def use_log_file(self, path):
        """Keep the log in ``path`` ('' = this computer). Nothing is lost: both logs are added together.

        A log file that already holds a count (from another computer) brings its settings and count start.
        """
        from qgis.PyQt.QtCore import QSettings

        target = path or default_path()
        if os.path.abspath(target) == os.path.abspath(self.store.path):
            return True
        try:
            new = LocalStore(target, strict=True)
            continued = bool(new.meta("settings"))
            new.merge_from(self.store.path)
        except Exception as e:
            self.push("Couldn't use %s: %s" % (target, e), 2, 8)
            return False
        old = self.store
        self.store = self.work.store = new
        self._attach_settings(new, adopt=continued)
        QSettings().setValue(LOG_FILE, path or "")
        old.close()
        self.refresh()
        self.push("Your edit log is now in %s%s." % (
            target, ": your count continues from there" if continued and path else ""), 3, 8)
        return True

    def buildings(self):
        return self.cb_buildings.currentLayer()

    def roads(self):
        return self.cb_roads.currentLayer()

    def grid(self):
        return self.cb_grid.currentLayer()

    def grid_fields(self):
        """(ID, date, building count) fields of the grid layer: the ones chosen in Settings, else detected."""
        s = self.settings
        return detect_fields(self.grid(), s.grid_id_field, s.grid_date_field, s.grid_count_field)

    def ignored_keys(self):
        raw, _ok = QgsProject.instance().readEntry(PROJECT_SCOPE, IGNORED_KEY, "")
        try:
            return set(json.loads(raw)) if raw else set()
        except ValueError:
            return set()

    def _save_ignored(self, keys):
        QgsProject.instance().writeEntry(PROJECT_SCOPE, IGNORED_KEY, json.dumps(sorted(keys)))

    def current_scope(self):
        choice = self.cb_area.currentData()
        if choice != AREA_AUTO:
            return choice
        grid = self.grid()
        if grid is not None and grid.selectedFeatureCount() > 0:
            return SCOPE_GRID_SELECTED
        return SCOPE_EXTENT

    def _live_area(self):
        """The selected grid cells while working grid by grid: roads cut at their border aren't dead ends."""
        grid = self.grid()
        if grid is None or self.current_scope() != SCOPE_GRID_SELECTED:
            return []
        return [QgsGeometry(f.geometry()) for f in grid.getSelectedFeatures() if f.hasGeometry()]

    def _area_text(self):
        scope = self.current_scope()
        if scope == SCOPE_GRID_SELECTED:
            n = self.grid().selectedFeatureCount() if self.grid() is not None else 0
            return "Will check: %d selected grid cell%s" % (n, "" if n == 1 else "s")
        return {
            SCOPE_EXTENT: "Will check: what you see on the map",
            SCOPE_SELECTED: "Will check: the selected features",
            SCOPE_ALL: "Will check: the whole layer",
        }.get(scope, "")

    def open_settings(self):
        from ..compat import exec_dialog
        from .settings_dialog import SettingsDialog

        live_before = self.chk_live.isChecked()
        exec_dialog(SettingsDialog(self))
        self.reference.restyle()
        self._apply_reference_allowed()
        if self.settings.live_check != live_before:
            self.chk_live.setChecked(self.settings.live_check)  # same as ticking it on the panel
        self.refresh()

    # ================================================================ 1 Check
    def _build_check_tab(self):
        w = QWidget()
        lay = QVBoxLayout(w)

        form = QFormLayout()
        self.cb_buildings = QgsMapLayerComboBox()
        self.cb_buildings.setFilters(layer_filter("polygon"))
        self.cb_buildings.setAllowEmptyLayer(True)
        self.cb_roads = QgsMapLayerComboBox()
        self.cb_roads.setFilters(layer_filter("line"))
        self.cb_roads.setAllowEmptyLayer(True)
        self.cb_grid = QgsMapLayerComboBox()
        self.cb_grid.setFilters(layer_filter("polygon"))
        self.cb_grid.setAllowEmptyLayer(True)
        form.addRow("Buildings", self.cb_buildings)
        self.sec_row = QWidget()
        row = QHBoxLayout(self.sec_row)
        row.setContentsMargins(0, 0, 0, 0)
        self.chk_sec = QCheckBox("Follow sec")
        self.chk_sec.setToolTip("Switch Buildings to the district of the grid at the map centre or the selected "
                                "grids. All matched layers are logged even when following is off.")
        self.chk_sec.setChecked(True)
        self.chk_sec.toggled.connect(lambda *_: self._follow_district(force=True))
        row.addWidget(self.chk_sec)
        self.lbl_sec = QLabel()
        self.lbl_sec.setWordWrap(True)
        row.addWidget(self.lbl_sec, 1)
        self.btn_link = QPushButton("Link…")
        self.btn_link.clicked.connect(self._link_district)
        row.addWidget(self.btn_link)
        self.sec_row.hide()
        form.addRow(self.sec_row)
        form.addRow("Roads", self.cb_roads)
        form.addRow("Grid", self.cb_grid)
        self.cb_area = QComboBox()
        for key, label in AREA_CHOICES:
            self.cb_area.addItem(label, key)
        self.cb_area.currentIndexChanged.connect(lambda *_: self.refresh())
        form.addRow("Area", self.cb_area)
        lay.addLayout(form)
        for cb in (self.cb_buildings, self.cb_roads, self.cb_grid):
            cb.layerChanged.connect(self._layers_changed)

        self.lbl_area = QLabel()
        self.lbl_area.setStyleSheet("color: gray;")
        lay.addWidget(self.lbl_area)

        self.btn_run = QPushButton("▶  Check")
        self.btn_run.setStyleSheet(BIG_BUTTON)
        self.btn_run.clicked.connect(self._run_clicked)
        lay.addWidget(self.btn_run)
        self.chk_live = QCheckBox("Live: show problems while I edit")
        self.chk_live.setToolTip("A moment after each edit, the buildings and roads you changed are checked again and the "
                                 "list below updates by itself. No need to press Check.")
        self.chk_live.setChecked(self.settings.live_check)
        self.chk_live.toggled.connect(self.set_live)
        self.btn_marks = QPushButton()
        self.btn_marks.setCheckable(True)
        self.btn_marks.setToolTip("Hide or show the problem dots on the map, to see the imagery underneath. "
                                  "The list keeps working: click a problem to see it.")
        self.btn_marks.setChecked(not self.marks.visible)
        self._label_marks_button()
        self.btn_marks.toggled.connect(lambda hidden: self.set_marks_visible(not hidden))
        live_row = QHBoxLayout()
        live_row.addWidget(self.chk_live, 1)
        live_row.addWidget(self.btn_marks)
        lay.addLayout(live_row)
        self.lbl_unsaved = QLabel()
        self.lbl_unsaved.setWordWrap(True)
        self.lbl_unsaved.setStyleSheet("color: #b35c00;")
        self.lbl_unsaved.setVisible(False)
        lay.addWidget(self.lbl_unsaved)
        ref_row = QHBoxLayout()
        self.btn_reference = QPushButton("Reference buildings")
        self.btn_reference.setCheckable(True)
        self.btn_reference.setToolTip("Show Google and Microsoft building footprints for your selected grid cells (or "
                                      "the map view) as dashed outlines, to spot houses you missed or drew as one. "
                                      "Downloaded once per area and kept on this computer. Then press Check for hints.")
        self.btn_reference.clicked.connect(self._reference_clicked)
        ref_row.addWidget(self.btn_reference)
        ref_row.addStretch(1)
        lay.addLayout(ref_row)
        self.progress = QProgressBar()
        self.progress.setVisible(False)
        lay.addWidget(self.progress)

        self.lbl_summary = QLabel()
        self.lbl_summary.setWordWrap(True)
        lay.addWidget(self.lbl_summary)

        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setMinimumHeight(180)
        self.tree.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.tree.itemSelectionChanged.connect(self._on_item_selected)
        lay.addWidget(self.tree, 1)

        nav = QHBoxLayout()
        self.btn_prev = QPushButton("◀ Previous")
        self.btn_next = QPushButton("Next ▶")
        self.btn_ignore = QPushButton("Ignore")
        self.btn_ignore.setToolTip("Not a real problem: hide it, also on the next check")
        self.btn_prev.clicked.connect(lambda: self.step_error(-1))
        self.btn_next.clicked.connect(lambda: self.step_error(1))
        self.btn_ignore.clicked.connect(self.ignore_selected)
        for b in (self.btn_prev, self.btn_next, self.btn_ignore):
            nav.addWidget(b)
        lay.addLayout(nav)

        self.guide = QTextBrowser()
        self.guide.setMaximumHeight(170)
        self.guide.setHtml("<p style='color:gray'>Click a problem to zoom to it and see what to do.</p>")
        lay.addWidget(self.guide)

        bottom = QHBoxLayout()
        self.btn_export = QPushButton("Export the list…")
        self.btn_export.setFlat(True)
        self.btn_export.clicked.connect(self.export_errors)
        bottom.addStretch(1)
        bottom.addWidget(self.btn_export)
        lay.addLayout(bottom)
        self._update_summary()
        self._update_buttons()
        return w

    def _autodetect_layers(self):
        """Pre-select layers whose names look like buildings / roads / grid."""
        layers = [lyr for lyr in QgsProject.instance().mapLayers().values() if isinstance(lyr, QgsVectorLayer)]

        def find(kind, combo, gtype):
            for lyr in layers:
                name = lyr.name().lower()
                if lyr.geometryType() == gtype and any(k in name for k in KEYWORDS[kind]) \
                        and not any(k in name for k in REFERENCE_NAMES):
                    combo.setLayer(lyr)
                    return True
            return False

        found_buildings = find("buildings", self.cb_buildings, GEOM_POLYGON)
        if not find("roads", self.cb_roads, GEOM_LINE):
            self.cb_roads.setLayer(None)
        if not find("grid", self.cb_grid, GEOM_POLYGON):
            self.cb_grid.setLayer(None)
        elif self.cb_grid.currentLayer() is self.cb_buildings.currentLayer():
            # With only a grid loaded the Qt combo initially picks it for both roles.
            if found_buildings:
                self.cb_grid.setLayer(None)
            else:
                self.cb_buildings.setLayer(None)

    def _layers_changed(self, *_):
        if self._closed:  # the layer lists can still fire while QGIS removes the panel
            return
        grid_changed = self._grid_watch is not self.grid()
        if self._grid_watch is not None:
            try:
                self._grid_watch.selectionChanged.disconnect(self._grid_selection_changed)
            except (TypeError, RuntimeError):
                pass
        self._grid_watch = self.grid()
        if self._grid_watch is not None:
            self._grid_watch.selectionChanged.connect(self._grid_selection_changed)
        self.live.watch(self.buildings(), self.roads(), self.grid())
        self.saves.watch(self.buildings(), self.roads(), self.grid())
        if grid_changed:
            self._reload_districts()
        else:
            self._watch_work()
            self._district_status()
        self._watch_grid_counts()
        self.refresh()

    def _grid_selection_changed(self, *_):
        self._follow_district()
        self.refresh()

    # ---------------------------------------------------------- district buildings
    def _watch_work(self):
        extra = self.districts.buildings() if self.districts else ()
        self.work.watch(self.buildings(), self.roads(), self.grid(), extra_buildings=extra)

    def _reload_districts(self, *_):
        if self._closed:
            return
        sec = sec_layer()
        if sec is None and self.districts is None:
            self._watch_work()
            return
        self.districts = Districts(sec, self.grid()) if sec is not None and sec is not self.grid() else None
        self.sec_row.setVisible(self.districts is not None)
        self._watch_work()
        self._follow_district(force=True)
        self._recount.start()

    def _follow_district(self, force=False):
        if self._closed or not self.districts:
            self._district = None
            return
        fid = self.districts.current(self.grid(), self.canvas)
        changed = fid != self._district
        self._district = fid
        lid = self.districts.layers.get(fid)
        if lid and (changed or force) and self.chk_sec.isChecked():
            layer = QgsProject.instance().mapLayer(lid)
            if layer is not None and layer is not self.buildings():
                # A result from the previous district must not take the map back there.
                if self.task is not None:
                    self.task.cancel()
                if self.errors or self.area_checked:
                    self.area_checked = False
                    self.set_errors([], select_first=False)
                    self.guide.clear()
                self.cb_buildings.setLayer(layer)
        self._district_status()

    def _district_status(self):
        if not self.districts:
            return
        fid, layer = self._district, self.buildings()
        lid = self.districts.layers.get(fid)
        if fid is None:
            text = "Centre the map on one grid"
        elif lid is None:
            text = "No match. Choose Buildings and link."
        elif layer is None or lid != layer.id():
            text = "Manual choice"
        else:
            text = "1 district linked" if len(self.districts.layers) == 1 else "%d districts linked" % len(self.districts.layers)
        self.lbl_sec.setText(text)
        self.lbl_sec.setToolTip("Logging matched layers:\n" + "\n".join(sorted(
            lyr.name() for lyr in self.districts.buildings())))
        linked = fid is not None and self.districts.is_linked(fid)
        self.btn_link.setText("Unlink…" if linked else "Link…")
        self.btn_link.setEnabled(fid is not None and (linked or (
            layer is not None and layer.id() in self.districts.candidates and layer.id() != lid)))

    def _link_district(self):
        self._follow_district()
        fid, layer = self._district, self.buildings()
        if fid is None:
            return
        if self.districts.is_linked(fid):
            layer = None
            question = "Restore automatic matching for this grid's district?"
        elif layer is not None and layer.id() in self.districts.candidates:
            question = "Use “%s” for all grids in this district and log its saved edits?" % layer.name()
        else:
            return
        if QMessageBox.question(self, "District buildings", question + " Save your QGIS project to keep this choice.") \
                == QMessageBox.StandardButton.Yes:
            self.districts.link(fid, layer)
            self._reload_districts()

    # ---------------------------------------------------------------- reference buildings
    def _reference_clicked(self, *_):
        if self.reference.task is not None:
            self.reference.cancel()
            return
        if reference_layer() is not None and not self.btn_reference.isChecked():
            self.reference.off()
            return
        self.load_reference()

    def load_reference(self, ask=True):
        """Reference buildings for the selected grid cells, else the map view."""
        grid = self.grid()
        if grid is not None and grid.selectedFeatureCount():
            rect = QgsRectangle()
            rect.setMinimal()
            for f in grid.getSelectedFeatures():
                if f.hasGeometry():
                    rect.combineExtentWith(f.geometry().boundingBox())
            crs = grid.crs()
        else:
            rect, crs = self.canvas.extent(), self.canvas.mapSettings().destinationCrs()
        return self.reference.load(rect, crs, self._ask_reference if ask else (lambda: True))

    def _ask_reference(self):
        answer = QMessageBox.question(self, "Reference buildings", self.reference.ask_text())
        return answer == QMessageBox.StandardButton.Yes

    def _apply_reference_allowed(self):
        """Off in Settings (or by the organisation): no button, and the footprints leave the map."""
        allowed = reference_allowed(self.settings)
        self.btn_reference.setVisible(allowed)
        if not allowed and reference_layer() is not None:
            self.reference.off()

    def _on_reference(self, shown):
        self.btn_reference.blockSignals(True)
        self.btn_reference.setChecked(bool(shown))
        self.btn_reference.blockSignals(False)
        self.btn_reference.setText("Reference buildings: on" if shown else "Reference buildings")

    def _on_reference_busy(self, busy):
        self.btn_reference.setText("Loading… (click to stop)" if busy else
                                   ("Reference buildings: on" if reference_layer() is not None else "Reference buildings"))

    # ---------------------------------------------------------------- marks
    def set_marks_visible(self, on):
        """Show or hide the problem dots and the highlight of the selected problem."""
        on = bool(on)
        self.marks.set_visible(on)
        set_marks_shown(on)
        if self.btn_marks.isChecked() == on:  # from the menu action: keep the button in step
            self.btn_marks.blockSignals(True)
            self.btn_marks.setChecked(not on)
            self.btn_marks.blockSignals(False)
        self._label_marks_button()
        _i, err = self.selected_error()
        if not on:
            self.hl.clear()
        elif err is not None:
            self.hl.show_error(err)

    def _label_marks_button(self):
        self.btn_marks.setText("Show marks" if self.btn_marks.isChecked() else "Hide marks")

    # ---------------------------------------------------------------- live
    def set_live(self, on):
        self.settings.live_check = bool(on)
        self.settings.save()
        if on:
            self.push("Live checks on: problems in what you edit appear in the list by themselves.", 0, 4)
            if not self.area_checked and self.task is None:
                self.run_checks(quiet=True)  # start from the problems already in your area
        self._update_summary()

    def merge_live(self, checked, errors, gone):
        """Replace the problems of re-checked or deleted features with the live results."""
        def stale(e):
            own = checked.get(e.layer_id, set())
            if e.fid in gone.get(e.layer_id, ()):
                return True
            other = e.other_layer_id or e.layer_id
            if e.fid2 is not None and e.fid2 in gone.get(other, ()):
                return True
            if e.check not in LIVE_CHECKS:  # whole-network results stay until the next Check
                return False
            return e.fid in own or (e.fid2 is not None and e.fid2 in checked.get(other, ()))

        kept = [e for e in self.errors if not stale(e)]
        before = {k for e in self.errors if e.status == "open" for k in e.keys}
        known = {k for e in kept for k in e.keys}
        fresh = [e for e in errors if not any(k in known for k in e.keys)]
        new = [e for e in fresh if not any(k in before for k in e.keys)]
        self.set_errors(sorted(kept + fresh, key=_sort_key), select_first=False)
        if new:
            self._announce(new)

    def _announce(self, new):
        layers = {lyr.id(): lyr for lyr in (self.buildings(), self.roads()) if lyr is not None}
        if self.marks.visible:
            self.hl.flash([(e.geometry, layers[e.layer_id].crs()) for e in new
                           if e.layer_id in layers and e.geometry is not None and not e.geometry.isNull()])
        lines = ["%s (#%s)" % (CHECKS[e.check].title, e.fid) for e in new[:3]]
        more = " (+%d more)" % (len(new) - 3) if len(new) > 3 else ""
        self.push("New problem: " + " · ".join(lines) + more, 1, 6)

    # ---------------------------------------------------------------- a refused save
    def _update_unsaved(self):
        """A reminder when buildings wait unsaved for long: the longer they wait, the likelier a save is refused."""
        layer = self.buildings()
        minutes = self.saves.unsaved_minutes(layer)
        show = minutes >= NUDGE_MINUTES
        if show:
            n = unsaved_count(layer)
            self.lbl_unsaved.setText("⚠ %d unsaved building edit%s for %d min. Save now and then: edits left unsaved "
                                     "for long are the ones a database refuses." % (n, "" if n == 1 else "s", minutes))
        self.lbl_unsaved.setVisible(show)

    def _on_save_refused(self, layer, problems, reasons, qgis_errors):
        """QGIS didn't save: say why, and list what Horus found in the unsaved buildings."""
        if problems:
            self.merge_live({}, problems, {})
            self.tabs.setCurrentIndex(0)
            first = next((i for i in self.order if any(k in self.errors[i].keys for k in problems[0].keys)), None)
            if first is not None:
                self._select(first)
        text = self.refused_text(layer, problems, reasons)
        self.last_refusal = (text, qgis_errors)
        widget = self.iface.messageBar().createMessage("Horus QC", text.split("\n")[0])
        button = QPushButton("Why?")
        button.clicked.connect(lambda *_: self.show_refusal())
        widget.layout().addWidget(button)
        self.iface.messageBar().pushWidget(widget, MSG_WARNING, 20)

    def refused_text(self, layer, problems, reasons):
        name = layer.name() if layer is not None else "The layer"
        lines = ["%s wasn't saved: your edits are still there, unsaved." % name]
        if problems:
            by_check = {}
            for e in problems:
                by_check.setdefault(e.check, []).append(e)
            parts = ["%d × %s (%s)" % (len(errs), CHECKS[c].title.lower(),
                                         ", ".join("#%s" % e.fid for e in errs[:4]) + (" …" if len(errs) > 4 else ""))
                     for c, errs in sorted(by_check.items(), key=lambda kv: SEVERITY_RANK[CHECKS[kv[0]].severity])]
            lines.append("Horus found in the unsaved buildings: " + "; ".join(parts) + ". They are on the Check tab: "
                         "fix them and save again.")
        for meaning, todo in reasons:
            lines.append(meaning + (" " + todo if todo else ""))
        if not problems and not reasons:
            lines.append("QGIS gave no reason. If its geometry checks are on for this layer, open View › Panels › "
                         "Geometry Validation to see them.")
        return "\n".join(lines)

    def show_refusal(self):
        text, qgis_errors = getattr(self, "last_refusal", ("", []))
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("Why wasn't it saved?")
        box.setText(text.replace("\n", "\n\n"))
        if qgis_errors:
            box.setDetailedText("What QGIS said:\n" + "\n".join(qgis_errors))
        from ..compat import exec_dialog

        exec_dialog(box)

    # ---------------------------------------------------------------- run
    def _run_clicked(self):
        if self.task is not None:
            self.task.cancel()
        else:
            self.run_checks()

    def run_checks(self, quiet=False):
        if self.task is not None:
            return
        try:
            job = build_job(self.settings, self.buildings(), self.roads(), self.grid(),
                            self.current_scope(), self.canvas, ignored=self.ignored_keys())
        except ScopeError as e:
            if not quiet:
                self.push(str(e), 1)
            return
        n = (len(job.buildings.scope) if job.buildings else 0) + (len(job.roads.scope) if job.roads else 0)
        if n == 0:
            if not quiet:
                self.push("Nothing to check here. Zoom to your area or select your grid cell.", 1)
            return
        self.progress.setValue(0)
        self.progress.setVisible(True)
        self.btn_run.setText("■  Stop")
        self.lbl_summary.setText("Checking %d features…" % n)
        self.task = QgsTask.fromFunction("Horus QC check", _task_fn, job, on_finished=self._on_task_done)
        self.task.progressChanged.connect(lambda v: self.progress.setValue(int(v)))
        QgsApplication.taskManager().addTask(self.task)

    def _on_task_done(self, exception, result=None):
        if self.task is not None and self.task.isCanceled():
            result = None
        self.task = None
        self.progress.setVisible(False)
        self.btn_run.setText("▶  Check")
        if exception is not None:
            self.lbl_summary.setText("The check failed: %s" % exception)
            self.push("Check failed: %s" % exception, 2)
            return
        if result is None:
            self.lbl_summary.setText("Check stopped.")
            return
        self.area_checked = True
        self.set_errors(result)

    # ---------------------------------------------------------------- results list
    def set_errors(self, errors, select_first=True):
        """Show ``errors``. Live updates keep the selected problem and never move the map."""
        _i, current = self.selected_error()
        current_keys = set(current.keys) if current is not None else set()
        self.errors = errors
        self.marks.rebuild(errors)
        self.tree.blockSignals(True)
        self.tree.clear()
        self.order, self.items, self.groups = [], {}, {}
        self.earth.refresh_layers()
        by_check = {}
        for i, e in enumerate(errors):
            if e.status == "open":
                by_check.setdefault(e.check, []).append(i)
        for check in sorted(by_check, key=lambda k: (SEVERITY_RANK[CHECKS[k].severity], CHECKS[k].title)):
            d = CHECKS[check]
            top = QTreeWidgetItem()
            top.setIcon(0, severity_icon(d.severity))
            f = QFont()
            f.setBold(True)
            top.setFont(0, f)
            top.setToolTip(0, d.why)
            self.tree.addTopLevelItem(top)
            self.groups[check] = top
            for i in by_check[check]:
                e = errors[i]
                it = QTreeWidgetItem(["#%s  %s" % (e.fid, e.message)])
                it.setData(0, Qt.ItemDataRole.UserRole, i)
                it.setToolTip(0, e.message)
                top.addChild(it)
                self.items[i] = it
                self.order.append(i)
            self._label_group(check)
        keep = next((i for i in self.order if current_keys & set(errors[i].keys)), None)
        if keep is not None:
            self._select(keep)  # signals are blocked: the map stays where you are editing
            if self.marks.visible:
                self.hl.show_error(errors[keep])
            self._show_guidance(errors[keep])
        self.tree.blockSignals(False)
        self._update_summary()
        if select_first and self.order:
            self._select(self.order[0])
        elif keep is None:
            self.hl._drop(self.hl.error_bands)
            self.guide.setHtml("<p style='color:#2e7d32'><b>No problems found.</b></p>" if not self.order else
                               "<p style='color:gray'>Click a problem to zoom to it and see what to do.</p>")
        self._update_buttons()

    def _label_group(self, check):
        top = self.groups.get(check)
        if top is not None:
            top.setText(0, "%s  (%d)" % (CHECKS[check].title, top.childCount()))

    def _update_summary(self):
        open_errs = [e for e in self.errors if e.status == "open"]
        live = self.settings.live_check
        if not open_errs:
            if self.area_checked:
                text = "<b style='color:#2e7d32'>✔ No problems found.</b>"
            elif live:
                text = "Live checks are on: problems in what you edit appear here."
            else:
                text = "Press Check to look for problems, or turn on Live."
            self.lbl_summary.setText(text)
            return
        parts = []
        for sev in (CRITICAL, HIGH, MEDIUM, LOW):
            n = sum(1 for e in open_errs if e.severity == sev)
            if n:
                parts.append("<span style='color:%s'>●</span> %d %s" % (SEVERITY_COLORS[sev], n, sev))
        where = "" if self.area_checked else " in what you edited"
        self.lbl_summary.setText("<b>%d problem%s%s</b> &nbsp; %s" % (
            len(open_errs), "" if len(open_errs) == 1 else "s", where, " &nbsp;".join(parts)))

    def selected_error(self):
        items = self.tree.selectedItems()
        if not items:
            return None, None
        i = items[0].data(0, Qt.ItemDataRole.UserRole)
        if i is None or i >= len(self.errors):
            return None, None
        return i, self.errors[i]

    def _select(self, index):
        it = self.items.get(index)
        if it is None:
            return
        it.parent().setExpanded(True)
        self.tree.setCurrentItem(it)
        self.tree.scrollToItem(it)

    def _on_item_selected(self):
        self._update_buttons()
        self.earth.refresh_layers()
        _i, err = self.selected_error()
        if err is None:
            items = self.tree.selectedItems()
            if items and items[0].childCount():
                items[0].setExpanded(True)
            return
        self.hl.show_error(err)
        self._show_guidance(err)
        layer = QgsProject.instance().mapLayer(err.layer_id)
        if layer is not None and err.geometry is not None and not err.geometry.isNull():
            zoom_to(self.canvas, err.geometry, layer.crs())
        elif layer is not None:
            f = layer.getFeature(err.fid)
            if f.isValid() and f.hasGeometry():
                zoom_to(self.canvas, f.geometry(), layer.crs())
        if layer is not None:
            layer.selectByIds([err.fid])

    def _update_buttons(self):
        _i, err = self.selected_error()
        self.btn_ignore.setEnabled(err is not None)
        self.btn_prev.setEnabled(bool(self.order))
        self.btn_next.setEnabled(bool(self.order))
        self.btn_export.setEnabled(bool(self.errors))

    def _show_guidance(self, err):
        d = err.definition
        steps = "".join("<li>%s</li>" % html.escape(s) for s in d.steps)
        other = " and <span style='color:#d633ff'>#%s</span> (dashed)" % err.fid2 if err.fid2 is not None else ""
        self.guide.setHtml(
            "<p><span style='color:%s'>●</span> <b>%s</b>: <span style='color:#ff8c00'>#%s</span>%s</p>"
            "<p>%s</p><p style='color:gray'>%s</p><p><b>What to do</b></p><ul>%s</ul>"
            % (SEVERITY_COLORS[d.severity], html.escape(d.title), err.fid, other,
               html.escape(err.message), html.escape(d.why), steps))

    def step_error(self, step):
        if not self.order:
            return
        i, _err = self.selected_error()
        pos = self.order.index(i) if i in self.order else -1
        pos = max(0, min(len(self.order) - 1, pos + step)) if pos >= 0 else 0
        self._select(self.order[pos])

    def ignore_selected(self):
        i, err = self.selected_error()
        if err is None:
            return
        keys = self.ignored_keys()
        keys.add(err.key)
        self._save_ignored(keys)
        err.status = "ignored"
        self.marks.remove(i)
        self.earth.refresh_layers()
        pos = self.order.index(i)
        self.order.remove(i)
        it = self.items.pop(i)
        group = it.parent()
        group.removeChild(it)
        if group.childCount() == 0:
            self.tree.takeTopLevelItem(self.tree.indexOfTopLevelItem(group))
            self.groups.pop(err.check, None)
        else:
            self._label_group(err.check)
        self._update_summary()
        if self.order:
            self._select(self.order[min(pos, len(self.order) - 1)])
        else:
            self.hl._drop(self.hl.error_bands)
            self.guide.setHtml("<p style='color:#2e7d32'><b>All done.</b></p>")
        self._update_buttons()

    def export_errors(self):
        path, _flt = QFileDialog.getSaveFileName(self, "Export the list", "horus_qc_problems.csv",
                                                 "CSV (*.csv);;GeoPackage (*.gpkg)")
        if not path:
            return
        try:
            if path.lower().endswith(".gpkg"):
                self._export_gpkg(path)
            else:
                if not path.lower().endswith(".csv"):
                    path += ".csv"
                self._export_csv(path)
        except Exception as e:
            self.push("Export failed: %s" % e, 2)
            return
        self.push("Exported %d problems to %s" % (len(self.errors), path), 3)

    def _export_csv(self, path):
        with open(path, "w", newline="", encoding="utf-8-sig") as fh:
            w = csv.writer(fh)
            w.writerow(["severity", "check", "title", "layer", "fid", "other_fid", "message", "value", "status", "x", "y"])
            for e in self.errors:
                pt = e.geometry.centroid().asPoint() if e.geometry is not None and not e.geometry.isNull() else None
                w.writerow([e.severity, e.check, CHECKS[e.check].title, e.layer_name, e.fid,
                            "" if e.fid2 is None else e.fid2, e.message,
                            "" if e.value is None else round(float(e.value), 3), e.status,
                            "" if pt is None else round(pt.x(), 8), "" if pt is None else round(pt.y(), 8)])

    def _export_gpkg(self, path):
        lyr = problems_layer(self.errors, self.canvas.mapSettings().destinationCrs())
        if lyr.featureCount() == 0:
            raise RuntimeError("No open problem with a place on the map to export.")
        opts = QgsVectorFileWriter.SaveVectorOptions()
        opts.driverName = "GPKG"
        opts.layerName = "horus_qc_problems"
        res = QgsVectorFileWriter.writeAsVectorFormatV3(lyr, path, QgsProject.instance().transformContext(), opts)
        if int(getattr(res[0], "value", res[0])) != 0:
            raise RuntimeError(res[1])

    # ================================================================ 2 Edit log
    def _build_log_tab(self):
        w = QWidget()
        lay = QVBoxLayout(w)

        day = self.grp_count = QGroupBox()
        dl = QVBoxLayout(day)
        self.pb_today = QProgressBar()
        self.lbl_stats = QLabel()
        self.lbl_stats.setWordWrap(True)
        dl.addWidget(self.pb_today)
        dl.addWidget(self.lbl_stats)
        gr = QHBoxLayout()
        self.lbl_grids = QLabel()
        self.btn_grid = QPushButton("Grid done")
        self.btn_grid.setToolTip("Count the selected grid cell, or the one at the map centre, as finished "
                                 "(press again to undo)")
        self.btn_grid.clicked.connect(self.toggle_grid_done)
        gr.addWidget(self.lbl_grids, 1)
        gr.addWidget(self.btn_grid)
        dl.addLayout(gr)
        self.btn_new_count = QPushButton("Start new count")
        self.btn_new_count.setToolTip("Start counting your edits and finished grids from 0 again. The count never "
                                      "resets by itself, not even at midnight. Saved edits stay in the log file.")
        self.btn_new_count.clicked.connect(lambda *_: self.start_new_count())
        dl.addWidget(self.btn_new_count, 0, Qt.AlignmentFlag.AlignRight)
        lay.addWidget(day)

        self.lbl_log_title = QLabel()
        lay.addWidget(self.lbl_log_title)
        self.log = QTreeWidget()
        self.log.setHeaderLabels(["Time", "Feature", "Edit", "Grid", "Layer"])
        self.log.setRootIsDecorated(False)
        self.log.setAlternatingRowColors(True)
        self.log.setToolTip("Every saved edit to your buildings and roads. Double-click one to zoom to it.")
        self.log.itemDoubleClicked.connect(self._zoom_to_logged)
        lay.addWidget(self.log, 2)

        nav = QHBoxLayout()
        nav.addWidget(QLabel("<b>Your grids</b>"))
        self.lbl_grid_layer = QLabel()
        self.lbl_grid_layer.setTextFormat(Qt.TextFormat.PlainText)
        self.lbl_grid_layer.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        nav.addWidget(self.lbl_grid_layer, 1)
        self.btn_next_grid = QPushButton("Next open →")
        self.btn_next_grid.setToolTip("Go to the next grid in this list, skipping finished and expired grids. "
                                      "Wraps to the top. Mark a grid with Grid done when you finish it.")
        self.btn_next_grid.clicked.connect(self._next_grid)
        nav.addWidget(self.btn_next_grid)
        lay.addLayout(nav)
        self.grids = QTreeWidget()
        self.grids.setHeaderLabels(["#", "Grid", "Buildings", "Edited", "Left", "Time left"])
        self.grids.setAlternatingRowColors(True)
        self.grids.header().setMinimumSectionSize(20)
        self.grids.setRootIsDecorated(False)
        self.grids.setToolTip("Buildings: from the grid's count field (or counted inside it when it has none).\n"
                              "Edited: different buildings you saved in it since it was handed out.\n"
                              "Double-click a grid to zoom to it.")
        self.grids.itemDoubleClicked.connect(self._zoom_to_grid)
        self.grids.setMinimumHeight(self.grids.fontMetrics().height() * 6)
        lay.addWidget(self.grids, 3)
        self.lbl_grid_fields = QLabel()
        self.lbl_grid_fields.setWordWrap(True)
        self.lbl_grid_fields.setStyleSheet("color: gray;")
        lay.addWidget(self.lbl_grid_fields)

        note = QLabel("Only saved edits count, so undone or discarded work never does. The log stays in a private "
                      "file on this computer, or in the folder you chose in ⚙ Settings.")
        note.setWordWrap(True)
        note.setStyleSheet("color: gray;")
        lay.addWidget(note)

        b_rep = QPushButton("Export the report…")
        b_rep.setFlat(True)
        b_rep.clicked.connect(self.export_report)
        lay.addWidget(b_rep, 0, Qt.AlignmentFlag.AlignRight)
        return w

    # ---------------------------------------------------------------- imagery
    def _fill_imagery_menu(self):
        menu, now = self.imagery_menu, self.imagery.current()
        menu.clear()
        for name, _source in sources():
            act = QAction(name, menu)
            act.setCheckable(True)
            act.setChecked(name == now)
            act.triggered.connect(lambda _c=False, n=name: self.imagery.show(n))
            menu.addAction(act)
            if name == ESRI:
                menu.addSeparator()
        if len(menu.actions()) <= 2:
            note = menu.addAction("Your saved tile connections appear here")
            note.setEnabled(False)
        menu.addSeparator()
        off = menu.addAction("No imagery")
        off.setEnabled(bool(now))
        off.triggered.connect(lambda *_: self.imagery.off())
        menu.addAction("Add Google, Bing or other imagery…").triggered.connect(self._how_to_add_imagery)
        menu.addSection("See alleys between houses")
        boost = menu.addAction("Shadow boost: stronger contrast")
        boost.setCheckable(True)
        boost.setChecked(self.boost.on)
        boost.setToolTip("Darker shadows and more contrast, so the dark lines of narrow alleys stand out")
        boost.toggled.connect(self.boost.set_on)
        blink = menu.addAction("Blink compare: top imagery off and on")
        blink.setCheckable(True)
        blink.setChecked(self.blink.on)
        blink.toggled.connect(self.blink.set_on)

    def _layers_removed(self, *_):
        if not self._closed:  # the imagery layer may have been removed by hand
            self._on_imagery(self.imagery.current())
            self._reload_districts()

    def _on_imagery(self, name):
        self.btn_imagery.setText("Imagery: %s" % name if name else "Imagery")

    def _how_to_add_imagery(self):
        from qgis.PyQt.QtWidgets import QMessageBox

        QMessageBox.information(
            self, "Add imagery",
            "Horus lists every tile connection saved in QGIS, next to Esri World Imagery.\n\n"
            "To add Google, Bing or your organisation's imagery:\n"
            "1. In the Browser panel, right-click XYZ Tiles › New Connection…\n"
            "2. Give it a name and paste the tile URL your team uses, then OK.\n\n"
            "It then appears in this menu. Use imagery under the terms your organisation has with its provider.")

    # ---------------------------------------------------------------- google earth
    def _earth_layers(self, limit=MAX_FEATURES):
        shown = earth_layers()
        if not shown:
            return ""
        _i, err = self.selected_error()
        return layers_kml(self.canvas, shown, self.buildings(), self.roads(), self.grid(),
                          self.grid_fields()[0], self.errors, err, limit=limit)

    def _fill_earth_menu(self):
        menu, shown = self.earth_menu, earth_layers()
        menu.clear()
        menu.addSection("Show in Google Earth")
        for kind, label in (("buildings", "My buildings"), ("roads", "My roads"), ("grid", "Grid cells and their IDs"),
                            ("problems", "Problems and the selected one")):
            act = menu.addAction(label)
            act.setCheckable(True)
            act.setChecked(kind in shown)
            act.toggled.connect(lambda on, k=kind: self.set_earth_layer(k, on))
        menu.addSection("Imagery date")
        now = self.earth.history
        for value, label in ((HISTORY_AUTO, "Google Earth decides (its history slider)"),
                             (HISTORY_NEWEST, "Newest imagery")):
            act = menu.addAction(label)
            act.setCheckable(True)
            act.setChecked(now == value)
            act.triggered.connect(lambda _c=False, v=value: self.set_earth_history(v))
        dated = now not in (HISTORY_AUTO, HISTORY_NEWEST)
        act = menu.addAction("Imagery of %s…" % now if dated else "Imagery of a date…")
        act.setCheckable(True)
        act.setChecked(dated)
        act.triggered.connect(lambda *_: self.choose_earth_date())
        winter = winter_date()
        menu.addAction("Winter imagery, long shadows (nearest to %s)" % winter).triggered.connect(
            lambda *_: self.set_earth_history(winter))
        menu.addSeparator()
        light = menu.addAction("Light mode for a slow computer")
        light.setCheckable(True)
        light.setChecked(self.earth.speed == "light")
        light.setToolTip("Google Earth reads the map every second instead of 3 times a second, and fewer buildings "
                         "and roads are sent. QGIS and Google Earth both stay quicker.")
        light.toggled.connect(self.set_earth_light)
        menu.addAction("Reopen Google Earth").triggered.connect(lambda *_: self.earth.reopen())

    def set_earth_light(self, on):
        speed = "light" if on else "normal"
        set_earth_speed(speed)
        self.earth.set_speed(speed)
        self.push("Google Earth: light mode on, for a slow computer." if on else "Google Earth: normal speed.", 0, 3)

    def set_earth_layer(self, kind, on):
        shown = earth_layers()
        shown = shown | {kind} if on else shown - {kind}
        set_earth_layers(shown)
        self.earth.refresh_layers()

    def set_earth_history(self, value):
        set_earth_history(value)
        self.earth.set_history(value)
        if value == HISTORY_NEWEST:
            self.push("Google Earth: newest imagery.", 0, 3)
        elif value:
            self.push("Google Earth: imagery of %s (or the nearest date it has)." % value, 0, 4)

    def choose_earth_date(self):
        from qgis.PyQt.QtCore import QDate
        from qgis.PyQt.QtWidgets import QDateEdit, QDialog, QDialogButtonBox

        from ..compat import exec_dialog

        dlg = QDialog(self)
        dlg.setWindowTitle("Google Earth imagery date")
        lay = QVBoxLayout(dlg)
        note = QLabel("Google Earth shows its imagery of this date, or the nearest one it has. "
                      "Moving the QGIS map keeps this date.")
        note.setWordWrap(True)
        lay.addWidget(note)
        edit = QDateEdit()
        edit.setCalendarPopup(True)
        edit.setDisplayFormat("yyyy-MM-dd")
        edit.setMinimumDate(QDate(1984, 1, 1))
        edit.setMaximumDate(QDate.currentDate())
        now = self.earth.history
        start = QDate.fromString(now, "yyyy-MM-dd") if now not in (HISTORY_AUTO, HISTORY_NEWEST) else QDate()
        edit.setDate(start if start.isValid() else QDate.currentDate().addYears(-1))
        lay.addWidget(edit)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        lay.addWidget(buttons)
        if exec_dialog(dlg):
            self.set_earth_history(edit.date().toString("yyyy-MM-dd"))

    def _on_earth(self, on):
        self.btn_earth.blockSignals(True)
        self.btn_earth.setChecked(on)
        self.btn_earth.blockSignals(False)

    def _grid_cells(self):
        """Grid feature ids: the selected cells, else the one at the map centre."""
        grid = self.grid()
        if grid is None:
            return []
        if grid.selectedFeatureCount():
            return sorted(grid.selectedFeatureIds())
        tx = QgsCoordinateTransform(self.canvas.mapSettings().destinationCrs(), grid.crs(), QgsProject.instance())
        p = QgsGeometry.fromPointXY(tx.transform(self.canvas.center()))
        req = QgsFeatureRequest().setFilterRect(p.boundingBox()).setNoAttributes()
        return [f.id() for f in grid.getFeatures(req) if f.hasGeometry() and f.geometry().intersects(p)][:1]

    def toggle_grid_done(self):
        fids = self._grid_cells()
        if not fids:
            self.push("Select your grid cell first.", 1)
            return
        grid = self.grid()
        layer_key = layer_identity(grid)
        keys = keys_for(grid, grid.primaryKeyAttributes(), fids)
        listed = {cell.fid: cell.done for cell, _ in self.cells}
        done = not all(listed[fid] if fid in listed else self.store.grid_done(layer_key, key)
                       for fid, key in keys.items())
        try:
            for k in keys.values():
                self.store.set_grid_done(now_text(), layer_key, k, done)
        except Exception as e:
            self.push("Couldn't save it on this computer: %s" % e, 1)
            return
        self.push("%d grid cell%s counted as done." % (len(keys), "" if len(keys) == 1 else "s") if done
                  else "No longer counted as done.", 3)
        self.refresh()

    def refresh(self, *_):
        """Update every label from the current state."""
        self.lbl_area.setText(self._area_text())
        since = count_since(self.store)
        when = _since_text(since)
        self.grp_count.setTitle("Since %s" % when)
        self.lbl_log_title.setText("<b>Saved edits since %s</b>" % html.escape(when))
        self.btn_grid.setEnabled(self.grid() is not None)
        self._fill_log(since)
        self.refresh_grids()  # also updates the count: the target can come from your grids
        self._update_unsaved()

    def target(self):
        """(number of buildings to reach, where it comes from): your grids added up, else the number in Settings."""
        if self.settings.target_from_grids:
            now = datetime.datetime.now()
            since = datetime.datetime.strptime(count_since(self.store), "%Y-%m-%d %H:%M:%S")
            cells = counted_cells(self.cells, now, since)
            if cells:
                return sum(c.buildings for c in cells), "%d grid%s" % (len(cells), "" if len(cells) == 1 else "s")
        return max(1, self.settings.daily_target), ""

    def _update_count(self):
        since = count_since(self.store)
        counts = self.store.counts(since)
        b, r = counts[BUILDING], counts[ROAD]
        target, source = self.target()
        both = self.settings.target_counts == "all"
        count = b["edited"] + (r["edited"] if both else 0)
        self.pb_today.setMaximum(max(1, target))
        self.pb_today.setValue(min(max(1, target), count))
        what = "buildings and roads" if both else "buildings"
        self.pb_today.setFormat("%d / %d %s%s" % (count, target, what, " (your %s)" % source if source else ""))
        self.pb_today.setToolTip("Target: the buildings of your grids added up (the grids still open or handed out "
                                 "since the count started)" if source else
                                 "Target: the number in ⚙ Settings (no grid with a date is listed)")
        self.lbl_stats.setText("Buildings: %d new · %d changed · %d deleted<br>Roads: %d new · %d changed · %d deleted"
                               % (b[ADDED], b[CHANGED], b[DELETED], r[ADDED], r[CHANGED], r[DELETED]))
        self.lbl_grids.setText("Grids done: %d%s" % (
            counts["grids"], " / %d" % self.settings.grid_target if self.settings.grid_target else ""))

    def start_new_count(self, confirm=True):
        """Count from 0 from now on. Only this resets the count: never midnight."""
        if confirm:
            answer = QMessageBox.question(
                self, "Start new count",
                "Start counting your edits from 0 now?\n\nThe count since %s ends here. Your saved edits stay in "
                "the log on this computer." % _since_text(count_since(self.store)))
            if answer != QMessageBox.StandardButton.Yes:
                return False
        start_new_count(store=self.store)
        self.refresh()
        self.push("New count started: your edits count from 0.", 3)
        return True

    def _fill_log(self, since):
        self.log.clear()
        for when, _who, kind, layer_name, feat, action, grid, key in self.store.edits_since(since, with_layer=True):
            it = QTreeWidgetItem([when[11:16], "%s %s" % (KIND_LABELS.get(kind, kind), _feature_label(feat)),
                                  ACTION_LABELS.get(action, action), grid, layer_name])
            it.setData(0, Qt.ItemDataRole.UserRole, (kind, feat, key))
            it.setToolTip(1, layer_name)
            it.setToolTip(4, layer_name)
            self.log.addTopLevelItem(it)
        for col in range(self.log.columnCount() - 1):
            self.log.resizeColumnToContents(col)

    # ---------------------------------------------------------------- your grids
    def _watch_grid_counts(self):
        """Recount when buildings or grid cells change, or the map moves (grids without a date)."""
        for sig, slot in self._grid_wiring:
            try:
                sig.disconnect(slot)
            except (TypeError, RuntimeError):  # the layer is already gone
                pass
        self._grid_wiring = []
        signals = []
        for lyr in (self.buildings(), self.roads(), self.grid()):
            if lyr is not None:
                signals += [lyr.featureAdded, lyr.featureDeleted, lyr.geometryChanged, lyr.afterCommitChanges,
                            lyr.afterRollBack, lyr.dataChanged]
        if self.grid() is not None:
            signals.append(self.grid().attributeValueChanged)
        for sig in signals:
            sig.connect(self._schedule_recount)
            self._grid_wiring.append((sig, self._schedule_recount))
        self.canvas.extentsChanged.connect(self._view_moved)
        self._grid_wiring.append((self.canvas.extentsChanged, self._view_moved))

    def _view_moved(self, *_):
        if self.districts:
            self._follow.start()
        if self.grid() is not None and not self._all_undated(self.grid()) and not self.grid_fields()[1]:
            self._recount.start()

    def _schedule_recount(self, *_):
        self._recount.start()
        self.earth.refresh_layers()  # what Google Earth shows follows your edits

    def refresh_grids(self):
        """Fill "Your grids": active cells, buildings inside, buildings edited, time left."""
        self.coverage.sync()
        grid, buildings = self.grid(), self.buildings()
        id_field, date_field, count_field = self.grid_fields()
        now = datetime.datetime.now()
        self.btn_next_grid.setEnabled(False)
        self.lbl_grid_layer.clear()
        self.btn_grid.setText("Grid done")
        view = None
        if grid is not None and not date_field:
            tx = QgsCoordinateTransform(self.canvas.mapSettings().destinationCrs(), grid.crs(), QgsProject.instance())
            try:
                # Keep small district work lists intact after double-clicking an undated grid.
                if self._all_undated(grid):
                    view = grid.extent()
                else:
                    view = tx.transformBoundingBox(self.canvas.extent())
            except Exception:  # a map view the grid CRS can't hold shows no grids
                view = None
        try:
            self.cells = my_cells(grid, id_field, date_field, self.settings.grid_hours, now, view, count_field)
            sources = {}
            finished = self.store.finished_grids(layer_identity(grid)) if self.cells else {}
            if grid is not None:
                groups = {}
                for cell, geometry in self.cells:
                    layer = buildings
                    if self.districts:
                        fid = self.districts.district(geometry, grid.crs())
                        lid = self.districts.layers.get(fid)
                        if lid:
                            layer = QgsProject.instance().mapLayer(lid)
                            sources[cell.fid] = layer.name()
                    if not cell.from_table:
                        groups.setdefault(layer, []).append((cell, geometry))
                for layer, cells in groups.items():
                    count_buildings(cells, grid.crs(), layer)
        except Exception as e:  # counting must never get in the way of editing
            self.cells = []
            self.grids.clear()
            self.lbl_grid_fields.setText("Couldn't count the buildings in your grids: %s" % e)
            self._update_count()
            return
        self.grids.clear()
        grey = QBrush(QColor("gray"))
        tick = self.style().standardIcon(QStyle.StandardPixmap.SP_DialogApplyButton)
        selected = set(grid.selectedFeatureIds()) if self.cells else set()
        current = next(iter(selected)) if len(selected) == 1 else None
        if self.districts and current is not None:
            label = sources.get(current, "No match · see Check")
            self.lbl_grid_layer.setText(label)
            self.lbl_grid_layer.setToolTip(label)
        since_count = count_since(self.store)
        for number, (cell, _geom) in enumerate(self.cells, 1):
            since = cell.start.strftime("%Y-%m-%d %H:%M:%S") if cell.start is not None else since_count
            cell.done = finished.get(cell.key, "") >= since
            cell.edited = self.store.edited_in_grid(cell.label, since)
            left = cell.left(now)
            it = QTreeWidgetItem([str(number), cell.label, str(cell.buildings), str(cell.edited),
                                  str(max(0, cell.buildings - cell.edited)), time_left_text(left)])
            it.setData(0, Qt.ItemDataRole.UserRole, cell.fid)
            if cell.done:
                it.setIcon(0, tick)
                it.setToolTip(0, "Marked done " + finished[cell.key])
            if self.districts:
                it.setToolTip(1, "Buildings: " + sources.get(cell.fid, "No district match. Link on Check."))
            for col in (2, 3, 4):
                it.setTextAlignment(col, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            if not cell.from_table:
                it.setToolTip(2, "Counted inside the grid: its count field is empty")
            if left is not None and left.total_seconds() <= 0:
                for col in range(self.grids.columnCount()):
                    it.setForeground(col, grey)
            if cell.start is not None:
                it.setToolTip(5, "Handed out %s, expires %s" % (cell.start.strftime("%d %b %H:%M"),
                                                               cell.expires.strftime("%d %b %H:%M")))
            self.grids.addTopLevelItem(it)
            if cell.fid == current:
                self.grids.setCurrentItem(it)
                if cell.done:
                    self.btn_grid.setText("Undo done")
        self.btn_next_grid.setEnabled(next_open(self.cells, current, now) is not None)
        self._add_total_row(now)
        for col in range(self.grids.columnCount()):
            self.grids.resizeColumnToContents(col)
        self.lbl_grid_fields.setText(self._grid_fields_text(grid, id_field, date_field, count_field))
        self._update_count()

    def _add_total_row(self, now):
        """Your grids added up: the buildings to do today, without a calculator."""
        since = datetime.datetime.strptime(count_since(self.store), "%Y-%m-%d %H:%M:%S")
        cells = counted_cells(self.cells, now, since)
        if not cells:
            return
        total = sum(c.buildings for c in cells)
        edited = sum(c.edited for c in cells)
        it = QTreeWidgetItem(["", "Total (%d)" % len(cells), str(total), str(edited), str(max(0, total - edited)), ""])
        f = QFont()
        f.setBold(True)
        for col in range(self.grids.columnCount()):
            it.setFont(col, f)
        for col in (2, 3, 4):
            it.setTextAlignment(col, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        it.setToolTip(1, "The grids still open, and those handed out since the count started, added up. "
                         "This is your daily target unless you set a number in ⚙ Settings.")
        self.grids.addTopLevelItem(it)

    def _all_undated(self, grid):
        return self.districts is not None and 0 < grid.featureCount() <= MAX_UNDATED

    def _grid_fields_text(self, grid, id_field, date_field, count_field):
        if grid is None:
            return "Choose your grid layer on the Check tab."
        if not date_field:
            if self._all_undated(grid):
                return "No date field found in %s. Showing all grids in this layer." % grid.name()
            return ("No date field found in %s, so these are the grids on the map view. Choose the grid's ID and date "
                    "fields in ⚙ Settings." % grid.name())
        if not self.cells:
            return "No grid handed out in the last %g hours (date field: %s)." % (self.settings.grid_hours, date_field)
        return "Grid ID: %s · buildings: %s · date: %s · expires %g hours after its date" % (
            id_field or "feature id", count_field or "counted on the map", date_field, self.settings.grid_hours)

    def _next_grid(self):
        grid = self.grid()
        if grid is None:
            return
        current = grid.selectedFeatureIds()[0] if grid.selectedFeatureCount() == 1 else None
        index = next_open(self.cells, current, datetime.datetime.now())
        if index is not None:
            self._zoom_to_grid(self.grids.topLevelItem(index))
        else:
            self.btn_next_grid.setEnabled(False)

    def _zoom_to_grid(self, item, _col=0):
        grid = self.grid()
        fid = item.data(0, Qt.ItemDataRole.UserRole)
        geom = next((g for c, g in self.cells if c.fid == fid), None)
        if grid is None or geom is None:
            return
        zoom_to(self.canvas, geom, grid.crs())
        grid.selectByIds([fid])
        self._follow_district(force=True)  # also when re-opening the already selected grid
        if self.districts and self._district not in self.districts.layers:
            self.push("No unique match in sec. Choose Buildings on Check and link it to the district.", 1, 8)

    def _zoom_to_logged(self, item, _col=0):
        kind, feat, key = item.data(0, Qt.ItemDataRole.UserRole)
        # District files can have identical feature IDs. Only look in the original source.
        for layer in QgsProject.instance().mapLayers().values():
            if not isinstance(layer, QgsVectorLayer) or layer_identity(layer) != key:
                continue
            f = _find_feature(layer, feat)
            if f is not None:
                zoom_to(self.canvas, f.geometry(), layer.crs())
                layer.selectByIds([f.id()])
                return
        self.push("That %s is missing, filtered out, or its layer isn't loaded."
                  % KIND_LABELS.get(kind, kind).lower(), 1)

    def export_report(self):
        name = "horus_edits_%s.csv" % datetime.date.today().isoformat()
        path, _ = QFileDialog.getSaveFileName(self, "Export the report", name, "CSV (*.csv)")
        if path:
            self.write_report(path)

    def write_report(self, path):
        """Saved edits since the count started, and their totals per grid cell, from the private file on this computer."""
        since = count_since(self.store)
        rows = self.store.edits_since(since)
        with open(path, "w", newline="", encoding="utf-8-sig") as fh:
            w = csv.writer(fh)
            w.writerow(["time", "editor", "kind", "layer", "feature", "edit", "grid"])
            for when, who, kind, layer_name, feat, action, grid in reversed(rows):
                w.writerow([when, who, kind, layer_name, _feature_label(feat), action, grid])
        counts = self.store.counts(since)
        with open(os.path.splitext(path)[0] + "_summary.csv", "w", newline="", encoding="utf-8-sig") as fh:
            w = csv.writer(fh)
            w.writerow(["since", "editor", "grid", "buildings edited", "roads edited", "buildings in grid"])
            inside = {cell.label: cell.buildings for cell, _g in self.cells}
            for grid, n in sorted(self.store.by_grid(since).items()):
                w.writerow([since, self.settings.editor, grid or "outside the grid", n.get(BUILDING, 0),
                            n.get(ROAD, 0), inside.get(grid, "")])
            w.writerow([since, self.settings.editor, "TOTAL", counts[BUILDING]["edited"], counts[ROAD]["edited"], ""])
        self.push("Report saved: %d saved edits since %s (%s)" % (len(rows), _since_text(since), path), 3)

    # ================================================================ lifecycle
    def _on_read_project(self, *_):
        remove_old_error_layer()
        restore_left_boosts()
        if self.boost.on:
            self.boost.set_on(True)
        self._autodetect_layers()
        self._reload_districts()
        self._on_imagery(self.imagery.current())
        self.refresh()

    def _on_project_cleared(self):
        self.coverage.track.setChecked(False)
        self.errors, self.order, self.items, self.groups = [], [], {}, {}
        self.area_checked = False
        self.marks.clear()
        self.hl.clear()
        self.tree.clear()
        self._update_summary()
        self.refresh()

    def cleanup(self):
        self._closed = True
        if self.task is not None:
            self.task.cancel()
        self.coverage.cleanup()
        self.live.stop()
        self.saves.stop()
        self.earth.cleanup()
        self.work.watch(None, None)
        self._follow.stop()
        self._clock.stop()
        self._recount.stop()
        for sig, slot in self._grid_wiring:
            try:
                sig.disconnect(slot)
            except (TypeError, RuntimeError):
                pass
        self._grid_wiring = []
        if self._grid_watch is not None:
            try:
                self._grid_watch.selectionChanged.disconnect(self._grid_selection_changed)
            except (TypeError, RuntimeError):
                pass
        self.hl.clear()
        self.blink.cleanup()
        self.boost.cleanup()
        self.reference.cleanup()
        self.marks.cleanup()
        self.store.close()
        project = QgsProject.instance()
        for sig, slot in ((project.cleared, self._on_project_cleared), (project.readProject, self._on_read_project),
                          (project.layersAdded, self._reload_districts), (project.layersRemoved, self._layers_removed)):
            try:
                sig.disconnect(slot)
            except (TypeError, RuntimeError):
                pass


def _since_text(since):
    """'2026-12-04 08:12:00' -> '4 Dec 08:12' (no time when it is midnight)."""
    try:
        d = datetime.datetime.strptime(since, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return since
    day = "%d %s" % (d.day, "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()[d.month - 1])
    return day if d.time() == datetime.time() else "%s %s" % (day, d.strftime("%H:%M"))


def _feature_label(feat):
    """'pk:12' -> '12', 'fid:7' -> '#7'."""
    kind, _sep, value = feat.partition(":")
    value = value.replace("\x1f", " ")
    return "#" + value if kind == "fid" else value


def _find_feature(layer, feat):
    kind, _sep, value = feat.partition(":")
    if kind == "fid":
        f = layer.getFeature(int(value))
        return f if f.isValid() and f.hasGeometry() else None
    if kind != "pk":
        return None
    fields = layer.fields()
    parts = value.split("\x1f")
    pk = layer.primaryKeyAttributes()
    if len(pk) != len(parts):
        return None
    expr = " AND ".join(QgsExpression.createFieldEqualityExpression(fields.at(i).name(), v)
                        for i, v in zip(pk, parts))
    return next((f for f in layer.getFeatures(QgsFeatureRequest().setFilterExpression(expr)) if f.hasGeometry()), None)
