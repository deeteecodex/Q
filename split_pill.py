"""split_pill.py - Bouncy dual-profile liquid mitosis Split Pill for Q's StatusIsland.

Features:
* Subpixel height lock to StatusIsland (no top-of-screen clamp offset).
* Two independent mitosis animations:
  - Welcome Mode (~50px Liquid Glass): slower syrupy stretch (0.88s), thick translucent
    hourglass neck, evaporating snap micro-droplet, and juicy jelly squash-and-stretch bounce.
  - Normal Mode (~34-40px Sleek Dark): tighter, snappier stretch (0.62s) locked to header
    height (hd_s.x) with crisp elastic bounce and confirm-blob collision shifting.
* Standalone demo: run `python split_pill.py` to test both modes right away.
"""

from __future__ import annotations

import math
import re
import time
from typing import Callable

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QConicalGradient,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)
from PySide6.QtWidgets import QWidget

try:
    import theme
except Exception:
    theme = None

try:
    from ui_fx import CODE_FONT, UI_FONT, crisp_font
except Exception:
    CODE_FONT = "Consolas"
    UI_FONT = theme.font_family() if theme is not None else "Segoe UI"

    def crisp_font(family: str, pt: int, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
        f = QFont(family, pt, weight)
        f.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
        return f


_DUR_RE = re.compile(
    r"(?:(\d+)\s*h(?:ours?|rs?)?)?\s*(?:(\d+)\s*m(?:in(?:ute)?s?)?)?\s*(?:(\d+)\s*s(?:ec(?:ond)?s?)?)?",
    re.IGNORECASE,
)
_MMSS_RE = re.compile(r"^(\d{1,3}):(\d{2})$")

OVERLAP_X = 36.0          # Left canvas overlap so bridge welds cleanly onto island edge
TOP_MARGIN_PX = 10
WELCOME_BG_ALPHA = 148
WELCOME_BORDER_ALPHA = 115

# Two completely independent mitosis feel profiles
ANIM_PROFILES = {
    "welcome": {
        "stretch_dur": 0.48,     # Deliberate syrupy stretch you can clearly see
        "merge_dur": 0.42,
        "gap_px": 14.0,
        "pos_k": 210.0,          # Bouncy post-snap slide spring (low damping = visible overshoot)
        "pos_c": 11.2,
        "snap_vel": 240.0,       # Forward slingshot kick when liquid neck snaps
        "jelly_k": 290.0,        # Squash & stretch wobble spring
        "jelly_c": 9.8,          # ~3 juicy wobbles before settling
        "jelly_kick": -82.0,     # Negative = tall/narrow squash right on snap -> wide -> settle
        "neck_ratio": 0.94,
        "neck_power": 1.12,
        "pull_strength": 1.05,   # Strong parent-island right-edge stretch & boing-back
        "drop_r": 4.0,           # Evaporating liquid bead radius at snap point
        "drop_dur": 0.24,
    },
    "normal": {
        "stretch_dur": 0.34,     # Tighter & snappier for compact 34-40px Normal pill
        "merge_dur": 0.30,
        "gap_px": 10.0,
        "pos_k": 290.0,
        "pos_c": 14.5,
        "snap_vel": 185.0,
        "jelly_k": 360.0,
        "jelly_c": 12.2,         # ~2 crisp wobbles
        "jelly_kick": -58.0,
        "neck_ratio": 0.84,
        "neck_power": 1.32,
        "pull_strength": 0.65,
        "drop_r": 3.0,
        "drop_dur": 0.18,
    },
}


def parse_timer_spec(raw: str) -> tuple[int, str]:
    """Parse specs like '5m', '25m Study', '90s Tea', '1h15m Physics', '10:00'."""
    s = (raw or "").strip()
    if not s:
        return 0, ""
    parts = s.split(None, 1)
    first = parts[0]
    rest = parts[1].strip() if len(parts) > 1 else ""

    m_col = _MMSS_RE.match(first)
    if m_col:
        return int(m_col.group(1)) * 60 + int(m_col.group(2)), rest[:14]

    m = _DUR_RE.match(first)
    if m and any(m.groups()):
        hr = int(m.group(1) or 0)
        mn = int(m.group(2) or 0)
        sc = int(m.group(3) or 0)
        return hr * 3600 + mn * 60 + sc, rest[:14]

    if first.isdigit():
        return int(first) * 60, rest[:14]
    return 0, ""


def fmt_remaining(seconds: float) -> str:
    s = max(0, int(math.ceil(seconds)))
    if s >= 3600:
        h, rem = divmod(s, 3600)
        m, sec = divmod(rem, 60)
        return f"{h}:{m:02d}:{sec:02d}"
    m, sec = divmod(s, 60)
    return f"{m:02d}:{sec:02d}"


def _lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def _ease_in_out_cubic(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 4.0 * t * t * t if t < 0.5 else 1.0 - ((-2.0 * t + 2.0) ** 3) * 0.5


def _ease_out_cubic(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 1.0 - (1.0 - t) ** 3


def _surface_rgba() -> tuple[int, int, int, int]:
    return theme.surface_rgba() if theme is not None else (14, 14, 16, 235)


def _border_rgba() -> tuple[int, int, int, int]:
    return theme.border_rgba() if theme is not None else (255, 255, 255, 45)


def _theme_rgb(role: str, fallback: tuple[int, int, int]) -> tuple[int, int, int]:
    if theme is not None:
        try:
            return theme.color(role)
        except Exception:
            pass
    return fallback


class SplitPill(QWidget):
    """Detached companion pill born via bouncy liquid mitosis from StatusIsland."""

    timer_finished = Signal(str)
    action_dismissed = Signal()

    def __init__(
        self,
        island: QWidget | None = None,
        parent=None,
        extra_shift_fn: Callable[[], float] | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("SplitPillWindow")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

        self._island = island
        self._extra_shift_fn = extra_shift_fn
        self._extra_shift = 0.0
        self.play_sound: Callable[..., None] = lambda name, gain=1.0, delay=0.0: None

        self._mode = "hidden"      # "hidden" | "timer" | "done" | "status" | "action"
        self._total_s = 0.0
        self._remaining_s = 0.0
        self._paused = False
        self._label = ""
        self._status_text = ""
        self._status_accent = QColor("#7EF2A6")
        self._status_deadline = 0.0
        self._action_label = ""
        self._action_prev_label = ""
        self._action_cb: Callable[[], None] | None = None
        self._action_accent = QColor("#5EC8F5")
        self._action_deadline = 0.0
        self._action_icon = "save"
        self._action_prev_icon = "save"
        self._action_sweep_t = 1.0
        self._deadline = 0.0
        self._done_at = 0.0
        self._reminded = False

        # Live profile & geometry anchor (no vertical clamping!)
        self._anim_mode = "normal"
        self._welcome_blend = 0.0
        self._confirm_shift = 0.0
        self._local_cy = 35.0      # Exact header center Y in local canvas coords

        # Staged mitosis state machine: "hidden" | "stretching" | "settled" | "merging"
        self._phase = "hidden"
        self._phase_t = 0.0
        self._bridge_pinch = 0.0   # 0 = fat bud, 1 = snapped filament
        self._has_bridge = False

        # Physical springs for bouncy cell separation
        self._offset_x = 0.0       # Pill left-edge offset from island_edge_x
        self._offset_v = 0.0
        self._jelly_x = 0.0        # Width stretch (+px); height squashes inversely
        self._jelly_v = 0.0
        self._pull_x = 0.0         # Drives StatusIsland right-edge stretch & boing-back
        self._pull_v = 0.0
        self._pull_target = 0.0

        # Evaporating snap micro-droplet
        self._drop_age = 9.0
        self._drop_x = OVERLAP_X

        self._shell_alpha = 0.0
        self._text_alpha = 0.0
        self._grow_t = 0.0
        self._hovered = False
        self._hover_t = 0.0
        self._cur_w = 114.0
        self._cur_h = 40.0
        self._cur_gap = 10.0

        self._pulse_phase = 0.0
        self._t0 = time.monotonic()
        self._last_t = self._t0

        self._btn_pause_rect = QRectF()
        self._btn_close_rect = QRectF()
        self._btn_action_close_rect = QRectF()

        # Tall enough from y=0 downward for Welcome 50px + shadow + done halos + bounce
        self.resize(340, 120)
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)

    # ---- Public API ------------------------------------------------------
    def start_timer(self, seconds: int, label: str = "") -> None:
        seconds = max(1, int(seconds))
        self._mode = "timer"
        self._total_s = float(seconds)
        self._remaining_s = float(seconds)
        self._paused = False
        self._reminded = False
        self._label = (label or "FOCUS").strip().upper()[:12]
        self._deadline = time.monotonic() + float(seconds)
        self._trigger_birth()

    def pause_toggle(self) -> bool:
        if self._mode != "timer":
            return False
        now = time.monotonic()
        if self._paused:
            self._paused = False
            self._deadline = now + self._remaining_s
        else:
            self._remaining_s = max(0.0, self._deadline - now)
            self._paused = True
        self._jelly_v += 34.0
        self.update()
        return self._paused

    def set_status_pill(self, text: str, accent: str = "#7EF2A6", duration_s: float | None = None) -> None:
        if not text:
            self.dismiss()
            return
        self._mode = "status"
        self._status_text = text[:20]
        self._status_accent = QColor(accent)
        self._status_deadline = time.monotonic() + float(duration_s) if duration_s else 0.0
        self._action_cb = None
        self._action_deadline = 0.0
        self._trigger_birth()

    def start_action(
        self,
        label: str,
        on_click: Callable[[], None],
        *,
        timeout_s: float = 15.0,
        accent: str = "#5EC8F5",
        icon: str = "save",
    ) -> None:
        """Bud a clickable one-shot action pill via the exact same liquid mitosis animation."""
        self._mode = "action"
        self._action_label = (label or "Save").strip()[:22]
        self._action_prev_label = ""
        self._action_cb = on_click
        self._action_accent = QColor(accent)
        self._action_icon = icon
        self._action_prev_icon = icon
        self._action_sweep_t = 1.0
        self._action_deadline = time.monotonic() + float(timeout_s) if timeout_s > 0 else 0.0
        self._status_deadline = 0.0
        self._btn_action_close_rect = QRectF()
        self._trigger_birth()

    def update_action(
        self,
        label: str,
        on_click: Callable[[], None],
        *,
        timeout_s: float = 15.0,
        accent: str | None = None,
        icon: str | None = None,
    ) -> None:
        """Sweep-up the current action text/icon in place without re-splitting."""
        if self._phase in ("hidden", "merging") or self._mode != "action":
            self.start_action(
                label,
                on_click,
                timeout_s=timeout_s,
                accent=accent if accent is not None else self._action_accent.name(),
                icon=icon if icon is not None else self._action_icon,
            )
            return
        new_label = (label or "Save").strip()[:22]
        new_icon = icon if icon is not None else self._action_icon
        if new_label != self._action_label or new_icon != self._action_icon:
            self._action_prev_label = self._action_label
            self._action_prev_icon = self._action_icon
            self._action_sweep_t = 0.0
        self._action_label = new_label
        self._action_icon = new_icon
        self._action_cb = on_click
        if accent is not None:
            self._action_accent = QColor(accent)
        self._action_deadline = time.monotonic() + float(timeout_s) if timeout_s > 0 else 0.0
        self._status_deadline = 0.0
        self._jelly_v += -38.0
        self._last_t = time.monotonic()
        if not self._timer.isActive():
            self._timer.start()
        self.update()

    def active_right_extent(self) -> float:
        """Horizontal offset past StatusIsland's right edge while this pill is visible (0 when hidden)."""
        if self._phase in ("hidden", "merging"):
            return 0.0
        return max(0.0, self._offset_x + self._cur_w)

    def dismiss(self) -> None:
        if self._phase in ("hidden", "merging"):
            return
        was_action = self._mode == "action"
        self._action_cb = None
        self._action_deadline = 0.0
        self._status_deadline = 0.0
        if was_action:
            self.action_dismissed.emit()
        _, _, _, w_blend, _ = self._island_metrics()
        self._anim_mode = "welcome" if w_blend >= 0.5 else "normal"
        self._phase = "merging"
        self._phase_t = 0.0
        self._hovered = False
        self._last_t = time.monotonic()
        if not self._timer.isActive():
            self._timer.start()

    def is_timer_active(self) -> bool:
        return self._mode in ("timer", "done") and self._phase in ("stretching", "settled")

    def summary(self) -> str:
        if self._mode == "timer":
            st = "paused" if self._paused else "running"
            return f"{fmt_remaining(self._remaining_s)} ({self._label}, {st})"
        if self._mode == "done":
            return f"00:00 ({self._label}, done)"
        return "No active timer."

    # ---- Dynamic island anchor (exact vertical alignment) ---------------
    def _island_metrics(self) -> tuple[float, float, float, float, float]:
        """Return (right_edge_x, header_cy, header_h, welcome_blend, confirm_shift_px)."""
        screen = QGuiApplication.primaryScreen()
        geo = screen.geometry() if screen is not None else QRectF(0, 0, 1920, 1080)
        isl = self._island
        if isl is not None and isl.isVisible():
            if hasattr(isl, "split_anchor"):
                return isl.split_anchor()
            w_s = getattr(isl, "w_s", None)
            hd_s = getattr(isl, "hd_s", None)
            pill_w = float(w_s.x) if w_s is not None else 280.0
            pill_h = float(hd_s.x) if hd_s is not None else 40.0
            pill_h = max(32.0, min(54.0, pill_h))
            cx = isl.x() + isl.width() * 0.5
            right_edge = cx + pill_w * 0.5
            cy = isl.y() + TOP_MARGIN_PX + pill_h * 0.5
            w_blend = float(getattr(isl, "_welcome_a", 1.0 if getattr(isl, "welcome_mode", False) else 0.0))
            c_shift = 94.0 * float(getattr(isl, "_confirm_a", 0.0))
            return right_edge, cy, pill_h, w_blend, c_shift
        return float(geo.x() + geo.width() * 0.5 + 140.0), float(geo.y() + TOP_MARGIN_PX + 25.0), 50.0, 1.0, 0.0

    def _set_island_pull(self, pull: float) -> None:
        if self._extra_shift >= 4.0:
            return
        if self._island is not None and hasattr(self._island, "set_mitosis_pull"):
            self._island.set_mitosis_pull(pull)

    def _reposition(self) -> tuple[float, float, float]:
        right_edge, anchor_cy, target_h, w_blend, confirm_shift = self._island_metrics()
        extra_shift = float(self._extra_shift_fn()) if self._extra_shift_fn is not None else 0.0
        self._extra_shift = extra_shift
        win_x = int(round(right_edge + confirm_shift + extra_shift - OVERLAP_X))
        # Anchor window top to island.y() (screen top) so win_y is NEVER clamped!
        if self._island is not None and self._island.isVisible():
            win_y = int(self._island.y())
        else:
            screen = QGuiApplication.primaryScreen()
            win_y = int(screen.geometry().y()) if screen is not None else 0
        self.move(win_x, win_y)
        self._local_cy = anchor_cy - float(win_y)
        return target_h, w_blend, confirm_shift

    def _trigger_birth(self) -> None:
        _, _, target_h, w_blend, c_shift = self._island_metrics()
        self._anim_mode = "welcome" if w_blend >= 0.5 else "normal"
        prof = ANIM_PROFILES[self._anim_mode]

        if self._phase == "settled":
            # Already split: tactile bouncy pop instead of resetting
            self._jelly_v += prof["jelly_kick"] * 0.65
            self._offset_v += 95.0
            self.update()
            return

        self._cur_h = target_h
        self._welcome_blend = w_blend
        self._confirm_shift = c_shift
        self._cur_gap = prof["gap_px"]
        self._phase = "stretching"
        self._phase_t = 0.0
        self._offset_x = -target_h * 0.72
        self._offset_v = 0.0
        self._jelly_x = 0.0
        self._jelly_v = 0.0
        self._pull_x = 0.0
        self._pull_v = 0.0
        self._pull_target = 0.0
        self._bridge_pinch = 0.0
        self._has_bridge = True
        self._drop_age = 9.0
        self._shell_alpha = 0.0
        self._text_alpha = 0.0
        self._grow_t = 0.0

        self._reposition()
        self.show()
        if self._island is not None and self._island.isVisible():
            self.stackUnder(self._island)
        else:
            self.raise_()
        self._last_t = time.monotonic()
        if not self._timer.isActive():
            self._timer.start()
        self.update()

    # ---- Events ----------------------------------------------------------
    def enterEvent(self, event) -> None:
        self._hovered = True
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        pos = event.position()
        if self._mode == "action":
            if self._hover_t > 0.35 and self._btn_action_close_rect.contains(pos):
                self.dismiss()
                return
            cb = self._action_cb
            self._action_cb = None
            self._action_deadline = 0.0
            if cb is not None:
                self._jelly_v += -42.0
                self.update()
                cb()
            return
        if self._mode in ("done", "status"):
            self.dismiss()
            return
        if self._hover_t > 0.35:
            if self._btn_close_rect.contains(pos):
                self.dismiss()
                return
            if self._btn_pause_rect.contains(pos):
                self.pause_toggle()
                return
        self.pause_toggle()

    # ---- Physics & Staged Mitosis Loop -----------------------------------
    def _step_springs(self, dt: float, prof: dict, step_pos: bool) -> None:
        sub_n = 4
        h_dt = dt / sub_n
        pk, pc = prof["pos_k"], prof["pos_c"]
        jk, jc = prof["jelly_k"], prof["jelly_c"]
        for _ in range(sub_n):
            if step_pos:
                acc = pk * (self._cur_gap - self._offset_x) - pc * self._offset_v
                self._offset_v += acc * h_dt
                self._offset_x += self._offset_v * h_dt

            j_acc = -jk * self._jelly_x - jc * self._jelly_v
            self._jelly_v += j_acc * h_dt
            self._jelly_x += self._jelly_v * h_dt

            # Underdamped parent-island recoil spring so island boings back on snap
            p_acc = 260.0 * (self._pull_target - self._pull_x) - 13.5 * self._pull_v
            self._pull_v += p_acc * h_dt
            self._pull_x += self._pull_v * h_dt

    def _tick(self) -> None:
        now = time.monotonic()
        dt = min(0.04, max(0.001, now - self._last_t))
        self._last_t = now
        self._pulse_phase += dt * 3.8
        self._drop_age += dt

        if self._mode == "timer" and not self._paused:
            self._remaining_s = max(0.0, self._deadline - now)
            if self._remaining_s <= 0.0:
                self._mode = "done"
                self._done_at = now
                self._reminded = False
                self._jelly_v += -65.0
                self.play_sound("timer_done")
                self.timer_finished.emit(self._label)
        elif self._mode == "done":
            elapsed_done = now - self._done_at
            if not self._reminded and elapsed_done >= 4.5:
                self._reminded = True
                self.play_sound("timer_done", gain=0.78)
            if elapsed_done > 20.0:
                self.dismiss()
        elif self._mode == "action":
            if self._action_sweep_t < 1.0:
                self._action_sweep_t = min(1.0, self._action_sweep_t + dt / 0.28)
            if self._action_deadline > 0.0 and now >= self._action_deadline:
                self.dismiss()
        elif self._mode == "status":
            if self._status_deadline > 0.0 and now >= self._status_deadline:
                self.dismiss()

        target_h, w_blend, c_shift = self._reposition()
        self._confirm_shift = c_shift
        self._welcome_blend += (w_blend - self._welcome_blend) * min(1.0, dt * 10.0)
        self._cur_h += (target_h - self._cur_h) * min(1.0, dt * 14.0)

        prof = ANIM_PROFILES[self._anim_mode]
        target_gap = _lerp(ANIM_PROFILES["normal"]["gap_px"], ANIM_PROFILES["welcome"]["gap_px"], self._welcome_blend)
        self._cur_gap += (target_gap - self._cur_gap) * min(1.0, dt * 10.0)

        if self._phase == "stretching":
            # Phase 1: Slow, readable liquid stretch & hourglass neck thinning
            self._phase_t += dt / prof["stretch_dur"]
            u = min(1.0, self._phase_t)
            eu = _ease_in_out_cubic(u)

            start_x = -self._cur_h * 0.70
            snap_x = self._cur_gap * 0.68
            self._offset_x = _lerp(start_x, snap_x, eu)
            self._grow_t = 0.22 + 0.56 * eu
            self._shell_alpha = min(1.0, u * 3.2)
            self._text_alpha = max(0.0, (u - 0.68) / 0.32) * 0.35

            self._has_bridge = self._confirm_shift < 4.0
            self._bridge_pinch = max(0.0, (u - 0.14) / 0.86)

            # Pill stretches slightly horizontally while being pulled by the liquid neck
            self._jelly_x = math.sin(u * math.pi) * (5.2 if self._anim_mode == "welcome" else 3.6)
            self._jelly_v = 0.0

            # Pull parent island right edge outward as tension peaks
            self._pull_target = math.sin(min(1.0, u * 1.15) * math.pi * 0.5) * prof["pull_strength"]
            self._step_springs(dt, prof, step_pos=False)

            if u >= 1.0:
                # THE SNAP! Break filament, fire bouncy springs + micro-droplet!
                self._phase = "settled"
                self._phase_t = 0.0
                self._has_bridge = False
                self._offset_v = prof["snap_vel"]
                self._jelly_v = prof["jelly_kick"]
                self._pull_target = 0.0
                self._pull_v = -7.5 * prof["pull_strength"]  # Parent cell snaps back past 0!
                self._drop_age = 0.0
                self._drop_x = OVERLAP_X + max(2.0, self._offset_x * 0.45)

        elif self._phase == "settled":
            # Phase 2 & 3: Elastic slingshot overshoot + jelly squash/stretch settle
            self._phase_t += dt
            self._has_bridge = False
            self._grow_t += (1.0 - self._grow_t) * min(1.0, dt * 13.0)
            self._shell_alpha = 1.0
            self._text_alpha += (1.0 - self._text_alpha) * min(1.0, dt * 11.0)
            self._pull_target = 0.0
            self._step_springs(dt, prof, step_pos=True)

        elif self._phase == "merging":
            # Reverse mitosis: fade text -> reach meniscus -> suck back into island
            self._phase_t += dt / prof["merge_dur"]
            u = min(1.0, self._phase_t)
            eu = _ease_in_out_cubic(u)

            end_x = -self._cur_h * 0.72
            self._offset_x = _lerp(self._cur_gap, end_x, eu)
            self._grow_t = max(0.0, 1.0 - eu * 0.85)
            self._text_alpha = max(0.0, 1.0 - u * 3.5)
            self._shell_alpha = max(0.0, 1.0 - max(0.0, (u - 0.65) / 0.35))

            # Magnetic bridge reforms as it gets close to the island
            if self._confirm_shift < 4.0 and 0.12 < u < 0.90:
                self._has_bridge = True
                self._bridge_pinch = max(0.0, 1.0 - (u - 0.12) / 0.58)
                self._pull_target = math.sin(u * math.pi) * prof["pull_strength"] * 0.7
            else:
                self._has_bridge = False
                self._pull_target = 0.0

            self._step_springs(dt, prof, step_pos=False)

            if u >= 1.0:
                self._phase = "hidden"
                self._mode = "hidden"
                self._has_bridge = False
                self._set_island_pull(0.0)
                self._timer.stop()
                self.hide()
                return

        self._set_island_pull(self._pull_x if abs(self._pull_x) > 0.005 else 0.0)

        target_ht = 1.0 if self._hovered and self._mode in ("timer", "action") and self._phase == "settled" else 0.0
        self._hover_t += (target_ht - self._hover_t) * min(1.0, dt * 11.0)

        target_w = self._compute_target_width()
        self._cur_w += (target_w - self._cur_w) * min(1.0, dt * 12.0)
        self.update()

    def _compute_target_width(self) -> float:
        fm = QFontMetrics(crisp_font(CODE_FONT, 13, QFont.Weight.DemiBold))
        if self._mode == "status":
            sfm = QFontMetrics(crisp_font(UI_FONT, 12, QFont.Weight.Medium))
            return max(94.0, sfm.horizontalAdvance(self._status_text) + 42.0)
        if self._mode == "action":
            afm = QFontMetrics(crisp_font(UI_FONT, 12, QFont.Weight.DemiBold))
            return max(108.0, 34.0 + afm.horizontalAdvance(self._action_label) + 18.0 + 28.0 * self._hover_t)
        t_txt = fmt_remaining(self._remaining_s)
        base = max(106.0, 48.0 + fm.horizontalAdvance(t_txt) + 18.0)
        return base + 58.0 * self._hover_t

    def _build_mitosis_path(
        self,
        pill_rect: QRectF,
        island_edge_x: float,
        cy: float,
        prof: dict,
    ) -> tuple[QPainterPath, bool]:
        """Connect island's right cap to budding daughter pill via a gooey hourglass neck."""
        h = pill_rect.height()
        r = h * 0.5
        pill_path = QPainterPath()
        pill_path.addRoundedRect(pill_rect, r, r)

        if not self._has_bridge:
            return pill_path, False

        pinch = max(0.0, min(1.0, self._bridge_pinch))
        neck_half = r * prof["neck_ratio"] * ((1.0 - pinch) ** prof["neck_power"])
        if neck_half < 1.3:
            return pill_path, False

        # Start at the island's semicircle tangent so the meniscus hugs the curve
        x_left = island_edge_x - r * 0.96
        x_right = pill_rect.left() + r * 0.96
        if x_right <= x_left + 2.0:
            return pill_path, False

        mid_x = (x_left + x_right) * 0.5
        cap_y = r * _lerp(0.98, 0.78, pinch)
        ctrl = max(3.0, (x_right - x_left) * 0.24)

        bridge = QPainterPath()
        bridge.moveTo(x_left, cy - cap_y)
        bridge.cubicTo(mid_x - ctrl, cy - neck_half, mid_x + ctrl, cy - neck_half, x_right, cy - cap_y)
        bridge.lineTo(x_right, cy + cap_y)
        bridge.cubicTo(mid_x + ctrl, cy + neck_half, mid_x - ctrl, cy + neck_half, x_left, cy + cap_y)
        bridge.closeSubpath()

        return pill_path.united(bridge), True

    # ---- Painting --------------------------------------------------------
    def paintEvent(self, event) -> None:
        if self._phase == "hidden" or self._shell_alpha <= 0.01:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        prof = ANIM_PROFILES[self._anim_mode]
        wb = max(0.0, min(1.0, self._welcome_blend))
        cy = self._local_cy
        elapsed = time.monotonic() - self._t0
        island_edge_x = OVERLAP_X

        h = self._cur_h
        full_w = self._cur_w
        # Start as a round cell droplet (width ≈ height), expand smoothly into full pill
        draw_w = _lerp(h * 0.92, full_w, self._grow_t)

        # Area-preserving jelly squash & stretch (wider = shorter, narrower = taller)
        jx = max(-7.5, min(7.5, self._jelly_x))
        jy = -jx * 0.52
        pill_w = max(h * 0.80, draw_w + jx)
        pill_h = max(26.0, h + jy)
        pill_x = island_edge_x + self._offset_x - jx * 0.35

        pill_rect = QRectF(pill_x, cy - pill_h * 0.5, pill_w, pill_h)

        # Subtle breathing scale pulse when timer is done
        if self._mode == "done":
            breath = 1.0 + 0.032 * math.sin(self._pulse_phase * 2.1)
            dw = pill_rect.width() * (breath - 1.0)
            dh = pill_rect.height() * (breath - 1.0)
            pill_rect = pill_rect.adjusted(-dw * 0.5, -dh * 0.5, dw * 0.5, dh * 0.5)

        body_path, has_bridge = self._build_mitosis_path(pill_rect, island_edge_x, cy, prof)
        shell_alpha = self._shell_alpha
        text_alpha = self._text_alpha

        sr, sg, sb, sa = _surface_rgba()
        br, bg, bb, ba = _border_rgba()
        ar, ag, ab = _theme_rgb("accent", (255, 60, 60))

        if self._mode == "done":
            accent = QColor("#FF6161")
            tint, tint_mix = (48, 14, 18), 0.75
        elif self._mode == "timer" and self._paused:
            accent = QColor("#F5B95E")
            tint, tint_mix = (36, 26, 12), 0.42
        elif self._mode == "timer" and self._remaining_s <= 30.0:
            accent = QColor("#FF6161")
            tint, tint_mix = (40, 14, 16), 0.52
        elif self._mode == "status":
            accent = QColor(self._status_accent)
            tint, tint_mix = (sr, sg, sb), 0.0
        elif self._mode == "action":
            accent = QColor(self._action_accent)
            tint, tint_mix = (accent.red(), accent.green(), accent.blue()), 0.10 + 0.08 * self._hover_t
        else:
            accent = QColor("#5EC8F5")
            tint, tint_mix = (sr, sg, sb), 0.0

        base_r = int(_lerp(sr, tint[0], tint_mix))
        base_g = int(_lerp(sg, tint[1], tint_mix))
        base_b = int(_lerp(sb, tint[2], tint_mix))

        # Expanding layered halo ripples when DONE
        if self._mode == "done":
            for phase_shift in (0.0, 0.5):
                rp = (self._pulse_phase * 0.36 + phase_shift) % 1.0
                spread = rp * 15.0
                halo_a = int((1.0 - rp) ** 1.45 * 140 * shell_alpha)
                halo_r = pill_rect.adjusted(-spread, -spread, spread, spread)
                hp = QPainterPath()
                hp.addRoundedRect(halo_r, halo_r.height() * 0.5, halo_r.height() * 0.5)
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(QColor(255, 97, 97, halo_a), 2.2 - rp * 1.1))
                p.drawPath(hp)

        # Carve out StatusIsland's exact curved pill shape in translucent Welcome mode
        # (no flat vertical cut line, no double-darkened glass overlap)
        p.save()
        if wb > 0.05 and (self._offset_x < 6.0 or has_bridge):
            isl_h = self._cur_h
            isl_r = min(isl_h * 0.5, 24.0)  # Matches CARD_RADIUS in island.py
            isl_rect = QRectF(island_edge_x - 160.0, cy - isl_h * 0.5, 160.0, isl_h).adjusted(0.6, 0.6, -0.6,
                                                                                              -0.6)
            isl_path = QPainterPath()
            isl_path.addRoundedRect(isl_rect, max(1.0, isl_r - 0.6), max(1.0, isl_r - 0.6))
            canvas_path = QPainterPath()
            canvas_path.addRect(QRectF(0.0, 0.0, float(self.width()), float(self.height())))
            p.setClipPath(canvas_path.subtracted(isl_path))

        # Soft drop shadow matching island.py
        p.setPen(Qt.PenStyle.NoPen)
        for dy_s, sal in ((2.0, 36), (4.5, 20), (7.5, 10)):
            p.setBrush(QColor(0, 0, 0, int(sal * shell_alpha)))
            p.drawPath(body_path.translated(0.0, dy_s))

        # Body fill (Normal solid dark <-> Welcome translucent liquid glass)
        body_alpha = int(_lerp(sa, WELCOME_BG_ALPHA, wb) * shell_alpha)
        top_lift = int(14 * wb)
        bot_drop = int(6 * wb)
        grad = QLinearGradient(0.0, pill_rect.top(), 0.0, pill_rect.bottom())
        grad.setColorAt(0.0, QColor(min(255, base_r + top_lift), min(255, base_g + top_lift), min(255, base_b + top_lift), max(0, body_alpha - int(22 * wb))))
        grad.setColorAt(0.55, QColor(base_r, base_g, base_b, body_alpha))
        grad.setColorAt(1.0, QColor(max(0, base_r - bot_drop), max(0, base_g - bot_drop), max(0, base_b - bot_drop), min(255, body_alpha + int(18 * wb))))
        p.fillPath(body_path, grad)

        # Clipped interior (liquid glass caustics + meniscus sheen + content)
        p.save()
        p.setClipPath(body_path, Qt.ClipOperation.IntersectClip)

        if wb > 0.02:
            drift = math.sin(elapsed * 0.55)
            c1 = QPointF(pill_rect.center().x() + drift * pill_rect.width() * 0.28, pill_rect.top() + pill_rect.height() * 0.28)
            g1 = QRadialGradient(c1, pill_rect.width() * 0.55)
            g1.setColorAt(0.0, QColor(ar, ag, ab, int(28 * wb * shell_alpha)))
            g1.setColorAt(1.0, QColor(ar, ag, ab, 0))
            p.fillRect(QRectF(0.0, pill_rect.top(), pill_rect.right(), pill_rect.height()), QBrush(g1))

            spec_h = pill_rect.height() * 0.46
            spec_peak = int((76 if has_bridge else 54) * wb * shell_alpha)
            spec = QLinearGradient(0.0, pill_rect.top(), 0.0, pill_rect.top() + spec_h)
            spec.setColorAt(0.0, QColor(255, 255, 255, spec_peak))
            spec.setColorAt(0.45, QColor(255, 255, 255, int(16 * wb * shell_alpha)))
            spec.setColorAt(1.0, QColor(255, 255, 255, 0))
            p.fillRect(QRectF(0.0, pill_rect.top(), pill_rect.right(), spec_h), spec)
        elif has_bridge:
            spec = QLinearGradient(0.0, pill_rect.top(), 0.0, pill_rect.top() + pill_rect.height() * 0.38)
            spec.setColorAt(0.0, QColor(255, 255, 255, int(30 * shell_alpha)))
            spec.setColorAt(1.0, QColor(255, 255, 255, 0))
            p.fillRect(QRectF(0.0, pill_rect.top(), pill_rect.right(), pill_rect.height() * 0.38), spec)

        if text_alpha > 0.02:
            self._paint_content(p, pill_rect, cy, accent, text_alpha)
        p.restore()

        # Rim highlight
        p.setBrush(Qt.BrushStyle.NoBrush)
        if wb < 0.98:
            normal_k = (1.0 - wb) * shell_alpha
            if self._mode == "done":
                pulse = 0.5 + 0.5 * math.sin(self._pulse_phase * 2.0)
                rim_c = QColor(accent.red(), accent.green(), accent.blue(), int((150 + 95 * pulse) * normal_k))
            elif self._mode == "timer" and (self._paused or self._remaining_s <= 30.0):
                rim_c = QColor(accent.red(), accent.green(), accent.blue(), int(135 * normal_k))
            else:
                rim_c = QColor(br, bg, bb, int(ba * normal_k))
            p.setPen(QPen(rim_c, 1.0))
            p.drawPath(body_path)

        if wb > 0.02:
            glass_k = wb * shell_alpha
            rim_grad = QLinearGradient(pill_rect.topLeft(), pill_rect.bottomRight())
            rim_grad.setColorAt(0.0, QColor(255, 255, 255, int(min(255, WELCOME_BORDER_ALPHA + 45) * glass_k)))
            rim_grad.setColorAt(0.48, QColor(255, 255, 255, int(28 * glass_k)))
            rim_grad.setColorAt(1.0, QColor(255, 255, 255, int(max(0, WELCOME_BORDER_ALPHA - 20) * glass_k)))
            p.setPen(QPen(QBrush(rim_grad), 1.15))
            p.drawPath(body_path)

            glint_ang = (elapsed * 22.0) % 360.0
            glint = QConicalGradient(pill_rect.center(), glint_ang)
            glint.setColorAt(0.0, QColor(255, 255, 255, int(62 * glass_k)))
            glint.setColorAt(0.14, QColor(accent.red(), accent.green(), accent.blue(), int(46 * glass_k)))
            glint.setColorAt(0.30, QColor(255, 255, 255, 0))
            glint.setColorAt(0.88, QColor(255, 255, 255, 0))
            glint.setColorAt(1.0, QColor(255, 255, 255, int(62 * glass_k)))
            p.setPen(QPen(QBrush(glint), 1.2))
            p.drawPath(body_path)
        p.restore()

        # Evaporating liquid snap micro-droplet right where the tether broke!
        if self._drop_age < prof["drop_dur"]:
            du = self._drop_age / prof["drop_dur"]
            dr = prof["drop_r"] * (1.0 - du) ** 1.35
            if dr > 0.4:
                da = int((1.0 - du) * _lerp(220, 175, wb))
                p.setPen(QPen(QColor(255, 255, 255, int(da * 0.7)), 0.9))
                p.setBrush(QColor(base_r, base_g, base_b, da))
                p.drawEllipse(QPointF(self._drop_x, cy), dr * 1.15, dr * 0.92)

    def _paint_content(self, p: QPainter, pill_rect: QRectF, cy: float, accent: QColor, text_alpha: float) -> None:
        h = pill_rect.height()

        if self._mode == "status":
            p.setPen(Qt.PenStyle.NoPen)
            c = QColor(accent)
            c.setAlphaF(text_alpha)
            p.setBrush(c)
            p.drawEllipse(QPointF(pill_rect.left() + 17.0, cy), 3.8, 3.8)
            p.setFont(crisp_font(UI_FONT, 12, QFont.Weight.Medium))
            p.setPen(QColor(242, 246, 250, int(255 * text_alpha)))
            p.drawText(
                QRectF(pill_rect.left() + 28.0, pill_rect.top(), pill_rect.width() - 38.0, h),
                int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
                self._status_text,
            )
            return

        if self._mode == "action":
            ic_cx = pill_rect.left() + 20.0
            slide_h = min(18.0, h * 0.46)
            sweep = _ease_out_cubic(self._action_sweep_t) if self._action_sweep_t < 1.0 else 1.0
            right_pad = 16.0 + 28.0 * self._hover_t
            text_w = max(20.0, pill_rect.width() - 34.0 - right_pad)
            p.setFont(crisp_font(UI_FONT, 12, QFont.Weight.DemiBold))

            if sweep < 1.0 and self._action_prev_label:
                old_a = text_alpha * (1.0 - sweep)
                old_dy = -sweep * slide_h
                self._draw_action_icon(p, self._action_prev_icon, ic_cx, cy + old_dy, accent, old_a)
                p.setPen(QColor(246, 249, 252, int(255 * old_a)))
                p.drawText(
                    QRectF(pill_rect.left() + 34.0, pill_rect.top() + old_dy, text_w, h),
                    int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
                    self._action_prev_label,
                )

            new_a = text_alpha * sweep
            new_dy = (1.0 - sweep) * slide_h
            self._draw_action_icon(p, self._action_icon, ic_cx, cy + new_dy, accent, new_a)
            p.setPen(QColor(246, 249, 252, int(255 * new_a)))
            p.drawText(
                QRectF(pill_rect.left() + 34.0, pill_rect.top() + new_dy, text_w, h),
                int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
                self._action_label,
            )

            if self._hover_t > 0.08:
                ba = int(255 * self._hover_t * text_alpha)
                btn_d = min(21.0, h - 12.0)
                btn_y = cy - btn_d * 0.5
                close_x = pill_rect.right() - btn_d - 7.0
                self._btn_action_close_rect = QRectF(close_x, btn_y, btn_d, btn_d)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(255, 255, 255, int(28 * self._hover_t)))
                p.drawEllipse(self._btn_action_close_rect)
                p.setPen(QPen(QColor(235, 240, 245, ba), 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                m = btn_d * 0.33
                p.drawLine(QPointF(close_x + m, btn_y + m), QPointF(close_x + btn_d - m, btn_y + btn_d - m))
                p.drawLine(QPointF(close_x + btn_d - m, btn_y + m), QPointF(close_x + m, btn_y + btn_d - m))
            return

        ring_r = min(11.5, max(8.2, h * 0.24))
        ring_cx = pill_rect.left() + ring_r + 10.5
        ring_rect = QRectF(ring_cx - ring_r, cy - ring_r, ring_r * 2.0, ring_r * 2.0)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(accent.red(), accent.green(), accent.blue(), int(62 * text_alpha)), 2.3))
        p.drawEllipse(ring_rect)

        frac = 1.0 if self._mode == "done" else (self._remaining_s / max(1.0, self._total_s))
        span = int(round(360.0 * 16.0 * max(0.0, min(1.0, frac))))
        p.setPen(
            QPen(
                QColor(accent.red(), accent.green(), accent.blue(), int(245 * text_alpha)),
                2.3,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
            )
        )
        p.drawArc(ring_rect, 90 * 16, -span)

        p.setPen(Qt.PenStyle.NoPen)
        dot_c = QColor(accent)
        dot_c.setAlphaF(text_alpha)
        p.setBrush(dot_c)
        if self._mode == "timer" and self._paused:
            p.drawRoundedRect(QRectF(ring_cx - 3.2, cy - 3.6, 2.1, 7.2), 1.0, 1.0)
            p.drawRoundedRect(QRectF(ring_cx + 1.1, cy - 3.6, 2.1, 7.2), 1.0, 1.0)
        else:
            dr = 3.0 if self._mode == "timer" else 3.8
            p.drawEllipse(QPointF(ring_cx, cy), dr, dr)

        tx = ring_cx + ring_r + 8.5
        t_txt = fmt_remaining(self._remaining_s)
        sub_txt = "DONE" if self._mode == "done" else ("PAUSED" if self._paused else self._label)
        p.setFont(crisp_font(CODE_FONT, 13 if h >= 40 else 12, QFont.Weight.DemiBold))
        p.setPen(QColor(242, 248, 255, int(255 * text_alpha)))
        if h >= 43:
            p.drawText(
                QRectF(tx, pill_rect.top() + (h - 32.0) * 0.5, 84.0, 18.0),
                int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
                t_txt,
            )
            p.setFont(crisp_font(UI_FONT, 9, QFont.Weight.DemiBold))
            p.setPen(QColor(accent.red(), accent.green(), accent.blue(), int(218 * text_alpha)))
            p.drawText(
                QRectF(tx, pill_rect.top() + (h - 32.0) * 0.5 + 17.0, 84.0, 13.0),
                int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
                sub_txt,
            )
        else:
            p.drawText(
                QRectF(tx, pill_rect.top(), 84.0, h),
                int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
                t_txt,
            )

        if self._hover_t > 0.08:
            ba = int(255 * self._hover_t * text_alpha)
            btn_d = min(23.0, h - 10.0)
            btn_y = cy - btn_d * 0.5
            close_x = pill_rect.right() - btn_d - 6.0
            pause_x = close_x - btn_d - 5.0
            self._btn_pause_rect = QRectF(pause_x, btn_y, btn_d, btn_d)
            self._btn_close_rect = QRectF(close_x, btn_y, btn_d, btn_d)

            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(255, 255, 255, int(30 * self._hover_t)))
            p.drawEllipse(self._btn_pause_rect)
            p.setBrush(QColor(255, 255, 255, ba))
            if self._paused:
                tri = QPainterPath()
                tri.moveTo(pause_x + btn_d * 0.38, btn_y + btn_d * 0.28)
                tri.lineTo(pause_x + btn_d * 0.72, btn_y + btn_d * 0.50)
                tri.lineTo(pause_x + btn_d * 0.38, btn_y + btn_d * 0.72)
                tri.closeSubpath()
                p.drawPath(tri)
            else:
                p.drawRoundedRect(QRectF(pause_x + btn_d * 0.32, btn_y + btn_d * 0.28, 2.4, btn_d * 0.44), 1.0, 1.0)
                p.drawRoundedRect(QRectF(pause_x + btn_d * 0.56, btn_y + btn_d * 0.28, 2.4, btn_d * 0.44), 1.0, 1.0)

            p.setBrush(QColor(255, 97, 97, int(52 * self._hover_t)))
            p.drawEllipse(self._btn_close_rect)
            p.setPen(QPen(QColor(255, 165, 165, ba), 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            m = btn_d * 0.32
            p.drawLine(QPointF(close_x + m, btn_y + m), QPointF(close_x + btn_d - m, btn_y + btn_d - m))
            p.drawLine(QPointF(close_x + btn_d - m, btn_y + m), QPointF(close_x + m, btn_y + btn_d - m))


    @staticmethod
    def _draw_action_icon(p: QPainter, icon: str, ic_cx: float, cy: float, accent: QColor, alpha: float) -> None:
        if alpha <= 0.01:
            return
        pen_c = QColor(accent.red(), accent.green(), accent.blue(), int(245 * alpha))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(pen_c, 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        if icon == "fullscreen":
            # Crisp 4-corner viewfinder brackets
            r = 5.2
            arm = 3.0
            for sx in (-1.0, 1.0):
                for sy in (-1.0, 1.0):
                    cx_e, cy_e = ic_cx + sx * r, cy + sy * r
                    p.drawLine(QPointF(cx_e, cy_e), QPointF(cx_e - sx * arm, cy_e))
                    p.drawLine(QPointF(cx_e, cy_e), QPointF(cx_e, cy_e - sy * arm))
            return
        # Default "save": downward arrow into tray
        p.drawLine(QPointF(ic_cx, cy - 5.5), QPointF(ic_cx, cy + 2.0))
        p.drawLine(QPointF(ic_cx - 3.2, cy - 1.2), QPointF(ic_cx, cy + 2.2))
        p.drawLine(QPointF(ic_cx + 3.2, cy - 1.2), QPointF(ic_cx, cy + 2.2))
        p.drawLine(QPointF(ic_cx - 5.0, cy + 3.0), QPointF(ic_cx - 5.0, cy + 5.5))
        p.drawLine(QPointF(ic_cx - 5.0, cy + 5.5), QPointF(ic_cx + 5.0, cy + 5.5))
        p.drawLine(QPointF(ic_cx + 5.0, cy + 5.5), QPointF(ic_cx + 5.0, cy + 3.0))


if __name__ == "__main__":
    # Quick standalone preview of Welcome & Normal mitosis splits (no Q boot needed)
    import sys
    from PySide6.QtWidgets import QApplication
    from island import StatusIsland

    app = QApplication(sys.argv)
    if theme is not None:
        theme.apply(app)
    isl = StatusIsland()
    isl.enable_welcome(True)
    isl.enter_welcome()
    pill = SplitPill(island=isl)

    steps = (
        (900, lambda: pill.start_timer(90, "TEST")),       # Welcome mode bouncy glass split
        (3600, pill.dismiss),                              # Welcome mode reverse merge
        (4600, lambda: isl.on_active_changed(True)),       # Switch to Normal mode (34px)
        (5400, lambda: pill.start_timer(90, "STUDY")),     # Normal mode snappy bouncy split
        (8200, lambda: isl.on_active_changed(False)),      # Live morph back to Welcome glass
        (10400, pill.dismiss),
        (11400, app.quit),
    )
    timers = []
    for ms, fn in steps:
        t = QTimer(app)
        t.setSingleShot(True)
        t.setTimerType(Qt.TimerType.PreciseTimer)
        t.timeout.connect(fn)
        t.start(ms)
        timers.append(t)
    sys.exit(app.exec())