#!/usr/bin/env python3
"""The scope window: the RF output as the oscilloscope reads it, against what was driven. Its own program, apart
from the drive: playback.py never waits for it and never knows whether it runs.

    python -m ssrf_loop.mxg_hardware.scope_view             # the drive on this computer (MXG mode or tcp_server)
    python -m ssrf_loop.mxg_hardware.scope_view --dry-run   # made-up scope records

It listens to playback.py's monitor port (scope_settings.json, 5101): every profile played comes there just after its
pass. It runs scope.py (arming, reading, matching each record to its profile) and shows driven against measured, each
bin's errors and the table. With "save every profile" each bin also goes to data/run_<date>-<time>_<dwell>us.csv.
Settings: scope_settings.json (scope address, cable loss, trigger, search window) and rf_calibration_defaults.json.
"""
import argparse
import json
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pyqtgraph as pg
from PyQt6.QtCore import QObject, QRectF, QSettings, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (QApplication, QCheckBox, QComboBox, QGridLayout, QGroupBox, QHeaderView,
                             QLabel, QLineEdit, QMainWindow, QPlainTextEdit, QPushButton, QSpinBox, QSplitter,
                             QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget)

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"

from ssrf_loop.mxg_hardware.rf_calibration import load_calibration, load_scope_settings  # noqa: E402
from ssrf_loop.mxg_hardware.scope_style import (AXIS_STYLE, COMMAND_SLATE, PROGRAM_ORANGE, FAIL_COLOR, FRAMED, INK, INK_2, MEASURE_PURPLE,  # noqa: E402
                       OFF_STYLE, ON_COLOR, ON_STYLE, PLOT_SURFACE, WARN_COLOR, FlowLayout, Hover, display_steps, set_x_range, x_axis,
                       labelled, plot_key, style_plot, DARK, DENSITY, apply_theme)

DRAW_MS = 200  # the plots are drawn at most this often (the newest): drawing holds Python's lock, and a profile every
#               few tens of ms drawn each time kept the generator's threads waiting (auto ready late, 21 Dec)
PANELS = (("scope", "Oscilloscope"), ("errors", "Bin errors"))  # the test panel is not shown (its CSV is still kept)
SCOPE = load_scope_settings()
RECORDS_TIP = "test profiles: records kept per profile (a repeating pass's first record after a change is skipped)"


class Bridge(QObject):
    """Threads (monitor reader, scope reader) -> the window."""
    profile = pyqtSignal(dict)
    scope = pyqtSignal(dict)
    note = pyqtSignal(str)
    link = pyqtSignal(bool, str)
    hello = pyqtSignal(dict)
    scope_ended = pyqtSignal()  # the scope program ended without being closed


class ScopeLink:
    """scope.py as a child process: profiles go in on stdin, DATA comes out."""

    def __init__(self, address, dry_run, bridge, method="fit"):
        args = [sys.executable, str(ROOT / "scope.py"), "--method", method] + (
            ["--dry-run"] if dry_run else ["--address", address])
        save = SCOPE.get("save_dir", "")
        if save:
            args += ["--save", str(save)]
        self.proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                     text=True, bufsize=1, cwd=ROOT)
        self.bridge = bridge
        self.lock = threading.Lock()
        self.closing = False
        self.armed_at = 0.0  # when the scope last said it is waiting for a trigger
        threading.Thread(target=self.read, daemon=True).start()

    def read(self):
        for line in self.proc.stdout:
            line = line.rstrip()
            if line.startswith("DATA "):
                try:
                    self.bridge.scope.emit(json.loads(line[5:]))
                except ValueError:
                    pass
            elif line.startswith("ARMED"):
                self.armed_at = time.time()
            elif line:
                self.bridge.note.emit(f"scope: {line}")
        if self.closing:
            self.bridge.note.emit("scope: its program ended")
        else:
            self.bridge.note.emit("scope: its program ended by itself; starting it again in 3 s")
            self.bridge.scope_ended.emit()

    def send(self, msg):
        with self.lock:
            try:
                self.proc.stdin.write(json.dumps(msg, separators=(",", ":")) + "\n")
                self.proc.stdin.flush()
            except (OSError, ValueError):
                pass

    @property
    def alive(self):
        return self.proc.poll() is None

    def close(self):
        self.closing = True
        try:
            self.proc.stdin.close()
            self.proc.wait(timeout=3)
        except Exception:
            self.proc.kill()


class MonitorLink(threading.Thread):
    """The drive's monitor port: reconnects by itself; each profile goes straight to the scope (from this thread),
    then to the window."""

    def __init__(self, host, port, bridge, scope_of):
        super().__init__(daemon=True)
        self.host, self.port, self.bridge, self.scope_of = host, port, bridge, scope_of
        self.stop_event = threading.Event()
        self.soc = None

    def stop(self):
        self.stop_event.set()
        try:
            if self.soc is not None:
                self.soc.close()
        except OSError:
            pass

    def ask(self, msg):
        try:
            self.soc.sendall((json.dumps(msg) + "\n").encode())
            return True
        except (OSError, AttributeError):
            return False

    def run(self):
        told = False
        while not self.stop_event.is_set():
            try:
                soc = socket.create_connection((self.host, self.port), timeout=2)
            except OSError as e:
                if not told:
                    self.bridge.link.emit(False, f"waiting for the drive at {self.host}:{self.port} ({e})")
                    told = True
                self.stop_event.wait(1.0)
                continue
            soc.settimeout(None)
            soc.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self.soc, told = soc, False
            self.bridge.link.emit(True, f"connected to the drive at {self.host}:{self.port}")
            buf = b""
            try:
                while not self.stop_event.is_set():
                    data = soc.recv(65536)
                    if not data:
                        break
                    buf += data
                    while b"\n" in buf:
                        line, _, buf = buf.partition(b"\n")
                        self.handle(line)
            except OSError:
                pass
            self.soc = None
            try:
                soc.close()
            except OSError:
                pass
            if not self.stop_event.is_set():
                self.bridge.link.emit(False, "the drive closed the monitor port (MXG released); waiting")
                self.stop_event.wait(1.0)

    def handle(self, line):
        try:
            m = json.loads(line)
        except ValueError:
            return
        cmd = m.get("cmd")
        if cmd == "profile":
            link = self.scope_of()
            if link is not None and link.alive:
                link.send(m)
            self.bridge.profile.emit(m)
        elif cmd == "hello":
            self.bridge.hello.emit(m)
        elif cmd == "note":
            self.bridge.note.emit(m.get("text", ""))


def view_settings():
    """What the window shows: the scope's settings, and the drive's centre and R scale for the x axis."""
    setup, _ = load_calibration()
    return SimpleNamespace(SCOPE_ADDRESS=SCOPE["scope_address"], MONITOR_PORT=int(SCOPE["monitor_port"]),
                           SCOPE_OK_DB=float(SCOPE["ok_db"]), SCOPE_OK_KHZ=float(SCOPE["ok_khz"]),
                           LEVEL_DBM=float(setup.max_dbm), MIN_DB=float(setup.min_db),
                           CENTER_MHZ=float(setup.center_mhz), KHZ_PER_R=float(setup.khz_per_r), R_HALF=6.19)


def spread(values):
    """(median, 95th percentile, worst) of the absolute values, or None if there are none."""
    v = np.abs(np.asarray([x for x in values if x is not None and np.isfinite(x)], float))
    return (float(np.median(v)), float(np.percentile(v, 95)), float(v.max())) if len(v) else None


def nan_list(values):
    return np.array([np.nan if v is None else v for v in values], float)


class ScopeView(QWidget):
    """The whole oscilloscope view: its own window (scope_view.py) or the main window's Oscilloscope panel. It gets
    the driven profiles from the monitor port, like any monitor, so it never touches the generator's path."""

    def __init__(self, args, embedded=False):
        super().__init__()
        self.embedded = embedded
        self.s = view_settings()
        self.prefs = QSettings("ssrf_loop", "scope_view")
        self.bridge = Bridge()
        self.bridge.profile.connect(self.on_profile)
        self.bridge.scope.connect(self.on_scope)
        self.bridge.note.connect(self.add_log)
        self.bridge.scope_ended.connect(self.on_scope_ended)
        self.auto_restarts = []
        self.bridge.link.connect(self.on_link)
        self.bridge.hello.connect(self.on_hello)
        self.monitor = self.scope_link = None
        self.last = self.last_scope = None  # the newest profile, and the newest measured pass
        self.sc_count, self.sc_n, self.seen_ms = 0, None, None
        self.test_rows, self.test_file, self.test_n, self.test_seen, self.test_profiles = [], None, None, 0, 0
        self.test_key = None  # (test number, bin us) of the open CSV: a new test or another dwell starts a new file
        self.draw_timer = QTimer(self)
        self.draw_timer.setSingleShot(True)
        self.draw_timer.timeout.connect(self.paint)
        self.test_dirty = False
        self.build(args)
        if embedded:  # the main window has its own table and Messages
            self.show_boxes["details"].setChecked(False)
        else:
            self.restart()

    # ---- layout
    def build(self, args):
        s, p = self.s, self.prefs
        self.host = QLineEdit(args.host or p.value("host", "127.0.0.1"))
        self.host.setToolTip("the computer the drive runs on (ssRF-beta in MXG mode, or tcp_server)")
        self.host.setMinimumWidth(130)
        self.mport = QSpinBox()
        self.mport.setRange(1, 65535)
        self.mport.setValue(args.port or int(p.value("port", getattr(s, "MONITOR_PORT", 5101))))
        self.mport.setToolTip("monitor_port in scope_settings.json")
        self.sc_address = QLineEdit(args.address or p.value("scope_address", s.SCOPE_ADDRESS))
        self.sc_address.setPlaceholderText("TCPIP::<scope>::INSTR")
        self.sc_address.setMinimumWidth(230)
        self.sc_address.setToolTip("the scope's VISA address; RF OUT on CH1 at 50 ohm")
        self.dry = QCheckBox("dry run")
        self.dry.setChecked(args.dry_run)
        self.dry.setToolTip("no scope: records made up from each profile (chosen by itself when the drive is a dry run)")
        self.run_btn = QPushButton("Restart")
        self.run_btn.setToolTip("connect to the drive and open the scope with these settings")
        self.run_btn.clicked.connect(self.restart)
        self.offset_btn = QPushButton("Correct FM offset")
        self.offset_btn.setToolTip("the median frequency error of the last measured pass becomes the MXG's new FM offset, "
                                   "applied at once and saved (fm_offset.json)")
        self.offset_btn.clicked.connect(self.correct_offset)
        self.link_label = QLabel("")
        self.link_label.setStyleSheet(f"color: {INK_2}; font-weight: 600;")
        self.sc_against = QComboBox()
        self.sc_against.addItems(["frequency", "time"])
        self.sc_against.setToolTip("the plot's x axis (the plot only: nothing measured or saved changes). frequency: "
                                   "one point per bin, commanded against measured. time: the RF level through the "
                                   "pass, as on the scope's screen")
        self.sc_unit = QComboBox()
        self.sc_unit.addItems(["dBm", "mW"])
        self.sc_x = QComboBox()
        self.sc_x.addItems(["MHz", "R"])
        self.sc_x.setToolTip("against frequency: in MHz, or in ssRF-beta's R (0 at CENTER_MHZ, 1 R = KHZ_PER_R kHz)")
        for w in (self.sc_against, self.sc_x, self.sc_unit):
            w.currentTextChanged.connect(lambda _: self.redraw())
        self.show_boxes = {}
        for key, title in PANELS + (("details", "details"),):
            box = QCheckBox(key)
            box.setChecked(key in ("scope", "details"))
            box.toggled.connect(lambda on, k=key: self.show_panel(k, on))
            self.show_boxes[key] = box
        self.clear_btn = QPushButton("Clear")
        self.clear_btn.clicked.connect(self.clear)
        self.test_records = QSpinBox()
        self.test_records.setRange(1, 50)
        self.test_records.setValue(3)
        self.test_records.setSuffix(" records each")
        self.test_records.setToolTip(RECORDS_TIP)
        self.save_btn = QPushButton("Save as default")
        self.save_btn.clicked.connect(self.save_prefs)
        self.save_all = QCheckBox("save every profile")
        self.save_all.setToolTip("also the server's profiles (ssRF-beta, LabVIEW), not only the random test's: every "
                                 "bin, driven against measured, to data/run_<date>-<time>_<dwell>us.csv (a new file "
                                 "for each dwell)")

        bar = FlowLayout()
        self.link_unit = labelled("drive", self.host, self.mport)
        self.link_unit.setVisible(not self.embedded)  # in the main window: always this computer
        for unit in (self.link_unit, labelled("scope", self.sc_address, self.dry, self.run_btn, self.offset_btn, self.save_all),
                     labelled("plot x", self.sc_against, self.sc_x, self.sc_unit),
                     labelled("show", *self.show_boxes.values(), self.clear_btn),
                     labelled(self.save_btn)):
            bar.addWidget(unit)

        # Oscilloscope
        self.sc_info, self.sc_status = QLabel(""), QLabel("")
        self.sc_info.setStyleSheet(f"color: {INK}; font-weight: 600;")
        for w in (self.sc_info, self.sc_status):
            w.setWordWrap(True)
        self.sc_plot = pg.PlotWidget()
        style_plot(self.sc_plot, "frequency (MHz)", "RF level (dBm)")
        self.sc_plot.setBackground(PLOT_SURFACE)
        self.sc_plot.showGrid(x=True, y=True, alpha=0.35)
        self.sc_applied = self.sc_plot.plot(pen=pg.mkPen(PROGRAM_ORANGE, width=2),
                                            connect="finite")
        self.sc_line = self.sc_plot.plot(pen=pg.mkPen(MEASURE_PURPLE, width=1.8))
        self.sc_dots = self.sc_plot.plot([], [], pen=None, symbol="o", symbolSize=7, symbolBrush=MEASURE_PURPLE,
                                         symbolPen=pg.mkPen(PLOT_SURFACE, width=1))
        scope_widget = QWidget()
        lay = QVBoxLayout(scope_widget)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(plot_key((PROGRAM_ORANGE, "&#9473;", "Commanded"), (MEASURE_PURPLE, "&#9679;", "Measured")))
        lay.addWidget(self.sc_info)
        lay.addWidget(self.sc_status)
        lay.addWidget(self.sc_plot, 1)

        # Bin errors
        self.err_db = pg.PlotWidget()
        style_plot(self.err_db, "", "dB")
        self.err_khz = pg.PlotWidget()
        style_plot(self.err_khz, "bin", "kHz")
        self.err_khz.setXLink(self.err_db)
        self.err_info = QLabel("")
        self.err_info.setStyleSheet(f"color: {INK}; font-weight: 600;")
        self.err_info.setWordWrap(True)
        errors_widget = QWidget()
        lay = QVBoxLayout(errors_widget)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.err_info)
        lay.addWidget(plot_key((ON_COLOR, "&#9632;", f"within {s.SCOPE_OK_DB:g} dB and {s.SCOPE_OK_KHZ:g} kHz"),
                               (FAIL_COLOR, "&#9632;", "outside"), (INK_2, "&#10005;", "not measurable")))
        lay.addWidget(self.err_db, 1)
        lay.addWidget(self.err_khz, 1)

        # Test
        self.test_plot = pg.PlotWidget()
        style_plot(self.test_plot, "commanded (dBm)", "measured (dBm)")
        self.test_plot.setBackground(PLOT_SURFACE)
        self.test_plot.showGrid(x=True, y=True, alpha=0.2)
        self.test_plot.setAspectLocked(True)
        self.test_img = pg.ImageItem()
        self.test_img.setColorMap(pg.ColorMap([0.0, 0.001, 0.3, 1.0], DENSITY))
        self.test_plot.addItem(self.test_img)
        self.test_diag = self.test_plot.plot(pen=pg.mkPen(COMMAND_SLATE, width=1.5, style=Qt.PenStyle.DashLine))
        self.test_band = [self.test_plot.plot(pen=pg.mkPen(INK_2, width=1, style=Qt.PenStyle.DotLine))
                          for _ in range(2)]
        self.test_info = QLabel("")
        self.test_info.setStyleSheet(f"color: {INK}; font-weight: 600;")
        self.test_info.setWordWrap(True)
        test_widget = QWidget()
        self.test_widget = test_widget  # kept: the test panel is not shown, and an unkept widget is deleted with its plot
        lay = QVBoxLayout(test_widget)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(plot_key((MEASURE_PURPLE, "&#9632;", f"bins ({'brighter' if DARK else 'darker'}: more)"),
                               (COMMAND_SLATE, "&#9548;", "measured = commanded"), (INK_2, "&#8943;", "± 0.2 dB")))
        lay.addWidget(self.test_info)
        lay.addWidget(self.test_plot, 1)

        self.panels = {}
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        for key, title in PANELS:
            box = QGroupBox("" if self.embedded and key == "scope" else title)  # embedded: the main panel names it
            box.setStyleSheet(FRAMED)
            inner = QVBoxLayout(box)
            inner.setContentsMargins(4, 4, 4, 4)
            inner.addWidget({"scope": scope_widget, "errors": errors_widget, "test": test_widget}[key])
            self.panels[key] = box
        self.grid_layout = grid
        grid_widget = QWidget()
        grid_widget.setLayout(grid)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["MHz", "commanded dBm", "measured dBm", "dB", "measured MHz", "kHz"])
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(5000)
        self.log.setFont(QFont("Menlo" if sys.platform == "darwin" else "Consolas", 10))
        side = QTabWidget()
        side.addTab(self.log, "Messages")
        self.details_split = QSplitter(Qt.Orientation.Horizontal)
        self.details_split.addWidget(self.table)
        self.details_split.addWidget(side)
        panes = QSplitter(Qt.Orientation.Vertical)
        panes.addWidget(grid_widget)
        panes.addWidget(self.details_split)
        panes.setSizes([620, 200])
        panes.setChildrenCollapsible(False)

        root = QVBoxLayout(self)
        if self.embedded:
            root.setContentsMargins(0, 0, 0, 0)
        root.addLayout(bar)
        root.addWidget(self.link_label)
        root.addWidget(panes, 1)
        self.hovers = [Hover(pl) for pl in (self.sc_plot, self.err_db, self.err_khz)]
        shown = p.value("shown")
        if shown:
            shown = json.loads(shown)
            for k, box in self.show_boxes.items():
                box.setChecked(k in shown)
        for k, box in self.show_boxes.items():
            self.show_panel(k, box.isChecked())
        self.draw_test()

    def show_panel(self, key, on):
        if key == "details":
            self.details_split.setVisible(on)
            return
        self.panels[key].setVisible(on)
        order = [k for k, _ in PANELS if self.show_boxes[k].isChecked()]
        for k, box in self.panels.items():
            self.grid_layout.removeWidget(box)
        for i, k in enumerate(order):
            n = len(order)
            if n <= 2:
                self.grid_layout.addWidget(self.panels[k], 0, i)
            else:
                self.grid_layout.addWidget(self.panels[k], i // 2, i % 2, 1, 2 if i == n - 1 and n % 2 else 1)

    def save_prefs(self):
        p = self.prefs
        p.setValue("host", self.host.text().strip())
        p.setValue("port", self.mport.value())
        p.setValue("scope_address", self.sc_address.text().strip())
        p.setValue("shown", json.dumps([k for k, b in self.show_boxes.items() if b.isChecked()]))
        self.add_log("settings saved as default (this computer)")

    def add_log(self, text):
        self.log.appendPlainText(f"{time.strftime('%H:%M:%S')} {text}")
        low = text.lower()
        if text.startswith("scope:") and any(w in low for w in ("error", "cannot", "could not", "failed", "lost",
                                                                  "ended", "no scope")):
            self.sc_status.setText(text)
            self.sc_status.setStyleSheet(f"color: {WARN_COLOR};")

    # ---- links
    def restart(self):
        """(Re)connect to the drive's monitor port and (re)open the scope."""
        if self.monitor is not None:
            self.monitor.stop()
        self.restart_scope()
        self.monitor = MonitorLink(self.host.text().strip() or "127.0.0.1", self.mport.value(), self.bridge,
                                   lambda: self.scope_link)
        self.monitor.start()

    def restart_scope(self):
        if self.scope_link is not None:
            self.scope_link.close()
            self.scope_link = None
        self.sc_status.setText("")
        address = self.sc_address.text().strip()
        if not address and not self.dry.isChecked():
            self.sc_status.setText("Enter the scope's VISA address (or tick dry run), then Restart.")
            self.sc_status.setStyleSheet(f"color: {WARN_COLOR};")
            return
        self.scope_link = ScopeLink(address, self.dry.isChecked(), self.bridge, self.method_key())
        self.add_log("scope: opening " + ("(dry run)" if self.dry.isChecked() else address))

    def on_scope_ended(self):
        """The scope program ended by itself (it could not open the scope, or a bug): start it again, at most 5
        times in 2 minutes; then wait for Restart."""
        now = time.time()
        self.auto_restarts = [x for x in self.auto_restarts if now - x < 120] + [now]
        if len(self.auto_restarts) > 5:
            self.sc_status.setText("scope: its program keeps ending (see details); press Restart when the scope is ready")
            self.sc_status.setStyleSheet(f"color: {WARN_COLOR};")
            return
        QTimer.singleShot(3000, self.restart_if_dead)

    def restart_if_dead(self):
        link = self.scope_link
        if link is not None and not link.alive and not link.closing:
            self.restart_scope()

    def method_key(self):
        """Each bin is read by a sine fit at its own frequency (scope.py --method fft for the FFT reading)."""
        return "fit"

    def on_link(self, up, text):
        self.link_label.setText(text)
        self.link_label.setStyleSheet(f"color: {ON_COLOR if up else INK_2}; font-weight: 600;")
        self.run_btn.setStyleSheet(ON_STYLE if up else OFF_STYLE)
        self.add_log(text)

    def on_hello(self, m):
        self.sc_n = None  # a new connection to the drive: its profile numbers may start again from #1
        self.link_label.setText(f"connected to the drive: {m.get('generator')} + {m.get('mode')}"
                                + (" (dry run)" if m.get("dry_run") else ""))
        if m.get("dry_run") and not self.dry.isChecked():
            self.add_log("the drive is a dry run: the scope's records are made up too")
            self.dry.setChecked(True)
            self.restart_scope()

    def correct_offset(self):
        d = self.last_scope
        if d is not None and d.get("clipped"):
            self.add_log("FM offset: not changed, the last pass was clipped (off the scope's screen): "
                         "change the scope's scale, or wait for the next pass")
            return
        if d is None or self.monitor is None or not self.monitor.ask({"cmd": "fm_correct", "err_khz": d["err_khz"]}):
            self.add_log("FM offset: no measured pass yet" if d is None else "FM offset: not connected to the drive")
            return
        self.add_log("FM offset: asked the drive to correct it from the last measured pass")

    # ---- profiles and records
    def clear(self):
        for item in (self.sc_applied, self.sc_line, self.sc_dots):
            item.setData([], [])
        for pl in (self.err_db, self.err_khz):
            pl.clear()
        self.table.setRowCount(0)
        for label in (self.sc_info, self.err_info):
            label.setText("")
        self.last = self.last_scope = None
        self.test_rows, self.test_profiles = [], 0
        self.draw_test()

    def on_profile(self, e):
        if self.last is not None and e.get("n", 0) < self.last.get("n", 0):
            self.sc_n = None  # the drive counts from #1 again (a new connection to the generator): no older pass now
        self.last = e
        repeat = bool(e.get("repeat"))
        if self.test_records.isEnabled() != repeat:
            self.test_records.setEnabled(repeat)
            self.test_records.setToolTip(RECORDS_TIP if repeat else "continuous mode only: in one pass each profile "
                                         "plays once, so the scope gets one record per profile")
        self.later()  # the newest measured pass stays shown until a newer one is measured

    def later(self):
        """Draw the newest within DRAW_MS, once, however many profiles and records came meanwhile."""
        if not self.draw_timer.isActive():
            self.draw_timer.start(DRAW_MS)

    def paint(self):
        e, d = self.last, self.last_scope
        if d is not None:
            self.draw_scope()
            self.draw_errors()
            self.fill_table({"n": d["n"], "freq_mhz": d["freq_mhz"], "dbm": d["dbm"]}, d)
        elif e is not None:
            self.draw_commanded(e)
            self.fill_table(e)
        if self.test_dirty:
            self.test_dirty = False
            self.draw_test()

    def draw_commanded(self, e):
        f, p = np.asarray(e["freq_mhz"]), np.asarray(e["dbm"])
        mw = self.sc_unit.currentText() == "mW"
        self.sc_line.setData([], [])
        self.sc_dots.setData([], [])
        if self.sc_against.currentText() == "frequency":
            x, xlabel = x_axis(f, self.sc_x.currentText(), self.s)
            self.sc_applied.setData(*display_steps(x, 10 ** (p / 10) if mw else p, floor=0.0 if mw else None))
            self.sc_plot.setLabel("bottom", xlabel, **AXIS_STYLE)
            set_x_range(self.sc_plot, self.sc_x.currentText(), self.s)
        else:
            self.sc_applied.setData([], [])
        self.sc_info.setText(f"#{e['n']} {e.get('source', '')}: waiting for the scope")
        self.sc_info.setStyleSheet(f"color: {INK_2}; font-weight: 600;")

    def redraw(self):
        if self.last_scope is not None:
            self.draw_scope()
        elif self.last is not None:
            self.draw_commanded(self.last)

    def fill_table(self, e, d=None):
        f, cmd = e["freq_mhz"], e["dbm"]
        self.table.setRowCount(len(f))
        mine = d is not None and d.get("n") == e.get("n") and len(d["got_dbm"]) == len(f)
        for i in range(len(f)):
            cells = [f"{f[i]:.6f}", f"{cmd[i]:.2f}"]
            if mine:
                g, gm, edb, ek = d["got_dbm"][i], d["got_mhz"][i], d["err_db"][i], d["err_khz"][i]
                cells += ["" if g is None else f"{g:.2f}", "" if edb is None else f"{edb:+.2f}",
                          "" if gm is None else f"{gm:.6f}", "" if ek is None else f"{ek:+.2f}"]
            for j, text in enumerate(cells + [""] * (6 - len(cells))):
                self.table.setItem(i, j, QTableWidgetItem(text))

    def on_scope(self, d):
        if self.sc_n is not None and d["n"] < self.sc_n:
            return  # older than the pass shown. Newer profiles may have come meanwhile (one per NMR loop): the
            #         newest measured pass is shown, with its own commanded profile
        if self.sc_n != d["n"]:
            self.seen_ms = ((time.time() - self.last["t_rf_on"]) * 1e3
                            if self.last is not None and self.last.get("n") == d["n"] else None)
        self.sc_count = self.sc_count + 1 if self.sc_n == d["n"] else 1
        self.sc_n = d["n"]
        self.last_scope = d
        self.test_collect(d)
        self.later()

    def draw_scope(self):
        """Commanded and measured RF of the last measured pass; the shift common to all bins is taken out and shown
        (after SCOPE_LOSS_DB)."""
        d, s = self.last_scope, self.s
        if d is None:
            return
        f, p = np.array(d["freq_mhz"]), np.array(d["dbm"])
        gm, gp = nan_list(d["got_mhz"]), nan_list(d["got_dbm"])
        ok = np.isfinite(gp)
        if not ok.any():
            reasons = {}
            for w in d.get("why") or []:
                if w:
                    key = w.split(" (")[0]
                    reasons[key] = reasons.get(key, 0) + 1
            self.sc_info.setText(f"#{d['n']} {d.get('source', '')}: no bin measurable")
            self.sc_info.setStyleSheet(f"color: {INK}; font-weight: 600;")
            self.sc_info.setToolTip(", ".join(f"{k} x{c}" for k, c in reasons.items()) + "\n"
                                    + f"record {d.get('record_us')} us from the trigger, pass placed at "
                                    f"{d.get('pass_start_us')} us, {d['fs_hz'] / 1e6:.3g} MS/s\n"
                                    + "\n".join(f"bin {i + 1}: {w}" for i, w in enumerate(d.get("why") or []) if w)[:3000])
            return
        gf = np.where(np.isfinite(gm), gm, f)
        common = float(np.median((gp - p)[ok]))
        mw = self.sc_unit.currentText() == "mW"
        y = (lambda dbm: 10 ** (dbm / 10)) if mw else (lambda dbm: dbm)
        if self.sc_against.currentText() == "time":
            self.sc_applied.setData(np.column_stack([d["start_us"], d["end_us"]]).ravel(), np.repeat(y(p), 2))
            self.sc_line.setData(np.array(d["t_us"]), y(np.array(d["level_dbm"]) - common))
            self.sc_dots.setData([], [])
            self.sc_plot.setLabel("bottom", "time from the pass start (µs)", **AXIS_STYLE)
        else:
            unit = self.sc_x.currentText()
            x, xlabel = x_axis(f, unit, s)
            self.sc_applied.setData(*display_steps(x, y(p), floor=0.0 if mw else None))
            self.sc_line.setData([], [])
            self.sc_dots.setData(x_axis(gf[ok], unit, s)[0], y(gp[ok] - common))
            self.sc_plot.setLabel("bottom", xlabel, **AXIS_STYLE)
        self.sc_plot.setLabel("left", f"RF level ({'mW' if mw else 'dBm'})", **AXIS_STYLE)
        self.sc_plot.enableAutoRange()
        if self.sc_against.currentText() != "time":
            set_x_range(self.sc_plot, self.sc_x.currentText(), s)
        lv = spread((gp - p - common)[ok])
        fq = spread(d["err_khz"])
        missing = int((~ok).sum())
        bad = (lv is not None and lv[2] > s.SCOPE_OK_DB) or (fq is not None and fq[2] > s.SCOPE_OK_KHZ)
        line = (f"#{d['n']} {d.get('source', '')}, pass {self.sc_count} ({'FFT' if d.get('method') == 'fft' else 'sine fit'})"
                f": shift {-common:+.2f} dB, "
                f"{int(ok.sum())} of {len(ok)} bins measured" + (f" ({missing} not measurable)" if missing else ""))
        if lv:
            line += f"\nlevel median {lv[0]:.2f} · 95% {lv[1]:.2f} · worst {lv[2]:.2f} dB"
        if fq:
            line += f"     frequency median {fq[0]:.2f} · 95% {fq[1]:.2f} · worst {fq[2]:.2f} kHz"
        if self.last is not None and self.last.get("n") != d["n"]:
            line += f"\nnewest profile #{self.last['n']} sent; its pass is being read (shown here: #{d['n']})"
        del bad  # the numbers are in the tooltip; the line shows only which profile this is
        self.sc_info.setText(f"#{d['n']} {d.get('source', '')}")
        self.sc_info.setStyleSheet(f"color: {INK}; font-weight: 600;")
        self.sc_info.setToolTip(
            line + "\n\n"
            "level: each bin's error after the measured shift (the profile's shape); the shift itself is the absolute "
            f"error after the scope's {d.get('loss_db', 0):g} dB loss. Red past {s.SCOPE_OK_DB:g} dB or "
            f"{s.SCOPE_OK_KHZ:g} kHz.\nfit {d['fit']:.2f}, sampled at {d['fs_hz'] / 1e6:.3g} MS/s"
            + (f"\nfirst record of this profile {self.seen_ms:.0f} ms after RF went on (the scope's record time "
               "included)" if self.seen_ms is not None else "")
            + ("\noff the scope's screen: levels too high for its scale" if d.get("clipped") else ""))

    def draw_errors(self):
        d, s = self.last_scope, self.s
        good = [edb is not None and abs(edb) <= s.SCOPE_OK_DB and (ek is None or abs(ek) <= s.SCOPE_OK_KHZ)
                for edb, ek in zip(d["err_db"], d["err_khz"])]
        n = np.arange(1, len(good) + 1)
        for plot, key, lim in ((self.err_db, "err_db", s.SCOPE_OK_DB), (self.err_khz, "err_khz", s.SCOPE_OK_KHZ)):
            plot.clear()
            vals = nan_list(d[key])
            m = np.isfinite(vals)
            if m.any():
                plot.addItem(pg.BarGraphItem(x=n[m], height=vals[m], width=0.7, pen=None,
                                             brushes=[pg.mkBrush(ON_COLOR if g else FAIL_COLOR)
                                                      for g, k in zip(good, m) if k]))
            if (~m).any():
                plot.addItem(pg.ScatterPlotItem(n[~m], np.zeros((~m).sum()), symbol="x", size=10,
                                                pen=pg.mkPen(INK_2, width=2)))
            for yv in (-lim, lim):
                plot.addItem(pg.InfiniteLine(pos=yv, angle=0, pen=pg.mkPen(INK_2, style=Qt.PenStyle.DashLine)))
        measured = sum(x is not None for x in d["err_db"])
        text = f"#{d['n']}: {sum(good)} of {measured} measured bins good ({len(good) - measured} not measurable)"
        for name, key, unit in (("power", "err_db", "dB"), ("frequency", "err_khz", "kHz")):
            sp = spread(d[key])
            if sp:
                text += f"\n{name}: median {sp[0]:.2f} · 95% {sp[1]:.2f} · worst {sp[2]:.2f} {unit} (absolute)"
        self.err_info.setText(text)
        self.err_info.setStyleSheet(f"color: {ON_COLOR if measured and sum(good) == measured else FAIL_COLOR}; "
                                    "font-weight: 600;")

    # ---- the main window's random-profile test
    def test_collect(self, d):
        """A measured pass of a test profile (source "test ..."), or of any profile with "save every profile": its bins
        go into the test panel and the CSV (one per test or dwell), up to
        test_records records per profile; a repeating pass's first record after a change is skipped (it can hold
        the switch)."""
        test = str(d.get("source", "")).startswith("test")
        if not (test or self.save_all.isChecked()):
            return
        # counts from 1 again in a new test, or after Server off/on (a new engine): a new file
        num = int(str(d["source"]).split()[-1]) if test else int(d.get("n", 0))
        bin_us = round(float(np.median(np.subtract(d["end_us"], d["start_us"]))), 2)
        if self.test_file is not None and (num < self.test_key[0] or (bin_us, test) != self.test_key[1:]):
            self.test_file.close()
            self.test_file, self.test_n, self.test_seen, self.test_profiles = None, None, 0, 0
            self.test_rows = []  # the test panel: this dwell only
        self.test_key = (num, bin_us, test)
        if self.test_n != d["n"]:
            self.test_n, self.test_seen = d["n"], 0
            self.test_profiles += 1
        self.test_seen += 1
        skip = 1 if d.get("repeat") else 0
        k = self.test_seen - skip
        if k < 1 or k > self.test_records.value():
            return
        if self.test_file is None:
            DATA_DIR.mkdir(exist_ok=True)
            path = DATA_DIR / f"{'test' if test else 'run'}_{time.strftime('%Y%m%d-%H%M%S')}_{bin_us:g}us.csv"
            self.test_file = open(path, "w")
            self.test_file.write("profile,record,bin,bin_us,freq_mhz,commanded_dbm,measured_dbm,step_db,measured_mhz,"
                                 "method,clipped\n")
            self.add_log(f"{'test' if test else 'server'} profiles at {bin_us:g} us: every bin saved to "
                         f"{path.relative_to(ROOT)}")
        cmd = d["dbm"]
        for i, (c, g) in enumerate(zip(cmd, d["got_dbm"])):  # unmeasured bins too, measured_dbm empty
            row = (self.test_profiles, k, i + 1, round(d["end_us"][i] - d["start_us"][i], 2), d["freq_mhz"][i], c, g,
                   c - cmd[i - 1], d["got_mhz"][i])
            if g is not None:
                self.test_rows.append(row[:3] + row[4:])
            self.test_file.write(",".join("" if x is None else f"{x:g}" for x in row) + f",{d.get('method', 'fit')},{int(bool(d.get('clipped')))}\n")
        self.test_file.flush()
        self.test_dirty = True

    def draw_test(self):
        s = self.s
        top = max((r[4] for r in self.test_rows), default=s.LEVEL_DBM)
        lo, hi = top - min(17, -s.MIN_DB) - 1.5, top + 1.0
        self.test_diag.setData([lo, hi], [lo, hi])
        for line, off in zip(self.test_band, (-0.2, 0.2)):
            line.setData([lo, hi], [lo + off, hi + off])
        if not self.test_rows:
            self.test_img.clear()
            self.test_info.setText("the main window's random-profile test (Advanced ▸ test): measured against "
                                   "commanded, every bin of every pass")
            return
        a = np.array([(r[4], r[5], r[6]) for r in self.test_rows], float)
        cmd, got, step = a[:, 0], a[:, 1], a[:, 2]
        edges = np.arange(lo, hi + 1e-9, 0.2)
        h, _, _ = np.histogram2d(cmd, got, bins=[edges, edges])
        self.test_img.setImage(np.log1p(h), levels=(0, max(1e-9, np.log1p(h.max()))))
        self.test_img.setRect(QRectF(lo, lo, hi - lo, hi - lo))
        res = got - cmd
        slope, icpt = np.polyfit(cmd, got, 1) if np.ptp(cmd) > 0 else (np.nan, np.nan)
        big = step <= -6
        lines = [f"{len(res)} bins, {self.test_profiles} profiles  ·  measured - commanded: median {np.median(res):+.2f}"
                 f" · 95% within {np.percentile(np.abs(res), 95):.2f} · worst {res[np.argmax(np.abs(res))]:+.2f} dB",
                 f"fit: measured = {slope:.4f} × commanded {icpt:+.2f} dB  ·  within 0.2 dB: "
                 f"{100 * np.mean(np.abs(res) <= 0.2):.0f} %"]
        if big.any() and (~big).any():
            lines.append(f"after drops of 6 dB or more ({big.sum()} bins): median {np.median(res[big]):+.2f}, 95% "
                         f"within {np.percentile(np.abs(res[big]), 95):.2f} dB  ·  the others: median "
                         f"{np.median(res[~big]):+.2f}, 95% within {np.percentile(np.abs(res[~big]), 95):.2f} dB")
        self.test_info.setText("\n".join(lines))
        bad = np.percentile(np.abs(res), 95) > 0.2
        self.test_info.setStyleSheet(f"color: {FAIL_COLOR if bad else ON_COLOR}; font-weight: 600;")

    def stop(self):
        """Disconnect from the drive and close the scope (the panel hidden, or the window closed)."""
        if self.monitor is not None:
            self.monitor.stop()
            self.monitor = None
        if self.scope_link is not None:
            self.scope_link.close()
            self.scope_link = None
        if self.test_file is not None:
            self.test_file.close()
            self.test_file = None

    @property
    def running(self):
        return self.monitor is not None

    @property
    def armed_at(self):
        """When the scope last waited for a trigger (None: no scope program running)."""
        link = self.scope_link
        return link.armed_at if self.running and link is not None and link.alive else None


class Window(QMainWindow):
    """scope_view.py on its own: the view in a window of its own."""

    def __init__(self, args):
        super().__init__()
        self.setWindowTitle("Oscilloscope: the MXG's RF output, measured")
        self.view = ScopeView(args)
        self.setCentralWidget(self.view)
        self.resize(1100, 850)

    def closeEvent(self, ev):
        self.view.stop()
        ev.accept()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", help="the computer the drive runs on (default: this one, or the saved one)")
    ap.add_argument("--port", type=int, help="the drive's monitor port (default: scope_settings.json)")
    ap.add_argument("--address", help="the scope's VISA address")
    ap.add_argument("--dry-run", action="store_true", help="no scope: made-up records")
    a = ap.parse_args()
    app = QApplication(sys.argv[:1])
    apply_theme(app)
    pg.setConfigOptions(antialias=True)
    w = Window(a)
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
