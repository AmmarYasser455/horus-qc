"""QGIS plugin entry: toolbar, menu and the Horus QC dock."""

import os

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QIcon

from .compat import QAction

MENU = "&Horus QC"


class HorusQcPlugin:
    def __init__(self, iface):
        self.iface = iface
        self.plugin_dir = os.path.dirname(__file__)
        self.dock = None
        self.toolbar = None
        self.actions = []

    def icon(self, name):
        return QIcon(os.path.join(self.plugin_dir, "icons", name))

    # ------------------------------------------------------------------ QGIS hooks
    def initGui(self):  # noqa: N802
        self.toolbar = self.iface.addToolBar("Horus QC")
        self.toolbar.setObjectName("HorusQcToolbar")

        self.act_panel = QAction(self.icon("horus.svg"), "Horus QC panel", self.iface.mainWindow())
        self.act_panel.setCheckable(True)
        self.act_panel.setToolTip("Show or hide the Horus QC panel")
        self.act_panel.toggled.connect(self.toggle_panel)

        self.act_run = QAction(self.icon("run.svg"), "Horus QC: Check", self.iface.mainWindow())
        self.act_run.triggered.connect(self.run_checks)

        self.act_earth = QAction("Horus QC: Google Earth on/off", self.iface.mainWindow())
        self.act_earth.triggered.connect(lambda *_: self.ensure_dock().earth.set_on(not self.dock.earth.on))
        self.act_reopen = QAction("Horus QC: Reopen Google Earth", self.iface.mainWindow())
        self.act_reopen.triggered.connect(lambda *_: self.ensure_dock().earth.reopen())

        self.act_imagery = QAction("Horus QC: Next imagery", self.iface.mainWindow())
        self.act_imagery.setToolTip("Switch to the next satellite imagery, to compare them over the same spot")
        self.act_imagery.triggered.connect(lambda *_: self.ensure_dock().imagery.next())

        self.act_live = QAction("Horus QC: Live checks on/off", self.iface.mainWindow())
        self.act_live.triggered.connect(lambda *_: self.ensure_dock().chk_live.toggle())

        self.act_marks = QAction("Horus QC: Show/hide problem marks", self.iface.mainWindow())
        self.act_marks.setToolTip("Hide or show the problem dots on the map")
        self.act_marks.triggered.connect(lambda *_: self.ensure_dock().set_marks_visible(not self.dock.marks.visible))

        self.act_hint = QAction("Horus QC: Base hint on/off", self.iface.mainWindow())
        self.act_hint.setToolTip("Show where the selected building's base should be, from the lean you picked")
        self.act_hint.triggered.connect(lambda *_: self.ensure_dock().btn_hint.toggle())
        self.act_pick = QAction("Horus QC: Pick the lean (roof corner, then base corner)", self.iface.mainWindow())
        self.act_pick.triggered.connect(lambda *_: self.ensure_dock().pick_lean())
        self.act_up = QAction("Horus QC: Base hint one floor more", self.iface.mainWindow())
        self.act_up.triggered.connect(lambda *_: self.ensure_dock().hint_floors(1))
        self.act_down = QAction("Horus QC: Base hint one floor less", self.iface.mainWindow())
        self.act_down.triggered.connect(lambda *_: self.ensure_dock().hint_floors(-1))

        self.act_boost = QAction("Horus QC: Shadow boost on/off", self.iface.mainWindow())
        self.act_boost.setToolTip("Stronger contrast on your imagery, so the shadows of narrow alleys stand out")
        self.act_boost.triggered.connect(lambda *_: self.ensure_dock().boost.set_on(not self.dock.boost.on))
        self.act_blink = QAction("Horus QC: Blink compare on/off", self.iface.mainWindow())
        self.act_blink.setToolTip("Switch the top imagery layer off and on, to compare it with the one under it")
        self.act_blink.triggered.connect(lambda *_: self.ensure_dock().blink.set_on(not self.dock.blink.on))

        self.act_reference = QAction("Horus QC: Reference buildings for my grid", self.iface.mainWindow())
        self.act_reference.setToolTip("Load or hide the Google + Microsoft building footprints for your grid cells")
        self.act_reference.triggered.connect(lambda *_: self.ensure_dock().btn_reference.click())

        for act, shortcut in ((self.act_panel, "Ctrl+Alt+H"), (self.act_run, ""), (self.act_live, ""), (self.act_marks, ""),
                              (self.act_imagery, ""),
                              (self.act_earth, ""), (self.act_reopen, ""),
                              (self.act_hint, ""), (self.act_pick, ""), (self.act_up, ""), (self.act_down, ""),
                              (self.act_boost, ""), (self.act_blink, ""), (self.act_reference, "")):
            if not act.icon().isNull():
                self.toolbar.addAction(act)
            self.iface.addPluginToVectorMenu(MENU, act)
            self.iface.registerMainWindowAction(act, shortcut)
            self.actions.append(act)

    def unload(self):
        for act in self.actions:
            self.iface.removePluginVectorMenu(MENU, act)
            self.iface.unregisterMainWindowAction(act)
        self.actions = []
        if self.dock is not None:
            self.dock.cleanup()
            self.iface.removeDockWidget(self.dock)
            self.dock.deleteLater()
            self.dock = None
        if self.toolbar is not None:
            self.toolbar.deleteLater()
            self.toolbar = None

    # ------------------------------------------------------------------ actions
    def ensure_dock(self):
        if self.dock is None:
            from .ui.dock import HorusDock

            self.dock = HorusDock(self.iface, self.plugin_dir)
            self.iface.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.dock)
            self.dock.visibilityChanged.connect(self._dock_visibility)
        return self.dock

    def toggle_panel(self, show):
        dock = self.ensure_dock()
        dock.setVisible(show)
        if show:
            dock.raise_()

    def _dock_visibility(self, visible):
        self.act_panel.blockSignals(True)
        self.act_panel.setChecked(visible)
        self.act_panel.blockSignals(False)

    def run_checks(self):
        dock = self.ensure_dock()
        if not dock.isVisible():
            self.act_panel.setChecked(True)
        dock.run_checks()
