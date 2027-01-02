"""qsnip.py - Q-Snip DPI-exact screenshot capture + dual-mode left BasketPill.

Features:
* Works even while Q is paused or in Welcome mode (independent of island.listening).
* Triggered via:
    - Normal mode: merged left Q-Snip viewfinder slot inside StatusIsland (springs open on hover
      or stays open while 1..10 snips exist).
    - Welcome mode: left-side liquid-mitosis BasketPill (exact split_pill.py physics) appearing
      on hover over the Welcome pill or while snips exist.
    - Global Ctrl+Alt+S hotkey (immediate, zero delay).
* Capture modes:
    - Quick tap (< 0.2 s, <= 6 px move)   -> captures hovered window under cursor (Z-order EnumWindows,
                                             zero hide/processEvents re-entrancy).
    - Hold (>= 0.2 s, <= 6 px move)       -> full-monitor ripple indicator, captures full monitor.
    - Hold + drag (> 6 px)                -> hides BasketPill so content underneath is revealed,
                                             draws rounded selection rect with physical W×H badge.
* Connected action chain:
    - DPI-exact 1:1 native-pixel overlay (zero zoom, zero blur on 125%/150%/mixed scaling).
    - Immediate clipboard copy (Ctrl+V ready) + async lossless PNG save to Windows Screenshots folder.
    - Curved wiggling flight animation straight into the basket/island icon (retained ref, GC-safe).
    - On exact landing: "done" sfx + island left-edge spring recoil + emerald checkmark morph +
      count badge pop-spring + sweep-down "Saved · Copied" toast + new snip springs outward left
      pushing older snips leftward (up to 10, screen-edge clamped).
    - Hover any snip 0.5 s: high-opacity smoked preview card sweeps/fades down (glides between snips).
    - Click any snip: re-copy with spring pop + pulse + "Copied" toast.
    - Drag any snip: native image + file:// URL drag-and-drop.
    - Dismiss ×: smooth shrink/fade exit while remaining snips spring rightward to close the gap.
    - Double-click / right-click Q-Snip icon: opens Windows' native Screenshots folder.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import math
import os
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from PIL import Image
from PySide6.QtCore import QMimeData, QPoint, QPointF, QRect, QRectF, Qt, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import (
    QBrush,
    QColor,
    QConicalGradient,
    QCursor,
    QDrag,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PySide6.QtWidgets import QApplication, QWidget

import vision

try:
    import theme
except Exception:
    theme = None

try:
    from ui_fx import UI_FONT, crisp_font
except Exception:
    UI_FONT = "Google Sans"

    def crisp_font(family: str, px: int, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
        f = QFont(family)
        f.setFamilies([family, "Segoe UI Variable", "Segoe UI"])
        f.setPixelSize(px)
        f.setWeight(weight)
        return f

try:
    from island import draw_snip_glyph
except Exception:
    def draw_snip_glyph(
        p: QPainter,
        cx: float,
        cy: float,
        *,
        hover: float = 0.0,
        check_prog: float = 0.0,
        alpha: float = 1.0,
        active: bool = False,
        accent_rgb: tuple[int, int, int] = (126, 242, 166),
        icon_rgb: tuple[int, int, int] = (244, 244, 246),
    ) -> None:
        if alpha <= 0.01:
            return
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        spread = 5.4 + 1.25 * hover
        arm = 3.0 + 0.35 * hover
        p.setPen(QPen(QColor(icon_rgb[0], icon_rgb[1], icon_rgb[2], int(235 * alpha)), 1.55,
                      Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(Qt.BrushStyle.NoBrush)
        for sx in (-1.0, 1.0):
            for sy in (-1.0, 1.0):
                ex, ey = cx + sx * spread, cy + sy * spread
                p.drawLine(QPointF(ex - sx * arm, ey), QPointF(ex, ey))
                p.drawLine(QPointF(ex, ey), QPointF(ex, ey - sy * arm))
        if check_prog <= 0.01:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(accent_rgb[0] if active else icon_rgb[0],
                              accent_rgb[1] if active else icon_rgb[1],
                              accent_rgb[2] if active else icon_rgb[2], int(220 * alpha)))
            p.drawRoundedRect(QRectF(cx - 2.2, cy - 2.2, 4.4, 4.4), 1.1, 1.1)
        p.restore()


# ---- Tunables ------------------------------------------------------------
MAX_SNIPS = 10
HOLD_FULLSCREEN_S = 0.20      # hold without dragging >= 0.2s -> full monitor capture
DRAG_THRESHOLD_PX = 6.0
HOVER_ZOOM_MS = 500           # hover a snip 0.5s -> enlarged sweep-down preview
FLY_DUR_S = 0.44              # smooth wiggling flight from capture rect -> basket
BASKET_W = 44.0               # Welcome-mode split-out Q-Snip icon pill width
BASKET_GAP_ISLAND = 8.0       # gap between Normal-mode strip and island left edge
STRIP_GAP_BASKET = 7.0        # gap between snip strip and Welcome-mode basket pill
THUMB_W = 36.0                # comfortable single-snip thumbnail width
STRIP_PAD_X = 8.0             # clean inset inside curved pill endcaps
THUMB_MIN_STEP = 16.0         # compressed step when approaching 10 snips
THUMB_MAX_STEP = 42.0         # spacious step for 1-3 snips
MAX_STRIP_W_CAP = 264.0       # cap strip width (also clamped dynamically to screen left edge)
IDLE_POLL_MS = 65             # lightweight Welcome-mode hover check while hidden/idle
ACTIVE_TICK_MS = 16           # 60 Hz while splitting, animating, hovering, or holding snips
LEAVE_GRACE_S = 0.34          # grace before Welcome mitosis merges / Normal ext hover releases
DBLCLICK_MS = 220             # single-click Q-Snip vs double-click open Screenshots folder
TOP_MARGIN_PX = 10
PREVIEW_MAX_W = 420
PREVIEW_MAX_H = 300
WELCOME_BG_ALPHA = 152
WELCOME_BORDER_ALPHA = 122

# Left-side Welcome mitosis physics (1 crisp graceful overshoot, zero endless jiggle)
MITOSIS_WELCOME = {
    "stretch_dur": 0.44,
    "merge_dur": 0.36,
    "gap_px": 13.0,
    "pos_k": 230.0,
    "pos_c": 20.5,
    "snap_vel": 165.0,
    "jelly_k": 260.0,
    "jelly_c": 18.5,
    "jelly_kick": -52.0,
    "neck_ratio": 0.90,
    "neck_power": 1.16,
    "pull_strength": 0.68,
    "drop_r": 3.6,
    "drop_dur": 0.22,
}
# --------------------------------------------------------------------------

_IS_WIN = sys.platform == "win32"
if _IS_WIN:
    _user32 = ctypes.windll.user32
    _dwmapi = ctypes.windll.dwmapi
    _DWMWA_EXTENDED_FRAME_BOUNDS = 9
    _DWMWA_CLOAKED = 14
    _GWL_EXSTYLE = -20
    _WS_EX_TRANSPARENT = 0x00000020
    _WS_EX_LAYERED = 0x00080000
    _ENUM_PROC = ctypes.WINFUNCTYPE(ctypes.wintypes.BOOL, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)


def _lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def _ease_in_out_cubic(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 4.0 * t * t * t if t < 0.5 else 1.0 - ((-2.0 * t + 2.0) ** 3) * 0.5


def _ease_out_cubic(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 1.0 - (1.0 - t) ** 3


def _ease_out_back(t: float) -> float:
    t = max(0.0, min(1.0, t))
    c1 = 1.45
    c3 = c1 + 1.0
    return 1.0 + c3 * ((t - 1.0) ** 3) + c1 * ((t - 1.0) ** 2)


def _theme_rgb(key: str, fallback: tuple[int, int, int]) -> tuple[int, int, int]:
    if theme is not None:
        try:
            c = theme.color(key)
            return int(c[0]), int(c[1]), int(c[2])
        except Exception:
            pass
    return fallback


def _surface_rgba() -> tuple[int, int, int, int]:
    if theme is not None:
        try:
            c = theme.surface_rgba()
            return int(c[0]), int(c[1]), int(c[2]), int(c[3])
        except Exception:
            pass
    return (16, 17, 23, 212)


def _border_rgba() -> tuple[int, int, int, int]:
    if theme is not None:
        try:
            c = theme.border_rgba()
            return int(c[0]), int(c[1]), int(c[2]), int(c[3])
        except Exception:
            pass
    return (255, 255, 255, 48)


def _virtual_qt_geometry() -> QRect:
    screens = QGuiApplication.screens()
    if not screens:
        return QRect(0, 0, 1920, 1080)
    v = screens[0].geometry()
    for s in screens[1:]:
        v = v.united(s.geometry())
    return v


def _grab_virtual_screen_pil() -> tuple[Image.Image, QRect]:
    """Capture the entire virtual desktop losslessly in physical screen pixels."""
    import mss
    cls = getattr(mss, "MSS", None) or mss.mss
    with cls() as sct:
        mon = sct.monitors[0]
        shot = sct.grab(mon)
        img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
        return img, QRect(int(mon["left"]), int(mon["top"]), int(mon["width"]), int(mon["height"]))


def _map_qt_to_phys_box(
    qt_rect: QRect,
    virt_qt: QRect,
    img_size: tuple[int, int],
) -> tuple[int, int, int, int]:
    """Convert a Qt logical global QRect to an exclusive PIL crop box (l, t, r, b) in `img_size`."""
    iw, ih = img_size
    sx = iw / float(max(1, virt_qt.width()))
    sy = ih / float(max(1, virt_qt.height()))
    l = int(round((qt_rect.x() - virt_qt.x()) * sx))
    t = int(round((qt_rect.y() - virt_qt.y()) * sy))
    r = int(round((qt_rect.x() + qt_rect.width() - virt_qt.x()) * sx))
    b = int(round((qt_rect.y() + qt_rect.height() - virt_qt.y()) * sy))
    l = max(0, min(iw, l))
    t = max(0, min(ih, t))
    r = max(0, min(iw, r))
    b = max(0, min(ih, b))
    return l, t, r, b


def _phys_rect_to_qt(phys_r: QRect, virt_qt: QRect, phys_virt: QRect) -> QRect:
    """Convert a Win32 physical QRect back to Qt logical global coordinates."""
    sx = float(max(1, phys_virt.width())) / float(max(1, virt_qt.width()))
    sy = float(max(1, phys_virt.height())) / float(max(1, virt_qt.height()))
    x = virt_qt.x() + int(round((phys_r.x() - phys_virt.x()) / sx))
    y = virt_qt.y() + int(round((phys_r.y() - phys_virt.y()) / sy))
    w = max(1, int(round(phys_r.width() / sx)))
    h = max(1, int(round(phys_r.height() / sy)))
    return QRect(x, y, w, h)


def _win32_window_rect(hwnd: int) -> QRect | None:
    rect = ctypes.wintypes.RECT()
    hr = _dwmapi.DwmGetWindowAttribute(
        ctypes.wintypes.HWND(hwnd),
        _DWMWA_EXTENDED_FRAME_BOUNDS,
        ctypes.byref(rect),
        ctypes.sizeof(rect),
    )
    if hr != 0:
        if not _user32.GetWindowRect(ctypes.wintypes.HWND(hwnd), ctypes.byref(rect)):
            return None
    w = int(rect.right - rect.left)
    h = int(rect.bottom - rect.top)
    if w < 32 or h < 32:
        return None
    return QRect(int(rect.left), int(rect.top), w, h)


def _window_rect_under_cursor_phys(skip_hwnds: set[int] | None = None) -> QRect | None:
    """Walk top-level windows in Z-order via EnumWindows (no hide() or processEvents() needed!).
    Returns physical screen QRect matching mss coordinates, or None if on bare desktop."""
    if not _IS_WIN:
        return None
    pt = ctypes.wintypes.POINT()
    if not _user32.GetCursorPos(ctypes.byref(pt)):
        return None
    cx, cy = int(pt.x), int(pt.y)
    skip = skip_hwnds or set()
    found: list[QRect] = []
    cls_buf = ctypes.create_unicode_buffer(64)

    def _cb(hwnd, _lparam) -> bool:
        h = int(hwnd or 0)
        if not h or h in skip:
            return True
        if not _user32.IsWindowVisible(hwnd) or _user32.IsIconic(hwnd):
            return True
        cloaked = ctypes.wintypes.DWORD(0)
        if _dwmapi.DwmGetWindowAttribute(hwnd, _DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked)) == 0:
            if cloaked.value:
                return True
        exstyle = int(_user32.GetWindowLongW(hwnd, _GWL_EXSTYLE))
        if (exstyle & _WS_EX_LAYERED) and (exstyle & _WS_EX_TRANSPARENT):
            return True
        _user32.GetClassNameW(hwnd, cls_buf, 64)
        cname = cls_buf.value
        if cname in ("Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"):
            return True
        wr = _win32_window_rect(h)
        if wr is not None and wr.contains(cx, cy):
            found.append(wr)
            return False  # topmost matching window wins
        return True

    try:
        _user32.EnumWindows(_ENUM_PROC(_cb), 0)
    except Exception:
        return None
    return found[0] if found else None


def _pil_to_qimage(img: Image.Image) -> QImage:
    rgba = img.convert("RGBA")
    data = rgba.tobytes("raw", "RGBA")
    qimg = QImage(data, rgba.width, rgba.height, rgba.width * 4, QImage.Format.Format_RGBA8888)
    return qimg.copy()


def _draw_cover_pixmap(p: QPainter, target: QRectF, pix: QPixmap) -> None:
    """Draw `pix` filling `target` with exact aspect-ratio preservation (center-cropped, zero stretch)."""
    if pix.isNull() or target.width() <= 0 or target.height() <= 0:
        return
    pw, ph = float(pix.width()), float(pix.height())
    tw, th = target.width(), target.height()
    t_ar = tw / max(1e-6, th)
    p_ar = pw / max(1e-6, ph)
    if p_ar > t_ar:
        sw = ph * t_ar
        sx = (pw - sw) * 0.5
        src = QRectF(sx, 0.0, sw, ph)
    else:
        sh = pw / t_ar
        sy = (ph - sh) * 0.5
        src = QRectF(0.0, sy, pw, sh)
    p.drawPixmap(target, pix, src)


def _open_screenshots_folder() -> None:
    folder = vision.windows_screenshots_dir()
    try:
        folder.mkdir(parents=True, exist_ok=True)
        if _IS_WIN:
            os.startfile(str(folder))
    except Exception as exc:
        print(f"[qsnip] could not open Screenshots folder: {exc!r}")


@dataclass
class SnipItem:
    id: int
    pil_img: Image.Image
    qimage: QImage
    thumb: QPixmap
    width: int
    height: int
    path: Path | None = None
    cur_x: float = 0.0
    cur_scale: float = 0.35
    scale_v: float = 0.0
    x_v: float = 0.0
    alpha: float = 1.0
    pulse: float = 1.0
    revealed: bool = False
    exiting: bool = False
    exit_t: float = 0.0
    created_at: float = field(default_factory=time.monotonic)


# ---- Crisp Floating Feedback Toast Pill ----------------------------------
class _BasketToastPopup(QWidget):
    """High-contrast sweep-down feedback pill right beneath the basket icon or clicked snip."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._text = ""
        self._accent = QColor("#7EF2A6")
        self._phase = "hidden"  # hidden | in | hold | out
        self._t0 = 0.0
        self._hold_s = 1.45
        self._anchor = QPoint()
        self._base_y = 0
        flags = (
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowTransparentForInput
        )
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)

    def show_message(self, text: str, anchor_global: QPoint, *, accent_hex: str = "#7EF2A6", hold_s: float = 1.45) -> None:
        self._text = text
        self._accent = QColor(accent_hex)
        self._hold_s = max(0.7, hold_s)
        self._anchor = QPoint(anchor_global)

        f = crisp_font(UI_FONT, 11, QFont.Weight.DemiBold)
        fm = QFontMetrics(f)
        pw = max(92, fm.horizontalAdvance(text) + 48)
        ph = 30

        scr = QGuiApplication.screenAt(anchor_global) or QGuiApplication.primaryScreen()
        sg = scr.availableGeometry() if scr is not None else QRect(0, 0, 1920, 1080)
        x = max(sg.left() + 8, min(sg.right() - pw - 8, anchor_global.x() - pw // 2))
        y = max(sg.top() + 8, min(sg.bottom() - ph - 8, anchor_global.y() + 8))
        self._base_y = y
        self.setGeometry(x, y - 8, pw, ph)
        self._phase = "in"
        self._t0 = time.monotonic()
        self.setWindowOpacity(0.0)
        self.show()
        self.raise_()
        if not self._timer.isActive():
            self._timer.start()
        self.update()

    def _tick(self) -> None:
        el = time.monotonic() - self._t0
        if self._phase == "in":
            u = min(1.0, el / 0.18)
            e = _ease_out_back(u)
            self.setWindowOpacity(min(1.0, _ease_out_cubic(u)))
            self.move(self.x(), int(round(self._base_y - 8.0 * (1.0 - e))))
            if u >= 1.0:
                self._phase = "hold"
                self._t0 = time.monotonic()
        elif self._phase == "hold":
            if el >= self._hold_s:
                self._phase = "out"
                self._t0 = time.monotonic()
        elif self._phase == "out":
            u = min(1.0, el / 0.22)
            e = _ease_in_out_cubic(u)
            self.setWindowOpacity(max(0.0, 1.0 - e))
            self.move(self.x(), int(round(self._base_y - 6.0 * e)))
            if u >= 1.0:
                self._phase = "hidden"
                self._timer.stop()
                self.hide()
        self.update()

    def hide_now(self) -> None:
        self._phase = "hidden"
        self._timer.stop()
        self.hide()

    def paintEvent(self, event) -> None:
        if self._phase == "hidden" or not self._text:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        r = QRectF(2.0, 2.0, float(self.width()) - 4.0, float(self.height()) - 4.0)
        rad = r.height() * 0.5
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(0, 0, 0, 92))
        p.drawRoundedRect(r.adjusted(-0.5, 1.2, 0.5, 2.0), rad + 0.5, rad + 0.5)
        p.setBrush(QColor(12, 13, 19, 248))
        p.setPen(QPen(QColor(self._accent.red(), self._accent.green(), self._accent.blue(), 135), 1.1))
        p.drawRoundedRect(r, rad, rad)

        # Tiny crisp checkmark inside dot circle
        dcx, dcy = r.left() + 13.0, r.center().y()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(self._accent.red(), self._accent.green(), self._accent.blue(), 46))
        p.drawEllipse(QPointF(dcx, dcy), 6.2, 6.2)
        ck = QPainterPath(QPointF(dcx - 2.8, dcy + 0.2))
        ck.lineTo(QPointF(dcx - 0.8, dcy + 2.2))
        ck.lineTo(QPointF(dcx + 3.0, dcy - 2.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(self._accent, 1.55, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.drawPath(ck)

        p.setFont(crisp_font(UI_FONT, 11, QFont.Weight.DemiBold))
        p.setPen(QColor(246, 247, 252))
        p.drawText(
            QRectF(r.left() + 25.0, r.top(), r.width() - 36.0, r.height()),
            int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
            self._text,
        )


# ---- Enlarged High-Opacity Sweep-Down Hover Preview Card -----------------
class _SnipPreviewPopup(QWidget):
    """High-opacity smoked preview card with smooth sweep-down fade-in, fade-up exit, and slide glide."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._item: SnipItem | None = None
        self._scaled = QPixmap()
        self._phase = "hidden"  # hidden | in | open | out
        self._anim_t = 0.0
        self._last_t = time.monotonic()
        self._cur_x = 0.0
        self._target_x = 0.0
        self._base_y = 0.0
        self._opacity = 0.0
        self._scale = 0.90
        self._dy = -14.0
        flags = (
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowTransparentForInput
        )
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)

    def _compute_target_rect(self, item: SnipItem, anchor_global: QPoint) -> tuple[int, int, int, int]:
        pix = QPixmap.fromImage(item.qimage)
        self._scaled = pix.scaled(
            PREVIEW_MAX_W, PREVIEW_MAX_H,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        pw = max(190, self._scaled.width() + 24)
        ph = self._scaled.height() + 46
        scr = QGuiApplication.screenAt(anchor_global) or QGuiApplication.primaryScreen()
        sg = scr.availableGeometry() if scr is not None else QRect(0, 0, 1920, 1080)
        x = max(sg.left() + 8, min(sg.right() - pw - 8, anchor_global.x() - pw // 2))
        y = max(sg.top() + 8, min(sg.bottom() - ph - 8, anchor_global.y() + 10))
        return x, y, pw, ph

    def show_for(self, item: SnipItem, anchor_global: QPoint) -> None:
        was_visible = self.isVisible() and self._phase in ("in", "open")
        self._item = item
        tx, ty, pw, ph = self._compute_target_rect(item, anchor_global)
        self._target_x = float(tx)
        self._base_y = float(ty)
        self.resize(pw, ph)

        if was_visible:
            # Smooth horizontal slide between adjacent snips (no flicker-close/reopen!)
            self._phase = "open"
            self._opacity = 1.0
            self._scale = 1.0
            self._dy = 0.0
            self.setWindowOpacity(1.0)
        else:
            self._cur_x = float(tx)
            self._phase = "in"
            self._anim_t = 0.0
            self._opacity = 0.0
            self._scale = 0.91
            self._dy = -14.0
            self.setWindowOpacity(0.0)
            self.move(tx, int(round(ty + self._dy)))
            self.show()
            self.raise_()
        self._last_t = time.monotonic()
        if not self._timer.isActive():
            self._timer.start()
        self.update()

    def hide_animated(self) -> None:
        if self._phase in ("hidden", "out") or not self.isVisible():
            return
        self._phase = "out"
        self._anim_t = 0.0
        self._last_t = time.monotonic()
        if not self._timer.isActive():
            self._timer.start()

    def hide_immediate(self) -> None:
        self._phase = "hidden"
        self._timer.stop()
        self.hide()

    def _tick(self) -> None:
        now = time.monotonic()
        dt = max(0.004, min(0.045, now - self._last_t))
        self._last_t = now
        self._cur_x += (self._target_x - self._cur_x) * min(1.0, dt * 18.0)

        if self._phase == "in":
            self._anim_t = min(1.0, self._anim_t + dt / 0.22)
            e_op = _ease_out_cubic(min(1.0, self._anim_t * 1.15))
            e_mv = _ease_out_back(self._anim_t)
            self._opacity = e_op
            self._scale = 0.91 + 0.09 * e_mv
            self._dy = -14.0 * (1.0 - e_mv)
            self.setWindowOpacity(self._opacity)
            self.move(int(round(self._cur_x)), int(round(self._base_y + self._dy)))
            if self._anim_t >= 1.0:
                self._phase = "open"
                self._opacity = 1.0
                self._scale = 1.0
                self._dy = 0.0
                self.setWindowOpacity(1.0)
        elif self._phase == "open":
            if abs(self._target_x - self._cur_x) > 0.35:
                self.move(int(round(self._cur_x)), int(round(self._base_y)))
            else:
                self._cur_x = self._target_x
                self.move(int(round(self._cur_x)), int(round(self._base_y)))
                self._timer.stop()
        elif self._phase == "out":
            self._anim_t = min(1.0, self._anim_t + dt / 0.14)
            e = _ease_in_out_cubic(self._anim_t)
            self._opacity = max(0.0, 1.0 - e)
            self._scale = 1.0 - 0.06 * e
            self._dy = -9.0 * e
            self.setWindowOpacity(self._opacity)
            self.move(int(round(self._cur_x)), int(round(self._base_y + self._dy)))
            if self._anim_t >= 1.0:
                self._phase = "hidden"
                self._timer.stop()
                self.hide()
                return
        self.update()

    def paintEvent(self, event) -> None:
        if self._item is None or self._scaled.isNull():
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        # Top-anchored subtle scale transform for physical sweep-down feel
        p.save()
        p.translate(self.width() * 0.5, 4.0)
        p.scale(self._scale, self._scale)
        p.translate(-self.width() * 0.5, -4.0)

        rect = QRectF(4.0, 4.0, float(self.width()) - 8.0, float(self.height()) - 8.0)

        # Deep crisp drop shadow so preview pops cleanly over bright or busy apps
        p.setPen(Qt.PenStyle.NoPen)
        for dy, al, pad in ((5.0, 56, 2.0), (2.5, 78, 0.5)):
            p.setBrush(QColor(0, 0, 0, al))
            p.drawRoundedRect(rect.adjusted(-pad, dy - 1.0, pad, dy + 1.0), 15.0 + pad, 15.0 + pad)

        # High-opacity smoked glass backing (99% opaque so screenshots read at crystal clarity!)
        bg = QLinearGradient(rect.topLeft(), rect.bottomLeft())
        bg.setColorAt(0.0, QColor(17, 18, 25, 252))
        bg.setColorAt(1.0, QColor(10, 11, 16, 254))
        p.setBrush(bg)
        p.setPen(QPen(QColor(255, 255, 255, 68), 1.15))
        p.drawRoundedRect(rect, 14.0, 14.0)

        # Screenshot image framed inside subtle dark matte
        ix = (self.width() - self._scaled.width()) * 0.5
        img_rect = QRectF(ix, 12.0, float(self._scaled.width()), float(self._scaled.height()))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(6, 7, 10, 255))
        p.drawRoundedRect(img_rect.adjusted(-1, -1, 1, 1), 9.0, 9.0)
        clip = QPainterPath()
        clip.addRoundedRect(img_rect, 8.0, 8.0)
        p.save()
        p.setClipPath(clip)
        p.drawPixmap(img_rect.topLeft(), self._scaled)
        p.restore()
        p.setPen(QPen(QColor(255, 255, 255, 42), 0.95))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(img_rect, 8.0, 8.0)

        # Metadata footer
        p.setFont(crisp_font(UI_FONT, 10, QFont.Weight.Medium))
        p.setPen(QColor(224, 228, 240, 232))
        meta = f"{self._item.width} × {self._item.height}  ·  Click copy  ·  Drag drop"
        p.drawText(
            QRectF(12.0, float(self.height()) - 28.0, float(self.width()) - 24.0, 20.0),
            int(Qt.AlignmentFlag.AlignCenter),
            meta,
        )
        p.restore()


# ---- Smooth Wiggling Flight Animation (GC-Safe!) -------------------------
class _FlyingSnipOverlay(QWidget):
    """Flies the newly captured screenshot along a smooth wiggling arc straight into the basket icon."""

    landed = Signal(int)

    def __init__(self, item_id: int, pix: QPixmap, src_global: QRect, dst_global: QRectF, parent=None) -> None:
        super().__init__(parent)
        self._item_id = item_id
        self._pix = pix
        self._src = QRectF(src_global)
        self._dst = QRectF(dst_global)
        self._t0 = time.monotonic()
        self._u = 0.0

        union = self._src.toAlignedRect().united(self._dst.toAlignedRect()).adjusted(-60, -60, 60, 60)
        self._geo = union
        flags = (
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowTransparentForInput
        )
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setGeometry(union)

        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)

    def start(self) -> None:
        self._t0 = time.monotonic()
        self.show()
        self.raise_()
        self._timer.start()

    def stop_now(self) -> None:
        self._timer.stop()
        self.hide()

    def _tick(self) -> None:
        self._u = min(1.0, (time.monotonic() - self._t0) / FLY_DUR_S)
        if self._u >= 1.0:
            self._timer.stop()
            self.hide()
            self.landed.emit(self._item_id)
            return
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        u = self._u
        ease = 1.0 - (1.0 - u) ** 3.2
        ox, oy = float(self._geo.x()), float(self._geo.y())
        sx, sy = self._src.center().x() - ox, self._src.center().y() - oy
        dx, dy = self._dst.center().x() - ox, self._dst.center().y() - oy

        cx = sx + (dx - sx) * ease + math.sin(u * math.pi) * 18.0
        cy = sy + (dy - sy) * ease - math.sin(u * math.pi) * 28.0
        wiggle_deg = math.sin(u * math.pi * 3.4) * (1.0 - u) * 8.6

        w = self._src.width() + (self._dst.width() - self._src.width()) * ease
        h = self._src.height() + (self._dst.height() - self._src.height()) * ease
        rad = 10.0 + (min(w, h) * 0.30 - 10.0) * ease
        r = QRectF(-w * 0.5, -h * 0.5, w, h)

        p.save()
        p.translate(cx, cy)
        p.rotate(wiggle_deg)
        p.setOpacity(max(0.32, 1.0 - max(0.0, (u - 0.80) / 0.20) * 0.45))

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(0, 0, 0, int(72 * (1.0 - u * 0.45))))
        p.drawRoundedRect(r.adjusted(-2, 1.5, 2, 4.5), rad + 2, rad + 2)

        clip = QPainterPath()
        clip.addRoundedRect(r, rad, rad)
        p.save()
        p.setClipPath(clip)
        _draw_cover_pixmap(p, r, self._pix)
        p.restore()

        p.setPen(QPen(QColor(255, 255, 255, int(210 * (1.0 - u * 0.30))), 1.55))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(r, rad, rad)
        p.restore()


# ---- Dual-Mode Spring-Animated Left BasketPill ---------------------------
class BasketPill(QWidget):
    """Dual-mode Q-Snip companion docked on the LEFT edge of StatusIsland:
    * Normal mode: basket icon lives merged INSIDE StatusIsland; BasketPill renders ONLY the
      stacked snip strip extending leftward up to 10 snips (hidden & idle timer stopped when empty).
    * Welcome mode: BasketPill performs the exact split_pill.py liquid-mitosis animation on the
      LEFT of the Welcome pill on hover (or while snips exist / feedback plays), keeping the
      modern Q-Snip viewfinder pill + optional leftward snip strip matched in liquid glass.
    """

    snip_copied = Signal(str)
    snip_requested = Signal()

    def __init__(self, island, parent=None) -> None:
        super().__init__(parent)
        self._island = island
        self.play_sound: Callable[[str], None] = lambda _name: None
        self.on_ephemeral_show: Callable[[QWidget], None] | None = None

        self._items: list[SnipItem] = []
        self._exiting: list[SnipItem] = []
        self._active_flights: list[_FlyingSnipOverlay] = []
        self._next_id = 1

        # Hover & interaction state
        self._hovered_idx = -1
        self._hovered_basket = False
        self._hover_close_idx = -1
        self._press_idx = -1
        self._press_basket = False
        self._press_pos = QPoint()
        self._drag_started = False
        self._hidden_for_drag = False
        self._ext_hover_reported = False

        # Spring & mitosis state (Welcome-mode left split pill)
        self._t0 = time.monotonic()
        self._last_t = self._t0
        self._phase = "hidden"      # hidden | stretching | settled | merging
        self._phase_t = 0.0
        self._offset_x = 0.0        # leftward displacement from Welcome pill left edge (>= 0 outward left)
        self._offset_v = 0.0
        self._jelly_x = 0.0
        self._jelly_v = 0.0
        self._pull_x = 0.0
        self._pull_target = 0.0
        self._pull_v = 0.0
        self._grow_t = 0.0
        self._shell_alpha = 0.0
        self._icon_alpha = 0.0
        self._has_bridge = False
        self._bridge_pinch = 0.0
        self._drop_age = 99.0
        self._drop_x = 0.0
        # Distinct directional liquid-droplet splatter burst on Welcome mitosis snap (separate from island cursor swirl)
        self._mitosis_sparks: list[list[float]] = []   # [x, y, vx, vy, r, age, life, is_mint]
        self._cur_h = 34.0
        self._cur_strip_w = 0.0
        self._strip_w_v = 0.0
        self._welcome_blend = 0.0
        self._basket_hover_t = 0.0
        self._basket_pulse = 1.0
        self._check_t0: float | None = None
        self._badge_pop = 1.0
        self._badge_pop_v = 0.0
        self._welcome_hover_leave_at: float | None = None
        self._feedback_hold_until = 0.0

        # Track anchor for clean geometry
        self._isl_left = 0.0
        self._isl_base_left = 0.0
        self._isl_top = float(TOP_MARGIN_PX)
        self._isl_h = 34.0
        self._isl_w = 240.0
        self._isl_vis = False
        self._isl_wb = 0.0
        self._isl_snip_cx = 0.0
        self._isl_snip_cy = 0.0
        self._edge_pad = 40.0       # right-side overlap margin inside BasketPill canvas so bridge welds onto island

        # Popups & timers
        self._preview = _SnipPreviewPopup()
        self._toast = _BasketToastPopup()
        self._hover_timer = QTimer(self)
        self._hover_timer.setSingleShot(True)
        self._hover_timer.setInterval(HOVER_ZOOM_MS)
        self._hover_timer.timeout.connect(self._show_hovered_preview)

        self._click_timer = QTimer(self)
        self._click_timer.setSingleShot(True)
        self._click_timer.timeout.connect(self.snip_requested.emit)

        flags = Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setMouseTracking(True)
        self.setAcceptDrops(False)

        self._timer = QTimer(self)
        self._timer.setInterval(IDLE_POLL_MS)
        self._timer.timeout.connect(self._tick)

        if hasattr(self._island, "snip_hover_changed"):
            self._island.snip_hover_changed.connect(self._wake_timer)

        self._read_anchor()
        self._timer.start()

    # ---- Anchor & Mode Helpers -------------------------------------------
    def _read_anchor(self) -> None:
        if hasattr(self._island, "snip_anchor_state"):
            st = self._island.snip_anchor_state()
            (
                self._isl_left,
                self._isl_top,
                self._isl_h,
                self._isl_vis,
                self._isl_wb,
                self._isl_w,
                self._isl_snip_cx,
                self._isl_snip_cy,
            ) = st[:8]
            self._isl_base_left = float(st[8]) if len(st) >= 9 else self._isl_left
        elif hasattr(self._island, "left_pill_anchor"):
            self._isl_left, self._isl_top, self._isl_h, self._isl_vis = self._island.left_pill_anchor()
            self._isl_base_left = self._isl_left
            self._isl_wb = 0.0
            self._isl_w = 240.0
            self._isl_snip_cx = self._isl_left - 20.0
            self._isl_snip_cy = self._isl_top + self._isl_h * 0.5
        else:
            scr = QGuiApplication.primaryScreen()
            sg = scr.availableGeometry() if scr is not None else QRect(0, 0, 1920, 1080)
            self._isl_left = sg.center().x() - 120.0
            self._isl_base_left = self._isl_left
            self._isl_top = sg.top() + TOP_MARGIN_PX
            self._isl_h = 34.0
            self._isl_vis = True
            self._isl_wb = 0.0
            self._isl_w = 240.0
            self._isl_snip_cx = self._isl_left + 18.0
            self._isl_snip_cy = self._isl_top + 17.0

    def _wake_timer(self, *_) -> None:
        if self._timer.interval() != ACTIVE_TICK_MS:
            self._timer.setInterval(ACTIVE_TICK_MS)
        self._last_t = time.monotonic()
        if not self._timer.isActive():
            self._timer.start()

    def _set_island_left_pull(self, val: float) -> None:
        if hasattr(self._island, "set_left_mitosis_pull"):
            self._island.set_left_mitosis_pull(val)

    def _set_ext_hover(self, active: bool) -> None:
        if active != self._ext_hover_reported:
            self._ext_hover_reported = active
            if hasattr(self._island, "set_snip_external_hover"):
                self._island.set_snip_external_hover(active)

    def _is_welcome(self) -> bool:
        return self._isl_wb >= 0.45

    def _strip_max_width(self, basket_space: float) -> float:
        scr = QGuiApplication.screenAt(QPoint(int(self._isl_left), int(self._isl_top + 10))) or QGuiApplication.primaryScreen()
        scr_left = float(scr.availableGeometry().left()) if scr is not None else 0.0
        avail = self._isl_left - scr_left - basket_space - 24.0
        return max(92.0, min(MAX_STRIP_W_CAP, avail))

    def _visible_items(self) -> list[SnipItem]:
        return [it for it in self._items if it.revealed]

    def _strip_layout(self, basket_space: float = 0.0) -> tuple[float, float]:
        vis_n = len(self._visible_items())
        if vis_n == 0:
            return 0.0, 0.0
        max_sw = self._strip_max_width(basket_space)
        if vis_n == 1:
            return THUMB_W + STRIP_PAD_X * 2.0, THUMB_MAX_STEP
        raw_step = (max_sw - THUMB_W - STRIP_PAD_X * 2.0) / float(vis_n - 1)
        step = max(THUMB_MIN_STEP, min(THUMB_MAX_STEP, raw_step))
        strip_w = THUMB_W + step * float(vis_n - 1) + STRIP_PAD_X * 2.0
        return strip_w, step

    def _island_edge_local(self) -> float:
        """Local X inside BasketPill representing StatusIsland's live left edge (tracks pull without shaking the OS window!)."""
        return (float(self.width()) - self._edge_pad) + (self._isl_left - self._isl_base_left)

    def _basket_rect_local(self) -> QRectF:
        """Local rect of the Welcome-mode liquid-glass Q-Snip icon pill."""
        if not self._is_welcome() and self._welcome_blend < 0.08:
            return QRectF()
        h = self._cur_h
        draw_w = _lerp(h * 0.92, BASKET_W, self._grow_t)
        jx = max(-7.0, min(7.0, self._jelly_x))
        jy = -jx * 0.50
        pw = max(h * 0.80, draw_w + jx)
        ph = max(26.0, h + jy)
        cy = float(self.height()) * 0.5
        right_x = self._island_edge_local() - self._offset_x + jx * 0.30
        return QRectF(right_x - pw, cy - ph * 0.5, pw, ph)

    def _strip_rect_local(self) -> QRectF:
        sw = self._cur_strip_w
        if sw <= 2.0:
            return QRectF()
        cy = float(self.height()) * 0.5
        sh = self._cur_h
        if self._is_welcome() or self._welcome_blend > 0.35:
            br = self._basket_rect_local()
            anchor_r = (br.left() - STRIP_GAP_BASKET) if not br.isEmpty() else (self._island_edge_local() - BASKET_GAP_ISLAND)
        else:
            anchor_r = self._island_edge_local() - BASKET_GAP_ISLAND
        return QRectF(anchor_r - sw, cy - sh * 0.5, sw, sh)

    def _target_item_x(self, vis_idx: int, vis_n: int, strip: QRectF, step: float) -> float:
        """Newest item sits rightmost closest to island/basket; older items push leftward."""
        return strip.right() - STRIP_PAD_X - THUMB_W - float(vis_n - 1 - vis_idx) * step

    def basket_landing_global(self) -> QRectF:
        """Exact global rect where flying screenshots land (merged island icon OR Welcome split pill)."""
        self._read_anchor()
        if not self._is_welcome():
            d = 28.0
            return QRectF(self._isl_snip_cx - d * 0.5, self._isl_snip_cy - d * 0.5, d, d)
        if self.isVisible():
            br = self._basket_rect_local()
            if not br.isEmpty():
                return QRectF(self.x() + br.x(), self.y() + br.y(), br.width(), br.height())
        cy = self._isl_top + self._isl_h * 0.5
        return QRectF(self._isl_left - MITOSIS_WELCOME["gap_px"] - BASKET_W, cy - self._isl_h * 0.5, BASKET_W, self._isl_h)

    def set_hidden_for_drag(self, hide_it: bool) -> None:
        self._hidden_for_drag = bool(hide_it)
        if hide_it:
            self._hover_timer.stop()
            self._preview.hide_immediate()
            self._toast.hide_now()
            self.hide()
        else:
            self._wake_timer()
            self._sync_geometry()
            if self._should_be_visible():
                self.show()
                self.raise_()

    def _should_be_visible(self) -> bool:
        if self._hidden_for_drag or not self._isl_vis:
            return False
        if self._is_welcome():
            return self._phase != "hidden"
        return bool(self._visible_items() or self._exiting or self._cur_strip_w > 1.5)

    def _sync_geometry(self) -> None:
        if self._hidden_for_drag or not self._isl_vis:
            return
        h_int = max(28, int(round(self._cur_h)))
        win_h = h_int + 24
        max_strip = self._strip_max_width(BASKET_W + 22.0)
        left_content = max_strip + (BASKET_W + 30.0 if (self._is_welcome() or self._welcome_blend > 0.05) else 20.0)
        win_w = int(math.ceil(left_content + self._edge_pad))
        # Anchor window geometry to UN-PULLED base_left so mitosis recoil never shakes the OS window!
        x = int(round(self._isl_base_left + self._edge_pad - win_w))
        y = int(round(self._isl_top + (self._isl_h - win_h) * 0.5))
        if self.geometry() != QRect(x, y, win_w, win_h):
            self.setGeometry(x, y, win_w, win_h)

    # ---- Public API ------------------------------------------------------
    @Slot()
    def open_screenshots_folder(self) -> None:
        _open_screenshots_folder()
        self._basket_pulse = 0.0
        self._badge_pop = 1.25
        anchor = self._toast_anchor_for_basket()
        self._toast.show_message("Screenshots", anchor, accent_hex="#9CC7FF", hold_s=1.2)
        self._wake_timer()
        self.update()

    def _toast_anchor_for_basket(self) -> QPoint:
        self._read_anchor()
        if not self._is_welcome():
            return QPoint(int(round(self._isl_snip_cx)), int(round(self._isl_top + self._isl_h)))
        br = self._basket_rect_local()
        if self.isVisible() and not br.isEmpty():
            return self.mapToGlobal(QPoint(int(round(br.center().x())), int(round(br.bottom()))))
        return QPoint(int(round(self._isl_left - 28.0)), int(round(self._isl_top + self._isl_h)))

    def add_snip(self, pil_img: Image.Image, src_global: QRect, *, play_flight: bool = True) -> SnipItem:
        qimg = _pil_to_qimage(pil_img)
        pix = QPixmap.fromImage(qimg)
        thumb = pix.scaled(
            int(THUMB_W * 2.5), int(max(32, self._cur_h) * 2.5),
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation,
        )
        item = SnipItem(
            id=self._next_id,
            pil_img=pil_img,
            qimage=qimg,
            thumb=thumb,
            width=pil_img.width,
            height=pil_img.height,
            cur_scale=0.32,
            alpha=(0.0 if play_flight else 1.0),
            pulse=0.0,
            revealed=(not play_flight),
        )
        self._next_id += 1
        self._items.append(item)
        while len(self._items) > MAX_SNIPS:
            self._items.pop(0)

        # Immediately copy to Windows clipboard so Ctrl+V works right away.
        QGuiApplication.clipboard().setImage(qimg)

        # Save lossless PNG into Windows' native Screenshots folder off the GUI thread.
        def _save_worker() -> None:
            try:
                saved = vision.save_crop_png(pil_img)
                item.path = Path(saved)
                print(f"[qsnip] saved: {saved}")
            except Exception as exc:
                print(f"[qsnip] save failed: {exc!r}")

        threading.Thread(target=_save_worker, name=f"qsnip-save-{item.id}", daemon=True).start()

        self._read_anchor()
        self._feedback_hold_until = time.monotonic() + 2.2
        if self._is_welcome() and self._phase in ("hidden", "merging"):
            self._start_mitosis_open()
        self._wake_timer()
        self._sync_geometry()

        self.play_sound("circle")

        if play_flight and self._isl_vis:
            dst = self.basket_landing_global()
            fly = _FlyingSnipOverlay(item.id, pix, src_global, dst)
            if self.on_ephemeral_show is not None:
                try:
                    self.on_ephemeral_show(fly)
                except Exception:
                    pass
            fly.landed.connect(self._on_snip_landed)
            self._active_flights.append(fly)
            fly.start()
        else:
            self._on_snip_landed(item.id)
        return item

    def _on_snip_landed(self, item_id: int) -> None:
        # Remove completed flight overlay cleanly (releases Python ref only AFTER landing!).
        alive: list[_FlyingSnipOverlay] = []
        for f in self._active_flights:
            if f._item_id == item_id:
                f.stop_now()
                f.deleteLater()
            else:
                alive.append(f)
        self._active_flights = alive

        # Reveal the landed item sprouting outward leftward right beside the basket/island!
        landed_item = None
        for it in self._items:
            if it.id == item_id:
                landed_item = it
                break
        if landed_item is not None:
            was_hidden = not landed_item.revealed
            landed_item.revealed = True
            landed_item.alpha = 1.0
            landed_item.pulse = 0.0
            if was_hidden:
                landed_item.cur_scale = 0.25
                landed_item.scale_v = 9.5
            else:
                landed_item.cur_scale = 0.45
                landed_item.scale_v = 8.0
            sr = self._strip_rect_local()
            if not sr.isEmpty():
                landed_item.cur_x = sr.right() - STRIP_PAD_X - THUMB_W * 0.5
            else:
                landed_item.cur_x = self._island_edge_local() - STRIP_PAD_X - THUMB_W

        # Update island count & fire synchronized landing effects!
        vis_count = len(self._visible_items())
        if hasattr(self._island, "set_snip_count"):
            self._island.set_snip_count(vis_count)
        if hasattr(self._island, "trigger_snip_landing_fx"):
            self._island.trigger_snip_landing_fx()

        self._basket_pulse = 0.0
        self._check_t0 = time.monotonic()
        self._badge_pop = 1.38
        self._badge_pop_v = 2.8
        self._jelly_v += -56.0
        self._feedback_hold_until = time.monotonic() + 2.0
        self.play_sound("done")

        self._sync_geometry()
        if self._should_be_visible() and not self.isVisible():
            self.show()
            if self._island is not None and self._island.isVisible():
                self.stackUnder(self._island)
            else:
                self.raise_()

        self._toast.show_message("Saved · Copied", self._toast_anchor_for_basket(), accent_hex="#7EF2A6", hold_s=1.55)
        self._wake_timer()
        self.update()

    def remove_snip(self, idx: int) -> None:
        vis = self._visible_items()
        if 0 <= idx < len(vis):
            target = vis[idx]
            self._items = [it for it in self._items if it.id != target.id]
            target.exiting = True
            target.exit_t = 0.0
            self._exiting.append(target)
            self._hovered_idx = -1
            self._hover_close_idx = -1
            self._hover_timer.stop()
            self._preview.hide_animated()
            if hasattr(self._island, "set_snip_count"):
                self._island.set_snip_count(len(self._visible_items()))
            self._wake_timer()
            self.update()

    def count(self) -> int:
        return len(self._items)

    def clear_transient_popups(self) -> None:
        self._hover_timer.stop()
        self._preview.hide_immediate()
        self._toast.hide_now()

    # ---- Welcome-Mode Liquid Mitosis Transitions -------------------------
    def _start_mitosis_open(self) -> None:
        if self._phase in ("stretching", "settled"):
            return
        if self._phase == "merging":
            # Smoothly reverse-resume from current offset instead of restarting the full stretch loop!
            self._phase = "settled"
            self._phase_t = 0.0
            self._has_bridge = False
            self._icon_alpha = max(self._icon_alpha, 0.55)
            self._shell_alpha = max(self._shell_alpha, 0.75)
            self._wake_timer()
            return
        self._phase = "stretching"
        self._phase_t = 0.0
        self._offset_x = -self._cur_h * 0.68
        self._offset_v = 0.0
        self._jelly_x = 0.0
        self._jelly_v = 0.0
        self._pull_target = 0.0
        self._has_bridge = True
        self._bridge_pinch = 0.0
        self._grow_t = 0.16
        self._shell_alpha = 0.0
        self._icon_alpha = 0.0
        self._sync_geometry()
        self.show()
        if self._island is not None and self._island.isVisible():
            self.stackUnder(self._island)
        else:
            self.raise_()
        self._wake_timer()

    def _start_mitosis_merge(self) -> None:
        if self._phase in ("hidden", "merging"):
            return
        self._phase = "merging"
        self._phase_t = 0.0
        self._hover_timer.stop()
        self._preview.hide_animated()
        self._wake_timer()

    def _cursor_in_welcome_zone(self) -> bool:
        gp = QPointF(QCursor.pos())
        is_open = self._phase != "hidden"
        pad = 16.0 if is_open else 6.0
        base_w = max(self._isl_w - max(0.0, self._isl_base_left - self._isl_left), 260.0)
        pill_rect = QRectF(
            self._isl_base_left - pad,
            self._isl_top - pad,
            base_w + pad * 2.0,
            self._isl_h + pad * 2.0,
        )
        if pill_rect.contains(gp):
            return True
        if self.isVisible() and is_open:
            left_bound = min(
                self._isl_base_left - MITOSIS_WELCOME["gap_px"] - BASKET_W - pad,
                (self.x() + self._strip_rect_local().left() - pad) if not self._strip_rect_local().isEmpty() else self._isl_base_left,
            )
            bridge = QRectF(
                left_bound,
                self._isl_top - pad,
                (self._isl_base_left + pad) - left_bound,
                self._isl_h + pad * 2.0,
            )
            if bridge.contains(gp):
                return True
        return False

    # ---- Main Animation / Idle Tick --------------------------------------
    def _tick(self) -> None:
        now = time.monotonic()
        dt = max(0.002, min(0.045, now - self._last_t))
        self._last_t = now
        self._read_anchor()

        if self._hidden_for_drag or not self._isl_vis:
            if self.isVisible():
                self._preview.hide_immediate()
                self.hide()
            self._set_island_left_pull(0.0)
            self._set_ext_hover(False)
            self._timer.setInterval(IDLE_POLL_MS)
            return

        welcome = self._is_welcome()
        vis_items = self._visible_items()
        has_snips = bool(vis_items or self._exiting)
        in_feedback = now < self._feedback_hold_until

        # Fast-path idle sleep in Welcome mode when completely closed & empty
        if welcome and self._phase == "hidden" and not has_snips and not in_feedback and not self._active_flights:
            if self._cursor_in_welcome_zone():
                self._start_mitosis_open()
            else:
                if self._timer.interval() != IDLE_POLL_MS:
                    self._timer.setInterval(IDLE_POLL_MS)
                return

        # Fast-path idle sleep in Normal mode when completely empty & settled
        if not welcome and not has_snips and self._cur_strip_w < 1.0 and not in_feedback and not self._active_flights:
            self._welcome_blend = max(0.0, self._welcome_blend - dt * 10.0)
            if self._phase != "hidden":
                self._phase = "hidden"
                self._has_bridge = False
                self._set_island_left_pull(0.0)
            if self.isVisible():
                self.hide()
            self._set_ext_hover(False)
            if self._welcome_blend <= 0.01:
                self._timer.setInterval(IDLE_POLL_MS)
                return

        # Active 60 Hz animation loop
        if self._timer.interval() != ACTIVE_TICK_MS:
            self._timer.setInterval(ACTIVE_TICK_MS)

        self._welcome_blend += (self._isl_wb - self._welcome_blend) * min(1.0, dt * 11.0)
        self._cur_h += (self._isl_h - self._cur_h) * min(1.0, dt * 15.0)
        self._drop_age += dt

        dirty = False
        # Welcome-mode mitosis hover open/close state machine
        if welcome:
            want_open = has_snips or in_feedback or bool(self._active_flights) or self._drag_started
            if not want_open:
                if self._cursor_in_welcome_zone():
                    self._welcome_hover_leave_at = None
                    want_open = True
                else:
                    if self._welcome_hover_leave_at is None:
                        self._welcome_hover_leave_at = now
                    elif now - self._welcome_hover_leave_at < LEAVE_GRACE_S:
                        want_open = True
            else:
                self._welcome_hover_leave_at = None

            if want_open and self._phase in ("hidden", "merging"):
                self._start_mitosis_open()
            elif not want_open and self._phase in ("stretching", "settled"):
                self._start_mitosis_merge()
            self._step_mitosis(dt)
            dirty = True
            self._set_ext_hover(False)
        else:
            # Normal mode: basket lives inside StatusIsland; keep ext hover active while cursor is on strip/preview
            if self._phase != "hidden":
                self._phase = "hidden"
                self._has_bridge = False
                self._set_island_left_pull(0.0)
            if has_snips and self.isVisible():
                sr = self._strip_rect_local()
                loc = QPointF(self.mapFromGlobal(QCursor.pos()))
                on_strip = (not sr.isEmpty() and sr.adjusted(-8, -8, BASKET_GAP_ISLAND + 10, 8).contains(loc))
                self._set_ext_hover(on_strip or self._drag_started)
            else:
                self._set_ext_hover(False)

        # Strip width spring (grows/shrinks smoothly leftward as snips arrive/exit!)
        basket_space = (BASKET_W + MITOSIS_WELCOME["gap_px"] + STRIP_GAP_BASKET) if welcome else BASKET_GAP_ISLAND
        target_sw, step = self._strip_layout(basket_space=basket_space)
        sw_acc = 280.0 * (target_sw - self._cur_strip_w) - 21.0 * self._strip_w_v
        self._strip_w_v += sw_acc * dt
        self._cur_strip_w = max(0.0, self._cur_strip_w + self._strip_w_v * dt)
        if abs(target_sw - self._cur_strip_w) < 0.35 and abs(self._strip_w_v) < 1.0:
            self._cur_strip_w = target_sw
            self._strip_w_v = 0.0
        else:
            dirty = True

        # Geometry sync & visibility
        self._sync_geometry()
        should_vis = self._should_be_visible()
        if should_vis and not self.isVisible():
            self.show()
            if self._island is not None and self._island.isVisible():
                self.stackUnder(self._island)
            else:
                self.raise_()
        elif not should_vis and self.isVisible():
            self._preview.hide_immediate()
            self.hide()

        # Per-item position & spring scale animations
        strip = self._strip_rect_local()
        n = len(vis_items)
        if n and not strip.isEmpty():
            for i, it in enumerate(vis_items):
                tx = self._target_item_x(i, n, strip, step)
                x_acc = 300.0 * (tx - it.cur_x) - 28.0 * it.x_v
                it.x_v += x_acc * dt
                it.cur_x += it.x_v * dt
                if abs(tx - it.cur_x) < 0.25 and abs(it.x_v) < 1.0:
                    it.cur_x = tx
                    it.x_v = 0.0
                else:
                    dirty = True

                ts = 1.06 if i == self._hovered_idx else 1.0
                s_acc = 320.0 * (ts - it.cur_scale) - 22.0 * it.scale_v
                it.scale_v += s_acc * dt
                it.cur_scale = max(0.2, it.cur_scale + it.scale_v * dt)
                if abs(ts - it.cur_scale) < 0.004 and abs(it.scale_v) < 0.02:
                    it.cur_scale = ts
                    it.scale_v = 0.0
                else:
                    dirty = True

                if it.pulse < 1.0:
                    it.pulse = min(1.0, it.pulse + dt * 2.6)
                    dirty = True

        # Exiting items smoothly shrink + fade out
        if self._exiting:
            keep: list[SnipItem] = []
            for it in self._exiting:
                it.exit_t += dt / 0.18
                if it.exit_t < 1.0:
                    it.alpha = max(0.0, 1.0 - _ease_in_out_cubic(it.exit_t))
                    it.cur_scale = max(0.2, 1.0 - 0.65 * _ease_in_out_cubic(it.exit_t))
                    keep.append(it)
                    dirty = True
            self._exiting = keep

        # Basket icon micro-animations
        ht_t = 1.0 if self._hovered_basket else 0.0
        old_bh = self._basket_hover_t
        self._basket_hover_t += (ht_t - self._basket_hover_t) * min(1.0, dt * 15.0)
        if abs(self._basket_hover_t - old_bh) > 0.003:
            dirty = True
        if self._basket_pulse < 1.0:
            self._basket_pulse = min(1.0, self._basket_pulse + dt * 2.5)
            dirty = True
        if self._check_t0 is not None:
            if now - self._check_t0 >= 1.15:
                self._check_t0 = None
            dirty = True
        bp_acc = 360.0 * (1.0 - self._badge_pop) - 13.5 * self._badge_pop_v
        self._badge_pop_v += bp_acc * dt
        self._badge_pop += self._badge_pop_v * dt
        if abs(1.0 - self._badge_pop) < 0.005 and abs(self._badge_pop_v) < 0.04:
            self._badge_pop = 1.0
            self._badge_pop_v = 0.0
        else:
            dirty = True

        # Step directional mitosis splatter droplets (distinct frosted glass / mint burst)
        if self._mitosis_sparks:
            alive_sparks: list[list[float]] = []
            for sp in self._mitosis_sparks:
                sp[5] += dt
                if sp[5] < sp[6]:
                    drag = max(0.0, 1.0 - 3.6 * dt)
                    sp[2] *= drag
                    sp[3] = sp[3] * drag + 22.0 * dt
                    sp[0] += sp[2] * dt
                    sp[1] += sp[3] * dt
                    alive_sparks.append(sp)
            self._mitosis_sparks = alive_sparks
            dirty = True

        if dirty or welcome:
            self.update()

    def _spawn_mitosis_splatter(self, origin_x: float, cy: float, *, dir_sign: float = -1.0, count: int = 14) -> None:
        """Spawn a crisp directional glass/mint droplet splatter right from the mitosis snap point."""
        for i in range(count):
            # Fan outward mostly along dir_sign (left on split, vertical spray up & down at neck)
            frac = float(i) / max(1, count - 1)
            ang = (-1.15 + 2.30 * frac) + math.sin(i * 4.7) * 0.16
            if dir_sign < 0.0:
                ang = math.pi - ang
            spd = 52.0 + ((i * 37) % 11) * 7.5
            r = 1.6 + ((i * 13) % 5) * 0.42
            life = 0.34 + ((i * 19) % 5) * 0.055
            is_mint = (i % 3 == 0)
            self._mitosis_sparks.append([
                origin_x + math.cos(ang) * 2.5,
                cy + math.sin(ang) * 6.0,
                math.cos(ang) * spd,
                math.sin(ang) * spd * 0.92,
                r,
                0.0,
                life,
                1.0 if is_mint else 0.0,
            ])

    def _step_mitosis(self, dt: float) -> None:
        prof = MITOSIS_WELCOME
        sub_n = 4
        h_dt = dt / sub_n

        if self._phase == "stretching":
            self._phase_t += dt / prof["stretch_dur"]
            u = min(1.0, self._phase_t)
            eu = _ease_in_out_cubic(u)
            self._offset_x = _lerp(-self._cur_h * 0.68, prof["gap_px"] * 0.66, eu)
            self._grow_t = 0.22 + 0.56 * eu
            self._shell_alpha = min(1.0, u * 3.2)
            self._icon_alpha = max(0.0, (u - 0.58) / 0.42) * 0.55
            self._has_bridge = True
            self._bridge_pinch = max(0.0, (u - 0.14) / 0.86)
            self._jelly_x = math.sin(u * math.pi) * 5.0
            self._jelly_v = 0.0
            self._pull_target = math.sin(min(1.0, u * 1.15) * math.pi * 0.5) * prof["pull_strength"]
            for _ in range(sub_n):
                p_acc = 240.0 * (self._pull_target - self._pull_x) - 22.0 * self._pull_v
                self._pull_v += p_acc * h_dt
                self._pull_x += self._pull_v * h_dt
            if u >= 1.0:
                self._phase = "settled"
                self._phase_t = 0.0
                self._has_bridge = False
                self._offset_v = prof["snap_vel"]
                self._jelly_v = prof["jelly_kick"]
                self._pull_target = 0.0
                self._pull_v = -5.0 * prof["pull_strength"]
                self._drop_age = 0.0
                self._drop_x = self._island_edge_local() - max(2.0, self._offset_x * 0.45)
                self._spawn_mitosis_splatter(self._drop_x, float(self.height()) * 0.5, dir_sign=-1.0, count=14)

        elif self._phase == "settled":
            self._phase_t += dt
            self._has_bridge = False
            self._grow_t += (1.0 - self._grow_t) * min(1.0, dt * 13.0)
            self._shell_alpha = 1.0
            self._icon_alpha += (1.0 - self._icon_alpha) * min(1.0, dt * 12.0)
            self._pull_target = 0.0
            for _ in range(sub_n):
                acc = prof["pos_k"] * (prof["gap_px"] - self._offset_x) - prof["pos_c"] * self._offset_v
                self._offset_v += acc * h_dt
                self._offset_x += self._offset_v * h_dt
                j_acc = -prof["jelly_k"] * self._jelly_x - prof["jelly_c"] * self._jelly_v
                self._jelly_v += j_acc * h_dt
                self._jelly_x += self._jelly_v * h_dt
                p_acc = 240.0 * (self._pull_target - self._pull_x) - 22.0 * self._pull_v
                self._pull_v += p_acc * h_dt
                self._pull_x += self._pull_v * h_dt
            if abs(self._pull_x) < 0.01 and abs(self._pull_v) < 0.05:
                self._pull_x = 0.0
                self._pull_v = 0.0
            if abs(prof["gap_px"] - self._offset_x) < 0.08 and abs(self._offset_v) < 0.5:
                self._offset_x = prof["gap_px"]
                self._offset_v = 0.0
            if abs(self._jelly_x) < 0.05 and abs(self._jelly_v) < 0.3:
                self._jelly_x = 0.0
                self._jelly_v = 0.0

        elif self._phase == "merging":
            self._phase_t += dt / prof["merge_dur"]
            u = min(1.0, self._phase_t)
            eu = _ease_in_out_cubic(u)
            self._offset_x = _lerp(prof["gap_px"], -self._cur_h * 0.72, eu)
            self._grow_t = max(0.0, 1.0 - eu * 0.85)
            self._icon_alpha = max(0.0, 1.0 - u * 3.2)
            self._shell_alpha = max(0.0, 1.0 - max(0.0, (u - 0.65) / 0.35))
            if 0.12 < u < 0.90:
                self._has_bridge = True
                self._bridge_pinch = max(0.0, 1.0 - (u - 0.12) / 0.58)
                self._pull_target = math.sin(u * math.pi) * prof["pull_strength"] * 0.60
            else:
                self._has_bridge = False
                self._pull_target = 0.0
            for _ in range(sub_n):
                j_acc = -prof["jelly_k"] * self._jelly_x - prof["jelly_c"] * self._jelly_v
                self._jelly_v += j_acc * h_dt
                self._jelly_x += self._jelly_v * h_dt
                p_acc = 240.0 * (self._pull_target - self._pull_x) - 22.0 * self._pull_v
                self._pull_v += p_acc * h_dt
                self._pull_x += self._pull_v * h_dt
            if u >= 1.0:
                self._phase = "hidden"
                self._has_bridge = False
                self._pull_x = 0.0
                self._set_island_left_pull(0.0)
                self.hide()
                return

        self._set_island_left_pull(self._pull_x if abs(self._pull_x) > 0.005 else 0.0)

    # ---- Hit Testing & Interaction ---------------------------------------
    def _thumb_rect(self, item: SnipItem) -> QRectF:
        cy = float(self.height()) * 0.5
        th = max(20.0, self._cur_h - 10.0)
        return QRectF(item.cur_x, cy - th * 0.5, THUMB_W, th)

    def _close_badge_rect(self, tr: QRectF) -> QRectF:
        return QRectF(tr.right() - 10.5, tr.top() - 4.0, 14.0, 14.0)

    def _hit_thumb(self, pos: QPointF) -> tuple[int, bool]:
        vis = self._visible_items()
        # Iterate right-to-left (newest/rightmost overlapping card wins!)
        for i in range(len(vis) - 1, -1, -1):
            tr = self._thumb_rect(vis[i])
            if i == self._hovered_idx and self._close_badge_rect(tr).contains(pos):
                return i, True
            if tr.contains(pos):
                return i, False
        return -1, False

    def _show_hovered_preview(self) -> None:
        vis = self._visible_items()
        if 0 <= self._hovered_idx < len(vis) and not self._drag_started:
            it = vis[self._hovered_idx]
            tr = self._thumb_rect(it)
            anchor = self.mapToGlobal(QPoint(int(round(tr.center().x())), int(round(tr.bottom()))))
            self._preview.show_for(it, anchor)

    def mouseMoveEvent(self, event) -> None:
        pos = event.position()
        if self._press_idx >= 0 and (event.buttons() & Qt.MouseButton.LeftButton):
            if (event.globalPosition().toPoint() - self._press_pos).manhattanLength() > 6:
                idx = self._press_idx
                self._press_idx = -1
                self._start_drag_item(idx)
                return

        br = self._basket_rect_local()
        self._hovered_basket = (not br.isEmpty() and br.contains(pos))
        idx, on_close = self._hit_thumb(pos)
        prev = self._hovered_idx
        self._hovered_idx = idx
        self._hover_close_idx = idx if on_close else -1

        if idx != prev:
            self._hover_timer.stop()
            if idx >= 0 and not on_close:
                if self._preview.isVisible():
                    # Already previewing another snip -> smoothly glide right away!
                    self._show_hovered_preview()
                else:
                    self._hover_timer.start()
            else:
                self._preview.hide_animated()
        elif on_close:
            self._hover_timer.stop()
            self._preview.hide_animated()

        self.setCursor(Qt.CursorShape.PointingHandCursor if (idx >= 0 or self._hovered_basket) else Qt.CursorShape.ArrowCursor)
        self.update()

    def leaveEvent(self, event) -> None:
        self._hovered_idx = -1
        self._hover_close_idx = -1
        self._hovered_basket = False
        self._hover_timer.stop()
        self._preview.hide_animated()
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        pos = event.position()
        br = self._basket_rect_local()
        if event.button() == Qt.MouseButton.RightButton:
            if not br.isEmpty() and br.contains(pos):
                self.play_sound("click")
                self.open_screenshots_folder()
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return
        idx, on_close = self._hit_thumb(pos)
        if idx >= 0:
            if on_close:
                self.remove_snip(idx)
                return
            self._press_idx = idx
            self._press_pos = event.globalPosition().toPoint()
            self._drag_started = False
            self._hover_timer.stop()
            self._preview.hide_immediate()
            return
        if not br.isEmpty() and br.contains(pos):
            self._press_basket = True
            self._jelly_v += -34.0
            self.play_sound("click")
            self.update()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        pos = event.position()
        if self._press_basket:
            self._press_basket = False
            br = self._basket_rect_local()
            if not br.isEmpty() and br.contains(pos):
                self._click_timer.start(DBLCLICK_MS)
            self.update()
            return
        if self._press_idx >= 0:
            idx = self._press_idx
            self._press_idx = -1
            vis = self._visible_items()
            if 0 <= idx < len(vis):
                it = vis[idx]
                QGuiApplication.clipboard().setImage(it.qimage)
                it.pulse = 0.0
                it.scale_v += 5.0
                self.play_sound("done")
                tr = self._thumb_rect(it)
                anchor = self.mapToGlobal(QPoint(int(round(tr.center().x())), int(round(tr.bottom()))))
                self._toast.show_message("Copied", anchor, accent_hex="#7EF2A6", hold_s=1.1)
                self.snip_copied.emit("Copied snip")
                self.update()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        br = self._basket_rect_local()
        if event.button() == Qt.MouseButton.LeftButton and not br.isEmpty() and br.contains(event.position()):
            self._click_timer.stop()
            self._press_basket = False
            self.play_sound("done")
            self.open_screenshots_folder()
            return
        super().mouseDoubleClickEvent(event)

    def _start_drag_item(self, idx: int) -> None:
        vis = self._visible_items()
        if not (0 <= idx < len(vis)):
            return
        it = vis[idx]
        self._drag_started = True
        self._hover_timer.stop()
        self._preview.hide_immediate()

        mime = QMimeData()
        mime.setImageData(it.qimage)
        if it.path is not None and it.path.exists():
            mime.setUrls([QUrl.fromLocalFile(str(it.path))])

        drag = QDrag(self)
        drag.setMimeData(mime)
        drag_pix = it.thumb.scaled(64, 48, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        drag.setPixmap(drag_pix)
        drag.setHotSpot(QPoint(drag_pix.width() // 2, drag_pix.height() // 2))
        drag.exec(Qt.DropAction.CopyAction)
        self._drag_started = False

    def closeEvent(self, event) -> None:
        self._timer.stop()
        self._hover_timer.stop()
        self._click_timer.stop()
        self._preview.hide_immediate()
        self._preview.close()
        self._toast.hide_now()
        self._toast.close()
        for f in list(self._active_flights):
            f.stop_now()
            f.close()
        self._active_flights.clear()
        self._set_island_left_pull(0.0)
        super().closeEvent(event)

    # ---- Left-Side Mitosis Bridge Path -----------------------------------
    def _build_left_mitosis_path(self, pill_rect: QRectF, island_edge_x: float, cy: float) -> tuple[QPainterPath, bool]:
        h = pill_rect.height()
        r = h * 0.5
        pill_path = QPainterPath()
        pill_path.addRoundedRect(pill_rect, r, r)
        if not self._has_bridge:
            return pill_path, False

        prof = MITOSIS_WELCOME
        pinch = max(0.0, min(1.0, self._bridge_pinch))
        neck_half = r * prof["neck_ratio"] * ((1.0 - pinch) ** prof["neck_power"])
        if neck_half < 1.3:
            return pill_path, False

        x_right = island_edge_x + r * 0.52
        x_left = pill_rect.right() - r * 0.52
        if x_right <= x_left + 1.5:
            return pill_path, False

        mid_x = (x_left + x_right) * 0.5
        cap_y = r * _lerp(0.92, 0.72, pinch)
        ctrl = max(2.5, (x_right - x_left) * 0.26)

        bridge = QPainterPath()
        bridge.moveTo(x_right, cy - cap_y)
        bridge.cubicTo(mid_x + ctrl, cy - neck_half, mid_x - ctrl, cy - neck_half, x_left, cy - cap_y)
        bridge.lineTo(x_left, cy + cap_y)
        bridge.cubicTo(mid_x - ctrl, cy + neck_half, mid_x + ctrl, cy + neck_half, x_right, cy + cap_y)
        bridge.closeSubpath()

        merged = pill_path.united(bridge)
        # Subtract the translucent Welcome pill interior so the hourglass bridge welds flush to its
        # OUTER left arc with zero dark overlap visible through the glass!
        isl_cut = QPainterPath()
        isl_cut.addRoundedRect(QRectF(island_edge_x, cy - r, max(40.0, self._isl_w), h), r, r)
        return merged.subtracted(isl_cut), True

    # ---- Painting --------------------------------------------------------
    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        wb = max(0.0, min(1.0, self._welcome_blend))
        sr_rgb, sg_rgb, sb_rgb, sa_base = _surface_rgba()
        br_rgb, bg_rgb, bb_rgb, ba_base = _border_rgba()
        ar, ag, ab = _theme_rgb("accent", (255, 60, 60))
        ok_rgb = _theme_rgb("success", (126, 242, 166))
        txt_rgb = _theme_rgb("text", (244, 244, 246))
        elapsed = time.monotonic() - self._t0
        cy = float(self.height()) * 0.5

        # 1. Stacked snip strip (extends leftward toward screen edge in BOTH modes)
        strip = self._strip_rect_local()
        if not strip.isEmpty() and self._cur_strip_w > 6.0:
            s_rad = strip.height() * 0.5
            p.setPen(Qt.PenStyle.NoPen)
            for dy, al in ((2.0, 44), (4.5, 22)):
                p.setBrush(QColor(0, 0, 0, al))
                p.drawRoundedRect(strip.adjusted(-1, dy - 0.5, 1, dy + 1.0), s_rad + 1, s_rad + 1)

            body_a = int(_lerp(sa_base, WELCOME_BG_ALPHA + 12, wb))
            sgrad = QLinearGradient(strip.topLeft(), strip.bottomLeft())
            sgrad.setColorAt(0.0, QColor(min(255, sr_rgb + 14), min(255, sg_rgb + 14), min(255, sb_rgb + 16), body_a))
            sgrad.setColorAt(1.0, QColor(max(0, sr_rgb - 4), max(0, sg_rgb - 4), max(0, sb_rgb - 4), min(255, body_a + 14)))
            p.setBrush(sgrad)
            p.setPen(QPen(QColor(br_rgb, bg_rgb, bb_rgb, int(_lerp(ba_base + 8, WELCOME_BORDER_ALPHA, wb))), 1.05))
            p.drawRoundedRect(strip, s_rad, s_rad)

            # Strictly clip ALL thumbnail cards inside the animated rounded pill so nothing ever pokes outside!
            strip_clip = QPainterPath()
            inner_r = max(1.0, s_rad - 1.5)
            strip_clip.addRoundedRect(strip.adjusted(1.5, 1.5, -1.5, -1.5), inner_r, inner_r)
            p.save()
            p.setClipPath(strip_clip, Qt.ClipOperation.IntersectClip)

            # Draw exiting thumbnails underneath active ones
            for it in self._exiting:
                self._paint_thumb_card(p, it, False, False, 0)

            vis_items = self._visible_items()
            # Draw left-to-right so newest (rightmost) sits cleanly on top; hovered item drawn last!
            hov_item = None
            for i, it in enumerate(vis_items):
                if i == self._hovered_idx:
                    hov_item = (i, it)
                    continue
                self._paint_thumb_card(p, it, False, False, i)
            if hov_item is not None:
                self._paint_thumb_card(p, hov_item[1], True, self._hover_close_idx == hov_item[0], hov_item[0])
            p.restore()

            # Draw subtle outer border cleanly on top of clipped thumbnails + unclipped hover × close badge
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(br_rgb, bg_rgb, bb_rgb, int(_lerp(ba_base + 12, WELCOME_BORDER_ALPHA, wb))), 1.05))
            p.drawRoundedRect(strip, s_rad, s_rad)
            if hov_item is not None:
                self._paint_close_badge(p, hov_item[1], self._hover_close_idx == hov_item[0])

        # 2. Welcome-mode left-side liquid-mitosis Q-Snip basket pill (zero duplicate icon in Normal mode!)
        if self._phase == "hidden" or self._shell_alpha <= 0.01 or not self._is_welcome():
            return

        br = self._basket_rect_local()
        if br.isEmpty():
            return
        body_path, has_bridge = self._build_left_mitosis_path(br, self._island_edge_local(), cy)
        sa = self._shell_alpha

        # Soft shadow matching Welcome pill
        p.setPen(Qt.PenStyle.NoPen)
        for dy, sal, pad in ((2.0, 32, 0.0), (5.0, 16, 1.3)):
            p.save()
            p.translate(0.0, dy)
            p.setBrush(QColor(0, 0, 0, int(sal * sa)))
            p.drawPath(body_path)
            p.restore()

        # Liquid-glass gradient fill
        body_alpha = int(WELCOME_BG_ALPHA * sa)
        grad = QLinearGradient(0.0, br.top(), 0.0, br.bottom())
        grad.setColorAt(0.0, QColor(min(255, sr_rgb + 16), min(255, sg_rgb + 16), min(255, sb_rgb + 18), max(0, body_alpha - 20)))
        grad.setColorAt(0.55, QColor(sr_rgb, sg_rgb, sb_rgb, body_alpha))
        grad.setColorAt(1.0, QColor(max(0, sr_rgb - 6), max(0, sg_rgb - 6), max(0, sb_rgb - 6), min(255, body_alpha + 18)))
        p.fillPath(body_path, grad)

        # Caustic drift + top specular sheen + modern Q-Snip glyph inside clipped body
        p.save()
        p.setClipPath(body_path, Qt.ClipOperation.IntersectClip)
        drift = math.sin(elapsed * 0.55)
        c1 = QPointF(br.center().x() + drift * br.width() * 0.28, br.top() + br.height() * 0.28)
        g1 = QRadialGradient(c1, br.width() * 0.65)
        g1.setColorAt(0.0, QColor(ar, ag, ab, int(28 * sa)))
        g1.setColorAt(1.0, QColor(ar, ag, ab, 0))
        p.fillRect(QRectF(br.left() - 4.0, br.top(), self._island_edge_local() - br.left() + 44.0, br.height()), QBrush(g1))

        spec = QLinearGradient(0.0, br.top(), 0.0, br.top() + br.height() * 0.46)
        spec.setColorAt(0.0, QColor(255, 255, 255, int((82 if has_bridge else 58) * sa)))
        spec.setColorAt(0.45, QColor(255, 255, 255, int(18 * sa)))
        spec.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.fillRect(QRectF(br.left() - 4.0, br.top(), self._island_edge_local() - br.left() + 44.0, br.height() * 0.46), spec)

        if self._basket_hover_t > 0.02:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(255, 255, 255, int(26 * self._basket_hover_t * sa)))
            p.drawEllipse(br.center(), br.height() * 0.38, br.height() * 0.38)

        check_prog = 0.0
        if self._check_t0 is not None:
            check_prog = max(0.0, min(1.0, (time.monotonic() - self._check_t0) / 1.15))

        draw_snip_glyph(
            p, br.center().x(), br.center().y(),
            hover=self._basket_hover_t,
            check_prog=check_prog,
            alpha=self._icon_alpha * sa,
            active=bool(self._visible_items()),
            accent_rgb=ok_rgb,
            icon_rgb=txt_rgb,
        )
        p.restore()

        # Bevelled liquid-glass rim + orbiting glint
        rim_grad = QLinearGradient(br.topLeft(), br.bottomRight())
        rim_grad.setColorAt(0.0, QColor(255, 255, 255, int((WELCOME_BORDER_ALPHA + 48) * sa)))
        rim_grad.setColorAt(0.48, QColor(255, 255, 255, int(30 * sa)))
        rim_grad.setColorAt(1.0, QColor(255, 255, 255, int(max(0, WELCOME_BORDER_ALPHA - 18) * sa)))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QBrush(rim_grad), 1.15))
        p.drawPath(body_path)

        glint_ang = (elapsed * 22.0) % 360.0
        glint = QConicalGradient(br.center(), glint_ang)
        glint.setColorAt(0.0, QColor(255, 255, 255, int(68 * sa)))
        glint.setColorAt(0.14, QColor(ok_rgb[0] if self._visible_items() else ar, ok_rgb[1] if self._visible_items() else ag, ok_rgb[2] if self._visible_items() else ab, int(48 * sa)))
        glint.setColorAt(0.30, QColor(255, 255, 255, 0))
        glint.setColorAt(0.88, QColor(255, 255, 255, 0))
        glint.setColorAt(1.0, QColor(255, 255, 255, int(68 * sa)))
        p.setPen(QPen(QBrush(glint), 1.2))
        p.drawPath(body_path)

        # Landing / double-click pulse halo on basket pill
        if self._basket_pulse < 1.0:
            u = self._basket_pulse
            pa = int((1.0 - u) * 180)
            p.setPen(QPen(QColor(ok_rgb[0], ok_rgb[1], ok_rgb[2], pa), 1.9))
            p.drawRoundedRect(br.adjusted(-u * 6.0, -u * 6.0, u * 6.0, u * 6.0), br.height() * 0.5 + u * 6.0, br.height() * 0.5 + u * 6.0)

        # Evaporating liquid snap micro-droplet
        if self._drop_age < MITOSIS_WELCOME["drop_dur"]:
            du = self._drop_age / MITOSIS_WELCOME["drop_dur"]
            dr = MITOSIS_WELCOME["drop_r"] * (1.0 - du) ** 1.35
            if dr > 0.4:
                da = int((1.0 - du) * 195)
                p.setPen(QPen(QColor(255, 255, 255, int(da * 0.7)), 0.9))
                p.setBrush(QColor(sr_rgb, sg_rgb, sb_rgb, da))
                p.drawEllipse(QPointF(self._drop_x, cy), dr * 1.15, dr * 0.92)

        # Directional mitosis glass/mint droplet splatter (distinct from cursor vortex on Welcome pill)
        if self._mitosis_sparks:
            for sx, sy, vx, vy, rad, age, life, is_mint in self._mitosis_sparks:
                u = min(1.0, age / max(0.05, life))
                fade = (1.0 - u) ** 1.45
                cur_r = rad * (1.0 - 0.55 * u)
                if cur_r < 0.35 or fade < 0.02:
                    continue
                if is_mint > 0.5:
                    col = QColor(ok_rgb[0], ok_rgb[1], ok_rgb[2], int(215 * fade))
                    rim = QColor(255, 255, 255, int(130 * fade))
                else:
                    col = QColor(235, 245, 255, int(205 * fade))
                    rim = QColor(255, 255, 255, int(155 * fade))
                p.save()
                p.translate(sx, sy)
                spd = math.hypot(vx, vy)
                if spd > 8.0:
                    p.rotate(math.degrees(math.atan2(vy, vx)))
                    stretch = 1.0 + min(0.95, spd / 120.0)
                else:
                    stretch = 1.0
                p.setPen(QPen(rim, 0.55))
                p.setBrush(col)
                p.drawEllipse(QPointF(0.0, 0.0), cur_r * stretch, cur_r / math.sqrt(stretch))
                p.restore()

        # Spring-popping snip count badge
        vis_n = len(self._visible_items())
        if vis_n > 0 and self._icon_alpha > 0.35:
            scale = max(0.65, min(1.45, self._badge_pop))
            bcx, bcy = br.right() - 4.0, br.top() + 4.5
            rad = 6.5 * scale
            p.setPen(QPen(QColor(14, 15, 20, 235), 1.0))
            p.setBrush(QColor("#F4F4F6"))
            p.drawEllipse(QPointF(bcx, bcy), rad, rad)
            f = crisp_font(UI_FONT, max(8, int(round(9 * scale))), QFont.Weight.Bold)
            p.setFont(f)
            p.setPen(QColor("#0B0C10"))
            p.drawText(QRectF(bcx - rad, bcy - rad, rad * 2.0, rad * 2.0), int(Qt.AlignmentFlag.AlignCenter), str(vis_n))

    def _paint_thumb_card(self, p: QPainter, it: SnipItem, is_hov: bool, on_close: bool, _idx: int) -> None:
        base_tr = self._thumb_rect(it)
        cx, cy = base_tr.center().x(), base_tr.center().y()
        sw = base_tr.width() * it.cur_scale
        sh = base_tr.height() * it.cur_scale
        tr = QRectF(cx - sw * 0.5, cy - sh * 0.5, sw, sh)
        if is_hov:
            tr.translate(0.0, -1.0)

        p.save()
        p.setOpacity(max(0.0, min(1.0, it.alpha)))
        # Tiny drop shadow between overlapping cards for crisp stacked depth
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(0, 0, 0, 88))
        p.drawRoundedRect(tr.adjusted(-1.0, 0.8, 1.0, 2.0), 7.5, 7.5)

        card_rad = min(tr.height() * 0.36, 7.0)
        clip = QPainterPath()
        clip.addRoundedRect(tr, card_rad, card_rad)
        p.save()
        # MUST use IntersectClip so the outer rounded strip_clip stays active!
        p.setClipPath(clip, Qt.ClipOperation.IntersectClip)
        _draw_cover_pixmap(p, tr, it.thumb)
        p.restore()

        rim_col = QColor(255, 255, 255, 232 if is_hov else 96)
        p.setPen(QPen(rim_col, 1.4 if is_hov else 0.95))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(tr, card_rad, card_rad)

        if it.pulse < 1.0:
            u = it.pulse
            p.setPen(QPen(QColor(126, 242, 166, int((1.0 - u) * 215)), 1.6))
            p.drawRoundedRect(tr.adjusted(-u * 2.4, -u * 2.4, u * 2.4, u * 2.4), card_rad + 1.5, card_rad + 1.5)
        p.restore()

    def _paint_close_badge(self, p: QPainter, it: SnipItem, on_close: bool) -> None:
        base_tr = self._thumb_rect(it)
        cx, cy = base_tr.center().x(), base_tr.center().y()
        sw = base_tr.width() * it.cur_scale
        sh = base_tr.height() * it.cur_scale
        tr = QRectF(cx - sw * 0.5, cy - sh * 0.5 - 1.0, sw, sh)
        cb = self._close_badge_rect(tr)
        p.save()
        p.setOpacity(max(0.0, min(1.0, it.alpha)))
        p.setPen(QPen(QColor(15, 16, 22, 230), 0.95))
        p.setBrush(QColor("#FF5C5C") if on_close else QColor(22, 24, 32, 244))
        p.drawEllipse(cb)
        ccx, ccy = cb.center().x(), cb.center().y()
        p.setPen(QPen(QColor(255, 255, 255), 1.35, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(QPointF(ccx - 2.6, ccy - 2.6), QPointF(ccx + 2.6, ccy + 2.6))
        p.drawLine(QPointF(ccx + 2.6, ccy - 2.6), QPointF(ccx - 2.6, ccy + 2.6))
        p.restore()


# ---- DPI-Exact Q-Snip Capture Overlay ------------------------------------
class QSnipOverlay(QWidget):
    """Multi-monitor DPI-exact Q-Snip overlay supporting:
      * Quick click (< 0.2s)  -> capture hovered window under cursor (no hide/processEvents race).
      * Hold (>= 0.2s)        -> capture full monitor under cursor.
      * Hold + drag (> 6 px)  -> hide BasketPill, capture drawn rectangle.
    """

    captured = Signal(object, QRect)   # (PIL.Image, Qt logical global QRect)
    cancelled = Signal()

    def __init__(self, basket: BasketPill | None = None, parent=None) -> None:
        super().__init__(parent)
        self._basket = basket
        self._shot: Image.Image | None = None
        self._shot_pix = QPixmap()
        self._virt_qt = QRect()
        self._phys_rect = QRect()
        self._active = False
        self._capturing = False
        self._pressing = False
        self._press_t0 = 0.0
        self._press_global = QPoint()
        self._cur_global = QPoint()
        self._hover_win_qt = QRect()
        self._last_hover_probe = 0.0
        self._dragging = False
        self._hold_ready = False
        self._sel_global = QRect()
        self._basket_hidden = False

        self._hold_timer = QTimer(self)
        self._hold_timer.setSingleShot(True)
        self._hold_timer.setInterval(int(HOLD_FULLSCREEN_S * 1000))
        self._hold_timer.timeout.connect(self._on_hold_timeout)

        flags = Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
        self.setWindowFlags(flags)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setMouseTracking(True)

    @property
    def active(self) -> bool:
        return self._active

    def _skip_hwnds(self) -> set[int]:
        skip: set[int] = set()
        for w in (self, self._basket, getattr(self._basket, "_preview", None), getattr(self._basket, "_toast", None)):
            if w is not None:
                try:
                    wid = int(w.internalWinId()) if hasattr(w, "internalWinId") and w.internalWinId() else 0
                    if wid:
                        skip.add(wid)
                except Exception:
                    pass
        if self._basket is not None and getattr(self._basket, "_island", None) is not None:
            isl = self._basket._island
            try:
                wid = int(isl.internalWinId()) if hasattr(isl, "internalWinId") and isl.internalWinId() else 0
                if wid:
                    skip.add(wid)
            except Exception:
                pass
        return skip

    @Slot()
    def begin(self) -> None:
        if self._capturing:
            return
        if self._active:
            if not self.isVisible():
                self._cleanup()
            else:
                return
        if self._basket is not None:
            self._basket.clear_transient_popups()

        # Hide our process cursor for one DWM frame before grabbing so a software/shadow cursor
        # over the Q-Snip button never gets baked frozen into `_shot`, then show a live CrossCursor.
        self._capturing = True
        hidden_count = 0
        override_set = False
        try:
            QApplication.setOverrideCursor(Qt.CursorShape.BlankCursor)
            override_set = True
            if _IS_WIN:
                _user32.SetCursor(None)
                for _ in range(8):
                    if _user32.ShowCursor(False) < 0:
                        hidden_count += 1
                        break
                    hidden_count += 1
            QApplication.processEvents()
            time.sleep(0.025)
            self._shot, self._phys_rect = _grab_virtual_screen_pil()
        except Exception as exc:
            print(f"[qsnip] capture failed: {exc!r}")
            return
        finally:
            if _IS_WIN:
                for _ in range(hidden_count):
                    _user32.ShowCursor(True)
            if override_set:
                QApplication.restoreOverrideCursor()
            self._capturing = False

        self._virt_qt = _virtual_qt_geometry()
        # Keep QPixmap DPR=1.0 and explicitly blit exact raw (0,0,shot.w,shot.h) -> widget logical size
        # so Windows 125%/150% DPI scaling maps 1:1 to physical screen pixels (zero zoom, zero blur!).
        self._shot_pix = QPixmap.fromImage(_pil_to_qimage(self._shot))
        self._active = True
        self._pressing = False
        self._dragging = False
        self._hold_ready = False
        self._sel_global = QRect()
        self._hover_win_qt = QRect()
        self._basket_hidden = False
        self._cur_global = QCursor.pos()
        self._last_hover_probe = 0.0
        self.setGeometry(self._virt_qt)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.show()
        self.raise_()
        self.activateWindow()
        self._probe_hovered_window()

    @Slot()
    def cancel(self) -> None:
        if not self._active:
            return
        self._cleanup()
        self.cancelled.emit()

    def _cleanup(self) -> None:
        self._hold_timer.stop()
        self._active = False
        self._capturing = False
        self._pressing = False
        self._dragging = False
        self._hold_ready = False
        self._hover_win_qt = QRect()
        if self._basket_hidden and self._basket is not None:
            self._basket_hidden = False
            self._basket.set_hidden_for_drag(False)
        self.hide()

    def _probe_hovered_window(self) -> None:
        phys_w = _window_rect_under_cursor_phys(self._skip_hwnds())
        if phys_w is not None:
            self._hover_win_qt = _phys_rect_to_qt(phys_w, self._virt_qt, self._phys_rect).intersected(self._virt_qt)
        else:
            self._hover_win_qt = QRect()

    def _on_hold_timeout(self) -> None:
        if self._pressing and not self._dragging:
            self._hold_ready = True
            self.update()

    def _emit_crop_qt(self, qt_rect: QRect) -> None:
        shot = self._shot
        vqt = self._virt_qt
        self._cleanup()
        if shot is None:
            return
        inter = qt_rect.intersected(vqt)
        if inter.width() < 4 or inter.height() < 4:
            return
        box = _map_qt_to_phys_box(inter, vqt, shot.size)
        if box[2] - box[0] < 4 or box[3] - box[1] < 4:
            return
        try:
            crop = shot.crop(box)
        except Exception as exc:
            print(f"[qsnip] crop failed: {exc!r}")
            return
        self.captured.emit(crop, inter)

    def _emit_crop_phys(self, phys_r: QRect) -> None:
        shot = self._shot
        prect = self._phys_rect
        vqt = self._virt_qt
        self._cleanup()
        if shot is None:
            return
        inter_p = phys_r.intersected(prect)
        if inter_p.width() < 4 or inter_p.height() < 4:
            return
        box = (
            inter_p.x() - prect.x(),
            inter_p.y() - prect.y(),
            inter_p.x() + inter_p.width() - prect.x(),
            inter_p.y() + inter_p.height() - prect.y(),
        )
        try:
            crop = shot.crop(box)
        except Exception as exc:
            print(f"[qsnip] crop failed: {exc!r}")
            return
        src_qt = _phys_rect_to_qt(inter_p, vqt, prect)
        self.captured.emit(crop, src_qt)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.cancel()
            return
        super().keyPressEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.RightButton:
            self.cancel()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressing = True
            self._dragging = False
            self._hold_ready = False
            self._press_t0 = time.monotonic()
            self._press_global = event.globalPosition().toPoint()
            self._cur_global = self._press_global
            self._sel_global = QRect()
            self._hold_timer.start()
            self.update()

    def mouseMoveEvent(self, event) -> None:
        gp = event.globalPosition().toPoint()
        self._cur_global = gp
        if self._pressing:
            dist = math.hypot(gp.x() - self._press_global.x(), gp.y() - self._press_global.y())
            if not self._dragging and dist > DRAG_THRESHOLD_PX:
                self._dragging = True
                self._hold_ready = False
                self._hold_timer.stop()
                if self._basket is not None and not self._basket_hidden:
                    self._basket_hidden = True
                    self._basket.set_hidden_for_drag(True)
            if self._dragging:
                self._sel_global = QRect(self._press_global, gp).normalized()
            self.update()
        else:
            now = time.monotonic()
            if now - self._last_hover_probe >= 0.06:
                self._last_hover_probe = now
                self._probe_hovered_window()
                self.update()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton or not self._pressing:
            return
        held_s = time.monotonic() - self._press_t0
        self._hold_timer.stop()
        gp = event.globalPosition().toPoint()
        self._pressing = False

        if self._dragging:
            rect = QRect(self._press_global, gp).normalized()
            self._emit_crop_qt(rect)
            return

        if held_s >= HOLD_FULLSCREEN_S or self._hold_ready:
            scr = QGuiApplication.screenAt(gp) or QGuiApplication.primaryScreen()
            sgeo = scr.geometry() if scr is not None else self._virt_qt
            self._emit_crop_qt(sgeo)
            return

        # Quick click -> exact hovered window via Z-order EnumWindows (zero hide / processEvents!).
        phys_w = _window_rect_under_cursor_phys(self._skip_hwnds())
        if phys_w is not None:
            self._emit_crop_phys(phys_w)
            return
        scr = QGuiApplication.screenAt(gp) or QGuiApplication.primaryScreen()
        self._emit_crop_qt(scr.geometry() if scr is not None else self._virt_qt)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        if not self._shot_pix.isNull():
            target = QRectF(0.0, 0.0, float(self.width()), float(self.height()))
            source = QRectF(0.0, 0.0, float(self._shot_pix.width()), float(self._shot_pix.height()))
            p.drawPixmap(target, self._shot_pix, source)

        dim_path = QPainterPath()
        dim_path.addRect(QRectF(0.0, 0.0, float(self.width()), float(self.height())))

        if self._dragging and not self._sel_global.isEmpty():
            loc = QRectF(
                float(self._sel_global.x() - self._virt_qt.x()),
                float(self._sel_global.y() - self._virt_qt.y()),
                float(self._sel_global.width()),
                float(self._sel_global.height()),
            )
            cut = QPainterPath()
            cut.addRoundedRect(loc, 8.0, 8.0)
            p.fillPath(dim_path.subtracted(cut), QColor(6, 7, 11, 112))
            p.setPen(QPen(QColor(255, 255, 255, 232), 1.6))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(loc, 8.0, 8.0)

            # Live physical output pixel dimensions (matches saved PNG 1:1!)
            if self._shot is not None:
                box = _map_qt_to_phys_box(self._sel_global, self._virt_qt, self._shot.size)
                pw, ph = box[2] - box[0], box[3] - box[1]
            else:
                pw, ph = self._sel_global.width(), self._sel_global.height()
            dim_txt = f"{pw} × {ph}"
            f = crisp_font(UI_FONT, 11, QFont.Weight.DemiBold)
            p.setFont(f)
            fm = QFontMetrics(f)
            bw = fm.horizontalAdvance(dim_txt) + 16.0
            bx = max(6.0, min(float(self.width()) - bw - 6.0, loc.left()))
            by = loc.top() - 28.0 if loc.top() > 36.0 else loc.bottom() + 8.0
            br = QRectF(bx, by, bw, 22.0)
            p.setPen(QPen(QColor(255, 255, 255, 72), 1.0))
            p.setBrush(QColor(14, 15, 22, 236))
            p.drawRoundedRect(br, 11.0, 11.0)
            p.setPen(QColor(246, 247, 252))
            p.drawText(br, int(Qt.AlignmentFlag.AlignCenter), dim_txt)
        elif self._hold_ready:
            p.fillPath(dim_path, QColor(6, 7, 11, 64))
            scr = QGuiApplication.screenAt(self._cur_global) or QGuiApplication.primaryScreen()
            if scr is not None:
                sg = scr.geometry()
                sr = QRectF(
                    float(sg.x() - self._virt_qt.x()) + 4.0,
                    float(sg.y() - self._virt_qt.y()) + 4.0,
                    float(sg.width()) - 8.0,
                    float(sg.height()) - 8.0,
                )
                p.setPen(QPen(QColor(126, 242, 166, 230), 2.6))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRoundedRect(sr, 12.0, 12.0)
        else:
            if not self._hover_win_qt.isEmpty():
                loc = QRectF(
                    float(self._hover_win_qt.x() - self._virt_qt.x()),
                    float(self._hover_win_qt.y() - self._virt_qt.y()),
                    float(self._hover_win_qt.width()),
                    float(self._hover_win_qt.height()),
                )
                cut = QPainterPath()
                cut.addRoundedRect(loc, 8.0, 8.0)
                p.fillPath(dim_path.subtracted(cut), QColor(6, 7, 11, 62))
                p.setPen(QPen(QColor(255, 255, 255, 165), 1.6))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRoundedRect(loc, 8.0, 8.0)
            else:
                p.fillPath(dim_path, QColor(6, 7, 11, 46))


if __name__ == "__main__":
    app = QApplication(sys.argv)
    if theme is not None:
        theme.apply(app)
    from island import StatusIsland

    isl = StatusIsland()
    isl.enable_welcome(True)
    isl.enter_welcome()
    basket = BasketPill(isl)
    snip = QSnipOverlay(basket=basket)
    basket.snip_requested.connect(snip.begin)
    isl.snip_requested.connect(snip.begin)
    isl.snip_folder_requested.connect(basket.open_screenshots_folder)
    snip.captured.connect(lambda img, rect: basket.add_snip(img, rect))
    QTimer.singleShot(3000, lambda: isl.on_active_changed(True))
    sys.exit(app.exec())
