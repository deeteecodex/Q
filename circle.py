"""circle.py - the "circle to search" drawing overlay.

begin() takes a screenshot FIRST (so the dim layer is never in the picture), then the screen eases into a dim and the
mouse becomes a pen. Hold the left button and draw any loop, squiggle or underline (open or closed: it does not
matter); the stroke glows in the theme's accent color, brightest at the pen tip, with a soft radiant head.
Releasing the button:
  1. emits `drawn(points, screenshot)` AT ONCE (Q starts working while the animation plays):
       points      [(x, y), ...] in REAL screen pixels of the primary monitor (Qt's scaled coordinates are converted
                   here so they match the screenshot), thinned to about 300 points
       screenshot  the PIL image taken before the dim layer appeared (never saved)
  2. plays a short morph: the loop stretches out onto the edges of the rounded rectangle that is actually sent
     (the same box as vision.crop_box), the dim opens up inside it like a spotlight, then everything fades out.
Cancel: Esc, a right click, or 20 s with nothing drawn -> `cancelled` (the overlay fades out, it never snaps off).
A plain click (no drag) counts as a tap: a dot that grows into the box.

This overlay is the one place in Q that takes the mouse AND the keyboard focus, and only for the few seconds it is
open (Esc needs focus). Windows may refuse to give focus to a background app; then Esc does not work, but the right
click and the 20 s timeout still do.

Demo without Q:  python circle.py          (opens in 3 s, saves the crop to circle_out/demo.jpg)
                 python circle.py --ask    (also asks Luna "What is this?" about the crop)
"""
import math
import sys
import threading
import time
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (QColor, QFont, QFontMetrics, QGuiApplication, QImage, QPainter, QPainterPath, QPen,
                           QRadialGradient)
from PySide6.QtGui import QBrush, QLinearGradient
from PySide6.QtWidgets import QApplication, QWidget

import theme
import vision

# ---- look and timing (tweak freely; restart to see) ----
DIM_ALPHA = 120               # 0-255: how dark the screen gets
DIM_IN_S = 0.30               # the dim eases in over this long
HINT_DELAY_S = 0.12           # the hint pill appears a beat after the dim...
HINT_IN_S = 0.25              # ...fading in over this long...
HINT_SLIDE_PX = 8             # ...while sliding down this far
HINT_OUT_S = 0.12             # and fades out this fast once I press the button
MORPH_S = 0.40                # the loop stretches into the rectangle over this long
HOLD_S = 0.12                 # the rectangle stays this long before the fade-out
OUT_S = 0.20                  # fade-out (also after a cancel)
RECT_RADIUS = 18              # rounded corners of the rectangle (Qt pixels)
RECT_FILL_ALPHA = 16          # a very soft accent tint inside the rectangle
HEAD_RADIUS = 80              # the radiant glow that follows the pen tip
METEOR_CHUNKS = 40            # the bright core is painted in this many pieces (its color changes along the stroke)
TIP_WIDTH = 10.0               # core width at the pen tip: the meteor's head
TAIL_WIDTH = 0.8              # core width at the oldest end: the meteor's tail
TAPER_POWER = 1.6             # above 1 keeps the tail slim for longer and swells it near the tip
HALO_SCALES = ((5.0, 26), (2.6, 70))   # (halo width as a multiple of the core width, alpha)
PAINT_MAX_POINTS = 360        # a longer stroke is thinned to this many points for painting only
RECT_PASSES = ((14, 30), (8, 80), (2.5, 255))   # the rectangle's border: halo, halo, crisp
MIN_STEP_PX = 2.0             # a point is only kept if the mouse moved this far (Qt pixels)
MAX_POINTS = 2000             # safety cap while drawing
SEND_POINTS = 300             # the path is thinned to about this many points before it leaves this file
IDLE_TIMEOUT_MS = 20000       # nothing drawn for this long -> cancel
HINT = "Circle what you want to ask about   \u00b7   Esc to cancel"


RESAMPLE_STEP = 6.0           # for painting, the path is re-sampled every this many pixels (steady as the stroke grows)
PAINT_SAMPLES = 120           # ...and never more than this many samples, however long the stroke
CHAIKIN_PASSES = 2            # corner-cutting passes that round the path (each one doubles the points)
HALO_ADDITIVE = True          # overlapping halos add up like light (False = plain translucent layers)
HALO_DOWNSCALE = 6            # the halo is drawn at 1/this size, then scaled up smoothly: a cheap real blur (higher = softer, 1 = off)


def _resample(pts: list, step: float, max_samples: int) -> list:
    """Points spaced `step` px apart along the path (wider if that would exceed max_samples); the last point is kept exactly."""
    if len(pts) < 3:
        return list(pts)
    total = sum(math.hypot(b.x() - a.x(), b.y() - a.y()) for a, b in zip(pts, pts[1:]))
    if total < step:
        return [pts[0], pts[-1]]
    step = max(step, total / max_samples)
    out = [pts[0]]
    carry = step                                     # distance until the next sample
    prev = pts[0]
    for cur in pts[1:]:
        dx, dy = cur.x() - prev.x(), cur.y() - prev.y()
        seg = math.hypot(dx, dy)
        pos = 0.0
        while seg - pos >= carry:
            pos += carry
            f = pos / seg
            out.append(QPointF(prev.x() + dx * f, prev.y() + dy * f))
            carry = step
        carry -= seg - pos
        prev = cur
    last = pts[-1]
    if math.hypot(out[-1].x() - last.x(), out[-1].y() - last.y()) < step * 0.5:
        out[-1] = last
    else:
        out.append(last)
    return out


def _chaikin(pts: list, passes: int) -> list:
    """Round off every corner (corner cutting): the ends stay put, the line becomes smooth."""
    for _ in range(passes):
        if len(pts) < 3:
            break
        new = [pts[0]]
        for a, b in zip(pts, pts[1:]):
            new.append(QPointF(a.x() * 0.75 + b.x() * 0.25, a.y() * 0.75 + b.y() * 0.25))
            new.append(QPointF(a.x() * 0.25 + b.x() * 0.75, a.y() * 0.25 + b.y() * 0.75))
        new.append(pts[-1])
        pts = new
    return pts


def _clamp01(x: float) -> float:
    return 0.0 if x < 0 else 1.0 if x > 1 else x


def _ease_out(t: float) -> float:
    t = _clamp01(t)
    return 1 - (1 - t) ** 3


def _smooth(t: float) -> float:
    t = _clamp01(t)
    return t * t * (3 - 2 * t)


def _lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def _mix(a: tuple, b: tuple, k: float) -> tuple:
    return tuple(a[i] * (1 - k) + b[i] * k for i in range(3))


def _meteor_stops() -> list:
    """Color along the stroke, tail to tip, from the theme: dark-red tail (the accent mixed with the background), the
    accent, a warm amber, then a white-hot tip. Edit here to change the palette."""
    bg, accent, warm, hot = theme.color("bg"), theme.color("accent"), theme.color("warning"), theme.color("text")
    return [(0.0, _mix(accent, bg, 0.65)), (0.45, accent), (0.85, warm), (1.0, hot)]


def _meteor_color(stops: list, t: float) -> QColor:
    t = _clamp01(t)
    for (t0, c0), (t1, c1) in zip(stops, stops[1:]):
        if t <= t1:
            c = _mix(c0, c1, (t - t0) / (t1 - t0))
            return QColor(int(c[0]), int(c[1]), int(c[2]))
    c = stops[-1][1]
    return QColor(int(c[0]), int(c[1]), int(c[2]))


def _normals(pts: list) -> list:
    """A unit normal at every point, from neighbours two steps away (smooths the mouse jitter)."""
    n = len(pts)
    out = []
    for i in range(n):
        a, b = pts[max(0, i - 2)], pts[min(n - 1, i + 2)]
        dx, dy = b.x() - a.x(), b.y() - a.y()
        ln = math.hypot(dx, dy) or 1.0
        out.append((-dy / ln, dx / ln))
    return out


def _ribbon(pts: list, norms: list, widths: list, i: int = 0, j: int = None) -> QPainterPath:
    """A filled strip along pts[i..j] whose width changes point by point: one shape, so no seams."""
    j = len(pts) - 1 if j is None else j
    left = [QPointF(pts[k].x() + norms[k][0] * widths[k] / 2, pts[k].y() + norms[k][1] * widths[k] / 2) for k in range(i, j + 1)]
    right = [QPointF(pts[k].x() - norms[k][0] * widths[k] / 2, pts[k].y() - norms[k][1] * widths[k] / 2) for k in range(i, j + 1)]
    path = QPainterPath(left[0])
    for q in left[1:]:
        path.lineTo(q)
    for q in reversed(right):
        path.lineTo(q)
    path.closeSubpath()
    path.setFillRule(Qt.FillRule.WindingFill)
    return path


def _ribbon_capped(pts: list, norms: list, widths: list) -> QPainterPath:
    """Like _ribbon, but both ends are round: a half circle is added to the SAME outline, so it is one shape and no
    area is covered twice (that would show as a brighter blob when halos are added up like light)."""
    n = len(pts)
    steps = 10
    left = [QPointF(pts[k].x() + norms[k][0] * widths[k] / 2, pts[k].y() + norms[k][1] * widths[k] / 2) for k in range(n)]
    right = [QPointF(pts[k].x() - norms[k][0] * widths[k] / 2, pts[k].y() - norms[k][1] * widths[k] / 2) for k in range(n)]
    tip_c, (nx, ny), rt = pts[-1], norms[-1], widths[-1] / 2
    tx, ty = ny, -nx                                   # the direction the stroke is heading
    tip = [QPointF(tip_c.x() + rt * (math.cos(a) * nx + math.sin(a) * tx),
                   tip_c.y() + rt * (math.cos(a) * ny + math.sin(a) * ty))
           for a in (math.pi * i / steps for i in range(1, steps))]
    tail_c, (mx, my), rh = pts[0], norms[0], widths[0] / 2
    ux, uy = my, -mx
    tail = [QPointF(tail_c.x() - rh * (math.cos(a) * mx + math.sin(a) * ux),
                    tail_c.y() - rh * (math.cos(a) * my + math.sin(a) * uy))
            for a in (math.pi * i / steps for i in range(1, steps))]
    path = QPainterPath(left[0])
    for q in left[1:] + tip + right[::-1] + tail:
        path.lineTo(q)
    path.closeSubpath()
    path.setFillRule(Qt.FillRule.WindingFill)
    return path


def _to_rect_edge(center: QPointF, p: QPointF, rect: QRectF) -> QPointF:
    """Where the ray from `center` through `p` leaves `rect`. The morph slides every point of the loop there."""
    dx, dy = p.x() - center.x(), p.y() - center.y()
    if abs(dx) < 1e-3 and abs(dy) < 1e-3:
        dx = 1.0
    tx = ty = float("inf")
    if dx > 0:
        tx = (rect.right() - center.x()) / dx
    elif dx < 0:
        tx = (rect.left() - center.x()) / dx
    if dy > 0:
        ty = (rect.bottom() - center.y()) / dy
    elif dy < 0:
        ty = (rect.top() - center.y()) / dy
    t = min(tx, ty)
    if t <= 0 or t == float("inf"):
        return p
    return QPointF(center.x() + dx * t, center.y() + dy * t)


class CircleOverlay(QWidget):
    drawn = Signal(object, object)      # (points in real screen pixels, PIL screenshot from before the dim layer)
    cancelled = Signal()
    drawing_started = Signal()          # I pressed the mouse button: the island folds its hint away

    def __init__(self) -> None:
        super().__init__()
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self._state = "hidden"          # hidden / idle / drawing / morph / out
        self._points: list[QPointF] = []
        self._shot = None
        self._sx = self._sy = 1.0
        self._t0 = 0.0                  # when begin() ran
        self._press_t = None            # when I pressed the button
        self._morph_t0 = 0.0
        self._out_t0 = 0.0
        self._morphed = False           # False after a cancel: nothing to stretch
        self._targets: list[QPointF] = []
        self._src_rect = QRectF()       # the loop's own bounding box (the rectangle grows from here)
        self._dst_rect = QRectF()       # the box that is sent (Qt pixels)
        self._center = QPointF()
        self._timeout = QTimer(self)
        self._timeout.setSingleShot(True)
        self._timeout.setInterval(IDLE_TIMEOUT_MS)
        self._timeout.timeout.connect(self.cancel)
        self._ticker = QTimer(self)
        self._ticker.setInterval(16)
        self._ticker.setTimerType(Qt.TimerType.PreciseTimer)
        self._ticker.timeout.connect(self._tick)
        self._warmed = False
        QTimer.singleShot(2500, self._prewarm)

    def _prewarm(self) -> None:
        """Warm mss off the GUI thread so the first circle open skips the ~320 ms cold capture init."""
        if self._warmed:
            return
        self._warmed = True

        def _warm_mss() -> None:
            try:
                vision._screen_image()
            except Exception as exc:
                print(f"[circle] mss prewarm skipped: {exc}")

        threading.Thread(target=_warm_mss, name="circle-prewarm", daemon=True).start()

    @property
    def active(self) -> bool:
        return self._state != "hidden"

    # ---- open / close ----
    def begin(self) -> None:
        """Capture the screen, then ease in the dim layer. Call from the main thread."""
        if self._state != "hidden":
            return
        t_start = time.perf_counter()
        self._shot = vision._screen_image()          # BEFORE the overlay exists, so it is not in the picture
        t_shot = time.perf_counter()
        geo = QGuiApplication.primaryScreen().geometry()
        self.setGeometry(geo.x(), geo.y(), geo.width(), geo.height() - 1)    # 1 px free keeps the auto-hide taskbar working
        self._sx = self._shot.width / geo.width()    # Qt's scaled pixels -> real screenshot pixels
        self._sy = self._shot.height / geo.height()
        self._points, self._targets = [], []
        self._press_t, self._morphed = None, False
        self._t0 = time.perf_counter()
        self._state = "idle"
        self.show()
        self.raise_()
        self.activateWindow()
        self.setFocus()
        self._timeout.start()
        self._ticker.start()
        t_end = time.perf_counter()
        if (t_end - t_start) * 1000 > 20.0:
            print(f"[circle] begin: shot {(t_shot - t_start) * 1000:.0f} ms, show {(t_end - t_shot) * 1000:.0f} ms")

    def _end(self) -> None:
        t0 = time.perf_counter()
        self._state = "hidden"
        self._ticker.stop()
        self._timeout.stop()
        self._points, self._targets, self._shot = [], [], None
        self.hide()
        dt_ms = (time.perf_counter() - t0) * 1000
        if dt_ms > 20.0:
            print(f"[circle] hide: {dt_ms:.0f} ms")

    def _start_out(self) -> None:
        self._state = "out"
        self._out_t0 = time.perf_counter()
        self._timeout.stop()

    def cancel(self) -> None:
        if self._state not in ("idle", "drawing"):
            return                                   # already finishing, or hidden
        self._start_out()
        self.cancelled.emit()

    def _finish(self) -> None:
        pts = self._points
        if not pts:
            self.cancel()
            return
        if len(pts) > SEND_POINTS:                   # thin it out: the crop does not need every mouse event
            step = len(pts) / SEND_POINTS
            pts = [pts[int(i * step)] for i in range(SEND_POINTS)] + [pts[-1]]
        self._points = pts
        phys = [(p.x() * self._sx, p.y() * self._sy) for p in pts]
        size = (self._shot.width, self._shot.height)
        try:
            l, t, r, b = vision.crop_box(phys, size)
        except ValueError:                           # the path was off the screen
            self.cancel()
            return
        self._dst_rect = QRectF(l / self._sx, t / self._sy, (r - l) / self._sx, (b - t) / self._sy)
        xs, ys = [p.x() for p in pts], [p.y() for p in pts]
        self._src_rect = QRectF(min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)).adjusted(-4, -4, 4, 4)
        self._center = self._src_rect.center()
        self._targets = [_to_rect_edge(self._center, p, self._dst_rect) for p in pts]
        self._morphed = True
        self._morph_t0 = time.perf_counter()
        self._state = "morph"
        self._timeout.stop()
        shot, self._shot = self._shot, None          # release the full-screen image off the overlay right away
        self.drawn.emit(phys, shot)                  # Q starts NOW; the animation plays while it works
        self.update()

    # ---- input ----
    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.RightButton:
            self.cancel()
        elif event.button() == Qt.MouseButton.LeftButton and self._state in ("idle", "drawing"):
            self._timeout.stop()
            self._state = "drawing"
            self._press_t = time.perf_counter()
            self._points = [event.position()]
            self.drawing_started.emit()
            self.update()

    def mouseMoveEvent(self, event) -> None:
        if self._state != "drawing" or len(self._points) >= MAX_POINTS:
            return
        p = event.position()
        last = self._points[-1]
        if (p - last).manhattanLength() >= MIN_STEP_PX:
            self._points.append(p)
            pad = int(HEAD_RADIUS + 12)
            self.update(QRectF(min(p.x(), last.x()), min(p.y(), last.y()), abs(p.x() - last.x()),
                               abs(p.y() - last.y())).adjusted(-pad, -pad, pad, pad).toAlignedRect())

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._state == "drawing":
            self._finish()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.cancel()

    # ---- animation clock ----
    def _tick(self) -> None:
        now = time.perf_counter()
        if self._state == "morph" and now - self._morph_t0 >= MORPH_S + HOLD_S:
            self._start_out()
        if self._state == "out" and now - self._out_t0 >= OUT_S:
            self._end()
            return
        settling = now - self._t0 < HINT_DELAY_S + HINT_IN_S + 0.1
        pressing = self._press_t is not None and now - self._press_t < HINT_OUT_S + 0.05
        if self._state in ("morph", "out") or settling or pressing:
            self.update()                             # drawing itself repaints only around the pen (mouseMoveEvent)

    def _morph_t(self, now: float) -> float:
        return _ease_out((now - self._morph_t0) / MORPH_S) if self._morphed else 0.0

    # ---- painting ----
    def paintEvent(self, _event) -> None:
        if self._state == "hidden":
            return
        now = time.perf_counter()
        master = 1.0 - _smooth((now - self._out_t0) / OUT_S) if self._state == "out" else 1.0
        m = self._morph_t(now)
        r, g, b = theme.color("accent")
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setOpacity(master)

        # 1. the dim layer, with a spotlight hole once the rectangle appears
        dim = _ease_out((now - self._t0) / DIM_IN_S)
        area = QPainterPath()
        area.setFillRule(Qt.FillRule.OddEvenFill)
        area.addRect(QRectF(self.rect()))
        rect = None
        if self._morphed:
            rect = QRectF(_lerp(self._src_rect.left(), self._dst_rect.left(), m),
                          _lerp(self._src_rect.top(), self._dst_rect.top(), m),
                          _lerp(self._src_rect.width(), self._dst_rect.width(), m),
                          _lerp(self._src_rect.height(), self._dst_rect.height(), m))
            rad = RECT_RADIUS * _smooth(m * 1.5)
            area.addRoundedRect(rect, rad, rad)      # OddEvenFill punches the spotlight hole with no boolean path subtraction
        p.fillPath(area, QColor(0, 0, 0, int(DIM_ALPHA * dim)))

        # 2. (the hint now lives in the island's card)

        # 3. the rounded rectangle that is sent
        if rect is not None:
            a = _smooth(m)
            p.setOpacity(master * a)
            p.setBrush(QColor(r, g, b, RECT_FILL_ALPHA))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(rect, RECT_RADIUS, RECT_RADIUS)
            p.setBrush(Qt.BrushStyle.NoBrush)
            for width, alpha in RECT_PASSES:
                p.setPen(QPen(QColor(r, g, b, alpha), width))
                p.drawRoundedRect(rect, RECT_RADIUS, RECT_RADIUS)

        # 4. the stroke (it slides onto the rectangle's edges while it fades away)
        if self._points:
            stroke_alpha = 1.0 - _smooth((m - 0.45) / 0.55)
            pts = self._points
            if self._morphed:
                pts = [QPointF(_lerp(a.x(), t.x(), m), _lerp(a.y(), t.y(), m)) for a, t in zip(pts, self._targets)]
            p.setOpacity(master * stroke_alpha)
            self._paint_stroke(p, pts, (r, g, b))
            if self._state == "drawing":
                self._paint_head(p, pts[-1], (r, g, b))

    def _paint_stroke(self, p: QPainter, pts: list, rgb: tuple) -> None:
        r, g, b = rgb
        if len(pts) == 1:                            # a tap: just a dot
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(r, g, b, 255))
            p.drawEllipse(pts[0], 5, 5)
            return
        pts = _chaikin(_resample(pts, RESAMPLE_STEP, PAINT_SAMPLES), CHAIKIN_PASSES)   # smooth, steady path for painting only
        n = len(pts)
        norms = _normals(pts)
        widths = [_lerp(TAIL_WIDTH, TIP_WIDTH, (k / (n - 1)) ** TAPER_POWER) for k in range(n)]   # slim tail, fat tip
        p.setPen(Qt.PenStyle.NoPen)
        self._paint_halo(p, pts, norms, widths, rgb)
        stops = _meteor_stops()                      # the bright core: a smooth color gradient along each piece
        size = max(1, (n - 1) // METEOR_CHUNKS)
        for i in range(0, n - 1, size):
            j = min(n - 1, i + size)
            i0 = max(0, i - 1)                       # start one point early: the pieces overlap, so no seams
            grad = QLinearGradient(pts[i0], pts[j])
            grad.setColorAt(0.0, _meteor_color(stops, i0 / (n - 1)))
            grad.setColorAt(1.0, _meteor_color(stops, j / (n - 1)))
            p.setBrush(QBrush(grad))
            p.drawPath(_ribbon(pts, norms, widths, i0, j))
        cap = widths[-1] / 2                         # a round tip instead of a flat end
        p.setBrush(_meteor_color(stops, 1.0))
        p.drawEllipse(pts[-1], cap, cap)

    def _paint_halo(self, p: QPainter, pts: list, norms: list, widths: list, rgb: tuple) -> None:
        """The soft glow around the stroke: drawn at 1/HALO_DOWNSCALE size into a small image (round ends, one shape per
        layer), then scaled up smoothly, which blurs the edges for almost no cost."""
        r, g, b = rgb
        s = max(1, int(HALO_DOWNSCALE))
        reach = max(widths) * max(scale for scale, _ in HALO_SCALES) / 2 + 2
        ox = math.floor(min(q.x() for q in pts) - reach)
        oy = math.floor(min(q.y() for q in pts) - reach)
        w = int(math.ceil((max(q.x() for q in pts) + reach - ox) / s)) + 1
        h = int(math.ceil((max(q.y() for q in pts) + reach - oy) / s)) + 1
        img = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(Qt.GlobalColor.transparent)
        q = QPainter(img)
        q.setRenderHint(QPainter.RenderHint.Antialiasing)
        q.scale(1.0 / s, 1.0 / s)
        q.translate(-ox, -oy)
        q.setPen(Qt.PenStyle.NoPen)
        if HALO_ADDITIVE:
            q.setCompositionMode(QPainter.CompositionMode.CompositionMode_Plus)    # overlapping layers add up like light
        for scale, alpha in HALO_SCALES:
            q.setBrush(QColor(r, g, b, alpha))
            q.drawPath(_ribbon_capped(pts, norms, [wd * scale for wd in widths]))
        q.end()
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        if HALO_ADDITIVE:
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Plus)
        p.drawImage(QRectF(ox, oy, w * s, h * s), img)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)

    def _paint_head(self, p: QPainter, c: QPointF, rgb: tuple) -> None:
        r, g, b = rgb
        hot, warm = theme.color("text"), theme.color("warning")
        grad = QRadialGradient(c, HEAD_RADIUS)
        grad.setColorAt(0.0, QColor(hot[0], hot[1], hot[2], 190))
        grad.setColorAt(0.2, QColor(warm[0], warm[1], warm[2], 110))
        grad.setColorAt(0.55, QColor(r, g, b, 45))
        grad.setColorAt(1.0, QColor(r, g, b, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(grad)
        p.drawEllipse(c, HEAD_RADIUS, HEAD_RADIUS)


def _demo() -> None:
    app = QApplication(sys.argv)
    overlay = CircleOverlay()
    out = Path(__file__).parent / "circle_out" / "demo.jpg"
    wait_ms = int((MORPH_S + HOLD_S + OUT_S) * 1000) + 150      # let the animation finish before anything blocks

    def on_drawn(points, shot) -> None:
        jpeg = vision.crop_for_path(points, screen=shot)
        out.parent.mkdir(exist_ok=True)
        out.write_bytes(jpeg)
        xs, ys = [p[0] for p in points], [p[1] for p in points]
        print(f"drawn: {len(points)} points, box ({min(xs):.0f},{min(ys):.0f})-({max(xs):.0f},{max(ys):.0f}) "
              f"of {shot.width}x{shot.height}; crop {len(jpeg) // 1024} KB saved to {out}")

        def finish() -> None:
            if "--ask" in sys.argv:
                print("Luna:", vision.ask(jpeg, "What is this?", detail="high", instructions=vision.CIRCLE_INSTRUCTIONS))
            app.quit()
        QTimer.singleShot(wait_ms, finish)

    overlay.drawn.connect(on_drawn)
    overlay.cancelled.connect(lambda: QTimer.singleShot(int(OUT_S * 1000) + 100, lambda: (print("cancelled"), app.quit())))
    print("The drawing overlay opens in 3 s. Circle something (open or closed). Esc or right click cancels.")
    QTimer.singleShot(3000, overlay.begin)
    app.exec()


if __name__ == "__main__":
    _demo()
