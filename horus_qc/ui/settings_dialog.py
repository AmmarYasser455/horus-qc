"""The ⚙ Settings window: every option and threshold, out of the way of the main panel."""

import html
import os

from qgis.PyQt.QtCore import Qt
from qgis.gui import QgsFieldComboBox
from qgis.PyQt.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core.catalog import BUILDING_CHECKS, ROAD_CHECKS
from ..core.settings import SETTING_SPECS, TARGETS, QcSettings, network_forbidden
from ..core.store import default_path, log_file_in


class SettingsDialog(QDialog):
    def __init__(self, dock):
        super().__init__(dock)
        self.dock = dock
        self.s = dock.settings
        self.setWindowTitle("Horus QC settings")
        self.resize(460, 640)
        outer = QVBoxLayout(self)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        lay = QVBoxLayout(body)
        scroll.setWidget(body)
        outer.addWidget(scroll)

        # ---------------------------------------------------------- your day
        you = QGroupBox("Your day")
        f = QFormLayout(you)
        self.ed_editor = QLineEdit(self.s.editor)
        self.ed_editor.editingFinished.connect(lambda: self._set("editor", self.ed_editor.text().strip() or "editor"))
        f.addRow("Your name", self.ed_editor)
        self.chk_grid_target = QCheckBox("Target = the buildings of my grids, added up")
        self.chk_grid_target.setToolTip("The Total row of Your grids: the grids still open, or handed out since the "
                                        "count started. The number below is used when no grid is listed.")
        self.chk_grid_target.setChecked(self.s.target_from_grids)
        self.chk_grid_target.toggled.connect(lambda v: self._set("target_from_grids", bool(v)))
        f.addRow(self.chk_grid_target)
        self.sp_target = self._int(self.s.daily_target, 1, 100000, lambda v: self._set("daily_target", v))
        f.addRow("Target without grids", self.sp_target)
        self.cb_counts = QComboBox()
        self.cb_counts.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.cb_counts.setMinimumContentsLength(12)
        for key, label in TARGETS:
            self.cb_counts.addItem(label, key)
        self.cb_counts.setCurrentIndex(max(0, self.cb_counts.findData(self.s.target_counts)))
        self.cb_counts.currentIndexChanged.connect(lambda *_: self._set("target_counts", self.cb_counts.currentData()))
        f.addRow("The target counts", self.cb_counts)
        self.sp_grids = self._int(self.s.grid_target, 0, 1000, lambda v: self._set("grid_target", v))
        self.sp_grids.setSpecialValueText("no target")
        f.addRow("Grids per day", self.sp_grids)
        self.chk_live = QCheckBox("Live checks while I edit")
        self.chk_live.setToolTip("Problems in the buildings and roads you edit appear in the list by themselves")
        self.chk_live.setChecked(self.s.live_check)
        self.chk_live.toggled.connect(lambda v: self._set("live_check", v))
        f.addRow(self.chk_live)
        lay.addWidget(you)

        # ---------------------------------------------------------- your edit log
        lg = QGroupBox("Your edit log")
        lf = QVBoxLayout(lg)
        self.lbl_log = QLabel()
        self.lbl_log.setWordWrap(True)
        self.lbl_log.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lf.addWidget(self.lbl_log)
        row = QHBoxLayout()
        self.btn_log_folder = QPushButton("Keep it in a folder…")
        self.btn_log_folder.setToolTip("A USB stick or a shared drive you can open on every computer you work on. "
                                       "Your saved edits, your count and these settings go on from there.")
        self.btn_log_folder.clicked.connect(self._choose_log_folder)
        self.btn_log_here = QPushButton("Back to this computer")
        self.btn_log_here.clicked.connect(lambda *_: (self.dock.use_log_file(""), self._show_log()))
        row.addWidget(self.btn_log_folder)
        row.addWidget(self.btn_log_here)
        row.addStretch(1)
        lf.addLayout(row)
        note = QLabel("Moving to another computer: choose the same folder there and your count continues. Nothing is "
                      "lost when you switch: both logs are added together. The file holds no geometry or coordinates. "
                      "Horus never adds fields to your layers and never saves your edits for you.")
        note.setWordWrap(True)
        note.setStyleSheet("color: gray;")
        lf.addWidget(note)
        lay.addWidget(lg)
        self._show_log()

        # ---------------------------------------------------------- your grids
        gb = QGroupBox("Your grids")
        g = QFormLayout(gb)
        grid = dock.grid()
        auto_id, auto_date, auto_count = dock.grid_fields()
        self.cb_id = QgsFieldComboBox()
        self.cb_date = QgsFieldComboBox()
        self.cb_count = QgsFieldComboBox()
        for combo, attr, auto in ((self.cb_id, "grid_id_field", auto_id), (self.cb_date, "grid_date_field", auto_date),
                                  (self.cb_count, "grid_count_field", auto_count)):
            combo.setAllowEmptyFieldName(True)
            combo.setLayer(grid)
            combo.setField(getattr(self.s, attr) or auto)  # what Horus found, filled in for you
            combo.setToolTip("Found from the grid layer's field names and values. Change it only if it's wrong.")
            combo.fieldChanged.connect(lambda name, a=attr: self._set(a, name))
        g.addRow("Grid ID field", self.cb_id)
        g.addRow("Date field", self.cb_date)
        g.addRow("Buildings count field", self.cb_count)
        self.sp_hours = self._dbl(self.s.grid_hours, 1, 240, 1, " h", lambda v: self._set("grid_hours", float(v)), 0)
        g.addRow("A grid expires after", self.sp_hours)
        hint = QLabel("Horus fills these in when you choose your grid layer, from the field names (id, no, grid… date, "
                      "تاريخ… buildings, count, عدد…) and the values. A date without a time starts at midnight. "
                      "Without a count field Horus counts the buildings inside each grid.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: gray;")
        g.addRow(hint)
        lay.addWidget(gb)

        # ---------------------------------------------------------- checks
        ck = QGroupBox("Which problems to look for")
        cl = QVBoxLayout(ck)
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setMinimumHeight(220)
        from .dock import severity_icon

        for title, defs in (("Buildings", BUILDING_CHECKS), ("Roads", ROAD_CHECKS)):
            top = QTreeWidgetItem([title])
            top.setFlags(top.flags() | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsAutoTristate)
            self.tree.addTopLevelItem(top)
            for d in defs:
                it = QTreeWidgetItem([d.title])
                it.setIcon(0, severity_icon(d.severity))
                it.setData(0, Qt.ItemDataRole.UserRole, d.key)
                it.setToolTip(0, d.why)
                it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                it.setCheckState(0, Qt.CheckState.Checked if d.key in self.s.enabled_checks else Qt.CheckState.Unchecked)
                top.addChild(it)
            top.setExpanded(True)
        self.tree.itemChanged.connect(self._check_toggled)
        cl.addWidget(self.tree)
        lay.addWidget(ck)

        # ---------------------------------------------------------- thresholds
        self.spins = {}
        groups = {}
        for attr, label, lo, hi, step, dec, group in SETTING_SPECS:
            if group not in groups:
                box = QGroupBox(group)
                box.setCheckable(False)
                groups[group] = QFormLayout(box)
                lay.addWidget(box)
            sp = self._dbl(getattr(self.s, attr), lo, hi, step, "", lambda v, a=attr: self._set(a, float(v)), dec)
            lbl = QLabel(label)
            lbl.setWordWrap(True)
            groups[group].addRow(lbl, sp)
            self.spins[attr] = sp

        # ---------------------------------------------------------- reference buildings
        rb = QGroupBox("Reference buildings (Google + Microsoft)")
        rf = QFormLayout(rb)
        self.chk_reference = QCheckBox("Allow Horus to download reference buildings")
        self.chk_reference.setChecked(bool(self.s.reference_allowed))
        self.chk_reference.toggled.connect(lambda v: self._set("reference_allowed", bool(v)))
        if network_forbidden():
            self.chk_reference.setChecked(False)
            self.chk_reference.setEnabled(False)
            self.chk_reference.setToolTip("Switched off by your organisation (HORUS_QC_NO_NETWORK)")
        rf.addRow(self.chk_reference)
        self.sp_confidence = self._dbl(self.s.reference_min_confidence, 0.5, 1.0, 0.05, "",
                                       lambda v: self._set("reference_min_confidence", float(v)), 2)
        rf.addRow("Show Google's footprints from confidence", self.sp_confidence)
        ref_note = QLabel("This is the only thing Horus downloads. Off: the Reference buildings button is hidden and "
                          "Horus never goes online. An organisation can switch it off for everyone with the "
                          "environment variable HORUS_QC_NO_NETWORK=1.")
        ref_note.setWordWrap(True)
        ref_note.setStyleSheet("color: gray;")
        rf.addRow(ref_note)
        lay.addWidget(rb)
        lay.addStretch(1)

        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        reset = bb.addButton("Reset to defaults", QDialogButtonBox.ButtonRole.ResetRole)
        reset.clicked.connect(self._reset)
        bb.rejected.connect(self.close)
        bb.accepted.connect(self.close)
        outer.addWidget(bb)

    # ---------------------------------------------------------- helpers
    def _show_log(self):
        here = not self.dock.log_file() or self.dock.store.path == default_path()
        self.lbl_log.setText("Kept on this computer." if here else
                             "Kept in <b>%s</b>" % html.escape(os.path.dirname(self.dock.store.path)))
        self.btn_log_here.setEnabled(not here)

    def _choose_log_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Keep your edit log in", os.path.dirname(self.dock.store.path))
        if folder:
            before = self.dock.settings
            self.dock.use_log_file(log_file_in(folder, self.s.editor))
            if self.dock.settings is not before:  # a log from another computer brought its settings
                self.close()
                return
            self._show_log()

    def _int(self, value, lo, hi, cb):
        sp = QSpinBox()
        sp.setRange(lo, hi)
        sp.setValue(int(value))
        sp.valueChanged.connect(cb)
        return sp

    def _dbl(self, value, lo, hi, step, suffix, cb, decimals=2):
        sp = QDoubleSpinBox()
        sp.setRange(lo, hi)
        sp.setSingleStep(step)
        sp.setDecimals(decimals)
        sp.setSuffix(suffix)
        sp.setValue(float(value))
        sp.valueChanged.connect(cb)
        return sp

    def _set(self, name, value):
        setattr(self.s, name, value)
        self.s.save()
        self.dock.refresh()

    def _check_toggled(self, item, _col):
        key = item.data(0, Qt.ItemDataRole.UserRole)
        if not key:
            return
        if item.checkState(0) == Qt.CheckState.Checked:
            self.s.enabled_checks.add(key)
        else:
            self.s.enabled_checks.discard(key)
        self.s.save()

    def _reset(self):
        d = QcSettings()
        for attr, sp in self.spins.items():
            sp.setValue(getattr(d, attr))
        self.chk_live.setChecked(d.live_check)
        self.sp_target.setValue(d.daily_target)
        self.chk_grid_target.setChecked(d.target_from_grids)
        self.sp_grids.setValue(d.grid_target)
        self.sp_hours.setValue(d.grid_hours)
        self.cb_id.setField(d.grid_id_field)
        self.cb_date.setField(d.grid_date_field)
        self.cb_count.setField(d.grid_count_field)
        self.cb_counts.setCurrentIndex(max(0, self.cb_counts.findData(d.target_counts)))
        if self.chk_reference.isEnabled():
            self.chk_reference.setChecked(d.reference_allowed)
        self.sp_confidence.setValue(d.reference_min_confidence)
