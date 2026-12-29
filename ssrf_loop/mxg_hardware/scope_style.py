"""The scope window's look (from fastrf's gui_style.py): colours, fonts, the wrapping top bar, plot styling, the mouse
readout and the bin steps. Light, or dark (ssRF-beta run_loop's colours) with SCOPE_THEME=dark."""
import os

import numpy as np
import pyqtgraph as pg
from PyQt6.QtCore import QEvent, QObject, QPoint, QRect, QSize, Qt
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (QAbstractItemView, QAbstractSpinBox, QApplication, QComboBox, QDoubleSpinBox, QHBoxLayout,
                             QLabel, QLayout, QLineEdit, QWidget)



def _dark():
    return os.environ.get("SCOPE_THEME", "").strip().lower() == "dark"


DARK = _dark()
AXIS_LABEL, TICK_PT = "15pt", 14
PROGRAM_ORANGE = "#E5A93C"  # ssRF-beta's program line
if DARK:  # ssRF-beta run_loop (ssrf_loop/gui/qss.py): window #14171C, panels #1C2028, borders #2C323E
    BG, PANEL, BORDER, ACCENT = "#14171C", "#1C2028", "#2C323E", "#4C8DFF"
    DRIVE_COLOR, LINE_COLOR = "#F87171", "#4C8DFF"
    SURFACE, INK, INK_2 = PANEL, "#E6E9EF", "#949DB0"
    PROFILE_BLUE, MEASURE_PURPLE = "#60A5FA", "#A78BFA"
    COMMAND_SLATE = "#94A3B8"
    PLOT_SURFACE = PANEL
    ON_COLOR, WARN_COLOR, FAIL_COLOR = "#3FB67A", "#E5A93C", "#F87171"
    ON_FILL, ON_DISABLED, OFF_FILL, OFF_BORDER = "#1a8f5a", "#2f5a45", PANEL, "#4a5262"
    TIP_FILL, TIP_BORDER = (28, 32, 40, 235), "#4a5262"
    DENSITY = [(20, 23, 28, 0), (45, 65, 120, 255), (76, 141, 255, 255), (167, 139, 250, 255)]
else:
    BG, PANEL, BORDER, ACCENT = "", "", "#cbd5e1", "#2563eb"
    DRIVE_COLOR, LINE_COLOR = "#d04040", "#2a78d6"
    SURFACE, INK, INK_2 = "#fcfcfb", "#0b0b0b", "#52514e"
    PROFILE_BLUE, MEASURE_PURPLE = "#2563eb", "#7138e8"
    COMMAND_SLATE = "#475569"
    PLOT_SURFACE = "#f8fafc"
    ON_COLOR, WARN_COLOR, FAIL_COLOR = "#1a8f5a", "#9a6700", "#c62828"
    ON_FILL, ON_DISABLED, OFF_FILL, OFF_BORDER = ON_COLOR, "#9fbfae", "#f1f1ef", "#9a9a96"
    TIP_FILL, TIP_BORDER = (255, 255, 255, 230), "#8a93a3"
    DENSITY = [(255, 255, 255, 0), (191, 210, 255, 255), (37, 99, 235, 255), (113, 56, 232, 255)]
AXIS_STYLE = {"font-size": AXIS_LABEL, **({"color": INK} if DARK else {})}  # axis titles: setLabel(..., **AXIS_STYLE)
OFF_STYLE = (f"QPushButton {{ font-size: 13pt; font-weight: 700; padding: 7px 18px; border: 1px solid {OFF_BORDER};"
             f" border-radius: 4px; background: {OFF_FILL};{f' color: {INK};' if DARK else ''} }}")
ON_STYLE = (f"QPushButton {{ background: {ON_FILL}; color: white; font-size: 13pt; font-weight: 700;"
            f" border: 1px solid {ON_FILL}; border-radius: 4px; padding: 7px 18px; }}"
            f" QPushButton:disabled {{ background: {ON_DISABLED}; color: white; }}")
FRAMED = (f"QGroupBox {{ font-weight: 600; border: 1px solid {BORDER}; border-radius: 8px; margin-top: 12px; "
          "padding-top: 8px; } QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 5px; }")
# the whole application in dark mode, as run_loop's APP_QSS (light mode: the system's own look)
APP_QSS = "" if not DARK else f"""
QMainWindow, QWidget {{ background: {BG}; color: {INK}; }}
QGroupBox {{ background: {PANEL}; color: {INK}; border: 1px solid {BORDER}; }}
QGroupBox::title {{ color: {INK_2}; }}
QLabel, QCheckBox {{ background: transparent; color: {INK}; }}
QPushButton, QSpinBox, QDoubleSpinBox, QLineEdit, QComboBox {{
    background: {PANEL}; color: {INK}; border: 1px solid {BORDER}; padding: 4px 8px; }}
QPushButton:hover, QSpinBox:hover, QDoubleSpinBox:hover, QLineEdit:hover, QComboBox:hover {{ border-color: {ACCENT}; }}
QPushButton:checked {{ border-color: {ACCENT}; color: {ACCENT}; }}
QPushButton:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled, QComboBox:disabled, QCheckBox:disabled,
QLineEdit:disabled {{ color: #6b7385; }}
QComboBox::drop-down {{ border: none; width: 20px; }}
QComboBox QAbstractItemView {{ background: {PANEL}; color: {INK}; border: 1px solid {BORDER};
    selection-background-color: {ACCENT}; selection-color: {BG}; }}
QCheckBox::indicator {{ width: 14px; height: 14px; border: 1px solid #4a5262; background: {BG}; }}
QCheckBox::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT}; }}
QTableWidget, QTableView, QPlainTextEdit, QTextEdit {{ background: {PANEL}; color: {INK}; border: 1px solid {BORDER};
    gridline-color: {BORDER}; selection-background-color: {ACCENT}; selection-color: {BG}; }}
QHeaderView::section {{ background: {BG}; color: {INK_2}; border: 1px solid {BORDER}; padding: 3px 6px; }}
QTableCornerButton::section {{ background: {BG}; border: 1px solid {BORDER}; }}
QTabWidget::pane {{ background: {PANEL}; border: 1px solid {BORDER}; top: -1px; }}
QTabBar::tab {{ background: {BG}; color: {INK_2}; border: 1px solid {BORDER}; border-bottom: none; padding: 6px 16px;
    margin-right: 2px; }}
QTabBar::tab:selected {{ background: {PANEL}; color: {INK}; border-bottom: 2px solid {ACCENT}; }}
QSplitter::handle {{ background: {BORDER}; }}
QScrollBar {{ background: {BG}; }}
QScrollBar::handle {{ background: #3a4150; border-radius: 3px; }}
QAbstractSpinBox {{ padding-right: 20px; }}
QAbstractSpinBox::up-button, QAbstractSpinBox::down-button {{ subcontrol-origin: border; width: 18px;
    background: #262B35; border-left: 1px solid {BORDER}; }}
QAbstractSpinBox::up-button {{ subcontrol-position: top right; border-bottom: 1px solid {BORDER}; }}
QAbstractSpinBox::down-button {{ subcontrol-position: bottom right; }}
QAbstractSpinBox::up-button:hover, QAbstractSpinBox::down-button:hover {{ background: #33507F; }}
QAbstractSpinBox::up-arrow {{ image: url(@ARROWS@/up.png); width: 9px; height: 9px; }}
QAbstractSpinBox::down-arrow, QComboBox::down-arrow {{ image: url(@ARROWS@/down.png); width: 9px; height: 9px; }}
QAbstractSpinBox::up-arrow:disabled {{ image: url(@ARROWS@/up_off.png); }}
QAbstractSpinBox::down-arrow:disabled, QComboBox::down-arrow:disabled {{ image: url(@ARROWS@/down_off.png); }}
QCheckBox::indicator:checked {{ image: url(@ARROWS@/check.png); }}
QToolTip {{ background: {PANEL}; color: {INK}; border: 1px solid {BORDER}; }}
QMenu {{ background: {PANEL}; color: {INK}; border: 1px solid {BORDER}; }}
QMenu::item:selected {{ background: {ACCENT}; color: {BG}; }}
"""


def _arrow_files():
    """Dark mode's arrows and check mark, drawn once into a temporary folder (the style sheet needs image files)."""
    import tempfile
    from PyQt6.QtCore import QPointF
    from PyQt6.QtGui import QColor, QPainter, QPen, QPixmap, QPolygonF
    folder = os.path.join(tempfile.gettempdir(), "ssrf_scope_theme")
    os.makedirs(folder, exist_ok=True)
    shapes = {"up": [(1, 13), (8, 4), (15, 13)], "down": [(1, 4), (8, 13), (15, 4)]}
    for name, colour in (("", INK), ("_off", "#5c6475")):
        for kind, pts in shapes.items():
            pix = QPixmap(16, 16)
            pix.fill(QColor(0, 0, 0, 0))
            paint = QPainter(pix)
            paint.setRenderHint(QPainter.RenderHint.Antialiasing)
            paint.setPen(Qt.PenStyle.NoPen)
            paint.setBrush(QColor(colour))
            paint.drawPolygon(QPolygonF([QPointF(x, y) for x, y in pts]))
            paint.end()
            pix.save(os.path.join(folder, f"{kind}{name}.png"))
    pix = QPixmap(16, 16)
    pix.fill(QColor(0, 0, 0, 0))
    paint = QPainter(pix)
    paint.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor(BG))
    pen.setWidthF(2.4)
    paint.setPen(pen)
    paint.drawPolyline(QPolygonF([QPointF(3, 8.5), QPointF(6.5, 12), QPointF(13, 4.5)]))
    paint.end()
    pix.save(os.path.join(folder, "check.png"))
    return folder.replace("\\", "/")


INPUTS = (QAbstractSpinBox, QComboBox, QLineEdit)


def _input_of(w):
    """The entry box w belongs to (a spin box's own line edit counts as the spin box), or None."""
    while w is not None:
        if isinstance(w, INPUTS) or isinstance(w, QAbstractItemView):
            return w
        w = w.parentWidget()
    return None


class InputGuard(QObject):
    """An entry box changes only when it was clicked: the mouse wheel over a box that is not being edited is left to
    the window (and the plots), and a click anywhere else ends the editing (what was typed is kept)."""

    def eventFilter(self, obj, ev):
        kind = ev.type()
        if kind == QEvent.Type.Wheel and isinstance(obj, QWidget):
            box = _input_of(obj)
            if isinstance(box, (QAbstractSpinBox, QComboBox)) and not box.hasFocus() and not (
                    box.lineEdit() is not None and box.lineEdit().hasFocus() if isinstance(box, QComboBox) else False):
                inner = box.findChild(QLineEdit)
                if inner is None or not inner.hasFocus():
                    ev.ignore()
                    return True
        elif kind == QEvent.Type.MouseButtonPress and isinstance(obj, QWidget) and obj.isWindow() is False:
            focused = QApplication.focusWidget()
            if focused is not None and _input_of(focused) is not None and _input_of(obj) is None:
                focused.clearFocus()
        return False


def guard_inputs(app):
    """Entry boxes change only when clicked (InputGuard); spin and combo boxes take focus on a click, not the wheel."""
    app._input_guard = InputGuard(app)
    app.installEventFilter(app._input_guard)


def apply_theme(app):
    """At start, before any window: the entry-box guard, and the dark style sheet (light: nothing else changes)."""
    guard_inputs(app)
    if APP_QSS:
        app.setStyleSheet(APP_QSS.replace("@ARROWS@", _arrow_files()))
        pg.setConfigOption("foreground", INK_2)  # axis titles and ticks of plots made after this
        pg.setConfigOption("background", PLOT_SURFACE)


class FlowLayout(QLayout):
    """Left-to-right layout that wraps."""

    def __init__(self, parent=None, spacing=10):
        super().__init__(parent)
        self.items = []
        self.setSpacing(spacing)

    def addItem(self, item):
        self.items.append(item)

    def count(self):
        return len(self.items)

    def itemAt(self, i):
        return self.items[i] if 0 <= i < len(self.items) else None

    def takeAt(self, i):
        return self.items.pop(i) if 0 <= i < len(self.items) else None

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._arrange(QRect(0, 0, width, 0), move=False)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._arrange(rect, move=True)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        size = QSize()
        for item in self.items:
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        return size + QSize(m.left() + m.right(), m.top() + m.bottom())

    def _arrange(self, rect, move):
        m = self.contentsMargins()
        r = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x, y, row_height = r.x(), r.y(), 0
        for item in self.items:
            if item.widget() is not None and item.widget().isHidden():
                continue
            hint = item.sizeHint()
            if x + hint.width() > r.right() and row_height > 0:
                x, y, row_height = r.x(), y + row_height + self.spacing(), 0
            if move:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x += hint.width() + self.spacing()
            row_height = max(row_height, hint.height())
        return y + row_height - rect.y() + m.bottom()


def labelled(*parts):
    """Widgets kept together when wrapping."""
    box = QWidget()
    row = QHBoxLayout(box)
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(4)
    for p in parts:
        row.addWidget(QLabel(p) if isinstance(p, str) else p)
    return box


def spin(lo, hi, value, decimals, suffix, step=1.0, special=None):
    box = QDoubleSpinBox()
    box.setRange(lo, hi)
    box.setDecimals(decimals)
    box.setValue(value)
    box.setSuffix(suffix)
    box.setSingleStep(step)
    if special:
        box.setSpecialValueText(special)
    return box


def style_plot(plot, bottom, left):
    if hasattr(plot, "setBackground"):
        plot.setBackground(SURFACE)
    plot.showGrid(x=True, y=True, alpha=0.15)
    plot.setLabel("bottom", bottom, **AXIS_STYLE)
    plot.setLabel("left", left, **AXIS_STYLE)
    for axis in ("bottom", "left"):
        a = plot.getAxis(axis)
        a.setPen(INK_2)
        a.setTextPen(INK_2)
        a.setStyle(tickFont=QFont("Arial", TICK_PT), tickTextOffset=6)
        a.enableAutoSIPrefix(False)
    plot.getAxis("left").setWidth(92)


def plot_key(*pairs):
    """Legend line: (colour, symbol, text), ..."""
    return QLabel("&nbsp;&nbsp;&nbsp;".join(f'<span style="color:{c}; font-size:14pt;">{s}</span> {t}'
                                             for c, s, t in pairs))


class Hover:
    """Mouse readout: nearest point (15 px) or the cursor; a click pins it."""

    def __init__(self, plot):
        self.plot = plot
        item = plot.getPlotItem()
        self.vb = item.vb
        self.tip = pg.TextItem("", color=INK, fill=pg.mkBrush(*TIP_FILL), border=pg.mkPen(TIP_BORDER))
        self.tip.setZValue(20)
        self.dot = pg.ScatterPlotItem(size=10, brush=pg.mkBrush(DRIVE_COLOR), pen=None)
        self.dot.setZValue(19)
        item.addItem(self.tip, ignoreBounds=True)
        item.addItem(self.dot, ignoreBounds=True)
        self.pinned = False
        plot.scene().sigMouseMoved.connect(self.moved)
        plot.scene().sigMouseClicked.connect(self.clicked)

    def clicked(self, ev):
        if ev.button() != Qt.MouseButton.LeftButton:
            return
        inside = self.vb.sceneBoundingRect().contains(ev.scenePos())
        if self.pinned or not inside:
            self.pinned = False
            self.tip.border = pg.mkPen(TIP_BORDER)
            self.moved(ev.scenePos())
            return
        self.moved(ev.scenePos())
        self.pinned = bool(self.tip.textItem.toPlainText())
        if self.pinned:
            self.tip.border = pg.mkPen(DRIVE_COLOR, width=2)
            self.tip.update()

    def names(self):
        return (self.plot.getAxis("bottom").labelText or "x", self.plot.getAxis("left").labelText or "y")

    def hide(self):
        self.tip.setText("")
        self.dot.setData([], [])

    def moved(self, pos):
        if self.pinned:
            return
        if not self.plot.isVisible() or not self.vb.sceneBoundingRect().contains(pos):
            self.hide()
            return
        m = self.vb.mapSceneToView(pos)
        pw, ph = self.vb.viewPixelSize()
        best = None
        for item in self.plot.getPlotItem().listDataItems():
            if item is self.dot or not item.isVisible():
                continue
            x, y = item.getData()
            if x is None or y is None or len(x) == 0:
                continue
            x, y = np.asarray(x, float), np.asarray(y, float)
            ok = np.flatnonzero(np.isfinite(x) & np.isfinite(y))
            if not len(ok):
                continue
            d = np.hypot((x[ok] - m.x()) / pw, (y[ok] - m.y()) / ph)
            j = int(np.argmin(d))
            if best is None or d[j] < best[0]:
                best = (d[j], x[ok[j]], y[ok[j]])
        xname, yname = self.names()
        if best is not None and best[0] <= 15:
            _, x, y = best
            self.dot.setData([x], [y])
        else:
            x, y = m.x(), m.y()
            self.dot.setData([], [])
        (x0, x1), _ = self.vb.viewRange()
        self.tip.setAnchor((1, 1) if x > (x0 + x1) / 2 else (0, 1))
        self.tip.setPos(x, y)
        self.tip.setText(f"{xname}: {x:.6g}\n{yname}: {y:.4g}")


def x_axis(freq_mhz, unit, s):
    """A plot's x values and label: MHz, or R = (MHz - CENTER_MHZ) / KHZ_PER_R (ssRF-beta's axis)."""
    f = np.asarray(freq_mhz, float)
    if unit == "R":
        khz = getattr(s, "KHZ_PER_R", 61.655)
        return (f - s.CENTER_MHZ) * 1e3 / khz, f"R (1 R = {khz:g} kHz, 0 at {s.CENTER_MHZ:g} MHz)"
    return f, "frequency (MHz)"


def set_x_range(plot, unit, s):
    """R: ssRF-beta's whole grid, as its own plot shows it; MHz: fitted to the bins."""
    if unit == "R":
        half = getattr(s, "R_HALF", 6.19)
        plot.setXRange(-half, half, padding=0.02)
    else:
        vb = plot.getViewBox()
        vb.enableAutoRange(axis=pg.ViewBox.XAxis)
        vb.updateAutoRange()


def display_steps(x, values, floor=None):
    """The commanded profile as ssRF-beta draws its program: one step line, each bin centred on its frequency
    (steps-mid), neighbouring bins joined. Where bins were left out (a gap) the line drops to floor and comes back
    (mW: 0, as ssRF-beta's line), or breaks (floor None: dBm). Works in any x unit (MHz or R)."""
    order = np.argsort(x)
    f, y = np.asarray(x, float)[order], np.asarray(values, float)[order]
    if len(f) == 0:
        return np.array([]), np.array([])
    gaps = np.diff(f)
    positive = gaps[gaps > 0]
    step = float(np.median(positive)) if len(positive) else 0.0015
    half = step / 2
    xs, ys = [f[0] - half], [y[0]]
    for i in range(1, len(f)):
        if f[i] - f[i - 1] <= 1.5 * step:  # neighbours: one riser halfway
            mid = (f[i - 1] + f[i]) / 2
            xs += [mid, mid]
            ys += [y[i - 1], y[i]]
        else:  # bins left out between
            xs.append(f[i - 1] + half)
            ys.append(y[i - 1])
            if floor is None:
                xs.append(np.nan)
                ys.append(np.nan)
            else:
                xs += [f[i - 1] + half, f[i] - half]
                ys += [floor, floor]
            xs.append(f[i] - half)
            ys.append(y[i])
    xs.append(f[-1] + half)
    ys.append(y[-1])
    return np.array(xs), np.array(ys)
