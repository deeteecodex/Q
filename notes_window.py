"""notes_window.py - Q-Notes: floating smoked liquid-glass desktop notes for Q.

Features:
* Q-native dark smoked-glass aesthetic & vector Q monogram branding.
* Minimal iOS-style open animation (smooth scale + fade) and soft fade-out on close.
* Magnetic desktop corners (multi-monitor aware) + smooth animated vertical edge-dock tab.
* Direct inline Accessibility Settings bar (opacity, font size, spacing, contrast, motion, snap).
* True Win+D Desktop presence on Windows 11 (unpinned attaches to Progman/WorkerW).
"""

from __future__ import annotations

import ctypes
import json
import math
import os
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import (
    QEvent,
    QEasingCurve,
    QParallelAnimationGroup,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRect,
    QRectF,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QKeySequence,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
    QShortcut,
    QTextBlockFormat,
    QTextCursor,
)
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSlider,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

try:
    from ui_fx import DATA_DIR, UI_FONT, crisp_font
except Exception:
    UI_FONT = "Google Sans"
    DATA_DIR = Path(__file__).parent / "data"

    def crisp_font(family: str, px: int, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
        f = QFont(family)
        f.setFamilies([family, "Segoe UI Variable", "Segoe UI", "Inter"])
        f.setPixelSize(px)
        f.setWeight(weight)
        f.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
        f.setStyleStrategy(QFont.StyleStrategy.PreferAntialias | QFont.StyleStrategy.PreferQuality)
        return f

# ---- Tunables ------------------------------------------------------------
NOTES_DIR = DATA_DIR / "notes"
NOTES_FILE = NOTES_DIR / "notes.json"
STATE_FILE = NOTES_DIR / "ui_state.json"

JELLY_PAD = 16           # invisible outer padding so jelly skew/shadow never clips
DEFAULT_W = 468
DEFAULT_H = 528
MIN_W = 320
MIN_H = 230
HEADER_H = 44
SETTINGS_H = 38
FOOTER_H = 34
COLLAPSED_H = HEADER_H + JELLY_PAD * 2 + 4
EDGE_TAB_W = 36
EDGE_TAB_H = 164
SIDEBAR_W = 196
TITLE_MIN_W = 60
TITLE_MAX_W = 195
CORNER_R = 18.0
RESIZE_EDGE = 12

# Magnetic corners & edge-docking thresholds
CORNER_MARGIN = 14       # flush distance from screen edge
MAGNET_RADIUS = 56       # attraction radius around each corner
EDGE_FORCE_PX = 46       # push past left/right edge to trigger vertical minimize

# Minimal iOS-style open/close & edge-dock transition timings (ms)
IOS_OPEN_MS = 260
IOS_CLOSE_MS = 200
EDGE_DOCK_MS = 300
EDGE_UNDOCK_MS = 320
SETTINGS_ANIM_MS = 210
CORNER_SNAP_MS = 150

BG_PRESETS = (
    ("Ghost", 132),
    ("Smoked", 196),
    ("Deep", 242),
)
DEFAULT_BG_ALPHA = 196
MIN_BG_ALPHA = 88
MAX_BG_ALPHA = 250

# Q signature smoked monochrome + subtle cool-ice accent
ACCENT = QColor("#D4D8E8")
ACCENT_GLOW = QColor("#A5B4FC")
CHECK_EMPTY = "☐ "
CHECK_DONE = "☑ "
SAVE_DEBOUNCE_MS = 350
UNDO_MS = 5000
LINE_SPACINGS = (("Compact", 120), ("Comfy", 136), ("Airy", 156))
# --------------------------------------------------------------------------

# ---- Win32 Desktop Owner helpers (Win+D persistence) ---------------------
_IS_WIN = sys.platform == "win32"
if _IS_WIN:
    _user32 = ctypes.windll.user32
    _GWLP_HWNDPARENT = -8
    _HWND_TOP = ctypes.c_void_p(0)
    _HWND_TOPMOST = ctypes.c_void_p(-1)
    _HWND_NOTOPMOST = ctypes.c_void_p(-2)
    _SWP_NOMOVE = 0x0002
    _SWP_NOSIZE = 0x0001
    _SWP_NOACTIVATE = 0x0010
    _SWP_SHOWWINDOW = 0x0040
    try:
        _SetWindowLongPtr = _user32.SetWindowLongPtrW
    except AttributeError:
        _SetWindowLongPtr = _user32.SetWindowLongW
    _SetWindowLongPtr.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
    _SetWindowLongPtr.restype = ctypes.c_void_p
    _user32.SetWindowPos.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, ctypes.c_int, ctypes.c_uint,
    ]
    _user32.SetWindowPos.restype = ctypes.c_bool


def _find_desktop_owner_hwnd() -> int:
    if not _IS_WIN:
        return 0
    try:
        progman = int(_user32.FindWindowW("Progman", None) or 0)
        if progman and _user32.FindWindowExW(ctypes.c_void_p(progman), None, "SHELLDLL_DefView", None):
            return progman
        found = [0]
        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def _cb(hwnd, _lp):
            if _user32.FindWindowExW(hwnd, None, "SHELLDLL_DefView", None):
                found[0] = int(hwnd)
                return False
            return True

        _user32.EnumWindows(WNDENUMPROC(_cb), 0)
        return found[0] or progman
    except Exception:
        return 0


def _apply_win_desktop_owner(hwnd: int, *, pinned: bool) -> None:
    if not _IS_WIN or not hwnd:
        return
    try:
        owner = 0 if pinned else _find_desktop_owner_hwnd()
        _SetWindowLongPtr(ctypes.c_void_p(hwnd), _GWLP_HWNDPARENT, ctypes.c_void_p(owner))
        z = _HWND_TOPMOST if pinned else _HWND_NOTOPMOST
        _user32.SetWindowPos(
            ctypes.c_void_p(hwnd), z, 0, 0, 0, 0,
            _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOACTIVATE | _SWP_SHOWWINDOW,
        )
    except Exception:
        pass


def _bring_to_front_win(hwnd: int, *, pinned: bool) -> None:
    if not _IS_WIN or not hwnd:
        return
    try:
        z = _HWND_TOPMOST if pinned else _HWND_TOP
        _user32.SetWindowPos(
            ctypes.c_void_p(hwnd), z, 0, 0, 0, 0,
            _SWP_NOMOVE | _SWP_NOSIZE | _SWP_SHOWWINDOW,
        )
    except Exception:
        pass


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _atomic_write_json(path: Path, payload: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except Exception:
        pass


def _read_json(path: Path) -> dict | None:
    try:
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return None


def _rel_time(iso_str: str) -> str:
    try:
        dt = datetime.fromisoformat(iso_str)
        delta = max(0, int((datetime.now().astimezone() - dt).total_seconds()))
    except Exception:
        return ""
    if delta < 45:
        return "now"
    if delta < 3600:
        return f"{delta // 60}m"
    if delta < 86400:
        return f"{delta // 3600}h"
    return f"{delta // 86400}d"


class _NotesStore:
    def __init__(self) -> None:
        self.notes: list[dict] = []
        self.load()

    def load(self) -> None:
        data = _read_json(NOTES_FILE)
        raw = data.get("notes") if isinstance(data, dict) else None
        if isinstance(raw, list):
            self.notes = [n for n in raw if isinstance(n, dict) and isinstance(n.get("id"), str)]
        if not self.notes:
            self.notes = [{
                "id": uuid.uuid4().hex[:10],
                "title": "Quick Note",
                "body": "",
                "updated_at": _now_iso(),
            }]
            self.save()

    def save(self) -> None:
        _atomic_write_json(NOTES_FILE, {"version": 1, "notes": self.notes})

    def get(self, note_id: str) -> dict | None:
        for n in self.notes:
            if n["id"] == note_id:
                return n
        return None

    def create(self, title: str = "Untitled", body: str = "") -> dict:
        note = {
            "id": uuid.uuid4().hex[:10],
            "title": title.strip() or "Untitled",
            "body": body,
            "updated_at": _now_iso(),
        }
        self.notes.insert(0, note)
        self.save()
        return note

    def update(self, note_id: str, *, title: str | None = None, body: str | None = None) -> None:
        n = self.get(note_id)
        if n is None:
            return
        if title is not None:
            n["title"] = title
        if body is not None:
            n["body"] = body
        n["updated_at"] = _now_iso()
        self.notes.sort(key=lambda x: x.get("updated_at", ""), reverse=True)
        self.save()

    def remove(self, note_id: str) -> tuple[int, dict] | None:
        for i, n in enumerate(self.notes):
            if n["id"] == note_id:
                removed = self.notes.pop(i)
                if not self.notes:
                    self.notes.append({
                        "id": uuid.uuid4().hex[:10],
                        "title": "Quick Note",
                        "body": "",
                        "updated_at": _now_iso(),
                    })
                self.save()
                return i, removed
        return None

    def restore(self, idx: int, note: dict) -> None:
        idx = max(0, min(len(self.notes), idx))
        self.notes.insert(idx, note)
        self.save()


# ---- Vertical Edge Hover Pin Mitosis Pill (exact split_pill.py physics) --
_MITOSIS_PROF = {
    "stretch_dur": 0.34,
    "merge_dur": 0.30,
    "gap_px": 10.0,
    "pos_k": 290.0,
    "pos_c": 14.5,
    "snap_vel": 185.0,
    "jelly_k": 360.0,
    "jelly_c": 12.2,
    "jelly_kick": -82.0,
    "neck_ratio": 0.94,
    "neck_power": 1.12,
    "drop_r": 3.6,
    "drop_dur": 0.22,
}
_MITOSIS_PILL_W = float(EDGE_TAB_W)   # exact match to vertical NOTES tab width
_MITOSIS_PILL_H = float(EDGE_TAB_W)   # crisp circular 36x36 Pin droplet
_MITOSIS_OVERLAP_Y = 24.0


def _ease_in_out_cubic(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 4.0 * t * t * t if t < 0.5 else 1.0 - ((-2.0 * t + 2.0) ** 3) * 0.5


def _lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


class _EdgePinMitosisPill(QWidget):
    """Compact circular Pin-on-Top droplet that buds VERTICALLY straight out of the
    vertical NOTES edge tab (downward, or upward near the screen bottom) using
    split_pill.py's exact liquid mitosis bridge, snap micro-droplet, and jelly settle."""

    pin_clicked = Signal()
    hover_changed = Signal(bool)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._dir = "down"            # "down" | "up" (flips up automatically near bottom edge)
        self._pinned = False
        self._bg_alpha = DEFAULT_BG_ALPHA
        self._hovered = False
        self._phase = "hidden"        # "hidden" | "stretching" | "settled" | "merging"
        self._phase_t = 0.0
        self._offset_y = 0.0
        self._offset_v = 0.0
        self._jelly_y = 0.0
        self._jelly_v = 0.0
        self._grow_t = 0.0
        self._shell_alpha = 0.0
        self._text_alpha = 0.0
        self._has_bridge = False
        self._bridge_pinch = 0.0
        self._drop_age = 99.0
        self._drop_y = 0.0
        self._last_t = time.monotonic()

        flags = Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMouseTracking(True)

        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)

    def _anchor_geometry(self, tab_global: QRect) -> None:
        win_w = int(_MITOSIS_PILL_W) + 24
        win_h = int(_MITOSIS_OVERLAP_Y + _MITOSIS_PROF["gap_px"] + _MITOSIS_PILL_H) + 26
        cx = tab_global.left() + int(tab_global.width() * 0.5)
        x = cx - win_w // 2

        scr = QGuiApplication.screenAt(tab_global.center()) or QGuiApplication.primaryScreen()
        sg = scr.availableGeometry() if scr is not None else QRect(0, 0, 1920, 1080)
        space_below = sg.bottom() - tab_global.bottom()
        self._dir = "down" if space_below >= (_MITOSIS_PILL_H + _MITOSIS_PROF["gap_px"] + 16) else "up"

        if self._dir == "down":
            # Weld top edge overlap onto the vertical tab's bottom cap
            y = tab_global.bottom() - int(_MITOSIS_OVERLAP_Y)
        else:
            # Flip cleanly upward near the bottom of the screen
            y = tab_global.top() - win_h + int(_MITOSIS_OVERLAP_Y)
        self.setGeometry(x, y, win_w, win_h)

    def show_from_tab(self, tab_global: QRect, side: str, *, pinned: bool, bg_alpha: int) -> None:
        self._pinned = bool(pinned)
        self._bg_alpha = bg_alpha
        self.setToolTip("Pinned on top — click to unpin" if self._pinned else "Pin on top")
        self._anchor_geometry(tab_global)

        if self._phase in ("stretching", "settled"):
            self.update()
            return
        if self._phase == "merging":
            self._phase = "stretching"
            self._phase_t = max(0.0, 1.0 - self._phase_t)
        else:
            self._phase = "stretching"
            self._phase_t = 0.0
            self._offset_y = -_MITOSIS_PILL_H * 0.70
            self._offset_v = 0.0
            self._jelly_y = 0.0
            self._jelly_v = 0.0
            self._grow_t = 0.22
            self._shell_alpha = 0.0
            self._text_alpha = 0.0
            self._has_bridge = True
            self._bridge_pinch = 0.0
            self._drop_age = 99.0
        self._last_t = time.monotonic()
        self.show()
        self.raise_()
        if not self._timer.isActive():
            self._timer.start()

    def set_pinned_state(self, pinned: bool) -> None:
        self._pinned = bool(pinned)
        self.setToolTip("Pinned on top — click to unpin" if self._pinned else "Pin on top")
        self._jelly_v = -58.0  # tactile confirmation bounce
        if not self._timer.isActive():
            self._last_t = time.monotonic()
            self._timer.start()
        self.update()

    def merge_back(self) -> None:
        if self._phase in ("hidden", "merging"):
            return
        self._phase = "merging"
        self._phase_t = 0.0
        self._last_t = time.monotonic()
        if not self._timer.isActive():
            self._timer.start()

    def hide_now(self) -> None:
        self._timer.stop()
        self._phase = "hidden"
        self._hovered = False
        self._has_bridge = False
        self.hide()

    def _step_springs(self, dt: float, step_pos: bool) -> None:
        p = _MITOSIS_PROF
        if step_pos:
            f = (p["gap_px"] - self._offset_y) * p["pos_k"] - self._offset_v * p["pos_c"]
            self._offset_v += f * dt
            self._offset_y += self._offset_v * dt
        jf = (0.0 - self._jelly_y) * p["jelly_k"] - self._jelly_v * p["jelly_c"]
        self._jelly_v += jf * dt
        self._jelly_y += self._jelly_v * dt

    def _tick(self) -> None:
        now = time.monotonic()
        dt = max(0.004, min(0.04, now - self._last_t))
        self._last_t = now
        p = _MITOSIS_PROF
        self._drop_age += dt

        if self._phase == "stretching":
            self._phase_t += dt / p["stretch_dur"]
            u = min(1.0, self._phase_t)
            eu = _ease_in_out_cubic(u)
            self._offset_y = _lerp(-_MITOSIS_PILL_H * 0.70, p["gap_px"] * 0.68, eu)
            self._grow_t = 0.22 + 0.56 * eu
            self._shell_alpha = min(1.0, u * 3.2)
            self._text_alpha = max(0.0, (u - 0.68) / 0.32) * 0.35
            self._has_bridge = True
            self._bridge_pinch = max(0.0, (u - 0.14) / 0.86)
            self._jelly_y = math.sin(u * math.pi) * 3.8
            self._jelly_v = 0.0
            self._step_springs(dt, step_pos=False)

            if u >= 1.0:
                self._phase = "settled"
                self._phase_t = 0.0
                self._has_bridge = False
                self._offset_v = p["snap_vel"]
                self._jelly_v = p["jelly_kick"]
                self._drop_age = 0.0
                self._drop_y = _MITOSIS_OVERLAP_Y + max(2.0, self._offset_y * 0.45)

        elif self._phase == "settled":
            self._phase_t += dt
            self._has_bridge = False
            self._grow_t += (1.0 - self._grow_t) * min(1.0, dt * 13.0)
            self._shell_alpha = 1.0
            self._text_alpha += (1.0 - self._text_alpha) * min(1.0, dt * 11.0)
            self._step_springs(dt, step_pos=True)
            if (
                abs(self._offset_y - p["gap_px"]) < 0.08
                and abs(self._offset_v) < 0.4
                and abs(self._jelly_y) < 0.08
                and abs(self._jelly_v) < 0.4
                and self._drop_age > p["drop_dur"]
                and self._text_alpha > 0.995
            ):
                self._offset_y = p["gap_px"]
                self._jelly_y = 0.0
                self._text_alpha = 1.0
                self._timer.stop()

        elif self._phase == "merging":
            self._phase_t += dt / p["merge_dur"]
            u = min(1.0, self._phase_t)
            eu = _ease_in_out_cubic(u)
            self._offset_y = _lerp(p["gap_px"], -_MITOSIS_PILL_H * 0.72, eu)
            self._grow_t = max(0.0, 1.0 - eu * 0.85)
            self._text_alpha = max(0.0, 1.0 - u * 3.5)
            self._shell_alpha = max(0.0, 1.0 - max(0.0, (u - 0.65) / 0.35))
            if 0.12 < u < 0.90:
                self._has_bridge = True
                self._bridge_pinch = max(0.0, 1.0 - (u - 0.12) / 0.58)
            else:
                self._has_bridge = False
            self._step_springs(dt, step_pos=False)
            if u >= 1.0:
                self.hide_now()
                return

        self.update()

    def enterEvent(self, event) -> None:
        self._hovered = True
        self.hover_changed.emit(True)
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self.hover_changed.emit(False)
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._phase in ("stretching", "settled"):
            self.pin_clicked.emit()
            event.accept()
            return
        super().mousePressEvent(event)

    def _build_mitosis_path(self, pill_rect: QRectF, edge_y: float, cx: float) -> tuple[QPainterPath, QPainterPath]:
        """Return (raw_shape, parent_tab_path) connecting the parent tab's bottom cap to the
        budding Pin droplet via a vertical hourglass neck. Subtracting/clipping out
        parent_tab_path removes ALL overlap shadow and the flat internal cap line."""
        w = pill_rect.width()
        r = w * 0.5
        pill_path = QPainterPath()
        pill_path.addRoundedRect(pill_rect, r, r)

        tab_r = EDGE_TAB_W * 0.5
        tab_rect = QRectF(cx - tab_r, edge_y - float(EDGE_TAB_H), float(EDGE_TAB_W), float(EDGE_TAB_H))
        tab_path = QPainterPath()
        tab_path.addRoundedRect(tab_rect, CORNER_R, CORNER_R)

        if not self._has_bridge:
            return pill_path, tab_path
        p = _MITOSIS_PROF
        pinch = max(0.0, min(1.0, self._bridge_pinch))
        neck_half = r * p["neck_ratio"] * ((1.0 - pinch) ** p["neck_power"])
        if neck_half < 1.3:
            return pill_path, tab_path

        y_top = edge_y - tab_r * 0.96
        y_bot = pill_rect.top() + r * 0.96
        if y_bot <= y_top + 2.0:
            return pill_path, tab_path
        mid_y = (y_top + y_bot) * 0.5
        cap_x = min(tab_r, r) * _lerp(0.98, 0.78, pinch)
        ctrl = max(3.0, (y_bot - y_top) * 0.24)

        bridge = QPainterPath()
        bridge.moveTo(cx - cap_x, y_top)
        bridge.cubicTo(cx - neck_half, mid_y - ctrl, cx - neck_half, mid_y + ctrl, cx - cap_x, y_bot)
        bridge.lineTo(cx + cap_x, y_bot)
        bridge.cubicTo(cx + neck_half, mid_y + ctrl, cx + neck_half, mid_y - ctrl, cx + cap_x, y_top)
        bridge.closeSubpath()
        return pill_path.united(bridge), tab_path

    def paintEvent(self, event) -> None:
        if self._phase == "hidden" or self._shell_alpha <= 0.01:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        w_tot = float(self.width())
        h_tot = float(self.height())
        cx = w_tot * 0.5
        # Paint in canonical downward direction; mirror Y when budding upward near screen bottom.
        if self._dir == "up":
            p.save()
            p.translate(0.0, h_tot)
            p.scale(1.0, -1.0)

        base_h = _lerp(_MITOSIS_PILL_W * 0.78, _MITOSIS_PILL_H, self._grow_t)
        ph = max(18.0, base_h + self._jelly_y)
        pw = max(18.0, _MITOSIS_PILL_W - self._jelly_y * 0.42)
        py = _MITOSIS_OVERLAP_Y + self._offset_y
        pill_rect = QRectF(cx - pw * 0.5, py, pw, ph)
        shape, tab_path = self._build_mitosis_path(pill_rect, _MITOSIS_OVERLAP_Y, cx)

        # Clip strictly to the EXTERIOR of the parent vertical NOTES tab so we NEVER paint
        # double-alpha dark shadow or a flat horizontal cap line over the tab!
        full_canvas = QPainterPath()
        full_canvas.addRect(QRectF(-2.0, -2.0, w_tot + 4.0, h_tot + 4.0))
        exterior_clip = full_canvas.subtracted(tab_path)

        alpha = max(0.0, min(1.0, self._shell_alpha))
        bg_a = int(min(252, self._bg_alpha + (18 if self._hovered else 0)) * alpha)

        p.save()
        p.setClipPath(exterior_clip)

        # Subtle matching drop shadow outside the parent tab only
        p.setPen(Qt.PenStyle.NoPen)
        for pad, sa in ((3.5, 20), (1.8, 34)):
            p.setBrush(QColor(0, 0, 0, int(sa * alpha)))
            shadow_r = pill_rect.adjusted(-pad, -pad + 1.0, pad, pad + 2.0)
            p.drawRoundedRect(shadow_r, shadow_r.width() * 0.5, shadow_r.width() * 0.5)

        # Exact same smoked obsidian glass gradient as _paint_card_surface (seamless weld!)
        fill = QLinearGradient(pill_rect.topLeft(), pill_rect.bottomRight())
        fill.setColorAt(0.0, QColor(18, 19, 25, min(255, bg_a + 4)))
        fill.setColorAt(0.55, QColor(13, 14, 19, bg_a))
        fill.setColorAt(1.0, QColor(9, 10, 14, max(65, bg_a - 10)))
        p.setBrush(fill)
        p.drawPath(shape)

        # Rim stroke clipped to exterior only -> flows seamlessly out of the tab's curved cap
        if self._pinned:
            rim = QColor(ACCENT_GLOW.red(), ACCENT_GLOW.green(), ACCENT_GLOW.blue(), int(185 * alpha))
        elif self._hovered:
            rim = QColor(255, 255, 255, int(130 * alpha))
        else:
            rim = QColor(255, 255, 255, int(44 * alpha))
        p.setPen(QPen(rim, 1.15))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(shape)

        # Evaporating snap micro-droplet on the vertical gap centerline (outside tab only)
        prof = _MITOSIS_PROF
        if 0.0 <= self._drop_age < prof["drop_dur"]:
            du = self._drop_age / prof["drop_dur"]
            dr = prof["drop_r"] * (1.0 - du * 0.72)
            da = int((1.0 - du) * 190)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(220, 224, 240, da))
            p.drawEllipse(QPointF(cx, self._drop_y), dr, dr)
        p.restore()

        if self._dir == "up":
            p.restore()
            real_rect = QRectF(pill_rect.left(), h_tot - pill_rect.bottom(), pill_rect.width(), pill_rect.height())
        else:
            real_rect = pill_rect

        # Upright centered Pin icon
        ta = max(0.0, min(1.0, self._text_alpha * alpha))
        if ta > 0.04:
            p.save()
            p.setOpacity(ta)
            col = ACCENT_GLOW if self._pinned else (QColor(255, 255, 255) if self._hovered else QColor(222, 226, 238))
            p.setPen(QPen(col, 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            p.setBrush(QColor(col.red(), col.green(), col.blue(), 90) if self._pinned else Qt.BrushStyle.NoBrush)
            ix, iy = real_rect.center().x(), real_rect.center().y()
            s = 5.4
            head = QPainterPath()
            head.moveTo(ix - s * 0.62, iy - s * 1.0)
            head.lineTo(ix + s * 0.62, iy - s * 1.0)
            head.lineTo(ix + s * 0.40, iy - s * 0.2)
            head.lineTo(ix + s * 0.90, iy + s * 0.16)
            head.lineTo(ix - s * 0.90, iy + s * 0.16)
            head.lineTo(ix - s * 0.40, iy - s * 0.2)
            head.closeSubpath()
            p.drawPath(head)
            p.drawLine(QPointF(ix, iy + s * 0.16), QPointF(ix, iy + s * 1.12))
            p.restore()


# ---- Q Monogram Brand Badge ----------------------------------------------
class _QBrandBadge(QWidget):
    """Minimalist geometric Q monogram + tracked NOTES tag."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setFixedSize(64, 24)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # Smoked pill backing
        pill = QRectF(0.5, 2.0, 20.0, 20.0)
        p.setPen(QPen(QColor(255, 255, 255, 58), 1.0))
        p.setBrush(QColor(255, 255, 255, 14))
        p.drawRoundedRect(pill, 6.0, 6.0)

        # Crisp geometric 'Q' glyph
        cx, cy = pill.center().x(), pill.center().y()
        p.setPen(QPen(QColor(246, 247, 252), 1.65, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(cx - 0.3, cy - 0.3), 4.4, 4.4)
        p.drawLine(QPointF(cx + 1.8, cy + 1.8), QPointF(cx + 5.1, cy + 5.1))

        # Tracked micro-label: NOTES
        f = crisp_font(UI_FONT, 9, QFont.Weight.DemiBold)
        f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1.3)
        p.setFont(f)
        p.setPen(QColor(200, 204, 218, 165))
        p.drawText(QRectF(25.0, 0.0, 39.0, 24.0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, "NOTES")


class _GlassIconButton(QPushButton):
    def __init__(self, icon_name: str, tooltip: str = "", size: int = 26, parent=None) -> None:
        super().__init__(parent)
        self._icon = icon_name
        self._hover = False
        self._active = False
        self.setFixedSize(size, size)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        if tooltip:
            self.setToolTip(tooltip)
        self.setStyleSheet("background: transparent; border: none;")

    def set_active(self, active: bool) -> None:
        self._active = bool(active)
        self.update()

    def set_icon_name(self, name: str) -> None:
        self._icon = name
        self.update()

    def enterEvent(self, event) -> None:
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = float(self.width()), float(self.height())
        if self._hover or self._active:
            bg = QColor(255, 255, 255, 34 if self._active else 18)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(bg)
            p.drawRoundedRect(QRectF(1.0, 1.0, w - 2.0, h - 2.0), 7.0, 7.0)

        col = QColor(255, 255, 255) if self._active else (QColor(242, 244, 248) if self._hover else QColor(186, 190, 204))
        if self._icon == "close" and self._hover:
            col = QColor("#FF7A7A")
        p.setPen(QPen(col, 1.55, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(Qt.BrushStyle.NoBrush)

        cx, cy = w * 0.5, h * 0.5
        s = min(w, h) * 0.23
        if self._icon == "menu":
            for dy in (-s * 0.85, 0.0, s * 0.85):
                p.drawLine(QPointF(cx - s * 1.1, cy + dy), QPointF(cx + s * 1.1, cy + dy))
        elif self._icon == "sliders":
            for dy, kx in ((-s * 0.75, -s * 0.35), (0.0, s * 0.45), (s * 0.75, -s * 0.1)):
                p.drawLine(QPointF(cx - s * 1.1, cy + dy), QPointF(cx + s * 1.1, cy + dy))
                p.setBrush(col)
                p.drawEllipse(QPointF(cx + kx, cy + dy), 1.8, 1.8)
                p.setBrush(Qt.BrushStyle.NoBrush)
        elif self._icon == "plus":
            p.drawLine(QPointF(cx - s, cy), QPointF(cx + s, cy))
            p.drawLine(QPointF(cx, cy - s), QPointF(cx, cy + s))
        elif self._icon == "pin":
            if self._active:
                p.setBrush(QColor(255, 255, 255, 70))
            head = QPainterPath()
            head.moveTo(cx - s * 0.6, cy - s * 1.0)
            head.lineTo(cx + s * 0.6, cy - s * 1.0)
            head.lineTo(cx + s * 0.4, cy - s * 0.2)
            head.lineTo(cx + s * 0.88, cy + s * 0.15)
            head.lineTo(cx - s * 0.88, cy + s * 0.15)
            head.lineTo(cx - s * 0.4, cy - s * 0.2)
            head.closeSubpath()
            p.drawPath(head)
            p.drawLine(QPointF(cx, cy + s * 0.15), QPointF(cx, cy + s * 1.1))
        elif self._icon == "collapse":
            p.drawLine(QPointF(cx - s * 0.9, cy + s * 0.15), QPointF(cx + s * 0.9, cy + s * 0.15))
        elif self._icon == "expand":
            p.drawRoundedRect(QRectF(cx - s * 0.85, cy - s * 0.8, s * 1.7, s * 1.6), 2.4, 2.4)
        elif self._icon == "close":
            p.drawLine(QPointF(cx - s * 0.8, cy - s * 0.8), QPointF(cx + s * 0.8, cy + s * 0.8))
            p.drawLine(QPointF(cx + s * 0.8, cy - s * 0.8), QPointF(cx - s * 0.8, cy + s * 0.8))
        elif self._icon == "check_box":
            p.drawRoundedRect(QRectF(cx - s * 0.9, cy - s * 0.9, s * 1.8, s * 1.8), 2.5, 2.5)
            ck = QPainterPath()
            ck.moveTo(cx - s * 0.42, cy + s * 0.05)
            ck.lineTo(cx - s * 0.06, cy + s * 0.4)
            ck.lineTo(cx + s * 0.5, cy - s * 0.32)
            p.drawPath(ck)
        elif self._icon == "copy":
            p.drawRoundedRect(QRectF(cx - s * 0.32, cy - s * 0.85, s * 1.2, s * 1.4), 2.0, 2.0)
            p.drawLine(QPointF(cx - s * 0.85, cy - s * 0.25), QPointF(cx - s * 0.85, cy + s * 0.9))
            p.drawLine(QPointF(cx - s * 0.85, cy + s * 0.9), QPointF(cx + s * 0.2, cy + s * 0.9))
        elif self._icon == "trash":
            p.drawLine(QPointF(cx - s * 0.9, cy - s * 0.58), QPointF(cx + s * 0.9, cy - s * 0.58))
            p.drawLine(QPointF(cx - s * 0.32, cy - s * 0.92), QPointF(cx + s * 0.32, cy - s * 0.92))
            p.drawRoundedRect(QRectF(cx - s * 0.65, cy - s * 0.56, s * 1.3, s * 1.56), 2.0, 2.0)


class _MiniTogglePill(QPushButton):
    """Compact accessibility toggle chip inside the direct settings bar."""

    def __init__(self, text: str, tooltip: str = "", parent=None) -> None:
        super().__init__(text, parent)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFont(crisp_font(UI_FONT, 10, QFont.Weight.DemiBold))
        if tooltip:
            self.setToolTip(tooltip)
        self.setStyleSheet(
            "QPushButton {"
            "  background: rgba(255, 255, 255, 10);"
            "  border: 1px solid rgba(255, 255, 255, 22);"
            "  border-radius: 6px;"
            "  color: rgba(210, 214, 226, 200);"
            "  padding: 2px 7px;"
            "}"
            "QPushButton:hover { background: rgba(255, 255, 255, 22); color: #FFFFFF; }"
            "QPushButton:checked {"
            "  background: rgba(255, 255, 255, 42);"
            "  border: 1px solid rgba(255, 255, 255, 115);"
            "  color: #FFFFFF;"
            "}"
        )


class _GlassMoodDot(QPushButton):
    def __init__(self, label: str, alpha: int, parent=None) -> None:
        super().__init__(parent)
        self.alpha_val = alpha
        self._active = False
        self._hover = False
        self.setFixedSize(16, 16)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setToolTip(f"{label} glass (text stays 100% sharp)")
        self.setStyleSheet("background: transparent; border: none;")

    def set_active(self, on: bool) -> None:
        self._active = bool(on)
        self.update()

    def enterEvent(self, event) -> None:
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        cx, cy = self.width() * 0.5, self.height() * 0.5
        r = 4.6 if (self._active or self._hover) else 3.8
        ring = QColor(255, 255, 255, 225) if self._active else QColor(255, 255, 255, 115 if self._hover else 62)
        fill_a = int(38 + (self.alpha_val / 255.0) * 195)
        p.setPen(QPen(ring, 1.4 if self._active else 1.0))
        p.setBrush(QColor(18, 20, 26, fill_a))
        p.drawEllipse(QPointF(cx, cy), r, r)


class _CompactTitleEdit(QLineEdit):
    committed = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setFont(crisp_font(UI_FONT, 13, QFont.Weight.DemiBold))
        self.setPlaceholderText("Untitled")
        self.setMaxLength(64)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.setStyleSheet(
            "QLineEdit {"
            "  background: transparent;"
            "  border: none;"
            "  border-bottom: 1px solid transparent;"
            "  color: #FFFFFF;"
            "  padding: 2px 6px;"
            "  selection-background-color: rgba(165, 180, 252, 90);"
            "}"
            "QLineEdit:hover { background: rgba(255, 255, 255, 12); border-radius: 6px; }"
            "QLineEdit:focus { background: rgba(255, 255, 255, 18); border-radius: 6px; border-bottom: 1px solid rgba(255, 255, 255, 120); }"
        )
        self.textChanged.connect(self._fit_width)
        self._fit_width()

    def _fit_width(self) -> None:
        fm = QFontMetrics(self.font())
        sample = self.text() or self.placeholderText()
        w = fm.horizontalAdvance(sample) + 18
        self.setFixedWidth(max(TITLE_MIN_W, min(TITLE_MAX_W, w)))

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Escape):
            self.committed.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class _NoteRowWidget(QWidget):
    delete_clicked = Signal(str)

    def __init__(self, note_id: str, title: str, preview: str, age: str, parent=None) -> None:
        super().__init__(parent)
        self.note_id = note_id
        self.setStyleSheet("background: transparent;")

        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 6, 4, 6)
        lay.setSpacing(4)

        col = QVBoxLayout()
        col.setSpacing(1)
        top = QHBoxLayout()
        top.setSpacing(4)
        t_lbl = QLabel(title or "Untitled")
        t_lbl.setFont(crisp_font(UI_FONT, 12, QFont.Weight.DemiBold))
        t_lbl.setStyleSheet("color: #F4F5F8; background: transparent;")
        top.addWidget(t_lbl, 1)
        if age:
            a_lbl = QLabel(age)
            a_lbl.setFont(crisp_font(UI_FONT, 10))
            a_lbl.setStyleSheet("color: rgba(195, 200, 214, 145); background: transparent;")
            top.addWidget(a_lbl)
        col.addLayout(top)

        if preview:
            p_lbl = QLabel(preview)
            p_lbl.setFont(crisp_font(UI_FONT, 11))
            p_lbl.setStyleSheet("color: rgba(200, 206, 220, 140); background: transparent;")
            col.addWidget(p_lbl)
        lay.addLayout(col, 1)

        self._del = _GlassIconButton("close", "Delete note", size=20)
        self._del.setVisible(False)
        self._del.clicked.connect(lambda: self.delete_clicked.emit(self.note_id))
        lay.addWidget(self._del)

    def enterEvent(self, event) -> None:
        self._del.setVisible(True)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._del.setVisible(False)
        super().leaveEvent(event)


class _NoteEditor(QTextEdit):
    checklist_toggled = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setFrameStyle(QFrame.Shape.NoFrame)
        self.setAcceptRichText(False)
        self._font_px = 14
        self._line_pct = 136
        self.setFont(crisp_font(UI_FONT, self._font_px, QFont.Weight.Normal))
        self.setPlaceholderText("Write anything…   (Ctrl+Shift+C for checklist)")
        self._apply_style(high_contrast=False)
        self.document().setDocumentMargin(2.0)

    def _apply_style(self, high_contrast: bool) -> None:
        fg = "#FFFFFF" if high_contrast else "#F3F4F8"
        self.setStyleSheet(
            "QTextEdit {"
            "  background: transparent;"
            f"  color: {fg};"
            "  selection-background-color: rgba(165, 180, 252, 88);"
            "  selection-color: #FFFFFF;"
            "  padding: 10px 18px 10px 18px;"
            "}"
            "QScrollBar:vertical { background: transparent; width: 5px; margin: 4px 2px; }"
            "QScrollBar::handle:vertical { background: rgba(255, 255, 255, 42); border-radius: 2px; min-height: 28px; }"
            "QScrollBar::handle:vertical:hover { background: rgba(255, 255, 255, 110); }"
            "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }"
            "QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }"
        )

    def set_accessibility(self, font_px: int, line_pct: int, high_contrast: bool) -> None:
        self._font_px = max(11, min(22, int(font_px)))
        self._line_pct = int(line_pct)
        self.setFont(crisp_font(UI_FONT, self._font_px, QFont.Weight.Medium if high_contrast else QFont.Weight.Normal))
        self._apply_style(high_contrast)
        self.apply_comfortable_spacing()

    def apply_comfortable_spacing(self) -> None:
        cur = self.textCursor()
        pos = cur.position()
        cur.select(QTextCursor.SelectionType.Document)
        fmt = QTextBlockFormat()
        fmt.setLineHeight(self._line_pct, 1)
        fmt.setBottomMargin(3.0)
        cur.mergeBlockFormat(fmt)
        cur.setPosition(min(pos, len(self.toPlainText())))

    def toggle_checklist_line(self) -> None:
        cur = self.textCursor()
        cur.beginEditBlock()
        cur.movePosition(QTextCursor.MoveOperation.StartOfBlock)
        cur.movePosition(QTextCursor.MoveOperation.EndOfBlock, QTextCursor.MoveMode.KeepAnchor)
        line = cur.selectedText()
        if line.startswith(CHECK_EMPTY):
            new_line = CHECK_DONE + line[len(CHECK_EMPTY):]
        elif line.startswith(CHECK_DONE):
            new_line = line[len(CHECK_DONE):]
        elif line.startswith("- [ ] "):
            new_line = CHECK_EMPTY + line[6:]
        elif line.startswith("- [x] ") or line.startswith("- [X] "):
            new_line = CHECK_DONE + line[6:]
        else:
            new_line = CHECK_EMPTY + line
        cur.insertText(new_line)
        cur.endEditBlock()
        self.checklist_toggled.emit()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            cur = self.cursorForPosition(pos)
            col = cur.positionInBlock()
            line = cur.block().text()
            if col <= 1 and (line.startswith(CHECK_EMPTY) or line.startswith(CHECK_DONE)):
                cur.movePosition(QTextCursor.MoveOperation.StartOfBlock)
                cur.movePosition(QTextCursor.MoveOperation.Right, QTextCursor.MoveMode.KeepAnchor, 1)
                cur.beginEditBlock()
                cur.insertText("☑" if line.startswith("☐") else "☐")
                cur.endEditBlock()
                self.checklist_toggled.emit()
                event.accept()
                return
        super().mousePressEvent(event)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Space:
            cur = self.textCursor()
            block_prefix = cur.block().text()[:cur.positionInBlock()]
            if block_prefix == "- [ ]":
                cur.beginEditBlock()
                cur.movePosition(QTextCursor.MoveOperation.StartOfBlock, QTextCursor.MoveMode.KeepAnchor)
                cur.insertText(CHECK_EMPTY)
                cur.endEditBlock()
                self.checklist_toggled.emit()
                return
            if block_prefix in ("- [x]", "- [X]"):
                cur.beginEditBlock()
                cur.movePosition(QTextCursor.MoveOperation.StartOfBlock, QTextCursor.MoveMode.KeepAnchor)
                cur.insertText(CHECK_DONE)
                cur.endEditBlock()
                self.checklist_toggled.emit()
                return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not event.modifiers():
            cur = self.textCursor()
            line = cur.block().text()
            if line in (CHECK_EMPTY.strip(), CHECK_EMPTY, CHECK_DONE.strip(), CHECK_DONE):
                cur.beginEditBlock()
                cur.movePosition(QTextCursor.MoveOperation.StartOfBlock)
                cur.movePosition(QTextCursor.MoveOperation.EndOfBlock, QTextCursor.MoveMode.KeepAnchor)
                cur.insertText("")
                cur.endEditBlock()
                self.checklist_toggled.emit()
                return
            if line.startswith(CHECK_EMPTY) or line.startswith(CHECK_DONE):
                super().keyPressEvent(event)
                self.textCursor().insertText(CHECK_EMPTY)
                self.checklist_toggled.emit()
                return
        super().keyPressEvent(event)


class QNotesWindow(QWidget):
    """Floating smoked liquid-glass Q-Notes desktop card."""

    visibility_changed = Signal(bool)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._store = _NotesStore()
        ui = _read_json(STATE_FILE) or {}

        self._bg_alpha = max(MIN_BG_ALPHA, min(MAX_BG_ALPHA, int(ui.get("bg_alpha", DEFAULT_BG_ALPHA))))
        self._pinned = bool(ui.get("pinned", False))
        self._collapsed = bool(ui.get("collapsed", False))
        self._sidebar_open = bool(ui.get("sidebar_open", False))
        self._settings_open = bool(ui.get("settings_open", False))
        self._font_px = max(11, min(22, int(ui.get("font_px", 14))))
        self._spacing_idx = max(0, min(len(LINE_SPACINGS) - 1, int(ui.get("spacing_idx", 1))))
        self._high_contrast = bool(ui.get("high_contrast", False))
        self._reduced_motion = bool(ui.get("reduced_motion", False))
        self._magnetic_snap = bool(ui.get("magnetic_snap", True))
        self._edge_docked: str | None = ui.get("edge_docked") if ui.get("edge_docked") in ("left", "right") else None

        self._expanded_h = max(MIN_H, int(ui.get("height", DEFAULT_H)))
        self._expanded_w = max(MIN_W, int(ui.get("width", DEFAULT_W)))
        self._pre_dock_geo: QRect | None = None
        self._active_id = str(ui.get("active_id", self._store.notes[0]["id"]))
        if self._store.get(self._active_id) is None:
            self._active_id = self._store.notes[0]["id"]

        self._user_hidden = not bool(ui.get("was_open", False))
        self._loading_note = False
        self._dragging = False
        self._resizing = False
        self._drag_offset = QPoint()
        self._drag_start_global = QPoint()
        self._last_drag_global = QPoint()
        self._resize_origin_pos = QPoint()
        self._resize_origin_size = (self._expanded_w, self._expanded_h)
        self._undo_payload: tuple[int, dict] | None = None
        self._geo_anim: QPropertyAnimation | None = None
        self._edge_anim: QVariantAnimation | None = None
        self._win_anim: QParallelAnimationGroup | None = None
        self._sidebar_anim: QPropertyAnimation | None = None
        self._settings_anim: QPropertyAnimation | None = None
        self._edge_blend = 1.0 if self._edge_docked in ("left", "right") else 0.0
        self._edge_morphing = False
        self._edge_morph_side: str | None = self._edge_docked
        self._edge_snapshot: QPixmap | None = None
        self._edge_union_geo = QRect()
        self._edge_start_card = QRectF()
        self._edge_end_card = QRectF()
        self._edge_cur_card = QRectF()
        self._edge_hint: str | None = None   # "left" | "right" when forcing past screen edge
        self._magnet_hint = False

        # Hover Pin mitosis pill for vertical edge-docked tab
        self._edge_pin_pill = _EdgePinMitosisPill()
        self._edge_pin_pill.pin_clicked.connect(self._on_edge_pin_clicked)
        self._edge_pin_pill.hover_changed.connect(self._on_edge_pill_hover)
        self._tab_hovered = False
        self._pill_hovered = False
        self._edge_hide_timer = QTimer(self)
        self._edge_hide_timer.setSingleShot(True)
        self._edge_hide_timer.setInterval(260)
        self._edge_hide_timer.timeout.connect(self._maybe_hide_edge_pill)

        self._pulse_t = 1.0
        self._pulse_timer = QTimer(self)
        self._pulse_timer.setInterval(16)
        self._pulse_timer.timeout.connect(self._tick_pulse)

        self._apply_window_flags(initial=True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.setMinimumSize(EDGE_TAB_W + JELLY_PAD * 2, COLLAPSED_H)
        self.setMouseTracking(True)

        self._build_ui()
        self._bind_shortcuts()

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(SAVE_DEBOUNCE_MS)
        self._save_timer.timeout.connect(self._flush_save)

        self._state_timer = QTimer(self)
        self._state_timer.setSingleShot(True)
        self._state_timer.setInterval(250)
        self._state_timer.timeout.connect(self._save_ui_state)

        self._status_timer = QTimer(self)
        self._status_timer.setSingleShot(True)
        self._status_timer.setInterval(1300)
        self._status_timer.timeout.connect(self._reset_status_label)

        self._undo_timer = QTimer(self)
        self._undo_timer.setSingleShot(True)
        self._undo_timer.setInterval(UNDO_MS)
        self._undo_timer.timeout.connect(self._dismiss_undo)

        # Restore geometry cleanly inside primary screen
        screen = QGuiApplication.primaryScreen()
        sg = screen.availableGeometry() if screen is not None else QRect(0, 0, 1920, 1080)
        full_w = self._expanded_w + JELLY_PAD * 2
        full_h = (COLLAPSED_H if self._collapsed else self._expanded_h + JELLY_PAD * 2)
        def_x = sg.right() - self._expanded_w - CORNER_MARGIN - JELLY_PAD
        def_y = sg.top() + 72 - JELLY_PAD
        x = int(ui.get("x", def_x))
        y = int(ui.get("y", def_y))
        x = max(sg.left() - JELLY_PAD, min(sg.right() - 120, x))
        y = max(sg.top() - JELLY_PAD, min(sg.bottom() - 80, y))
        self.setGeometry(x, y, full_w, full_h)

        self._sidebar.setMaximumWidth(SIDEBAR_W if self._sidebar_open else 0)
        self._sidebar.setMinimumWidth(SIDEBAR_W if self._sidebar_open else 0)
        self._sidebar.setVisible(self._sidebar_open)
        self._sidebar_btn.set_active(self._sidebar_open)

        self._settings_bar.setMinimumHeight(SETTINGS_H if (self._settings_open and not self._collapsed) else 0)
        self._settings_bar.setMaximumHeight(SETTINGS_H if (self._settings_open and not self._collapsed) else 0)
        self._settings_bar.setVisible(self._settings_open and not self._collapsed)
        self._settings_btn.set_active(self._settings_open)

        self._refresh_note_list()
        self._load_active_note()
        self._apply_accessibility()
        self._sync_bg_controls()
        self._sync_collapse_ui()
        self._pin_btn.set_active(self._pinned)

        if self._edge_docked in ("left", "right"):
            self._enter_edge_dock(self._edge_docked, animate=False)

    # ---- Screen & Geometry Helpers ---------------------------------------
    def _screen_avail(self, pt: QPoint | None = None) -> QRect:
        scr = QGuiApplication.screenAt(pt) if pt is not None else None
        if scr is None:
            scr = QGuiApplication.screenAt(self.geometry().center())
        if scr is None:
            scr = QGuiApplication.primaryScreen()
        return scr.availableGeometry() if scr is not None else QRect(0, 0, 1920, 1080)

    def _card_rect_local(self) -> QRectF:
        return QRectF(
            float(JELLY_PAD),
            float(JELLY_PAD),
            float(self.width() - JELLY_PAD * 2),
            float(self.height() - JELLY_PAD * 2),
        )

    def _card_rect_global(self) -> QRect:
        return QRect(
            self.x() + JELLY_PAD,
            self.y() + JELLY_PAD,
            self.width() - JELLY_PAD * 2,
            self.height() - JELLY_PAD * 2,
        )

    # ---- Window Flags & Win+D Desktop Ownership --------------------------
    def _apply_window_flags(self, initial: bool = False) -> None:
        was_vis = self.isVisible()
        flags = Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
        if self._pinned:
            flags |= Qt.WindowType.WindowStaysOnTopHint
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        if not initial and was_vis:
            self.show()
            _apply_win_desktop_owner(int(self.winId()), pinned=self._pinned)
            if self._pinned:
                self.raise_()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._user_hidden:
            _apply_win_desktop_owner(int(self.winId()), pinned=self._pinned)

    def changeEvent(self, event) -> None:
        if (
            event.type() == QEvent.Type.WindowStateChange
            and not self._user_hidden
            and (self.windowState() & Qt.WindowState.WindowMinimized)
        ):
            QTimer.singleShot(0, self._restore_from_minimize)
        super().changeEvent(event)

    def _restore_from_minimize(self) -> None:
        if not self._user_hidden:
            self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
            self.show()
            _apply_win_desktop_owner(int(self.winId()), pinned=self._pinned)

    # ---- UI Construction -------------------------------------------------
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(JELLY_PAD, JELLY_PAD, JELLY_PAD, JELLY_PAD)
        root.setSpacing(0)

        # Inner card host (snapshotted during jelly drag for zero-lag 60fps wobble)
        self._card_host = QWidget()
        self._card_host.setStyleSheet("background: transparent;")
        outer = QVBoxLayout(self._card_host)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # Header bar: Q brand badge + compact title + generous drag zone + controls
        header = QWidget()
        header.setFixedHeight(HEADER_H)
        header.setStyleSheet("background: transparent;")
        hl = QHBoxLayout(header)
        hl.setContentsMargins(10, 0, 8, 0)
        hl.setSpacing(5)

        self._sidebar_btn = _GlassIconButton("menu", "Notes list (Ctrl+F)")
        self._sidebar_btn.clicked.connect(self._toggle_sidebar)
        hl.addWidget(self._sidebar_btn)

        self._brand_badge = _QBrandBadge()
        hl.addWidget(self._brand_badge)

        hsep = QFrame()
        hsep.setFixedSize(1, 14)
        hsep.setStyleSheet("background: rgba(255, 255, 255, 28); border: none;")
        hl.addWidget(hsep)

        self._title_edit = _CompactTitleEdit()
        self._title_edit.textChanged.connect(self._on_content_edited)
        self._title_edit.committed.connect(self._commit_title)
        hl.addWidget(self._title_edit, 0)

        hl.addStretch(1)

        self._new_btn = _GlassIconButton("plus", "New note (Ctrl+N)")
        self._new_btn.clicked.connect(self.new_note)
        hl.addWidget(self._new_btn)

        self._settings_btn = _GlassIconButton("sliders", "Accessibility & glass tweaks (Ctrl+,)")
        self._settings_btn.clicked.connect(self._toggle_settings_bar)
        hl.addWidget(self._settings_btn)

        self._pin_btn = _GlassIconButton("pin", "Pin on top (unpinned stays on Desktop / Win+D)")
        self._pin_btn.clicked.connect(self._toggle_pin)
        hl.addWidget(self._pin_btn)

        self._collapse_btn = _GlassIconButton("collapse", "Collapse to bar")
        self._collapse_btn.clicked.connect(self._toggle_collapse)
        hl.addWidget(self._collapse_btn)

        self._close_btn = _GlassIconButton("close", "Hide Q-Notes (Esc)")
        self._close_btn.clicked.connect(self.hide_smooth)
        hl.addWidget(self._close_btn)
        outer.addWidget(header)

        # Direct Accessibility Settings Bar (one click away, zero sub-menus)
        self._settings_bar = QFrame()
        self._settings_bar.setFixedHeight(SETTINGS_H)
        self._settings_bar.setStyleSheet(
            "QFrame { background: rgba(255, 255, 255, 9); "
            "border-top: 1px solid rgba(255, 255, 255, 18); "
            "border-bottom: 1px solid rgba(255, 255, 255, 18); }"
        )
        sbl = QHBoxLayout(self._settings_bar)
        sbl.setContentsMargins(10, 0, 10, 0)
        sbl.setSpacing(6)

        font_minus = _MiniTogglePill("A-", "Decrease font size")
        font_minus.setCheckable(False)
        font_minus.clicked.connect(lambda: self._step_font(-1))
        sbl.addWidget(font_minus)

        self._font_lbl = QLabel(f"{self._font_px}px")
        self._font_lbl.setFont(crisp_font(UI_FONT, 10, QFont.Weight.DemiBold))
        self._font_lbl.setStyleSheet("color: rgba(220, 224, 236, 200); background: transparent; border: none;")
        sbl.addWidget(self._font_lbl)

        font_plus = _MiniTogglePill("A+", "Increase font size")
        font_plus.setCheckable(False)
        font_plus.clicked.connect(lambda: self._step_font(1))
        sbl.addWidget(font_plus)

        self._spacing_btn = _MiniTogglePill(LINE_SPACINGS[self._spacing_idx][0], "Cycle line spacing")
        self._spacing_btn.setCheckable(False)
        self._spacing_btn.clicked.connect(self._cycle_spacing)
        sbl.addWidget(self._spacing_btn)

        sbl.addStretch(1)

        self._contrast_btn = _MiniTogglePill("Contrast", "High contrast text & borders")
        self._contrast_btn.setChecked(self._high_contrast)
        self._contrast_btn.toggled.connect(self._set_high_contrast)
        sbl.addWidget(self._contrast_btn)

        self._motion_btn = _MiniTogglePill("Still", "Reduced motion (disables animations)")
        self._motion_btn.setChecked(self._reduced_motion)
        self._motion_btn.toggled.connect(self._set_reduced_motion)
        sbl.addWidget(self._motion_btn)

        self._snap_btn = _MiniTogglePill("Magnet", "Magnetic desktop corners & edge minimize")
        self._snap_btn.setChecked(self._magnetic_snap)
        self._snap_btn.toggled.connect(self._set_magnetic_snap)
        sbl.addWidget(self._snap_btn)

        outer.addWidget(self._settings_bar)

        self._top_div = QFrame()
        self._top_div.setFixedHeight(1)
        self._top_div.setStyleSheet("background: rgba(255, 255, 255, 20); border: none;")
        outer.addWidget(self._top_div)

        # Body: sidebar + editor
        self._body = QWidget()
        self._body.setStyleSheet("background: transparent;")
        bl = QHBoxLayout(self._body)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(0)

        self._sidebar = QWidget()
        self._sidebar.setMinimumWidth(0)
        self._sidebar.setMaximumWidth(0)
        self._sidebar.setStyleSheet("background: rgba(8, 9, 14, 78); border-right: 1px solid rgba(255, 255, 255, 16);")
        sl = QVBoxLayout(self._sidebar)
        sl.setContentsMargins(8, 8, 8, 8)
        sl.setSpacing(6)

        self._search_edit = QLineEdit()
        self._search_edit.setFont(crisp_font(UI_FONT, 12))
        self._search_edit.setPlaceholderText("Search notes…")
        self._search_edit.setClearButtonEnabled(True)
        self._search_edit.setStyleSheet(
            "QLineEdit {"
            "  background: rgba(255, 255, 255, 14);"
            "  border: 1px solid rgba(255, 255, 255, 20);"
            "  border-radius: 8px;"
            "  color: #F4F5F8;"
            "  padding: 5px 8px;"
            "}"
            "QLineEdit:focus { border: 1px solid rgba(255, 255, 255, 110); }"
        )
        self._search_edit.textChanged.connect(self._refresh_note_list)
        sl.addWidget(self._search_edit)

        self._list = QListWidget()
        self._list.setFrameStyle(QFrame.Shape.NoFrame)
        self._list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._list.setStyleSheet(
            "QListWidget { background: transparent; outline: none; }"
            "QListWidget::item { border-radius: 8px; margin-bottom: 3px; padding: 0px; }"
            "QListWidget::item:hover { background: rgba(255, 255, 255, 14); }"
            "QListWidget::item:selected { background: rgba(255, 255, 255, 28); }"
            "QScrollBar:vertical { background: transparent; width: 4px; }"
            "QScrollBar::handle:vertical { background: rgba(255, 255, 255, 36); border-radius: 2px; }"
            "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }"
        )
        self._list.currentItemChanged.connect(self._on_list_select)
        sl.addWidget(self._list, 1)
        bl.addWidget(self._sidebar)

        editor_col = QWidget()
        editor_col.setStyleSheet("background: transparent;")
        el = QVBoxLayout(editor_col)
        el.setContentsMargins(0, 2, 0, 0)
        el.setSpacing(0)

        self._undo_bar = QFrame()
        self._undo_bar.setVisible(False)
        self._undo_bar.setStyleSheet(
            "QFrame { background: rgba(255, 255, 255, 20); border-bottom: 1px solid rgba(255, 255, 255, 40); }"
        )
        ul = QHBoxLayout(self._undo_bar)
        ul.setContentsMargins(14, 5, 10, 5)
        self._undo_label = QLabel("")
        self._undo_label.setFont(crisp_font(UI_FONT, 12))
        self._undo_label.setStyleSheet("color: #F4F5F8; background: transparent; border: none;")
        ul.addWidget(self._undo_label, 1)
        undo_btn = QPushButton("Undo")
        undo_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        undo_btn.setFont(crisp_font(UI_FONT, 12, QFont.Weight.DemiBold))
        undo_btn.setStyleSheet(
            "QPushButton { background: rgba(255, 255, 255, 42); color: #FFFFFF; border: none; border-radius: 6px; padding: 3px 10px; }"
            "QPushButton:hover { background: rgba(255, 255, 255, 68); }"
        )
        undo_btn.clicked.connect(self._restore_deleted)
        ul.addWidget(undo_btn)
        el.addWidget(self._undo_bar)

        self._editor = _NoteEditor()
        self._editor.textChanged.connect(self._on_content_edited)
        self._editor.checklist_toggled.connect(self._on_content_edited)
        el.addWidget(self._editor, 1)
        bl.addWidget(editor_col, 1)
        outer.addWidget(self._body, 1)

        self._bot_div = QFrame()
        self._bot_div.setFixedHeight(1)
        self._bot_div.setStyleSheet("background: rgba(255, 255, 255, 16); border: none;")
        outer.addWidget(self._bot_div)

        # Footer bar
        self._footer = QWidget()
        self._footer.setFixedHeight(FOOTER_H)
        self._footer.setStyleSheet("background: transparent;")
        fl = QHBoxLayout(self._footer)
        fl.setContentsMargins(14, 0, 12, 0)
        fl.setSpacing(6)

        self._status_lbl = QLabel("0 words")
        self._status_lbl.setFont(crisp_font(UI_FONT, 11))
        self._status_lbl.setStyleSheet("color: rgba(210, 214, 226, 165); background: transparent;")
        fl.addWidget(self._status_lbl)
        fl.addStretch(1)

        self._check_btn = _GlassIconButton("check_box", "Toggle checklist line (Ctrl+Shift+C)", size=24)
        self._check_btn.clicked.connect(self._editor.toggle_checklist_line)
        fl.addWidget(self._check_btn)

        self._copy_btn = _GlassIconButton("copy", "Copy note text", size=24)
        self._copy_btn.clicked.connect(self._copy_note)
        fl.addWidget(self._copy_btn)

        self._del_btn = _GlassIconButton("trash", "Delete note (5s undo)", size=24)
        self._del_btn.clicked.connect(lambda: self._delete_note(self._active_id))
        fl.addWidget(self._del_btn)

        sep = QFrame()
        sep.setFixedSize(1, 14)
        sep.setStyleSheet("background: rgba(255, 255, 255, 26); border: none;")
        fl.addWidget(sep)

        self._mood_dots: list[_GlassMoodDot] = []
        for label, alpha in BG_PRESETS:
            dot = _GlassMoodDot(label, alpha)
            dot.clicked.connect(lambda _=False, a=alpha: self._set_bg_alpha(a))
            fl.addWidget(dot)
            self._mood_dots.append(dot)

        self._alpha_slider = QSlider(Qt.Orientation.Horizontal)
        self._alpha_slider.setRange(MIN_BG_ALPHA, MAX_BG_ALPHA)
        self._alpha_slider.setValue(self._bg_alpha)
        self._alpha_slider.setFixedWidth(54)
        self._alpha_slider.setCursor(Qt.CursorShape.PointingHandCursor)
        self._alpha_slider.setToolTip("Glass background density (text always stays 100% opaque)")
        self._alpha_slider.setStyleSheet(
            "QSlider::groove:horizontal { height: 3px; background: rgba(255, 255, 255, 34); border-radius: 1px; }"
            "QSlider::sub-page:horizontal { background: rgba(255, 255, 255, 165); border-radius: 1px; }"
            "QSlider::handle:horizontal { width: 10px; height: 10px; margin: -4px 0; border-radius: 5px; background: #FFFFFF; }"
        )
        self._alpha_slider.valueChanged.connect(self._set_bg_alpha)
        fl.addWidget(self._alpha_slider)
        outer.addWidget(self._footer)

        root.addWidget(self._card_host)

    def _bind_shortcuts(self) -> None:
        QShortcut(QKeySequence("Ctrl+N"), self).activated.connect(self.new_note)
        QShortcut(QKeySequence("Ctrl+F"), self).activated.connect(self._focus_search)
        QShortcut(QKeySequence("Ctrl+,"), self).activated.connect(self._toggle_settings_bar)
        QShortcut(QKeySequence("Ctrl+Shift+C"), self).activated.connect(self._editor.toggle_checklist_line)
        QShortcut(QKeySequence("Escape"), self).activated.connect(self._on_escape)
        QShortcut(QKeySequence("Ctrl+W"), self).activated.connect(self.hide_smooth)

    def _on_escape(self) -> None:
        if self._title_edit.hasFocus():
            self._commit_title()
        elif self._settings_open:
            self._toggle_settings_bar()
        else:
            self.hide_smooth()

    def _commit_title(self) -> None:
        clean = self._title_edit.text().strip() or "Untitled"
        if self._title_edit.text() != clean:
            self._title_edit.blockSignals(True)
            self._title_edit.setText(clean)
            self._title_edit.blockSignals(False)
        self._title_edit.deselect()
        self._title_edit.clearFocus()
        self.setFocus(Qt.FocusReason.OtherFocusReason)
        self._flush_save()

    # ---- Accessibility Settings Controls ---------------------------------
    def _toggle_settings_bar(self) -> None:
        if self._collapsed:
            self._toggle_collapse()
        self._settings_open = not self._settings_open
        self._settings_btn.set_active(self._settings_open)
        self._animate_settings_bar(self._settings_open)
        self._save_ui_state()

    def _animate_settings_bar(self, opening: bool) -> None:
        if self._settings_anim is not None:
            self._settings_anim.stop()
            self._settings_anim = None
        start_h = self._settings_bar.maximumHeight()
        end_h = SETTINGS_H if opening else 0
        if opening:
            self._settings_bar.setVisible(True)
        if self._reduced_motion:
            self._settings_bar.setMinimumHeight(end_h)
            self._settings_bar.setMaximumHeight(end_h)
            self._settings_bar.setVisible(opening)
            return
        anim = QPropertyAnimation(self._settings_bar, b"maximumHeight", self)
        anim.setDuration(SETTINGS_ANIM_MS)
        anim.setStartValue(start_h)
        anim.setEndValue(end_h)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic if opening else QEasingCurve.Type.InOutCubic)

        def _sync_min(val) -> None:
            self._settings_bar.setMinimumHeight(int(val))

        def _done() -> None:
            if not opening:
                self._settings_bar.setVisible(False)
            self._settings_bar.setMinimumHeight(end_h)
            self._settings_bar.setMaximumHeight(end_h)

        anim.valueChanged.connect(_sync_min)
        anim.finished.connect(_done)
        self._settings_anim = anim
        anim.start()

    def _step_font(self, delta: int) -> None:
        self._font_px = max(11, min(22, self._font_px + delta))
        self._font_lbl.setText(f"{self._font_px}px")
        self._apply_accessibility()
        self._save_ui_state()

    def _cycle_spacing(self) -> None:
        self._spacing_idx = (self._spacing_idx + 1) % len(LINE_SPACINGS)
        self._spacing_btn.setText(LINE_SPACINGS[self._spacing_idx][0])
        self._apply_accessibility()
        self._save_ui_state()

    def _set_high_contrast(self, on: bool) -> None:
        self._high_contrast = bool(on)
        self._apply_accessibility()
        self.update()
        self._save_ui_state()

    def _set_reduced_motion(self, on: bool) -> None:
        self._reduced_motion = bool(on)
        self._save_ui_state()

    def _set_magnetic_snap(self, on: bool) -> None:
        self._magnetic_snap = bool(on)
        self._save_ui_state()

    def _apply_accessibility(self) -> None:
        _, pct = LINE_SPACINGS[self._spacing_idx]
        self._editor.set_accessibility(self._font_px, pct, self._high_contrast)

    # ---- Notes CRUD ------------------------------------------------------
    def _refresh_note_list(self) -> None:
        q = self._search_edit.text().strip().lower() if hasattr(self, "_search_edit") else ""
        self._list.blockSignals(True)
        self._list.clear()
        for n in self._store.notes:
            title = (n.get("title") or "Untitled").strip() or "Untitled"
            body = n.get("body") or ""
            if q and q not in title.lower() and q not in body.lower():
                continue
            first_line = next((ln.strip() for ln in body.splitlines() if ln.strip()), "")
            preview = first_line[:26] + ("…" if len(first_line) > 26 else "")
            age = _rel_time(n.get("updated_at", ""))
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, n["id"])
            row = _NoteRowWidget(n["id"], title[:20], preview, age)
            row.delete_clicked.connect(self._delete_note)
            item.setSizeHint(row.sizeHint())
            self._list.addItem(item)
            self._list.setItemWidget(item, row)
            if n["id"] == self._active_id:
                self._list.setCurrentItem(item)
        self._list.blockSignals(False)

    def _load_active_note(self) -> None:
        note = self._store.get(self._active_id)
        if note is None:
            note = self._store.notes[0]
            self._active_id = note["id"]
        self._loading_note = True
        self._title_edit.setText(note.get("title", ""))
        self._editor.setPlainText(note.get("body", ""))
        self._editor.apply_comfortable_spacing()
        self._loading_note = False
        self._reset_status_label()

    def _on_list_select(self, cur: QListWidgetItem | None, _prev) -> None:
        if cur is None:
            return
        nid = cur.data(Qt.ItemDataRole.UserRole)
        if nid and nid != self._active_id:
            self._flush_save()
            self._active_id = nid
            self._load_active_note()
            self._trigger_pulse()
            self._save_ui_state()

    def new_note(self) -> None:
        self._flush_save()
        note = self._store.create("Untitled", "")
        self._active_id = note["id"]
        self._refresh_note_list()
        self._load_active_note()
        if self._collapsed:
            self._toggle_collapse()
        self._title_edit.setFocus()
        self._title_edit.selectAll()
        self._trigger_pulse()
        self._save_ui_state()

    def _delete_note(self, note_id: str) -> None:
        res = self._store.remove(note_id)
        if res is None:
            return
        self._undo_payload = res
        title = (res[1].get("title") or "Untitled").strip() or "Untitled"
        self._undo_label.setText(f"Deleted “{title[:22]}”")
        self._undo_bar.setVisible(True)
        self._undo_timer.start()
        if note_id == self._active_id or self._store.get(self._active_id) is None:
            self._active_id = self._store.notes[0]["id"]
            self._load_active_note()
        self._refresh_note_list()
        self._save_ui_state()

    def _restore_deleted(self) -> None:
        if self._undo_payload is None:
            return
        idx, note = self._undo_payload
        self._undo_payload = None
        self._undo_timer.stop()
        self._undo_bar.setVisible(False)
        self._store.restore(idx, note)
        self._active_id = note["id"]
        self._refresh_note_list()
        self._load_active_note()
        self._trigger_pulse()
        self._save_ui_state()

    def _dismiss_undo(self) -> None:
        self._undo_payload = None
        self._undo_bar.setVisible(False)

    def _on_content_edited(self) -> None:
        if self._loading_note:
            return
        self._save_timer.start()
        self._reset_status_label()

    def _flush_save(self) -> None:
        if self._loading_note:
            return
        self._store.update(
            self._active_id,
            title=self._title_edit.text(),
            body=self._editor.toPlainText(),
        )
        self._refresh_note_list()
        self._status_lbl.setText("Saved")
        self._status_timer.start()

    def save_now(self) -> None:
        if self._save_timer.isActive():
            self._save_timer.stop()
            self._flush_save()
        self._save_ui_state()

    def _reset_status_label(self) -> None:
        text = self._editor.toPlainText().strip()
        words = len(text.split()) if text else 0
        self._status_lbl.setText("1 word" if words == 1 else f"{words} words")

    def _copy_note(self) -> None:
        QGuiApplication.clipboard().setText(self._editor.toPlainText())
        self._status_lbl.setText("Copied")
        self._trigger_pulse()
        self._status_timer.start()

    # ---- Appearance, Pulse & Sidebar -------------------------------------
    def _trigger_pulse(self) -> None:
        if self._reduced_motion:
            return
        self._pulse_t = 0.0
        if not self._pulse_timer.isActive():
            self._pulse_timer.start()

    def _tick_pulse(self) -> None:
        self._pulse_t += 0.055
        if self._pulse_t >= 1.0:
            self._pulse_t = 1.0
            self._pulse_timer.stop()
        self.update()

    def _set_bg_alpha(self, alpha: int) -> None:
        alpha = max(MIN_BG_ALPHA, min(MAX_BG_ALPHA, int(alpha)))
        if alpha == self._bg_alpha:
            return
        self._bg_alpha = alpha
        self._sync_bg_controls()
        self.update()
        self._state_timer.start()

    def _sync_bg_controls(self) -> None:
        if self._alpha_slider.value() != self._bg_alpha:
            self._alpha_slider.blockSignals(True)
            self._alpha_slider.setValue(self._bg_alpha)
            self._alpha_slider.blockSignals(False)
        for dot in self._mood_dots:
            dot.set_active(abs(dot.alpha_val - self._bg_alpha) <= 10)

    def _toggle_pin(self) -> None:
        self._pinned = not self._pinned
        self._pin_btn.set_active(self._pinned)
        self._apply_window_flags(initial=False)
        self._trigger_pulse()
        self._status_lbl.setText("Pinned on top" if self._pinned else "Desktop mode (Win+D)")
        self._status_timer.start()
        self._save_ui_state()

    def _toggle_sidebar(self) -> None:
        self._sidebar_open = not self._sidebar_open
        if self._collapsed and self._sidebar_open:
            self._toggle_collapse()
        self._animate_sidebar(self._sidebar_open)
        self._save_ui_state()

    def _focus_search(self) -> None:
        if self._edge_docked:
            self._exit_edge_dock()
        if self._collapsed:
            self._toggle_collapse()
        if not self._sidebar_open:
            self._sidebar_open = True
            self._animate_sidebar(True)
        QTimer.singleShot(140, self._search_edit.setFocus)

    def _animate_sidebar(self, opening: bool) -> None:
        if self._sidebar_anim is not None:
            self._sidebar_anim.stop()
            self._sidebar_anim = None
        self._sidebar_btn.set_active(opening)
        start_w = self._sidebar.maximumWidth()
        end_w = SIDEBAR_W if opening else 0
        if opening:
            self._sidebar.setVisible(True)
        anim = QPropertyAnimation(self._sidebar, b"maximumWidth", self)
        anim.setDuration(0 if self._reduced_motion else 240)
        anim.setStartValue(start_w)
        anim.setEndValue(end_w)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic if opening else QEasingCurve.Type.InOutCubic)

        def _sync_min(val) -> None:
            self._sidebar.setMinimumWidth(int(val))

        def _done() -> None:
            if not opening:
                self._sidebar.setVisible(False)
            self._sidebar.setMinimumWidth(end_w)
            self._sidebar.setMaximumWidth(end_w)

        anim.valueChanged.connect(_sync_min)
        anim.finished.connect(_done)
        self._sidebar_anim = anim
        anim.start()

    def _toggle_collapse(self) -> None:
        if self._edge_docked:
            self._exit_edge_dock()
            return
        self._collapsed = not self._collapsed
        if self._collapsed:
            self._expanded_h = max(MIN_H, self.height() - JELLY_PAD * 2)
            self._expanded_w = max(MIN_W, self.width() - JELLY_PAD * 2)
        target_h = COLLAPSED_H if self._collapsed else self._expanded_h + JELLY_PAD * 2
        self._sync_collapse_ui()
        self._animate_geometry(QRect(self.x(), self.y(), self.width(), target_h), dur_ms=200)
        self._save_ui_state()

    def _sync_collapse_ui(self) -> None:
        vis = not self._collapsed
        self._settings_bar.setVisible(vis and self._settings_open)
        self._top_div.setVisible(vis)
        self._body.setVisible(vis)
        self._bot_div.setVisible(vis)
        self._footer.setVisible(vis)
        self._collapse_btn.set_icon_name("expand" if self._collapsed else "collapse")
        self._collapse_btn.setToolTip("Expand notes" if self._collapsed else "Collapse to bar")

    # ---- Vertical Edge-Dock Minimize (fixed-canvas subpixel morph!) ------
    def _stop_window_anims(self) -> None:
        if self._win_anim is not None:
            self._win_anim.stop()
            self._win_anim = None
        if self._geo_anim is not None:
            self._geo_anim.stop()
            self._geo_anim = None
        if self._edge_anim is not None:
            self._edge_anim.stop()
            self._edge_anim = None

    def closeEvent(self, event) -> None:
        self._edge_hide_timer.stop()
        self._edge_pin_pill.hide_now()
        self._edge_pin_pill.close()
        super().closeEvent(event)

    def _on_edge_pin_clicked(self) -> None:
        self._toggle_pin()
        self._edge_pin_pill.set_pinned_state(self._pinned)

    def _on_edge_pill_hover(self, on: bool) -> None:
        self._pill_hovered = bool(on)
        if on:
            self._edge_hide_timer.stop()
        else:
            self._edge_hide_timer.start()

    def _maybe_hide_edge_pill(self) -> None:
        if not self._tab_hovered and not self._pill_hovered:
            self._edge_pin_pill.merge_back()

    def enterEvent(self, event) -> None:
        if self._edge_docked in ("left", "right") and not self._edge_morphing and not self._user_hidden:
            self._tab_hovered = True
            self._edge_hide_timer.stop()
            tab_global = self._card_rect_global()
            self._edge_pin_pill.show_from_tab(
                tab_global, self._edge_docked, pinned=self._pinned, bg_alpha=self._bg_alpha
            )
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        if self._tab_hovered:
            self._tab_hovered = False
            self._edge_hide_timer.start()
        super().leaveEvent(event)

    def _lerp_rect_f(self, a: QRectF, b: QRectF, t: float) -> QRectF:
        return QRectF(
            a.x() + (b.x() - a.x()) * t,
            a.y() + (b.y() - a.y()) * t,
            a.width() + (b.width() - a.width()) * t,
            a.height() + (b.height() - a.height()) * t,
        )

    def _enter_edge_dock(self, side: str, animate: bool = True) -> None:
        if self._edge_docked is None:
            self._pre_dock_geo = QRect(self.geometry())
        self._stop_window_anims()
        self._edge_hide_timer.stop()
        self._edge_pin_pill.hide_now()
        self._tab_hovered = False
        self._pill_hovered = False
        self._edge_docked = side
        self._edge_morph_side = side
        self._edge_hint = None
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        sg = self._screen_avail()
        w = EDGE_TAB_W + JELLY_PAD * 2
        h = EDGE_TAB_H + JELLY_PAD * 2
        tx = (sg.left() + 6 - JELLY_PAD) if side == "left" else (sg.right() - EDGE_TAB_W - 6 - JELLY_PAD)
        ty = max(sg.top() + 24 - JELLY_PAD, min(sg.bottom() - EDGE_TAB_H - 24 - JELLY_PAD, self.y()))
        target = QRect(tx, ty, w, h)

        if not animate or self._reduced_motion:
            self._edge_morphing = False
            self._edge_blend = 1.0
            self._edge_snapshot = None
            self._card_host.setVisible(False)
            self.setGeometry(target)
            self.update()
            self._save_ui_state()
            return

        # Fixed-canvas trick: keep OS HWND completely stationary across the union rect
        # while interpolating subpixel QRectF in paintEvent -> ZERO border shaking on Windows!
        start_geo = QRect(self.geometry())
        start_card_global = QRect(
            start_geo.x() + JELLY_PAD, start_geo.y() + JELLY_PAD,
            start_geo.width() - JELLY_PAD * 2, start_geo.height() - JELLY_PAD * 2,
        )
        end_card_global = QRect(
            target.x() + JELLY_PAD, target.y() + JELLY_PAD,
            target.width() - JELLY_PAD * 2, target.height() - JELLY_PAD * 2,
        )
        union_geo = start_geo.united(target)

        self._edge_snapshot = self._card_host.grab()
        self._card_host.setVisible(False)
        self._edge_union_geo = union_geo
        self._edge_start_card = QRectF(
            float(start_card_global.x() - union_geo.x()),
            float(start_card_global.y() - union_geo.y()),
            float(start_card_global.width()),
            float(start_card_global.height()),
        )
        self._edge_end_card = QRectF(
            float(end_card_global.x() - union_geo.x()),
            float(end_card_global.y() - union_geo.y()),
            float(end_card_global.width()),
            float(end_card_global.height()),
        )
        self._edge_cur_card = QRectF(self._edge_start_card)
        self._edge_morphing = True
        self._edge_blend = 0.0
        self.setGeometry(union_geo)

        anim = QVariantAnimation(self)
        anim.setDuration(EDGE_DOCK_MS)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        def _prog(val) -> None:
            u = max(0.0, min(1.0, float(val)))
            self._edge_blend = u
            self._edge_cur_card = self._lerp_rect_f(self._edge_start_card, self._edge_end_card, u)
            self.update()

        def _done() -> None:
            self._edge_anim = None
            self._edge_morphing = False
            self._edge_blend = 1.0
            self._edge_snapshot = None
            self.setGeometry(target)
            self.update()
            self._save_ui_state()

        anim.valueChanged.connect(_prog)
        anim.finished.connect(_done)
        self._edge_anim = anim
        anim.start()

    def _exit_edge_dock(self, animate: bool = True, focus_after: bool = False) -> None:
        if self._edge_docked is None:
            return
        self._stop_window_anims()
        self._edge_hide_timer.stop()
        self._edge_pin_pill.hide_now()
        self._tab_hovered = False
        self._pill_hovered = False
        side = self._edge_docked
        self._edge_docked = None
        self._edge_morph_side = side
        self.unsetCursor()

        sg = self._screen_avail()
        full_w = self._expanded_w + JELLY_PAD * 2
        full_h = COLLAPSED_H if self._collapsed else self._expanded_h + JELLY_PAD * 2
        if side == "left":
            tx = sg.left() + CORNER_MARGIN - JELLY_PAD
        else:
            tx = sg.right() - self._expanded_w - CORNER_MARGIN - JELLY_PAD
        ty = max(sg.top() + CORNER_MARGIN - JELLY_PAD, min(sg.bottom() - (full_h - JELLY_PAD * 2) - CORNER_MARGIN - JELLY_PAD, self.y()))
        target = QRect(tx, ty, full_w, full_h)

        def _finish() -> None:
            self._edge_anim = None
            self._edge_morphing = False
            self._edge_blend = 0.0
            self._edge_snapshot = None
            self.setGeometry(target)
            self._card_host.setVisible(True)
            self._sync_collapse_ui()
            self.setWindowOpacity(1.0)
            if focus_after:
                _apply_win_desktop_owner(int(self.winId()), pinned=self._pinned)
                _bring_to_front_win(int(self.winId()), pinned=self._pinned)
                self.raise_()
                self.activateWindow()
            self.update()
            self._save_ui_state()
            self.visibility_changed.emit(True)

        if not animate or self._reduced_motion:
            _finish()
            return

        start_geo = QRect(self.geometry())
        start_card_global = QRect(
            start_geo.x() + JELLY_PAD, start_geo.y() + JELLY_PAD,
            start_geo.width() - JELLY_PAD * 2, start_geo.height() - JELLY_PAD * 2,
        )
        end_card_global = QRect(
            target.x() + JELLY_PAD, target.y() + JELLY_PAD,
            target.width() - JELLY_PAD * 2, target.height() - JELLY_PAD * 2,
        )
        union_geo = start_geo.united(target)

        # Pre-render the real card offscreen at target size — zero OS window flash before union_geo!
        card_w = target.width() - JELLY_PAD * 2
        card_h = target.height() - JELLY_PAD * 2
        self._card_host.setVisible(True)
        self._sync_collapse_ui()
        self._card_host.resize(card_w, card_h)
        if self._card_host.layout() is not None:
            self._card_host.layout().activate()
        self._edge_snapshot = self._card_host.grab()
        self._card_host.setVisible(False)

        self._edge_union_geo = union_geo
        self._edge_start_card = QRectF(
            float(start_card_global.x() - union_geo.x()),
            float(start_card_global.y() - union_geo.y()),
            float(start_card_global.width()),
            float(start_card_global.height()),
        )
        self._edge_end_card = QRectF(
            float(end_card_global.x() - union_geo.x()),
            float(end_card_global.y() - union_geo.y()),
            float(end_card_global.width()),
            float(end_card_global.height()),
        )
        self._edge_cur_card = QRectF(self._edge_start_card)
        self._edge_morphing = True
        self._edge_blend = 1.0
        self.setGeometry(union_geo)
        if not self.isVisible():
            self.show()

        anim = QVariantAnimation(self)
        anim.setDuration(EDGE_UNDOCK_MS)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QEasingCurve.Type.OutQuint)

        def _prog(val) -> None:
            u = max(0.0, min(1.0, float(val)))
            self._edge_blend = 1.0 - u
            self._edge_cur_card = self._lerp_rect_f(self._edge_start_card, self._edge_end_card, u)
            self.update()

        anim.valueChanged.connect(_prog)
        anim.finished.connect(_finish)
        self._edge_anim = anim
        anim.start()

    def _animate_geometry(self, target: QRect, dur_ms: int = 210, on_done=None) -> None:
        self._stop_window_anims()
        anim = QPropertyAnimation(self, b"geometry", self)
        anim.setDuration(0 if self._reduced_motion else dur_ms)
        anim.setStartValue(self.geometry())
        anim.setEndValue(target)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        if on_done is not None:
            anim.finished.connect(on_done)
        self._geo_anim = anim
        anim.start()

    # ---- Minimal iOS-Style Open / Close Fade -----------------------------
    def _ios_open_anim(self, target: QRect) -> None:
        self._stop_window_anims()
        if self._reduced_motion:
            self.setGeometry(target)
            self.setWindowOpacity(1.0)
            self.show()
            _apply_win_desktop_owner(int(self.winId()), pinned=self._pinned)
            _bring_to_front_win(int(self.winId()), pinned=self._pinned)
            self.raise_()
            self.activateWindow()
            self._save_ui_state()
            self.visibility_changed.emit(True)
            return

        # Minimal iOS-style app open: subtle 0.91 -> 1.00 scale + smooth 0 -> 1 opacity (rests at exact 1.0!)
        sw = max(MIN_W, int(target.width() * 0.91))
        sh = max(COLLAPSED_H, int(target.height() * 0.91))
        start = QRect(
            target.x() + (target.width() - sw) // 2,
            target.y() + (target.height() - sh) // 2,
            sw,
            sh,
        )
        self.setGeometry(start)
        self.setWindowOpacity(0.0)
        self.show()
        _apply_win_desktop_owner(int(self.winId()), pinned=self._pinned)
        _bring_to_front_win(int(self.winId()), pinned=self._pinned)
        self.raise_()
        self.activateWindow()

        grp = QParallelAnimationGroup(self)
        g_anim = QPropertyAnimation(self, b"geometry", grp)
        g_anim.setDuration(IOS_OPEN_MS)
        g_anim.setStartValue(start)
        g_anim.setEndValue(target)
        g_anim.setEasingCurve(QEasingCurve.Type.OutQuint)

        o_anim = QPropertyAnimation(self, b"windowOpacity", grp)
        o_anim.setDuration(int(IOS_OPEN_MS * 0.85))
        o_anim.setStartValue(0.0)
        o_anim.setEndValue(1.0)
        o_anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        grp.addAnimation(g_anim)
        grp.addAnimation(o_anim)

        def _done() -> None:
            self._win_anim = None
            self.setGeometry(target)
            self.setWindowOpacity(1.0)  # always 100% crisp opaque text at rest
            self._save_ui_state()
            self.visibility_changed.emit(True)

        grp.finished.connect(_done)
        self._win_anim = grp
        grp.start()

    def summon_from_dock(self, origin: QPointF | None = None) -> None:
        """Always bring Q-Notes smoothly to the front with a minimal iOS-style open (no drop/jelly)."""
        self._user_hidden = False
        if self._edge_docked is not None:
            self.show()
            self.setWindowOpacity(1.0)
            self._exit_edge_dock(animate=True, focus_after=True)
            return

        full_w = self._expanded_w + JELLY_PAD * 2
        full_h = COLLAPSED_H if self._collapsed else self._expanded_h + JELLY_PAD * 2
        target = QRect(self.x(), self.y(), full_w, full_h)
        self._ios_open_anim(target)

    def show_smooth(self) -> None:
        self._user_hidden = False
        if self._edge_docked is not None:
            self.setWindowOpacity(1.0)
            self.show()
            _apply_win_desktop_owner(int(self.winId()), pinned=self._pinned)
            self._save_ui_state()
            self.visibility_changed.emit(True)
            return
        full_w = self._expanded_w + JELLY_PAD * 2
        full_h = COLLAPSED_H if self._collapsed else self._expanded_h + JELLY_PAD * 2
        self._ios_open_anim(QRect(self.x(), self.y(), full_w, full_h))

    def hide_smooth(self) -> None:
        self.save_now()
        self._user_hidden = True
        self._edge_hide_timer.stop()
        self._edge_pin_pill.hide_now()
        self._tab_hovered = False
        self._pill_hovered = False
        self._stop_window_anims()
        cur = QRect(self.geometry())
        if self._reduced_motion or not self.isVisible():
            self.hide()
            self.setWindowOpacity(1.0)
            self._save_ui_state()
            self.visibility_changed.emit(False)
            return

        sw = max(EDGE_TAB_W + JELLY_PAD * 2, int(cur.width() * 0.94))
        sh = max(COLLAPSED_H if self._edge_docked is None else EDGE_TAB_H, int(cur.height() * 0.94))
        target = QRect(
            cur.x() + (cur.width() - sw) // 2,
            cur.y() + (cur.height() - sh) // 2,
            sw,
            sh,
        )

        grp = QParallelAnimationGroup(self)
        g_anim = QPropertyAnimation(self, b"geometry", grp)
        g_anim.setDuration(IOS_CLOSE_MS)
        g_anim.setStartValue(cur)
        g_anim.setEndValue(target)
        g_anim.setEasingCurve(QEasingCurve.Type.InOutCubic)

        o_anim = QPropertyAnimation(self, b"windowOpacity", grp)
        o_anim.setDuration(IOS_CLOSE_MS)
        o_anim.setStartValue(self.windowOpacity())
        o_anim.setEndValue(0.0)
        o_anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        grp.addAnimation(g_anim)
        grp.addAnimation(o_anim)

        def _finish() -> None:
            self._win_anim = None
            self.hide()
            self.setGeometry(cur)
            self.setWindowOpacity(1.0)
            self._save_ui_state()
            self.visibility_changed.emit(False)

        grp.finished.connect(_finish)
        self._win_anim = grp
        grp.start()

    def toggle(self) -> None:
        if self.isVisible() and not self._user_hidden:
            self.hide_smooth()
        else:
            self.summon_from_dock()

    def restore_if_was_open(self) -> None:
        if not self._user_hidden:
            self.show_smooth()

    def _save_ui_state(self) -> None:
        if self.isVisible() and not self._collapsed and self._edge_docked is None:
            self._expanded_w = max(MIN_W, self.width() - JELLY_PAD * 2)
            self._expanded_h = max(MIN_H, self.height() - JELLY_PAD * 2)
        _atomic_write_json(STATE_FILE, {
            "x": self.x(),
            "y": self.y(),
            "width": self._expanded_w,
            "height": self._expanded_h,
            "bg_alpha": self._bg_alpha,
            "pinned": self._pinned,
            "collapsed": self._collapsed,
            "sidebar_open": self._sidebar_open,
            "settings_open": self._settings_open,
            "font_px": self._font_px,
            "spacing_idx": self._spacing_idx,
            "high_contrast": self._high_contrast,
            "reduced_motion": self._reduced_motion,
            "magnetic_snap": self._magnetic_snap,
            "edge_docked": self._edge_docked,
            "active_id": self._active_id,
            "was_open": not self._user_hidden,
        })

    # ---- Magnetic Corners + Drag + Resize (zero jelly wobble!) -----------
    def _apply_magnet_and_clamp(self, raw_pos: QPoint, cursor_global: QPoint) -> tuple[QPoint, QPoint | None]:
        sg = self._screen_avail(cursor_global)
        card_w = self.width() - JELLY_PAD * 2
        card_h = self.height() - JELLY_PAD * 2

        min_x = sg.left() + CORNER_MARGIN - JELLY_PAD
        max_x = sg.right() - card_w - CORNER_MARGIN - JELLY_PAD
        min_y = sg.top() + CORNER_MARGIN - JELLY_PAD
        max_y = sg.bottom() - card_h - CORNER_MARGIN - JELLY_PAD

        # Detect forced push past left/right screen edge -> vertical edge-dock hint
        self._edge_hint = None
        if self._magnetic_snap:
            if raw_pos.x() < min_x - EDGE_FORCE_PX:
                self._edge_hint = "left"
            elif raw_pos.x() > max_x + EDGE_FORCE_PX:
                self._edge_hint = "right"

        # Clamp so window never gets lost off-screen
        cx = max(min_x, min(max_x, raw_pos.x()))
        cy = max(min_y, min(max_y, raw_pos.y()))

        # Highlight nearest corner within magnet radius; smooth glide happens on release!
        self._magnet_hint = False
        snap_corner: QPoint | None = None
        if self._magnetic_snap and self._edge_hint is None:
            corners = (
                QPoint(min_x, min_y),
                QPoint(max_x, min_y),
                QPoint(min_x, max_y),
                QPoint(max_x, max_y),
            )
            for corner in corners:
                if math.hypot(cx - corner.x(), cy - corner.y()) < MAGNET_RADIUS:
                    self._magnet_hint = True
                    snap_corner = corner
                    break

        return QPoint(cx, cy), snap_corner

    def _in_resize_corner(self, pos: QPoint) -> bool:
        if self._collapsed or self._edge_docked is not None:
            return False
        cr = self._card_rect_local()
        return pos.x() >= cr.right() - RESIZE_EDGE - 4 and pos.y() >= cr.bottom() - RESIZE_EDGE - 4

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            if self._edge_docked is not None:
                self._exit_edge_dock()
                event.accept()
                return
            pos = event.position().toPoint()
            if self._title_edit.hasFocus():
                self._commit_title()
            if self._in_resize_corner(pos):
                self._resizing = True
                self._resize_origin_pos = event.globalPosition().toPoint()
                self._resize_origin_size = (self.width(), self.height())
                event.accept()
                return
            if pos.y() <= JELLY_PAD + HEADER_H + 6:
                self._dragging = True
                gp = event.globalPosition().toPoint()
                self._drag_offset = gp - self.frameGeometry().topLeft()
                self._drag_start_global = gp
                self._last_drag_global = gp
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        pos = event.position().toPoint()
        if self._resizing:
            delta = event.globalPosition().toPoint() - self._resize_origin_pos
            nw = max(MIN_W + JELLY_PAD * 2, self._resize_origin_size[0] + delta.x())
            nh = max(MIN_H + JELLY_PAD * 2, self._resize_origin_size[1] + delta.y())
            self.resize(nw, nh)
            self._expanded_w = nw - JELLY_PAD * 2
            self._expanded_h = nh - JELLY_PAD * 2
            event.accept()
            return
        if self._dragging:
            gp = event.globalPosition().toPoint()
            raw_pos = gp - self._drag_offset
            pos_clamped, _snap = self._apply_magnet_and_clamp(raw_pos, gp)
            self._last_drag_global = gp
            self.move(pos_clamped)
            self.update()
            event.accept()
            return
        if self._in_resize_corner(pos):
            self.setCursor(Qt.CursorShape.SizeFDiagCursor)
        elif self._edge_docked is None:
            self.unsetCursor()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if self._dragging or self._resizing:
            was_dragging = self._dragging
            self._dragging = False
            self._resizing = False
            if was_dragging and self._edge_hint in ("left", "right"):
                self._enter_edge_dock(self._edge_hint, animate=True)
            else:
                gp = event.globalPosition().toPoint()
                _, snap_corner = self._apply_magnet_and_clamp(self.pos(), gp)
                self._edge_hint = None
                self._magnet_hint = False
                if snap_corner is not None and not self._reduced_motion:
                    self._animate_geometry(
                        QRect(snap_corner.x(), snap_corner.y(), self.width(), self.height()),
                        dur_ms=CORNER_SNAP_MS,
                        on_done=self._save_ui_state,
                    )
                else:
                    if snap_corner is not None:
                        self.move(snap_corner)
                    self._save_ui_state()
                self.update()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    # ---- Smoked Liquid-Glass Paint (with Jelly Transform & Edge Tab) -----
    def _paint_card_surface(self, p: QPainter, rect: QRectF) -> None:
        # Soft ambient drop shadow
        for pad, a in ((5.0, 22), (2.5, 38), (1.0, 56)):
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, a))
            p.drawRoundedRect(rect.adjusted(-pad, -pad + 1.5, pad, pad + 3.0), CORNER_R + pad * 0.4, CORNER_R + pad * 0.4)

        # Raycast-inspired dark smoked-obsidian glass fill (only background alpha changes!)
        eff_alpha = min(252, self._bg_alpha + (34 if self._high_contrast else 0))
        body = QLinearGradient(rect.topLeft(), rect.bottomRight())
        body.setColorAt(0.0, QColor(20, 21, 27, min(255, eff_alpha + 8)))
        body.setColorAt(0.55, QColor(13, 14, 19, eff_alpha))
        body.setColorAt(1.0, QColor(9, 10, 14, max(65, eff_alpha - 10)))
        p.setBrush(body)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(rect, CORNER_R, CORNER_R)

        clip = QPainterPath()
        clip.addRoundedRect(rect, CORNER_R, CORNER_R)
        p.save()
        p.setClipPath(clip)

        # Subtle cool-silver liquid-glass sheen (no flashy purple)
        sheen_a = int(14 + (1.0 - eff_alpha / 255.0) * 14)
        glow = QRadialGradient(QPointF(rect.left() + rect.width() * 0.22, rect.top() + 14.0), rect.width() * 0.6)
        glow.setColorAt(0.0, QColor(ACCENT.red(), ACCENT.green(), ACCENT.blue(), sheen_a))
        glow.setColorAt(1.0, QColor(ACCENT.red(), ACCENT.green(), ACCENT.blue(), 0))
        p.setBrush(glow)
        p.drawRect(rect)

        # Subtle state-change pulse
        if self._pulse_t < 1.0:
            ease = 1.0 - (1.0 - self._pulse_t) ** 2.2
            rr = 24.0 + ease * max(rect.width(), rect.height()) * 0.8
            ra = int((1.0 - self._pulse_t) * 42)
            p.setPen(QPen(QColor(255, 255, 255, ra), 1.4))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(rect.center(), rr, rr * 0.88)

        # Crisp top specular edge
        spec = QLinearGradient(rect.left() + 18.0, rect.top(), rect.right() - 18.0, rect.top())
        spec.setColorAt(0.0, QColor(255, 255, 255, 0))
        spec.setColorAt(0.5, QColor(255, 255, 255, 68))
        spec.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.setPen(QPen(spec, 1.15))
        p.drawLine(QPointF(rect.left() + 20.0, rect.top() + 0.8), QPointF(rect.right() - 20.0, rect.top() + 0.8))

        # Edge-dock force indicator bar
        if self._edge_hint in ("left", "right"):
            ex = rect.left() + 2.5 if self._edge_hint == "left" else rect.right() - 5.5
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(ACCENT_GLOW.red(), ACCENT_GLOW.green(), ACCENT_GLOW.blue(), 190))
            p.drawRoundedRect(QRectF(ex, rect.top() + 28.0, 3.0, rect.height() - 56.0), 1.5, 1.5)
        p.restore()

        # Border
        if self._edge_hint is not None:
            border_col = QColor(ACCENT_GLOW.red(), ACCENT_GLOW.green(), ACCENT_GLOW.blue(), 185)
        elif self._magnet_hint:
            border_col = QColor(255, 255, 255, 130)
        elif self._high_contrast:
            border_col = QColor(255, 255, 255, 125)
        elif self._pinned:
            border_col = QColor(ACCENT_GLOW.red(), ACCENT_GLOW.green(), ACCENT_GLOW.blue(), 110)
        else:
            border_col = QColor(255, 255, 255, 44)
        p.setPen(QPen(border_col, 1.15))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(rect, CORNER_R, CORNER_R)

        # Resize grip
        if not self._collapsed and self._edge_docked is None:
            p.setPen(QPen(QColor(255, 255, 255, 58), 1.25, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            rx, ry = rect.right() - 8.0, rect.bottom() - 8.0
            p.drawLine(QPointF(rx - 7.0, ry), QPointF(rx, ry - 7.0))
            p.drawLine(QPointF(rx - 3.0, ry), QPointF(rx, ry - 3.0))

    def _paint_edge_tab(self, p: QPainter, rect: QRectF, alpha: float = 1.0) -> None:
        side = self._edge_docked or self._edge_morph_side or "right"
        p.save()
        p.setOpacity(max(0.0, min(1.0, alpha)))
        cx, cy = rect.center().x(), rect.center().y()

        # Vertical accent bar hugging the screen edge
        bar_x = rect.left() + 3.5 if side == "left" else rect.right() - 6.0
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 145))
        p.drawRoundedRect(QRectF(bar_x, rect.top() + 26.0, 2.5, max(12.0, rect.height() - 52.0)), 1.2, 1.2)

        # Crisp geometric 'Q' at top of tab
        if rect.height() > 64.0:
            p.setPen(QPen(QColor(246, 247, 252), 1.65, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.setBrush(Qt.BrushStyle.NoBrush)
            q_y = rect.top() + 24.0
            p.drawEllipse(QPointF(cx, q_y), 4.6, 4.6)
            p.drawLine(QPointF(cx + 2.0, q_y + 2.0), QPointF(cx + 5.2, q_y + 5.2))

        # Rotated tracked "NOTES" label
        p.save()
        p.translate(cx, cy + 16.0)
        p.rotate(-90 if side == "right" else 90)
        f = crisp_font(UI_FONT, 9, QFont.Weight.DemiBold)
        f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 2.0)
        p.setFont(f)
        p.setPen(QColor(214, 218, 232, 195))
        p.drawText(QRectF(-44.0, -10.0, 88.0, 20.0), Qt.AlignmentFlag.AlignCenter, "NOTES")
        p.restore()
        p.restore()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        if self._edge_morphing:
            # Stationary OS window — draw subpixel interpolated QRectF with ZERO border shake!
            rect = self._edge_cur_card
            self._paint_card_surface(p, rect)
            b = max(0.0, min(1.0, self._edge_blend))
            if self._edge_snapshot is not None and b < 0.99:
                clip = QPainterPath()
                clip.addRoundedRect(rect, CORNER_R, CORNER_R)
                p.save()
                p.setClipPath(clip)
                p.setOpacity(1.0 - b)
                p.drawPixmap(rect, self._edge_snapshot, QRectF(self._edge_snapshot.rect()))
                p.restore()
            if b > 0.01:
                self._paint_edge_tab(p, rect, alpha=b)
            return

        rect = self._card_rect_local()
        self._paint_card_surface(p, rect)
        if self._edge_docked is not None:
            self._paint_edge_tab(p, rect, alpha=1.0)


if __name__ == "__main__":
    app = QApplication(sys.argv)
    win = QNotesWindow()
    win.summon_from_dock()
    sys.exit(app.exec())