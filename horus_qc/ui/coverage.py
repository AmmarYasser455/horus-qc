"""An opt-in, per-grid record of areas displayed at inspection scale."""

import hashlib

from qgis.PyQt.QtCore import QPointF, QRectF, QSettings, Qt, QTimer, pyqtSignal
from qgis.PyQt.QtGui import QColor, QPainter, QPainterPath, QPen, QPolygonF, QTransform
from qgis.PyQt.QtWidgets import (
    QCheckBox, QComboBox, QFrame, QHBoxLayout, QLabel, QMessageBox, QProgressBar, QPushButton,
    QSizePolicy, QSlider, QVBoxLayout, QWidget,
)
from qgis.core import QgsGeometry, QgsPointXY

from ..core.coverage import Coverage
from ..core.geomutils import transformer
from ..core.grids import cell_label, start_of
from ..core.settings import PREFIX
from ..core.store import key_of, layer_identity
from .coverage_overlay import COLORS, CoverageOverlay, polygon_path
from .markers import zoom_to

PREF = PREFIX + "coverage/"
DWELL_MS = 1000
SCALES = (200, 250, 500, 750, 1000, 1500, 2000, 2500, 5000)
LABELS = ("Unseen", "Partial", "Viewed")
PRIMARY = """
QPushButton { background: #08786b; color: white; font-weight: bold;
              padding: 7px 12px; border: 1px solid #066e63; border-radius: 6px; }
QPushButton:hover { background: #096759; }
QPushButton:pressed { background: #064f47; }
QPushButton:disabled { background: #e4ebee; color: #637580; border-color: #d3dfe4; }
"""


class MiniMap(QWidget):
    """Fit the selected grid with a margin. The viewport is drawn in the grid's metric CRS."""

    jump = pyqtSignal(int)

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(156)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMouseTracking(True)
        self.setAccessibleName("Grid coverage map")
        self.model = None
        self.paths = []
        self.view = QPainterPath()
        self.hover = -1

    def load(self, model):
        self.model = model
        self.paths = [polygon_path(g) for g in model.tiles] if model else []
        self.hover = -1
        self.view = QPainterPath()
        self.unsetCursor()
        self.setToolTip("")
        self.update()

    def set_view(self, footprint):
        self.view = polygon_path(footprint) if footprint is not None else QPainterPath()
        self.update()

    def _fit(self):
        box = self.model.shape.boundingBox()
        scale = min((self.width() - 66) / box.width(), (self.height() - 32) / box.height())
        tx = QTransform()
        tx.translate(self.width() / 2, self.height() / 2)
        tx.scale(scale, -scale)
        tx.translate(-box.center().x(), -box.center().y())
        return tx

    def _hit(self, event):
        if not self.model:
            return -1
        pos = event.position() if hasattr(event, "position") else event.localPos()
        pt = self._fit().inverted()[0].map(pos)
        return next((i for i, path in enumerate(self.paths) if path.contains(pt)), -1)

    def mouseMoveEvent(self, event):
        index = self._hit(event)
        if index != self.hover:
            self.hover = index
            if index >= 0:
                self.setCursor(Qt.CursorShape.PointingHandCursor)
                self.setToolTip("%s · Click to zoom here" % LABELS[self.model.states[index]])
            else:
                self.unsetCursor()
                self.setToolTip("")
            self.update()

    def leaveEvent(self, event):
        self.hover = -1
        self.update()

    def mousePressEvent(self, event):
        index = self._hit(event)
        if index >= 0 and event.button() == Qt.MouseButton.LeftButton:
            self.jump.emit(index)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        frame = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        painter.setPen(QPen(QColor("#cddce2"), 1))
        painter.setBrush(QColor("#f3f7f9"))
        painter.drawRoundedRect(frame, 9, 9)
        if not self.model:
            painter.setPen(QColor("#435c69"))
            painter.drawText(frame, Qt.AlignmentFlag.AlignCenter, "Select one grid to see its coverage")
            return
        painter.setClipRect(frame.adjusted(3, 3, -3, -3))
        tx = self._fit()
        painter.setPen(QPen(QColor("#cddce2"), 2))
        for x in range(12, self.width(), 16):
            for y in range(12, self.height(), 16):
                painter.drawPoint(x, y)
        for i, path in enumerate(self.paths):
            shape = tx.map(path)
            state = self.model.states[i]
            color = QColor(COLORS[state])
            painter.setPen(QPen(QColor("#ffffff"), 1.6))
            painter.setBrush(color.lighter(133 if state == 0 else 110))
            painter.drawPath(shape)
            # A dot and a slash keep the red / amber / teal states distinguishable.
            box = shape.boundingRect()
            centre = box.center()
            if state != 2 and min(box.width(), box.height()) > 10 and shape.contains(centre):
                painter.setPen(QPen(color.darker(140), 1.8))
                if state == 0:
                    painter.drawEllipse(centre, 1.3, 1.3)
                else:
                    painter.drawLine(centre + QPointF(-2, 2), centre + QPointF(2, -2))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if self.hover >= 0:
            painter.setPen(QPen(QColor("#1a3444"), 2))
            painter.drawPath(tx.map(self.paths[self.hover]))
        # The outline disappears when the entire mini map fits inside the current view.
        if not self.view.isEmpty():
            viewport = tx.map(self.view)
            if not viewport.contains(frame):
                painter.setPen(QPen(QColor("#ffffff"), 4))
                painter.drawPath(viewport)
                painter.setPen(QPen(QColor("#142f49"), 2))
                painter.drawPath(viewport)
        painter.setPen(QColor("#435c69"))
        painter.drawText(QRectF(self.width() - 31, 8, 25, 19), Qt.AlignmentFlag.AlignCenter, "N")
        painter.setBrush(QColor("#435c69"))
        x = self.width() - 19
        painter.drawPolygon(QPolygonF([QPointF(x, 29), QPointF(x - 4, 40), QPointF(x, 38), QPointF(x + 4, 40)]))


class CoveragePanel(QWidget):
    """Follow the grid selection while the panel is open, including on the other Horus tabs."""

    def __init__(self, dock):
        super().__init__()
        self.dock, self.canvas = dock, dock.canvas
        self.model = self.key = None
        self.overlay = CoverageOverlay(self.canvas)
        self.ready = False
        self._closed = False
        self._shown = dock.isVisible()
        self._cursor = -1
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.setInterval(DWELL_MS)
        self.timer.timeout.connect(self.record)
        self._build()
        self.wiring = [(self.canvas.extentsChanged, self.moved), (self.canvas.rotationChanged, self.moved),
                       (self.canvas.destinationCrsChanged, self._projection),
                       (self.canvas.renderStarting, self.timer.stop),
                       (self.canvas.mapCanvasRefreshed, self.moved),
                       (dock.visibilityChanged, self._visible), (dock.tabs.currentChanged, self._tab)]
        for signal, slot in self.wiring:
            signal.connect(slot)

    def _build(self):
        layout = QVBoxLayout(self)
        layout.setSpacing(9)
        header = QHBoxLayout()
        self.title = QLabel("Grid coverage")
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        self.title.setStyleSheet("font-size: 13pt; font-weight: bold")
        self.title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        header.addWidget(self.title, 1)
        self.track = QPushButton("Start tracking")
        self.track.setToolTip("Tracks the selected grid across Horus tabs. Hiding Horus suspends tracking.")
        self.track.setCheckable(True)
        self.track.setStyleSheet(PRIMARY)
        self.track.toggled.connect(self._toggle)
        header.addWidget(self.track)
        layout.addLayout(header)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.choose = QPushButton("Choose a grid in Edit log →")
        self.choose.clicked.connect(lambda: self.dock.tabs.setCurrentIndex(1 if self.dock.grid() else 0))
        layout.addWidget(self.choose)

        summary = QFrame()
        summary.setObjectName("coverageSummary")
        summary.setStyleSheet("#coverageSummary {background:#e8f5f1; border-radius:8px;} "
                              "#coverageSummary QLabel {color:#124d47; background:transparent;}")
        card = QVBoxLayout(summary)
        line = QHBoxLayout()
        summary.setToolTip("The percentage includes partially viewed areas. Full tiles have every sample in view.")
        self.readout = QLabel()
        self.readout.setStyleSheet("font-size:16pt; font-weight:bold;")
        line.addWidget(self.readout)
        self.count = QLabel()
        line.addWidget(self.count, 1, Qt.AlignmentFlag.AlignRight)
        card.addLayout(line)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(8)
        self.bar.setStyleSheet("QProgressBar {border:0; border-radius:4px; background:#c4e3da;}"
                               "QProgressBar::chunk {border-radius:4px; background:#118774;}")
        card.addWidget(self.bar)
        layout.addWidget(summary)

        self.mini = MiniMap()
        self.mini.jump.connect(self.go)
        layout.addWidget(self.mini, 1)
        legend = QHBoxLayout()
        self.labels = []
        for i, name in enumerate(LABELS):
            swatch = QLabel()
            swatch.setFixedSize(11, 11)
            swatch.setStyleSheet("background:%s; border-radius:3px" % COLORS[i])
            legend.addWidget(swatch)
            label = QLabel(name)
            self.labels.append(label)
            legend.addWidget(label)
            if i < 2:
                legend.addStretch()
        layout.addLayout(legend)
        tip = QLabel("Click a tile to zoom in. The outline shows the current map view.")
        tip.setWordWrap(True)
        layout.addWidget(tip)
        nav = QHBoxLayout()
        self.next = QPushButton("Next unseen area →")
        self.next.setStyleSheet(PRIMARY)
        self.next.clicked.connect(self.next_area)
        nav.addWidget(self.next, 1)
        self.fit = QPushButton("Fit grid")
        self.fit.clicked.connect(self.fit_grid)
        nav.addWidget(self.fit)
        layout.addLayout(nav)

        controls = QHBoxLayout()
        self.show_map = QCheckBox("Map overlay")
        self.show_map.setChecked(QSettings().value(PREF + "overlay", True, type=bool))
        self.show_map.toggled.connect(lambda on: QSettings().setValue(PREF + "overlay", on))
        self.show_map.toggled.connect(self._draw)
        controls.addWidget(self.show_map)
        controls.addStretch()
        controls.addWidget(QLabel("Opacity"))
        self.opacity = QSlider(Qt.Orientation.Horizontal)
        self.opacity.setAccessibleName("Map overlay opacity")
        self.opacity.setRange(5, 65)
        self.opacity.setValue(QSettings().value(PREF + "opacity", 22, type=int))
        self.opacity.setMaximumWidth(130)
        self.opacity.setMinimumWidth(60)
        self.opacity.valueChanged.connect(self._opacity)
        controls.addWidget(self.opacity)
        self.level = QLabel("%d%%" % self.opacity.value())
        controls.addWidget(self.level)
        layout.addLayout(controls)
        options = QHBoxLayout()
        options.addWidget(QLabel("Count views at"))
        self.scale = QComboBox()
        for n in SCALES:
            self.scale.addItem("1:%s" % format(n, ","), n)
        idx = self.scale.findData(QSettings().value(PREF + "scale", 1000, type=int))
        self.scale.setCurrentIndex(idx if idx >= 0 else SCALES.index(1000))
        self.scale.currentIndexChanged.connect(self._scale)
        options.addWidget(self.scale)
        options.addWidget(QLabel("or closer"))
        options.addStretch()
        self.reset = QPushButton("Reset…")
        self.reset.clicked.connect(self.reset_grid)
        options.addWidget(self.reset)
        layout.addLayout(options)
        note = QLabel("Coverage estimates what was on screen for at least one second. "
                      "Only you can mark a grid done.")
        note.setWordWrap(True)
        layout.addWidget(note)
        self._summary()

    def _visible(self, visible):
        self._shown = visible
        self._draw()
        self.moved()

    def _tab(self, *_):
        if self.dock.tabs.currentWidget() is self:
            self.ready = True
            self.sync()
        self._draw()

    def sync(self):
        """Resolve the same selected feature as Your grids, never the first of several selections."""
        if not self.ready or self._closed:
            return
        grid = self.dock.grid()
        if grid is None or grid.selectedFeatureCount() != 1:
            self._empty("Choose the Grid layer on Check first." if grid is None else
                        "Double-click a row in Your grids or select one grid on the map.")
            return
        feature = grid.getFeature(grid.selectedFeatureIds()[0])
        if not feature.hasGeometry():
            self._empty("This grid has no boundary. Choose another grid.")
            return
        id_field, date_field, _ = self.dock.grid_fields()
        label = cell_label(feature, id_field)
        assigned = start_of(feature.attribute(date_field)) if date_field else None
        geom = feature.geometry()
        identity = (layer_identity(grid), key_of(feature, grid.primaryKeyAttributes()), label,
                    str(assigned), grid.crs().authid())
        key = PREF + "grids/" + hashlib.sha256(repr(identity).encode() + bytes(geom.asWkb())).hexdigest()
        if self.key == key:
            return
        self.timer.stop()
        try:
            model = Coverage(geom, grid.crs())
            model.restore(QSettings().value(key, "", type=str))
        except Exception:
            self._empty("Cannot map this grid. Check its boundary and coordinate system.")
            return
        self.model, self.key = model, key
        self._cursor = -1
        self.title.setText("Grid " + label)
        self.title.setToolTip(self.title.text())
        self.mini.load(model)
        self._summary()
        self._draw()
        self.moved()

    def _empty(self, message):
        self.timer.stop()
        self.model = self.key = None
        self.title.setText("Grid coverage")
        self.title.setToolTip("")
        self.status.setText(message)
        self.mini.load(None)
        self._summary()
        self._draw()

    def _summary(self):
        m = self.model
        states = m.states if m else []
        self.choose.setVisible(m is None)
        if m is None:
            self.choose.setText("Choose a grid in Edit log →" if self.dock.grid() else "Choose a grid layer on Check →")
        self.track.setEnabled(m is not None or self.track.isChecked())
        self.fit.setEnabled(m is not None)
        self.next.setEnabled(bool(m and m.percent < 100))
        self.reset.setEnabled(any(states))
        self.readout.setText("%d%% viewed" % m.percent if m else "—")
        self.bar.setValue(m.percent if m else 0)
        self.count.setText("%d / %d full tiles" % (states.count(2), len(states)) if m else "No grid")
        for i, label in enumerate(self.labels):
            label.setText("%s  %d" % (LABELS[i], states.count(i)))
        self.mini.update()
        self._tab_progress()

    def _tab_progress(self):
        index = self.dock.tabs.indexOf(self)
        if index >= 0:
            value = " · %d%%" % self.model.percent if self.track.isChecked() and self.model else ""
            self.dock.tabs.setTabText(index, "3  Coverage" + value)

    def _draw(self, *_):
        self.opacity.setEnabled(self.show_map.isChecked())
        if self._closed:
            return
        if self.model and self._shown and self.show_map.isChecked() and (
                self.track.isChecked() or self.dock.tabs.currentWidget() is self):
            self.overlay.show(self.model, self.opacity.value())
        else:
            self.overlay.clear()

    def _opacity(self, value):
        self.level.setText("%d%%" % value)
        QSettings().setValue(PREF + "opacity", value)
        self._draw()

    def _scale(self, *_):
        QSettings().setValue(PREF + "scale", self.scale.currentData())
        self.moved()

    def _toggle(self, active):
        self.track.setText("Pause tracking" if active else "Start tracking")
        self._tab_progress()
        self._draw()
        self.moved()

    def _projection(self, *_):
        self._draw()
        self.moved()

    def _view(self):
        settings = self.canvas.mapSettings()
        points = [QgsPointXY(p.x(), p.y()) for p in settings.visiblePolygon()]
        if len(points) < 3:
            return None
        if points[-1] != points[0]:
            points.append(points[0])
        try:
            return transformer(settings.destinationCrs(), self.model.crs)(QgsGeometry.fromPolygonXY([points]))
        except Exception:
            return None

    def _eligible(self):
        return (self.model and not self._closed and self._shown and self.track.isChecked()
                and self.canvas.isVisible() and not self.canvas.window().isMinimized()
                and self.canvas.renderFlag() and not self.canvas.isFrozen()
                and 0 < self.canvas.scale() <= self.scale.currentData() * 1.0001)

    def moved(self, *_):
        self.timer.stop()
        if self._closed or not self.model or not self._shown:
            return
        view = self._view()
        self.mini.set_view(view)
        if self.model.percent == 100:
            message = "All sampled areas have been on screen."
        elif not self.track.isChecked():
            message = "Tracking is off. Start to record views across all Horus tabs."
        elif not view or not self.model.shape.intersects(view):
            message = "Outside this grid. Choose Next unseen area to return."
        elif self.canvas.scale() > self.scale.currentData() * 1.0001:
            message = "Zoom in to %s or closer to record coverage." % self.scale.currentText()
        elif self._eligible():
            message = "Tracking at 1:%s · Hold the view for one second." % format(round(self.canvas.scale()), ",")
            if not self.canvas.isDrawing():
                self.timer.start()
        else:
            message = "Waiting for map rendering."
        self.status.setText(message)

    def record(self):
        if not self._eligible() or self.canvas.isDrawing():
            return
        view = self._view()
        if view and self.model.visit(view, self.model.crs):
            QSettings().setValue(self.key, self.model.dump())
            self._summary()
            self._draw()
        if self.model.percent == 100:
            self.status.setText("All sampled areas have been on screen.")
        elif view and self.model.shape.intersects(view):
            self.status.setText("View recorded · Pan to continue or choose the next area.")

    def next_area(self):
        if not self.model:
            return
        states = self.model.states
        # Cycle even while paused. Visit untouched tiles first, then fill partial tiles.
        for state in (0, 1):
            for step in range(1, len(states) + 1):
                index = (self._cursor + step) % len(states)
                if states[index] == state:
                    self.go(index)
                    return

    def go(self, index):
        if not self.model:
            return
        target = QgsGeometry.fromPointXY(self.model.target(index))
        try:
            point = transformer(self.model.crs, self.canvas.mapSettings().destinationCrs())(target)
        except Exception:
            self.dock.push("Could not locate this tile in the map coordinate system.", 1)
            return
        self._cursor = index
        self.canvas.setCenter(point.asPoint())
        if self.canvas.scale() > self.scale.currentData():
            self.canvas.zoomScale(self.scale.currentData() * 0.9)
        self.canvas.refresh()

    def fit_grid(self):
        if self.model:
            zoom_to(self.canvas, self.model.shape, self.model.crs)

    def reset_grid(self):
        model = self.model
        if not model:
            return
        answer = QMessageBox.question(self, "Reset coverage",
                                      "Clear viewed areas for this grid and pause tracking? "
                                      "Saved edits and grid completion stay unchanged.")
        if answer == QMessageBox.StandardButton.Yes and self.model is model:
            self.track.setChecked(False)
            self._cursor = -1
            self.model.reset()
            QSettings().remove(self.key)
            self._summary()
            self._draw()
            self.moved()

    def cleanup(self):
        self._closed = True
        self.timer.stop()
        for signal, slot in self.wiring:
            try:
                signal.disconnect(slot)
            except (TypeError, RuntimeError):
                pass
        self.overlay.cleanup()
