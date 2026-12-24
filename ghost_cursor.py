"""ghost_cursor.py - a little cursor that is born in the island, flies to the element Q is about to click, and lands on it.

It is a DRAWING: my real mouse never moves. The click itself is still the accessibility "invoke" (eyes.py). What this adds is
the timing: the click tool calls fly_blocking(x, y) on the brain's thread; the cursor flies on the main thread, and the call
returns the moment the cursor LANDS, so the real press (and its sound) fires exactly with the landing.

How the flight works:
* A small transparent, click-through, always-on-top window is sized to the flight path (plus a margin for the shadow and the
  ripple), so painting stays tiny. It never takes focus and every click passes through it.
* The path is a quadratic curve: it leaves the island straight down, then bends toward the target. Smoothstep easing.
  The cursor "emerges" (it grows from small and fades in over the first 14% of the flight), leaves a hairline motion trail,
  squashes a little on landing and sends out a single tight ripple ring, then fades.
* Coordinates: the element's rectangle comes from pywinauto in real screen pixels; Qt works in logical pixels, so the
  target is divided by the screen's devicePixelRatio. A target that is not on the primary screen skips the animation (the
  click just happens).
* Everything about the look is a tunable at the top. `python ghost_cursor.py` flies it around without Q.

Threads: fly_blocking() is called from the brain thread and only emits a Signal; the animation runs on the main thread;
cancel() (dismiss / pause) ends a flight without a landing, and the click is then not pressed.
"""

import math
import random
import sys
import threading
import time
from collections import deque

from PySide6.QtCore import QPointF, QRect, Qt, QTimer, Signal
from PySide6.QtGui import (QBrush, QColor, QGuiApplication, QPainter, QPainterPath, QPen, QPolygonF)
from PySide6.QtWidgets import QApplication, QWidget

import theme

# ---- Tunables ------------------------------------------------------------------------------------
ENABLED = True            # False = no cursor at all; the click just happens
FLY_MIN_S, FLY_MAX_S = 0.55, 0.95     # flight time: 0.45 s + the distance / FLY_PX_PER_S, clamped to this range
FLY_PX_PER_S = 2200.0
EMERGE = 0.14             # the first part of the flight (0..1) in which the cursor grows out of the island
LAND_S = 0.5              # how long the landing (squash + ripple) lasts before the fade
OUT_S = 0.22              # the fade-out
CURSOR_SCALE = 1.15       # sleeker dart size
GLOW_R = 8.0              # padding buffer for the drop shadow
TRAIL_N = 8               # shorter, cleaner hairline motion streak
RIPPLE_MAX_R = 24.0       # tight, subtle click feedback ring
MARGIN = 70               # extra window room around the path for the shadow and the ripple
TIMEOUT_S = 4.0           # the brain gives up waiting for a landing after this long (no press then)
PARK_TIMEOUT_S = 25.0     # safety net: auto-fade a parked cursor if a turn never sends end_turn()
FRAME_MS = 8              # animation timer (about 120 Hz; the display paces what you actually see)
# --------------------------------------------------------------------------------------------------

# sleek minimalist dart, tip at (0, 0)
ARROW = [(0.0, 0.0), (1.8, 15.0), (5.8, 10.6), (12.0, 10.2)]


class _Request:
    """One flight: the brain thread waits on `event`; `landed` says whether the cursor really arrived."""

    def __init__(self) -> None:
        self.event = threading.Event()
        self.landed = False
        self.start = None                        # real-pixel (x, y) to continue from (a second flight in a row), or None = born in the island


def _ease_out(x: float) -> float:
    x = max(0.0, min(1.0, x))
    return 1.0 - (1.0 - x) ** 3


class GhostCursor(QWidget):
    _flight = Signal(float, float, object)       # brain thread -> main thread: (x, y in real pixels, _Request)
    _swipe = Signal(float, float, float, float, float, object)  # non-blocking fast glide: (x0, y0, x1, y1, dur_s, bounds_rect)
    _turn_begin = Signal()
    _turn_end = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool
                            | Qt.WindowType.WindowTransparentForInput | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.anchor = None                       # main.py sets island.cursor_anchor: () -> QPointF where the cursor is born
        self._accent = QColor(*theme.color("accent"))
        self._phase = None                       # None, "fly", "land", "park", "glide", or "out"
        self._req: _Request | None = None
        self._chained = False                    # True while a flight continues from where the cursor already is
        self._turn_active = False                # True during an active brain turn: stay parked & auto-chain hops
        self._last_pos: QPointF | None = None    # last landing point (logical screen coords) for seamless auto-chaining
        self._t_park = 0.0
        self._p0 = self._pc = self._p1 = QPointF()
        self._pos = QPointF()
        self._t0 = self._t_land = self._t_out = 0.0
        self._dur = 0.7
        self._alpha = 1.0
        self._scale = CURSOR_SCALE
        self._trail: deque = deque(maxlen=TRAIL_N)
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setInterval(FRAME_MS)
        self._timer.timeout.connect(self._tick)
        self._flight.connect(self._start)
        self._swipe.connect(self._start_swipe)
        self._turn_begin.connect(self._on_turn_begin)
        self._turn_end.connect(self._on_turn_end)

    # ---- called from the brain thread ----------------------------------------------------------
    def fly_blocking(self, x: float, y: float, start=None) -> bool:
        """Fly the cursor to the real-pixel point (x, y). Returns True when it LANDED (the press should follow now).
        start=(x, y) in real pixels: continue from there (the previous landing) instead of being born in the island."""
        if not ENABLED:
            return True
        req = _Request()
        req.start = start
        self._flight.emit(float(x), float(y), req)
        if not req.event.wait(TIMEOUT_S):
            return False
        return req.landed

    def swipe_async(self, x0: float, y0: float, x1: float, y1: float, dur_s: float = 0.095, bounds_rect=None) -> None:
        """Non-blocking lightning-fast ghost cursor glide between two real-pixel points (e.g. game visual feedback).
        Pass `bounds_rect=(l, t, r, b)` to keep the overlay window fixed over the board (zero DWM move jitter)."""
        if not ENABLED:
            return
        self._swipe.emit(float(x0), float(y0), float(x1), float(y1), float(max(0.03, min(0.4, dur_s))), bounds_rect)

    def begin_turn(self) -> None:
        """Called when a brain turn starts: keep the cursor alive and auto-chaining between tool rounds."""
        self._turn_begin.emit()

    def end_turn(self) -> None:
        """Called when a brain turn finishes: gracefully fade out if parked instead of staying on screen."""
        self._turn_end.emit()

    def _on_turn_begin(self) -> None:
        self._turn_active = True

    def _on_turn_end(self) -> None:
        self._turn_active = False
        self._last_pos = None
        if self._phase == "park":
            self._phase = "out"
            self._t_out = time.perf_counter()
            self._timer.setInterval(FRAME_MS)
            if not self._timer.isActive():
                self._timer.start()

    # ---- main thread ---------------------------------------------------------------------------
    def cancel(self) -> None:
        """Dismissed or paused: end any flight now, without a landing (the click is then not pressed)."""
        self._turn_active = False
        self._last_pos = None
        self._finish(landed=False)

    def _start_swipe(self, x0: float, y0: float, x1: float, y1: float, dur_s: float, bounds_rect=None) -> None:
        # Never interrupt a blocking click flight that is still awaiting landing
        if self._req is not None and not self._req.event.is_set():
            return
        screen = QGuiApplication.primaryScreen()
        dpr = screen.devicePixelRatio() or 1.0
        g = screen.geometry()
        p0 = QPointF(g.x() + x0 / dpr, g.y() + y0 / dpr)
        p1 = QPointF(g.x() + x1 / dpr, g.y() + y1 / dpr)
        if not (g.left() <= p1.x() <= g.right() and g.top() <= p1.y() <= g.bottom()):
            return
        self._chained = True
        self._p0 = p0
        self._p1 = p1
        self._pc = QPointF((p0.x() + p1.x()) * 0.5, (p0.y() + p1.y()) * 0.5)
        self._dur = dur_s
        self._t_land = 0.0                       # never flash a stale click ripple after a glide
        pad = MARGIN + int(GLOW_R * CURSOR_SCALE)
        if bounds_rect is not None:
            bl, bt, br, bb = bounds_rect
            target_geom = QRect(
                int(g.x() + bl / dpr) - pad,
                int(g.y() + bt / dpr) - pad,
                int(math.ceil((br - bl) / dpr)) + 2 * pad,
                int(math.ceil((bb - bt) / dpr)) + 2 * pad,
            )
            if self.geometry() != target_geom:
                self.setGeometry(target_geom)
        else:
            needed = QRect(
                int(min(p0.x(), p1.x())) - pad,
                int(min(p0.y(), p1.y())) - pad,
                int(abs(p1.x() - p0.x())) + 2 * pad,
                int(abs(p1.y() - p0.y())) + 2 * pad,
            )
            if not self.isVisible() or not self.geometry().contains(needed):
                self.setGeometry(needed)
        self._trail.clear()
        self._pos = QPointF(p0)
        self._trail.append(QPointF(p0))
        self._alpha = 1.0
        self._scale = CURSOR_SCALE
        self._phase = "glide"
        self._t0 = time.perf_counter()
        if not self.isVisible():
            self.show()
            self.raise_()
        if not self._timer.isActive():
            self._timer.start()
        self.update()

    def _start(self, x: float, y: float, req: _Request) -> None:
        if self._turn_active and self._phase in ("land", "park", "out", "glide"):
            old_req, self._req = self._req, None
            if old_req is not None and not old_req.event.is_set():
                old_req.landed = False
                old_req.event.set()
        else:
            self._finish(landed=False)           # a flight still running is abandoned
        screen = QGuiApplication.primaryScreen()
        dpr = screen.devicePixelRatio() or 1.0
        g = screen.geometry()
        tx, ty = g.x() + x / dpr, g.y() + y / dpr
        if not (g.left() <= tx <= g.right() and g.top() <= ty <= g.bottom()):
            req.landed = True                    # not on the primary screen: no animation, the click just happens
            req.event.set()
            return
        self._req = req
        # Auto-chain seamlessly from the last landing during an active turn (never snap back to the island!).
        if req.start is not None:
            chained = True
            a = QPointF(g.x() + req.start[0] / dpr, g.y() + req.start[1] / dpr)
        elif self._turn_active and self._last_pos is not None:
            chained = True
            a = QPointF(self._last_pos)
        else:
            chained = False
            a = self.anchor() if self.anchor else QPointF(g.center().x(), 30.0)
        self._chained = chained
        self._p0, self._p1 = QPointF(a), QPointF(tx, ty)
        dx, dy = tx - a.x(), ty - a.y()
        if chained:                              # a hop between two things on screen: a soft arc over the top
            self._pc = QPointF(a.x() + dx * 0.5, a.y() + dy * 0.5 - min(70.0, math.hypot(dx, dy) * 0.2))
        else:
            self._pc = QPointF(a.x() + dx * 0.08, a.y() + dy * 0.9)     # leaves the island straight down, bends to the target
        dist = math.hypot(dx, dy)
        if chained:
            self._dur = max(0.24, min(0.55, 0.16 + dist / (FLY_PX_PER_S * 1.15)))
        else:
            self._dur = max(FLY_MIN_S, min(FLY_MAX_S, 0.45 + dist / FLY_PX_PER_S))
        xs = (self._p0.x(), self._pc.x(), self._p1.x())
        ys = (self._p0.y(), self._pc.y(), self._p1.y())
        pad = MARGIN + int(GLOW_R * CURSOR_SCALE)
        needed = QRect(int(min(xs)) - pad, int(min(ys)) - pad,
                       int(max(xs) - min(xs)) + 2 * pad, int(max(ys) - min(ys)) + 2 * pad)
        if self._turn_active and self.isVisible():
            union = self.geometry().united(needed)
            if self.geometry() != union:
                self.setGeometry(union)
        else:
            self.setGeometry(needed)
        self._trail.clear()
        self._pos = QPointF(self._p0)
        self._alpha, self._scale = (1.0, CURSOR_SCALE) if chained else (0.0, CURSOR_SCALE * 0.25)
        self._phase = "fly"
        self._t0 = time.perf_counter()
        self._timer.setInterval(FRAME_MS)
        if not self.isVisible():
            self.show()
            self.raise_()
        self._timer.start()

    def _finish(self, landed: bool) -> None:
        self._timer.stop()
        self._phase = None
        self.hide()
        req, self._req = self._req, None
        if req is not None and not req.event.is_set():
            req.landed = landed
            req.event.set()

    def _bezier(self, s: float) -> QPointF:
        r = 1.0 - s
        return QPointF(r * r * self._p0.x() + 2 * r * s * self._pc.x() + s * s * self._p1.x(),
                       r * r * self._p0.y() + 2 * r * s * self._pc.y() + s * s * self._p1.y())

    def _tick(self) -> None:
        now = time.perf_counter()
        if self._phase == "fly":
            u = min((now - self._t0) / self._dur, 1.0)
            s = u * u * (3.0 - 2.0 * u)                                   # smoothstep
            self._pos = self._bezier(s)
            born = 1.0 if self._chained else min(u / EMERGE, 1.0)          # a chained flight does not emerge again
            self._alpha = _ease_out(born)
            self._scale = CURSOR_SCALE * (0.25 + 0.75 * _ease_out(born))
            self._trail.append(QPointF(self._pos))
            if u >= 1.0:                                                  # LANDED: the real press fires right now
                self._phase = "land"
                self._t_land = now
                self._last_pos = QPointF(self._p1)
                if self._req is not None:
                    self._req.landed = True
                    self._req.event.set()
        elif self._phase == "land":
            tl = now - self._t_land
            k = math.sin(math.pi * min(tl / 0.14, 1.0)) if tl < 0.14 else 0.0
            self._scale = CURSOR_SCALE * (1.0 - 0.2 * k)                  # a small squash, like a press
            if self._trail:
                self._trail.popleft()
            if tl >= (0.28 if self._turn_active else LAND_S):
                if self._turn_active:
                    self._phase = "park"
                    self._t_park = now
                    self._scale = CURSOR_SCALE
                    self._alpha = 1.0
                    self._timer.setInterval(33)                           # calm 30 Hz pulse while waiting on LLM
                else:
                    self._phase = "out"
                    self._t_out = now
        elif self._phase == "park":
            if (now - self._t_park) >= PARK_TIMEOUT_S or not self._turn_active:
                self._phase = "out"
                self._t_out = now
                self._timer.setInterval(FRAME_MS)
            else:
                self._scale = CURSOR_SCALE
                self._alpha = 1.0
        elif self._phase == "glide":
            u = min((now - self._t0) / max(self._dur, 0.01), 1.0)
            s = _ease_out(u)
            self._pos = QPointF(
                self._p0.x() + (self._p1.x() - self._p0.x()) * s,
                self._p0.y() + (self._p1.y() - self._p0.y()) * s,
            )
            self._alpha = 1.0
            self._scale = CURSOR_SCALE
            self._trail.append(QPointF(self._pos))
            if u >= 1.0:
                self._phase = "out"
                self._t_out = now
        elif self._phase == "out":
            to = now - self._t_out
            self._alpha = max(0.0, 1.0 - to / OUT_S)
            if self._trail:
                self._trail.popleft()
            if to >= OUT_S:
                self._finish(landed=True)
                return
        self.update()

    # ---- painting ------------------------------------------------------------------------------
    def paintEvent(self, _event) -> None:
        if self._phase is None:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.translate(-self.x(), -self.y())                                 # draw in screen (logical) coordinates
        acc = self._accent

        # 1. Hairline motion trail
        pts = list(self._trail)
        if len(pts) > 1:
            for i in range(len(pts) - 1):
                f = (i + 1) / len(pts)
                c = QColor(acc)
                c.setAlphaF(0.28 * f * f * self._alpha)
                p.setPen(QPen(c, 1.5 * f, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                p.drawLine(pts[i], pts[i + 1])

        # 2. Single tight landing ring (or subtle breathing pulse while parked between LLM rounds)
        if self._phase == "park":
            pulse = 0.5 + 0.5 * math.sin((time.perf_counter() - self._t_park) * 4.5)
            c = QColor(acc)
            c.setAlphaF(0.22 + 0.28 * pulse)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(c, 1.4))
            r = 8.0 + 6.0 * pulse
            p.drawEllipse(self._pos, r, r)
        elif self._phase in ("land", "out") and self._t_land > 0.0:
            f = (time.perf_counter() - self._t_land) / 0.35
            if 0.0 < f < 1.0:
                c = QColor(acc)
                c.setAlphaF(0.65 * (1.0 - f) * self._alpha)
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(c, 1.3))
                r = 4.0 + (RIPPLE_MAX_R - 4.0) * _ease_out(f)
                p.drawEllipse(self._pos, r, r)

        # Build dart path
        sc = self._scale
        poly = QPolygonF([QPointF(self._pos.x() + ax * sc, self._pos.y() + ay * sc) for ax, ay in ARROW])
        path = QPainterPath()
        path.addPolygon(poly)
        path.closeSubpath()

        # 3. Subtle drop shadow
        p.save()
        p.translate(1.5, 2.5)
        shadow = QColor(0, 0, 0)
        shadow.setAlphaF(0.28 * self._alpha)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(shadow))
        p.drawPath(path)
        p.restore()

        # 4. Crisp dark-mode dart with white rim
        fill = QColor(18, 18, 22)
        fill.setAlphaF(0.95 * self._alpha)
        outline = QColor(255, 255, 255)
        outline.setAlphaF(0.92 * self._alpha)
        p.setPen(QPen(outline, 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(QBrush(fill))
        p.drawPath(path)


if __name__ == "__main__":                    # a demo: the cursor flies from the top centre to a few points on the screen
    app = QApplication(sys.argv)
    ghost = GhostCursor()
    screen = QGuiApplication.primaryScreen()
    dpr = screen.devicePixelRatio()
    g = screen.geometry()
    ghost.anchor = lambda: QPointF(g.center().x(), 30.0)
    targets = [(0.25, 0.4), (0.75, 0.3), (0.5, 0.7), (0.15, 0.75), (0.85, 0.8)]
    random.shuffle(targets)
    state = {"i": 0}

    def next_flight() -> None:
        if state["i"] >= len(targets):
            QTimer.singleShot(900, app.quit)
            return
        fx, fy = targets[state["i"]]
        state["i"] += 1
        req = _Request()
        ghost._start(g.width() * fx * dpr, g.height() * fy * dpr, req)       # real pixels, like pywinauto gives
        print(f"flight {state['i']}: to ({fx:.2f}, {fy:.2f}) of the screen")
        QTimer.singleShot(1600, next_flight)

    QTimer.singleShot(500, next_flight)
    sys.exit(app.exec())