"""text_feed.py - Q's iOS-inspired smoked liquid-glass pull-lip and dropdown Text Feed dock.

How it works:
* On the Windows desktop (foreground window is Progman / WorkerW), holding Left Shift (polled
  via GetAsyncKeyState with zero global hooks) reveals a slim smoked liquid-glass pull-lip peeking
  behind Q's island pill, with seasonal particle effects on its left and right wings.
* Clicking the pull-lip plays the muffled card-swipe "dropdown" SFX and smoothly springs open the
  rounded-bottom Text Feed dock ON TOP of the island (the island keeps running underneath).
* Clicking outside the dock sheet anywhere (unless inside Q's island or an open file picker) or
  clicking the × button smoothly fades and tucks it away. Losing focus alone (e.g. Alt+Tab,
  notifications) keeps the dock open on top of windows.
* Dragging the sheet or passive bottom grab-bar downward when already open applies iOS rubber-band
  resistance and springs back on release; dragging up past the threshold tucks the dock away.
* Typing normal text (with optional Ctrl+V screenshot paste or + file pick) sends to Q's brain
  silently by default (zero ElevenLabs credits) and chimes "done" on reply arrival.
* Lines starting with "/" run locally as instant slash commands and auto-switch the composer to
  Google Sans Code. The Debug tab tails Q's live log buffer in Google Sans Code.
"""

from __future__ import annotations

import collections
import ctypes
import ctypes.wintypes
import datetime
import json
import math
import os
import random
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable

from PySide6.QtCore import (QBuffer, QByteArray, QEasingCurve, QEvent, QIODevice,
                            QPoint, QPointF, QProcess, QPropertyAnimation, QRectF,
                            Qt, QTimer, Signal)
from PySide6.QtGui import (QColor, QCursor, QFont, QGuiApplication, QImage,
                           QLinearGradient, QPainter, QPainterPath, QPen,
                           QPixmap, QRadialGradient)
from PySide6.QtWidgets import (QApplication, QComboBox, QFileDialog, QFrame,
                               QGraphicsOpacityEffect, QHBoxLayout, QLabel,
                               QLineEdit, QPlainTextEdit, QPushButton,
                               QScrollArea, QSizePolicy, QStackedWidget,
                               QVBoxLayout, QWidget)

from cta_panel import CTAPanel
from env_vault import KeysVaultPanel, _BackCircleButton
from google_panels import GCalPanel, GmailPanel
from spotify_panel import SpotifyPanel
from ui_fx import load_dock_config, save_dock_config

try:
    import openai_costs
except Exception:
    openai_costs = None

try:
    from tts_eleven import MONTHLY_CREDIT_CAP, USAGE_FILE
except Exception:
    MONTHLY_CREDIT_CAP = 10_000
    USAGE_FILE = Path(__file__).parent / "data" / "voice_usage.json"

# ---- Tunables ------------------------------------------------------------
UI_FONT = "Google Sans"
CODE_FONT = "Google Sans Code"

VK_LBUTTON = 0x01            # Left mouse button (outside-click dismiss while dock is open)
VK_RBUTTON = 0x02            # Right mouse button (outside-click dismiss while dock is open)
VK_RMENU = 0xA0              # Left Shift (hold while on desktop to reveal pull-lip)
POLL_MS = 60                 # GetAsyncKeyState polling interval (zero hooks, ~0% CPU)

LIP_W = 500                  # Pull-lip total width (flanks Q's 250 px welcome pill evenly)
LIP_H = 60                   # Drawn lip height (flush with welcome pill bottom: 10 + 50)
LIP_CANVAS_H = 82            # Extra height for soft drop shadow under the lip
LIP_RADIUS = 20.0
PILL_CLEAR_W = 256.0         # Center span kept clear of seasonal particles (pill sits here)

DOCK_W = 612                 # Total transparent window width (includes shadow margin)
SHEET_MARGIN_X = 14          # Side shadow margin
SHEET_MARGIN_B = 56          # Bottom room for drop shadow + elastic rubber-band pull-down
SHEET_BASE_H = 520           # Default resting sheet height (~half of 1080p screen; dynamically sized at runtime)
DOCK_H = SHEET_BASE_H + SHEET_MARGIN_B
SHEET_RADIUS = 34.0

ANIM_MS = 16                 # ~60 Hz animation tick
# Matches StatusIsland spring physics (lively Apple-style overshoot & settle)
LIP_STIFFNESS = 260.0
LIP_DAMPING = 20.0
DOCK_STIFFNESS = 220.0
DOCK_DAMPING = 19.0
TAB_STIFFNESS = 340.0
TAB_DAMPING = 25.0

DRAG_CLOSE_PX = 58.0         # Pulling up past this closes the dock
RUBBER_MAX_PX = 48.0         # Max elastic downward stretch when already open

MAX_IMAGE_EDGE = 1600        # Scale huge pasted screenshots down before JPEG encode
JPEG_QUALITY = 85
MAX_LOG_LINES = 400
LOG_DIR = Path(__file__).parent / "logs"

DESKTOP_CLASSES = ("Progman", "WorkerW")
SEASONS = ("auto", "winter", "summer", "monsoon", "autumn")
# --------------------------------------------------------------------------


# ---- Win32 helpers (zero hooks) ------------------------------------------
if sys.platform == "win32":
    _user32 = ctypes.windll.user32
    _user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    _user32.GetAsyncKeyState.restype = ctypes.c_short
    _user32.GetForegroundWindow.restype = ctypes.wintypes.HWND
    _user32.GetClassNameW.argtypes = [ctypes.wintypes.HWND, ctypes.c_wchar_p, ctypes.c_int]
    _user32.GetClassNameW.restype = ctypes.c_int
else:
    _user32 = None


def _right_alt_down() -> bool:
    if _user32 is None:
        return False
    return bool(_user32.GetAsyncKeyState(VK_RMENU) & 0x8000)


def _mouse_buttons_down() -> bool:
    if _user32 is None:
        return False
    return bool(
        (_user32.GetAsyncKeyState(VK_LBUTTON) & 0x8000)
        or (_user32.GetAsyncKeyState(VK_RBUTTON) & 0x8000)
    )


def _foreground_hwnd() -> int:
    if _user32 is None:
        return 0
    hwnd = _user32.GetForegroundWindow()
    return int(hwnd) if hwnd else 0


def _foreground_class() -> str:
    if _user32 is None:
        return ""
    hwnd = _user32.GetForegroundWindow()
    if not hwnd:
        return ""
    buf = ctypes.create_unicode_buffer(128)
    n = _user32.GetClassNameW(hwnd, buf, 128)
    return buf.value[:n] if n > 0 else ""


def is_on_desktop(extra_hwnds: tuple[int, ...] = ()) -> bool:
    """True when the user is looking at the desktop (or interacting with Q's own lip/dock)."""
    if _user32 is None:
        return True
    hwnd = _foreground_hwnd()
    if not hwnd:
        return True
    if hwnd in extra_hwnds:
        return True
    return _foreground_class() in DESKTOP_CLASSES


def _bottom_rounded_rect(rect: QRectF, r: float) -> QPainterPath:
    """Flat top edge (flush with screen top), smooth rounded bottom corners."""
    x, y, w, h = rect.x(), rect.y(), rect.width(), rect.height()
    r = max(0.0, min(r, w * 0.5, h))
    p = QPainterPath()
    p.moveTo(x, y)
    p.lineTo(x + w, y)
    p.lineTo(x + w, y + h - r)
    p.quadTo(x + w, y + h, x + w - r, y + h)
    p.lineTo(x + r, y + h)
    p.quadTo(x, y + h, x, y + h - r)
    p.closeSubpath()
    return p


def _ui_font(px: int, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
    f = QFont(UI_FONT)
    f.setFamilies([UI_FONT, "Segoe UI Variable", "Segoe UI"])
    f.setPixelSize(px)
    f.setWeight(weight)
    f.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    f.setStyleStrategy(QFont.StyleStrategy.PreferAntialias | QFont.StyleStrategy.PreferQuality)
    return f


def _code_font(px: int, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
    f = QFont(CODE_FONT)
    f.setFamilies([CODE_FONT, "Cascadia Mono", "Consolas"])
    f.setPixelSize(px)
    f.setWeight(weight)
    f.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    f.setStyleStrategy(QFont.StyleStrategy.PreferAntialias | QFont.StyleStrategy.PreferQuality)
    return f


def _greeting_text(now: datetime.datetime | None = None) -> str:
    hour = (now or datetime.datetime.now()).hour
    if hour < 12:
        return "Good Morning."
    if hour < 18:
        return "Good Afternoon."
    return "Good Evening."


def current_season(override: str = "auto", now: datetime.date | None = None) -> str:
    if override in ("winter", "summer", "monsoon", "autumn"):
        return override
    month = (now or datetime.date.today()).month
    if month in (11, 12, 1, 2):
        return "winter"
    if month in (3, 4, 5, 6):
        return "summer"
    if month in (7, 8, 9):
        return "monsoon"
    return "autumn"


def _read_eleven_credits() -> tuple[float | None, float]:
    try:
        data = json.loads(USAGE_FILE.read_text(encoding="utf-8"))
        if data.get("month") == datetime.datetime.now().strftime("%Y-%m"):
            return float(data.get("credits", 0.0)), float(MONTHLY_CREDIT_CAP)
    except Exception:
        pass
    return None, float(MONTHLY_CREDIT_CAP)


def _image_to_jpeg(img: QImage) -> bytes | None:
    if img.isNull():
        return None
    w, h = img.width(), img.height()
    if max(w, h) > MAX_IMAGE_EDGE:
        img = img.scaled(MAX_IMAGE_EDGE, MAX_IMAGE_EDGE,
                         Qt.AspectRatioMode.KeepAspectRatio,
                         Qt.TransformationMode.SmoothTransformation)
    ba = QByteArray()
    buf = QBuffer(ba)
    if not buf.open(QIODevice.OpenModeFlag.WriteOnly):
        return None
    ok = img.save(buf, "JPEG", JPEG_QUALITY)
    buf.close()
    return bytes(ba) if ok else None


def _lerp_color(a: QColor, b: QColor, t: float) -> QColor:
    t = max(0.0, min(1.0, t))
    return QColor(
        int(a.red() + (b.red() - a.red()) * t),
        int(a.green() + (b.green() - a.green()) * t),
        int(a.blue() + (b.blue() - a.blue()) * t),
        int(a.alpha() + (b.alpha() - a.alpha()) * t),
    )


# ---- Live stdout/stderr ring buffer for Debug tab ------------------------
class LogTee:
    """Lightweight thread-safe tee capturing print/log lines for the dock Debug tab."""

    def __init__(self, target, maxlen: int = MAX_LOG_LINES) -> None:
        self._target = target
        self._lines: collections.deque[str] = collections.deque(maxlen=maxlen)
        self._partial = ""
        self._version = 0

    def write(self, data: str) -> int:
        try:
            if self._target is not None:
                self._target.write(data)
        except Exception:
            pass
        if data:
            self._partial += data
            while "\n" in self._partial:
                line, self._partial = self._partial.split("\n", 1)
                self._lines.append(line.rstrip("\r"))
                self._version += 1
        return len(data)

    def flush(self) -> None:
        try:
            if self._target is not None:
                self._target.flush()
        except Exception:
            pass

    def isatty(self) -> bool:
        try:
            return bool(self._target and self._target.isatty())
        except Exception:
            return False

    def __getattr__(self, name: str):
        return getattr(self._target, name)

    @property
    def version(self) -> int:
        return self._version

    def snapshot(self) -> str:
        tail = self._partial.rstrip("\r")
        lines = list(self._lines)
        if tail:
            lines.append(tail)
        return "\n".join(lines)

    def clear(self) -> None:
        self._lines.clear()
        self._partial = ""
        self._version += 1


def install_log_tee() -> LogTee:
    """Install (or return existing) LogTee on sys.stdout / sys.stderr."""
    if isinstance(sys.stdout, LogTee):
        return sys.stdout
    tee = LogTee(sys.stdout)
    sys.stdout = tee
    sys.stderr = tee
    return tee


# ---- Pull-Lip (smoked liquid-glass ears with seasonal particles) ---------
class PullLipWindow(QWidget):
    clicked = Signal()

    def __init__(self, season_override: str = "auto") -> None:
        super().__init__()
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.resize(LIP_W + 24, LIP_CANVAS_H)

        self._season_override = season_override
        self._hovered = False
        self._prog = 0.0
        self._vel = 0.0
        self._target = 0.0
        self._last_t = time.monotonic()
        self._phase = 0.0
        self._rng = random.Random(2026)
        self._particles: list[list[float]] = []
        self._seed_particles()

        self._timer = QTimer(self)
        self._timer.setInterval(ANIM_MS)
        self._timer.timeout.connect(self._tick)

        self._place()

    def _place(self) -> None:
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return
        geo = screen.geometry()
        x = geo.x() + (geo.width() - self.width()) // 2
        self.move(x, geo.y())

    @property
    def active_season(self) -> str:
        return current_season(self._season_override)

    def set_season_override(self, season: str) -> None:
        self._season_override = season if season in SEASONS else "auto"
        self._seed_particles()
        self.update()

    def _seed_particles(self) -> None:
        wing_w = (LIP_W - PILL_CLEAR_W) * 0.5 - 8.0
        self._particles = []
        for side in (0, 1):
            for _ in range(8):
                self._particles.append([
                    self._rng.uniform(4.0, wing_w),
                    self._rng.uniform(2.0, LIP_H - 4.0),
                    self._rng.uniform(1.4, 3.0),
                    self._rng.uniform(7.0, 18.0),
                    self._rng.uniform(-6.0, 6.0),
                    float(side),
                    self._rng.uniform(0.40, 0.88),
                ])

    def set_open(self, show: bool) -> None:
        if show:
            self._place()
            if not self.isVisible():
                self.show()
            self._target = 1.0
        else:
            self._target = 0.0
        self._last_t = time.monotonic()
        if not self._timer.isActive():
            self._timer.start()

    def hide_now(self) -> None:
        self._target = 0.0
        self._prog = 0.0
        self._vel = 0.0
        self._hovered = False
        self._timer.stop()
        self.hide()

    def _tick(self) -> None:
        now = time.monotonic()
        dt = min(0.05, max(0.001, now - self._last_t))
        self._last_t = now
        self._phase += dt

        acc = LIP_STIFFNESS * (self._target - self._prog) - LIP_DAMPING * self._vel
        self._vel += acc * dt
        self._prog += self._vel * dt
        if abs(self._target - self._prog) < 0.004 and abs(self._vel) < 0.01:
            self._prog = self._target
            self._vel = 0.0

        wing_w = (LIP_W - PILL_CLEAR_W) * 0.5 - 8.0
        season = self.active_season
        for p in self._particles:
            if season == "winter":
                p[1] += p[3] * dt * 0.55
                p[0] += math.sin(self._phase * 1.4 + p[6] * 10.0) * 5.0 * dt
            elif season == "summer":
                p[1] -= p[3] * dt * 0.35
                p[0] += math.cos(self._phase * 0.9 + p[6] * 8.0) * 3.5 * dt
            elif season == "monsoon":
                p[1] += p[3] * dt * 2.8
                p[0] -= p[3] * dt * 0.65
            else:  # autumn
                p[1] += p[3] * dt * 0.72
                p[0] += (math.sin(self._phase * 1.8 + p[6] * 9.0) * 9.0 + 3.0) * dt

            if p[1] > LIP_H + 2:
                p[1] = -3.0
                p[0] = self._rng.uniform(4.0, wing_w)
            elif p[1] < -4.0:
                p[1] = LIP_H + 1.0
                p[0] = self._rng.uniform(4.0, wing_w)
            if p[0] < 2.0:
                p[0] = wing_w - 2.0
            elif p[0] > wing_w:
                p[0] = 4.0

        if self._target == 0.0 and self._prog <= 0.005:
            self._timer.stop()
            self.hide()
            return
        self.update()

    def enterEvent(self, event) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
            event.accept()
            return
        super().mousePressEvent(event)

    def _draw_snowflake(self, painter: QPainter, cx: float, cy: float, r: float, alpha: float) -> None:
        pen = QPen(QColor(226, 241, 255, int(255 * alpha)), 0.9,
                   Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        rot = self._phase * 0.25
        for k in range(3):
            a = rot + k * (math.pi / 3.0)
            dx, dy = math.cos(a) * r, math.sin(a) * r
            painter.drawLine(QPointF(cx - dx, cy - dy), QPointF(cx + dx, cy + dy))

    def paintEvent(self, event) -> None:
        if self._prog <= 0.005:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        prog = max(0.0, min(1.12, self._prog))
        vis_h = LIP_H * prog
        left = (self.width() - LIP_W) * 0.5
        rect = QRectF(left, 0.0, float(LIP_W), vis_h)
        path = _bottom_rounded_rect(rect, min(LIP_RADIUS, vis_h * 0.7))

        alpha_mul = max(0.0, min(1.0, self._prog * 1.15))

        for i, spread, a in ((0, 10, 26), (1, 5, 38)):
            srect = QRectF(left - spread * 0.4, 2.0 + i * 2.0, LIP_W + spread * 0.8, vis_h + spread * 0.7)
            p.fillPath(_bottom_rounded_rect(srect, LIP_RADIUS + 4), QColor(0, 0, 0, int(a * alpha_mul)))

        p.save()
        p.setClipPath(path)

        grad = QLinearGradient(0, 0, 0, vis_h)
        grad.setColorAt(0.0, QColor(14, 17, 24, int(196 * alpha_mul)))
        grad.setColorAt(1.0, QColor(9, 11, 16, int((182 if not self._hovered else 198) * alpha_mul)))
        p.fillPath(path, grad)

        season = self.active_season
        rim_tint = {
            "winter": QColor(222, 240, 255, int(92 * alpha_mul)),
            "summer": QColor(255, 226, 150, int(88 * alpha_mul)),
            "monsoon": QColor(175, 210, 240, int(84 * alpha_mul)),
            "autumn": QColor(255, 168, 96, int(86 * alpha_mul)),
        }[season]

        wing_w = (LIP_W - PILL_CLEAR_W) * 0.5
        right_wing_x = left + LIP_W - wing_w

        wash_alpha = int((26 if self._hovered else 18) * alpha_mul)
        wash_color = {
            "winter": QColor(195, 228, 255, wash_alpha),
            "summer": QColor(255, 208, 120, wash_alpha),
            "monsoon": QColor(145, 190, 232, wash_alpha),
            "autumn": QColor(255, 148, 78, wash_alpha),
        }[season]
        p.fillRect(QRectF(left, 0, LIP_W, vis_h), wash_color)

        p.setPen(Qt.PenStyle.NoPen)
        for pt in self._particles:
            px_rel, py, sz, _sy, _dr, side, a = pt
            px = (left + px_rel) if side == 0 else (right_wing_x + px_rel)
            if season == "winter":
                glow = QRadialGradient(px, py, sz * 2.2)
                glow.setColorAt(0.0, QColor(232, 244, 255, int(130 * a * alpha_mul)))
                glow.setColorAt(1.0, QColor(232, 244, 255, 0))
                p.setBrush(glow)
                p.drawEllipse(QPointF(px, py), sz * 2.2, sz * 2.2)
                p.setBrush(QColor(255, 255, 255, int(230 * a * alpha_mul)))
                p.drawEllipse(QPointF(px, py), sz * 0.65, sz * 0.65)
            elif season == "summer":
                glow = QRadialGradient(px, py, sz * 2.8)
                glow.setColorAt(0.0, QColor(255, 228, 148, int(145 * a * alpha_mul)))
                glow.setColorAt(1.0, QColor(255, 210, 110, 0))
                p.setBrush(glow)
                p.drawEllipse(QPointF(px, py), sz * 2.8, sz * 2.8)
                p.setBrush(QColor(255, 244, 200, int(215 * a * alpha_mul)))
                p.drawEllipse(QPointF(px, py), sz * 0.55, sz * 0.55)
            elif season == "monsoon":
                pen = QPen(QColor(196, 224, 248, int(135 * a * alpha_mul)), 1.1,
                           Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
                p.setPen(pen)
                p.drawLine(QPointF(px, py), QPointF(px - 2.6, py + 7.5))
                p.setPen(Qt.PenStyle.NoPen)
            else:  # autumn
                p.setBrush(QColor(255, 162, 88, int(195 * a * alpha_mul)))
                p.drawEllipse(QPointF(px, py), sz * 1.1, sz * 0.55)

        if season == "winter":
            drift = math.sin(self._phase * 0.9) * 2.0
            self._draw_snowflake(p, left + 62.0 + drift, min(vis_h - 14.0, 32.0), 5.0, 0.52 * alpha_mul)
            self._draw_snowflake(p, right_wing_x + wing_w - 62.0 - drift, min(vis_h - 18.0, 26.0), 5.0, 0.52 * alpha_mul)
        elif season == "summer":
            for cx in (left + 44.0, right_wing_x + wing_w - 44.0):
                sg = QRadialGradient(cx, vis_h * 0.35, 34.0)
                sg.setColorAt(0.0, QColor(255, 212, 120, int(48 * alpha_mul)))
                sg.setColorAt(1.0, QColor(255, 212, 120, 0))
                p.setBrush(sg)
                p.drawEllipse(QPointF(cx, vis_h * 0.35), 34.0, 34.0)

        p.setPen(Qt.PenStyle.NoPen)
        for rx in (left + 16.0, right_wing_x + 12.0):
            rg = QLinearGradient(rx, vis_h - 1.5, rx + wing_w - 28.0, vis_h - 1.5)
            rg.setColorAt(0.0, QColor(rim_tint.red(), rim_tint.green(), rim_tint.blue(), 0))
            rg.setColorAt(0.5, rim_tint)
            rg.setColorAt(1.0, QColor(rim_tint.red(), rim_tint.green(), rim_tint.blue(), 0))
            p.fillRect(QRectF(rx, vis_h - 1.4, wing_w - 28.0, 1.4), rg)

        p.restore()

        rim_alpha = int((86 if self._hovered else 54) * alpha_mul)
        p.setPen(QPen(QColor(255, 255, 255, rim_alpha), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)


# ---- Sliding Gradient Pill Guide for Tabs (Chat | Debug | Config) --------
class TabPillBar(QWidget):
    tab_selected = Signal(int)

    # Distinct gradient color pairs (left -> right) + subtle rim per tab
    _TAB_STYLES = [
        (QColor(92, 34, 44, 185), QColor(42, 22, 30, 175), QColor(255, 130, 138, 120)),   # Chat: crimson-obsidian
        (QColor(28, 66, 86, 185), QColor(18, 36, 52, 175), QColor(112, 200, 240, 120)),   # Debug: cyan-slate
        (QColor(74, 40, 68, 185), QColor(36, 22, 36, 175), QColor(216, 148, 224, 120)),   # Config: plum-rose
    ]

    def __init__(self, labels: list[str], parent=None) -> None:
        super().__init__(parent)
        self._labels = labels
        self._active = 0
        self._hovered = -1
        self._pos = 0.0        # spring-interpolated tab index
        self._vel = 0.0
        self._color_t = 0.0
        self._last_t = time.monotonic()
        self.setFixedHeight(32)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        self._timer = QTimer(self)
        self._timer.setInterval(ANIM_MS)
        self._timer.timeout.connect(self._tick)

    @property
    def active(self) -> int:
        return self._active

    def set_active(self, idx: int, emit: bool = False) -> None:
        idx = max(0, min(len(self._labels) - 1, idx))
        changed = idx != self._active
        self._active = idx
        self._last_t = time.monotonic()
        if not self._timer.isActive():
            self._timer.start()
        self.update()
        if emit and changed:
            self.tab_selected.emit(idx)

    def _tick(self) -> None:
        now = time.monotonic()
        dt = min(0.05, max(0.001, now - self._last_t))
        self._last_t = now

        acc = TAB_STIFFNESS * (self._active - self._pos) - TAB_DAMPING * self._vel
        self._vel += acc * dt
        self._pos += self._vel * dt

        if abs(self._active - self._pos) < 0.003 and abs(self._vel) < 0.01:
            self._pos = float(self._active)
            self._vel = 0.0
            self._timer.stop()
        self.update()

    def _index_at(self, x: float) -> int:
        n = len(self._labels)
        if n <= 0 or self.width() <= 0:
            return 0
        seg = (self.width() - 6.0) / n
        return max(0, min(n - 1, int((x - 3.0) / seg)))

    def mouseMoveEvent(self, event) -> None:
        idx = self._index_at(event.position().x())
        if idx != self._hovered:
            self._hovered = idx
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = -1
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.set_active(self._index_at(event.position().x()), emit=True)
            event.accept()
            return
        super().mousePressEvent(event)

    def _current_palette(self) -> tuple[QColor, QColor, QColor]:
        pos = max(0.0, min(len(self._TAB_STYLES) - 1.0, self._pos))
        i0 = int(math.floor(pos))
        i1 = min(len(self._TAB_STYLES) - 1, i0 + 1)
        frac = pos - i0
        a0, b0, r0 = self._TAB_STYLES[i0]
        a1, b1, r1 = self._TAB_STYLES[i1]
        return _lerp_color(a0, a1, frac), _lerp_color(b0, b1, frac), _lerp_color(r0, r1, frac)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        w, h = float(self.width()), float(self.height())
        track = QRectF(0.5, 0.5, w - 1.0, h - 1.0)
        p.setPen(QPen(QColor(255, 255, 255, 28), 1.0))
        p.setBrush(QColor(255, 255, 255, 14))
        p.drawRoundedRect(track, h * 0.5, h * 0.5)

        n = len(self._labels)
        pad = 3.0
        seg_w = (w - pad * 2.0) / n
        pill_x = pad + self._pos * seg_w
        pill = QRectF(pill_x, pad, seg_w, h - pad * 2.0)

        c0, c1, rim = self._current_palette()
        grad = QLinearGradient(pill.left(), pill.top(), pill.right(), pill.bottom())
        grad.setColorAt(0.0, c0)
        grad.setColorAt(1.0, c1)
        p.setPen(QPen(rim, 1.0))
        p.setBrush(grad)
        p.drawRoundedRect(pill, (h - pad * 2.0) * 0.5, (h - pad * 2.0) * 0.5)

        # Crisp labels
        for i, label in enumerate(self._labels):
            rect = QRectF(pad + i * seg_w, 0.0, seg_w, h)
            is_act = (i == self._active)
            is_hov = (i == self._hovered and not is_act)
            p.setFont(_ui_font(12, QFont.Weight.DemiBold if is_act else QFont.Weight.Medium))
            if is_act:
                p.setPen(QColor(250, 250, 252))
            elif is_hov:
                p.setPen(QColor(225, 225, 232))
            else:
                p.setPen(QColor(172, 172, 182))
            p.drawText(rect, int(Qt.AlignmentFlag.AlignCenter), label)


# ---- Passive Bottom Grab Handle (rubber-band drag, NOT a button) ---------
class _GrabHandle(QWidget):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setFixedHeight(16)
        self.setCursor(Qt.CursorShape.OpenHandCursor)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        bar_w, bar_h = 54.0, 4.0
        x = (self.width() - bar_w) * 0.5
        y = (self.height() - bar_h) * 0.5
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 86))
        p.drawRoundedRect(QRectF(x, y, bar_w, bar_h), 2.0, 2.0)


# ---- Composer Input (image paste + /cmd Google Sans Code + history) ------
class _ComposerEdit(QLineEdit):
    image_pasted = Signal(QImage)
    escape_pressed = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._history: list[str] = []
        self._hist_idx = 0
        self._is_cmd = False
        self.setProperty("cmd", "false")
        self._apply_style(False)
        self.textChanged.connect(self._sync_font)

    def _apply_style(self, is_cmd: bool) -> None:
        family = f'"{CODE_FONT}", "Cascadia Mono", "Consolas"' if is_cmd else f'"{UI_FONT}", "Segoe UI Variable", "Segoe UI"'
        size_px = 13 if is_cmd else 14
        # Explicit QSS wins over global theme.qss rule for #TextFeedInput!
        self.setStyleSheet(f"""
            QLineEdit#TextFeedInput {{
                background: transparent;
                color: #f4f4f6;
                border: none;
                padding: 2px 4px;
                font-family: {family};
                font-size: {size_px}px;
                selection-background-color: rgba(255, 97, 97, 115);
                selection-color: #ffffff;
            }}
        """)
        self.setFont(_code_font(13) if is_cmd else _ui_font(14))

    def _sync_font(self, text: str) -> None:
        want_cmd = text.startswith("/")
        if want_cmd != self._is_cmd:
            self._is_cmd = want_cmd
            self.setProperty("cmd", "true" if want_cmd else "false")
            self._apply_style(want_cmd)

    def record(self, text: str) -> None:
        text = text.strip()
        if text and (not self._history or self._history[-1] != text):
            self._history.append(text)
            if len(self._history) > 50:
                self._history.pop(0)
        self._hist_idx = len(self._history)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.escape_pressed.emit()
            event.accept()
            return
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier and event.key() == Qt.Key.Key_V:
            cb = QGuiApplication.clipboard()
            if cb is not None:
                mime = cb.mimeData()
                if mime is not None and mime.hasImage():
                    img = cb.image()
                    if not img.isNull():
                        self.image_pasted.emit(img)
                        event.accept()
                        return
        if event.key() == Qt.Key.Key_Up and self._history:
            self._hist_idx = max(0, self._hist_idx - 1)
            self.setText(self._history[self._hist_idx])
            self.setCursorPosition(len(self.text()))
            event.accept()
            return
        if event.key() == Qt.Key.Key_Down and self._history:
            self._hist_idx = min(len(self._history), self._hist_idx + 1)
            self.setText("" if self._hist_idx >= len(self._history) else self._history[self._hist_idx])
            self.setCursorPosition(len(self.text()))
            event.accept()
            return
        super().keyPressEvent(event)


# ---- Liquid-Metal Glass Pill Button (matches Brilliant Hands / Voice) ----
class _GlowPillButton(QPushButton):
    """Lightweight custom-painted pill mirroring the Brilliant metal + subtle particle look."""

    def __init__(self, label: str, kind: str = "hands", width: int = 84, parent=None) -> None:
        super().__init__(label, parent)
        self._kind = kind              # "hands" (dark chrome + red rim) or "voice" (cyan-silver chrome)
        self._hovered = False
        self._on_blend = 0.0
        self._phase = 0.0
        self._last_t = time.monotonic()
        self.setCheckable(True)
        self.setFixedSize(width, 32)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        # Tiny pool of light drifting specks (same whisper-light feel as the Pull-Lip snow)
        rng = random.Random(101 if kind == "hands" else 202)
        self._specks = [
            [rng.uniform(8.0, width - 8.0), rng.uniform(5.0, 27.0),
             rng.uniform(0.8, 1.8), rng.uniform(4.0, 10.0), rng.uniform(0.35, 0.85)]
            for _ in range(9)
        ]

        self._timer = QTimer(self)
        self._timer.setInterval(33)    # gentle ~30 Hz drift only while active
        self._timer.timeout.connect(self._tick)
        self.toggled.connect(self._on_toggled)

    def _on_toggled(self, on: bool) -> None:
        self._last_t = time.monotonic()
        if not self._timer.isActive():
            self._timer.start()
        self.update()

    def enterEvent(self, event) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def _tick(self) -> None:
        if not self.isVisible():
            self._timer.stop()
            return
        now = time.monotonic()
        dt = min(0.06, max(0.001, now - self._last_t))
        self._last_t = now
        self._phase += dt
        target = 1.0 if self.isChecked() else 0.0
        if target > self._on_blend:
            self._on_blend = min(1.0, self._on_blend + dt * 4.2)
        elif target < self._on_blend:
            self._on_blend = max(0.0, self._on_blend - dt * 4.5)
        if not self.isChecked() and self._on_blend <= 0.001:
            self._on_blend = 0.0
            self._timer.stop()
            self.update()
            return
        w = float(self.width())
        for s in self._specks:
            s[1] -= s[3] * dt * 0.45
            s[0] += math.sin(self._phase * 1.3 + s[4] * 9.0) * 3.5 * dt
            if s[1] < 3.0:
                s[1] = 28.0
                s[0] = max(8.0, min(w - 8.0, s[0]))
            if s[0] < 6.0:
                s[0] = w - 6.0
            elif s[0] > w - 6.0:
                s[0] = 6.0
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        w, h = float(self.width()), float(self.height())
        rect = QRectF(0.75, 0.75, w - 1.5, h - 1.5)
        r = rect.height() * 0.5
        path = QPainterPath()
        path.addRoundedRect(rect, r, r)

        on = self.isChecked() or self._on_blend > 0.01
        hov = self._hovered

        if not on:
            p.setPen(QPen(QColor(255, 255, 255, 52 if hov else 32), 1.0))
            p.setBrush(QColor(255, 255, 255, 30 if hov else 16))
            p.drawPath(path)
            p.setFont(_ui_font(12, QFont.Weight.Medium))
            p.setPen(QColor(250, 250, 252) if hov else QColor(212, 212, 220))
            p.drawText(rect, int(Qt.AlignmentFlag.AlignCenter), self.text())
            return

        ab = 1.0 - (1.0 - self._on_blend) ** 3
        p.save()
        p.setClipPath(path)
        p.fillPath(path, QColor(255, 255, 255, 30 if hov else 16))
        p.setOpacity(ab)

        if self._kind == "hands":
            # Dark liquid-metal base (matching Brilliant: #000000 + #F4F7FF sheen + subtle R/B shift)
            base = QLinearGradient(0, 0, w, h)
            base.setColorAt(0.0, QColor(20, 14, 18, 225))
            base.setColorAt(0.45, QColor(8, 8, 12, 232))
            base.setColorAt(1.0, QColor(26, 12, 16, 225))
            p.fillPath(path, base)

            # Angled brushed-chrome liquid bands (subtle shiftRed / shiftBlue edges)
            sheen = QLinearGradient(0, 0, w * 0.85, h)
            sh = 0.08 * math.sin(self._phase * 0.8)
            sheen.setColorAt(max(0.0, 0.14 + sh), QColor(255, 97, 97, 0))
            sheen.setColorAt(max(0.0, 0.34 + sh), QColor(255, 118, 122, 42))
            sheen.setColorAt(max(0.0, 0.48 + sh), QColor(244, 247, 255, 62))
            sheen.setColorAt(max(0.0, 0.62 + sh), QColor(122, 168, 255, 32))
            sheen.setColorAt(min(1.0, 0.82 + sh), QColor(244, 247, 255, 0))
            p.fillPath(path, sheen)

            # Soft glowing micro-particles drifting gently inside (winter-snow lightness)
            p.setPen(Qt.PenStyle.NoPen)
            for sx, sy, sz, _sp, a in self._specks:
                g = QRadialGradient(sx, sy, sz * 2.4)
                g.setColorAt(0.0, QColor(255, 185, 188, int(125 * a)))
                g.setColorAt(1.0, QColor(255, 110, 115, 0))
                p.setBrush(g)
                p.drawEllipse(QPointF(sx, sy), sz * 2.4, sz * 2.4)
                p.setBrush(QColor(255, 240, 242, int(215 * a)))
                p.drawEllipse(QPointF(sx, sy), sz * 0.55, sz * 0.55)

            rim_col = QColor(255, 108, 110, 185 if hov else 148)
            txt_col = QColor(255, 218, 218)
        else:
            # Liquid cyan-silver metal (matching Brilliant Toggle Voice: #0FADFF + #F4F7FF)
            base = QLinearGradient(0, 0, w, h)
            base.setColorAt(0.0, QColor(15, 152, 232, 178))
            base.setColorAt(0.55, QColor(28, 118, 182, 168))
            base.setColorAt(1.0, QColor(190, 228, 255, 172))
            p.fillPath(path, base)

            sheen = QLinearGradient(0, 0, w * 0.9, h)
            sh = 0.08 * math.sin(self._phase * 0.9)
            sheen.setColorAt(max(0.0, 0.16 + sh), QColor(244, 247, 255, 0))
            sheen.setColorAt(max(0.0, 0.44 + sh), QColor(244, 247, 255, 92))
            sheen.setColorAt(min(1.0, 0.72 + sh), QColor(244, 247, 255, 0))
            p.fillPath(path, sheen)

            p.setPen(Qt.PenStyle.NoPen)
            for sx, sy, sz, _sp, a in self._specks:
                g = QRadialGradient(sx, sy, sz * 2.2)
                g.setColorAt(0.0, QColor(232, 248, 255, int(130 * a)))
                g.setColorAt(1.0, QColor(160, 224, 255, 0))
                p.setBrush(g)
                p.drawEllipse(QPointF(sx, sy), sz * 2.2, sz * 2.2)
                p.setBrush(QColor(255, 255, 255, int(225 * a)))
                p.drawEllipse(QPointF(sx, sy), sz * 0.55, sz * 0.55)

            rim_col = QColor(210, 242, 255, 185 if hov else 140)
            txt_col = QColor(252, 253, 255)

        p.restore()

        rim_col.setAlpha(int(32 + (rim_col.alpha() - 32) * ab))
        p.setPen(QPen(rim_col, 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)

        p.setFont(_ui_font(12, QFont.Weight.DemiBold if ab > 0.45 else QFont.Weight.Medium))
        p.setPen(QColor(
            int(212 + (txt_col.red() - 212) * ab),
            int(212 + (txt_col.green() - 212) * ab),
            int(220 + (txt_col.blue() - 220) * ab),
        ))
        p.drawText(rect, int(Qt.AlignmentFlag.AlignCenter), self.text())


# ---- Dock v2 Controls: Hold-to-Arm Hands, Menu Pill, App Blobs -----------
HOLD_ARM_SECONDS = 0.75


class _HoldHandsButton(QPushButton):
    """Idle glass pill: hold 0.75s with crimson/chrome sweep to arm, 1-click off when armed."""

    armed_changed = Signal(bool)

    def __init__(self, width: int = 92, parent=None) -> None:
        super().__init__("Hands", parent)
        self._armed = False
        self._arm_blend = 0.0
        self._hovered = False
        self._holding = False
        self._hold_start = 0.0
        self._sweep = 0.0          # 0..1 crimson/chrome fill sweep
        self._phase = 0.0
        self._last_t = time.monotonic()
        self.setFixedSize(width, 32)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Hold to arm Hands · 1 click to disarm")

        rng = random.Random(101)
        self._specks = [
            [rng.uniform(8.0, width - 8.0), rng.uniform(5.0, 27.0),
             rng.uniform(0.8, 1.8), rng.uniform(4.0, 10.0), rng.uniform(0.35, 0.85)]
            for _ in range(9)
        ]

        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)

    def is_armed(self) -> bool:
        return self._armed

    def set_armed(self, on: bool) -> None:
        on = bool(on)
        if on == self._armed and not self._holding and self._sweep == (1.0 if on else 0.0):
            return
        self._armed = on
        self._holding = False
        self._sweep = 0.0
        self.setText("Hands")
        self._last_t = time.monotonic()
        if not self._timer.isActive():
            self._timer.start()
        self.update()

    def enterEvent(self, event) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            if self._armed:
                # 1-click off immediately (smoothly fades out liquid-metal blend)
                self._armed = False
                self._holding = False
                self._sweep = 0.0
                self._last_t = time.monotonic()
                if not self._timer.isActive():
                    self._timer.start()
                self.update()
                self.armed_changed.emit(False)
            else:
                self._holding = True
                self._hold_start = time.monotonic()
                self._last_t = self._hold_start
                if not self._timer.isActive():
                    self._timer.start()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._holding:
            self._holding = False
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def _tick(self) -> None:
        now = time.monotonic()
        dt = min(0.06, max(0.001, now - self._last_t))
        self._last_t = now
        self._phase += dt

        if self._holding and not self._armed:
            self._sweep = min(1.0, (now - self._hold_start) / HOLD_ARM_SECONDS)
            if self._sweep >= 1.0:
                self._holding = False
                self._armed = True
                self._sweep = 0.0
                self._arm_blend = 0.0
                self.setText("Hands")
                self.update()
                self.armed_changed.emit(True)
                return
        elif not self._armed:
            self._sweep = max(0.0, self._sweep - dt * 3.8)
            self._arm_blend = max(0.0, self._arm_blend - dt * 4.5)
            if self._sweep <= 0.001 and self._arm_blend <= 0.001:
                self._sweep = 0.0
                self._arm_blend = 0.0
                self._timer.stop()
        else:
            if not self.isVisible():
                self._timer.stop()
                return
            self._arm_blend = min(1.0, self._arm_blend + dt * 4.2)
            w = float(self.width())
            for s in self._specks:
                s[1] -= s[3] * dt * 0.45
                s[0] += math.sin(self._phase * 1.3 + s[4] * 9.0) * 3.5 * dt
                if s[1] < 3.0:
                    s[1] = 28.0
                    s[0] = max(8.0, min(w - 8.0, s[0]))
                if s[0] < 6.0:
                    s[0] = w - 6.0
                elif s[0] > w - 6.0:
                    s[0] = 6.0
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        w, h = float(self.width()), float(self.height())
        rect = QRectF(0.75, 0.75, w - 1.5, h - 1.5)
        r = rect.height() * 0.5
        path = QPainterPath()
        path.addRoundedRect(rect, r, r)

        hov = self._hovered

        if self._armed or self._arm_blend > 0.01:
            ab = 1.0 - (1.0 - self._arm_blend) ** 3
            p.save()
            p.setClipPath(path)
            p.fillPath(path, QColor(255, 255, 255, 30 if hov else 17))
            p.setOpacity(ab)
            base = QLinearGradient(0, 0, w, h)
            base.setColorAt(0.0, QColor(20, 14, 18, 225))
            base.setColorAt(0.45, QColor(8, 8, 12, 232))
            base.setColorAt(1.0, QColor(26, 12, 16, 225))
            p.fillPath(path, base)

            sheen = QLinearGradient(0, 0, w * 0.85, h)
            sh = 0.08 * math.sin(self._phase * 0.8)
            sheen.setColorAt(max(0.0, 0.14 + sh), QColor(255, 97, 97, 0))
            sheen.setColorAt(max(0.0, 0.34 + sh), QColor(255, 118, 122, 42))
            sheen.setColorAt(max(0.0, 0.48 + sh), QColor(244, 247, 255, 62))
            sheen.setColorAt(max(0.0, 0.62 + sh), QColor(122, 168, 255, 32))
            sheen.setColorAt(min(1.0, 0.82 + sh), QColor(244, 247, 255, 0))
            p.fillPath(path, sheen)

            p.setPen(Qt.PenStyle.NoPen)
            for sx, sy, sz, _sp, a in self._specks:
                g = QRadialGradient(sx, sy, sz * 2.4)
                g.setColorAt(0.0, QColor(255, 185, 188, int(125 * a)))
                g.setColorAt(1.0, QColor(255, 110, 115, 0))
                p.setBrush(g)
                p.drawEllipse(QPointF(sx, sy), sz * 2.4, sz * 2.4)
                p.setBrush(QColor(255, 240, 242, int(215 * a)))
                p.drawEllipse(QPointF(sx, sy), sz * 0.55, sz * 0.55)
            p.restore()

            rim_a = int(40 + (155 - 40) * ab)
            p.setPen(QPen(QColor(255, 108, 110, rim_a if not hov else min(210, rim_a + 35)), 1.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)
            p.setFont(_ui_font(12, QFont.Weight.DemiBold if ab > 0.45 else QFont.Weight.Medium))
            p.setPen(QColor(
                int(226 + (255 - 226) * ab),
                int(226 + (218 - 226) * ab),
                int(232 + (218 - 232) * ab),
            ))
            p.drawText(rect, int(Qt.AlignmentFlag.AlignCenter), "Hands")
            return

        # Idle smoked-glass pill + optional crimson/chrome hold sweep
        p.save()
        p.setClipPath(path)
        p.fillPath(path, QColor(255, 255, 255, 30 if hov else 17))
        if self._sweep > 0.0:
            sx = w * self._sweep
            sw_grad = QLinearGradient(0, 0, sx, 0)
            sw_grad.setColorAt(0.0, QColor(255, 97, 97, 78))
            sw_grad.setColorAt(0.75, QColor(255, 97, 97, 110))
            sw_grad.setColorAt(1.0, QColor(244, 247, 255, 165))
            p.fillRect(QRectF(0.0, 0.0, sx, h), sw_grad)
            p.fillRect(QRectF(0.0, 0.0, sx, h * 0.45), QColor(255, 255, 255, 26))
            # Chrome leading edge
            p.fillRect(QRectF(max(0.0, sx - 2.0), 0.0, 2.0, h), QColor(244, 247, 255, 235))
        p.restore()

        rim_col = QColor(255, 116, 116, 165) if self._sweep > 0.0 else QColor(255, 255, 255, 62 if hov else 40)
        p.setPen(QPen(rim_col, 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)

        p.setFont(_ui_font(12, QFont.Weight.Medium))
        p.setPen(QColor(255, 255, 255) if (hov or self._sweep > 0.0) else QColor(226, 226, 232))
        p.drawText(rect, int(Qt.AlignmentFlag.AlignCenter), self.text())


class _MenuPillButton(QPushButton):
    """[● ● ● Menu] smoked-glass pill opening the full-cover Chat/Debug/Config tabs."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._hovered = False
        self.setFixedSize(92, 32)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Open Chat, Debug & Config")

    def enterEvent(self, event) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        rect = QRectF(0.75, 0.75, self.width() - 1.5, self.height() - 1.5)
        r = rect.height() * 0.5
        p.setBrush(QColor(255, 255, 255, 34 if self._hovered else 18))
        p.setPen(QPen(QColor(255, 255, 255, 72 if self._hovered else 38), 1.0))
        p.drawRoundedRect(rect, r, r)

        cy = self.height() * 0.5
        dot_colors = (QColor("#FF6161"), QColor("#5EC8F5"), QColor("#D894E0"))
        p.setPen(Qt.PenStyle.NoPen)
        for i, col in enumerate(dot_colors):
            p.setBrush(col)
            p.drawEllipse(QPointF(17.0 + i * 8.5, cy), 2.7, 2.7)

        p.setFont(_ui_font(12, QFont.Weight.Medium))
        p.setPen(QColor(252, 252, 254) if self._hovered else QColor(232, 232, 238))
        p.drawText(QRectF(42.0, 0.0, self.width() - 50.0, self.height()),
                   int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), "Menu")


class _AppBlobButton(QPushButton):
    """Minimal tinted smoked-glass launcher blob for Q's Dock v2 (drag-lift + click pulse ripple)."""

    def __init__(self, key: str, label: str, accent: str, parent=None) -> None:
        super().__init__(parent)
        self._key = key
        self._label = label
        self._accent = QColor(accent)
        self._hovered = False
        self._lifted = False
        self._pulse_t = 1.0   # 0..1 expanding luminous click ripple
        self._pulse_last = time.monotonic()
        self.setFixedSize(148, 88)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._pulse_timer = QTimer(self)
        self._pulse_timer.setInterval(16)
        self._pulse_timer.timeout.connect(self._tick_pulse)

    def trigger_pulse(self) -> None:
        self._pulse_t = 0.0
        self._pulse_last = time.monotonic()
        if not self._pulse_timer.isActive():
            self._pulse_timer.start()
        self.update()

    def _tick_pulse(self) -> None:
        now = time.monotonic()
        dt = min(0.05, max(0.001, now - self._pulse_last))
        self._pulse_last = now
        self._pulse_t = min(1.0, self._pulse_t + dt * 2.6)
        if self._pulse_t >= 1.0:
            self._pulse_timer.stop()
        self.update()

    @property
    def app_key(self) -> str:
        return self._key

    def set_lifted(self, lifted: bool) -> None:
        if self._lifted != lifted:
            self._lifted = lifted
            self.setCursor(Qt.CursorShape.ClosedHandCursor if lifted else Qt.CursorShape.PointingHandCursor)
            self.update()

    def enterEvent(self, event) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def _draw_icon(self, p: QPainter, cx: float, cy: float, col: QColor) -> None:
        pen = QPen(col, 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        if self._key == "spotify":
            p.drawEllipse(QPointF(cx, cy), 9.5, 9.5)
            for dy, hw in ((-2.8, 5.2), (0.3, 4.4), (3.4, 3.4)):
                wave = QPainterPath()
                wave.moveTo(cx - hw, cy + dy)
                wave.quadTo(cx, cy + dy - 2.0, cx + hw, cy + dy)
                p.drawPath(wave)
        elif self._key == "gmail":
            r = QRectF(cx - 10.0, cy - 7.0, 20.0, 14.0)
            p.drawRoundedRect(r, 3.0, 3.0)
            p.drawLine(QPointF(cx - 9.0, cy - 5.5), QPointF(cx, cy + 1.5))
            p.drawLine(QPointF(cx + 9.0, cy - 5.5), QPointF(cx, cy + 1.5))
        elif self._key == "gcal":
            r = QRectF(cx - 9.0, cy - 7.5, 18.0, 16.5)
            p.drawRoundedRect(r, 3.0, 3.0)
            p.drawLine(QPointF(cx - 8.5, cy - 2.0), QPointF(cx + 8.5, cy - 2.0))
            p.drawLine(QPointF(cx - 4.5, cy - 10.0), QPointF(cx - 4.5, cy - 6.0))
            p.drawLine(QPointF(cx + 4.5, cy - 10.0), QPointF(cx + 4.5, cy - 6.0))
        elif self._key == "cta":
            r = QRectF(cx - 7.5, cy - 7.5, 15.0, 17.5)
            p.drawRoundedRect(r, 2.5, 2.5)
            p.drawRoundedRect(QRectF(cx - 4.0, cy - 10.0, 8.0, 4.5), 1.5, 1.5)
            p.drawLine(QPointF(cx - 3.5, cy + 0.5), QPointF(cx + 3.5, cy + 0.5))
            p.drawLine(QPointF(cx - 3.5, cy + 4.5), QPointF(cx + 2.0, cy + 4.5))
        elif self._key == "keys":
            p.drawEllipse(QPointF(cx - 4.2, cy), 4.8, 4.8)
            p.drawLine(QPointF(cx + 0.8, cy), QPointF(cx + 9.5, cy))
            p.drawLine(QPointF(cx + 6.0, cy), QPointF(cx + 6.0, cy + 3.5))
            p.drawLine(QPointF(cx + 9.0, cy), QPointF(cx + 9.0, cy + 2.8))
        elif self._key == "notes":
            # Crisp folded-corner note sheet with two subtle lines
            sheet = QPainterPath()
            sheet.moveTo(cx - 7.5, cy - 9.0)
            sheet.lineTo(cx + 3.2, cy - 9.0)
            sheet.lineTo(cx + 7.5, cy - 4.7)
            sheet.lineTo(cx + 7.5, cy + 9.0)
            sheet.lineTo(cx - 7.5, cy + 9.0)
            sheet.closeSubpath()
            p.drawPath(sheet)
            p.drawLine(QPointF(cx + 3.2, cy - 9.0), QPointF(cx + 3.2, cy - 4.7))
            p.drawLine(QPointF(cx + 3.2, cy - 4.7), QPointF(cx + 7.5, cy - 4.7))
            p.drawLine(QPointF(cx - 4.2, cy - 0.5), QPointF(cx + 4.2, cy - 0.5))
            p.drawLine(QPointF(cx - 4.2, cy + 3.8), QPointF(cx + 2.0, cy + 3.8))

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        w, h = float(self.width()), float(self.height())
        if self._lifted:
            # Elevated drop shadow + brighter border while drag-reordering
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, 115))
            p.drawRoundedRect(QRectF(3.0, 6.0, w - 6.0, h - 6.0), 18.0, 18.0)
            rect = QRectF(1.0, 1.0, w - 2.0, h - 4.0)
        else:
            rect = QRectF(0.75, 0.75, w - 1.5, h - 1.5)

        grad = QLinearGradient(0, 0, w, h)
        tint_a = 68 if self._lifted else (48 if self._hovered else 28)
        grad.setColorAt(0.0, QColor(self._accent.red(), self._accent.green(), self._accent.blue(), tint_a))
        grad.setColorAt(1.0, QColor(14, 16, 22, 206 if self._lifted else (172 if self._hovered else 148)))
        p.setBrush(grad)
        border_a = 225 if self._lifted else (140 if self._hovered else 82)
        p.setPen(QPen(QColor(self._accent.red(), self._accent.green(), self._accent.blue(), border_a),
                      1.6 if self._lifted else 1.0))
        p.drawRoundedRect(rect, 18.0, 18.0)

        self._draw_icon(p, w * 0.5, 31.0 if not self._lifted else 29.0, self._accent)

        p.setFont(_ui_font(12, QFont.Weight.DemiBold))
        p.setPen(QColor(255, 255, 255) if self._lifted else QColor(248, 249, 252))
        p.drawText(QRectF(0.0, 50.0 if not self._lifted else 48.0, w, 24.0),
                   int(Qt.AlignmentFlag.AlignCenter), self._label)

        # Expanding luminous click pulse ripple
        if self._pulse_t < 1.0:
            rp = 1.0 - (1.0 - self._pulse_t) ** 2.4
            clip = QPainterPath()
            clip.addRoundedRect(rect, 18.0, 18.0)
            p.save()
            p.setClipPath(clip)
            r_rad = 18.0 + rp * (w * 0.65)
            alpha = int((1.0 - self._pulse_t) * 145)
            p.setPen(QPen(QColor(self._accent.red(), self._accent.green(), self._accent.blue(), alpha), 2.4))
            p.setBrush(QColor(self._accent.red(), self._accent.green(), self._accent.blue(), int(alpha * 0.35)))
            p.drawEllipse(QPointF(w * 0.5, h * 0.5), r_rad, r_rad)
            p.restore()


class _DraggableAppGrid(QWidget):
    """3+2 centered app launcher with spring drag-lift reordering saved in data/dock_config.json."""

    app_clicked = Signal(str)

    DEFAULT_SPECS = [
        ("spotify", "Spotify", "#1ED760"),
        ("gmail", "Gmail", "#5EC8F5"),
        ("gcal", "GCal", "#FF6161"),
        ("cta", "CTA", "#F4F4F6"),
        ("notes", "Notes", "#C4B5FD"),
        ("keys", "Keys", "#F5B95E"),
    ]
    BTN_W = 148
    BTN_H = 88
    GAP_X = 14
    GAP_Y = 14

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setStyleSheet("background: transparent;")
        self.setMinimumHeight(self.BTN_H * 2 + self.GAP_Y + 12)

        spec_map = {k: (k, lbl, acc) for k, lbl, acc in self.DEFAULT_SPECS}
        cfg = load_dock_config()
        saved = cfg.get("app_order")
        order = [k for k in saved if k in spec_map] if isinstance(saved, list) else []
        for k, _, _ in self.DEFAULT_SPECS:
            if k not in order:
                order.append(k)
        self._order: list[str] = order

        self.buttons: dict[str, _AppBlobButton] = {}
        self._cur_pos: dict[str, QPointF] = {}
        self._drag_key: str = ""
        self._drag_active = False
        self._press_global = QPoint()
        self._press_origin = QPointF()
        self._last_t = time.monotonic()

        for k in self._order:
            key, lbl, acc = spec_map[k]
            btn = _AppBlobButton(key, lbl, acc, parent=self)
            btn.installEventFilter(self)
            self.buttons[key] = btn
            self._cur_pos[key] = QPointF(0.0, 0.0)

        self._anim = QTimer(self)
        self._anim.setInterval(16)
        self._anim.timeout.connect(self._tick)

    def _slot_pos(self, idx: int) -> QPointF:
        w = max(self.width(), self.BTN_W * 3 + self.GAP_X * 2)
        top_y = max(4.0, (self.height() - (self.BTN_H * 2 + self.GAP_Y)) * 0.5)
        if idx < 3:
            row_n = min(3, len(self._order))
            row_w = self.BTN_W * row_n + self.GAP_X * max(0, row_n - 1)
            x0 = (w - row_w) * 0.5
            return QPointF(x0 + idx * (self.BTN_W + self.GAP_X), top_y)
        row_n = max(1, len(self._order) - 3)
        row_w = self.BTN_W * row_n + self.GAP_X * max(0, row_n - 1)
        x0 = (w - row_w) * 0.5
        return QPointF(x0 + (idx - 3) * (self.BTN_W + self.GAP_X), top_y + self.BTN_H + self.GAP_Y)

    def _snap_all(self) -> None:
        for i, key in enumerate(self._order):
            pos = self._slot_pos(i)
            self._cur_pos[key] = pos
            self.buttons[key].move(int(round(pos.x())), int(round(pos.y())))

    def resizeEvent(self, event) -> None:
        if not self._drag_active:
            self._snap_all()
        super().resizeEvent(event)

    def eventFilter(self, obj, event) -> bool:
        if isinstance(obj, _AppBlobButton):
            et = event.type()
            if et == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                self._drag_key = obj.app_key
                self._drag_active = False
                self._press_global = event.globalPosition().toPoint()
                self._press_origin = QPointF(obj.pos())
                return True
            if et == QEvent.Type.MouseMove and self._drag_key == obj.app_key and (event.buttons() & Qt.MouseButton.LeftButton):
                delta = event.globalPosition().toPoint() - self._press_global
                if not self._drag_active and (abs(delta.x()) + abs(delta.y())) > 9:
                    self._drag_active = True
                    obj.set_lifted(True)
                    obj.raise_()
                    self._start_anim()
                if self._drag_active:
                    nx = self._press_origin.x() + delta.x()
                    ny = self._press_origin.y() + delta.y()
                    nx = max(0.0, min(float(max(0, self.width() - self.BTN_W)), nx))
                    ny = max(0.0, min(float(max(0, self.height() - self.BTN_H)), ny))
                    self._cur_pos[self._drag_key] = QPointF(nx, ny)
                    obj.move(int(round(nx)), int(round(ny)))
                    center = QPointF(nx + self.BTN_W * 0.5, ny + self.BTN_H * 0.5)
                    # Find nearest slot center and reorder smoothly
                    best_i = self._order.index(self._drag_key)
                    best_d = 1e9
                    for i in range(len(self._order)):
                        sp = self._slot_pos(i)
                        sc = QPointF(sp.x() + self.BTN_W * 0.5, sp.y() + self.BTN_H * 0.5)
                        d = (center.x() - sc.x()) ** 2 + (center.y() - sc.y()) ** 2
                        if d < best_d:
                            best_d = d
                            best_i = i
                    cur_i = self._order.index(self._drag_key)
                    if best_i != cur_i:
                        self._order.pop(cur_i)
                        self._order.insert(best_i, self._drag_key)
                        self._start_anim()
                    return True
            if et == QEvent.Type.MouseButtonRelease and self._drag_key == obj.app_key:
                was_drag = self._drag_active
                key = self._drag_key
                self._drag_key = ""
                self._drag_active = False
                obj.set_lifted(False)
                if was_drag:
                    save_dock_config({"app_order": list(self._order)})
                    self._start_anim()
                else:
                    obj.trigger_pulse()
                    QTimer.singleShot(85, lambda k=key: self.app_clicked.emit(k))
                return True
        return super().eventFilter(obj, event)

    def _start_anim(self) -> None:
        self._last_t = time.monotonic()
        if not self._anim.isActive():
            self._anim.start()

    def _tick(self) -> None:
        now = time.monotonic()
        dt = min(0.05, max(0.001, now - self._last_t))
        self._last_t = now
        rate = min(1.0, dt * 15.0)
        moving = self._drag_active
        jiggle_t = now
        for i, key in enumerate(self._order):
            if self._drag_active and key == self._drag_key:
                continue
            target = self._slot_pos(i)
            cur = self._cur_pos[key]
            nx = cur.x() + (target.x() - cur.x()) * rate
            ny = cur.y() + (target.y() - cur.y()) * rate
            if abs(target.x() - nx) > 0.4 or abs(target.y() - ny) > 0.4:
                moving = True
            else:
                nx, ny = target.x(), target.y()
            self._cur_pos[key] = QPointF(nx, ny)
            # Subtle iOS-style jiggle on sibling blobs while dragging one
            jx = math.sin(jiggle_t * 22.0 + i * 1.7) * 2.2 if self._drag_active else 0.0
            jy = math.cos(jiggle_t * 19.0 + i * 2.3) * 1.3 if self._drag_active else 0.0
            self.buttons[key].move(int(round(nx + jx)), int(round(ny + jy)))
        if not moving:
            self._anim.stop()

import re

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07")


class _PowerShellTerminal(QPlainTextEdit):
    """Inline PowerShell widget: direct typing, busy input lock, \\r spinner overwrite, history, Ctrl+C."""

    command_entered = Signal(str)
    interrupt_requested = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._prompt_pos = 0
        self._busy = True
        self._history: list[str] = []
        self._hist_idx = 0
        self.setFont(_code_font(11))
        self.setStyleSheet("""
            QPlainTextEdit {
                background-color: rgba(6, 9, 14, 198);
                color: #e4eef6;
                border: 1px solid rgba(94, 200, 245, 72);
                border-radius: 12px;
                padding: 8px 10px;
                selection-background-color: rgba(94, 200, 245, 110);
            }
            QScrollBar:vertical { background: transparent; width: 6px; }
            QScrollBar::handle:vertical { background: rgba(94,200,245,80); border-radius: 3px; }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }
        """)

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.setReadOnly(busy)

    def append_output(self, text: str) -> None:
        """Write output cleanly: strips ANSI codes and handles \\r in-place overwrites (spinners)."""
        clean = _ANSI_RE.sub("", text).replace("\r\n", "\n")
        cur = self.textCursor()
        cur.movePosition(cur.MoveOperation.End)

        parts = clean.split("\r")
        for idx, part in enumerate(parts):
            if idx > 0:
                # Overwrite the current line from its start (keeps spinners on a fixed axis)
                cur.movePosition(cur.MoveOperation.StartOfBlock, cur.MoveMode.KeepAnchor)
                cur.removeSelectedText()
            if part:
                cur.insertText(part)

        self.setTextCursor(cur)
        self._prompt_pos = cur.position()
        sb = self.verticalScrollBar()
        sb.setValue(sb.maximum())

    def show_prompt(self, cwd: str) -> None:
        self.append_output(f"PS {cwd}> ")
        self.set_busy(False)

    def _current_cmd(self) -> str:
        return self.toPlainText()[self._prompt_pos:]

    def _replace_cmd(self, text: str) -> None:
        cur = self.textCursor()
        cur.setPosition(self._prompt_pos)
        cur.movePosition(cur.MoveOperation.End, cur.MoveMode.KeepAnchor)
        cur.insertText(text)
        self.setTextCursor(cur)

    def keyPressEvent(self, event) -> None:
        # Ctrl+C interrupts a running command (or copies if text is selected while idle)
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier and event.key() == Qt.Key.Key_C:
            if self._busy:
                self.interrupt_requested.emit()
                event.accept()
                return
            if not self.textCursor().hasSelection():
                self.append_output("^C\n")
                self.interrupt_requested.emit()
                event.accept()
                return

        if self._busy:
            event.accept()
            return

        cur = self.textCursor()
        if cur.position() < self._prompt_pos:
            cur.movePosition(cur.MoveOperation.End)
            self.setTextCursor(cur)

        key = event.key()
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            cmd = self._current_cmd().strip()
            cur.movePosition(cur.MoveOperation.End)
            cur.insertText("\n")
            self.setTextCursor(cur)
            self._prompt_pos = cur.position()
            if cmd:
                if not self._history or self._history[-1] != cmd:
                    self._history.append(cmd)
                self._hist_idx = len(self._history)
            self.set_busy(True)
            self.command_entered.emit(cmd)
            event.accept()
            return

        if key == Qt.Key.Key_Backspace and cur.position() <= self._prompt_pos and not cur.hasSelection():
            event.accept()
            return

        if key == Qt.Key.Key_Left and cur.position() <= self._prompt_pos:
            event.accept()
            return

        if key == Qt.Key.Key_Home:
            cur.setPosition(self._prompt_pos)
            self.setTextCursor(cur)
            event.accept()
            return

        if key == Qt.Key.Key_Up and self._history:
            self._hist_idx = max(0, self._hist_idx - 1)
            self._replace_cmd(self._history[self._hist_idx])
            event.accept()
            return

        if key == Qt.Key.Key_Down and self._history:
            self._hist_idx = min(len(self._history), self._hist_idx + 1)
            self._replace_cmd("" if self._hist_idx >= len(self._history) else self._history[self._hist_idx])
            event.accept()
            return

        super().keyPressEvent(event)

# ---- Main Dropdown Dock --------------------------------------------------
class TextFeedDock(QWidget):
    message_submitted = Signal(str, object)   # (text, jpeg_bytes | None)
    command_submitted = Signal(str)           # raw "/cmd ..." string
    hands_toggled = Signal(bool)
    voice_toggled = Signal(bool)
    season_changed = Signal(str)
    hide_from_capture_changed = Signal(bool)
    llm_provider_changed = Signal(str)
    notes_requested = Signal()
    _local_models_ready = Signal(list)
    closed = Signal()

    def __init__(self, log_tee: LogTee | None = None, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("TextFeedWindow")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._sheet_base_h = SHEET_BASE_H
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            avail_h = screen.availableGeometry().height()
            self._sheet_base_h = max(460, min(620, int(avail_h * 0.50)))
        self._dock_h = self._sheet_base_h + SHEET_MARGIN_B
        self.resize(DOCK_W, self._dock_h)

        self._log_tee = log_tee
        self._last_log_ver = -1
        self._voice_replies = False
        self._hands_on = False
        self._season_override = "auto"
        self._status_text = "Ready"
        self._attached_jpeg: bytes | None = None
        self._attached_name = ""
        self._streaming_label: QLabel | None = None
        self._streaming_text = ""
        self._picking_file = False
        self._opened_at = 0.0
        self._island: QWidget | None = None

        # Spring slide animation state (matches StatusIsland)
        self._prog = 0.0
        self._vel = 0.0
        self._target = 0.0
        self._pull_y = 0.0         # elastic rubber-band offset (px, +down / -up)
        self._pull_v = 0.0         # spring velocity of rubber-band offset
        self._dragging = False
        self._drag_start_y = 0.0
        self._last_t = time.monotonic()

        self._anim_timer = QTimer(self)
        self._anim_timer.setInterval(ANIM_MS)
        self._anim_timer.timeout.connect(self._tick)

        # Tab fade transition state (clears QGraphicsOpacityEffect when settled for crisp HiDPI text!)
        self._tab_fade_anim: QPropertyAnimation | None = None
        self._pending_page: int | None = None
        self._root_fade_anim: QPropertyAnimation | None = None
        self._pending_root: int | None = None
        self._root_indices: dict[str, int] = {}

        self._log_timer = QTimer(self)
        self._log_timer.setInterval(350)
        self._log_timer.timeout.connect(self._refresh_debug_log)

        self.play_sound: Callable[..., None] = lambda name, gain=1.0, delay=0.0: None
        self.on_raised: Callable[[], None] = lambda: None
        self.on_clear_history: Callable[[], None] = lambda: None
        self.on_quit: Callable[[], None] = lambda: None

        self._build_ui()
        self._place()
        self._set_inner_visible(False)

    def set_island(self, island: QWidget | None) -> None:
        """Let the dock know the island widget so clicking the island doesn't auto-close the dock."""
        self._island = island

    def _place(self) -> None:
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return
        geo = screen.geometry()
        x = geo.x() + (geo.width() - self.width()) // 2
        self.move(x, geo.y())

    def _build_ui(self) -> None:
        self._content = QWidget(self)
        self._content.setGeometry(SHEET_MARGIN_X, 0, DOCK_W - 2 * SHEET_MARGIN_X, self._sheet_base_h)
        self._content.setStyleSheet("background: transparent;")

        root = QVBoxLayout(self._content)
        root.setContentsMargins(18, 0, 18, 2)
        root.setSpacing(9)

        # ---- Header strip (Ready chip left, OPEN CENTER for live StatusIsland above, X right) ----
        header = QHBoxLayout()
        header.setContentsMargins(0, 21, 0, 17)     # centers 28px chips on y=35 (welcome pill y=10..60)
        header.setSpacing(10)

        self._status_chip = QLabel("Ready")
        self._status_chip.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._status_chip.setFixedHeight(28)
        self._status_chip.setMinimumWidth(68)
        self._status_chip.setStyleSheet(f"""
            QLabel {{
                background-color: rgba(255, 255, 255, 18);
                color: #f4f4f6;
                border: 1px solid rgba(255, 97, 97, 130);
                border-radius: 14px;
                padding: 0px 12px;
                font-family: "{UI_FONT}", "Segoe UI Variable", "Segoe UI";
                font-size: 12px;
                font-weight: 500;
            }}
        """)
        header.addWidget(self._status_chip, 0, Qt.AlignmentFlag.AlignVCenter)
        header.addStretch(1)

        self._close_btn = QPushButton("×")
        self._close_btn.setFixedSize(28, 28)
        self._close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._close_btn.setStyleSheet(f"""
            QPushButton {{
                background-color: rgba(255, 255, 255, 24);
                color: #f4f4f6;
                border: 1px solid rgba(255, 255, 255, 48);
                border-radius: 14px;
                font-family: "{UI_FONT}", "Segoe UI Variable", "Segoe UI";
                font-size: 17px;
                font-weight: 500;
                padding-bottom: 2px;
            }}
            QPushButton:hover {{
                background-color: rgba(255, 255, 255, 44);
                border: 1px solid rgba(255, 255, 255, 84);
            }}
            QPushButton:pressed {{
                background-color: rgba(255, 255, 255, 62);
            }}
        """)
        self._close_btn.clicked.connect(self.close_dock)
        header.addWidget(self._close_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addLayout(header)

        # ---- Full-Cover View Stack (Main -> Tabs OR full-cover App panel covering Hands/Voice/Menu) ----
        self._root_stack = QStackedWidget()
        self._root_stack.setStyleSheet("background: transparent;")

        # Page 0: Main Dock v2 Launcher
        self._root_indices["main"] = self._root_stack.addWidget(self._build_main_page())
        # Page 1: Tabs Expanded ([<-] [Chat | Debug | Config] + composer)
        self._root_indices["tabs"] = self._root_stack.addWidget(self._build_tabs_page())
        # Page 2: Live Spotify panel (GSMTC default + hold-to-switch API + LRCLIB lyrics)
        self._spotify_panel = SpotifyPanel()
        self._spotify_panel.back_requested.connect(lambda: self._transition_root("main"))
        self._spotify_panel.open_keys_requested.connect(lambda: self._open_app("keys"))
        self._root_indices["spotify"] = self._root_stack.addWidget(self._spotify_panel)
        # Pages 3..5: Live Gmail, GCal & Tasks, CTA
        self._gmail_panel = GmailPanel()
        self._gmail_panel.back_requested.connect(lambda: self._transition_root("main"))
        self._gmail_panel.ask_q_requested.connect(self._route_prompt_to_chat)
        self._root_indices["gmail"] = self._root_stack.addWidget(self._gmail_panel)

        self._gcal_panel = GCalPanel()
        self._gcal_panel.back_requested.connect(lambda: self._transition_root("main"))
        self._gcal_panel.ask_q_requested.connect(self._route_prompt_to_chat)
        self._root_indices["gcal"] = self._root_stack.addWidget(self._gcal_panel)

        self._cta_panel = CTAPanel(on_picking_file=self._set_picking_file)
        self._cta_panel.back_requested.connect(lambda: self._transition_root("main"))
        self._cta_panel.ask_q_requested.connect(self._route_prompt_to_chat)
        self._cta_panel.clipboard_detected.connect(self._on_clipboard_detected)
        self._root_indices["cta"] = self._root_stack.addWidget(self._cta_panel)
        # Page 6: Live API Keys (.env) Vault
        self._keys_panel = KeysVaultPanel()
        self._keys_panel.back_requested.connect(lambda: self._transition_root("main"))
        self._keys_panel.on_save_and_quit = lambda: self.on_quit()
        self._root_indices["keys"] = self._root_stack.addWidget(self._keys_panel)

        root.addWidget(self._root_stack, 1)

        # ---- Passive iOS grab bar (NOT a dismiss button — drags for rubber-band / swipe up) ----
        self._grab_handle = _GrabHandle()
        root.addWidget(self._grab_handle)

        self._sync_toggle_styles()

    def _build_main_page(self) -> QWidget:
        page = QWidget()
        page.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        # Controls Row centered: [Hold Hands] · [Voice] · | · [● ● ● Menu]
        controls = QHBoxLayout()
        controls.setSpacing(8)
        controls.addStretch(1)

        self._btn_hands = _HoldHandsButton(width=92)
        self._btn_hands.armed_changed.connect(self._on_hands_clicked)
        controls.addWidget(self._btn_hands)

        self._btn_voice = _GlowPillButton("Voice", kind="voice", width=80)
        self._btn_voice.clicked.connect(self._on_voice_clicked)
        controls.addWidget(self._btn_voice)

        vsep = QFrame()
        vsep.setFixedSize(1, 18)
        vsep.setStyleSheet("background-color: rgba(255, 255, 255, 36); border: none;")
        controls.addWidget(vsep)

        self._btn_menu = _MenuPillButton()
        self._btn_menu.clicked.connect(lambda: self._transition_root("tabs"))
        controls.addWidget(self._btn_menu)
        controls.addStretch(1)
        lay.addLayout(controls)

        # Hairline divider
        div = QFrame()
        div.setFixedHeight(1)
        div.setStyleSheet("background-color: rgba(255, 255, 255, 24); border: none;")
        lay.addWidget(div)

        # 5 Minimal App Blobs (3 top + 2 bottom, drag-lift reorderable)
        lay.addStretch(1)
        self._app_grid = _DraggableAppGrid()
        self._app_grid.app_clicked.connect(self._open_app)
        self._blob_btns = self._app_grid.buttons
        lay.addWidget(self._app_grid)

        hint = QLabel("Hold Hands to see Q work on screen")
        hint.setFont(_ui_font(11, QFont.Weight.Medium))
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hint.setStyleSheet("color: rgba(255, 255, 255, 132); padding-top: 8px; background: transparent;")
        lay.addWidget(hint)
        lay.addStretch(1)
        return page

    def _set_picking_file(self, active: bool) -> None:
        self._picking_file = bool(active)

    def _build_tabs_page(self) -> QWidget:
        page = QWidget()
        page.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        # Morphed Controls Row: [←] circle back button + full-width sliding pill bar [Chat | Debug | Config]
        nav = QHBoxLayout()
        nav.setSpacing(8)
        back_btn = _BackCircleButton()
        back_btn.clicked.connect(lambda: self._transition_root("main"))
        nav.addWidget(back_btn)

        self._tab_bar = TabPillBar(["Chat", "Debug", "Config"])
        self._tab_bar.tab_selected.connect(self._transition_to_page)
        nav.addWidget(self._tab_bar, 1)
        lay.addLayout(nav)

        div = QFrame()
        div.setFixedHeight(1)
        div.setStyleSheet("background-color: rgba(255, 255, 255, 24); border: none;")
        lay.addWidget(div)

        # Stacked Content: 0=Chat, 1=Debug, 2=Config
        self._stack = QStackedWidget()
        self._stack.setStyleSheet("background: transparent;")
        self._stack.addWidget(self._build_chat_page())
        self._stack.addWidget(self._build_debug_page())
        self._stack.addWidget(self._build_config_page())
        lay.addWidget(self._stack, 1)

        # Attachment chip
        self._attach_row = QWidget()
        self._attach_row.setStyleSheet("background: transparent;")
        ar = QHBoxLayout(self._attach_row)
        ar.setContentsMargins(6, 0, 6, 0)
        ar.setSpacing(6)
        self._attach_thumb = QLabel()
        self._attach_thumb.setFixedSize(22, 22)
        self._attach_thumb.setScaledContents(True)
        self._attach_thumb.setStyleSheet("border: 1px solid rgba(255,255,255,50); border-radius: 5px;")
        self._attach_label = QLabel("")
        self._attach_label.setStyleSheet(
            f'color: #d4d4d8; font-family: "{CODE_FONT}", "Cascadia Mono", "Consolas"; font-size: 11px;'
        )
        rm_btn = QPushButton("×")
        rm_btn.setFixedSize(18, 18)
        rm_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        rm_btn.setStyleSheet("""
            QPushButton { background: rgba(255,255,255,24); color: #f4f4f6; border: none; border-radius: 9px; font-size: 12px; }
            QPushButton:hover { background: rgba(255,97,97,125); }
        """)
        rm_btn.clicked.connect(self.clear_attachment)
        ar.addWidget(self._attach_thumb)
        ar.addWidget(self._attach_label)
        ar.addWidget(rm_btn)
        ar.addStretch(1)
        self._attach_row.hide()
        lay.addWidget(self._attach_row)

        # Bottom Composer Pill
        composer = QFrame()
        self._composer = composer
        composer.setFixedHeight(44)
        composer.setStyleSheet("""
            QFrame {
                background-color: rgba(8, 9, 13, 184);
                border: 1px solid rgba(255, 255, 255, 44);
                border-radius: 22px;
            }
        """)
        cl = QHBoxLayout(composer)
        cl.setContentsMargins(8, 4, 6, 4)
        cl.setSpacing(6)

        attach_btn = QPushButton("+")
        attach_btn.setToolTip("Attach screenshot")
        attach_btn.setFixedSize(28, 28)
        attach_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        attach_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent;
                color: #b4b4bc;
                border: none;
                border-radius: 14px;
                font-family: "{UI_FONT}", "Segoe UI Variable", "Segoe UI";
                font-size: 18px;
                font-weight: 500;
                padding-bottom: 2px;
            }}
            QPushButton:hover {{
                background: rgba(255, 255, 255, 22);
                color: #f4f4f6;
            }}
        """)
        attach_btn.clicked.connect(self._pick_image)
        cl.addWidget(attach_btn)

        self._input = _ComposerEdit()
        self._input.setObjectName("TextFeedInput")
        self._input.setPlaceholderText("Ask Q, paste screenshot, or type /...")
        self._input.returnPressed.connect(self._submit)
        self._input.image_pasted.connect(lambda img: self._set_attachment_image(img, "clipboard.png"))
        self._input.escape_pressed.connect(self.close_dock)
        cl.addWidget(self._input, 1)

        send_btn = QPushButton("↑")
        send_btn.setObjectName("TextFeedSend")
        send_btn.setFixedSize(32, 32)
        send_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        send_btn.setStyleSheet(f"""
            QPushButton#TextFeedSend {{
                background-color: #ffffff;
                color: #0d0d10;
                border: none;
                border-radius: 16px;
                font-family: "{UI_FONT}", "Segoe UI Variable", "Segoe UI";
                font-size: 15px;
                font-weight: 700;
                padding: 0px 0px 2px 0px;
            }}
            QPushButton#TextFeedSend:hover {{ background-color: #ececef; }}
            QPushButton#TextFeedSend:pressed {{ background-color: #d4d4d8; }}
        """)
        send_btn.clicked.connect(self._submit)
        cl.addWidget(send_btn)
        lay.addWidget(composer)
        return page

    def _build_app_placeholder(self, title: str, accent: str, subtitle: str, badge: str) -> QWidget:
        page = QWidget()
        page.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        back_btn = _BackCircleButton()
        back_btn.clicked.connect(lambda: self._transition_root("main"))
        hdr.addWidget(back_btn)

        t_lbl = QLabel(title)
        t_lbl.setStyleSheet(
            f'color: {accent}; font-family: "{UI_FONT}", "Segoe UI Variable", "Segoe UI"; '
            f'font-size: 13px; font-weight: 600; background: transparent;'
        )
        hdr.addWidget(t_lbl)
        hdr.addStretch(1)

        chip = QLabel(badge)
        chip.setStyleSheet(
            f'background-color: rgba(255, 255, 255, 16); color: #d4d4dc; '
            f'border: 1px solid rgba(255, 255, 255, 36); border-radius: 10px; '
            f'padding: 2px 9px; font-family: "{UI_FONT}", "Segoe UI Variable", "Segoe UI"; '
            f'font-size: 10px; font-weight: 500;'
        )
        hdr.addWidget(chip)
        lay.addLayout(hdr)

        card = QFrame()
        card.setStyleSheet("""
            QFrame {
                background-color: rgba(10, 12, 16, 155);
                border: 1px solid rgba(255, 255, 255, 28);
                border-radius: 16px;
            }
        """)
        cl = QVBoxLayout(card)
        cl.addStretch(1)
        sub = QLabel(subtitle)
        sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sub.setStyleSheet(
            f'color: #dcdce4; border: none; background: transparent; '
            f'font-family: "{UI_FONT}", "Segoe UI Variable", "Segoe UI"; font-size: 13px; font-weight: 500;'
        )
        cl.addWidget(sub)
        cl.addStretch(1)
        lay.addWidget(card, 1)
        return page

    def _open_app(self, key: str) -> None:
        if key == "notes":
            self.close_dock()
            self.notes_requested.emit()
            return
        if key == "keys":
            self._keys_panel.reload_keys()
        elif key == "gmail":
            self._gmail_panel.refresh(interactive=False)
        elif key == "gcal":
            self._gcal_panel.refresh(interactive=False)
        self._transition_root(key)

    def _route_prompt_to_chat(self, prompt: str) -> None:
        self._transition_root("tabs")
        self._set_page(0)
        self.add_user_message(prompt)
        self.message_submitted.emit(prompt, None)

    def _on_clipboard_detected(self, kind: str, val: str) -> None:
        cta_btn = getattr(self, "_blob_btns", {}).get("cta")
        if cta_btn is not None:
            cta_btn.setToolTip(f"Clipboard {kind}: {val[:80]}")
            cta_btn.update()

    def _transition_root(self, key: str) -> None:
        idx = self._root_indices.get(key)
        if idx is None:
            return
        if self._root_fade_anim is not None:
            self._root_fade_anim.stop()
            self._root_fade_anim = None
        self._root_stack.setGraphicsEffect(None)
        self._pending_root = None

        self._root_stack.setCurrentIndex(idx)
        page = self._root_stack.currentWidget()
        # Start/stop live background pollers strictly for the visible view
        if idx == self._root_indices.get("spotify") and self.isVisible():
            self._spotify_panel.start_polling()
        else:
            self._spotify_panel.stop_polling()

        if idx == self._root_indices.get("tabs"):
            if self._stack.currentIndex() == 1:
                self._refresh_debug_log(force=True)
                if self.isVisible():
                    self._log_timer.start()
            elif self._stack.currentIndex() == 2:
                self._refresh_config_info()
            QTimer.singleShot(30, self._input.setFocus)
        else:
            self._log_timer.stop()

        # Pure vector slide-settle (NO QGraphicsOpacityEffect -> razor-sharp HiDPI text!)
        if page is not None:
            target_pos = QPoint(0, 0)
            start_pos = QPoint(0, 10)
            page.move(start_pos)
            anim = QPropertyAnimation(page, b"pos", self)
            anim.setDuration(140)
            anim.setStartValue(start_pos)
            anim.setEndValue(target_pos)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            anim.finished.connect(lambda: setattr(self, "_root_fade_anim", None))
            self._root_fade_anim = anim
            anim.start()

    def _sync_toggle_styles(self) -> None:
        self._btn_hands.set_armed(self._hands_on)
        self._btn_voice.setChecked(self._voice_replies)
        self._btn_voice.update()

    def _build_chat_page(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setStyleSheet("""
            QScrollArea { background: transparent; border: none; }
            QScrollBar:vertical { background: transparent; width: 6px; margin: 2px 0; }
            QScrollBar::handle:vertical { background: rgba(255,255,255,44); border-radius: 3px; min-height: 24px; }
            QScrollBar::handle:vertical:hover { background: rgba(255,255,255,80); }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
        """)
        self._feed_scroll = scroll

        host = QWidget()
        host.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(host)
        lay.setContentsMargins(2, 6, 4, 6)
        lay.setSpacing(8)
        lay.addStretch(1)
        self._feed_layout = lay
        self._feed_host = host

        self._empty_hint = QLabel("Type a message, paste a screenshot, or try /help")
        self._empty_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_hint.setStyleSheet(
            f'color: rgba(255, 255, 255, 110); font-family: "{UI_FONT}", "Segoe UI Variable", "Segoe UI"; font-size: 13px; padding: 34px 10px;'
        )
        self._feed_layout.addWidget(self._empty_hint)

        scroll.setWidget(host)
        return scroll

    def _build_debug_page(self) -> QWidget:
        box = QWidget()
        box.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 2, 0, 2)
        lay.setSpacing(6)

        bar = QHBoxLayout()
        bar.setSpacing(6)
        self._dbg_mode_console = self._mini_btn("Console")
        self._dbg_mode_console.setCheckable(True)
        self._dbg_mode_console.setChecked(True)
        self._dbg_mode_ps = self._mini_btn("PowerShell")
        self._dbg_mode_ps.setCheckable(True)
        self._dbg_plus_ps = QPushButton("+")
        self._dbg_plus_ps.setFixedSize(26, 26)
        self._dbg_plus_ps.setCursor(Qt.CursorShape.PointingHandCursor)
        self._dbg_plus_ps.setToolTip("Open / restart embedded PowerShell terminal")
        self._dbg_plus_ps.setFont(_code_font(14, QFont.Weight.Bold))
        self._dbg_plus_ps.setStyleSheet(
            "QPushButton { background: rgba(94,200,245,38); color: #e0f6ff; "
            "border: 1px solid rgba(94,200,245,105); border-radius: 13px; padding-bottom: 2px; }"
            "QPushButton:hover { background: rgba(94,200,245,70); }"
        )
        self._dbg_mode_console.clicked.connect(lambda: self._switch_debug_mode(0))
        self._dbg_mode_ps.clicked.connect(lambda: self._switch_debug_mode(1))
        self._dbg_plus_ps.clicked.connect(self._open_powershell_pane)
        bar.addWidget(self._dbg_mode_console)
        bar.addWidget(self._dbg_mode_ps)
        bar.addWidget(self._dbg_plus_ps)
        bar.addStretch(1)

        copy_btn = self._mini_btn("Copy")
        copy_btn.clicked.connect(self._copy_debug)
        clear_btn = self._mini_btn("Clear")
        clear_btn.clicked.connect(self._clear_debug)
        bar.addWidget(copy_btn)
        bar.addWidget(clear_btn)
        lay.addLayout(bar)

        self._dbg_stack = QStackedWidget()
        self._dbg_stack.setStyleSheet("background: transparent;")

        self._debug_log = QPlainTextEdit()
        self._debug_log.setObjectName("TextFeedLog")
        self._debug_log.setReadOnly(True)
        self._debug_log.setFont(_code_font(12))
        self._debug_log.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self._debug_log.setStyleSheet(f"""
            QPlainTextEdit#TextFeedLog {{
                background-color: rgba(6, 7, 10, 182);
                color: #dcdce4;
                border: 1px solid rgba(255, 255, 255, 26);
                border-radius: 12px;
                padding: 8px 10px;
                font-family: "{CODE_FONT}", "Cascadia Mono", "Consolas";
                font-size: 12px;
                selection-background-color: rgba(255, 97, 97, 110);
                selection-color: #ffffff;
            }}
            QScrollBar:vertical {{ background: transparent; width: 6px; }}
            QScrollBar::handle:vertical {{ background: rgba(255,255,255,44); border-radius: 3px; }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0px; }}
            QScrollBar:horizontal {{ background: transparent; height: 6px; }}
            QScrollBar::handle:horizontal {{ background: rgba(255,255,255,44); border-radius: 3px; }}
            QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0px; }}
        """)
        self._dbg_stack.addWidget(self._debug_log)

        # Embedded native-style PowerShell terminal pane (no separate input bar)
        self._ps_out = _PowerShellTerminal()
        self._ps_out.command_entered.connect(self._send_ps_cmd)
        self._ps_out.interrupt_requested.connect(self._interrupt_ps)
        self._dbg_stack.addWidget(self._ps_out)
        self._ps_proc: QProcess | None = None

        lay.addWidget(self._dbg_stack, 1)
        return box

    def _switch_debug_mode(self, idx: int) -> None:
        self._dbg_stack.setCurrentIndex(idx)
        self._dbg_mode_console.setChecked(idx == 0)
        self._dbg_mode_ps.setChecked(idx == 1)
        if idx == 1:
            self._ensure_ps_running()
            QTimer.singleShot(20, self._ps_out.setFocus)

    def _open_powershell_pane(self) -> None:
        if self._ps_proc is not None and self._ps_proc.state() != QProcess.ProcessState.NotRunning:
            self._switch_debug_mode(1)
            return
        self._switch_debug_mode(1)

    def _on_ps_finished(self, code: int, _st=None) -> None:
        try:
            if self._ps_out is not None:
                self._ps_out.appendPlainText(f"[PowerShell exited ({code})]")
        except RuntimeError:
            pass

    def _ensure_ps_running(self) -> None:
        if self._ps_proc is not None and self._ps_proc.state() != QProcess.ProcessState.NotRunning:
            return
        proc = QProcess(self)
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        cwd = str(Path(__file__).parent)
        proc.setWorkingDirectory(cwd)
        proc.readyReadStandardOutput.connect(self._read_ps_out)
        proc.finished.connect(self._on_ps_finished)
        proc.start("powershell.exe", ["-NoLogo", "-NoProfile", "-Command", "-"])
        self._ps_proc = proc
        self._ps_cwd = cwd
        self._ps_buf = ""
        self._ps_out.insertPlainText(f"[PowerShell started in {cwd}]\n")
        proc.write(b"[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new()\r\n")
        proc.write(b"Write-Output ('__Q_CWD__:' + (Get-Location).Path)\r\n")

    def _interrupt_ps(self) -> None:
        if self._ps_proc is not None and self._ps_proc.state() != QProcess.ProcessState.NotRunning:
            self._ps_proc.kill()
            self._ps_proc.waitForFinished(500)
        self._ps_out.append_output("\n[Interrupted — restarting PowerShell]\n")
        self._ensure_ps_running()

    def _read_ps_out(self) -> None:
        if self._ps_proc is None:
            return
        chunk = bytes(self._ps_proc.readAllStandardOutput()).decode("utf-8", errors="replace")
        if not chunk:
            return
        buf = getattr(self, "_ps_buf", "") + chunk
        marker = "__Q_CWD__:"
        while "\n" in buf:
            line, buf = buf.split("\n", 1)
            stripped = line.rstrip("\r")
            if stripped.startswith(marker):
                self._ps_cwd = stripped[len(marker):].strip()
                self._ps_out.show_prompt(self._ps_cwd)
            else:
                self._ps_out.append_output(line + "\n")
        self._ps_buf = buf
        if self._ps_buf and not self._ps_buf.startswith(marker[:len(self._ps_buf)]):
            self._ps_out.append_output(self._ps_buf)
            self._ps_buf = ""

    def _send_ps_cmd(self, cmd: str) -> None:
        if not cmd:
            self._ps_out.show_prompt(getattr(self, "_ps_cwd", str(Path(__file__).parent)))
            return
        if cmd.lower() in ("cls", "clear", "clear-host"):
            self._ps_out.clear()
            self._ps_out.show_prompt(getattr(self, "_ps_cwd", str(Path(__file__).parent)))
            return
        self._ensure_ps_running()
        if self._ps_proc is not None:
            payload = f"{cmd}\r\nWrite-Output ('__Q_CWD__:' + (Get-Location).Path)\r\n"
            self._ps_proc.write(payload.encode("utf-8"))

    def _build_config_page(self) -> QWidget:
        box = QWidget()
        box.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(box)
        lay.setContentsMargins(4, 6, 4, 4)
        lay.setSpacing(10)

        lbl = QLabel("Pull-Lip Season Effect")
        lbl.setStyleSheet(
            f'color: #f4f4f6; font-family: "{UI_FONT}", "Segoe UI Variable", "Segoe UI"; font-size: 13px; font-weight: 500;'
        )
        lay.addWidget(lbl)

        srow = QHBoxLayout()
        srow.setSpacing(6)
        self._season_btns: dict[str, QPushButton] = {}
        for s in SEASONS:
            b = self._mini_btn(s.capitalize())
            b.setCheckable(True)
            b.clicked.connect(lambda _=False, name=s: self.set_season_override(name, emit=True))
            self._season_btns[s] = b
            srow.addWidget(b, 1)
        lay.addLayout(srow)
        self._sync_season_btns()

        from ui_fx import load_dock_config
        self._reminders_on = bool(load_dock_config().get("schedule_reminders", True))
        rrow = QHBoxLayout()
        rrow.setSpacing(8)
        rlbl = QLabel("Event & Task Notifications")
        rlbl.setStyleSheet(
            f'color: #f4f4f6; font-family: "{UI_FONT}", "Segoe UI Variable", "Segoe UI"; font-size: 13px; font-weight: 500;'
        )
        self._reminders_btn = self._mini_btn("On" if self._reminders_on else "Off")
        self._reminders_btn.setCheckable(True)
        self._reminders_btn.setChecked(self._reminders_on)
        self._reminders_btn.clicked.connect(self._toggle_reminders)
        self._sync_reminders_btn()
        rrow.addWidget(rlbl)
        rrow.addStretch(1)
        rrow.addWidget(self._reminders_btn)
        lay.addLayout(rrow)

        self._hide_capture_on = bool(load_dock_config().get("hide_from_capture", True))
        crow = QHBoxLayout()
        crow.setSpacing(8)
        clbl = QLabel("Hide Overlays from Screenshots")
        clbl.setStyleSheet(
            f'color: #f4f4f6; font-family: "{UI_FONT}", "Segoe UI Variable", "Segoe UI"; font-size: 13px; font-weight: 500;'
        )
        self._hide_capture_btn = self._mini_btn("On" if self._hide_capture_on else "Off")
        self._hide_capture_btn.setCheckable(True)
        self._hide_capture_btn.setChecked(self._hide_capture_on)
        self._hide_capture_btn.clicked.connect(self._toggle_hide_from_capture)
        self._sync_hide_capture_btn()
        crow.addWidget(clbl)
        crow.addStretch(1)
        crow.addWidget(self._hide_capture_btn)
        lay.addLayout(crow)

        # ---- LLM Provider & Local Model Picker (auto-detects Ollama / LM Studio) ----
        self._local_models: list[dict] = []
        self._local_scan_busy = False
        self._local_ui_expanded = False
        self._local_models_ready.connect(self._on_local_models_ready)

        lrow = QHBoxLayout()
        lrow.setSpacing(6)
        llbl = QLabel("LLM Engine")
        llbl.setStyleSheet(
            f'color: #f4f4f6; font-family: "{UI_FONT}", "Segoe UI Variable", "Segoe UI"; font-size: 13px; font-weight: 500;'
        )
        lrow.addWidget(llbl)
        lrow.addStretch(1)
        self._llm_openai_btn = self._mini_btn("OpenAI")
        self._llm_openai_btn.setCheckable(True)
        self._llm_openai_btn.clicked.connect(self._select_openai_provider)
        self._llm_local_btn = self._mini_btn("Local")
        self._llm_local_btn.setCheckable(True)
        self._llm_local_btn.clicked.connect(self._select_local_mode)
        lrow.addWidget(self._llm_openai_btn)
        lrow.addWidget(self._llm_local_btn)
        lay.addLayout(lrow)

        self._local_picker_row = QWidget()
        self._local_picker_row.setStyleSheet("background: transparent;")
        lprow = QHBoxLayout(self._local_picker_row)
        lprow.setContentsMargins(0, 0, 0, 0)
        lprow.setSpacing(6)
        self._local_combo = QComboBox()
        self._local_combo.setMinimumHeight(28)
        self._local_combo.setStyleSheet(f"""
            QComboBox {{
                background-color: rgba(255, 255, 255, 16);
                color: #f0f0f5;
                border: 1px solid rgba(255, 255, 255, 32);
                border-radius: 8px;
                padding: 3px 10px;
                font-family: "{CODE_FONT}", "Cascadia Mono", "Consolas";
                font-size: 11px;
            }}
            QComboBox:hover {{ background-color: rgba(255, 255, 255, 28); }}
            QComboBox::drop-down {{ border: none; width: 20px; }}
            QComboBox QAbstractItemView {{
                background-color: #16161b;
                color: #f0f0f5;
                border: 1px solid rgba(255, 255, 255, 42);
                selection-background-color: rgba(255, 92, 92, 110);
                outline: none;
            }}
        """)
        self._local_scan_btn = self._mini_btn("↻")
        self._local_scan_btn.setToolTip("Scan Ollama (11434) & LM Studio (1234)")
        self._local_scan_btn.setFixedWidth(30)
        self._local_scan_btn.clicked.connect(self._scan_local_models)
        self._local_use_btn = self._mini_btn("Use")
        self._local_use_btn.clicked.connect(self._apply_selected_local_model)
        lprow.addWidget(self._local_combo, 1)
        lprow.addWidget(self._local_scan_btn)
        lprow.addWidget(self._local_use_btn)
        lay.addWidget(self._local_picker_row)
        self._local_note = ""
        self._sync_llm_buttons()

        self._cfg_info = QLabel("")
        self._cfg_info.setWordWrap(True)
        self._cfg_info.setStyleSheet(f"""
            QLabel {{
                background-color: rgba(8, 9, 13, 145);
                color: #dcdce4;
                border: 1px solid rgba(255, 255, 255, 24);
                border-radius: 12px;
                padding: 10px 12px;
                font-family: "{CODE_FONT}", "Cascadia Mono", "Consolas";
                font-size: 12px;
            }}
        """)
        lay.addWidget(self._cfg_info)

        arow = QHBoxLayout()
        arow.setSpacing(8)
        b_clear = self._mini_btn("Clear chat + history")
        b_clear.clicked.connect(lambda: (self.clear_feed(), self.on_clear_history(), self.add_command("/clear all", "Feed and brain history cleared.")))
        b_logs = self._mini_btn("Open logs folder")
        b_logs.clicked.connect(self._open_logs_folder)
        b_quit = self._mini_btn("Quit Q")
        b_quit.setStyleSheet(f"""
            QPushButton {{
                background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
                    stop:0 rgba(255, 92, 92, 90), stop:1 rgba(175, 36, 52, 85));
                color: #ffe0e0;
                border: 1px solid rgba(255, 110, 110, 135);
                border-radius: 8px;
                padding: 5px 11px;
                font-family: "{UI_FONT}", "Segoe UI Variable", "Segoe UI";
                font-size: 12px;
                font-weight: 500;
            }}
            QPushButton:hover {{
                background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
                    stop:0 rgba(255, 102, 102, 120), stop:1 rgba(190, 44, 62, 115));
            }}
        """)
        b_quit.clicked.connect(lambda: self.on_quit())
        arow.addWidget(b_clear)
        arow.addWidget(b_logs)
        arow.addStretch(1)
        arow.addWidget(b_quit)
        lay.addLayout(arow)

        lay.addStretch(1)
        return box

    def _mini_btn(self, text: str) -> QPushButton:
        b = QPushButton(text)
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.setStyleSheet(f"""
            QPushButton {{
                background-color: rgba(255, 255, 255, 18);
                color: #e4e4ec;
                border: 1px solid rgba(255, 255, 255, 32);
                border-radius: 8px;
                padding: 5px 10px;
                font-family: "{UI_FONT}", "Segoe UI Variable", "Segoe UI";
                font-size: 12px;
                font-weight: 500;
            }}
            QPushButton:hover {{ background-color: rgba(255, 255, 255, 36); color: #ffffff; }}
            QPushButton:checked {{
                background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
                    stop:0 rgba(255, 88, 92, 130), stop:1 rgba(176, 36, 56, 120));
                color: #fff2f2;
                border: 1px solid rgba(255, 140, 142, 155);
            }}
        """)
        return b

    def _sync_season_btns(self) -> None:
        for name, btn in self._season_btns.items():
            btn.setChecked(name == self._season_override)

    @property
    def schedule_reminders(self) -> bool:
        return bool(getattr(self, "_reminders_on", True))

    def _toggle_reminders(self) -> None:
        from ui_fx import save_dock_config
        self._reminders_on = not self._reminders_on
        save_dock_config({"schedule_reminders": self._reminders_on})
        self._sync_reminders_btn()

    def _sync_reminders_btn(self) -> None:
        if hasattr(self, "_reminders_btn"):
            self._reminders_btn.setChecked(self._reminders_on)
            self._reminders_btn.setText("On" if self._reminders_on else "Off")

    @property
    def hide_from_capture(self) -> bool:
        return bool(getattr(self, "_hide_capture_on", True))

    def _toggle_hide_from_capture(self) -> None:
        from ui_fx import save_dock_config
        self._hide_capture_on = not self._hide_capture_on
        save_dock_config({"hide_from_capture": self._hide_capture_on})
        self._sync_hide_capture_btn()
        self.hide_from_capture_changed.emit(self._hide_capture_on)

    def _sync_hide_capture_btn(self) -> None:
        if hasattr(self, "_hide_capture_btn"):
            self._hide_capture_btn.setChecked(self._hide_capture_on)
            self._hide_capture_btn.setText("On" if self._hide_capture_on else "Off")

    def _sync_llm_buttons(self) -> None:
        if not hasattr(self, "_llm_openai_btn"):
            return
        from llm_backend import resolve_config
        cfg = resolve_config("brain")
        is_oa = cfg.provider == "openai"
        show_picker = (not is_oa) or self._local_ui_expanded
        self._llm_openai_btn.setChecked(not show_picker)
        self._llm_local_btn.setChecked(show_picker)
        self._local_picker_row.setVisible(show_picker)

    def _select_openai_provider(self) -> None:
        from llm_backend import apply_provider_selection
        try:
            cfg = apply_provider_selection("openai")
            self._local_ui_expanded = False
            self._local_note = ""
            self._llm_openai_btn.setChecked(True)
            self._llm_local_btn.setChecked(False)
            self._local_picker_row.setVisible(False)
            self.llm_provider_changed.emit(cfg.label())
        except Exception as exc:
            self._local_note = f"Switch failed: {exc}"
        self._refresh_config_info()

    def _select_local_mode(self) -> None:
        self._local_ui_expanded = True
        self._llm_openai_btn.setChecked(False)
        self._llm_local_btn.setChecked(True)
        self._local_picker_row.setVisible(True)
        self._scan_local_models()

    def _scan_local_models(self) -> None:
        if self._local_scan_busy:
            return
        self._local_scan_busy = True
        self._local_combo.clear()
        self._local_combo.addItem("Scanning localhost...")
        self._local_use_btn.setEnabled(False)
        self._local_scan_btn.setEnabled(False)

        import threading
        from llm_backend import discover_local_models

        def _worker() -> None:
            models = discover_local_models(timeout_s=1.2)
            self._local_models_ready.emit(models)

        threading.Thread(target=_worker, name="local-llm-scan", daemon=True).start()

    def _on_local_models_ready(self, models: list) -> None:
        self._local_scan_busy = False
        self._local_scan_btn.setEnabled(True)
        self._local_models = list(models or [])
        self._local_combo.clear()
        if not self._local_models:
            self._local_combo.addItem("No Ollama / LM Studio running")
            self._local_use_btn.setEnabled(False)
            self._local_note = "Start Ollama (11434) or LM Studio (1234) and tap ↻."
            self._refresh_config_info()
            return
        from llm_backend import resolve_config
        cur = resolve_config("brain")
        sel = 0
        for i, item in enumerate(self._local_models):
            self._local_combo.addItem(item["label"], item)
            if item["model"] == cur.fast_model and item["provider"] == cur.provider:
                sel = i
        self._local_combo.setCurrentIndex(sel)
        self._local_use_btn.setEnabled(True)
        self._local_note = f"Found {len(self._local_models)} local model(s)."
        self._refresh_config_info()

    def _apply_selected_local_model(self) -> None:
        data = self._local_combo.currentData()
        if not isinstance(data, dict):
            return
        from llm_backend import apply_provider_selection
        try:
            cfg = apply_provider_selection(
                data["provider"],
                model=data["model"],
                base_url=data.get("base_url", ""),
            )
            self._local_note = f"Active: {cfg.label()}"
            self._llm_openai_btn.setChecked(False)
            self._llm_local_btn.setChecked(True)
            self.llm_provider_changed.emit(cfg.label())
        except Exception as exc:
            self._local_note = f"Save failed: {exc}"
        self._refresh_config_info()

    def _refresh_config_info(self) -> None:
        if openai_costs is not None:
            openai_costs.refresh_async()
            s = openai_costs.snapshot()
            oa_spent = "—" if s["spent_month"] is None else f"${s['spent_month']:.2f}"
            oa_left = "n/a" if s["balance"] is None else f"~${s['balance']:.2f}"
        else:
            oa_spent = oa_left = "n/a"
        from llm_backend import resolve_config
        bcfg = resolve_config("brain")
        el_used, el_cap = _read_eleven_credits()
        el_txt = "n/a" if el_used is None else f"{int(el_cap - el_used):,} left ({int(el_used):,}/{int(el_cap):,})"
        reply_mode = "Spoken (TTS)" if self._voice_replies else "Silent + Done SFX"
        season_now = current_season(self._season_override).capitalize()
        extra = f"\nLocal scan    {self._local_note}" if getattr(self, "_local_note", "") else ""
        self._cfg_info.setText(
            f"LLM backend   {bcfg.provider} · {bcfg.label()}\n"
            f"Hold key      Left Shift (desktop only)\n"
            f"Season now    {season_now} ({self._season_override})\n"
            f"Dock replies  {reply_mode}\n"
            f"OpenAI        {oa_spent} spent · {oa_left} left\n"
            f"ElevenLabs    {el_txt}"
            + extra
        )
        self._sync_llm_buttons()

    # ---- Crisp Tab Switch Transition (no QGraphicsOpacityEffect -> razor-sharp text) ----
    def _transition_to_page(self, idx: int) -> None:
        if idx == self._stack.currentIndex() and self._pending_page is None:
            return
        if self._tab_fade_anim is not None:
            self._tab_fade_anim.stop()
            self._tab_fade_anim = None
        self._stack.setGraphicsEffect(None)
        self._pending_page = None
        self._apply_page_now(idx)
        page = self._stack.currentWidget()
        if page is not None:
            target_pos = QPoint(0, 0)
            start_pos = QPoint(0, 8)
            page.move(start_pos)
            anim = QPropertyAnimation(page, b"pos", self)
            anim.setDuration(130)
            anim.setStartValue(start_pos)
            anim.setEndValue(target_pos)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            anim.finished.connect(lambda: setattr(self, "_tab_fade_anim", None))
            self._tab_fade_anim = anim
            anim.start()

    def _apply_page_now(self, idx: int) -> None:
        self._stack.setCurrentIndex(idx)
        self._tab_bar.set_active(idx, emit=False)
        if idx == 1:
            self._refresh_debug_log(force=True)
            if self.isVisible():
                self._log_timer.start()
        else:
            self._log_timer.stop()
        if idx == 0:
            self._composer.show()
            if self._attached_jpeg is not None:
                self._attach_row.show()
        else:
            self._composer.hide()
            self._attach_row.hide()
            if idx == 2:
                self._refresh_config_info()

    def _set_page(self, idx: int) -> None:
        if self._tab_fade_anim is not None:
            self._tab_fade_anim.stop()
            self._tab_fade_anim = None
            self._stack.setGraphicsEffect(None)
        self._pending_page = None
        self._apply_page_now(idx)

    def show_debug_tab(self) -> None:
        if self._root_stack.currentIndex() != self._root_indices.get("tabs"):
            self._apply_page_now(1)
            self._transition_root("tabs")
        else:
            self._transition_to_page(1)

    def set_season_override(self, season: str, emit: bool = False) -> None:
        season = season.lower().strip()
        if season not in SEASONS:
            return
        self._season_override = season
        self._sync_season_btns()
        if self._stack.currentIndex() == 2:
            self._refresh_config_info()
        if emit:
            self.season_changed.emit(season)

    def set_hands_state(self, on: bool) -> None:
        self._hands_on = bool(on)
        self._sync_toggle_styles()

    def set_voice_state(self, on: bool) -> None:
        self._voice_replies = bool(on)
        self._sync_toggle_styles()
        if self._stack.currentIndex() == 2:
            self._refresh_config_info()

    @property
    def voice_replies(self) -> bool:
        return self._voice_replies

    def set_status(self, text: str) -> None:
        if text != self._status_text:
            self._status_text = text
            self._status_chip.setText(text)

    def _on_hands_clicked(self, on: bool) -> None:
        self._hands_on = bool(on)
        self._sync_toggle_styles()
        self.hands_toggled.emit(self._hands_on)

    def _on_voice_clicked(self, on: bool) -> None:
        self._voice_replies = bool(on)
        self._sync_toggle_styles()
        self.voice_toggled.emit(self._voice_replies)
        if self._stack.currentIndex() == 2:
            self._refresh_config_info()

    def _open_logs_folder(self) -> None:
        try:
            LOG_DIR.mkdir(parents=True, exist_ok=True)
            if sys.platform == "win32":
                os.startfile(str(LOG_DIR))
            else:
                subprocess.Popen(["xdg-open", str(LOG_DIR)])
        except Exception as exc:
            self.add_command("/logs", f"Could not open logs: {exc}")
            self._transition_to_page(0)

    def _copy_debug(self) -> None:
        cb = QGuiApplication.clipboard()
        if cb is not None:
            w = self._ps_out if self._dbg_stack.currentIndex() == 1 else self._debug_log
            cb.setText(w.toPlainText())

    def _clear_debug(self) -> None:
        if self._dbg_stack.currentIndex() == 1:
            self._ps_out.clear()
            self._ps_out._prompt_pos = 0
            if self._ps_proc is not None and self._ps_proc.state() != QProcess.ProcessState.NotRunning:
                self._ps_out.show_prompt(getattr(self, "_ps_cwd", str(Path(__file__).parent)))
            self._ps_out.setFocus()
            return
        if self._log_tee is not None:
            self._log_tee.clear()
        self._debug_log.clear()
        self._last_log_ver = -1

    def _refresh_debug_log(self, force: bool = False) -> None:
        if self._log_tee is None:
            return
        if not force and self._log_tee.version == self._last_log_ver:
            return
        self._last_log_ver = self._log_tee.version
        sb = self._debug_log.verticalScrollBar()
        at_bottom = sb.value() >= sb.maximum() - 8
        self._debug_log.setPlainText(self._log_tee.snapshot())
        if at_bottom or force:
            sb.setValue(sb.maximum())

    # ---- Attachments -----------------------------------------------------
    def _pick_image(self) -> None:
        self._picking_file = True
        try:
            path, _ = QFileDialog.getOpenFileName(
                self, "Attach image", "", "Images (*.png *.jpg *.jpeg *.webp *.bmp)"
            )
        finally:
            self._picking_file = False
            self.activateWindow()
            self.raise_()
            self.on_raised()
        if not path:
            return
        img = QImage(path)
        if img.isNull():
            self.add_command("/attach", f"Could not load {Path(path).name}")
            return
        self._set_attachment_image(img, Path(path).name)

    def _set_attachment_image(self, img: QImage, name: str) -> None:
        jpeg = _image_to_jpeg(img)
        if not jpeg:
            self.add_command("/attach", "Failed to encode image.")
            return
        self._attached_jpeg = jpeg
        self._attached_name = name
        self._attach_thumb.setPixmap(QPixmap.fromImage(img))
        self._attach_label.setText(f"{name} ({len(jpeg) // 1024} KB)")
        self._attach_row.show()
        self._input.setFocus()

    def clear_attachment(self) -> None:
        self._attached_jpeg = None
        self._attached_name = ""
        self._attach_thumb.clear()
        self._attach_row.hide()

    # ---- Submit & Feed Rendering -----------------------------------------
    def _submit(self) -> None:
        raw = self._input.text().strip()
        jpeg = self._attached_jpeg
        name = self._attached_name
        if not raw and jpeg is None:
            return
        self._input.record(raw)
        self._input.clear()
        self.clear_attachment()

        if raw.startswith("/") and jpeg is None:
            self._transition_to_page(0)
            self.command_submitted.emit(raw)
            return

        display = raw if raw else "(screenshot)"
        self._transition_to_page(0)
        self.add_user_message(display, name if jpeg is not None else "")
        self.message_submitted.emit(raw or "What is in this screenshot?", jpeg)

    def _hide_empty_hint(self) -> None:
        if self._empty_hint.isVisible():
            self._empty_hint.hide()

    def _scroll_bottom(self) -> None:
        QTimer.singleShot(15, lambda: self._feed_scroll.verticalScrollBar().setValue(
            self._feed_scroll.verticalScrollBar().maximum()
        ))

    def clear_feed(self) -> None:
        self._streaming_label = None
        self._streaming_text = ""
        while self._feed_layout.count() > 1:
            item = self._feed_layout.takeAt(1)
            w = item.widget()
            if w is not None and w is not self._empty_hint:
                w.deleteLater()
        self._feed_layout.addWidget(self._empty_hint)
        self._empty_hint.show()

    def _bubble_max_text_w(self, chrome_px: int = 34) -> int:
        vp_w = self._feed_scroll.viewport().width() if hasattr(self, "_feed_scroll") else 0
        feed_w = vp_w if vp_w > 200 else (DOCK_W - 2 * SHEET_MARGIN_X - 42)
        return max(220, int(feed_w * 0.75) - chrome_px)

    def _fit_bubble_label(self, lbl: QLabel, text: str, max_w: int, font: QFont) -> None:
        from PySide6.QtGui import QFontMetrics
        fm = QFontMetrics(font)
        widest = max((fm.horizontalAdvance(ln) for ln in (text or "").splitlines()), default=0) + 8
        if widest <= max_w:
            lbl.setWordWrap(False)
            lbl.setMinimumWidth(0)
            lbl.setMaximumWidth(max_w)
        else:
            lbl.setWordWrap(True)
            lbl.setMinimumWidth(max_w)
            lbl.setMaximumWidth(max_w)

    def add_user_message(self, text: str, image_name: str = "") -> None:
        self._hide_empty_hint()
        self._streaming_label = None
        self._streaming_text = ""

        # Hide internal routing prefixes so chat bubbles always show clean human text
        for prefix in ("Calendar booking request:", "Draft a NEW Gmail email:", "Draft a Gmail reply:"):
            if text.startswith(prefix):
                stripped = text[len(prefix):].strip()
                if stripped:
                    text = stripped
                break

        row = QWidget()
        row.setStyleSheet("background: transparent;")
        rl = QHBoxLayout(row)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.addStretch(1)

        bubble = QFrame()
        bubble.setStyleSheet("""
            QFrame {
                background-color: rgba(255, 255, 255, 42);
                border: 1px solid rgba(255, 255, 255, 56);
                border-top-left-radius: 14px;
                border-top-right-radius: 14px;
                border-bottom-left-radius: 14px;
                border-bottom-right-radius: 4px;
            }
        """)
        bl = QHBoxLayout(bubble)
        bl.setContentsMargins(12, 8, 12, 8)
        bl.setSpacing(8)

        if image_name:
            chip = QLabel(image_name)
            chip.setStyleSheet(f"""
                QLabel {{
                    background-color: rgba(12, 13, 18, 165);
                    color: #e4e4ec;
                    border: 1px solid rgba(255, 255, 255, 38);
                    border-radius: 6px;
                    padding: 2px 7px;
                    font-family: "{CODE_FONT}", "Cascadia Mono", "Consolas";
                    font-size: 11px;
                    font-weight: 500;
                }}
            """)
            bl.addWidget(chip)

        lbl = QLabel(text)
        lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        u_font = _ui_font(13, QFont.Weight.Medium)
        lbl.setFont(u_font)
        lbl.setStyleSheet(f"""
            QLabel {{
                color: #f6f6f8;
                border: none;
                background: transparent;
                font-family: "{UI_FONT}", "Segoe UI Variable", "Segoe UI";
                font-size: 13px;
                font-weight: 500;
            }}
        """)
        chip_extra = 84 if image_name else 0
        self._fit_bubble_label(lbl, text, self._bubble_max_text_w(28 + chip_extra), u_font)
        bl.addWidget(lbl)

        rl.addWidget(bubble)
        self._feed_layout.addWidget(row)
        self._scroll_bottom()

    def begin_q_reply(self, first_chunk: str) -> None:
        import re as _re
        clean_chunk = _re.sub(r"\[[^\]]*\]\s*", "", first_chunk or "").strip()
        if not clean_chunk:
            return
        self._hide_empty_hint()
        q_font = _ui_font(13, QFont.Weight.Normal)
        if self._streaming_label is not None:
            self._streaming_text = (self._streaming_text + " " + clean_chunk).strip()
            self._streaming_label.setText(self._streaming_text)
            self._fit_bubble_label(self._streaming_label, self._streaming_text, self._bubble_max_text_w(38), q_font)
            self._scroll_bottom()
            return

        row = QWidget()
        row.setStyleSheet("background: transparent;")
        rl = QHBoxLayout(row)
        rl.setContentsMargins(0, 0, 0, 0)

        bubble = QFrame()
        bubble.setStyleSheet("""
            QFrame {
                background-color: rgba(11, 12, 17, 172);
                border: 1px solid rgba(255, 255, 255, 30);
                border-top-left-radius: 14px;
                border-top-right-radius: 14px;
                border-bottom-right-radius: 14px;
                border-bottom-left-radius: 4px;
            }
        """)
        bl = QHBoxLayout(bubble)
        bl.setContentsMargins(10, 8, 12, 8)
        bl.setSpacing(9)

        accent = QFrame()
        accent.setFixedWidth(3)
        accent.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        accent.setStyleSheet("background-color: #ff6161; border-radius: 1px; border: none;")
        bl.addWidget(accent)

        col = QVBoxLayout()
        col.setSpacing(2)
        tag = QLabel("Q")
        tag.setStyleSheet(f"""
            QLabel {{
                color: #ff8585;
                border: none;
                background: transparent;
                font-family: "{UI_FONT}", "Segoe UI Variable", "Segoe UI";
                font-size: 11px;
                font-weight: 700;
            }}
        """)
        col.addWidget(tag)

        self._streaming_text = clean_chunk
        lbl = QLabel(self._streaming_text)
        lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lbl.setFont(q_font)
        lbl.setStyleSheet(f"""
            QLabel {{
                color: #f4f4f6;
                border: none;
                background: transparent;
                font-family: "{UI_FONT}", "Segoe UI Variable", "Segoe UI";
                font-size: 13px;
            }}
        """)
        self._fit_bubble_label(lbl, self._streaming_text, self._bubble_max_text_w(38), q_font)
        col.addWidget(lbl)
        self._streaming_label = lbl

        bl.addLayout(col)
        rl.addWidget(bubble)
        rl.addStretch(1)
        self._feed_layout.addWidget(row)
        self._scroll_bottom()

    def finish_q_reply(self) -> None:
        self._streaming_label = None
        self._streaming_text = ""

    def add_command(self, cmd: str, output: str) -> None:
        self._hide_empty_hint()
        self._streaming_label = None
        self._streaming_text = ""

        card = QFrame()
        card.setStyleSheet("""
            QFrame {
                background-color: rgba(255, 255, 255, 14);
                border: 1px solid rgba(255, 255, 255, 24);
                border-radius: 10px;
            }
        """)
        cl = QHBoxLayout(card)
        cl.setContentsMargins(9, 6, 10, 6)
        cl.setSpacing(9)

        badge = QLabel(cmd)
        badge.setStyleSheet(f"""
            QLabel {{
                background-color: rgba(255, 255, 255, 28);
                color: #f4f4f6;
                border: none;
                border-radius: 5px;
                padding: 2px 7px;
                font-family: "{CODE_FONT}", "Cascadia Mono", "Consolas";
                font-size: 12px;
                font-weight: 600;
            }}
        """)
        cl.addWidget(badge, 0, Qt.AlignmentFlag.AlignTop)

        out = QLabel(output)
        out.setWordWrap(True)
        out.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        out.setStyleSheet(f"""
            QLabel {{
                color: #dcdce4;
                border: none;
                background: transparent;
                font-family: "{CODE_FONT}", "Cascadia Mono", "Consolas";
                font-size: 12px;
            }}
        """)
        cl.addWidget(out, 1)

        self._feed_layout.addWidget(card)
        self._scroll_bottom()

    # ---- Rubber-band Drag & Outside-Click Dismiss ------------------------
    def _is_cursor_over_island(self) -> bool:
        if self._island is None or not self._island.isVisible():
            return False
        return self._island.geometry().contains(QCursor.pos())

    def is_point_inside(self, global_pos: QPoint) -> bool:
        """True if global_pos lands on the visible dock sheet or Q's island."""
        if self._island is not None and self._island.isVisible():
            if self._island.geometry().contains(global_pos):
                return True
        local = self.mapFromGlobal(global_pos)
        prog = max(0.0, min(1.06, self._prog))
        sheet_w = float(DOCK_W - 2 * SHEET_MARGIN_X)
        vis_h = max(0.0, min(float(self._dock_h - 12), float(self._sheet_base_h) * prog + self._pull_y))
        sheet_rect = QRectF(float(SHEET_MARGIN_X), 0.0, sheet_w, vis_h)
        return sheet_rect.contains(QPointF(local))

    def changeEvent(self, event) -> None:
        if event.type() == QEvent.Type.ActivationChange:
            if self.isActiveWindow() and self.isVisible():
                self.on_raised()    # keep StatusIsland floating above the dock whenever dock gets focus
        super().changeEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._drag_start_y = event.globalPosition().y()
            self._pull_v = 0.0
            self._grab_handle.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._dragging and self._target > 0.5:
            raw_dy = event.globalPosition().y() - self._drag_start_y
            if raw_dy >= 0.0:
                # iOS elastic rubber-band resistance pulling further down when already open
                self._pull_y = RUBBER_MAX_PX * (1.0 - math.exp(-raw_dy / 95.0))
            else:
                self._pull_y = max(-self._sheet_base_h * 0.55, raw_dy * 0.85)
            self._sync_content_pos()
            self.update()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if self._dragging and event.button() == Qt.MouseButton.LeftButton:
            self._dragging = False
            self._grab_handle.setCursor(Qt.CursorShape.OpenHandCursor)
            raw_dy = event.globalPosition().y() - self._drag_start_y
            if raw_dy < -DRAG_CLOSE_PX:
                self.close_dock()
            else:
                self._last_t = time.monotonic()
                if not self._anim_timer.isActive():
                    self._anim_timer.start()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    # ---- Open / Close & Spring Animation ---------------------------------
    def _set_inner_visible(self, visible: bool) -> None:
        self._content.setVisible(visible)

    def open_dock(self) -> None:
        self._opened_at = time.monotonic()
        self._place()
        self.show()
        self.raise_()
        self.activateWindow()
        self.on_raised()        # Keep the real live StatusIsland floating ABOVE the dock header!
        self._set_inner_visible(True)
        if self._root_stack.currentIndex() == self._root_indices.get("tabs"):
            if self._stack.currentIndex() == 1:
                self._refresh_debug_log(force=True)
                self._log_timer.start()
            elif self._stack.currentIndex() == 2:
                self._refresh_config_info()
        elif self._root_stack.currentIndex() == self._root_indices.get("spotify"):
            self._spotify_panel.start_polling()
        elif self._root_stack.currentIndex() == self._root_indices.get("gmail"):
            self._gmail_panel.refresh(interactive=False, force=False)
        elif self._root_stack.currentIndex() == self._root_indices.get("gcal"):
            self._gcal_panel.refresh(interactive=False, force=False)
        elif self._root_stack.currentIndex() == self._root_indices.get("keys"):
            self._keys_panel.reload_keys()
        self._target = 1.0
        self._pull_y = 0.0
        self._pull_v = 0.0
        self._last_t = time.monotonic()
        if not self._anim_timer.isActive():
            self._anim_timer.start()
        self.play_sound("dropdown")
        def _after_open() -> None:
            self.on_raised()
            if self._root_stack.currentIndex() == self._root_indices.get("tabs"):
                self._input.setFocus()
        QTimer.singleShot(90, _after_open)

    def close_dock(self) -> None:
        if not self.isVisible() and self._target == 0.0:
            return
        self._dragging = False
        self._log_timer.stop()
        self._spotify_panel.stop_polling()
        self._target = 0.0
        self._last_t = time.monotonic()
        if not self._anim_timer.isActive():
            self._anim_timer.start()
        self.play_sound("dropdown", gain=0.58)
        self.closed.emit()

    def toggle_dock(self) -> None:
        if self.isVisible() and self._target > 0.5:
            self.close_dock()
        else:
            self.open_dock()

    def _sync_content_pos(self) -> None:
        base_y = -self._sheet_base_h * (1.0 - max(0.0, min(1.06, self._prog)))
        # Keep downward rubber-band gently shifting the content with the stretched sheet
        self._content.move(SHEET_MARGIN_X, int(round(base_y + max(-self._sheet_base_h, self._pull_y * 0.65))))

    def _tick(self) -> None:
        now = time.monotonic()
        dt = min(0.05, max(0.001, now - self._last_t))
        self._last_t = now

        # Main open/close spring (same lively k/c as StatusIsland)
        acc = DOCK_STIFFNESS * (self._target - self._prog) - DOCK_DAMPING * self._vel
        self._vel += acc * dt
        self._prog += self._vel * dt

        # Rubber-band return spring when not dragging
        if not self._dragging:
            pacc = DOCK_STIFFNESS * (0.0 - self._pull_y) - (DOCK_DAMPING * 0.95) * self._pull_v
            self._pull_v += pacc * dt
            self._pull_y += self._pull_v * dt
            if abs(self._pull_y) < 0.25 and abs(self._pull_v) < 0.5:
                self._pull_y = 0.0
                self._pull_v = 0.0

        settled_open = abs(self._target - self._prog) < 0.004 and abs(self._vel) < 0.01
        settled_pull = self._pull_y == 0.0 and self._pull_v == 0.0

        if settled_open:
            self._prog = self._target
            self._vel = 0.0

        if self._target == 0.0 and self._prog <= 0.01:
            self._anim_timer.stop()
            self._pull_y = 0.0
            self._pull_v = 0.0
            self._set_inner_visible(False)
            self.hide()
            return

        if settled_open and settled_pull and not self._dragging:
            self._anim_timer.stop()

        self._sync_content_pos()
        self.update()

    def paintEvent(self, event) -> None:
        if self._prog <= 0.005:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        prog = max(0.0, min(1.06, self._prog))
        sheet_w = float(DOCK_W - 2 * SHEET_MARGIN_X)
        vis_h = max(0.0, min(float(self._dock_h - 12), float(self._sheet_base_h) * prog + self._pull_y))
        alpha_mul = max(0.0, min(1.0, self._prog * 1.2))

        rect = QRectF(float(SHEET_MARGIN_X), 0.0, sheet_w, vis_h)
        path = _bottom_rounded_rect(rect, min(SHEET_RADIUS, vis_h * 0.5))

        for sx, sy, a in ((10, 14, 24), (5, 8, 36), (2, 4, 42)):
            srect = QRectF(SHEET_MARGIN_X - sx, sy * prog, sheet_w + sx * 2, vis_h + sy * 0.55)
            p.fillPath(_bottom_rounded_rect(srect, SHEET_RADIUS + sx * 0.4),
                       QColor(0, 0, 0, int(a * alpha_mul)))

        # Smoked liquid-glass body (slightly richer opacity so dock cleanly covers island underneath)
        grad = QLinearGradient(0, 0, 0, max(1.0, vis_h))
        grad.setColorAt(0.0, QColor(14, 16, 22, int(236 * alpha_mul)))
        grad.setColorAt(0.55, QColor(11, 12, 16, int(228 * alpha_mul)))
        grad.setColorAt(1.0, QColor(9, 10, 14, int(232 * alpha_mul)))
        p.fillPath(path, grad)

        p.save()
        p.setClipPath(path)
        glow = QRadialGradient(self.width() * 0.5, 24.0, 220.0)
        glow.setColorAt(0.0, QColor(255, 97, 97, int(30 * alpha_mul)))
        glow.setColorAt(1.0, QColor(255, 97, 97, 0))
        p.fillPath(path, glow)

        mg = QLinearGradient(SHEET_MARGIN_X + 64, vis_h - 1.5, SHEET_MARGIN_X + sheet_w - 64, vis_h - 1.5)
        mg.setColorAt(0.0, QColor(255, 255, 255, 0))
        mg.setColorAt(0.5, QColor(255, 255, 255, int(72 * alpha_mul)))
        mg.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.fillRect(QRectF(SHEET_MARGIN_X + 64, vis_h - 1.4, sheet_w - 128, 1.4), mg)
        p.restore()

        p.setPen(QPen(QColor(255, 255, 255, int(52 * alpha_mul)), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)


# ---- Desktop Left-Shift Hold Controller ----------------------------------
class PullLipController:
    """Polls Left Shift (zero global hooks) and reveals PullLipWindow only on the desktop."""

    def __init__(self, lip: PullLipWindow, dock: TextFeedDock, island: QWidget | None = None) -> None:
        self.lip = lip
        self.dock = dock
        self.island = island
        self.dock.set_island(island)
        self._holding = False
        self._mouse_was_down = False
        self._timer = QTimer()
        self._timer.setInterval(POLL_MS)
        self._timer.timeout.connect(self._poll)

    def start(self) -> None:
        self._timer.start()

    def stop(self) -> None:
        self._timer.stop()
        self.lip.hide_now()

    def _poll(self) -> None:
        mouse_down = _mouse_buttons_down()
        mouse_pressed = mouse_down and not self._mouse_was_down
        self._mouse_was_down = mouse_down

        if self.dock.isVisible():
            if self._holding:
                self._holding = False
                self.lip.hide_now()
            # Stay on top even if focus leaves (Alt+Tab, notifications, etc.).
            # Close ONLY on an explicit click outside the dock/island (or × / swipe up).
            if (mouse_pressed and self.dock._target > 0.5 and not self.dock._picking_file
                    and QApplication.activePopupWidget() is None
                    and (time.monotonic() - self.dock._opened_at) > 0.25):
                if not self.dock.is_point_inside(QCursor.pos()):
                    self.dock.close_dock()
            return

        down = _right_alt_down()
        if down and not self._holding:
            extra = (int(self.lip.winId()), int(self.dock.winId()))
            if self.island is not None:
                extra = extra + (int(self.island.winId()),)
            if is_on_desktop(extra):
                self._holding = True
                self.lip.set_open(True)
                if self.island is not None:
                    self.island.raise_()
        elif not down and self._holding:
            self._holding = False
            self.lip.set_open(False)


# ---- Standalone visual preview -------------------------------------------
if __name__ == "__main__":
    app = QApplication(sys.argv)
    tee = install_log_tee()
    print("[preview] text_feed standalone preview ready")
    lip = PullLipWindow(season_override="winter")
    dock = TextFeedDock(log_tee=tee)
    dock.add_command("/cost", "OpenAI $5.21 spent · ElevenLabs 9,434 left")
    dock.add_user_message("what's wrong here?", "clip.png")
    dock.begin_q_reply("Missing comma on line 42. Classic.")
    dock.finish_q_reply()
    lip.clicked.connect(dock.open_dock)
    dock.season_changed.connect(lip.set_season_override)
    ctrl = PullLipController(lip, dock)
    ctrl.start()
    dock.open_dock()
    sys.exit(app.exec())
