"""Aurora overlay: transparent, click-through, always-on-top animated border.

Phase 1, step 2: wavy border + rotating gradient + bubbles + a `level` hook
that Phase 2 will feed with real audio amplitude (0.0 - 1.0).
"""

import math
import random
import time

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QConicalGradient,
    QGuiApplication,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import QWidget

import theme

# ---- Tunables: play with these ------------------------------------------
FPS = 60
THICKNESS = 18            # base border depth in px
WAVELENGTH_PX = 420       # distance between wave crests
STEP_PX = 10              # sample spacing along the edge (smaller = smoother, slower)
GRADIENT_SPEED = 30      # degrees per second the colors travel around the screen
MAX_BUBBLES = 50
TASKBAR_GAP_PX = 1         # leave this many px free at the bottom (auto-hide taskbar)
WAVE_SPEED = 0.4
FADE_IN_S = 0.8            # seconds for the border to fade + swell in
FADE_OUT_S = 1.0           # seconds for it to fade + shrink out
PAUSED_DIM = 0.3           # how bright the glow stays while the toggle has paused Q (1 = normal)

BLACK, WHITE, RED = theme.aurora_colors()   # from theme_tokens.json (black, white, red, in that order)
BUBBLE_COLORS = theme.bubble_colors()
# --------------------------------------------------------------------------


class Bubble:
    """One floating bubble: drifts, ages, fades in then out."""

    def __init__(self, x, y, vx, vy, radius, life, color):
        self.x, self.y = x, y
        self.vx, self.vy = vx, vy
        self.radius = radius
        self.life = life
        self.color = color
        self.age = 0.0

    def update(self, dt: float) -> None:
        self.x += self.vx * dt
        self.y += self.vy * dt
        self.age += dt

    @property
    def alive(self) -> bool:
        return self.age < self.life

    @property
    def alpha(self) -> float:
        # 0 -> 1 -> 0 over the bubble's life
        return math.sin(math.pi * self.age / self.life)


class AuroraOverlay(QWidget):
    faded_out = Signal()  # emitted once the fade-out finishes and the window is hidden
    active_changed = Signal(bool)  # True when Q is summoned, False when dismissed

    def __init__(self) -> None:
        super().__init__()

        self.thickness = THICKNESS
        self.t = 0.0                 # seconds since start
        self.level = 0.0             # smoothed loudness, 0..1 (what we draw with)
        self.target_level = 0.0      # raw loudness we are easing toward
        self.demo_mode = True        # fake loudness until real audio arrives
        self.bubbles: list[Bubble] = []
        self._spawn_acc = 0.0
        self._t0 = time.perf_counter()
        self._last = self._t0
        self._phase = 0.0
        self._progress = 0.0         # 0 = hidden, 1 = fully shown (moves at a steady rate)
        self._target = 0.0           # where _progress is heading (0 or 1)
        self.presence = 0.0          # _progress after easing; what we actually draw with
        self._dim = 1.0              # eased brightness factor: 1 = normal, PAUSED_DIM = paused
        self._dim_target = 1.0

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowTransparentForInput
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)

        geo = QGuiApplication.primaryScreen().geometry()
        geo.setHeight(geo.height() - TASKBAR_GAP_PX)
        self.setGeometry(geo)

        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self._tick)
        # No timer.start() here: fade_in() starts it, and it stops after a full fade-out.

    # ---- public hook for Phase 2 -----------------------------------------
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
            self.bubbles.clear()

    def spin_roundabout(self, direction: int = 1, duration_s: float = 0.45) -> None:
        """No-op on the CPU fallback overlay (GPU aurora plays the 360-degree sweep)."""
        pass

    # ---- show / hide with fades ------------------------------------------
    def fade_in(self) -> None:
        self._target = 1.0
        self._dim_target = 1.0       # every summon starts at full brightness
        if not self.timer.isActive():
            self.show()
            self._last = time.perf_counter()  # otherwise the first dt would be huge
            self.timer.start(1000 // FPS)
        self.active_changed.emit(True)

    def fade_out(self) -> None:
        self._target = 0.0
        self.active_changed.emit(False)

    def toggle(self) -> None:
        if self._target > 0.5:
            self.fade_out()
        else:
            self.fade_in()

    # ---- animation loop --------------------------------------------------
    def _tick(self) -> None:
        now = time.perf_counter()
        dt = min(now - self._last, 0.05)  # clamp so a lag spike doesn't teleport things
        self._last = now
        self.t = now - self._t0
        self._phase += dt * WAVE_SPEED

        # Move progress toward the target at a steady rate, then ease the curve.
        if self._progress < self._target:
            self._progress = min(self._target, self._progress + dt / FADE_IN_S)
        elif self._progress > self._target:
            self._progress = max(self._target, self._progress - dt / FADE_OUT_S)
        p = self._progress
        self._dim += (self._dim_target - self._dim) * min(1.0, 6.0 * dt)   # ease toward dimmed / normal
        self.presence = p * p * (3 - 2 * p) * self._dim   # smoothstep: slow start, fast middle, slow end; paused = dimmer

        if self.demo_mode and self._dim_target >= 1.0:
            # Fake speech: slow swell + faster flutter
            raw = 0.5 + 0.35 * math.sin(self.t * 1.1) + 0.15 * math.sin(self.t * 5.3)
            self.target_level = max(0.0, min(1.0, raw))

        # Ease toward target: rise fast, fall slow (feels like real audio meters)
        rate = 12.0 if self.target_level > self.level else 4.0
        self.level += (self.target_level - self.level) * min(1.0, rate * dt)

        self._update_bubbles(dt)

        if self._progress == 0.0 and self._target == 0.0:
            self.timer.stop()   # idle = zero CPU
            self.hide()
            self.bubbles.clear()
            self.faded_out.emit()
            return

        self.update()  # ask Qt to call paintEvent

    # ---- geometry helpers ------------------------------------------------
    def _perimeter_point(self, s: float):
        """Distance s along the screen edge -> (x, y, inward_nx, inward_ny)."""
        w, h = self.width(), self.height()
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

    def _edge_points(self):
        """Sample the wavy inner edge: list of (x, y, nx, ny, depth)."""
        w, h = self.width(), self.height()
        perimeter = 2 * (w + h)
        base = self.thickness * (0.6 + 0.9 * self.level)   # louder -> thicker
        amp = self.thickness * (0.25 + 0.9 * self.level)    # louder -> taller waves
        k = 2 * math.pi / WAVELENGTH_PX

        pts = []
        s = 0.0
        while s < perimeter:
            x, y, nx, ny = self._perimeter_point(s)
            wave = (
                0.65 * math.sin(k * s + self._phase * 2.0)
                + 0.35 * math.sin(2.3 * k * s - self._phase * 2.9)
            )
            shake = self.level * 2.0 * math.sin(0.11 * s + self.t * 20)  # fast vibration
            pts.append((x, y, nx, ny, (base + amp * wave + shake) * self.presence))
            s += STEP_PX
        return pts

    def _ring_path(self, pts, scale: float) -> QPainterPath:
        """Screen rectangle minus the wavy inner loop = the glowing ring."""
        inner = QPainterPath()
        for i, (x, y, nx, ny, d) in enumerate(pts):
            px, py = x + nx * d * scale, y + ny * d * scale
            if i == 0:
                inner.moveTo(px, py)
            else:
                inner.lineTo(px, py)
        inner.closeSubpath()

        ring = QPainterPath()
        ring.setFillRule(Qt.FillRule.OddEvenFill)
        ring.addRect(QRectF(0, 0, self.width(), self.height()))
        ring.addPath(inner)
        return ring

    # ---- bubbles ---------------------------------------------------------
    def _spawn_bubble(self) -> None:
        w, h = self.width(), self.height()
        s = random.uniform(0, 2 * (w + h))
        x, y, nx, ny = self._perimeter_point(s)

        speed = random.uniform(25, 70)       # px/s inward
        drift = random.uniform(-20, 20)      # px/s sideways
        vx = nx * speed - ny * drift
        vy = ny * speed + nx * drift

        depth = self.thickness * random.uniform(0.2, 1.0)
        self.bubbles.append(
            Bubble(
                x + nx * depth, y + ny * depth, vx, vy,
                radius=random.uniform(3, 9),
                life=random.uniform(1.5, 3.0),
                color=random.choice(BUBBLE_COLORS),
            )
        )

    def _update_bubbles(self, dt: float) -> None:
        if self._dim_target < 1.0 or self.level <= 0.06:
            self._spawn_acc = 0.0
        else:
            self._spawn_acc += 22.0 * self.level * self.presence * dt   # louder -> more bubbles
            while self._spawn_acc >= 1.0:
                self._spawn_acc -= 1.0
                if len(self.bubbles) < MAX_BUBBLES:
                    self._spawn_bubble()
        for b in self.bubbles:
            b.update(dt)
        self.bubbles = [b for b in self.bubbles if b.alive]

    # ---- drawing ---------------------------------------------------------
    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        w, h = self.width(), self.height()

        # Colors travel around the screen as the gradient's start angle rotates.
        gradient = QConicalGradient(QPointF(w / 2, h / 2), (self.t * GRADIENT_SPEED) % 360)
        gradient.setColorAt(0.00, QColor(*RED))
        gradient.setColorAt(0.25, QColor(*BLACK))   # travel THROUGH black: a direct
        gradient.setColorAt(0.50, QColor(*WHITE))   # red -> white blend would turn pink
        gradient.setColorAt(0.75, QColor(*BLACK))
        gradient.setColorAt(1.00, QColor(*RED))     # same as start -> seamless loop

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(gradient))

        # Cheap glow: wide faint layers under a solid core.
        pts = self._edge_points()
        for scale, opacity in ((2.4, 0.10), (1.7, 0.18), (1.0, 0.95)):
            painter.setOpacity(opacity * self.presence)
            painter.drawPath(self._ring_path(pts, scale))

        # Bubbles on top.
        painter.setOpacity(self.presence)
        for b in self.bubbles:
            r, g, bl = b.color
            a = b.alpha
            painter.setBrush(QColor(r, g, bl, int(60 * a)))
            painter.setPen(QPen(QColor(r, g, bl, int(210 * a)), 1.3))
            painter.drawEllipse(QPointF(b.x, b.y), b.radius, b.radius)
