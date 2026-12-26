"""overlay_gpu.py - the aurora drawn on the GPU (same look as overlay.py, almost none of its CPU cost).

The CPU aurora (overlay.py) repaints a full-screen translucent window 60 times a second with Qt's software painter:
about 13 ms per frame and about 160% of one CPU core, on the same GUI thread as everything else. This one is a Qt Quick
window: a small shader (aurora_gpu/aurora.frag) draws the glowing wavy border on the graphics card, the bubbles are
Qt Quick items that Qt animates itself, and the frames are paced by the monitor (144 Hz here), not by a Python timer.
Python only eases the loudness and the fade, and says when to spawn a bubble.

Which card: GPU_ADAPTER_INDEX picks the Direct3D adapter. On my machine 0 = the NVIDIA card (Whisper already works it)
and 1 = the AMD integrated GPU, which is the one the aurora should use. Run  python gpu_aurora_check.py  to see the
list on this PC. None = let Qt choose. Q_AURORA_ADAPTER (environment variable) overrides it.

Safety net: make_overlay() tries the GPU aurora and falls back to the CPU aurora by itself, and says why, if the
shader tools are missing, the shader does not compile, the QML fails, or the window never renders. Set
USE_GPU_AURORA = False (or the environment variable Q_AURORA=cpu) to force the CPU one.

The public interface is the same as AuroraOverlay's: active_changed, faded_out, set_level, set_dimmed, fade_in,
fade_out, toggle. The look (colors, thickness, speeds, fades) is still tuned in overlay.py: this file imports it.

Run  python overlay_gpu.py  to watch it with a fake loudness, without starting Q.
"""

import math
import os
import random
import subprocess
import sys
import time
from pathlib import Path
from dotenv import load_dotenv

load_dotenv(Path(__file__).parent / ".env")

# ---- Tunables ---------------------------------------------------------------
USE_GPU_AURORA = True
GPU_ADAPTER_INDEX = None       # None = let Qt pick safely; set Q_AURORA_ADAPTER / GPU_ADAPTER_INDEX in .env (e.g. 1 for iGPU)
PREWARM_TIMEOUT_S = 3.0        # how long to wait for the first rendered frame before giving up on the GPU
# -----------------------------------------------------------------------------

# Must be decided BEFORE Qt creates its first graphics device.
_adapter = (os.environ.get("Q_AURORA_ADAPTER") or os.environ.get("GPU_ADAPTER_INDEX") or "").strip()
if _adapter:
    os.environ["QT_D3D_ADAPTER_INDEX"] = _adapter
elif GPU_ADAPTER_INDEX is not None:
    os.environ.setdefault("QT_D3D_ADAPTER_INDEX", str(GPU_ADAPTER_INDEX))

from PySide6.QtCore import QCoreApplication, QEventLoop, QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QGuiApplication
from PySide6.QtQuick import QQuickView, QQuickWindow, QSGRendererInterface

from overlay import (BLACK, BUBBLE_COLORS, FADE_IN_S, FADE_OUT_S, FPS, GRADIENT_SPEED, MAX_BUBBLES, PAUSED_DIM, RED,
                     TASKBAR_GAP_PX, THICKNESS, WAVE_SPEED, WAVELENGTH_PX, WHITE, AuroraOverlay)

GPU_DIR = Path(__file__).parent / "aurora_gpu"


def _ensure_shader() -> None:
    """Compile aurora.frag to aurora.frag.qsb with Qt's own tool, once (and again whenever the .frag changes)."""
    src, dst = GPU_DIR / "aurora.frag", GPU_DIR / "aurora.frag.qsb"
    if dst.exists() and dst.stat().st_mtime >= src.stat().st_mtime:
        return
    code = ("import sys; from PySide6.scripts.pyside_tool import qsb; "
            "sys.argv = ['pyside6-qsb'] + sys.argv[1:]; qsb()")
    cmd = [sys.executable, "-c", code, "--glsl", "100 es,120,150", "--hlsl", "50", "--msl", "12",
           "-o", str(dst), str(src)]
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=120, creationflags=flags)
    if r.returncode != 0 or not dst.exists():
        tail = (r.stdout + r.stderr).strip()[-400:]
        raise RuntimeError(f"could not compile the shader with pyside6-qsb (the full PySide6 package has it): {tail}")
    print("[aurora] shader compiled")


class _Bridge(QObject):
    """Python -> QML messages."""
    spawnBubble = Signal(int, float, float, float, float, float, float, float, float, float)   # slot, x, y, vx, vy, r, life, red, green, blue
    clearBubbles = Signal()


def _hex(c) -> str:
    return "#%02x%02x%02x" % tuple(int(v) for v in c[:3])


class GpuAuroraOverlay(QObject):
    faded_out = Signal()            # emitted once the fade-out finishes and the window is hidden
    active_changed = Signal(bool)   # True when Q is summoned, False when dismissed

    def __init__(self, prewarm: bool = True) -> None:
        super().__init__()
        self.level = 0.0            # smoothed loudness, 0..1 (what we draw with)
        self.target_level = 0.0
        self.demo_mode = True       # fake loudness until real audio arrives
        self._progress = 0.0        # 0 = hidden, 1 = fully shown (moves at a steady rate)
        self._target = 0.0
        self.presence = 0.0         # _progress after easing (times the paused dimming)
        self._dim = 1.0
        self._dim_target = 1.0
        self._spin_offset = 0.0
        self._spin_from = 0.0
        self._spin_to = 0.0
        self._spin_t0 = None
        self._spin_dur = 0.45
        self._last_props = (None, None, None)    # avoid redundant QML setProperty calls every tick
        self._spawn_acc = 0.0
        self._busy = [0.0] * MAX_BUBBLES        # per bubble slot: when its bubble ends (0 = free)
        self._t0 = time.perf_counter()
        self._last = self._t0
        self._frames = 0

        _ensure_shader()
        if sys.platform == "win32":
            QQuickWindow.setGraphicsApi(QSGRendererInterface.GraphicsApi.Direct3D11)   # not OpenGL: it is flaky for transparency
        QQuickWindow.setDefaultAlphaBuffer(True)                                      # per-pixel transparency

        self._bridge = _Bridge()
        view = QQuickView()
        view.setFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool
                      | Qt.WindowType.WindowTransparentForInput | Qt.WindowType.WindowDoesNotAcceptFocus)
        view.setColor(QColor(0, 0, 0, 0))
        view.setResizeMode(QQuickView.ResizeMode.SizeRootObjectToView)
        view.rootContext().setContextProperty("bridge", self._bridge)
        self._place(view)
        view.setSource(QUrl.fromLocalFile(str(GPU_DIR / "aurora.qml")))
        if view.status() == QQuickView.Status.Error:
            raise RuntimeError("the aurora QML failed to load: " + "; ".join(e.toString() for e in view.errors()))
        self._view = view
        self._root = view.rootObject()
        for name, value in (("thick", float(THICKNESS)), ("wavelen", float(WAVELENGTH_PX)),
                            ("gradspeed", float(GRADIENT_SPEED)), ("waveSpeed", float(WAVE_SPEED)),
                            ("bubbleSlots", int(MAX_BUBBLES)), ("cRed", _hex(RED)), ("cWhite", _hex(WHITE)),
                            ("cBlack", _hex(BLACK))):
            self._root.setProperty(name, value)
        view.frameSwapped.connect(self._on_frame)

        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self._tick)

        if prewarm:
            self._prewarm()

    # ---- window --------------------------------------------------------------
    def _place(self, view=None) -> None:
        view = view or self._view
        geo = QGuiApplication.primaryScreen().geometry()
        geo.setHeight(geo.height() - TASKBAR_GAP_PX)      # leave a pixel free for the auto-hide taskbar
        view.setGeometry(geo)

    def _on_frame(self) -> None:
        self._frames += 1                                  # called by Qt's render thread: a plain counter is enough

    def _prewarm(self) -> None:
        """Show the (fully transparent) window once at start so the first summon has no graphics-device start-up
        hitch, and find out NOW whether the GPU path works at all."""
        self._view.show()
        t0 = time.perf_counter()
        while time.perf_counter() - t0 < PREWARM_TIMEOUT_S:
            QCoreApplication.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 20)
            if self._root.property("fxError") or self._frames >= 3:
                break
            time.sleep(0.01)
        self._view.hide()
        if self._root.property("fxError"):
            raise RuntimeError("the shader failed to load: " + str(self._root.property("fxLog")))
        if self._frames < 3:
            raise RuntimeError("the GPU window did not render (is GPU_ADAPTER_INDEX right? run gpu_aurora_check.py)")
        self._frames = 0

    # ---- the same interface as AuroraOverlay ---------------------------------------
    def set_level(self, level: float) -> None:
        """Feed real audio loudness (0..1). Turns the demo off."""
        self.demo_mode = False
        self.target_level = max(0.0, min(1.0, level))

    def set_dimmed(self, dimmed: bool) -> None:
        """Paused (I took over): the glow and the waves go quiet, and bubbles stop/clear immediately."""
        self._dim_target = PAUSED_DIM if dimmed else 1.0
        if dimmed:
            self.target_level = 0.0
            self._spawn_acc = 0.0
            self._busy = [0.0] * MAX_BUBBLES
            self._bridge.clearBubbles.emit()

    def spin_roundabout(self, direction: int = 1, duration_s: float = 0.45) -> None:
        """Quick 360-degree aurora sweep (forward on Eyes & Hands ON, reverse from current angle on OFF)."""
        self._spin_from = self._spin_offset
        self._spin_to = self._spin_offset + (360.0 if direction >= 0 else -360.0)
        self._spin_dur = max(0.15, float(duration_s))
        self._spin_t0 = time.perf_counter()

    def fade_in(self) -> None:
        self._target = 1.0
        self._dim_target = 1.0                             # every summon starts at full brightness
        self._spawn_acc = 0.0
        if not self.timer.isActive():
            self._place()
            self._view.show()
            self._last = time.perf_counter()               # otherwise the first dt would be huge
            self.timer.start(1000 // FPS)
        self.active_changed.emit(True)

    def fade_out(self) -> None:
        self._target = 0.0
        self._spawn_acc = 0.0
        self.active_changed.emit(False)

    def toggle(self) -> None:
        if self._target > 0.5:
            self.fade_out()
        else:
            self.fade_in()

    # ---- the loop: only numbers, no painting ----------------------------------------
    def _tick(self) -> None:
        now = time.perf_counter()
        dt = min(now - self._last, 0.05)
        self._last = now

        if self._progress < self._target:
            self._progress = min(self._target, self._progress + dt / FADE_IN_S)
        elif self._progress > self._target:
            self._progress = max(self._target, self._progress - dt / FADE_OUT_S)
        p = self._progress
        self._dim += (self._dim_target - self._dim) * min(1.0, 6.0 * dt)
        self.presence = p * p * (3 - 2 * p) * self._dim

        if self.demo_mode and self._dim_target >= 1.0:
            t = now - self._t0
            raw = 0.5 + 0.35 * math.sin(t * 1.1) + 0.15 * math.sin(t * 5.3)
            self.target_level = max(0.0, min(1.0, raw))
        rate = 12.0 if self.target_level > self.level else 4.0     # rise fast, fall slow, like an audio meter
        self.level += (self.target_level - self.level) * min(1.0, rate * dt)

        self._update_bubbles(dt, now)

        if self._progress == 0.0 and self._target == 0.0:
            self.timer.stop()                              # idle = nothing runs, the GPU sleeps
            self._view.hide()
            self._bridge.clearBubbles.emit()
            self._busy = [0.0] * MAX_BUBBLES
            self.faded_out.emit()
            return

        if self._spin_t0 is not None:
            u = min(1.0, (now - self._spin_t0) / self._spin_dur)
            e = u * u * (3.0 - 2.0 * u)                     # smoothstep ease-in-out
            self._spin_offset = self._spin_from + (self._spin_to - self._spin_from) * e
            if u >= 1.0:
                self._spin_t0 = None
        last_lvl, last_pres, last_spin = self._last_props
        if last_lvl is None or abs(self.level - last_lvl) > 1e-3:
            self._root.setProperty("level", self.level)
            last_lvl = self.level
        if last_pres is None or abs(self.presence - last_pres) > 1e-3:
            self._root.setProperty("presence", self.presence)
            last_pres = self.presence
        if last_spin is None or abs(self._spin_offset - last_spin) > 0.05:
            self._root.setProperty("spinOffset", self._spin_offset)
            last_spin = self._spin_offset
        self._last_props = (last_lvl, last_pres, last_spin)

    # ---- bubbles: Python decides WHEN and WHERE, Qt Quick animates them ---------------
    def _perimeter_point(self, s: float):
        """Distance s along the screen edge -> (x, y, inward_nx, inward_ny). Same as overlay.py."""
        w, h = self._view.width(), self._view.height()
        if s < w:                      # top edge, left -> right
            return s, 0, 0, 1
        s -= w
        if s < h:                      # right edge, top -> bottom
            return w, s, -1, 0
        s -= h
        if s < w:                      # bottom edge, right -> left
            return w - s, h, 0, -1
        s -= w                         # left edge, bottom -> top
        return 0, h - s, 1, 0

    def _update_bubbles(self, dt: float, now: float) -> None:
        if self._dim_target < 1.0 or self.level <= 0.06:
            self._spawn_acc = 0.0
            return
        self._spawn_acc += 22.0 * self.level * self.presence * dt     # louder -> more bubbles
        while self._spawn_acc >= 1.0:
            self._spawn_acc -= 1.0
            slot = next((i for i, until in enumerate(self._busy) if until <= now), None)
            if slot is None:
                break                                                       # all slots in use (MAX_BUBBLES)
            w = self._view.width()
            x = random.triangular(w * 0.12, w * 0.88, w * 0.5)
            y, nx, ny = 0.0, 0.0, 1.0
            speed = random.uniform(25, 70)                                  # px/s inward
            drift = random.uniform(-20, 20)                                 # px/s sideways
            depth = THICKNESS * random.uniform(0.2, 1.0)
            life = random.uniform(1.5, 3.0)
            r, g, b = random.choice(BUBBLE_COLORS)
            self._busy[slot] = now + life
            self._bridge.spawnBubble.emit(slot, x + nx * depth, y + ny * depth, nx * speed - ny * drift,
                                          ny * speed + nx * drift, random.uniform(3, 9), life,
                                          r / 255.0, g / 255.0, b / 255.0)


def make_overlay():
    """The GPU aurora if it works on this PC, otherwise the CPU aurora (and a line saying why)."""
    mode = os.environ.get("Q_AURORA", "gpu" if USE_GPU_AURORA else "cpu").lower()
    explicit = "Q_AURORA" in os.environ
    if mode != "cpu" and (sys.platform == "win32" or explicit):
        try:
            ov = GpuAuroraOverlay()
            adapter = os.environ.get("QT_D3D_ADAPTER_INDEX", "default")
            print(f"[aurora] GPU aurora ready (Direct3D 11, adapter {adapter})")
            return ov
        except Exception as exc:
            print(f"[aurora] GPU aurora unavailable, using the CPU aurora instead: {exc}")
    return AuroraOverlay()


if __name__ == "__main__":
    # Demo: the aurora with a fake loudness for 14 seconds, then it fades out. Needs no Q.
    app = QGuiApplication(sys.argv)                    # Qt Quick needs only the GUI application, no widgets
    ov = GpuAuroraOverlay()
    print("GPU aurora demo: it fades in, swells, then fades out and quits (about 16 s).")
    ov.faded_out.connect(app.quit)
    ov.fade_in()
    QTimer.singleShot(14000, ov.fade_out)
    sys.exit(app.exec())
