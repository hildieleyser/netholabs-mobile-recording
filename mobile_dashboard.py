"""
mobile_dashboard.py — Netholabs mobile recording live dashboard

Visualises real-time data from the mobile wearable stack:
  - DSI-24 EEG       (24 ch @ 300 Hz)
  - Tobii Glasses 3   (gaze 10 ch @ 50 Hz  +  IMU 9 ch @ 100 Hz)
  - Pupil Labs Neon   (gaze 17 ch @ 200 Hz +  IMU 10 ch @ 110 Hz)
  - StretchSense      (224 ch @ 60 Hz, VMC hand bones)

Layout
──────
  ┌── header: status dots (EEG, Gaze, IMU, Gloves) ──────────── 00:00:00 ──┐
  ├── recording toolbar: save path ── filename ── [START] ── rec timer ─────┤
  ├──────────────────────────────────────────────┬──────────────────────────┤
  │  EEG MULTICHANNEL  (8 key ch, 5 s window)    │  GAZE POSITION           │
  │  Fz Cz Pz O1 F3 F4 C3 C4  stacked traces   │  Tobii 2D gaze scatter   │
  ├───────────────────────┬──────────────────────┼──────────────────────────┤
  │  EEG Scalp Topomap    │  EEG Band Power      │  HEAD IMU                │
  │  24-ch 10-20 heatmap  │  δ θ α β γ bars      │  accel + gyro traces     │
  ├───────────────────────┴──────────────────────┼──────────────────────────┤
  │  HAND TRACKING — finger bend bars (L + R)    │  Pupil Diameter (L + R)  │
  └──────────────────────────────────────────────┴──────────────────────────┘

Requirements:
    pip install pylsl pyqt5 pyqtgraph numpy scipy

Usage:
    python mobile_dashboard.py
"""

import collections
import datetime
import math
import os
import socket
import subprocess
import sys
import threading
import time

os.environ["PYQTGRAPH_QT_LIB"] = "PyQt5"

import numpy as np
import pyqtgraph as pg
from scipy.interpolate import LinearNDInterpolator
from scipy.spatial import Delaunay
from PyQt5 import QtCore, QtGui, QtWidgets

import pylsl

# ── Recording defaults ─────────────────────────────────────────────────────────
DEFAULT_SAVE_DIR = r"C:\Users\chris\Documents\CurrentStudy"


# ── LabRecorder TCP remote control ─────────────────────────────────────────────

class _LabRecorderClient:
    HOST    = "localhost"
    PORT    = 22345
    TIMEOUT = 2.0

    def _send(self, *commands: str) -> bool:
        try:
            with socket.create_connection(
                    (self.HOST, self.PORT), timeout=self.TIMEOUT) as s:
                for cmd in commands:
                    s.sendall((cmd + "\n").encode("utf-8"))
            return True
        except Exception as exc:
            print(f"[LabRecorder] {exc}")
            return False

    def is_alive(self) -> bool:
        try:
            socket.create_connection((self.HOST, self.PORT), timeout=0.4).close()
            return True
        except Exception:
            return False

    def start(self, save_dir: str, filename: str) -> bool:
        os.makedirs(save_dir, exist_ok=True)
        root = save_dir.rstrip("/\\") + "\\"
        return self._send(
            "select all",
            f"filename {{root:{root}}} {{template:{filename}}}",
            "start",
        )

    def stop(self) -> bool:
        return self._send("stop")


# ── EEG 10-20 scalp positions ──────────────────────────────────────────────────
# Nose-up coordinate system; x = left(-) to right(+), y = back(-) to front(+).
# Only the channels present on the DSI-24 are listed.

_EEG_POS_MAP = {
    "Fp1": (-0.15,  0.85), "Fp2": ( 0.15,  0.85),
    "F7":  (-0.55,  0.55), "F3":  (-0.30,  0.55),
    "Fz":  ( 0.00,  0.55), "F4":  ( 0.30,  0.55),
    "F8":  ( 0.55,  0.55),
    "T3":  (-0.70,  0.00), "C3":  (-0.35,  0.00),
    "Cz":  ( 0.00,  0.00), "C4":  ( 0.35,  0.00),
    "T4":  ( 0.70,  0.00),
    "T5":  (-0.55, -0.45), "P3":  (-0.30, -0.45),
    "Pz":  ( 0.00, -0.45), "P4":  ( 0.30, -0.45),
    "T6":  ( 0.55, -0.45),
    "O1":  (-0.15, -0.80), "O2":  ( 0.15, -0.80),
    "A2":  ( 0.85,  0.00),
    # X1/X2/X3 are auxiliary — approximate positions
    "X1":  (-0.85,  0.00), "X2":  (-0.45, -0.65), "X3": ( 0.45, -0.65),
}

_EEG_REGIONS = [
    ("Frontal",     0.00,  0.92),
    ("Central",     0.00,  0.12),
    ("Parietal",    0.00, -0.38),
    ("Occipital",   0.00, -0.92),
    ("L.Temporal", -0.88,  0.05),
    ("R.Temporal",  0.88,  0.05),
]

_TOPO_CMAP = pg.colormap.ColorMap(
    pos=np.array([0.0, 0.5, 1.0]),
    color=np.array([
        [ 20,  60, 210, 255],
        [230, 230, 230, 255],
        [210,  30,  30, 255],
    ], dtype=np.uint8),
)


class _TopoInterp:
    RES = 100

    def __init__(self, positions: np.ndarray) -> None:
        xs = np.linspace(-1.15, 1.15, self.RES)
        ys = np.linspace(-1.15, 1.15, self.RES)
        gx, gy = np.meshgrid(xs, ys)
        self._grid_pts  = np.column_stack([gx.ravel(), gy.ravel()])
        self._head_mask = (gx**2 + gy**2) <= 1.0
        self._tri       = Delaunay(positions)

    def to_rgba(self, values: np.ndarray, vmin: float, vmax: float) -> np.ndarray:
        interp = LinearNDInterpolator(self._tri, values)
        grid   = interp(self._grid_pts).reshape(self.RES, self.RES)
        mid    = (vmin + vmax) / 2.0
        half   = max((vmax - vmin) / 2.0, 1e-9)
        norm   = np.clip((grid - mid) / half * 0.5 + 0.5, 0.0, 1.0)
        lut    = _TOPO_CMAP.getLookupTable(nPts=256, alpha=True)
        idx    = (norm * 255).astype(np.uint8)
        rgba   = lut[idx]
        rgba[~self._head_mask | np.isnan(grid)] = 0
        return rgba.astype(np.uint8)


# ── Configuration ──────────────────────────────────────────────────────────────

EEG_HZ         = 300
EEG_WINDOW     = 5        # seconds of EEG to display
EEG_N_CH       = 24
GAZE_TRAIL     = 200
IMU_WINDOW     = 5        # seconds of IMU to display
PUPIL_WINDOW   = 10       # seconds of pupil diameter to display
BAND_NAMES     = ["δ", "θ", "α", "β", "γ"]
BAND_RANGES    = [(0.5, 4), (4, 8), (8, 13), (13, 30), (30, 100)]
BAND_COLORS    = ["#ff6666", "#ffcc44", "#44ff88", "#4488ff", "#cc66ff"]

# 8 key EEG channels to show as scrolling traces
TRACE_CHANNELS = ["Fz", "Cz", "Pz", "O1", "F3", "F4", "C3", "C4"]
TRACE_COLORS   = [
    "#ff6666", "#ff9944", "#ffcc44", "#44ff88",
    "#44ccff", "#4488ff", "#aa66ff", "#ff66cc",
]

# StretchSense finger names for bar visualisation
_FINGERS_L = ["LThumb", "LIndex", "LMiddle", "LRing", "LLittle"]
_FINGERS_R = ["RThumb", "RIndex", "RMiddle", "RRing", "RLittle"]
_FINGER_BONE_MAP_L = {
    "LThumb":  ["LeftThumbProximal",  "LeftThumbIntermediate",  "LeftThumbDistal"],
    "LIndex":  ["LeftIndexProximal",  "LeftIndexIntermediate",  "LeftIndexDistal"],
    "LMiddle": ["LeftMiddleProximal", "LeftMiddleIntermediate", "LeftMiddleDistal"],
    "LRing":   ["LeftRingProximal",   "LeftRingIntermediate",   "LeftRingDistal"],
    "LLittle": ["LeftLittleProximal", "LeftLittleIntermediate", "LeftLittleDistal"],
}
_FINGER_BONE_MAP_R = {
    "RThumb":  ["RightThumbProximal",  "RightThumbIntermediate",  "RightThumbDistal"],
    "RIndex":  ["RightIndexProximal",  "RightIndexIntermediate",  "RightIndexDistal"],
    "RMiddle": ["RightMiddleProximal", "RightMiddleIntermediate", "RightMiddleDistal"],
    "RRing":   ["RightRingProximal",   "RightRingIntermediate",   "RightRingDistal"],
    "RLittle": ["RightLittleProximal", "RightLittleIntermediate", "RightLittleDistal"],
}

# Full hand bone list (must match stretchsense_lsl.py)
HAND_BONES = [
    "LeftHand",
    "LeftThumbProximal",      "LeftThumbIntermediate",      "LeftThumbDistal",
    "LeftIndexProximal",      "LeftIndexIntermediate",      "LeftIndexDistal",
    "LeftMiddleProximal",     "LeftMiddleIntermediate",     "LeftMiddleDistal",
    "LeftRingProximal",       "LeftRingIntermediate",       "LeftRingDistal",
    "LeftLittleProximal",     "LeftLittleIntermediate",     "LeftLittleDistal",
    "RightHand",
    "RightThumbProximal",     "RightThumbIntermediate",     "RightThumbDistal",
    "RightIndexProximal",     "RightIndexIntermediate",     "RightIndexDistal",
    "RightMiddleProximal",    "RightMiddleIntermediate",    "RightMiddleDistal",
    "RightRingProximal",      "RightRingIntermediate",      "RightRingDistal",
    "RightLittleProximal",    "RightLittleIntermediate",    "RightLittleDistal",
]
_BONE_IDX = {name: i for i, name in enumerate(HAND_BONES)}

# LSL stream names
LSL_EEG        = "DSI24"
LSL_GAZE       = "TobiiGlasses_Gaze"
LSL_IMU        = "TobiiGlasses_IMU"
LSL_HANDS      = "StretchSense"
LSL_NEON_GAZE  = "PupilNeon_Gaze"
LSL_NEON_IMU   = "PupilNeon_IMU"

# Neon scene camera resolution (for normalizing pixel gaze to 0..1)
_NEON_SCENE_W = 1600
_NEON_SCENE_H = 1200


# ── Helper: quaternion to finger bend angle ────────────────────────────────────

def _quat_bend(qx, qy, qz, qw) -> float:
    """Approximate finger bend angle (degrees) from a bone quaternion.
    Returns the rotation magnitude about the x-axis (primary flex axis)."""
    # Euler x (pitch) from quaternion
    sinp = 2.0 * (qw * qx + qy * qz)
    cosp = 1.0 - 2.0 * (qx * qx + qy * qy)
    return abs(math.degrees(math.atan2(sinp, cosp)))


def _finger_bend(data: list[float], bones: list[str]) -> float:
    """Sum of bend angles across phalanges for one finger."""
    total = 0.0
    for bone in bones:
        idx = _BONE_IDX.get(bone)
        if idx is None:
            continue
        base = idx * 7    # px, py, pz, qx, qy, qz, qw
        qx, qy, qz, qw = data[base+3], data[base+4], data[base+5], data[base+6]
        total += _quat_bend(qx, qy, qz, qw)
    return total


# ── LSL worker thread ──────────────────────────────────────────────────────────

class _LSLWorker(QtCore.QThread):
    sig_eeg       = QtCore.pyqtSignal(list)
    sig_gaze      = QtCore.pyqtSignal(list)
    sig_imu       = QtCore.pyqtSignal(list)
    sig_hands     = QtCore.pyqtSignal(list)
    sig_neon_gaze = QtCore.pyqtSignal(list)
    sig_neon_imu  = QtCore.pyqtSignal(list)
    sig_status    = QtCore.pyqtSignal(dict)

    _TARGETS = {LSL_EEG, LSL_GAZE, LSL_IMU, LSL_HANDS,
                LSL_NEON_GAZE, LSL_NEON_IMU}

    def run(self) -> None:
        inlets: dict[str, pylsl.StreamInlet] = {}
        status: dict[str, bool] = {}

        while not self.isInterruptionRequested():
            # Resolve missing streams.
            for name in self._TARGETS:
                if name not in inlets:
                    found = pylsl.resolve_byprop("name", name, timeout=0.05)
                    if found:
                        inlets[name] = pylsl.StreamInlet(
                            found[0], max_buflen=2, recover=True)
                        status[name] = True
                        self.sig_status.emit(dict(status))

            dead = []
            for name, inlet in inlets.items():
                try:
                    if name == LSL_EEG:
                        chunks, _ = inlet.pull_chunk(timeout=0.0, max_samples=128)
                        for s in chunks:
                            self.sig_eeg.emit(s)
                    elif name == LSL_GAZE:
                        chunks, _ = inlet.pull_chunk(timeout=0.0, max_samples=32)
                        for s in chunks:
                            self.sig_gaze.emit(s)
                    elif name == LSL_IMU:
                        chunks, _ = inlet.pull_chunk(timeout=0.0, max_samples=64)
                        for s in chunks:
                            self.sig_imu.emit(s)
                    elif name == LSL_HANDS:
                        chunks, _ = inlet.pull_chunk(timeout=0.0, max_samples=8)
                        for s in chunks:
                            self.sig_hands.emit(s)
                    elif name == LSL_NEON_GAZE:
                        chunks, _ = inlet.pull_chunk(timeout=0.0, max_samples=64)
                        for s in chunks:
                            self.sig_neon_gaze.emit(s)
                    elif name == LSL_NEON_IMU:
                        chunks, _ = inlet.pull_chunk(timeout=0.0, max_samples=64)
                        for s in chunks:
                            self.sig_neon_imu.emit(s)
                except pylsl.LostError:
                    dead.append(name)
                except Exception:
                    pass

            for name in dead:
                del inlets[name]
                status[name] = False
                self.sig_status.emit(dict(status))

            time.sleep(0.008)


# ── Dashboard ──────────────────────────────────────────────────────────────────

class MobileDashboard(QtWidgets.QMainWindow):

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Netholabs — Mobile Recording")
        self.resize(1440, 920)

        # ── EEG data buffers ─────────────────────────────────────────────────
        eeg_buf_len = EEG_WINDOW * EEG_HZ     # 1500 samples
        self._eeg_buf = np.zeros((EEG_N_CH, eeg_buf_len), dtype=np.float32)
        self._eeg_col = 0     # write pointer
        self._eeg_labels: list[str] = []     # filled on first sample
        self._eeg_label_idx: dict[str, int] = {}

        # Band power buffer (averaged, for bar display)
        self._band_power = np.zeros(len(BAND_NAMES), dtype=np.float32)

        # Topomap
        self._topo_interp: _TopoInterp | None = None
        self._topo_positions: np.ndarray | None = None
        self._topo_values = np.zeros(EEG_N_CH, dtype=np.float32)
        self._topo_baseline = np.zeros(EEG_N_CH, dtype=np.float32)
        self._topo_ready = False

        # ── Gaze data ────────────────────────────────────────────────────────
        self._gaze_x: collections.deque = collections.deque(maxlen=GAZE_TRAIL)
        self._gaze_y: collections.deque = collections.deque(maxlen=GAZE_TRAIL)

        # ── Pupil diameter buffer ────────────────────────────────────────────
        pupil_buf_len = PUPIL_WINDOW * 50   # 50 Hz gaze stream
        self._pupil_l: collections.deque = collections.deque(
            [0.0] * pupil_buf_len, maxlen=pupil_buf_len)
        self._pupil_r: collections.deque = collections.deque(
            [0.0] * pupil_buf_len, maxlen=pupil_buf_len)

        # ── IMU data ─────────────────────────────────────────────────────────
        imu_buf_len = IMU_WINDOW * 100   # 100 Hz IMU
        self._imu_acc = np.zeros((3, imu_buf_len), dtype=np.float32)
        self._imu_gyr = np.zeros((3, imu_buf_len), dtype=np.float32)
        self._imu_col = 0

        # ── Hand data ────────────────────────────────────────────────────────
        self._hand_data: list[float] = [0.0] * (len(HAND_BONES) * 7)
        self._finger_bends_l = [0.0] * 5
        self._finger_bends_r = [0.0] * 5

        # ── Sample rate counters ─────────────────────────────────────────────
        self._rate_counts = {LSL_EEG: 0, LSL_GAZE: 0, LSL_IMU: 0, LSL_HANDS: 0,
                             LSL_NEON_GAZE: 0, LSL_NEON_IMU: 0}
        self._rate_hz     = {LSL_EEG: 0.0, LSL_GAZE: 0.0, LSL_IMU: 0.0, LSL_HANDS: 0.0,
                             LSL_NEON_GAZE: 0.0, LSL_NEON_IMU: 0.0}
        self._rate_t0     = time.time()
        self._hands_nonzero = 0     # how many channels are nonzero

        self._t0 = time.time()

        # Recording
        self._recording = False
        self._rec_t0    = 0.0
        self._lr        = _LabRecorderClient()

        pg.setConfigOptions(antialias=True, background="#0d0d0d", foreground="#cccccc")
        self._build_ui()
        self._start_lsl()

    # ── UI ─────────────────────────────────────────────────────────────────────

    def _build_ui(self) -> None:
        central = QtWidgets.QWidget()
        self.setCentralWidget(central)
        root = QtWidgets.QVBoxLayout(central)
        root.setContentsMargins(8, 6, 8, 6)
        root.setSpacing(4)

        # ── Header ───────────────────────────────────────────────────────────
        hdr = QtWidgets.QHBoxLayout()
        title = QtWidgets.QLabel("NETHOLABS  MOBILE RECORDING")
        title.setStyleSheet(
            "color:#44ccff;font-size:14px;font-weight:bold;font-family:monospace;")
        hdr.addWidget(title)
        hdr.addStretch()

        self._dots: dict[str, QtWidgets.QLabel] = {}
        for key, label in [(LSL_EEG, "EEG"), (LSL_GAZE, "Tobii"),
                           (LSL_IMU, "IMU"), (LSL_HANDS, "Gloves"),
                           (LSL_NEON_GAZE, "Neon")]:
            d = QtWidgets.QLabel(f"● {label}")
            d.setStyleSheet(
                "color:#444;font-size:12px;font-family:monospace;margin:0 6px;")
            hdr.addWidget(d)
            self._dots[key] = d

        self._time_lbl = QtWidgets.QLabel("00:00:00")
        self._time_lbl.setStyleSheet(
            "color:#888;font-size:13px;font-family:monospace;")
        hdr.addWidget(self._time_lbl)
        root.addLayout(hdr)

        # ── Recording toolbar ────────────────────────────────────────────────
        rec_bar = QtWidgets.QHBoxLayout()
        rec_bar.setSpacing(6)

        self._lr_dot = QtWidgets.QLabel("● LabRecorder")
        self._lr_dot.setStyleSheet(
            "color:#ff4444;font-family:monospace;font-size:11px;font-weight:bold;")
        rec_bar.addWidget(self._lr_dot)
        rec_bar.addSpacing(6)

        save_lbl = QtWidgets.QLabel("Save:")
        save_lbl.setStyleSheet("color:#888;font-family:monospace;font-size:10px;")
        rec_bar.addWidget(save_lbl)

        self._save_dir_edit = QtWidgets.QLineEdit(DEFAULT_SAVE_DIR)
        self._save_dir_edit.setStyleSheet(
            "QLineEdit{background:#1a1a1a;color:#aaa;border:1px solid #333;"
            "font-family:monospace;font-size:10px;padding:1px 6px;border-radius:2px;}")
        self._save_dir_edit.setMinimumWidth(270)
        self._save_dir_edit.setMaximumHeight(22)
        rec_bar.addWidget(self._save_dir_edit)

        browse_btn = QtWidgets.QPushButton("…")
        browse_btn.setFixedSize(26, 22)
        browse_btn.setStyleSheet(
            "QPushButton{background:#222;color:#aaa;border:1px solid #333;"
            "border-radius:2px;}QPushButton:hover{background:#2d2d2d;}")
        browse_btn.clicked.connect(self._browse_save_dir)
        rec_bar.addWidget(browse_btn)

        open_btn = QtWidgets.QPushButton("Open folder")
        open_btn.setFixedHeight(22)
        open_btn.setStyleSheet(
            "QPushButton{background:#1a1a1a;color:#666;border:1px solid #2a2a2a;"
            "font-family:monospace;font-size:10px;padding:0 8px;border-radius:2px;}"
            "QPushButton:hover{color:#aaa;border-color:#444;}")
        open_btn.clicked.connect(self._open_recordings)
        rec_bar.addWidget(open_btn)

        rec_bar.addStretch()

        fname_lbl = QtWidgets.QLabel("File:")
        fname_lbl.setStyleSheet("color:#888;font-family:monospace;font-size:10px;")
        rec_bar.addWidget(fname_lbl)

        self._fname_edit = QtWidgets.QLineEdit(self._gen_filename())
        self._fname_edit.setStyleSheet(
            "QLineEdit{background:#1a1a1a;color:#aaa;border:1px solid #333;"
            "font-family:monospace;font-size:10px;padding:1px 6px;border-radius:2px;}")
        self._fname_edit.setFixedWidth(200)
        self._fname_edit.setMaximumHeight(22)
        rec_bar.addWidget(self._fname_edit)

        new_fn_btn = QtWidgets.QPushButton("↺")
        new_fn_btn.setFixedSize(22, 22)
        new_fn_btn.setToolTip("New timestamped filename")
        new_fn_btn.setStyleSheet(
            "QPushButton{background:#222;color:#aaa;border:1px solid #333;"
            "border-radius:2px;}QPushButton:hover{background:#2d2d2d;}")
        new_fn_btn.clicked.connect(
            lambda: self._fname_edit.setText(self._gen_filename()))
        rec_bar.addWidget(new_fn_btn)

        rec_bar.addSpacing(10)

        self._rec_btn = QtWidgets.QPushButton("  ⬤  START RECORDING  ")
        self._rec_btn.setFixedHeight(30)
        self._rec_btn.setStyleSheet(
            "QPushButton{background:#1a3a1a;color:#00cc44;border:2px solid #007722;"
            "font-family:monospace;font-size:12px;font-weight:bold;"
            "padding:0 18px;border-radius:4px;}"
            "QPushButton:hover{background:#1f4a1f;}")
        self._rec_btn.clicked.connect(self._on_rec_toggle)
        rec_bar.addWidget(self._rec_btn)

        self._rec_dur = QtWidgets.QLabel("00:00:00")
        self._rec_dur.setStyleSheet(
            "color:#444;font-family:monospace;font-size:14px;"
            "font-weight:bold;min-width:80px;")
        rec_bar.addWidget(self._rec_dur)

        root.addLayout(rec_bar)

        sep = QtWidgets.QFrame()
        sep.setFrameShape(QtWidgets.QFrame.HLine)
        sep.setStyleSheet("color:#1e1e1e;")
        root.addWidget(sep)

        # ── Body ─────────────────────────────────────────────────────────────
        body = QtWidgets.QHBoxLayout()
        body.setSpacing(6)
        root.addLayout(body)

        left  = QtWidgets.QVBoxLayout(); left.setSpacing(5)
        right = QtWidgets.QVBoxLayout(); right.setSpacing(5)
        body.addLayout(left,  stretch=60)
        body.addLayout(right, stretch=40)

        # ════════════════════════════════════════
        # LEFT COLUMN
        # ════════════════════════════════════════

        # ── EEG multichannel traces ──────────────────────────────────────────
        eeg_lbl = QtWidgets.QLabel("EEG  —  DSI-24  (8 key channels, 5 s window)")
        eeg_lbl.setStyleSheet(
            "color:#ff9944;font-family:monospace;font-size:10px;")
        left.addWidget(eeg_lbl)

        self._eeg_plot = pg.PlotWidget()
        self._eeg_plot.setMinimumHeight(220)
        self._eeg_plot.setXRange(0, EEG_WINDOW, padding=0)
        self._eeg_plot.disableAutoRange()
        self._eeg_plot.showGrid(x=True, y=True, alpha=0.10)
        self._eeg_plot.setLabel("bottom", "Time (s)", color="#888", size="8pt")
        self._eeg_plot.getAxis("left").setStyle(showValues=False)
        self._eeg_plot.setLabel("left", "Channels", color="#888", size="8pt")

        self._eeg_curves = []
        self._eeg_labels_items = []
        for i, (ch_name, color) in enumerate(zip(TRACE_CHANNELS, TRACE_COLORS)):
            curve = self._eeg_plot.plot(
                pen=pg.mkPen(color, width=1.2), name=ch_name)
            self._eeg_curves.append(curve)
            ti = pg.TextItem(ch_name, color=color, anchor=(1.0, 0.5))
            ti.setFont(QtGui.QFont("monospace", 8))
            self._eeg_plot.addItem(ti)
            self._eeg_labels_items.append(ti)

        left.addWidget(self._eeg_plot)

        self._eeg_info_lbl = QtWidgets.QLabel("")
        self._eeg_info_lbl.setStyleSheet(
            "color:#555;font-family:monospace;font-size:9px;")
        left.addWidget(self._eeg_info_lbl)

        # ── Topomap + Band power row ────────────────────────────────────────
        topo_band_row = QtWidgets.QHBoxLayout()
        topo_band_row.setSpacing(8)
        left.addLayout(topo_band_row)

        # Topomap
        topo_col = QtWidgets.QVBoxLayout()
        topo_col.setSpacing(2)
        topo_lbl = QtWidgets.QLabel("EEG Scalp Topomap  (10-20 system)")
        topo_lbl.setStyleSheet(
            "color:#ff8888;font-family:monospace;font-size:10px;")
        topo_col.addWidget(topo_lbl)

        gv = pg.GraphicsView()
        gv.setBackground("#0d0d0d")
        gv.setMinimumHeight(220)
        gv.setMaximumHeight(280)

        vb = pg.ViewBox()
        vb.setAspectLocked(True)
        vb.setRange(QtCore.QRectF(-1.3, -1.3, 2.6, 2.6), padding=0)
        vb.disableAutoRange()
        gv.setCentralItem(vb)

        self._topo_img = pg.ImageItem(
            np.zeros((_TopoInterp.RES, _TopoInterp.RES, 4), dtype=np.uint8))
        self._topo_img.setRect(QtCore.QRectF(-1.15, -1.15, 2.3, 2.3))
        vb.addItem(self._topo_img)

        # Head outline
        th = np.linspace(0, 2 * np.pi, 256)
        vb.addItem(pg.PlotDataItem(
            np.cos(th), np.sin(th), pen=pg.mkPen("#ffffff", width=2)))
        # Nose
        th_n = np.linspace(np.pi * 0.42, np.pi * 0.58, 30)
        vb.addItem(pg.PlotDataItem(
            0.18 * np.cos(th_n + np.pi / 2),
            1.0  + 0.18 * np.sin(th_n + np.pi / 2),
            pen=pg.mkPen("#ffffff", width=2)))
        # Ears
        for sign in (-1, 1):
            th_e = np.linspace(-np.pi * 0.18, np.pi * 0.18, 20)
            vb.addItem(pg.PlotDataItem(
                sign * (1.0 + 0.12 * np.cos(th_e)),
                0.12 * np.sin(th_e),
                pen=pg.mkPen("#ffffff", width=2)))
        # Labels
        for txt, tx, ty in (("FRONT", 0, 1.12), ("BACK", 0, -1.12)):
            ti = pg.TextItem(txt, color="#666666", anchor=(0.5, 0.5))
            ti.setFont(QtGui.QFont("monospace", 7))
            ti.setPos(tx, ty)
            vb.addItem(ti)
        for region, rx, ry in _EEG_REGIONS:
            ti = pg.TextItem(region, color="#aaaaaa", anchor=(0.5, 0.5))
            ti.setFont(QtGui.QFont("monospace", 7))
            ti.setPos(rx, ry)
            vb.addItem(ti)

        self._topo_dots = pg.ScatterPlotItem(
            size=10, pen=pg.mkPen("#ffffff", width=1.2),
            brush=pg.mkBrush(30, 30, 30, 200))
        vb.addItem(self._topo_dots)

        # Electrode labels will be added after first EEG sample
        self._topo_vb = vb
        self._topo_elec_labels: list[pg.TextItem] = []

        topo_col.addWidget(gv)
        topo_band_row.addLayout(topo_col, stretch=55)

        # Band power bars
        band_col = QtWidgets.QVBoxLayout()
        band_col.setSpacing(2)
        band_lbl = QtWidgets.QLabel("EEG Band Power  (global mean)")
        band_lbl.setStyleSheet(
            "color:#44ff88;font-family:monospace;font-size:10px;")
        band_col.addWidget(band_lbl)

        self._band_plot = pg.PlotWidget()
        self._band_plot.setMinimumHeight(220)
        self._band_plot.setMaximumHeight(280)
        self._band_plot.setXRange(-0.5, len(BAND_NAMES) - 0.5, padding=0.1)
        self._band_plot.setYRange(0, 100, padding=0.05)
        self._band_plot.setLabel("left", "Power (a.u.)", color="#888", size="8pt")
        self._band_plot.showGrid(y=True, alpha=0.12)

        # Custom x-axis labels
        ax = self._band_plot.getAxis("bottom")
        ax.setTicks([[(i, name) for i, name in enumerate(BAND_NAMES)]])

        brushes = [pg.mkBrush(c) for c in BAND_COLORS]
        self._band_bars = pg.BarGraphItem(
            x=np.arange(len(BAND_NAMES), dtype=float),
            height=np.zeros(len(BAND_NAMES)),
            width=0.7, brushes=brushes)
        self._band_plot.addItem(self._band_bars)

        band_col.addWidget(self._band_plot)
        topo_band_row.addLayout(band_col, stretch=45)

        # ── Hand tracking bars ───────────────────────────────────────────────
        hand_lbl = QtWidgets.QLabel(
            "Hand Tracking  —  StretchSense  (finger flex, degrees)")
        hand_lbl.setStyleSheet(
            "color:#cc66ff;font-family:monospace;font-size:10px;")
        left.addWidget(hand_lbl)

        self._hand_plot = pg.PlotWidget()
        self._hand_plot.setMinimumHeight(90)
        self._hand_plot.setMaximumHeight(130)
        self._hand_plot.setXRange(-0.5, 9.5, padding=0.05)
        self._hand_plot.setYRange(0, 180, padding=0.05)
        self._hand_plot.setLabel("left", "Flex (°)", color="#888", size="8pt")
        self._hand_plot.showGrid(y=True, alpha=0.10)

        finger_labels = _FINGERS_L + _FINGERS_R
        ax_h = self._hand_plot.getAxis("bottom")
        ax_h.setTicks([[(i, n) for i, n in enumerate(finger_labels)]])

        hand_brushes = ([pg.mkBrush("#cc66ff")] * 5 +
                        [pg.mkBrush("#66ccff")] * 5)
        self._hand_bars = pg.BarGraphItem(
            x=np.arange(10, dtype=float),
            height=np.zeros(10),
            width=0.65, brushes=hand_brushes)
        self._hand_plot.addItem(self._hand_bars)

        # Separator between left and right hands
        self._hand_plot.addItem(pg.InfiniteLine(
            pos=4.5, angle=90,
            pen=pg.mkPen("#555", width=1, style=QtCore.Qt.DashLine)))
        left_lbl = pg.TextItem("LEFT", color="#cc66ff", anchor=(0.5, 0))
        left_lbl.setFont(QtGui.QFont("monospace", 8))
        left_lbl.setPos(2.0, 170)
        self._hand_plot.addItem(left_lbl)
        right_lbl = pg.TextItem("RIGHT", color="#66ccff", anchor=(0.5, 0))
        right_lbl.setFont(QtGui.QFont("monospace", 8))
        right_lbl.setPos(7.0, 170)
        self._hand_plot.addItem(right_lbl)

        left.addWidget(self._hand_plot)

        # ════════════════════════════════════════
        # RIGHT COLUMN
        # ════════════════════════════════════════

        # ── Gaze scatter ─────────────────────────────────────────────────────
        glbl = QtWidgets.QLabel("Gaze Position  (Tobii / Neon)")
        glbl.setStyleSheet(
            "color:#ffcc44;font-family:monospace;font-size:10px;")
        right.addWidget(glbl)

        self._gaze_plot = pg.PlotWidget()
        self._gaze_plot.setMinimumHeight(200)
        self._gaze_plot.setMaximumHeight(260)
        self._gaze_plot.setXRange(0.0, 1.0, padding=0.04)
        self._gaze_plot.setYRange(0.0, 1.0, padding=0.04)
        self._gaze_plot.disableAutoRange()
        self._gaze_plot.showGrid(x=True, y=True, alpha=0.12)
        self._gaze_plot.setLabel("bottom", "X", color="#888", size="8pt")
        self._gaze_plot.setLabel("left",   "Y", color="#888", size="8pt")
        self._gaze_plot.plot([0,1,1,0,0], [0,0,1,1,0],
                             pen=pg.mkPen("#333", width=1.5))
        self._gaze_scatter = pg.ScatterPlotItem(
            size=6, pen=None, brush=pg.mkBrush(255, 200, 0, 200))
        self._gaze_plot.addItem(self._gaze_scatter)
        self._gaze_cross_h = pg.InfiniteLine(
            angle=0,  pen=pg.mkPen("#ffffff55", width=1))
        self._gaze_cross_v = pg.InfiniteLine(
            angle=90, pen=pg.mkPen("#ffffff55", width=1))
        self._gaze_plot.addItem(self._gaze_cross_h)
        self._gaze_plot.addItem(self._gaze_cross_v)
        right.addWidget(self._gaze_plot)

        # ── IMU traces ───────────────────────────────────────────────────────
        imu_lbl = QtWidgets.QLabel("Head IMU  (Tobii / Neon  accel + gyro)")
        imu_lbl.setStyleSheet(
            "color:#66ccff;font-family:monospace;font-size:10px;")
        right.addWidget(imu_lbl)

        self._imu_plot = pg.PlotWidget()
        self._imu_plot.setMinimumHeight(150)
        self._imu_plot.setMaximumHeight(200)
        self._imu_plot.setXRange(0, IMU_WINDOW, padding=0)
        self._imu_plot.disableAutoRange()
        self._imu_plot.showGrid(x=True, y=True, alpha=0.10)
        self._imu_plot.setLabel("bottom", "Time (s)", color="#888", size="8pt")
        self._imu_plot.addLegend(offset=(10, 10))

        imu_colors = ["#ff4444", "#44ff44", "#4444ff",
                       "#ff8844", "#44ff88", "#4488ff"]
        imu_names  = ["ax", "ay", "az", "gx", "gy", "gz"]
        self._imu_curves = []
        for color, name in zip(imu_colors, imu_names):
            c = self._imu_plot.plot(
                pen=pg.mkPen(color, width=1.2), name=name)
            self._imu_curves.append(c)

        right.addWidget(self._imu_plot)

        # ── Pupil diameter ───────────────────────────────────────────────────
        pupil_lbl = QtWidgets.QLabel("Pupil Diameter  (Tobii / Neon  L + R)")
        pupil_lbl.setStyleSheet(
            "color:#88ff88;font-family:monospace;font-size:10px;")
        right.addWidget(pupil_lbl)

        self._pupil_plot = pg.PlotWidget()
        self._pupil_plot.setMinimumHeight(80)
        self._pupil_plot.setMaximumHeight(120)
        self._pupil_plot.setXRange(0, PUPIL_WINDOW, padding=0)
        self._pupil_plot.setYRange(0, 8, padding=0.05)
        self._pupil_plot.disableAutoRange()
        self._pupil_plot.showGrid(x=True, y=True, alpha=0.10)
        self._pupil_plot.setLabel("bottom", "Time (s)", color="#888", size="8pt")
        self._pupil_plot.setLabel("left", "mm", color="#888", size="8pt")
        self._pupil_plot.addLegend(offset=(10, 10))

        self._pupil_curve_l = self._pupil_plot.plot(
            pen=pg.mkPen("#ff6666", width=1.5), name="Left")
        self._pupil_curve_r = self._pupil_plot.plot(
            pen=pg.mkPen("#6699ff", width=1.5), name="Right")
        right.addWidget(self._pupil_plot)

        # ── Stream rates status bar ──────────────────────────────────────────
        self._rates_lbl = QtWidgets.QLabel(
            "EEG: --  |  Gaze: --  |  IMU: --  |  Gloves: --")
        self._rates_lbl.setStyleSheet(
            "color:#555;font-family:monospace;font-size:10px;"
            "padding:4px 0;")
        right.addWidget(self._rates_lbl)

        # ── Global style ─────────────────────────────────────────────────────
        self.setStyleSheet(
            "QMainWindow,QWidget{background:#0d0d0d;}"
            "QLabel{color:#ccc;background:transparent;}")

        # ── Timers ───────────────────────────────────────────────────────────
        self._disp_timer = QtCore.QTimer(self)
        self._disp_timer.setInterval(50)
        self._disp_timer.timeout.connect(self._refresh)
        self._disp_timer.start()

        self._clock_timer = QtCore.QTimer(self)
        self._clock_timer.setInterval(1000)
        self._clock_timer.timeout.connect(self._tick)
        self._clock_timer.start()

        self._lr_timer = QtCore.QTimer(self)
        self._lr_timer.setInterval(3000)
        self._lr_timer.timeout.connect(self._check_lr)
        self._lr_timer.start()
        self._check_lr()

    # ── LSL ────────────────────────────────────────────────────────────────────

    def _start_lsl(self) -> None:
        self._worker = _LSLWorker()
        self._worker.sig_eeg.connect(self._on_eeg)
        self._worker.sig_gaze.connect(self._on_gaze)
        self._worker.sig_imu.connect(self._on_imu)
        self._worker.sig_hands.connect(self._on_hands)
        self._worker.sig_neon_gaze.connect(self._on_neon_gaze)
        self._worker.sig_neon_imu.connect(self._on_neon_imu)
        self._worker.sig_status.connect(self._on_status)
        self._worker.start()

    # ── Data slots ─────────────────────────────────────────────────────────────

    def _on_eeg(self, sample: list) -> None:
        n = min(len(sample), EEG_N_CH)
        buf_len = self._eeg_buf.shape[1]
        col     = self._eeg_col % buf_len
        self._eeg_buf[:n, col] = sample[:n]
        self._eeg_col += 1
        self._rate_counts[LSL_EEG] += 1

        # Update topo values (running mean for smoothing)
        arr = np.array(sample[:n], dtype=np.float32)
        arr[~np.isfinite(arr)] = 0.0
        self._topo_values[:n] = arr
        self._topo_baseline[:n] += 0.005 * (arr - self._topo_baseline[:n])

    def _on_gaze(self, sample: list) -> None:
        self._rate_counts[LSL_GAZE] += 1
        # gaze2d_x, gaze2d_y, gaze3d_x/y/z, pupil_left, pupil_right, ...
        if len(sample) >= 7:
            gx, gy = sample[0], sample[1]
            if 0.0 < gx < 1.0 and 0.0 < gy < 1.0:
                self._gaze_x.append(float(gx))
                self._gaze_y.append(1.0 - float(gy))
            self._pupil_l.append(float(sample[5]))
            self._pupil_r.append(float(sample[6]))

    def _on_imu(self, sample: list) -> None:
        self._rate_counts[LSL_IMU] += 1
        # accel_x/y/z, gyro_x/y/z, mag_x/y/z
        buf_len = self._imu_acc.shape[1]
        col     = self._imu_col % buf_len
        if len(sample) >= 6:
            self._imu_acc[:, col] = sample[0:3]
            self._imu_gyr[:, col] = sample[3:6]
        self._imu_col += 1

    def _on_hands(self, sample: list) -> None:
        self._rate_counts[LSL_HANDS] += 1
        self._hand_data = sample
        self._hands_nonzero = sum(1 for v in sample if abs(v) > 0.001)
        # Compute finger bends.
        for i, fname in enumerate(_FINGERS_L):
            bones = _FINGER_BONE_MAP_L[fname]
            self._finger_bends_l[i] = _finger_bend(sample, bones)
        for i, fname in enumerate(_FINGERS_R):
            bones = _FINGER_BONE_MAP_R[fname]
            self._finger_bends_r[i] = _finger_bend(sample, bones)

    def _on_neon_gaze(self, sample: list) -> None:
        self._rate_counts[LSL_NEON_GAZE] += 1
        # Neon channels: gaze_x(px), gaze_y(px), worn, pupil_L(mm), pupil_R(mm), ...
        if len(sample) >= 5:
            gx = float(sample[0]) / _NEON_SCENE_W
            gy = float(sample[1]) / _NEON_SCENE_H
            if 0.0 < gx < 1.0 and 0.0 < gy < 1.0:
                self._gaze_x.append(gx)
                self._gaze_y.append(1.0 - gy)
            pd_l = float(sample[3])
            pd_r = float(sample[4])
            if pd_l > 0:
                self._pupil_l.append(pd_l)
            if pd_r > 0:
                self._pupil_r.append(pd_r)

    def _on_neon_imu(self, sample: list) -> None:
        self._rate_counts[LSL_NEON_IMU] += 1
        # Neon IMU channels: accel_x/y/z, gyro_x/y/z, quat_x/y/z/w
        buf_len = self._imu_acc.shape[1]
        col     = self._imu_col % buf_len
        if len(sample) >= 6:
            self._imu_acc[:, col] = sample[0:3]
            self._imu_gyr[:, col] = sample[3:6]
        self._imu_col += 1

    def _on_status(self, status: dict) -> None:
        for name, ok in status.items():
            if name in self._dots:
                self._set_dot(name, ok)
            # Light the Neon dot when either Neon stream connects
            if name == LSL_NEON_IMU and ok:
                self._set_dot(LSL_NEON_GAZE, True)

        # Initialize topomap on first EEG connection
        if LSL_EEG in status and status[LSL_EEG] and not self._topo_ready:
            self._init_topomap()

    def _init_topomap(self) -> None:
        """Build the scalp topomap interpolator from known electrode positions."""
        # We use the fixed DSI-24 channel list
        labels = list(_EEG_POS_MAP.keys())
        positions = np.array([_EEG_POS_MAP[l] for l in labels], dtype=np.float32)

        self._topo_positions = positions
        self._topo_interp    = _TopoInterp(positions)
        self._topo_ready     = True

        # Build EEG label lookup (match headset channel order to our position map)
        self._eeg_labels = list(_EEG_POS_MAP.keys())
        self._eeg_label_idx = {name: i for i, name in enumerate(self._eeg_labels)}

        # Add electrode labels to topomap
        for name, (ex, ey) in _EEG_POS_MAP.items():
            ti = pg.TextItem(name, color="#cccccc", anchor=(0.5, 0.5))
            ti.setFont(QtGui.QFont("monospace", 6))
            ti.setPos(ex, ey)
            self._topo_vb.addItem(ti)
            self._topo_elec_labels.append(ti)

        self._eeg_info_lbl.setText(
            f"EEG connected: {len(labels)} ch @ {EEG_HZ} Hz | "
            f"Topomap: {len(labels)} electrodes")
        self._eeg_info_lbl.setStyleSheet(
            "color:#44ff88;font-family:monospace;font-size:9px;")

    # ── Display refresh ────────────────────────────────────────────────────────

    def _refresh(self) -> None:
        buf_len = self._eeg_buf.shape[1]
        total   = self._eeg_col
        n_valid = min(total, buf_len)

        # ── EEG traces ───────────────────────────────────────────────────────
        if n_valid > 10:
            x_ax = np.linspace(0, EEG_WINDOW, n_valid)
            # Reconstruct ordered data
            if total >= buf_len:
                start = total % buf_len
                ordered = np.concatenate(
                    [self._eeg_buf[:, start:], self._eeg_buf[:, :start]], axis=1)
            else:
                ordered = self._eeg_buf[:, :n_valid]

            # Map channel names to indices
            ch_indices = []
            for ch_name in TRACE_CHANNELS:
                if ch_name in _EEG_POS_MAP:
                    # Index in the expected DSI-24 montage order
                    all_labels = list(_EEG_POS_MAP.keys())
                    idx = all_labels.index(ch_name) if ch_name in all_labels else None
                    if idx is not None and idx < EEG_N_CH:
                        ch_indices.append(idx)
                    else:
                        ch_indices.append(0)
                else:
                    ch_indices.append(0)

            spacing = 80.0   # µV offset between channels
            for i, (curve, ch_idx) in enumerate(
                    zip(self._eeg_curves, ch_indices)):
                trace = ordered[ch_idx, :n_valid].copy()
                # Remove DC offset
                trace -= np.mean(trace)
                offset = (len(TRACE_CHANNELS) - 1 - i) * spacing
                curve.setData(x_ax, trace + offset)
                self._eeg_labels_items[i].setPos(-0.02, offset)

            self._eeg_plot.setYRange(
                -spacing * 0.5,
                (len(TRACE_CHANNELS) - 0.5) * spacing,
                padding=0.02)

            # ── Band power (FFT on recent 1 s window) ───────────────────────
            window = min(n_valid, EEG_HZ)   # 1 second
            recent = ordered[:, -window:]
            # Average across all EEG channels (exclude TRG = last channel)
            n_eeg = min(23, EEG_N_CH)
            mean_sig = recent[:n_eeg, :].mean(axis=0)

            if len(mean_sig) > 32:
                # Hanning window
                w = np.hanning(len(mean_sig))
                fft_vals = np.abs(np.fft.rfft(mean_sig * w)) ** 2
                freqs    = np.fft.rfftfreq(len(mean_sig), d=1.0 / EEG_HZ)
                powers   = np.zeros(len(BAND_NAMES), dtype=np.float32)
                for bi, (f_lo, f_hi) in enumerate(BAND_RANGES):
                    mask = (freqs >= f_lo) & (freqs < f_hi)
                    if mask.any():
                        powers[bi] = fft_vals[mask].mean()
                # Normalize for display
                total_p = powers.sum()
                if total_p > 0:
                    powers = powers / total_p * 100.0
                self._band_power = powers

            self._band_bars.setOpts(height=self._band_power)

        # ── Topomap ──────────────────────────────────────────────────────────
        if self._topo_ready and self._topo_interp is not None:
            delta = self._topo_values - self._topo_baseline
            n_pos = len(self._topo_positions)
            vals  = delta[:n_pos]
            std   = max(float(np.std(vals)), 1e-9)
            vmin, vmax = -2 * std, 2 * std
            rgba = self._topo_interp.to_rgba(vals, vmin, vmax)
            self._topo_img.setImage(rgba.transpose(1, 0, 2), autoLevels=False)

            # Electrode dots colored by value
            nv  = np.clip((vals - vmin) / (vmax - vmin + 1e-9), 0, 1)
            lut = _TOPO_CMAP.getLookupTable(nPts=256, alpha=True)
            spots = []
            for i, (ex, ey) in enumerate(self._topo_positions):
                if i < len(nv):
                    ci = int(nv[i] * 255)
                    spots.append({
                        "pos": (ex, ey),
                        "brush": pg.mkBrush(
                            int(lut[ci][0]), int(lut[ci][1]),
                            int(lut[ci][2]), 230),
                        "pen": pg.mkPen("#ffffff", width=1.2),
                        "size": 10,
                    })
            if spots:
                self._topo_dots.setData(spots=spots)

        # ── Gaze ─────────────────────────────────────────────────────────────
        n_gaze = len(self._gaze_x)
        if n_gaze > 0:
            alphas = np.linspace(15, 230, n_gaze, dtype=int)
            self._gaze_scatter.setData(
                spots=[{"pos": (self._gaze_x[i], self._gaze_y[i]),
                        "brush": pg.mkBrush(255, 200, 0, int(alphas[i]))}
                       for i in range(n_gaze)])
            self._gaze_cross_h.setValue(self._gaze_y[-1])
            self._gaze_cross_v.setValue(self._gaze_x[-1])

        # ── IMU ──────────────────────────────────────────────────────────────
        imu_total = self._imu_col
        imu_len   = self._imu_acc.shape[1]
        imu_valid = min(imu_total, imu_len)
        if imu_valid > 10:
            x_imu = np.linspace(0, IMU_WINDOW, imu_valid)
            if imu_total >= imu_len:
                start = imu_total % imu_len
                acc_o = np.concatenate(
                    [self._imu_acc[:, start:], self._imu_acc[:, :start]], axis=1)
                gyr_o = np.concatenate(
                    [self._imu_gyr[:, start:], self._imu_gyr[:, :start]], axis=1)
            else:
                acc_o = self._imu_acc[:, :imu_valid]
                gyr_o = self._imu_gyr[:, :imu_valid]

            for ax_i in range(3):
                self._imu_curves[ax_i].setData(x_imu, acc_o[ax_i])
                self._imu_curves[ax_i + 3].setData(x_imu, gyr_o[ax_i])

            # Auto-range Y
            all_vals = np.concatenate([acc_o.ravel(), gyr_o.ravel()])
            if len(all_vals) > 0:
                ymin = float(np.nanmin(all_vals))
                ymax = float(np.nanmax(all_vals))
                margin = max(abs(ymax - ymin) * 0.1, 0.1)
                self._imu_plot.setYRange(ymin - margin, ymax + margin, padding=0)

        # ── Pupil diameter ───────────────────────────────────────────────────
        pl = np.array(self._pupil_l, dtype=np.float32)
        pr = np.array(self._pupil_r, dtype=np.float32)
        x_pup = np.linspace(0, PUPIL_WINDOW, len(pl))
        self._pupil_curve_l.setData(x_pup, pl)
        self._pupil_curve_r.setData(x_pup, pr)

        # Auto Y range based on actual pupil values
        all_pup = np.concatenate([pl[pl > 0], pr[pr > 0]])
        if len(all_pup) > 10:
            self._pupil_plot.setYRange(
                max(0, float(all_pup.min()) - 0.5),
                float(all_pup.max()) + 0.5, padding=0)

        # ── Hand tracking ────────────────────────────────────────────────────
        bends = self._finger_bends_l + self._finger_bends_r
        self._hand_bars.setOpts(height=bends)

    # ── Helpers ────────────────────────────────────────────────────────────────

    def _set_dot(self, key: str, active: bool) -> None:
        if key not in self._dots:
            return
        self._dots[key].setStyleSheet(
            f"color:{'#00ff55' if active else '#444444'};"
            "font-size:12px;font-family:monospace;margin:0 6px;")

    @staticmethod
    def _gen_filename() -> str:
        return datetime.datetime.now().strftime("mobile_%Y%m%d_%H%M%S.xdf")

    def _browse_save_dir(self) -> None:
        d = QtWidgets.QFileDialog.getExistingDirectory(
            self, "Select recording folder",
            self._save_dir_edit.text() or DEFAULT_SAVE_DIR)
        if d:
            self._save_dir_edit.setText(d)

    def _open_recordings(self) -> None:
        path = self._save_dir_edit.text() or DEFAULT_SAVE_DIR
        os.makedirs(path, exist_ok=True)
        subprocess.Popen(["explorer", os.path.normpath(path)])

    def _check_lr(self) -> None:
        alive = self._lr.is_alive()
        if alive:
            self._lr_dot.setText("● LabRecorder  connected")
            self._lr_dot.setStyleSheet(
                "color:#00ff55;font-family:monospace;font-size:11px;font-weight:bold;")
        else:
            self._lr_dot.setText("● LabRecorder  not running")
            self._lr_dot.setStyleSheet(
                "color:#ff4444;font-family:monospace;font-size:11px;font-weight:bold;")

    def _on_rec_toggle(self) -> None:
        if not self._recording:
            save_dir = self._save_dir_edit.text().strip() or DEFAULT_SAVE_DIR
            filename = self._fname_edit.text().strip() or self._gen_filename()
            ok = self._lr.start(save_dir, filename)
            if ok:
                self._recording = True
                self._rec_t0    = time.time()
                self._rec_btn.setText("  ■  STOP RECORDING  ")
                self._rec_btn.setStyleSheet(
                    "QPushButton{background:#3a0000;color:#ff4444;"
                    "border:2px solid #ff1111;font-family:monospace;"
                    "font-size:12px;font-weight:bold;padding:0 18px;"
                    "border-radius:4px;}QPushButton:hover{background:#4a0000;}")
                full = os.path.join(save_dir, filename)
                print(f"[Recording] Started → {full}")
            else:
                QtWidgets.QMessageBox.warning(
                    self, "LabRecorder not responding",
                    "Could not contact LabRecorder on port 22345.\n\n"
                    "Make sure LabRecorder is open (start_mobile.bat launches it),\n"
                    "then click START RECORDING again.")
        else:
            elapsed = int(time.time() - self._rec_t0)
            self._lr.stop()
            self._recording = False
            self._rec_btn.setText("  ⬤  START RECORDING  ")
            self._rec_btn.setStyleSheet(
                "QPushButton{background:#1a3a1a;color:#00cc44;"
                "border:2px solid #007722;font-family:monospace;"
                "font-size:12px;font-weight:bold;padding:0 18px;"
                "border-radius:4px;}QPushButton:hover{background:#1f4a1f;}")
            self._rec_dur.setStyleSheet(
                "color:#444;font-family:monospace;font-size:14px;"
                "font-weight:bold;min-width:80px;")
            m, s = elapsed // 60, elapsed % 60
            print(f"[Recording] Stopped  ({m:02d}:{s:02d})")
            self._fname_edit.setText(self._gen_filename())

    def _tick(self) -> None:
        s = int(time.time() - self._t0)
        self._time_lbl.setText(
            f"{s//3600:02d}:{(s%3600)//60:02d}:{s%60:02d}")

        # Update stream rate display.
        now = time.time()
        dt  = now - self._rate_t0
        if dt > 0.5:
            for key in self._rate_counts:
                self._rate_hz[key] = self._rate_counts[key] / dt
                self._rate_counts[key] = 0
            self._rate_t0 = now

            def _fmt(key, label):
                hz = self._rate_hz[key]
                if hz > 0.5:
                    extra = ""
                    if key == LSL_HANDS and self._hands_nonzero == 0:
                        extra = " (zeros!)"
                    return f"{label}: {hz:.0f} Hz{extra}"
                return f"{label}: --"

            parts = [
                _fmt(LSL_EEG,   "EEG"),
                _fmt(LSL_GAZE,  "Tobii"),
                _fmt(LSL_NEON_GAZE, "Neon"),
                _fmt(LSL_IMU,   "IMU"),
                _fmt(LSL_HANDS, "Gloves"),
            ]
            txt = "  |  ".join(parts)
            self._rates_lbl.setText(txt)

            # Color: green if all active, yellow if partial, grey if none
            active = sum(1 for k in self._rate_hz if self._rate_hz[k] > 0.5)
            if active >= 5:
                color = "#00ff55"
            elif active > 0:
                color = "#ccaa00"
            else:
                color = "#555"
            self._rates_lbl.setStyleSheet(
                f"color:{color};font-family:monospace;font-size:10px;"
                "padding:4px 0;")

        if self._recording:
            rs = int(time.time() - self._rec_t0)
            self._rec_dur.setText(
                f"{rs//3600:02d}:{(rs%3600)//60:02d}:{rs%60:02d}")
            self._rec_dur.setStyleSheet(
                "color:#ff4444;font-family:monospace;font-size:14px;"
                "font-weight:bold;min-width:80px;")

    def closeEvent(self, ev: QtGui.QCloseEvent) -> None:
        if self._recording:
            self._lr.stop()
        self._worker.requestInterruption()
        self._worker.wait(3000)
        ev.accept()


# ── Entry ──────────────────────────────────────────────────────────────────────

def main() -> None:
    app = QtWidgets.QApplication(sys.argv)
    app.setStyle("Fusion")
    pal = QtGui.QPalette()
    for role, col in (
        (QtGui.QPalette.Window,     (13, 13, 13)),
        (QtGui.QPalette.WindowText, (200, 200, 200)),
        (QtGui.QPalette.Base,       (20, 20, 20)),
        (QtGui.QPalette.Text,       (200, 200, 200)),
        (QtGui.QPalette.Button,     (40, 40, 40)),
        (QtGui.QPalette.ButtonText, (200, 200, 200)),
    ):
        pal.setColor(role, QtGui.QColor(*col))
    app.setPalette(pal)
    win = MobileDashboard()
    win.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
