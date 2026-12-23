"""ui_fx.py - Shared motion, borderless vector icons, per-card shimmer, odometer, and smooth scroll helpers.

Designed for WA_TranslucentBackground HiDPI windows on Windows:
* Zero QGraphicsOpacityEffect (preserves razor-sharp text).
* Borderless vector QPainter icons: hollow at rest, softly filled on hover.
* Per-card ShimmerCard skeletons for clean card-wise refresh transitions.
* Clean hidden-scrollbar scroll area with smooth wheel rubber-band bounce (no layout churn).
* Shared persistent config at data/dock_config.json.
"""

from __future__ import annotations

import json
import math
import time
from pathlib import Path

from PySide6.QtCore import (
    QEasingCurve,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRectF,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QFrame,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

UI_FONT = "Google Sans"
CODE_FONT = "Google Sans Code"
DATA_DIR = Path(__file__).parent / "data"
CONFIG_FILE = DATA_DIR / "dock_config.json"


# ---- Config persistence --------------------------------------------------
def load_dock_config() -> dict:
    try:
        if CONFIG_FILE.exists():
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def save_dock_config(updates: dict) -> dict:
    cfg = load_dock_config()
    cfg.update(updates)
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        tmp = CONFIG_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
        tmp.replace(CONFIG_FILE)
    except Exception:
        pass
    return cfg


def crisp_font(family: str, px: int, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
    f = QFont(family)
    if family == CODE_FONT:
        f.setFamilies([CODE_FONT, "Cascadia Mono", "Consolas"])
    else:
        f.setFamilies([UI_FONT, "Segoe UI Variable", "Segoe UI"])
    f.setPixelSize(px)
    f.setWeight(weight)
    f.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    f.setStyleStrategy(QFont.StyleStrategy.PreferAntialias | QFont.StyleStrategy.PreferQuality)
    return f


# ---- Vector icon drawing (hollow at rest, soft-filled on hover) ----------
def draw_vector_icon(
    p: QPainter,
    name: str,
    rect: QRectF,
    color: QColor,
    stroke: float = 1.75,
    fill_ratio: float = 0.0,
) -> None:
    """Draw a minimal crisp vector icon centered inside rect.

    When fill_ratio > 0, closed glyphs smoothly fill with a soft tint of color.
    """
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    cx, cy = rect.center().x(), rect.center().y()
    s = min(rect.width(), rect.height()) * 0.42
    pen = QPen(color, stroke, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    soft_fill = QColor(color.red(), color.green(), color.blue(), int(max(0.0, min(1.0, fill_ratio)) * 125))
    p.setPen(pen)
    p.setBrush(soft_fill if fill_ratio > 0.02 else Qt.BrushStyle.NoBrush)

    if name == "refresh":
        # Thicker, cleaner open refresh ring (no circular button bg)
        rpen = QPen(color, max(stroke, 2.2), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        p.setPen(rpen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        arc_r = QRectF(cx - s, cy - s, s * 2.0, s * 2.0)
        p.drawArc(arc_r, 42 * 16, 282 * 16)
        ang = math.radians(42.0)
        ax = cx + s * math.cos(ang)
        ay = cy - s * math.sin(ang)
        head = QPainterPath()
        head.moveTo(ax - s * 0.50, ay - s * 0.04)
        head.lineTo(ax + s * 0.06, ay + s * 0.12)
        head.lineTo(ax - s * 0.06, ay - s * 0.50)
        p.drawPath(head)

    elif name == "q_mark":
        # Hollow stylized 'Q' for Summarize with Q — softly fills ring on hover
        ring = QRectF(cx - s * 0.88, cy - s * 0.88, s * 1.76, s * 1.68)
        qpen = QPen(color, max(stroke, 1.9), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        p.setPen(qpen)
        if fill_ratio > 0.02:
            inner = QColor(color.red(), color.green(), color.blue(), int(fill_ratio * 110))
            p.setBrush(inner)
        else:
            p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(ring)
        # Signature tail
        p.setBrush(Qt.BrushStyle.NoBrush)
        tail = QPainterPath()
        tail.moveTo(cx + s * 0.22, cy + s * 0.26)
        tail.lineTo(cx + s * 0.88, cy + s * 0.90)
        p.drawPath(tail)

    elif name == "sparkle":
        path = QPainterPath()
        path.moveTo(cx, cy - s * 1.02)
        path.quadTo(cx + s * 0.16, cy - s * 0.16, cx + s * 1.02, cy)
        path.quadTo(cx + s * 0.16, cy + s * 0.16, cx, cy + s * 1.02)
        path.quadTo(cx - s * 0.16, cy + s * 0.16, cx - s * 1.02, cy)
        path.quadTo(cx - s * 0.16, cy - s * 0.16, cx, cy - s * 1.02)
        p.drawPath(path)

    elif name == "check":
        p.setBrush(Qt.BrushStyle.NoBrush)
        ck = QPainterPath()
        ck.moveTo(cx - s * 0.78, cy + s * 0.05)
        ck.lineTo(cx - s * 0.18, cy + s * 0.68)
        ck.lineTo(cx + s * 0.82, cy - s * 0.56)
        p.setPen(QPen(color, max(stroke, 2.05), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.drawPath(ck)

    elif name == "check_circle":
        p.drawEllipse(QRectF(cx - s, cy - s, s * 2.0, s * 2.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        ck = QPainterPath()
        ck.moveTo(cx - s * 0.42, cy + s * 0.04)
        ck.lineTo(cx - s * 0.08, cy + s * 0.38)
        ck.lineTo(cx + s * 0.48, cy - s * 0.30)
        p.drawPath(ck)

    elif name == "circle":
        p.drawEllipse(QRectF(cx - s * 0.90, cy - s * 0.90, s * 1.80, s * 1.80))

    elif name == "draft":
        pen_path = QPainterPath()
        pen_path.moveTo(cx - s * 0.74, cy + s * 0.74)
        pen_path.lineTo(cx - s * 0.54, cy + s * 0.12)
        pen_path.lineTo(cx + s * 0.44, cy - s * 0.84)
        pen_path.lineTo(cx + s * 0.84, cy - s * 0.44)
        pen_path.lineTo(cx - s * 0.12, cy + s * 0.54)
        pen_path.closeSubpath()
        p.drawPath(pen_path)
        p.drawLine(QPointF(cx + s * 0.24, cy - s * 0.64), QPointF(cx + s * 0.64, cy - s * 0.24))

    elif name == "copy":
        p.drawRoundedRect(QRectF(cx - s * 0.25, cy - s * 0.85, s * 1.05, s * 1.2), 2.0, 2.0)
        p.drawRoundedRect(QRectF(cx - s * 0.80, cy - s * 0.35, s * 1.05, s * 1.2), 2.0, 2.0)

    elif name == "mark_read":
        # Open-ish envelope + crisp tick, hollow at rest, softly filled on hover
        p.drawRoundedRect(QRectF(cx - s * 0.92, cy - s * 0.60, s * 1.84, s * 1.28), 2.2, 2.2)
        p.setBrush(Qt.BrushStyle.NoBrush)
        ck = QPainterPath()
        ck.moveTo(cx - s * 0.44, cy + s * 0.06)
        ck.lineTo(cx - s * 0.10, cy + s * 0.38)
        ck.lineTo(cx + s * 0.48, cy - s * 0.24)
        p.drawPath(ck)

    elif name == "calendar":
        p.drawRoundedRect(QRectF(cx - s * 0.92, cy - s * 0.68, s * 1.84, s * 1.62), 2.4, 2.4)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawLine(QPointF(cx - s * 0.92, cy - s * 0.18), QPointF(cx + s * 0.92, cy - s * 0.18))
        p.drawLine(QPointF(cx - s * 0.44, cy - s * 0.98), QPointF(cx - s * 0.44, cy - s * 0.56))
        p.drawLine(QPointF(cx + s * 0.44, cy - s * 0.98), QPointF(cx + s * 0.44, cy - s * 0.56))
        p.setBrush(color)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QPointF(cx - s * 0.34, cy + s * 0.32), s * 0.16, s * 0.16)
        p.drawEllipse(QPointF(cx + s * 0.34, cy + s * 0.32), s * 0.16, s * 0.16)

    elif name == "folder":
        fp = QPainterPath()
        fp.moveTo(cx - s * 0.95, cy - s * 0.55)
        fp.lineTo(cx - s * 0.25, cy - s * 0.55)
        fp.lineTo(cx - s * 0.02, cy - s * 0.28)
        fp.lineTo(cx + s * 0.95, cy - s * 0.28)
        fp.lineTo(cx + s * 0.95, cy + s * 0.72)
        fp.lineTo(cx - s * 0.95, cy + s * 0.72)
        fp.closeSubpath()
        p.drawPath(fp)

    elif name == "folder_open":
        fp = QPainterPath()
        fp.moveTo(cx - s * 0.95, cy + s * 0.68)
        fp.lineTo(cx - s * 0.95, cy - s * 0.62)
        fp.lineTo(cx - s * 0.25, cy - s * 0.62)
        fp.lineTo(cx - s * 0.02, cy - s * 0.34)
        fp.lineTo(cx + s * 0.85, cy - s * 0.34)
        fp.lineTo(cx + s * 0.85, cy - s * 0.05)
        p.drawPath(fp)
        flap = QPainterPath()
        flap.moveTo(cx - s * 0.95, cy + s * 0.68)
        flap.lineTo(cx + s * 0.72, cy + s * 0.68)
        flap.lineTo(cx + s * 1.0, cy - s * 0.02)
        flap.lineTo(cx - s * 0.58, cy - s * 0.02)
        flap.closeSubpath()
        p.drawPath(flap)

    elif name == "play":
        tri = QPainterPath()
        tri.moveTo(cx - s * 0.5, cy - s * 0.78)
        tri.lineTo(cx + s * 0.78, cy)
        tri.lineTo(cx - s * 0.5, cy + s * 0.78)
        tri.closeSubpath()
        p.setBrush(color)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawPath(tri)

    elif name == "pause":
        p.setBrush(color)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(QRectF(cx - s * 0.66, cy - s * 0.76, s * 0.44, s * 1.52), 1.6, 1.6)
        p.drawRoundedRect(QRectF(cx + s * 0.22, cy - s * 0.76, s * 0.44, s * 1.52), 1.6, 1.6)

    elif name == "arrow_right":
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawLine(QPointF(cx - s * 0.75, cy), QPointF(cx + s * 0.72, cy))
        p.drawLine(QPointF(cx + s * 0.2, cy - s * 0.52), QPointF(cx + s * 0.72, cy))
        p.drawLine(QPointF(cx + s * 0.2, cy + s * 0.52), QPointF(cx + s * 0.72, cy))

    elif name == "defer":
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawArc(QRectF(cx - s * 0.85, cy - s * 0.85, s * 1.7, s * 1.7), -30 * 16, 260 * 16)
        p.drawLine(QPointF(cx, cy - s * 0.45), QPointF(cx, cy + s * 0.05))
        p.drawLine(QPointF(cx, cy + s * 0.05), QPointF(cx + s * 0.36, cy + s * 0.26))

    elif name == "external":
        # Open-in-app-window square + diagonal outward arrow
        p.setBrush(Qt.BrushStyle.NoBrush)
        box = QPainterPath()
        box.moveTo(cx + s * 0.08, cy - s * 0.72)
        box.lineTo(cx - s * 0.68, cy - s * 0.72)
        box.lineTo(cx - s * 0.68, cy + s * 0.72)
        box.lineTo(cx + s * 0.68, cy + s * 0.72)
        box.lineTo(cx + s * 0.68, cy - s * 0.06)
        p.drawPath(box)
        p.drawLine(QPointF(cx - s * 0.08, cy + s * 0.08), QPointF(cx + s * 0.82, cy - s * 0.82))
        p.drawLine(QPointF(cx + s * 0.28, cy - s * 0.82), QPointF(cx + s * 0.82, cy - s * 0.82))
        p.drawLine(QPointF(cx + s * 0.82, cy - s * 0.82), QPointF(cx + s * 0.82, cy - s * 0.28))

    elif name == "trash":
        # Clean minimalist trash can (lid + handle + bin + 2 vertical lines)
        p.drawLine(QPointF(cx - s * 0.78, cy - s * 0.56), QPointF(cx + s * 0.78, cy - s * 0.56))
        lid = QPainterPath()
        lid.moveTo(cx - s * 0.30, cy - s * 0.56)
        lid.lineTo(cx - s * 0.22, cy - s * 0.86)
        lid.lineTo(cx + s * 0.22, cy - s * 0.86)
        lid.lineTo(cx + s * 0.30, cy - s * 0.56)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(lid)
        bin_p = QPainterPath()
        bin_p.moveTo(cx - s * 0.56, cy - s * 0.56)
        bin_p.lineTo(cx - s * 0.44, cy + s * 0.82)
        bin_p.lineTo(cx + s * 0.44, cy + s * 0.82)
        bin_p.lineTo(cx + s * 0.56, cy - s * 0.56)
        if fill_ratio > 0.01:
            fc = QColor(color)
            fc.setAlphaF(min(1.0, 0.28 * fill_ratio))
            p.setBrush(fc)
        p.drawPath(bin_p)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawLine(QPointF(cx - s * 0.19, cy - s * 0.18), QPointF(cx - s * 0.15, cy + s * 0.48))
        p.drawLine(QPointF(cx + s * 0.19, cy - s * 0.18), QPointF(cx + s * 0.15, cy + s * 0.48))

    p.restore()


# ---- Borderless Crossfade Icon Button ------------------------------------
class CrossfadeIconButton(QAbstractButton):
    """Minimal borderless icon button: hollow at rest, softly filled inside glyph on hover."""

    def __init__(
        self,
        icon_name: str,
        size: int = 26,
        accent: str = "#5EC8F5",
        fg: str = "#DCE8F2",
        stroke: float = 1.75,
        tooltip: str = "",
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._icon = icon_name
        self._prev_icon = icon_name
        self._blend = 1.0
        self._hover_t = 0.0
        self._hovered = False
        self._pressed = False
        self._spinning = False
        self._spin_angle = 0.0
        self._accent = QColor(accent)
        self._fg = QColor(fg)
        self._stroke = stroke
        self._last_t = time.monotonic()

        self.setFixedSize(size, size)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        if tooltip:
            self.setToolTip(tooltip)

        self._anim = QTimer(self)
        self._anim.setInterval(16)
        self._anim.timeout.connect(self._tick)

    def set_icon_name(self, name: str, flash_color: str | None = None) -> None:
        if flash_color:
            self._fg = QColor(flash_color)
        if name == self._icon:
            self.update()
            return
        self._prev_icon = self._icon
        self._icon = name
        self._blend = 0.0
        self._last_t = time.monotonic()
        if not self._anim.isActive():
            self._anim.start()
        self.update()

    def set_spinning(self, spinning: bool) -> None:
        if self._spinning == spinning:
            return
        self._spinning = spinning
        self._last_t = time.monotonic()
        if spinning and not self._anim.isActive():
            self._anim.start()
        self.update()

    def enterEvent(self, event) -> None:
        self._hovered = True
        self._last_t = time.monotonic()
        if not self._anim.isActive():
            self._anim.start()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self._pressed = False
        self._last_t = time.monotonic()
        if not self._anim.isActive():
            self._anim.start()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = True
            self.update()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        self._pressed = False
        self.update()
        super().mouseReleaseEvent(event)

    def _tick(self) -> None:
        now = time.monotonic()
        dt = min(0.05, max(0.001, now - self._last_t))
        self._last_t = now
        need_more = False

        if self._blend < 1.0:
            self._blend = min(1.0, self._blend + dt * 6.5)
            need_more = need_more or (self._blend < 1.0)

        target_h = 1.0 if self._hovered else 0.0
        if abs(target_h - self._hover_t) > 0.01:
            self._hover_t += (target_h - self._hover_t) * min(1.0, dt * 13.0)
            need_more = True
        else:
            self._hover_t = target_h

        if self._spinning:
            self._spin_angle = (self._spin_angle + dt * 330.0) % 360.0
            need_more = True
        elif self._spin_angle != 0.0:
            self._spin_angle = 0.0

        self.update()
        if not need_more:
            self._anim.stop()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = float(self.width()), float(self.height())
        cx, cy = w * 0.5, h * 0.5

        # Blend fg -> accent smoothly on hover (zero circle background!)
        ht = self._hover_t
        col = QColor(
            int(self._fg.red() + (self._accent.red() - self._fg.red()) * ht),
            int(self._fg.green() + (self._accent.green() - self._fg.green()) * ht),
            int(self._fg.blue() + (self._accent.blue() - self._fg.blue()) * ht),
        )

        t = self._blend
        ease = 1.0 - (1.0 - t) ** 3

        if ease < 1.0 and self._prev_icon != self._icon:
            p.save()
            sc = 1.0 - 0.35 * ease
            p.translate(cx, cy)
            p.scale(sc, sc)
            c = QColor(col)
            c.setAlphaF(max(0.0, 1.0 - ease))
            draw_vector_icon(p, self._prev_icon, QRectF(-cx, -cy, w, h), c, stroke=self._stroke, fill_ratio=ht)
            p.restore()

        p.save()
        p.translate(cx, cy)
        if self._spinning:
            p.rotate(self._spin_angle)
        sc = (0.72 + 0.28 * ease) * (0.86 if self._pressed else (1.08 if self._hovered else 1.0))
        p.scale(sc, sc)
        c = QColor(col)
        c.setAlphaF(max(0.0, min(1.0, ease)))
        draw_vector_icon(p, self._icon, QRectF(-cx, -cy, w, h), c, stroke=self._stroke, fill_ratio=ht)
        p.restore()


# ---- Rolling Number Odometer Badge --------------------------------------
class OdometerBadge(QWidget):
    """Pill badge with smooth vertical rolling digits (e.g., unread count)."""

    def __init__(self, suffix: str = "unread", accent: str = "#5EC8F5", parent=None) -> None:
        super().__init__(parent)
        self._suffix = suffix
        self._accent = QColor(accent)
        self._value = 0
        self._prev_value = 0
        self._roll = 1.0
        self._direction = 1.0
        self._last_t = time.monotonic()
        self.setFixedHeight(26)
        self._resize_for(0)

        self._anim = QTimer(self)
        self._anim.setInterval(16)
        self._anim.timeout.connect(self._tick)

    def _resize_for(self, n: int) -> None:
        f = crisp_font(UI_FONT, 11, QFont.Weight.DemiBold)
        fm = QFontMetrics(f)
        num_w = max(14, fm.horizontalAdvance(str(max(n, self._prev_value))))
        suf_w = fm.horizontalAdvance(self._suffix)
        self.setFixedWidth(int(num_w + suf_w + 26))

    def set_value(self, value: int) -> None:
        value = max(0, int(value))
        if value == self._value:
            return
        self._prev_value = self._value
        self._value = value
        self._direction = 1.0 if value > self._prev_value else -1.0
        self._roll = 0.0
        self._last_t = time.monotonic()
        self._resize_for(value)
        if not self._anim.isActive():
            self._anim.start()
        self.update()

    def value(self) -> int:
        return self._value

    def _tick(self) -> None:
        now = time.monotonic()
        dt = min(0.05, max(0.001, now - self._last_t))
        self._last_t = now
        self._roll = min(1.0, self._roll + dt * 3.8)
        if self._roll >= 1.0:
            self._prev_value = self._value
            self._anim.stop()
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        w, h = float(self.width()), float(self.height())
        rect = QRectF(0.75, 0.75, w - 1.5, h - 1.5)
        r = rect.height() * 0.5
        a = self._accent

        p.setBrush(QColor(a.red(), a.green(), a.blue(), 34))
        p.setPen(QPen(QColor(a.red(), a.green(), a.blue(), 92), 1.0))
        p.drawRoundedRect(rect, r, r)

        f = crisp_font(UI_FONT, 11, QFont.Weight.DemiBold)
        p.setFont(f)
        fm = p.fontMetrics()
        cur_s = str(self._value)
        prev_s = str(self._prev_value)
        num_w = max(fm.horizontalAdvance(cur_s), fm.horizontalAdvance(prev_s))

        slot = QRectF(10.0, 2.0, num_w + 2.0, h - 4.0)
        p.save()
        p.setClipRect(slot)
        t = 1.0 - (1.0 - self._roll) ** 3
        span = h * 0.85
        if t < 1.0:
            old_c = QColor("#E4F6FF")
            old_c.setAlphaF(max(0.0, 1.0 - t))
            p.setPen(old_c)
            p.drawText(
                slot.translated(0.0, -self._direction * span * t),
                int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight),
                prev_s,
            )
        new_c = QColor("#E4F6FF")
        new_c.setAlphaF(max(0.0, min(1.0, t)))
        p.setPen(new_c)
        p.drawText(
            slot.translated(0.0, self._direction * span * (1.0 - t)),
            int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight),
            cur_s,
        )
        p.restore()

        p.setPen(QColor(210, 238, 252, 220))
        p.drawText(
            QRectF(10.0 + num_w + 6.0, 0.0, w - (10.0 + num_w + 14.0), h),
            int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
            self._suffix,
        )


# ---- Per-Card Grey Shimmer Placeholder ----------------------------------
class ShimmerCard(QWidget):
    """Single blank grey card with its own subtle diagonal shimmer sweep."""

    def __init__(self, height: int = 62, radius: float = 12.0, phase_offset: float = 0.0, parent=None) -> None:
        super().__init__(parent)
        self.setFixedHeight(height)
        self._radius = radius
        self._phase = -0.35 - phase_offset
        self._last_t = time.monotonic()

        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    def _tick(self) -> None:
        if not self.isVisible():
            return
        now = time.monotonic()
        dt = min(0.05, max(0.001, now - self._last_t))
        self._last_t = now
        self._phase += dt * 1.15
        if self._phase > 1.5:
            self._phase = -0.5
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = float(self.width()), float(self.height())
        rect = QRectF(0.5, 0.5, w - 1.0, h - 1.0)
        path = QPainterPath()
        path.addRoundedRect(rect, self._radius, self._radius)

        p.save()
        p.setClipPath(path)
        p.fillPath(path, QColor(255, 255, 255, 16))

        # Per-card shimmer sweep
        cx = w * self._phase
        band = max(90.0, w * 0.42)
        grad = QLinearGradient(cx - band * 0.5, 0.0, cx + band * 0.5, h * 0.35)
        grad.setColorAt(0.0, QColor(255, 255, 255, 0))
        grad.setColorAt(0.5, QColor(255, 255, 255, 38))
        grad.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.fillRect(rect, grad)
        p.restore()

        p.setPen(QPen(QColor(255, 255, 255, 26), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)


# ---- Clean Hidden-Scrollbar Scroll Area with Zero-Jitter Rubber-Band ----
class RubberBandScrollArea(QScrollArea):
    """Hidden-scrollbar ScrollArea with smooth host-translated rubber-band overscroll."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setStyleSheet("QScrollArea { background: transparent; border: none; }")

        self._bounce_y = 0.0
        self._bounce_v = 0.0
        self._scroll_anim = None
        self._last_t = time.monotonic()

        self._spring = QTimer(self)
        self._spring.setInterval(16)
        self._spring.timeout.connect(self._tick_spring)

        self._host = QWidget()
        self._host.setStyleSheet("background: transparent;")
        self._lay = QVBoxLayout(self._host)
        self._lay.setContentsMargins(0, 2, 0, 4)
        self._lay.setSpacing(6)
        self.setWidget(self._host)
        self.verticalScrollBar().valueChanged.connect(lambda _v: self._apply_bounce())

    @property
    def host(self) -> QWidget:
        return self._host

    @property
    def content_layout(self) -> QVBoxLayout:
        return self._lay

    def smooth_scroll_to_widget(self, w: QWidget | None, margin: int = 16) -> None:
        """Smoothly glide scrollbar so widget sits comfortably inside the viewport."""
        if w is None or not w.isVisible():
            return
        sb = self.verticalScrollBar()
        vp_h = self.viewport().height()
        if vp_h <= 0:
            return
        top = w.mapTo(self._host, QPoint(0, 0)).y()
        bot = top + w.height()
        cur = sb.value()
        target = cur
        if top < cur + margin:
            target = top - margin
        elif bot > cur + vp_h - margin:
            target = bot - vp_h + margin
        target = max(sb.minimum(), min(sb.maximum(), int(target)))
        if abs(target - cur) < 2:
            return
        if self._scroll_anim is not None:
            self._scroll_anim.stop()
        anim = QPropertyAnimation(sb, b"value", self)
        anim.setDuration(260)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.setStartValue(cur)
        anim.setEndValue(target)
        self._scroll_anim = anim
        anim.start()

    def wheelEvent(self, event: QWheelEvent) -> None:
        sb = self.verticalScrollBar()
        dy = event.angleDelta().y()
        at_top = sb.value() <= sb.minimum()
        at_bot = sb.value() >= sb.maximum()
        if (dy > 0 and at_top) or (dy < 0 and at_bot):
            # Translate host widget directly (zero layout margin churn, zero jitter!)
            damp = max(0.16, 1.0 - abs(self._bounce_y) / 42.0)
            self._bounce_y = max(-36.0, min(36.0, self._bounce_y + dy * 0.14 * damp))
            self._bounce_v = 0.0
            self._apply_bounce()
            self._last_t = time.monotonic()
            if not self._spring.isActive():
                self._spring.start()
            event.accept()
            return
        if abs(self._bounce_y) > 0.2:
            self._bounce_y = 0.0
            self._bounce_v = 0.0
            self._spring.stop()
        step = -int(dy * 0.45)
        sb.setValue(max(sb.minimum(), min(sb.maximum(), sb.value() + step)))
        self._apply_bounce()
        event.accept()

    def _tick_spring(self) -> None:
        now = time.monotonic()
        dt = min(0.04, max(0.001, now - self._last_t))
        self._last_t = now
        acc = -290.0 * self._bounce_y - 22.0 * self._bounce_v
        self._bounce_v += acc * dt
        self._bounce_y += self._bounce_v * dt
        if abs(self._bounce_y) < 0.25 and abs(self._bounce_v) < 1.5:
            self._bounce_y = 0.0
            self._bounce_v = 0.0
            self._spring.stop()
        self._apply_bounce()

    def _apply_bounce(self) -> None:
        sb = self.verticalScrollBar()
        self._host.move(self._host.x(), int(round(-sb.value() + self._bounce_y)))


# ---- Spring-Physics Swipeable Card with Smooth Swipe-Away ---------------
class SwipeableCard(QWidget):
    """Wraps a card with horizontal drag-to-swipe actions, spring snap-back, and swipe-away dismiss."""

    swiped_right = Signal()
    swiped_left = Signal()

    def __init__(
        self,
        right_label: str = "Read",
        right_icon: str = "check",
        right_color: str = "#7EF2A6",
        left_label: str = "Q",
        left_icon: str = "q_mark",
        left_color: str = "#5EC8F5",
        radius: float = 12.0,
        dismiss_on_right: bool = False,
        dismiss_on_left: bool = False,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._right_label = right_label
        self._right_icon = right_icon
        self._right_color = QColor(right_color)
        self._left_label = left_label
        self._left_icon = left_icon
        self._left_color = QColor(left_color)
        self._radius = radius
        self._dismiss_on_right = dismiss_on_right
        self._dismiss_on_left = dismiss_on_left

        self._body = QFrame(self)
        self._body.setObjectName("SwipeBody")
        self._offset = 0.0
        self._vel = 0.0
        self._dragging = False
        self._dismissing = False
        self._dismiss_dir = 0.0
        self._dismiss_cb = None
        self._press_pos = QPoint()
        self._press_x = 0.0
        self._last_t = time.monotonic()
        self._threshold = 70.0

        self._spring = QTimer(self)
        self._spring.setInterval(16)
        self._spring.timeout.connect(self._tick_spring)
        self._collapse_anim = None

    @property
    def body(self) -> QFrame:
        return self._body

    def animate_dismiss(self, direction: float = 1.0, on_done=None) -> None:
        """Smoothly slide the card off-screen horizontally, collapse height, then call on_done."""
        if self._dismissing:
            return
        self._dismissing = True
        self._dismiss_dir = 1.0 if direction >= 0 else -1.0
        self._dismiss_cb = on_done
        self._dragging = False
        self._last_t = time.monotonic()
        if not self._spring.isActive():
            self._spring.start()

    def _start_collapse(self) -> None:
        a = QPropertyAnimation(self, b"maximumHeight", self)
        a.setDuration(200)
        a.setEasingCurve(QEasingCurve.Type.OutCubic)
        a.setStartValue(max(1, self.height()))
        a.setEndValue(0)
        m = QPropertyAnimation(self, b"minimumHeight", self)
        m.setDuration(200)
        m.setEasingCurve(QEasingCurve.Type.OutCubic)
        m.setStartValue(max(1, self.height()))
        m.setEndValue(0)

        def _finish() -> None:
            cb = self._dismiss_cb
            self._dismiss_cb = None
            if cb is not None:
                cb()

        a.finished.connect(_finish)
        self._collapse_anim = (a, m)
        a.start()
        m.start()

    def resizeEvent(self, event) -> None:
        self._body.setGeometry(int(round(self._offset)), 0, self.width(), self.height())
        super().resizeEvent(event)

    def mousePressEvent(self, event) -> None:
        if self._dismissing:
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = False
            self._press_pos = event.globalPosition().toPoint()
            self._press_x = self._offset
            self._vel = 0.0
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._dismissing:
            return
        if event.buttons() & Qt.MouseButton.LeftButton:
            dx = float(event.globalPosition().toPoint().x() - self._press_pos.x())
            if not self._dragging and abs(dx) > 8.0:
                self._dragging = True
                self._spring.stop()
            if self._dragging:
                raw = self._press_x + dx
                max_pull = 128.0
                if abs(raw) > max_pull:
                    sign = 1.0 if raw > 0 else -1.0
                    raw = sign * (max_pull + (abs(raw) - max_pull) * 0.28)
                self._offset = raw
                self._body.move(int(round(self._offset)), 0)
                self.update()
                event.accept()
                return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if self._dismissing:
            return
        if self._dragging:
            self._dragging = False
            if self._offset >= self._threshold:
                if self._dismiss_on_right:
                    self.animate_dismiss(1.0, on_done=self.swiped_right.emit)
                    event.accept()
                    return
                self.swiped_right.emit()
            elif self._offset <= -self._threshold:
                if self._dismiss_on_left:
                    self.animate_dismiss(-1.0, on_done=self.swiped_left.emit)
                    event.accept()
                    return
                self.swiped_left.emit()
            self._start_spring()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def _start_spring(self) -> None:
        self._last_t = time.monotonic()
        if not self._spring.isActive():
            self._spring.start()

    def _tick_spring(self) -> None:
        now = time.monotonic()
        dt = min(0.04, max(0.001, now - self._last_t))
        self._last_t = now
        if self._dismissing:
            target = self._dismiss_dir * max(float(self.width()) + 40.0, 560.0)
            self._offset += (target - self._offset) * min(1.0, dt * 13.5)
            self._body.move(int(round(self._offset)), 0)
            self.update()
            if abs(self._offset) >= float(self.width()) - 6.0:
                self._spring.stop()
                self._start_collapse()
            return
        acc = -320.0 * self._offset - 22.0 * self._vel
        self._vel += acc * dt
        self._offset += self._vel * dt
        if abs(self._offset) < 0.4 and abs(self._vel) < 2.0:
            self._offset = 0.0
            self._vel = 0.0
            self._spring.stop()
        self._body.move(int(round(self._offset)), 0)
        self.update()

    def paintEvent(self, event) -> None:
        if abs(self._offset) < 2.0:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = float(self.width()), float(self.height())
        if h < 6.0:
            return
        rect = QRectF(0.5, 0.5, w - 1.0, h - 1.0)
        path = QPainterPath()
        path.addRoundedRect(rect, self._radius, self._radius)

        prog = min(1.0, abs(self._offset) / self._threshold)
        if self._offset > 0:
            c = self._right_color
            p.fillPath(path, QColor(c.red(), c.green(), c.blue(), int(28 + 56 * prog)))
            icon_r = QRectF(12.0, h * 0.5 - 10.0, 20.0, 20.0)
            draw_vector_icon(p, self._right_icon, icon_r, QColor(c.red(), c.green(), c.blue(), int(120 + 135 * prog)), stroke=1.9, fill_ratio=prog * 0.6)
            if self._offset > 44:
                p.setFont(crisp_font(UI_FONT, 11, QFont.Weight.DemiBold))
                p.setPen(QColor(c.red(), c.green(), c.blue(), int(160 + 95 * prog)))
                p.drawText(QRectF(36.0, 0.0, 80.0, h), int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), self._right_label)
        else:
            c = self._left_color
            p.fillPath(path, QColor(c.red(), c.green(), c.blue(), int(28 + 56 * prog)))
            icon_r = QRectF(w - 32.0, h * 0.5 - 10.0, 20.0, 20.0)
            draw_vector_icon(p, self._left_icon, icon_r, QColor(c.red(), c.green(), c.blue(), int(120 + 135 * prog)), stroke=1.9, fill_ratio=prog * 0.6)
            if self._offset < -44:
                p.setFont(crisp_font(UI_FONT, 11, QFont.Weight.DemiBold))
                p.setPen(QColor(c.red(), c.green(), c.blue(), int(160 + 95 * prog)))
                p.drawText(QRectF(w - 118.0, 0.0, 82.0, h), int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight), self._left_label)
