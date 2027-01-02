"""island.py - Q's Dynamic-Island-style status pill, top-center of the screen.

How it works (v2):
* ONE fixed, oversized, transparent, frameless, always-on-top window (WIN_W x WIN_H). The OS window never resizes;
  the pill is hand-painted inside it, so there is no DWM lag or edge jitter while it morphs.
* The pill's width, header height, total height and corner radius are damped springs (F = -k(x - target) - c v)
  stepped from a 60 Hz timer. They overshoot and settle like Apple's island, and a state change mid-motion just
  moves the target, so reversals are seamless. Hotkey summon kicks the springs for a small instant pulse.
* States: idle (Ready), listening, thinking, speaking, notice, paused. Their content crossfades and is clipped to
  the pill's rounded path. The bars show REAL levels (mic while listening, TTS while speaking), scrolled over time.
* The EXPANDED CARD (v2): when Q starts a reply or a tool runs, the pill grows downward into a card under its header
  row: my words (dimmed), Q's reply streaming in sentence by sentence (older sentences dim, the newest fades in,
  long replies scroll to the newest line), and a chip per tool ("open_app · Opened brave."). It folds back into the
  pill CARD_LINGER_MS after Q finishes, or at once when I start talking again. It is read-only.
* The Pause / Resume button lives INSIDE the pill. It emits listening_changed(bool) and `listening` is the hard gate
  for the future eyes code (no screen reading, no clicks while it is False).
* Click-through: the transparent margins and the pill body pass clicks to the windows underneath. Only the button
  takes clicks: the tick polls the cursor and toggles the WS_EX_TRANSPARENT style (no setMask, so edges stay smooth).
  The window never takes keyboard focus.

Slots main.py connects: show_listening, show_thinking, on_speaking_changed, on_active_changed, hide_island
(= back to the resting pill), show_notice, set_level, and for the card: begin_exchange(my text),
append_reply(one sentence), on_tool_started(name), on_tool_finished(name, result).

Run  python island.py  to watch it cycle through the states and a fake exchange without starting Q.
"""

import gc
import html
import json
import math
import re
import sys
import time
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (QBrush, QColor, QConicalGradient, QCursor, QFont, QFontMetrics, QGuiApplication, QImage,
                           QLinearGradient, QPainter, QPainterPath, QPen, QRadialGradient, QTextDocument, QTextOption)
from PySide6.QtWidgets import QWidget

import theme

try:                                       # my OpenAI spend (and balance), shown in the hover panel
    import openai_costs
except Exception as _exc:                  # no httpx / module: the row just says unavailable
    print(f"[island] OpenAI costs unavailable: {_exc}")
    openai_costs = None

try:                                       # where Q keeps this month's ElevenLabs credits, and the cap
    from tts_eleven import MONTHLY_CREDIT_CAP, USAGE_FILE
except Exception:                          # island.py run alone (no httpx / .env): same defaults
    MONTHLY_CREDIT_CAP = 10_000
    USAGE_FILE = Path(__file__).parent / "data" / "voice_usage.json"

# ---- Tunables: play with these ------------------------------------------
FPS = 60
WIN_W, WIN_H = 720, 222       # the fixed transparent canvas (extra width holds 4 buttons + confirm blobs)
TOP_MARGIN_PX = 10            # gap between the top of the screen and the pill
STIFFNESS = 260.0             # spring k: higher = snappier
DAMPING = 19.0                # spring c: lower = more overshoot (about 0.6 of critical now)
PULSE_W, PULSE_H = 110.0, 70.0    # velocity kick on summon (about a 3-4 px pop)
H_REST, H_ACTIVE = 34.0, 40.0     # pill (header) heights
BTN_D = 26.0                  # diameter of the Pause / Resume button
BTN_ZONE = 44.0               # room reserved for the button at the right end of the pill
MAX_NOTICE_TEXT_W = 320       # longest notice text before it is elided
NOTICE_MS = 3500
BAR_COUNT, BAR_W, BAR_GAP = 7, 3.0, 3.0
HIST_STEP_S = 0.045           # how often the bars scroll by one sample
COLLAPSED = (44.0, 20.0)      # the pill's size while it is hidden (it grows out of this)

CARD_W = 450.0                # width of the expanded card
CARD_RADIUS = 24.0            # corner radius while the card is open
CARD_PAD = 16.0               # side padding inside the card
MAX_BODY_H = 124.0            # tallest the part below the header may get (WIN_H must leave room for glow + shadow)
CARD_LINGER_MS = 3000         # how long the card stays after Q is done
NEWEST_FADE_S = 0.5           # fade-in time of the newest sentence (eased); the one before it dims over the same time
USER_H = 16.0                 # height of my (dimmed) line
CHIP_H = 20.0                 # height of a tool chip
MAX_CHIPS = 3
QUIET_TOOLS = ("read_window",)      # plumbing: no chip unless it fails (the chip only matters when a tool delivers something)
CHIP_NAMES = {"click_element": "Click", "context_action": "Context menu", "read_window": "Read window", "open_app": "Open app",
              "open_url": "Open site", "look_screen": "Look", "web_search": "Search", "new_tab_search": "Search tab",
              "type_text": "Type", "scroll_window": "Scroll"}      # friendlier names on the chips
BTN2_ZONE = 34.0               # extra room in the resting pill for the circle-to-search button (left of Pause)
BTN3_ZONE = 34.0              # extra room in the resting pill for the dictation button (left of Circle)
LEFT_SNIP_ZONE = 38.0         # merged left Q-Snip slot (always visible in Normal mode)
SNIP_LEAVE_S = 0.28           # grace period before merged left Q-Snip slot closes after cursor leaves
SNIP_DBLCLICK_MS = 220        # single-click vs double-click disambiguation on the Q-Snip slot
HINT_BODY_H = 40.0            # height of the card body while it only shows the circle hint
HINT_MS = 2500                # the hint folds away after this long if I have not started drawing
CIRCLE_HINT = "Circle what you want to ask about   \u00b7   Esc to cancel"
HITCH_LOG = True              # print a [hitch] line when an island frame comes late (finds what stalls the GUI thread)
HITCH_MS = 34.0               # a gap between frames longer than this is a hitch (60 fps = 16.7 ms)
CARD_LOG = True               # print one [card] line per sentence: when its text was shown vs when its audio was heard
SPEECH_CPS = 19.0             # Q's speaking pace in characters per second: a sentence taller than the card scrolls through at this pace (it adapts)
SCROLL_STIFFNESS = 180.0      # lyrics-style line-hop spring k (lower = gentler glide)
SCROLL_DAMPING = 26.8         # critically damped (2*sqrt(k)) so each line hop eases out cleanly with no bounce
HOVER_DWELL_S = 0.75          # the cursor must rest on the island this long before the hover panel opens
HOVER_LEAVE_S = 0.25          # ...and be away this long before it closes
PANEL_W = 430.0               # width of the hover panel (the middle size)
PANEL_BODY_H = 146.0          # height of the part below the header (WIN_H must leave room for the ring and shadow)
BUTTON_GROW = 2.0             # how much the three buttons grow (px of radius) while the panel is open
CONFIRM_BLOB_D = 38.0         # diameter of the two detached approve / deny circles beside the island
CONFIRM_GAP_PILL = 10.0       # clean gap between the island's right edge and the green tick blob
CONFIRM_GAP_BETWEEN = 8.0     # gap between the green tick and red cross blobs
HANDS_HOLD_S = 1.0           # hold the empty pill body this long to toggle Eyes & Hands mode
HOLD_JITTER_PX = 2.0          # subtle Y-axis vibration amplitude during the hold
HOLD_PARTICLES = 18           # glowing specks pulled into the island (reversed on toggle-off)
HOLD_BURST_S = 0.45           # how long the inward / outward particle burst plays
AURA_IN_S, AURA_OUT_S = 0.45, 3.2   # the aurora ring around the island fades in, then out: under 5 s in total
AURA_STRENGTH = 0.8           # 0..1: how bright the ring gets (not too flashy)
WELCOME_W, WELCOME_H = 300.0, 40.0   # resting pill size in welcome mode (no buttons, centered greeting)
WELCOME_FONT_PT = 11.5        # dedicated larger greeting font size (matches the taller pill)
WELCOME_BG_ALPHA = 148        # translucent liquid-glass fill alpha (uses default theme surface RGB)
WELCOME_BORDER_ALPHA = 115    # catchlight peak alpha on the beveled glass rim
WELCOME_PARTICLES = 44        # lightweight pool (40-80) for the cursor-repulsion scatter
REPEL_RADIUS = 38.0           # default StatusIsland.repel_radius (px)
RETURN_SPEED = 9.0            # default StatusIsland.return_speed (lerp rate/s)
# --------------------------------------------------------------------------

def _welcome_greeting(now: datetime | None = None) -> str:
    """00:00-11:59 Good Morning, 12:00-17:59 Good Afternoon, 18:00-23:59 Good Evening."""
    hour = (now or datetime.now()).hour
    if hour < 12:
        return "Good Morning."
    if hour < 18:
        return "Good Afternoon."
    return "Good Evening."

LABELS = {"idle": "Ready", "listening": "Listening", "thinking": "Thinking", "speaking": "Speaking",
          "paused": "Paused", "confirm": "Your call", "circle": "Circle", "dictate": "Dictating", "notice": ""}
# space from the pill's left edge to the label, per state (bars / spinner / dot sit in it)
LEAD = {"idle": 30.0, "paused": 30.0, "listening": 67.0, "speaking": 67.0, "thinking": 44.0, "confirm": 30.0, "circle": 30.0, "dictate": 67.0, "notice": 18.0}
ANIMATED = ("listening", "thinking", "speaking", "dictate")

STATE_COLOR = {
    "idle": theme.color("text_muted"),
    "listening": theme.state_color("listening"),
    "thinking": theme.state_color("thinking"),
    "speaking": theme.state_color("speaking"),
    "paused": theme.color("warning"),
    "confirm": theme.color("warning"),
    "circle": theme.color("accent"),
    "notice": theme.state_color("notice"),
    "dictate": theme.color("accent"),
}

# how a declined / unanswered confirmation reads on its chip
CONFIRM_WORDS = {"denied": "declined", "unclear": "no clear yes", "no_answer": "no answer",
                 "cancelled": "cancelled", "busy": "busy"}

GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x00000020
_user32 = None
if sys.platform == "win32":
    try:
        import ctypes
        from ctypes import wintypes
        _user32 = ctypes.windll.user32
        _user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        _user32.GetWindowLongW.restype = ctypes.c_long
        _user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
        _user32.SetWindowLongW.restype = ctypes.c_long
    except Exception as exc:     # the island still works; the whole window just stays click-through
        print(f"[island] click-through toggle unavailable: {exc}")
        _user32 = None


class Spring:
    """A damped harmonic oscillator: F = -k(x - target) - c*v, integrated in small fixed sub-steps."""

    def __init__(self, value: float, k: float = STIFFNESS, c: float = DAMPING) -> None:
        self.x = value
        self.v = 0.0
        self.target = value
        self.k = k
        self.c = c

    def at_rest(self) -> bool:
        return abs(self.x - self.target) < 0.05 and abs(self.v) < 0.5

    def step(self, dt: float) -> bool:
        """Advance by dt seconds. Returns True while it is still moving."""
        if self.at_rest():
            self.x, self.v = self.target, 0.0
            return False
        n = int(dt * 240) + 1
        h = dt / n
        for _ in range(n):
            self.v += (-self.k * (self.x - self.target) - self.c * self.v) * h
            self.x += self.v * h
        return True


def _approach(cur: float, target: float, rate_dt: float) -> float:
    new = cur + (target - cur) * min(1.0, rate_dt)
    return target if abs(target - new) < 0.003 else new


# Python garbage-collector pauses, remembered so a [hitch] line can say whether one caused it.
_GC = {"start": 0.0, "t": 0.0, "ms": 0.0, "gen": -1}


def _gc_callback(phase: str, info: dict) -> None:
    if phase == "start":
        _GC["start"] = time.perf_counter()
    else:
        ms = (time.perf_counter() - _GC["start"]) * 1000
        if ms > 3.0:
            _GC.update(t=time.perf_counter(), ms=ms, gen=info.get("generation", -1))


if HITCH_LOG:
    gc.callbacks.append(_gc_callback)


def _short(text: str, n: int = 34) -> str:
    """First line of a tool result, cut to fit a chip."""
    line = (text.strip().splitlines() or [""])[0].strip()
    return line if len(line) <= n else line[: n - 1] + "…"


def _gist(text: str, n: int = 60) -> str:
    """A tool result for a chip: the first sentence only ("Cancelled: I said no. Nothing was done..." -> "Cancelled: I said no.")."""
    line = _short(text, 400)
    m = re.search(r"[.!?](?=\s|$)", line)
    if m and m.end() < len(line):
        line = line[:m.end()]
    return line if len(line) <= n else line[: n - 1] + "…"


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
    """Modern minimal Q-Snip viewfinder glyph (4 rounded corner brackets + inner aperture / check morph).
    Reused by both StatusIsland's merged left slot and BasketPill's Welcome-mode mitosis pill."""
    if alpha <= 0.01:
        return
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setBrush(Qt.BrushStyle.NoBrush)

    check_vis = 0.0
    if 0.0 < check_prog < 1.0:
        if check_prog < 0.18:
            check_vis = check_prog / 0.18
        elif check_prog > 0.78:
            check_vis = max(0.0, (1.0 - check_prog) / 0.22)
        else:
            check_vis = 1.0

    # 1. Outer 4-corner rounded viewfinder brackets (expand subtly on hover like a smart reticle)
    spread = 6.4 + 1.3 * hover + 0.9 * check_vis
    arm = 3.6 + 0.4 * hover
    corner_r = 2.0
    if check_vis > 0.05:
        br_col = QColor(
            int(icon_rgb[0] + (accent_rgb[0] - icon_rgb[0]) * check_vis),
            int(icon_rgb[1] + (accent_rgb[1] - icon_rgb[1]) * check_vis),
            int(icon_rgb[2] + (accent_rgb[2] - icon_rgb[2]) * check_vis),
            int(248 * alpha),
        )
    else:
        br_col = QColor(icon_rgb[0], icon_rgb[1], icon_rgb[2], int((212 + 43 * max(hover, 1.0 if active else 0.0)) * alpha))
    p.setPen(QPen(br_col, 1.75, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    for sx in (-1.0, 1.0):
        for sy in (-1.0, 1.0):
            ex, ey = cx + sx * spread, cy + sy * spread
            bp = QPainterPath()
            bp.moveTo(ex - sx * arm, ey)
            bp.lineTo(ex - sx * corner_r, ey)
            bp.quadTo(ex, ey, ex, ey - sy * corner_r)
            bp.lineTo(ex, ey - sy * arm)
            p.drawPath(bp)

    # 2. Inner shutter aperture (fades out cleanly during checkmark confirmation)
    ap_a = alpha * (1.0 - check_vis)
    if ap_a > 0.02:
        p.setPen(Qt.PenStyle.NoPen)
        inner_r = 2.55 + 0.45 * hover
        if active or hover > 0.08:
            glow_a = int((55 * hover + (42 if active else 0)) * ap_a)
            p.setBrush(QColor(accent_rgb[0], accent_rgb[1], accent_rgb[2], min(140, glow_a)))
            p.drawEllipse(QPointF(cx, cy), inner_r + 2.4, inner_r + 2.4)
        fill_col = QColor(
            accent_rgb[0] if active else icon_rgb[0],
            accent_rgb[1] if active else icon_rgb[1],
            accent_rgb[2] if active else icon_rgb[2],
            int((192 + 63 * hover) * ap_a),
        )
        p.setBrush(fill_col)
        p.drawRoundedRect(QRectF(cx - inner_r, cy - inner_r, inner_r * 2.0, inner_r * 2.0), 1.3, 1.3)

    # 3. Animated emerald checkmark stroke reveal on snip landing / copy confirmation
    if check_vis > 0.02:
        draw_u = min(1.0, check_prog / 0.30)
        p1 = QPointF(cx - 4.2, cy + 0.2)
        p2 = QPointF(cx - 1.1, cy + 3.2)
        p3 = QPointF(cx + 4.6, cy - 3.0)
        cp = QPainterPath(p1)
        if draw_u <= 0.45:
            t = draw_u / 0.45
            cp.lineTo(QPointF(p1.x() + (p2.x() - p1.x()) * t, p1.y() + (p2.y() - p1.y()) * t))
        else:
            cp.lineTo(p2)
            t = (draw_u - 0.45) / 0.55
            cp.lineTo(QPointF(p2.x() + (p3.x() - p2.x()) * t, p2.y() + (p3.y() - p2.y()) * t))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(accent_rgb[0], accent_rgb[1], accent_rgb[2], int(255 * alpha * check_vis)),
                      2.05, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.drawPath(cp)

    p.restore()


class StatusIsland(QWidget):
    repel_radius = REPEL_RADIUS          # cutout radius (px) while hovering in welcome_mode
    return_speed = RETURN_SPEED          # smooth lerp rate (per second) back to home when cursor leaves
    listening_changed = Signal(bool)     # the button: False = paused, True = listening again
    circle_requested = Signal()          # the circle-to-search button was clicked
    snip_requested = Signal()            # the merged left Q-Snip slot was clicked (works even while paused)
    snip_folder_requested = Signal()     # double/right click on the merged left Q-Snip slot
    snip_hover_changed = Signal(bool)    # True when merged left Q-Snip slot opens/stays active
    dictation_changed = Signal(bool)     # the dictation button: True = my speech is typed into the focused text box
    confirm_clicked = Signal(bool)       # detached confirm blobs: True = green tick (yes), False = red cross (no)
    hands_mode_changed = Signal(bool)    # hold island 0.75 s: True = entered Eyes & Hands, False = back to normal

    def __init__(self) -> None:
        super().__init__()

        self.listening = True            # the hard gate: False = Q must not hear, read the screen or click
        self.dictating = False           # True = dictation mode (Q is paused, but the mic stays on and my words are typed)
        self.hands_mode = False          # True = Eyes & Hands mode (hold island 0.75 s): auto-click, silent card replies
        self._paused_before_dictate = False   # if I was paused before dictation, returning from dictation stays paused
        self._hands_a = 0.0              # subtle breathing rim opacity when Eyes & Hands is active (eased)
        self._hands_paint_t = 0.0        # throttle idle rim breathing to ~20 Hz instead of 60 Hz full repaints
        self._welcome_paint_t = 0.0      # throttle idle liquid-glass drift to ~20 Hz
        self._hold_active = False        # True while pressing & holding the empty pill body
        self._hold_t0 = 0.0
        self._hold_prog = 0.0            # 0..1 progress through HANDS_HOLD_S
        self._hold_fired = False
        self._hold_dy = 0.0              # live Y-axis vibration offset (px)
        self._burst_t0 = None            # particle burst after a toggle fires
        self._burst_dir = 1              # 1 = inward (ON), -1 = outward (OFF)
        self.play_sound = lambda name: None   # set by main.py to SfxPlayer.play: the island plays its own button / hover sounds
        self.dictate_idle_label = ""      # set by main.py in hold-to-talk mode: what the header says while I am NOT holding the key
        self._dict_held = False          # True while I hold the hold-to-talk key (the header says "Dictating")
        self.state = "idle"
        self._active = False             # True while Q is summoned
        self.welcome_mode = False        # True at login / when dismissed: liquid-glass pill, cutout + scatter on hover
        self._welcome_enabled = False    # main.py turns this on so dismiss returns to welcome_mode instead of hiding
        self._welcome_a = 0.0            # 0..1 crossfade opacity of welcome mode content
        self._welcome_a_t = 0.0
        self._mitosis_pull = 0.0          # 0..1 right-edge surface-tension bulge driven by SplitPill
        self._left_mitosis_pull = 0.0     # 0..1 left-edge surface-tension bulge driven by BasketPill / landing recoil
        self._left_pull_s = Spring(0.0, k=260.0, c=13.5)   # spring recoil when a snip lands in Normal mode
        self._left_recoil_active = False
        self._snip_count = 0
        self._snip_slot_s = Spring(0.0, k=300.0, c=17.5)   # merged left Q-Snip slot open/close spring (0..1)
        self._snip_hover_open = False
        self._snip_ext_active = False
        self._snip_leave_since = None
        self._snip_hover = 0.0
        self._snip_hover_t = 0.0
        self._snip_pressed = False
        self._snip_check_t0 = None
        self._snip_badge_pop_s = Spring(1.0, k=360.0, c=13.5)
        self._snip_click_timer = QTimer(self)
        self._snip_click_timer.setSingleShot(True)
        self._snip_click_timer.timeout.connect(self.snip_requested.emit)
        self._welcome_label = _welcome_greeting()
        # Sweep-up device/status banner state (works seamlessly in Welcome & active modes)
        self._banner_text = ""
        self._banner_accent = QColor("#5EC8F5")
        self._banner_t0 = 0.0
        self._banner_hold_s = 5.0
        self._banner_in_s = 0.36
        self._banner_out_s = 0.48
        self._banner_active = False
        self._cutout_r = 0.0             # current smoothed cutout radius (px)
        self._cutout_pos = QPointF(WIN_W / 2.0, TOP_MARGIN_PX + WELCOME_H / 2.0)
        self._cutout_vel = QPointF(0.0, 0.0)   # smoothed cursor velocity for liquid stretch
        self._cutout_angle = 0.0               # swipe direction (degrees)
        self._w_particles: list[list] = []   # [hx, hy, x, y, size, is_accent]
        self._w_seed_size = (0.0, 0.0)
        self._welcome_buf: QImage | None = None
        self._welcome_buf_key = (0, 0, 1.0)
        self._welcome_path: QPainterPath | None = None
        self._welcome_path_key = (0.0, 0.0, 0.0, 0.0)
        self._notice_text = ""
        self._glow_state = "listening"
        self.t = 0.0
        self.level = 0.0                 # smoothed loudness
        self.target_level = 0.0
        self._hist = [0.0] * BAR_COUNT   # scrolling real levels (newest last)
        self._bars = [0.0] * BAR_COUNT   # what is drawn: eased toward _hist
        self._hist_acc = 0.0

        self._alpha = 0.0                # window opacity, eased
        self._alpha_t = 0.0
        self._ca = {s: (1.0 if s == "idle" else 0.0) for s in LABELS}   # per-state content opacity
        self._pm = 0.0                   # 0 = pause icon, 1 = play icon (eased)
        self._pm_t = 0.0
        self._hover = 0.0                # button hover (eased)
        self._hover_t = 0.0
        self._pressed = False
        self._pressed2 = False           # the circle-to-search button
        self._hover2 = 0.0               # its hover (eased)
        self._pressed3 = False           # the dictation button
        self._hover3 = 0.0
        self._hover3_t = 0.0
        self._panel_open = False         # the hover panel (the middle size) is open
        self._pa = 0.0                   # how far it shows (eased)
        self._pa_t = 0.0
        self._hover_since = None         # when the cursor started resting on the island
        self._leave_since = None         # when it left (the panel closes after HOVER_LEAVE_S)
        self._hover_hold = False         # True while hovering is keeping a reply card open
        self._aura = 0.0                 # brightness of the aurora ring (0..1)
        self._aura_t0 = None
        self._last_user = ""             # the last exchange, shown in the panel
        self._last_reply = ""
        self._stats = (None, MONTHLY_CREDIT_CAP)    # (credits used this month, cap)
        self._cost_ver = -1              # version of the OpenAI costs the panel last drew (repaint when it changes)
        self.model_text = ""             # set by main.py: the brain's model, shown in the panel
        self._hover2_t = 0.0
        self._circle_open = False        # True while the circle overlay is open
        self._hint_text = ""             # the one-line hint shown in the card while the overlay opens
        self._hint_active = False
        self._hand = False
        self._through = None             # current WS_EX_TRANSPARENT state (None = not applied yet)
        self._dirty = True

        # the expanded card
        self._card_open = False
        self._confirm_open = False       # Q is waiting for my yes / no: the card stays open and the header says "Your call"
        self._confirm_a = 0.0            # opacity / pop of the two detached confirmation blobs (eased)
        self._hover_yes = 0.0
        self._hover_yes_t = 0.0
        self._pressed_yes = False
        self._hover_no = 0.0
        self._hover_no_t = 0.0
        self._pressed_no = False
        self._card_a = 0.0               # opacity of the card body (eased)
        self._user_text = ""             # what I said this exchange
        self._reply: list[dict] = []     # Q's sentences, in the order they are SPOKEN: {text}
        self._exchange_id = 0            # bumped on every new exchange: a late sentence from an old one is dropped
        self._doc_key = None             # what the card text was last built from (rebuild only when it changes)
        self._exchange_t0 = 0.0          # when my turn arrived (the [card] log counts from here)
        self._ticks_seen = 0
        self._note = ("", 0.0)           # the last pipeline event (for the [hitch] lines)
        self._hitch_n = 0
        self._hitch_worst = 0.0
        self._hitch_printed = 0.0
        self._chips: list[dict] = []     # tool chips: {"name", "text", "state": run | ok | fail}
        self._newest_born = 0.0
        self._newest_start = 0           # UTF-16 offset where the newest sentence begins in _doc
        self._newest_len = 0             # UTF-16 length of the newest sentence
        self._lines: list[tuple[int, int, float, float]] = []   # (text_start, text_end, y, h) per wrapped line
        self._newest_dur = 1.0           # how long Q needs to say it (estimated)
        self._cps = SPEECH_CPS           # Q's pace, learned from finished sentences
        self._scroll_s = Spring(0.0, k=SCROLL_STIFFNESS, c=SCROLL_DAMPING)   # lyrics-style line-by-line scroll spring
        self._doc_h = 0.0
        self._linger = QTimer(self)
        self._linger.setSingleShot(True)
        self._linger.timeout.connect(self._close_card)
        self._hint_timer = QTimer(self)
        self._hint_timer.setSingleShot(True)
        self._hint_timer.timeout.connect(self.collapse_hint)

        family = theme.font_family()
        self._font = QFont(family, 10, QFont.Weight.DemiBold)
        self._fm = QFontMetrics(self._font)
        self._font_welcome = QFont("GoogleSans")
        self._font_welcome.setPointSizeF(WELCOME_FONT_PT)
        self._font_welcome.setWeight(QFont.Weight.DemiBold)
        self._font_welcome.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, -0.3)
        self._fm_welcome = QFontMetrics(self._font_welcome)
        self._font_small = QFont(family, 9)
        self._fm_small = QFontMetrics(self._font_small)
        self._font_chip = QFont(family)
        self._font_chip.setPointSizeF(8.5)
        self._fm_chip = QFontMetrics(self._font_chip)
        self._doc = QTextDocument(self)
        self._doc.setDocumentMargin(0)
        self._doc.setDefaultFont(QFont(family, 10))
        self._doc.setTextWidth(CARD_W - 2 * CARD_PAD)

        self.w_s = Spring(COLLAPSED[0])
        self.hd_s = Spring(COLLAPSED[1])      # header height (the pill part)
        self.h_s = Spring(COLLAPSED[1])       # total height (header + card body)
        self.r_s = Spring(COLLAPSED[1] / 2)

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)

        screen = QGuiApplication.primaryScreen().geometry()
        self.setGeometry(screen.x() + (screen.width() - WIN_W) // 2, screen.y(), WIN_W, WIN_H)

        self._t0 = time.perf_counter()
        self._last = self._t0
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self._tick)

    # ---- slots: connect signals to these -----------------------------------
    # The `*_` lets a slot accept (and ignore) extra signal arguments, like the audio array speech_ended carries.
    def show_listening(self, *_) -> None:
        self._show("listening")

    def show_thinking(self, *_) -> None:
        self._show("thinking")

    def on_speaking_changed(self, speaking: bool) -> None:
        if speaking:
            self._show("speaking")
        else:
            self.hide_island()

    def enable_welcome(self, enabled: bool = True) -> None:
        """Turn on persistent welcome_mode (dismiss returns to the liquid-glass greeting pill instead of hiding)."""
        self._welcome_enabled = enabled

    def enter_welcome(self) -> None:
        """Show the liquid-glass greeting pill (no buttons, no hover-expand, no Eyes & Hands hold, 100% click-through)."""
        self.welcome_mode = True
        self._active = False
        self.listening = True
        self.dictating = False
        self.hands_mode = False
        self._paused_before_dictate = False
        self._hands_a = 0.0
        self._pressed = self._pressed2 = self._pressed3 = self._snip_pressed = False
        self._pressed_yes = self._pressed_no = False
        self._snip_hover_open = False
        self._snip_leave_since = None
        self._snip_hover_t = 0.0
        self._snip_slot_s.x = self._snip_slot_s.v = self._snip_slot_s.target = 0.0
        self._left_mitosis_pull = 0.0
        self._left_recoil_active = False
        self._snip_click_timer.stop()
        self._hover_yes_t = self._hover_no_t = 0.0
        self._hold_active = self._hold_fired = False
        self._hold_prog = self._hold_dy = 0.0
        self._burst_t0 = None
        self._panel_open = False
        self._pa_t = 0.0
        self._hover_since = self._leave_since = self._aura_t0 = None
        self._hover_hold = False
        self._card_open = False
        self._confirm_open = False
        self._confirm_a = 0.0
        self._circle_open = False
        self._hint_active = False
        self._hint_timer.stop()
        self._linger.stop()
        self._welcome_label = _welcome_greeting()
        self._alpha_t = 1.0
        self._welcome_a_t = 1.0
        self._cutout_r = 0.0
        self._seed_welcome_particles(WELCOME_W, WELCOME_H)
        self._set_click_through(True)
        if not self.timer.isActive():
            self.w_s.x, self.hd_s.x, self.h_s.x = COLLAPSED[0], COLLAPSED[1], COLLAPSED[1]
            self.r_s.x = COLLAPSED[1] / 2
            self.w_s.v = self.hd_s.v = self.h_s.v = self.r_s.v = 0.0
            self._alpha = 0.0
            self._welcome_a = 1.0
            self._pm = 0.0
            self._card_a = 0.0
            self._start()
        self._apply_targets()
        self._dirty = True

    def _seed_welcome_particles(self, w: float, h: float) -> None:
        """Evenly seed WELCOME_PARTICLES home positions around the pill perimeter and interior (relative to pill center)."""
        self._w_seed_size = (w, h)
        pts = []
        hw, hh = w * 0.5, h * 0.5
        for i in range(WELCOME_PARTICLES):
            ang = 2.0 * math.pi * i / WELCOME_PARTICLES
            ring = 0.62 + 0.34 * ((i * 7) % 5) / 4.0
            hx = math.cos(ang) * hw * ring
            hy = math.sin(ang) * hh * ring
            size = 1.3 + 1.2 * ((i * 11) % 4) / 3.0
            is_accent = (i % 4 == 0)
            pts.append([hx, hy, hx, hy, size, is_accent])
        self._w_particles = pts

    def on_active_changed(self, active: bool) -> None:
        self._active = active
        if active:
            self.welcome_mode = False
            self._welcome_a_t = 0.0
            self._cutout_r = 0.0
            # Every summon starts as "listening" again (silently: the overlay already resets its own dimming).
            self.listening = True
            self.dictating = False
            self.hands_mode = False
            self._paused_before_dictate = False
            self._hands_a = 0.0
            self._left_mitosis_pull = 0.0
            self._left_recoil_active = False
            self._snip_slot_s.target = 1.0
            self._snip_leave_since = None
            self._hold_active = self._hold_fired = False
            self._hold_prog = self._hold_dy = 0.0
            self._burst_t0 = None
            self._pm_t = 0.0
            self._notice_text = ""
            self._alpha_t = 1.0
            self._clear_exchange()
            self._card_open = False
            self._confirm_open = False
            self._confirm_a = 0.0
            self._pressed_yes = self._pressed_no = False
            self._hover_yes_t = self._hover_no_t = 0.0
            self._linger.stop()
            if not self.timer.isActive():            # coming from fully hidden: start collapsed
                self.w_s.x, self.hd_s.x, self.h_s.x = COLLAPSED[0], COLLAPSED[1], COLLAPSED[1]
                self.r_s.x = COLLAPSED[1] / 2
                self.w_s.v = self.hd_s.v = self.h_s.v = self.r_s.v = 0.0
                self._alpha = 0.0
                self._pm = 0.0
                self._card_a = 0.0
                self._start()
            self._goto("idle")
            self.w_s.v += PULSE_W                    # instant confirmation pulse
            self.h_s.v += PULSE_H
            self.hd_s.v += PULSE_H
        else:
            self._pressed = False
            self._pressed3 = False
            self.dictating = False
            self.hands_mode = False
            self._paused_before_dictate = False
            self._hold_active = self._hold_fired = False
            self._hold_prog = self._hold_dy = 0.0
            self._burst_t0 = None
            self._panel_open = False
            self._hover_since = self._leave_since = self._aura_t0 = None
            self._hover_hold = False
            self._card_open = False
            self._confirm_open = False
            self._pressed_yes = self._pressed_no = False
            self._hover_yes_t = self._hover_no_t = 0.0
            self._circle_open = False
            self._hint_active = False
            self._pressed2 = False
            self._hint_timer.stop()
            self._linger.stop()
            self._print_hitch_summary()
            if self._welcome_enabled:
                self.enter_welcome()
            else:
                self._alpha_t = 0.0                  # fade out while collapsing
                self._apply_targets()

    def hide_island(self, *_) -> None:
        """Back to the resting pill (Ready, or Paused if I paused Q)."""
        if self._active:
            self._goto(self._base_state())

    def show_notice(self, text: str) -> None:
        """A short message (like 'Backup voice' or 'Mic unavailable') shown in whichever mode the island is in."""
        if not self._active:
            if self.welcome_mode:
                self.show_device_banner(text, "#FF6161", hold_ms=5000)
            return
        self._notice_text = text
        self._goto("notice")
        QTimer.singleShot(NOTICE_MS, self._end_notice)

    def show_device_banner(self, text: str, accent_hex: str = "#5EC8F5", hold_ms: int = 5000) -> None:
        """Sweep up the greeting to reveal a contrasting plain-English device message for 5s, then sweep back."""
        clean = " ".join(str(text).split())
        if not clean:
            return
        if self._active and not self.welcome_mode:
            self._notice_text = clean
            self._goto("notice")
            QTimer.singleShot(max(2000, int(hold_ms)), self._end_notice)
            return
        self._banner_text = clean
        self._banner_accent = QColor(accent_hex)
        self._banner_hold_s = max(1.5, hold_ms / 1000.0)
        self._banner_t0 = time.perf_counter()
        self._banner_active = True
        self._dirty = True
        if not self.timer.isActive():
            self.timer.start()

    def set_level(self, level: float) -> None:
        self.target_level = max(0.0, min(1.0, level))    # mic while listening, TTS while speaking

    def show_welcome(self, text: str, linger_ms: int = 6000) -> None:
        """Show today's weekday greeting text once in the expanded card (folds away when I talk or after linger_ms)."""
        clean = " ".join(text.split())
        if not self._active or not clean:
            return
        self._clear_exchange()
        self._reply.append({"text": clean})
        self._newest_born = time.perf_counter() - NEWEST_FADE_S   # visible immediately as the greeting plays
        self._newest_dur = max(1.0, len(clean) / self._cps)
        self._open_card()
        self._rebuild_doc()
        self._apply_targets()
        self._linger.start(linger_ms)

    # ---- slots for the expanded card ----------------------------------------------
    def begin_exchange(self, text: str) -> None:
        """My finished turn arrived: start a fresh transcript (the card itself opens when Q answers)."""
        if not self._accepting():
            return
        self._clear_exchange()
        self._exchange_t0 = time.perf_counter()
        self._user_text = " ".join(text.split())
        self._last_user = self._user_text
        self._last_reply = ""
        self._dirty = True

    def append_reply(self, text: str, latency: float = 0.0, queued_at: float = 0.0) -> None:
        """Q starts SAYING a sentence (tts.sentence_started): the whole sentence fades in now, as its audio begins.
        `latency` = seconds until the sound reaches my ears (the sound card's buffer)."""
        if not self._accepting():
            return
        clean = " ".join(re.sub(r"\[[^\]]*\]", "", text).split())
        if not clean:
            return
        exchange = self._exchange_id
        if latency > 0.02:
            QTimer.singleShot(int(min(latency, 0.5) * 1000),
                              lambda: self._begin_sentence(clean, exchange, latency, queued_at))
        else:
            self._begin_sentence(clean, exchange, latency, queued_at)

    def _begin_sentence(self, clean: str, exchange: int, latency: float = 0.0, queued_at: float = 0.0) -> None:
        if exchange != self._exchange_id or not self._accepting():
            return                                   # the exchange ended, or I paused or dismissed Q meanwhile
        for chip in self._chips:                     # Q is talking: any tool still "running" is done
            if chip["state"] == "run":
                chip["state"] = "ok"
                chip["text"] = "done"
        now = time.perf_counter()
        if self._reply and len(self._reply[-1]["text"]) > 20:     # learn Q's real pace from the sentence before
            seen = len(self._reply[-1]["text"]) / max(0.5, now - self._newest_born)
            self._cps = 0.5 * self._cps + 0.5 * max(10.0, min(32.0, seen))
        self._reply.append({"text": clean})
        self._last_reply = " ".join(it["text"] for it in self._reply)
        self._newest_born = now
        self._newest_dur = max(1.0, len(clean) / self._cps)
        self._open_card()
        self._rebuild_doc()
        self._apply_targets()
        if CARD_LOG:
            since = now - self._exchange_t0 if self._exchange_t0 else 0.0
            waited = now - queued_at if queued_at else 0.0
            scrolling = self._doc_h > self._reply_cap() + 0.5
            print(f"[card] +{since:.1f}s sentence {len(self._reply)} shown: \"{clean[:40]}\" | device latency "
                  f"{latency * 1000:.0f} ms (island waits {min(latency, 0.5) * 1000:.0f}) | queued {waited:.1f}s before "
                  f"it was shown | text {self._doc_h:.0f}px of {self._reply_cap():.0f}px{' SCROLLING' if scrolling else ''}")

    def note(self, label: str, *_) -> None:
        """Remember the latest pipeline event (speech_ended, transcript, ...) so a [hitch] line can name it."""
        self._note = (label, time.perf_counter())

    def _fade(self, now: float) -> float:
        """0 -> 1 over NEWEST_FADE_S, eased (smoothstep): how far the newest sentence has faded in."""
        x = min(1.0, max(0.0, (now - self._newest_born) / NEWEST_FADE_S))
        return x * x * (3.0 - 2.0 * x)

    def _reveal_key(self, now: float) -> int:
        """What the card text depends on: the fade step of the newest sentence (it is rebuilt only when this changes)."""
        return int(self._fade(now) * 24)

    def on_tool_started(self, name: str) -> None:
        if not self._accepting() or name in QUIET_TOOLS:
            return
        self._chips.append({"name": name, "text": "running", "state": "run"})
        self._chips = self._chips[-MAX_CHIPS:]
        self._open_card()
        self._apply_targets()

    def on_tool_finished(self, name: str, result: str) -> None:
        if not self._accepting():
            return
        state = "fail" if result.lstrip().lower().startswith(("refused", "failed", "cancelled", "error")) else "ok"
        if name in QUIET_TOOLS and state == "ok":
            return                                   # a successful read is plumbing: nothing to show
        for chip in reversed(self._chips):
            if chip["name"] == name and not chip.get("fin"):
                chip["state"], chip["text"], chip["fin"] = state, _gist(result), True
                break
        else:
            self._chips.append({"name": name, "text": _gist(result), "state": state, "fin": True})
        self._chips = self._chips[-MAX_CHIPS:]
        self._open_card()
        self._apply_targets()

    # ---- state ---------------------------------------------------------------
    # ---- slots for circle to search ---------------------------------------------------
    def begin_circle(self, hint: str = CIRCLE_HINT) -> None:
        """The circle overlay just opened: the header says "Circle", the card shows the hint, and the island is raised
        ABOVE the overlay so it is not dimmed or covered. Call this right AFTER circle.begin()."""
        if not self._accepting():
            return
        self._clear_exchange()
        self._hint_text = hint
        self._hint_active = True
        self._circle_open = True
        self._goto("circle")
        self._open_card()
        self._apply_targets()
        self.raise_()
        self._hint_timer.start(HINT_MS)

    def collapse_hint(self, *_) -> None:
        """I pressed the mouse button to draw (or the hint timed out): fold the card away so it never covers my circle."""
        self._hint_timer.stop()
        if self._hint_active:
            self._hint_active = False
            self._card_open = False
            self._apply_targets()
            self._dirty = True

    def end_circle(self, *_) -> None:
        """The overlay finished (I drew something) or was cancelled."""
        self._circle_open = False
        self.collapse_hint()
        if self.state == "circle":
            self._goto(self._base_state())
        self._dirty = True

    # ---- slots for the spoken confirmation gate (confirm.py) ------------------------
    def on_confirm_started(self, name: str, summary: str) -> None:
        """Q is asking me out loud whether it may run a risky tool: amber chip, "Your call" in the header."""
        if not self._accepting():
            return
        text = _short(summary, 60) + "?"          # the question is only on the island now (silent tools): it gets its own row
        text = text[:1].upper() + text[1:]
        for chip in reversed(self._chips):
            if chip["name"] == name and not chip.get("fin"):
                chip["state"], chip["text"] = "ask", text
                break
        else:
            self._chips.append({"name": name, "text": text, "state": "ask", "fin": False})
            self._chips = self._chips[-MAX_CHIPS:]
        self._confirm_open = True
        self._open_card()
        if self.state not in ("speaking", "listening"):    # while Q speaks the question, the bars stay
            self._goto("confirm")
        self._apply_targets()

    def on_confirm_resolved(self, name: str, outcome: str) -> None:
        """My answer (or a timeout, a pause, a dismiss) settled the question."""
        self._confirm_open = False
        self._pressed_yes = self._pressed_no = False
        self._hover_yes_t = self._hover_no_t = 0.0
        for chip in reversed(self._chips):
            if chip["name"] == name and chip["state"] == "ask":
                if outcome == "approved":
                    chip["state"], chip["text"] = "run", "approved, running"
                else:
                    chip["state"], chip["text"] = "fail", CONFIRM_WORDS.get(outcome, outcome)
                break
        if self.state == "confirm":
            self._goto(self._base_state())
        self._apply_targets()
        self._dirty = True

    def cursor_anchor(self) -> QPointF:
        """Where the ghost cursor is born: the centre of the pill's header row, in screen (logical) coordinates."""
        return QPointF(self.x() + WIN_W / 2.0, self.y() + TOP_MARGIN_PX + H_ACTIVE / 2.0)

    def set_dictation_held(self, held: bool) -> None:
        """Hold-to-talk: True while I hold the key. The header flips between the hint and "Dictating"."""
        if held != self._dict_held:
            self._dict_held = held
            self._apply_targets()
            self._dirty = True

    def _label_for(self, state: str) -> str:
        if state == "dictate" and self.dictate_idle_label and not self._dict_held:
            return self.dictate_idle_label
        if state == "idle" and self.hands_mode:
            return "Hands"
        return LABELS[state]

    def _accepting(self) -> bool:
        return self._active and self.listening       # paused or dismissed: the card ignores everything

    def _base_state(self) -> str:
        if self.dictating:
            return "dictate"
        if not self.listening:
            return "paused"
        return "confirm" if self._confirm_open else "idle"

    def _end_notice(self) -> None:
        if self.state == "notice":       # only leave if nothing else took over the pill meanwhile
            self._goto(self._base_state())

    def _show(self, state: str) -> None:
        if not self._active:
            return
        if not self.listening:           # paused: Q hears nothing, so no listening / thinking / speaking looks
            return
        if self._circle_open:            # circle overlay active: ignore any queued listening/thinking updates
            return
        self._goto(state)

    def _goto(self, state: str) -> None:
        self.state = state
        if state in ANIMATED:
            self._glow_state = state
        if state in ("listening", "dictate"):
            self._close_card()                       # I am talking again: fold the card away
        elif state in ("idle", "paused"):
            if self._card_open and not self._confirm_open:
                self._linger.start(CARD_LINGER_MS)   # Q is done: keep the card a moment, then fold it
        elif state in ("thinking", "speaking", "confirm", "circle"):
            self._linger.stop()
        self._apply_targets()
        self._dirty = True

    def _open_card(self) -> None:
        self._card_open = True
        self._panel_open = False
        self._leave_since = None
        if not self._confirm_open and not self._hover_hold and self.state in ("idle", "paused", "dictate"):
            self._linger.start(CARD_LINGER_MS)
        else:
            self._linger.stop()
        self._dirty = True

    def _close_card(self) -> None:
        self._linger.stop()
        self._hover_hold = False
        if self._confirm_open:
            return                       # Q is still waiting for my yes: the card stays
        if self._card_open:
            self._card_open = False
            self._apply_targets()
            self._dirty = True

    def _clear_exchange(self) -> None:
        self._exchange_id += 1
        self._hint_text = ""
        self._doc_key = None
        self._user_text = ""
        self._reply = []
        self._chips = []
        self._doc_h = 0.0
        self._newest_start = 0
        self._newest_len = 0
        self._lines = []
        self._scroll_s.x = self._scroll_s.v = self._scroll_s.target = 0.0
        self._doc.clear()

    def _rebuild_doc(self) -> None:
        """Q's sentences as one wrapped block: older ones dimmer, the newest fading in."""
        n = len(self._reply)
        if n == 0:
            self._doc_h = 0.0
            self._doc_key = None
            return
        now = time.perf_counter()
        self._doc_key = self._reveal_key(now)
        fade = self._fade(now)
        surf, txt = theme.surface_rgba(), theme.color("text")
        parts = []
        for i, item in enumerate(self._reply):
            if i == n - 1:
                f = fade                     # the sentence being spoken now: fades in from nothing
            elif i == n - 2:
                f = 1.0 - 0.38 * fade
            else:
                f = 0.62
            hex_color = "#%02x%02x%02x" % tuple(int(surf[k] + (txt[k] - surf[k]) * f) for k in range(3))
            parts.append(f'<span style="color:{hex_color}">{html.escape(item["text"])}</span>')
        self._doc.setHtml(" ".join(parts))
        self._doc_h = self._doc.size().height()
        self._newest_start = sum(len(it["text"].encode("utf-16-le")) // 2 + 1 for it in self._reply[:-1])
        self._newest_len = len(self._reply[-1]["text"].encode("utf-16-le")) // 2
        layout = self._doc.firstBlock().layout()
        self._lines = []
        if layout is not None:
            for i in range(layout.lineCount()):
                ln = layout.lineAt(i)
                self._lines.append((ln.textStart(), ln.textStart() + ln.textLength(), ln.y(), ln.height()))

    def _scroll_target(self, cap: float, now: float) -> float:
        """Lyrics-style scroll target: hold still on the line Q is currently speaking, centered in the visible card,
        and snap the target to whole line boundaries so text stays razor-sharp between spring glides."""
        max_off = max(0.0, self._doc_h - cap)
        if not self._lines or max_off <= 0.0:
            return max_off
        frac = min(1.0, max(0.0, (now - self._newest_born) / self._newest_dur))
        pos = self._newest_start + frac * self._newest_len
        cur_y, cur_h = self._lines[-1][2], self._lines[-1][3]
        for start, end, ly, lh in self._lines:
            if pos < end:
                cur_y, cur_h = ly, lh
                break
        ideal = cur_y + cur_h / 2.0 - cap / 2.0
        target = min(self._lines, key=lambda ln: abs(ln[2] - ideal))[2]
        return max(0.0, min(max_off, target))

    def _update_scroll(self, now: float, dt: float) -> None:
        cap = self._reply_cap()
        if self._doc_h <= cap + 0.5:
            self._scroll_s.x = self._scroll_s.v = self._scroll_s.target = 0.0
            return
        self._scroll_s.target = self._scroll_target(cap, now)
        if self._scroll_s.step(dt):
            self._dirty = True

    def _off_scroll(self) -> float:
        return round(self._scroll_s.x) if self._scroll_s.at_rest() else self._scroll_s.x

    def _fixed_h(self) -> float:
        """Height of everything in the card body except Q's reply text."""
        user_h = USER_H + 6.0 if self._user_text else 0.0
        chips_h = CHIP_H + 6.0 if self._chips else 0.0
        return 8.0 + user_h + chips_h + 12.0

    def _reply_cap(self) -> float:
        """Most height the reply text may take before older lines scroll out."""
        return max(0.0, MAX_BODY_H - self._fixed_h())

    def _body_target(self) -> float:
        """Height of the card below the header."""
        if self._hint_active:
            return HINT_BODY_H
        reply_h = min(self._doc_h, self._reply_cap()) if self._reply else 0.0
        return min(MAX_BODY_H, self._fixed_h() + reply_h)

    def _target_size(self, state: str) -> tuple[float, float, float]:
        """(width, header height, total height) for a state."""
        hd = H_REST if state in ("idle", "paused", "confirm", "circle") else H_ACTIVE
        if self._card_open:
            return CARD_W, hd, hd + self._body_target()
        if self._panel_open:
            return PANEL_W, hd, hd + PANEL_BODY_H
        if state == "notice":
            text = self._fm.elidedText(self._notice_text, Qt.TextElideMode.ElideRight, MAX_NOTICE_TEXT_W)
        else:
            text = self._label_for(state)
        return float(LEAD[state] + self._fm.horizontalAdvance(text) + 10.0 + BTN_ZONE + BTN2_ZONE + BTN3_ZONE), hd, hd

    def _apply_targets(self) -> None:
        if self.welcome_mode:
            w = max(WELCOME_W, float(self._fm_welcome.horizontalAdvance(self._welcome_label) + 64.0))
            hd = h = WELCOME_H
        elif self._alpha_t <= 0.0 and not self._active:
            w, hd, h = COLLAPSED[0], COLLAPSED[1], COLLAPSED[1]
        else:
            w, hd, h = self._target_size(self.state)
        self.w_s.target, self.hd_s.target, self.h_s.target = w, hd, h
        self._pa_t = 1.0 if (not self.welcome_mode and self._panel_open and not self._card_open) else 0.0
        self.r_s.target = min(h / 2, CARD_RADIUS)

    def _set_listening(self, value: bool) -> None:
        if value == self.listening:
            return
        if value and self.dictating:                 # resuming Q ends dictation first
            self.dictating = False
            self._paused_before_dictate = False
            self.dictation_changed.emit(False)
        if value:
            self._paused_before_dictate = False
        self.listening = value
        self._pm_t = 0.0 if value else 1.0
        self.target_level = 0.0
        self._goto(self._base_state())
        self.listening_changed.emit(value)

    def set_hands_mode(self, on: bool) -> None:
        """Toggle Eyes & Hands mode externally (e.g. from the Text Feed dock or /hands command)."""
        on = bool(on)
        if on == self.hands_mode:
            return
        self.hands_mode = on
        if not self.welcome_mode:
            self._burst_t0 = time.monotonic()
            self._burst_dir = 1 if on else -1
            self._apply_targets()
            self._dirty = True
        self.hands_mode_changed.emit(self.hands_mode)

    def _set_dictating(self, value: bool) -> None:
        """The dictation button. On: Q is paused (brain, voice, eyes) but the mic stays on and my words are typed.
        Off: returns to Paused if I was paused before dictation, otherwise back to Q listening."""
        if value == self.dictating:
            return
        if not value:
            if self._paused_before_dictate:
                self.dictating = False
                self._paused_before_dictate = False
                self.listening = False
                self._pm_t = 1.0
                self.target_level = 0.0
                self._goto(self._base_state())
                self.dictation_changed.emit(False)
            else:
                self._set_listening(True)        # leaving dictation = back to Q (that call also ends dictation)
            return
        self._paused_before_dictate = not self.listening
        self.dictating = True                    # first, so main keeps the mic on when it hears "paused"
        if self.listening:
            self.listening = False
            self._pm_t = 1.0
            self.listening_changed.emit(False)   # Q stops: island.listening is the gate for the brain, voice and eyes
        self.target_level = 0.0
        self._goto("dictate")
        self.dictation_changed.emit(True)

    # ---- the loop ---------------------------------------------------------------
    def _start(self) -> None:
        self.show()
        self.raise_()                    # stay above the aurora overlay
        self._through = None
        self._set_click_through(True)
        self._last = time.perf_counter()
        self._ticks_seen = 0
        self.timer.start(1000 // FPS)

    def _tick(self) -> None:
        now = time.perf_counter()
        gap = now - self._last
        dt = min(gap, 0.05)
        self._last = now
        self.t = now - self._t0
        if HITCH_LOG and self._ticks_seen > 5 and gap * 1000 > HITCH_MS:
            self._report_hitch(gap, now)
        self._ticks_seen += 1

        if self.state == "thinking":
            self.target_level = 0.35 + 0.2 * math.sin(self.t * 5)    # gentle pulse for the glow only
        self.level += (self.target_level - self.level) * min(1.0, 14.0 * dt)

        self._hist_acc += dt             # real levels, scrolled
        while self._hist_acc >= HIST_STEP_S:
            self._hist_acc -= HIST_STEP_S
            self._hist.pop(0)
            self._hist.append(self.level)
        for i in range(BAR_COUNT):
            self._bars[i] += (self._hist[i] - self._bars[i]) * min(1.0, 22.0 * dt)

        if self._banner_active:
            elapsed_b = now - self._banner_t0
            total_b = self._banner_in_s + self._banner_hold_s + self._banner_out_s
            self._dirty = True
            if elapsed_b >= total_b:
                self._banner_active = False
                self._banner_text = ""

        if self._reply and self._card_open:
            key = self._reveal_key(now)
            if key != self._doc_key:     # the newest sentence is still fading in (or a new one just began)
                old_h = self._doc_h
                self._rebuild_doc()
                self._dirty = True
                if abs(self._doc_h - old_h) > 0.5:
                    self._apply_targets()    # the text grew a line: let the card follow
            self._update_scroll(now, dt)
        moving = False
        for s in (self.w_s, self.hd_s, self.h_s, self.r_s, self._snip_slot_s, self._snip_badge_pop_s):
            moving = s.step(dt) or moving
        if self._left_recoil_active:
            if self._left_pull_s.step(dt):
                self._left_mitosis_pull = max(-0.5, min(1.25, self._left_pull_s.x))
                moving = True
            else:
                self._left_recoil_active = False
                self._left_mitosis_pull = 0.0

        fading = False
        if self._snip_check_t0 is not None:
            if now - self._snip_check_t0 >= 1.15:
                self._snip_check_t0 = None
                self._sync_snip_slot_target()
            fading = True
        old = self._alpha
        self._alpha = _approach(self._alpha, self._alpha_t, (12.0 if self._alpha_t > self._alpha else 9.0) * dt)
        fading = fading or self._alpha != old
        old = self._card_a
        self._card_a = _approach(old, 1.0 if self._card_open else 0.0, 10.0 * dt)
        fading = fading or self._card_a != old
        for s in self._ca:
            old = self._ca[s]
            self._ca[s] = _approach(old, 1.0 if s == self.state else 0.0, 14.0 * dt)
            fading = fading or self._ca[s] != old
        for name, tname, rate in (("_pm", "_pm_t", 12.0), ("_hover", "_hover_t", 16.0), ("_hover2", "_hover2_t", 16.0),
                                  ("_hover3", "_hover3_t", 16.0), ("_snip_hover", "_snip_hover_t", 16.0),
                                  ("_hover_yes", "_hover_yes_t", 16.0), ("_hover_no", "_hover_no_t", 16.0),
                                  ("_pa", "_pa_t", 10.0)):
            old = getattr(self, name)
            setattr(self, name, _approach(old, getattr(self, tname), rate * dt))
            fading = fading or getattr(self, name) != old
        old = self._confirm_a
        self._confirm_a = _approach(old, 1.0 if self._confirm_open else 0.0, (14.0 if self._confirm_open else 12.0) * dt)
        fading = fading or self._confirm_a != old
        old = self._hands_a
        self._hands_a = _approach(old, 1.0 if (self.hands_mode and not self.welcome_mode) else 0.0, 8.0 * dt)
        fading = fading or self._hands_a != old
        old = self._welcome_a
        self._welcome_a = _approach(old, self._welcome_a_t, (12.0 if self._welcome_a_t > old else 14.0) * dt)
        fading = fading or self._welcome_a != old

        # Welcome-mode cursor-repulsion cutout & particle return physics
        welcome_moving = False
        if self.welcome_mode:
            left, top, w, h, _ = self._pill()
            # Use the UN-PULLED base size for particle seeding so Welcome-mode left-mitosis stretch
            # never re-seeds or jiggles all 44 particles!
            base_w = float(self.w_s.x)
            if abs(base_w - self._w_seed_size[0]) > 2.0 or abs(h - self._w_seed_size[1]) > 2.0:
                self._seed_welcome_particles(base_w, h)
            local = QPointF(self.mapFromGlobal(QCursor.pos()))
            inside = QRectF(left - 10.0, top - 10.0, w + 20.0, h + 20.0).contains(local)
            if inside:
                vx = (local.x() - self._cutout_pos.x()) / max(0.004, dt)
                vy = (local.y() - self._cutout_pos.y()) / max(0.004, dt)
                self._cutout_vel = QPointF(
                    self._cutout_vel.x() + (vx - self._cutout_vel.x()) * min(1.0, 14.0 * dt),
                    self._cutout_vel.y() + (vy - self._cutout_vel.y()) * min(1.0, 14.0 * dt),
                )
                if math.hypot(self._cutout_vel.x(), self._cutout_vel.y()) > 25.0:
                    self._cutout_angle = math.degrees(math.atan2(self._cutout_vel.y(), self._cutout_vel.x()))
                self._cutout_pos = local
                target_r = float(self.repel_radius)
            else:
                self._cutout_vel = QPointF(self._cutout_vel.x() * max(0.0, 1.0 - 12.0 * dt),
                                           self._cutout_vel.y() * max(0.0, 1.0 - 12.0 * dt))
                target_r = 0.0
            lerp_k = min(1.0, float(self.return_speed) * dt)
            new_r = self._cutout_r + (target_r - self._cutout_r) * lerp_k
            if abs(new_r - target_r) < 0.08:
                new_r = target_r
            if new_r != self._cutout_r or math.hypot(self._cutout_vel.x(), self._cutout_vel.y()) > 10.0:
                self._cutout_r = new_r
                welcome_moving = True
            pcx, pcy = (WIN_W - base_w) * 0.5 + base_w * 0.5, top + h * 0.5
            repel_bound = float(self.repel_radius) * 1.45
            for pt in self._w_particles:
                hx, hy, px, py = pt[0], pt[1], pt[2], pt[3]
                tx, ty = hx, hy
                if inside and self._cutout_r > 0.5:
                    wx, wy = pcx + hx, pcy + hy
                    dx, dy = wx - local.x(), wy - local.y()
                    dist = math.hypot(dx, dy)
                    if dist < repel_bound:
                        if dist < 0.5:
                            ang = math.atan2(hy, hx)
                            dx, dy, dist = math.cos(ang), math.sin(ang), 1.0
                        nx_d, ny_d = dx / dist, dy / dist
                        push = (repel_bound - dist) * 0.85 + 6.0
                        swirl = push * 0.45    # tangential vortex component
                        tx = hx + nx_d * push - ny_d * swirl
                        ty = hy + ny_d * push + nx_d * swirl
                nx = px + (tx - px) * lerp_k
                ny = py + (ty - py) * lerp_k
                if abs(nx - tx) < 0.08:
                    nx = tx
                if abs(ny - ty) < 0.08:
                    ny = ty
                if nx != px or ny != py:
                    pt[2], pt[3] = nx, ny
                    welcome_moving = True
        elif self._cutout_r > 0.0:
            self._cutout_r = 0.0
            self._cutout_vel = QPointF(0.0, 0.0)


        # Hold-to-toggle Eyes & Hands: subtle Y-axis vibration ramp while holding
        if self._hold_active and not self._hold_fired:
            prog = min(1.0, (now - self._hold_t0) / HANDS_HOLD_S)
            self._hold_prog = prog
            self._hold_dy = math.sin(now * 58.0) * HOLD_JITTER_PX * (0.35 + 0.65 * prog)
            fading = True
            if prog >= 1.0:
                self._hold_fired = True
                self._hold_active = False
                self._hold_prog = 0.0
                self._hold_dy = 0.0
                self._burst_t0 = now
                self.hands_mode = not self.hands_mode
                self._burst_dir = 1 if self.hands_mode else -1
                self._apply_targets()
                self._dirty = True
                self.hands_mode_changed.emit(self.hands_mode)
        else:
            if self._hold_dy != 0.0:
                self._hold_dy = _approach(self._hold_dy, 0.0, 28.0 * dt)
                fading = True
            if self._hold_prog != 0.0:
                self._hold_prog = _approach(self._hold_prog, 0.0, 10.0 * dt)
                fading = True
        if self._burst_t0 is not None:
            if now - self._burst_t0 >= HOLD_BURST_S:
                self._burst_t0 = None
            fading = True
        aura = self._aura_level(now)
        if aura != self._aura:
            self._aura = aura
            fading = True

        if self._alpha_t == 0.0 and self._alpha < 0.01:    # dismissed and faded out: stop everything
            self.timer.stop()
            self.hide()
            self._alpha = 0.0
            self.level = self.target_level = 0.0
            self._hist = [0.0] * BAR_COUNT
            self._bars = [0.0] * BAR_COUNT
            return

        if self._panel_open and openai_costs is not None:
            ver = openai_costs.snapshot()["ver"]
            if ver != self._cost_ver:                # a fetch finished while the panel is open: redraw it
                self._cost_ver = ver
                self._dirty = True
        if not self.welcome_mode:
            self._poll_cursor()
        else:
            self._set_click_through(True)
            if self._hand:
                self._hand = False
                self.setCursor(Qt.CursorShape.ArrowCursor)
        need_paint = moving or fading or welcome_moving or (not self.welcome_mode and self.state in ANIMATED) or self._dirty
        if not need_paint and self._hands_a > 0.01 and now - self._hands_paint_t >= 0.05:
            need_paint = True            # gentle 20 Hz breathe for the idle Eyes & Hands rim
        if not need_paint and self.welcome_mode and now - self._welcome_paint_t >= 0.05:
            need_paint = True            # gentle 20 Hz drift for the liquid-glass caustic sheen
        if need_paint:
            self._dirty = False
            self._hands_paint_t = now
            self._welcome_paint_t = now
            self.update()

    def _report_hitch(self, gap: float, now: float) -> None:
        """A frame came late. Say what was going on, so I can tell Whisper, the audio, the garbage collector or the
        aurora apart. At most about 4 lines a second."""
        ms = gap * 1000
        self._hitch_n += 1
        self._hitch_worst = max(self._hitch_worst, ms)
        if now - self._hitch_printed < 0.25:
            return
        self._hitch_printed = now
        label, when = self._note
        event = f"{label} {now - when:.2f} s ago" if label and now - when < 3.0 else "none in the last 3 s"
        gc_part = f" | gc gen{_GC['gen']} {_GC['ms']:.0f} ms {now - _GC['t']:.2f} s ago" if now - _GC["t"] < 0.5 else ""
        print(f"[hitch] island frame {ms:.0f} ms (budget 17) | state={self.state} card={self._card_open} | "
              f"last event: {event}{gc_part}")

    def _print_hitch_summary(self) -> None:
        if HITCH_LOG and self._hitch_n:
            print(f"[hitch] since Q was summoned: {self._hitch_n} late frames, worst {self._hitch_worst:.0f} ms")
        self._hitch_n, self._hitch_worst = 0, 0.0

    # ---- geometry, click-through, mouse ----------------------------------------------
    def _hdr(self) -> float:
        return max(1.0, min(self.hd_s.x, self.h_s.x))

    def _pill_parts(self) -> tuple[float, float, float, float, float, float, float, float]:
        """Return (left, top, w, h, r, snip_ext, left_pull_px, right_pull_px).
        Expanding the merged left Q-Snip slot shifts ONLY the left edge so text & right buttons never jitter."""
        snip_ext = max(0.0, LEFT_SNIP_ZONE * self._snip_slot_s.x) if not self.welcome_mode else 0.0
        left_pull_px = self._left_mitosis_pull * 8.5
        right_pull_px = self._mitosis_pull * 8.5
        w = max(1.0, self.w_s.x + snip_ext + left_pull_px + right_pull_px)
        h = max(1.0, self.h_s.x)
        r = max(0.0, min(self.r_s.x, w / 2, h / 2))
        left = (WIN_W - self.w_s.x) / 2 - snip_ext - left_pull_px
        return left, TOP_MARGIN_PX + self._hold_dy, w, h, r, snip_ext, left_pull_px, right_pull_px

    def _pill(self) -> tuple[float, float, float, float, float]:
        left, top, w, h, r, _se, _lp, _rp = self._pill_parts()
        return left, top, w, h, r

    def split_anchor(self) -> tuple[float, float, float, float, float]:
        """Screen-space anchor: (right_edge_x, header_cy, header_h, welcome_blend, confirm_shift_px)."""
        left, top, w, _, _ = self._pill()
        hd = self._hdr()
        confirm_shift = (CONFIRM_GAP_PILL + CONFIRM_BLOB_D * 2.0 + CONFIRM_GAP_BETWEEN) * self._confirm_a
        return self.x() + left + w, self.y() + top + hd * 0.5, hd, float(self._welcome_a), confirm_shift

    def set_mitosis_pull(self, pull: float) -> None:
        """Right-edge surface-tension stretch (+1.0) and snap-back recoil (-0.4)."""
        val = max(-0.5, min(1.25, float(pull)))
        if abs(val - self._mitosis_pull) > 0.002:
            self._mitosis_pull = val
            self._dirty = True
            if not self.timer.isActive() and self.isVisible():
                self.update()

    def set_left_mitosis_pull(self, pull: float) -> None:
        """Left-edge surface-tension stretch (+1.0) and snap-back recoil (-0.4) for Welcome BasketPill."""
        val = max(-0.5, min(1.25, float(pull)))
        if abs(val - self._left_mitosis_pull) > 0.002:
            self._left_mitosis_pull = val
            self._dirty = True
            if not self.timer.isActive() and self.isVisible():
                self.update()

    def _sync_snip_slot_target(self) -> None:
        # Normal mode: Q-Snip stays ALWAYS merged on the left of the island (never hides on un-hover).
        # Welcome mode: hidden inside the island (appears via left liquid-mitosis split on hover).
        want = 0.0 if self.welcome_mode else 1.0
        if self._snip_slot_s.target != want:
            self._snip_slot_s.target = want
            self._dirty = True
            self.snip_hover_changed.emit(bool(want > 0.5))

    def set_snip_count(self, n: int) -> None:
        n = max(0, int(n))
        prev = self._snip_count
        self._snip_count = n
        if n > prev:
            self._snip_badge_pop_s.x = 1.38
            self._snip_badge_pop_s.v = 2.4
            self._snip_badge_pop_s.target = 1.0
        self._sync_snip_slot_target()
        self._dirty = True

    def set_snip_external_hover(self, active: bool) -> None:
        self._snip_ext_active = bool(active)
        if active:
            self._snip_leave_since = None
        self._sync_snip_slot_target()

    def trigger_snip_landing_fx(self) -> None:
        """Connect screenshot landing directly to the island: left-edge spring recoil + emerald checkmark + badge pop."""
        self._snip_check_t0 = time.perf_counter()
        self._snip_badge_pop_s.x = 1.35
        self._snip_badge_pop_s.v = 3.0
        self._snip_badge_pop_s.target = 1.0
        if not self.welcome_mode:
            self._left_pull_s.x = 0.72
            self._left_pull_s.v = -6.8
            self._left_pull_s.target = 0.0
            self._left_recoil_active = True
            self._sync_snip_slot_target()
        self._dirty = True
    def _btn_center(self) -> QPointF:
        left, top, w, _, _ = self._pill()
        hd = self._hdr()
        return QPointF(left + w - hd / 2, top + hd / 2)

    def _btn_hit(self) -> QRectF:
        c = self._btn_center()
        reach = BTN_D / 2 + 6
        return QRectF(c.x() - reach, c.y() - reach, 2 * reach, 2 * reach)

    def _btn2_center(self) -> QPointF:
        """The circle-to-search button sits just left of the Pause / Resume button."""
        c = self._btn_center()
        return QPointF(c.x() - BTN_D - 8.0, c.y())

    def _btn2_hit(self) -> QRectF:
        c = self._btn2_center()
        reach = BTN_D / 2 + 4
        return QRectF(c.x() - reach, c.y() - reach, 2 * reach, 2 * reach)

    def _btn3_center(self) -> QPointF:
        """The dictation button sits just left of the circle-to-search button."""
        c = self._btn2_center()
        return QPointF(c.x() - BTN_D - 8.0, c.y())

    def _btn3_hit(self) -> QRectF:
        c = self._btn3_center()
        reach = BTN_D / 2 + 4
        return QRectF(c.x() - reach, c.y() - reach, 2 * reach, 2 * reach)

    def _snip_open_enough(self) -> bool:
        return not self.welcome_mode and self._snip_slot_s.x > 0.35

    def _snip_center(self) -> QPointF:
        left, top, _w, _h, _r, snip_ext, _lp, _rp = self._pill_parts()
        hd = self._hdr()
        return QPointF(left + max(LEFT_SNIP_ZONE * 0.5, snip_ext * 0.5), top + hd * 0.5)

    def _snip_hit(self) -> QRectF:
        left, top, _w, _h, _r, snip_ext, _lp, _rp = self._pill_parts()
        hd = self._hdr()
        return QRectF(left - 2.0, top, max(LEFT_SNIP_ZONE, snip_ext) + 4.0, hd)

    def left_pill_anchor(self) -> tuple[float, float, float, bool]:
        """Global (left_x, top_y, height, visible) of the pill's LEFT edge for BasketPill."""
        left, top, _w, _h, _ = self._pill()
        hd = self._hdr()
        vis = bool(self.isVisible() and (self.welcome_mode or self._alpha > 0.08))
        return float(self.x() + left), float(self.y() + top), float(hd), vis

    def snip_anchor_state(self) -> tuple[float, float, float, bool, float, float, float, float, float]:
        """Global geometry for BasketPill:
        (left_x, top_y, header_h, visible, welcome_blend, pill_w, snip_slot_cx, snip_slot_cy, base_left_x)."""
        left, top, w, _h, _r, snip_ext, left_pull_px, _rp = self._pill_parts()
        hd = self._hdr()
        vis = bool(self.isVisible() and (self.welcome_mode or self._alpha > 0.08))
        sc = self._snip_center()
        base_left = left + left_pull_px
        return (
            float(self.x() + left),
            float(self.y() + top),
            float(hd),
            vis,
            float(self._welcome_a),
            float(w),
            float(self.x() + sc.x()),
            float(self.y() + sc.y()),
            float(self.x() + base_left),
        )

    def _confirm_blob_centers(self) -> tuple[QPointF, QPointF]:
        """Centres of the two detached confirm circles (green tick, red cross) right of the island header."""
        left, top, w, _, _ = self._pill()
        hd = self._hdr()
        cy = top + hd / 2.0
        x_yes = left + w + CONFIRM_GAP_PILL + CONFIRM_BLOB_D / 2.0
        x_no = x_yes + CONFIRM_BLOB_D + CONFIRM_GAP_BETWEEN
        return QPointF(x_yes, cy), QPointF(x_no, cy)

    def _confirm_hit(self, center: QPointF) -> QRectF:
        reach = CONFIRM_BLOB_D / 2.0 + 4.0
        return QRectF(center.x() - reach, center.y() - reach, 2.0 * reach, 2.0 * reach)

    def _set_click_through(self, through: bool) -> None:
        if _user32 is None or self._through is through:
            return
        try:
            hwnd = int(self.winId())
            style = _user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            style = (style | WS_EX_TRANSPARENT) if through else (style & ~WS_EX_TRANSPARENT)
            _user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style)
            self._through = through
        except Exception as exc:
            print(f"[island] click-through toggle failed: {exc}")
            self._through = through      # do not retry every frame

    def _aura_level(self, now: float) -> float:
        """The ring's brightness: eases in over AURA_IN_S, then eases out over AURA_OUT_S, once per hover."""
        if self._aura_t0 is None:
            return 0.0
        t = now - self._aura_t0
        if t < AURA_IN_S:
            x = t / AURA_IN_S
            return x * x * (3.0 - 2.0 * x)
        t -= AURA_IN_S
        if t >= AURA_OUT_S:
            return 0.0
        x = 1.0 - t / AURA_OUT_S
        return x * x

    def _refresh_stats(self) -> None:
        """Read this month's ElevenLabs credits from the file the voice keeps (cheap: only when the panel opens)."""
        used = None
        try:
            data = json.loads(USAGE_FILE.read_text(encoding="utf-8"))
            used = float(data.get("credits", 0.0)) if str(data.get("month", "")) == datetime.now().strftime("%Y-%m") else 0.0
        except Exception:
            pass
        self._stats = (used, MONTHLY_CREDIT_CAP)
        if openai_costs is not None:
            openai_costs.refresh_async()             # own thread; does nothing if the last answer is under 10 minutes old

    def _open_panel(self, now: float) -> None:
        self._panel_open = True
        self.play_sound("hover")                     # the soft heavy pop: only the hover path opens the panel
        self._leave_since = None
        self._aura_t0 = now
        self._refresh_stats()
        self._apply_targets()
        self._dirty = True

    def _close_panel(self) -> None:
        self._panel_open = False
        self._leave_since = None
        self._apply_targets()
        self._dirty = True

    def _panel_hit(self, local: QPointF) -> bool:
        """While the panel is open the whole pill takes clicks (the hover stays stable and nothing leaks underneath)."""
        if self._pa < 0.3:
            return False
        left, top, w, h, _ = self._pill()
        return QRectF(left, top, w, h).contains(local)

    def _update_hover(self, local: QPointF, shown: bool, now: float) -> None:
        """Resting the cursor on the island for HOVER_DWELL_S opens the hover panel; leaving closes it. Hovering a reply
        card keeps it open instead of letting it fold. Never while the circle overlay is open or over the left Q-Snip icon."""
        left, top, w, h, _ = self._pill()
        over_snip_zone = (not self.welcome_mode) and self._snip_open_enough() and self._snip_hit().contains(local)
        inside = shown and not self._circle_open and not self._hint_active and not over_snip_zone \
            and QRectF(left - 6.0, top - 6.0, w + 12.0, h + 12.0).contains(local)
        if self._hold_active or over_snip_zone:      # holding Eyes & Hands or hovering Q-Snip: never pop hover panel
            self._hover_since = None
            if over_snip_zone and self._panel_open:
                self._close_panel()
            return
        if inside:
            self._leave_since = None
            self._snip_leave_since = None
            if not self._snip_hover_open:
                self._snip_hover_open = True
                self._sync_snip_slot_target()
            if self._hover_since is None:
                self._hover_since = now
            if not self._panel_open and not self._card_open and now - self._hover_since >= HOVER_DWELL_S:
                self._open_panel(now)
            if self._card_open and not self._confirm_open and self._linger.isActive():
                self._linger.stop()
                self._hover_hold = True
        else:
            self._hover_since = None
            if self._snip_hover_open and not self._snip_ext_active:
                if self._snip_leave_since is None:
                    self._snip_leave_since = now
                elif now - self._snip_leave_since >= SNIP_LEAVE_S:
                    self._snip_hover_open = False
                    self._snip_leave_since = None
                    self._sync_snip_slot_target()
            if self._panel_open:
                if self._leave_since is None:
                    self._leave_since = now
                elif now - self._leave_since >= HOVER_LEAVE_S:
                    self._close_panel()
            if self._hover_hold:
                self._hover_hold = False
            if self._card_open and not self._confirm_open and not self._linger.isActive() \
                    and self.state in ("idle", "paused", "dictate"):
                self._linger.start(CARD_LINGER_MS)

    def _poll_cursor(self) -> None:
        local = QPointF(self.mapFromGlobal(QCursor.pos()))
        shown = self._active and self._alpha > 0.5
        over1 = shown and self._btn_hit().contains(local)
        over2 = shown and self.listening and self._btn2_hit().contains(local)     # no circle button while paused
        over3 = shown and not self._circle_open and self._btn3_hit().contains(local)
        over_snip = shown and not self._circle_open and self._snip_open_enough() and self._snip_hit().contains(local)
        c_yes, c_no = self._confirm_blob_centers()
        confirm_live = shown and self._confirm_open and self._confirm_a > 0.25
        over_yes = confirm_live and self._confirm_hit(c_yes).contains(local)
        over_no = confirm_live and self._confirm_hit(c_no).contains(local)
        left, top, w, h, _ = self._pill()
        over_pill = shown and self.listening and not self._circle_open and QRectF(left, top, w, h).contains(local)
        self._update_hover(local, shown, time.perf_counter())
        over = over1 or over2 or over3 or over_snip or over_yes or over_no
        self._hover_t = 1.0 if over1 else 0.0
        self._hover2_t = 1.0 if over2 else 0.0
        self._hover3_t = 1.0 if over3 else 0.0
        self._snip_hover_t = 1.0 if over_snip else 0.0
        self._hover_yes_t = 1.0 if over_yes else 0.0
        self._hover_no_t = 1.0 if over_no else 0.0
        held = self._pressed or self._pressed2 or self._pressed3 or self._snip_pressed or self._pressed_yes or self._pressed_no or self._hold_active
        self._set_click_through(not over and not over_pill and not held and not self._panel_hit(local))
        if over != self._hand:
            self._hand = over
            self.setCursor(Qt.CursorShape.PointingHandCursor if over else Qt.CursorShape.ArrowCursor)

    def mousePressEvent(self, event) -> None:
        if self.welcome_mode:
            return
        pos = event.position()
        if event.button() == Qt.MouseButton.RightButton:
            if not self._circle_open and self._snip_open_enough() and self._snip_hit().contains(pos):
                self.play_sound("click")
                self.snip_folder_requested.emit()
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return
        c_yes, c_no = self._confirm_blob_centers()
        left, top, w, h, _ = self._pill()
        if self._confirm_open and self._confirm_a > 0.25 and self._confirm_hit(c_yes).contains(pos):
            self._pressed_yes = True
            self._dirty = True
        elif self._confirm_open and self._confirm_a > 0.25 and self._confirm_hit(c_no).contains(pos):
            self._pressed_no = True
            self._dirty = True
        elif self._btn_hit().contains(pos):
            self._pressed = True
            self._dirty = True
        elif self.listening and self._btn2_hit().contains(pos):
            self._pressed2 = True
            self._dirty = True
        elif not self._circle_open and self._btn3_hit().contains(pos):
            self._pressed3 = True
            self._dirty = True
        elif not self._circle_open and self._snip_open_enough() and self._snip_hit().contains(pos):
            self._snip_pressed = True
            self.play_sound("click")
            self._dirty = True
        elif self.listening and not self._circle_open and not self._confirm_open and QRectF(left, top, w, h).contains(pos):
            self._hold_active = True
            self._hold_fired = False
            self._hold_t0 = time.perf_counter()
            self._hold_prog = 0.0
            self._hover_since = None                 # keep hover panel from popping open mid-hold
            self._dirty = True

    def mouseReleaseEvent(self, event) -> None:
        was, was2, was3, was_snip = self._pressed, self._pressed2, self._pressed3, self._snip_pressed
        was_yes, was_no = self._pressed_yes, self._pressed_no
        self._pressed = self._pressed2 = self._pressed3 = self._snip_pressed = False
        self._pressed_yes = self._pressed_no = False
        self._hold_active = False
        self._hold_fired = False
        self._dirty = True
        if self.welcome_mode or event.button() != Qt.MouseButton.LeftButton:
            return
        pos = event.position()
        c_yes, c_no = self._confirm_blob_centers()
        if was_yes and self._confirm_open and self._confirm_hit(c_yes).contains(pos):
            self.confirm_clicked.emit(True)
        elif was_no and self._confirm_open and self._confirm_hit(c_no).contains(pos):
            self.confirm_clicked.emit(False)
        elif was and self._btn_hit().contains(pos):
            self.play_sound("resume" if not self.listening else "pause")
            self._set_listening(not self.listening)
        elif was2 and self.listening and self._btn2_hit().contains(pos):
            self.circle_requested.emit()
        elif was3 and not self._circle_open and self._btn3_hit().contains(pos):
            self.play_sound("mic_off" if self.dictating else "mic_on")
            self._set_dictating(not self.dictating)
        elif was_snip and not self._circle_open and self._snip_open_enough() and self._snip_hit().contains(pos):
            self._snip_click_timer.start(SNIP_DBLCLICK_MS)

    def mouseDoubleClickEvent(self, event) -> None:
        if (
            event.button() == Qt.MouseButton.LeftButton
            and not self.welcome_mode
            and not self._circle_open
            and self._snip_open_enough()
            and self._snip_hit().contains(event.position())
        ):
            self._snip_click_timer.stop()
            self._snip_pressed = False
            self.play_sound("done")
            self.trigger_snip_landing_fx()
            self.snip_folder_requested.emit()
            return
        super().mouseDoubleClickEvent(event)

    # ---- painting --------------------------------------------------------------------
    def paintEvent(self, event) -> None:
        a = self._alpha
        if a <= 0.004:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        left, top, w, h, r, snip_ext, left_pull_px, right_pull_px = self._pill_parts()
        hd = self._hdr()
        rect = QRectF(left, top, w, h)
        content_left = left + snip_ext + left_pull_px
        content_w = max(1.0, w - snip_ext - left_pull_px - right_pull_px)

        # In welcome_mode (or while crossfading out of it): liquid-glass pill + DestinationOut radial cutout
        if self.welcome_mode or self._welcome_a > 0.01:
            self._paint_welcome_pill(p, rect, r, a)
            if self.welcome_mode and self._welcome_a > 0.99:
                return

        # soft shadow under the pill
        p.setPen(Qt.PenStyle.NoPen)
        for i, (dy, al) in enumerate(((2, 38), (4, 22), (7, 12))):
            p.setOpacity(a)
            p.setBrush(QColor(0, 0, 0, al))
            p.drawRoundedRect(QRectF(left - i * 1.5, top + dy, w + i * 3.0, h + i * 1.5), r + i, r + i)

        # state-colored glow around the pill: strongest with the real loudness
        gr, gg, gb = STATE_COLOR[self._glow_state]
        g = (self._ca["listening"] + self._ca["speaking"]) * (0.25 + 0.75 * min(1.0, self.level * 1.6)) \
            + self._ca["thinking"] * (0.35 + 0.2 * math.sin(self.t * 5)) \
            + self._ca["dictate"] * (0.25 + 0.75 * min(1.0, self.level * 1.6))
        g = max(0.0, min(1.0, g))
        if g > 0.01:
            for i in (3, 2, 1):
                p.setOpacity(a)
                p.setBrush(QColor(gr, gg, gb, int(34 * g * (4 - i) / 3)))
                p.drawRoundedRect(rect.adjusted(-2.0 * i, -2.0 * i, 2.0 * i, 2.0 * i), r + 2.0 * i, r + 2.0 * i)

        aura = self._aura * AURA_STRENGTH
        if aura > 0.01:
            self._paint_aura(p, rect, r, a, aura)
        self._paint_hold_particles(p, rect, a)

        # the pill and its 1 px rim (plus subtle breathing accent sheen when Eyes & Hands is ON)
        p.setOpacity(a)
        p.setPen(QPen(QColor(*theme.border_rgba()), 1.0))
        p.setBrush(QColor(*theme.surface_rgba()))
        p.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), r, r)
        if self._hands_a > 0.01:
            breathe = 0.55 + 0.45 * math.sin(self.t * 2.2)
            acc = theme.color("accent")
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setOpacity(a * self._hands_a)
            p.setPen(QPen(QColor(acc[0], acc[1], acc[2], int(52 + 56 * breathe)), 1.3))
            p.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), r, r)

        # content, crossfaded and clipped to the pill's rounded path
        path = QPainterPath()
        path.addRoundedRect(rect, r, r)
        p.save()
        p.setClipPath(path)
        for state, ca in self._ca.items():
            if ca > 0.01:
                p.setOpacity(a * ca)
                self._draw_content(p, state, content_left, top, content_w, hd)
        if self._card_a > 0.01:
            p.setOpacity(a * self._card_a)
            self._draw_body(p, left, top, w, h, hd)
        if self._pa > 0.01:
            p.setOpacity(a * self._pa)
            self._draw_panel(p, left, top, w, h, hd)
        if snip_ext > 1.5:
            self._draw_merged_snip_slot(p, left, top, snip_ext, hd, a * (1.0 - self._welcome_a))
        p.restore()

        btn_a = a * (1.0 - self._welcome_a)
        if btn_a > 0.01:
            self._draw_button(p, btn_a)
            self._draw_circle_button(p, btn_a)
            self._draw_dictate_button(p, btn_a)
            if snip_ext > 8.0 and self._snip_count > 0:
                self._draw_merged_snip_badge(p, left, top, snip_ext, hd, btn_a)
            self._draw_confirm_blobs(p, btn_a)

    def _paint_welcome_pill(self, p: QPainter, rect: QRectF, r: float, a: float) -> None:
        """HiDPI liquid-glass welcome pill painted into a DPR-scaled offscreen QImage so text stays
        razor-sharp and DestinationOut punches a clean see-through hole with a refractive meniscus rim."""
        wa = a * self._welcome_a
        if wa <= 0.004:
            return
        left, top, w, h = rect.x(), rect.y(), rect.width(), rect.height()
        if w < 8 or h < 8:
            return

        # Faint outer shadow (softens under the cutout so the hole stays crisp and see-through)
        hole_frac = min(1.0, self._cutout_r / max(1.0, float(self.repel_radius)))
        p.setPen(Qt.PenStyle.NoPen)
        for i, (dy, al) in enumerate(((2, 34), (5, 18), (8, 9))):
            p.setOpacity(wa * (1.0 - 0.65 * hole_frac))
            p.setBrush(QColor(0, 0, 0, al))
            p.drawRoundedRect(QRectF(left - i * 1.4, top + dy, w + i * 2.8, h + i * 1.4), r + i, r + i)

        # Reuse HiDPI offscreen buffer & rounded path across frames (eliminates heap/GC churn on rapid transitions)
        dpr = max(1.0, self.devicePixelRatioF())
        pad = 2.0
        ox, oy = left - pad, top - pad
        buf_w = int(math.ceil((w + pad * 2.0) * dpr))
        buf_h = int(math.ceil((h + pad * 2.0) * dpr))
        buf_key = (buf_w, buf_h, dpr)
        if self._welcome_buf is None or self._welcome_buf_key != buf_key:
            self._welcome_buf = QImage(buf_w, buf_h, QImage.Format.Format_ARGB32_Premultiplied)
            self._welcome_buf.setDevicePixelRatio(dpr)
            self._welcome_buf_key = buf_key
        buf = self._welcome_buf
        buf.fill(Qt.GlobalColor.transparent)

        bp = QPainter(buf)
        bp.setRenderHint(QPainter.RenderHint.Antialiasing)
        bp.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        pill_r = QRectF(pad, pad, w, h)
        glass_r = pill_r.adjusted(0.5, 0.5, -0.5, -0.5)
        path_key = (round(w, 1), round(h, 1), round(r, 1), pad)
        if self._welcome_path is None or self._welcome_path_key != path_key:
            gp = QPainterPath()
            gp.addRoundedRect(glass_r, r, r)
            self._welcome_path = gp
            self._welcome_path_key = path_key
        glass_path = self._welcome_path

        sr, sg, sb, _ = theme.surface_rgba()
        ar, ag, ab = theme.color("accent")
        tr, tg, tb = theme.color("text")

        bp.save()
        bp.setClipPath(glass_path)
        bp.setPen(Qt.PenStyle.NoPen)

        # 1. Translucent liquid-glass body (vertical depth gradient using default surface RGB)
        body_grad = QLinearGradient(0.0, glass_r.top(), 0.0, glass_r.bottom())
        body_grad.setColorAt(0.0, QColor(min(255, sr + 14), min(255, sg + 14), min(255, sb + 16), max(0, WELCOME_BG_ALPHA - 24)))
        body_grad.setColorAt(0.55, QColor(sr, sg, sb, WELCOME_BG_ALPHA))
        body_grad.setColorAt(1.0, QColor(max(0, sr - 6), max(0, sg - 6), max(0, sb - 6), min(255, WELCOME_BG_ALPHA + 22)))
        bp.setBrush(QBrush(body_grad))
        bp.drawRect(glass_r)

        # 2. Subsurface caustics (drift at rest, lock onto cursor light on hover)
        drift = math.sin(self.t * 0.45)
        drift2 = math.cos(self.t * 0.35)
        idle_c1 = QPointF(glass_r.center().x() + drift * w * 0.28, glass_r.top() + h * 0.28)
        cur_c1 = QPointF(self._cutout_pos.x() - ox, self._cutout_pos.y() - oy)
        c1 = QPointF(idle_c1.x() + (cur_c1.x() - idle_c1.x()) * hole_frac,
                     idle_c1.y() + (cur_c1.y() - idle_c1.y()) * hole_frac)

        g1 = QRadialGradient(c1, w * 0.45)
        g1.setColorAt(0.0, QColor(ar, ag, ab, 30))
        g1.setColorAt(0.6, QColor(ar, ag, ab, 8))
        g1.setColorAt(1.0, QColor(ar, ag, ab, 0))
        bp.setBrush(QBrush(g1))
        bp.drawRect(glass_r)
        c2 = QPointF(glass_r.center().x() - drift2 * w * 0.26, glass_r.bottom() - h * 0.18)
        g2 = QRadialGradient(c2, w * 0.42)
        g2.setColorAt(0.0, QColor(255, 255, 255, 26))
        g2.setColorAt(0.55, QColor(255, 255, 255, 7))
        g2.setColorAt(1.0, QColor(255, 255, 255, 0))
        bp.setBrush(QBrush(g2))
        bp.drawRect(glass_r)

        # 3. Curved upper liquid meniscus specular highlight
        spec_r = QRectF(glass_r.left() + 3.0, glass_r.top() + 1.2, w - 6.0, h * 0.46)
        spec_grad = QLinearGradient(0.0, spec_r.top(), 0.0, spec_r.bottom())
        spec_grad.setColorAt(0.0, QColor(255, 255, 255, 58))
        spec_grad.setColorAt(0.45, QColor(255, 255, 255, 14))
        spec_grad.setColorAt(1.0, QColor(255, 255, 255, 0))
        bp.setBrush(QBrush(spec_grad))
        bp.drawRoundedRect(spec_r, max(2.0, r - 2.0), max(2.0, r - 2.0))

        # 4. Crisp greeting text OR smooth sweep-up device banner (holds 5s, fades up, restores greeting)
        dy_text = (1.0 - self._welcome_a) * -6.0
        text_r = pill_r.adjusted(0.0, dy_text, 0.0, dy_text)
        bp.setFont(self._font_welcome)
        if self._banner_active and self._banner_text:
            el = time.perf_counter() - self._banner_t0
            t_in, t_hold, t_out = self._banner_in_s, self._banner_hold_s, self._banner_out_s
            ba = self._banner_accent
            if el < t_in:
                u = max(0.0, min(1.0, el / t_in))
                e = 1.0 - (1.0 - u) ** 3
                g_alpha, g_dy = 1.0 - e, -18.0 * e
                b_alpha, b_dy = e, 18.0 * (1.0 - e)
                tint_strength = e
            elif el < t_in + t_hold:
                g_alpha, g_dy = 0.0, -18.0
                b_alpha, b_dy = 1.0, 0.0
                tint_strength = 1.0
            else:
                u = max(0.0, min(1.0, (el - t_in - t_hold) / max(0.05, t_out)))
                e = u * u * (3.0 - 2.0 * u)
                g_alpha, g_dy = e, 18.0 * (1.0 - e)
                b_alpha, b_dy = 1.0 - e, -18.0 * e
                tint_strength = 1.0 - e

            # Contrasting accent wash inside the glass while banner is shown
            if tint_strength > 0.01:
                wash = QLinearGradient(glass_r.left(), glass_r.top(), glass_r.right(), glass_r.bottom())
                wash.setColorAt(0.0, QColor(ba.red(), ba.green(), ba.blue(), int(68 * tint_strength)))
                wash.setColorAt(0.5, QColor(ba.red(), ba.green(), ba.blue(), int(28 * tint_strength)))
                wash.setColorAt(1.0, QColor(ba.red(), ba.green(), ba.blue(), int(54 * tint_strength)))
                bp.setBrush(QBrush(wash))
                bp.setPen(Qt.PenStyle.NoPen)
                bp.drawRect(glass_r)

            if g_alpha > 0.02:
                gr = text_r.translated(0.0, g_dy)
                bp.setPen(QColor(0, 0, 0, int(95 * g_alpha)))
                bp.drawText(gr.translated(0.0, 1.0), Qt.AlignmentFlag.AlignCenter, self._welcome_label)
                bp.setPen(QColor(tr, tg, tb, int(245 * g_alpha)))
                bp.drawText(gr, Qt.AlignmentFlag.AlignCenter, self._welcome_label)
            if b_alpha > 0.02:
                bf = QFont(self._font_welcome)
                if bf.pixelSize() > 0:
                    bf.setPixelSize(max(11, int(bf.pixelSize() * 0.88)))
                else:
                    bf.setPointSizeF(max(9.5, bf.pointSizeF() * 0.88))
                bp.setFont(bf)
                br = text_r.translated(0.0, b_dy).adjusted(14.0, 0.0, -14.0, 0.0)
                shown = bp.fontMetrics().elidedText(self._banner_text, Qt.TextElideMode.ElideRight, int(br.width()))
                bp.setPen(QColor(0, 0, 0, int(115 * b_alpha)))
                bp.drawText(br.translated(0.0, 1.0), Qt.AlignmentFlag.AlignCenter, shown)
                bp.setPen(QColor(min(255, ba.red() + 140), min(255, ba.green() + 140), min(255, ba.blue() + 140), int(252 * b_alpha)))
                bp.drawText(br, Qt.AlignmentFlag.AlignCenter, shown)
        else:
            bp.setPen(QColor(0, 0, 0, 95))
            bp.drawText(text_r.translated(0.0, 1.0), Qt.AlignmentFlag.AlignCenter, self._welcome_label)
            bp.setPen(QColor(tr, tg, tb, 245))
            bp.drawText(text_r, Qt.AlignmentFlag.AlignCenter, self._welcome_label)
        bp.restore()

        # 5. Directional beveled glass rim (tints to contrasting banner color when active)
        if self._banner_active and self._banner_text:
            ba = self._banner_accent
            rim_grad = QLinearGradient(glass_r.topLeft(), glass_r.bottomRight())
            rim_grad.setColorAt(0.0, QColor(ba.red(), ba.green(), ba.blue(), 215))
            rim_grad.setColorAt(0.5, QColor(255, 255, 255, 80))
            rim_grad.setColorAt(1.0, QColor(ba.red(), ba.green(), ba.blue(), 170))
        else:
            rim_grad = QLinearGradient(glass_r.topLeft(), glass_r.bottomRight())
            rim_grad.setColorAt(0.0, QColor(255, 255, 255, min(255, WELCOME_BORDER_ALPHA + 45)))
            rim_grad.setColorAt(0.48, QColor(255, 255, 255, 28))
            rim_grad.setColorAt(1.0, QColor(255, 255, 255, max(0, WELCOME_BORDER_ALPHA - 20)))
        bp.setBrush(Qt.BrushStyle.NoBrush)
        bp.setPen(QPen(QBrush(rim_grad), 1.15))
        bp.drawRoundedRect(glass_r, r, r)

        # Slowly orbiting crystal glint along the rim
        glint_ang = (self.t * 22.0) % 360.0
        glint = QConicalGradient(glass_r.center(), glint_ang)
        glint.setColorAt(0.0, QColor(255, 255, 255, 64))
        glint.setColorAt(0.12, QColor(ar, ag, ab, 36))
        glint.setColorAt(0.28, QColor(255, 255, 255, 0))
        glint.setColorAt(0.88, QColor(255, 255, 255, 0))
        glint.setColorAt(1.0, QColor(255, 255, 255, 64))
        bp.setPen(QPen(QBrush(glint), 1.2))
        bp.drawRoundedRect(glass_r, r, r)

        # 6. Velocity-stretched chromatic meniscus + DestinationOut liquid wake
        if self._cutout_r > 0.5:
            hole_c = QPointF(self._cutout_pos.x() - ox, self._cutout_pos.y() - oy)
            speed = math.hypot(self._cutout_vel.x(), self._cutout_vel.y())
            sx = 1.0 + min(0.42, speed / 950.0)    # stretch along swipe vector
            sy = 1.0 / math.sqrt(sx)               # conserve area like real liquid

            bp.save()
            bp.setClipPath(glass_path)
            bp.translate(hole_c)
            bp.rotate(self._cutout_angle)
            bp.scale(sx, sy)
            bp.setPen(Qt.PenStyle.NoPen)

            meniscus_r = self._cutout_r * 1.15
            # Subtle red / cyan chromatic aberration fringe on the liquid rim
            for dx_c, col_c in ((-1.6, QColor(255, 70, 90, 42)), (1.6, QColor(70, 225, 255, 42))):
                cg = QRadialGradient(QPointF(dx_c, 0.0), meniscus_r)
                cg.setColorAt(0.76, QColor(col_c.red(), col_c.green(), col_c.blue(), 0))
                cg.setColorAt(0.88, col_c)
                cg.setColorAt(1.0, QColor(col_c.red(), col_c.green(), col_c.blue(), 0))
                bp.setBrush(QBrush(cg))
                bp.drawEllipse(QPointF(dx_c, 0.0), meniscus_r, meniscus_r)

            # Main refractive meniscus
            m_grad = QRadialGradient(QPointF(0.0, 0.0), meniscus_r)
            m_grad.setColorAt(0.68, QColor(255, 255, 255, 0))
            m_grad.setColorAt(0.84, QColor(255, 255, 255, 66))
            m_grad.setColorAt(0.93, QColor(ar, ag, ab, 38))
            m_grad.setColorAt(1.0, QColor(255, 255, 255, 0))
            bp.setBrush(QBrush(m_grad))
            bp.drawEllipse(QPointF(0.0, 0.0), meniscus_r, meniscus_r)
            bp.restore()

            # Stretched DestinationOut hole
            bp.save()
            bp.translate(hole_c)
            bp.rotate(self._cutout_angle)
            bp.scale(sx, sy)
            grad = QRadialGradient(QPointF(0.0, 0.0), self._cutout_r)
            grad.setColorAt(0.0, QColor(0, 0, 0, 255))
            grad.setColorAt(0.45, QColor(0, 0, 0, 220))
            grad.setColorAt(1.0, QColor(0, 0, 0, 0))
            bp.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationOut)
            bp.setPen(Qt.PenStyle.NoPen)
            bp.setBrush(QBrush(grad))
            bp.drawEllipse(QPointF(0.0, 0.0), self._cutout_r, self._cutout_r)
            bp.restore()
        bp.end()

        # Stamp the perforated pill buffer onto the widget
        p.setOpacity(wa)
        p.drawImage(QPointF(ox, oy), buf)

        # Draw scattered particles on QPainter(self) AFTER stamping the QImage so they fly outside unclipped
        if hole_frac > 0.01 or any(abs(pt[2] - pt[0]) > 0.25 or abs(pt[3] - pt[1]) > 0.25 for pt in self._w_particles):
            pcx, pcy = WIN_W * 0.5, top + h * 0.5
            txt = theme.color("text")
            acc = theme.color("accent")
            p.setPen(Qt.PenStyle.NoPen)
            for hx, hy, px, py, size, is_accent in self._w_particles:
                disp = math.hypot(px - hx, py - hy)
                if disp < 0.35 and hole_frac < 0.08:
                    continue
                alpha = min(1.0, (disp / 10.0) * 0.85 + hole_frac * 0.15)
                col = acc if is_accent else txt
                p.setOpacity(wa * alpha)
                p.setBrush(QColor(col[0], col[1], col[2], 220 if not is_accent else 200))
                p.drawEllipse(QPointF(pcx + px, pcy + py), size, size)

    def _paint_hold_particles(self, p: QPainter, rect: QRectF, a: float) -> None:
        """Small glowing specks pulled into the island while holding (and bursting outward on toggle-off)."""
        now = time.perf_counter()
        burst_u = None
        if self._burst_t0 is not None:
            burst_u = min(1.0, (now - self._burst_t0) / HOLD_BURST_S)
        prog = self._hold_prog
        if prog <= 0.01 and burst_u is None:
            return
        acc = theme.color("accent")
        txt = theme.color("text")
        cx, cy = rect.center().x(), rect.center().y()
        hw, hh = rect.width() / 2.0, rect.height() / 2.0
        p.setPen(Qt.PenStyle.NoPen)
        for i in range(HOLD_PARTICLES):
            ang = i * (2.0 * math.pi / HOLD_PARTICLES) + 0.37 * (i % 3)
            ca, sa = math.cos(ang), math.sin(ang)
            ex, ey = cx + ca * (hw + 2.0), cy + sa * (hh + 2.0)    # pill rim point
            dist = 24.0 + (i % 4) * 14.0
            sx, sy = ex + ca * dist, ey + sa * dist
            if burst_u is not None:
                t = burst_u if self._burst_dir > 0 else (1.0 - burst_u)
                fade = math.sin(burst_u * math.pi)
                x, y = sx + (ex - sx) * t, sy + (ey - sy) * t
                rad = 2.2 - 0.8 * t
                al = 210 * fade
            else:
                phase = ((i / HOLD_PARTICLES) + prog * 1.45) % 1.0
                ease = phase * phase
                x, y = sx + (ex - sx) * ease, sy + (ey - sy) * ease
                rad = 1.4 + 1.2 * prog * (1.0 - 0.5 * ease)
                al = 185 * prog * math.sin(phase * math.pi)
            col = txt if (i % 4 == 0) else acc
            p.setOpacity(a)
            p.setBrush(QColor(col[0], col[1], col[2], int(max(0, min(255, al)))))
            p.drawEllipse(QPointF(x, y), rad, rad)

    def _paint_aura(self, p: QPainter, rect: QRectF, r: float, a: float, k: float) -> None:
        """A soft ring around the island in the aurora's colors (red, white, deep red), slowly turning. Drawn BEFORE the
        pill body, so only the outer half of each stroke shows."""
        acc, txt = theme.color("accent"), theme.color("text")
        deep = tuple(int(v * 0.45) for v in acc)
        cx, cy = rect.center().x(), rect.center().y()
        spin = (self.t * 40.0) % 360.0
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setOpacity(a)
        for width, alpha in ((9.0, 22), (6.0, 38), (3.5, 70), (1.6, 150)):
            g = QConicalGradient(cx, cy, spin)
            for pos, col in ((0.0, acc), (0.28, txt), (0.5, deep), (0.78, acc), (1.0, acc)):
                g.setColorAt(pos, QColor(col[0], col[1], col[2], int(alpha * k)))
            pen = QPen(QBrush(g), width)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            p.drawRoundedRect(rect, r, r)

    def _button_halo(self, p: QPainter, c: QPointF, rad: float, a: float) -> None:
        """A soft glow behind a button while the hover panel is open."""
        if self._pa < 0.01:
            return
        col = theme.color("accent")
        p.setPen(Qt.PenStyle.NoPen)
        p.setOpacity(a * self._pa)
        for i, al in ((3, 10), (2, 18), (1, 30)):
            p.setBrush(QColor(col[0], col[1], col[2], al))
            p.drawEllipse(c, rad + 2.0 * i, rad + 2.0 * i)

    def _draw_panel(self, p: QPainter, left: float, top: float, w: float, h: float, hd: float) -> None:
        """The hover panel under the header: the last exchange, this month's voice credits (bar), the voice and the model."""
        x = left + CARD_PAD
        tw = w - 2 * CARD_PAD
        if tw < 120:
            return
        y0 = top + hd + 8.0
        muted = QColor(*theme.color("text_muted"))
        bright = QColor(*theme.color("text"))
        left_al = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft
        right_al = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight
        elide = Qt.TextElideMode.ElideRight
        p.setFont(self._font_small)
        if self._last_user or self._last_reply:
            p.setPen(muted)
            p.drawText(QRectF(x, y0, tw, 16.0), left_al, self._fm_small.elidedText(self._last_user, elide, int(tw)))
            p.setPen(bright)
            opt = QTextOption(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
            opt.setWrapMode(QTextOption.WrapMode.WordWrap)
            reply = self._fm_small.elidedText(self._last_reply, elide, int(tw * 2 - 40))
            p.drawText(QRectF(x, y0 + 18.0, tw, 30.0), reply, opt)
        else:
            p.setPen(muted)
            p.drawText(QRectF(x, y0, tw, 48.0), left_al, "Nothing said yet.")
        p.setPen(QPen(QColor(255, 255, 255, 22), 1.0))
        p.drawLine(QPointF(x, y0 + 55.0), QPointF(x + tw, y0 + 55.0))

        used, cap = self._stats
        p.setPen(muted)
        p.drawText(QRectF(x, y0 + 62.0, tw, 16.0), left_al, "Voice credits this month")
        if used is not None:
            p.setPen(bright)
            p.drawText(QRectF(x, y0 + 62.0, tw, 16.0), right_al, f"{used:,.0f} / {cap:,.0f}")
            frac = max(0.0, min(1.0, used / cap)) if cap else 0.0
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(255, 255, 255, 24))
            p.drawRoundedRect(QRectF(x, y0 + 82.0, tw, 4.0), 2.0, 2.0)
            col = theme.color("accent") if frac >= 0.97 else theme.color("warning") if frac >= 0.8 else theme.color("text")
            p.setBrush(QColor(col[0], col[1], col[2], 235 if frac >= 0.8 else 170))
            p.drawRoundedRect(QRectF(x, y0 + 82.0, max(4.0, tw * frac), 4.0), 2.0, 2.0)
            engine = "Kokoro (backup: credits used up)" if used + 40 >= cap else "Voice: ElevenLabs"
        else:
            engine = "Voice: unknown"
        half = tw * 0.62
        p.setPen(muted)
        p.drawText(QRectF(x, y0 + 92.0, half, 16.0), left_al, self._fm_small.elidedText(engine, elide, int(half)))
        if self.model_text:
            p.drawText(QRectF(x + half, y0 + 92.0, tw - half, 16.0), right_al,
                       self._fm_small.elidedText(self.model_text, elide, int(tw - half)))

        # OpenAI spend this month (Costs API), plus what is left if I typed a top-up in .env
        cost = openai_costs.snapshot() if openai_costs is not None else None
        p.setPen(muted)
        p.drawText(QRectF(x, y0 + 114.0, tw, 16.0), left_al, "OpenAI spend this month")
        if cost and cost["spent_month"] is not None:
            text = f"${cost['spent_month']:,.2f}"
            low = False
            if cost["balance"] is not None:
                text += f"   \u00b7   ~${cost['balance']:,.2f} left"
                low = bool(cost["topup"]) and cost["balance"] <= 0.1 * cost["topup"]
            p.setPen(QColor(*theme.color("warning")) if low else bright)
        elif cost and cost["error"]:
            text = self._fm_small.elidedText(cost["error"], elide, int(tw * 0.55))
            p.setPen(muted)
        else:
            text = "loading\u2026" if cost else "unavailable"
            p.setPen(muted)
        p.drawText(QRectF(x, y0 + 114.0, tw, 16.0), right_al, text)

    @staticmethod
    def _draw_aurora_core(p: QPainter, cx: float, cy: float, col: QColor, t: float) -> None:
        """Modern fluid aurora core: breathing luminous orb with counter-drifting halos & harmonic pulse."""
        p.save()
        p.setPen(Qt.PenStyle.NoPen)

        breath = 0.5 + 0.5 * math.sin(t * 2.6)
        acc_rgb = theme.color("accent")
        alt = QColor(*acc_rgb)
        # Ensure the companion lobe always contrasts slightly against the primary thinking color
        if abs(alt.red() - col.red()) + abs(alt.green() - col.green()) + abs(alt.blue() - col.blue()) < 60:
            alt = QColor(min(255, col.red() + 45), max(0, col.green() - 25), min(255, col.blue() + 65))

        # 1. Ambient outer breathing halo
        halo_r = 9.0 + 2.2 * breath
        halo = QRadialGradient(QPointF(cx, cy), halo_r)
        halo.setColorAt(0.0, QColor(col.red(), col.green(), col.blue(), int(72 + 34 * breath)))
        halo.setColorAt(0.55, QColor(alt.red(), alt.green(), alt.blue(), int(32 + 20 * breath)))
        halo.setColorAt(1.0, QColor(col.red(), col.green(), col.blue(), 0))
        p.setBrush(QBrush(halo))
        p.drawEllipse(QPointF(cx, cy), halo_r, halo_r)

        # 2. Two counter-drifting chromatic aurora lobes (organic liquid blend)
        a1 = t * 1.9
        l1x, l1y = cx + math.cos(a1) * 3.1, cy + math.sin(a1 * 1.3) * 2.1
        g1 = QRadialGradient(QPointF(l1x, l1y), 6.2)
        g1.setColorAt(0.0, QColor(col.red(), col.green(), col.blue(), 195))
        g1.setColorAt(0.55, QColor(col.red(), col.green(), col.blue(), 80))
        g1.setColorAt(1.0, QColor(col.red(), col.green(), col.blue(), 0))
        p.setBrush(QBrush(g1))
        p.drawEllipse(QPointF(l1x, l1y), 6.2, 6.2)

        a2 = -t * 1.45 + 2.1
        l2x, l2y = cx + math.cos(a2 * 1.2) * 2.9, cy + math.sin(a2) * 2.3
        g2 = QRadialGradient(QPointF(l2x, l2y), 5.8)
        g2.setColorAt(0.0, QColor(alt.red(), alt.green(), alt.blue(), 185))
        g2.setColorAt(0.55, QColor(alt.red(), alt.green(), alt.blue(), 70))
        g2.setColorAt(1.0, QColor(alt.red(), alt.green(), alt.blue(), 0))
        p.setBrush(QBrush(g2))
        p.drawEllipse(QPointF(l2x, l2y), 5.8, 5.8)

        # 3. Whisper-thin harmonic ripple ring
        phase = (t * 0.72) % 1.0
        ease = 1.0 - (1.0 - phase) ** 2.2
        ring_r = 3.2 + 6.3 * ease
        ring_a = int(115 * (1.0 - phase) ** 1.6)
        if ring_a > 2:
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(col.red(), col.green(), col.blue(), ring_a), 1.15))
            p.drawEllipse(QPointF(cx, cy), ring_r, ring_r)
            p.setPen(Qt.PenStyle.NoPen)

        # 4. Crisp luminous breathing core pearl
        core_r = 2.6 + 0.85 * breath
        core = QRadialGradient(QPointF(cx, cy), core_r)
        core.setColorAt(0.0, QColor(255, 255, 255, 245))
        core.setColorAt(0.45, QColor(min(255, col.red() + 60), min(255, col.green() + 60), min(255, col.blue() + 60), 215))
        core.setColorAt(1.0, QColor(col.red(), col.green(), col.blue(), 0))
        p.setBrush(QBrush(core))
        p.drawEllipse(QPointF(cx, cy), core_r, core_r)

        p.restore()

    def _draw_content(self, p: QPainter, state: str, left: float, top: float, w: float, hd: float) -> None:
        """The header row: indicator + label. `hd` is the header height, so it stays put when the card opens."""
        col = QColor(*STATE_COLOR[state])
        cy = top + hd / 2
        x0 = left + 16.0
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(col)
        if state in ("listening", "speaking", "dictate"):
            max_h = min(22.0, hd - 12.0)
            for i in range(BAR_COUNT):
                bh = 3.0 + (max_h - 3.0) * min(1.0, self._bars[i] * 1.6)
                p.drawRoundedRect(QRectF(x0 + i * (BAR_W + BAR_GAP), cy - bh / 2, BAR_W, bh), 1.5, 1.5)
        elif state == "thinking":
            self._draw_aurora_core(p, x0 + 8.0, cy, col, self.t)
        elif state in ("idle", "paused", "confirm", "circle"):
            p.drawEllipse(QPointF(x0 + 3.0, cy), 3.0, 3.0)

        if state == "notice":
            text = self._fm.elidedText(self._notice_text, Qt.TextElideMode.ElideRight, MAX_NOTICE_TEXT_W)
        else:
            text = self._label_for(state)
        p.setFont(self._font)
        p.setPen(QColor(*theme.color("text_muted" if state == "idle" else "text")))
        p.drawText(QRectF(left + LEAD[state], top, w, hd),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)

    def _draw_body(self, p: QPainter, left: float, top: float, w: float, h: float, hd: float) -> None:
        """The expanded card under the header: my words, Q's reply, tool chips. Already clipped to the pill."""
        x = left + CARD_PAD
        tw = w - 2 * CARD_PAD
        if tw < 40:
            return
        y = top + hd + 8.0
        if self._hint_text and not (self._user_text or self._reply or self._chips):    # circle to search: one line
            p.setPen(QColor(*theme.color("text")))
            p.setFont(self._font_small)
            p.drawText(QRectF(x, y, tw, HINT_BODY_H - 16.0), Qt.AlignmentFlag.AlignCenter, self._hint_text)
            return

        if self._user_text:                                   # my words, dimmed, one line
            p.setPen(QColor(*theme.color("text_muted")))
            p.setFont(self._font_small)
            line = self._fm_small.elidedText(self._user_text, Qt.TextElideMode.ElideRight, int(tw))
            p.drawText(QRectF(x, y, tw, USER_H), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, line)
            y += USER_H + 6.0

        chips_block = CHIP_H + 6.0 if self._chips else 0.0
        y1 = top + h - 12.0 - chips_block                     # bottom of the reply region

        if self._reply and y1 > y + 4.0:                      # Q's reply, lyrics-style line-by-line scroll
            region_h = y1 - y
            region = QRectF(x, y, tw, region_h)
            overflow = self._doc_h > self._reply_cap() + 0.5      # only when the card is really full, not while it grows
            off = self._off_scroll() if overflow else 0.0
            p.save()
            p.setClipRect(region, Qt.ClipOperation.IntersectClip)
            p.translate(x, y - off)
            self._doc.drawContents(p)
            p.restore()
            if overflow:
                sr, sg, sb, sa = theme.surface_rgba()
                p.setPen(Qt.PenStyle.NoPen)
                if off > 0.5:                                 # soft top fade where older lines scroll out
                    top_fade = QLinearGradient(x, y, x, y + 14.0)
                    top_fade.setColorAt(0.0, QColor(sr, sg, sb, sa))
                    top_fade.setColorAt(1.0, QColor(sr, sg, sb, 0))
                    p.setBrush(QBrush(top_fade))
                    p.drawRect(QRectF(x - 2.0, y, tw + 4.0, 14.0))
                if off < self._doc_h - region_h - 0.5:        # soft bottom fade where upcoming lines wait
                    bot_fade = QLinearGradient(x, y1 - 14.0, x, y1)
                    bot_fade.setColorAt(0.0, QColor(sr, sg, sb, 0))
                    bot_fade.setColorAt(1.0, QColor(sr, sg, sb, sa))
                    p.setBrush(QBrush(bot_fade))
                    p.drawRect(QRectF(x - 2.0, y1 - 14.0, tw + 4.0, 14.0))

        if self._chips:                                       # one chip per tool, pinned to the card's bottom
            cx = x
            cy = top + h - 12.0 - CHIP_H
            p.setFont(self._font_chip)
            chips = self._chips[-MAX_CHIPS:]
            asking = [c for c in chips if c["state"] == "ask"]
            if asking:
                chips = asking                                # the pending question gets the whole row: nothing can push it out
            for chip in chips:
                if chip["state"] == "ask":
                    room = int(tw - 29.0)
                    text = f"{chip['text']}   \u00b7   say yes or no"
                else:
                    room = 230
                    text = f"{CHIP_NAMES.get(chip['name'], chip['name'])}  \u00b7  {chip['text']}"
                label = self._fm_chip.elidedText(text, Qt.TextElideMode.ElideRight, room)
                cw = self._fm_chip.horizontalAdvance(label) + 29.0
                if cx + cw > x + tw:
                    break
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(255, 255, 255, 18))
                p.drawRoundedRect(QRectF(cx, cy, cw, CHIP_H), CHIP_H / 2, CHIP_H / 2)
                dot = {"run": "warning", "ask": "warning", "ok": "text", "fail": "accent"}[chip["state"]]
                p.setBrush(QColor(*theme.color(dot)))
                p.drawEllipse(QPointF(cx + 10.0, cy + CHIP_H / 2), 3.0, 3.0)
                p.setPen(QColor(*theme.color("text_muted")))
                p.drawText(QRectF(cx + 19.0, cy, cw - 19.0, CHIP_H),
                           Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, label)
                cx += cw + 6.0

    def _draw_circle_button(self, p: QPainter, a: float) -> None:
        """The circle-to-search button: a ring with a dot (a lens). Dimmed while Q is paused; tinted while the overlay is open."""
        c = self._btn2_center()
        rad = BTN_D / 2 + 1.0 * self._hover2 - (1.0 if self._pressed2 else 0.0) + BUTTON_GROW * self._pa
        self._button_halo(p, c, rad, a)
        p.setOpacity(a * (1.0 if self.listening else 0.35))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, int(16 + 26 * self._hover2 + (22 if self._pressed2 else 0))))
        p.drawEllipse(c, rad, rad)
        if self._circle_open:
            p.setBrush(QColor(*theme.color("accent"), 90))
            p.drawEllipse(c, rad, rad)
        icon = QColor(*theme.color("text"))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(icon, 1.6))
        p.drawEllipse(c, 5.6, 5.6)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(icon)
        p.drawEllipse(c, 1.7, 1.7)

    def _draw_dictate_button(self, p: QPainter, a: float) -> None:
        """The dictation button: a microphone. Tinted with the accent while dictation is on."""
        c = self._btn3_center()
        rad = BTN_D / 2 + 1.0 * self._hover3 - (1.0 if self._pressed3 else 0.0) + BUTTON_GROW * self._pa
        self._button_halo(p, c, rad, a)
        p.setOpacity(a * (0.35 if self._circle_open else 1.0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, int(16 + 26 * self._hover3 + (22 if self._pressed3 else 0))))
        p.drawEllipse(c, rad, rad)
        if self.dictating:
            p.setBrush(QColor(*theme.color("accent"), 120))
            p.drawEllipse(c, rad, rad)
        icon = QColor(*theme.color("text"))
        p.setBrush(icon)
        p.drawRoundedRect(QRectF(c.x() - 2.7, c.y() - 7.0, 5.4, 9.0), 2.7, 2.7)          # the capsule
        holder = QPen(icon, 1.5)
        holder.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(holder)
        p.drawArc(QRectF(c.x() - 5.4, c.y() - 6.0, 10.8, 11.0), 180 * 16, 180 * 16)       # the holder under it
        p.drawLine(QPointF(c.x(), c.y() + 5.0), QPointF(c.x(), c.y() + 7.6))              # the stem
        p.drawLine(QPointF(c.x() - 2.6, c.y() + 7.6), QPointF(c.x() + 2.6, c.y() + 7.6))  # the base

    def _draw_merged_snip_slot(self, p: QPainter, left: float, top: float, snip_ext: float, hd: float, a: float) -> None:
        """Merged left-edge Q-Snip slot inside the Normal-mode pill body (zero separate floating blob)."""
        vis = max(0.0, min(1.0, snip_ext / LEFT_SNIP_ZONE))
        if vis <= 0.04:
            return
        cx = left + snip_ext * 0.52
        cy = top + hd * 0.5
        rad = BTN_D * 0.5 + 1.0 * self._snip_hover - (1.4 if self._snip_pressed else 0.0)
        slot_a = a * (vis ** 1.4) * (0.35 if self._circle_open else 1.0)
        # Subtle divider separating the merged Q-Snip slot from the island status row
        div_x = left + snip_ext + 0.5
        p.setOpacity(a * vis * 0.9)
        p.setPen(QPen(QColor(255, 255, 255, 28), 1.0))
        p.drawLine(QPointF(div_x, top + 8.5), QPointF(div_x, top + hd - 8.5))

        # Subtle circular hover highlight + emerald arrival ripple
        p.setOpacity(slot_a)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, int(12 + 30 * self._snip_hover + (24 if self._snip_pressed else 0))))
        p.drawEllipse(QPointF(cx, cy), rad, rad)

        check_prog = 0.0
        if self._snip_check_t0 is not None:
            check_prog = max(0.0, min(1.0, (time.perf_counter() - self._snip_check_t0) / 1.15))
            ring_u = min(1.0, check_prog / 0.55)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(126, 242, 166, int((1.0 - ring_u) * 200)), 1.7))
            rr = rad + ring_u * 7.5
            p.drawEllipse(QPointF(cx, cy), rr, rr)

        draw_snip_glyph(
            p, cx, cy,
            hover=self._snip_hover,
            check_prog=check_prog,
            alpha=slot_a,
            active=(self._snip_count > 0),
            accent_rgb=tuple(theme.color("success")),
            icon_rgb=tuple(theme.color("text")),
        )

    def _draw_merged_snip_badge(self, p: QPainter, left: float, top: float, snip_ext: float, hd: float, a: float) -> None:
        """Crisp unclipped snip-count pill badge with spring overshoot pop."""
        vis = max(0.0, min(1.0, snip_ext / LEFT_SNIP_ZONE))
        scale = max(0.6, min(1.45, self._snip_badge_pop_s.x))
        cx = left + snip_ext * 0.52 + 8.5
        cy = top + 6.5
        r = 6.9 * scale
        p.save()
        p.setOpacity(a * vis * (0.45 if self._circle_open else 1.0))
        p.setPen(QPen(QColor(14, 15, 20, 235), 1.0))
        p.setBrush(QColor("#F4F4F6"))
        p.drawEllipse(QPointF(cx, cy), r, r)
        f = QFont(self._font_chip)
        f.setPixelSize(max(8, int(round(9 * scale))))
        f.setWeight(QFont.Weight.Bold)
        p.setFont(f)
        p.setPen(QColor("#0B0C10"))
        p.drawText(QRectF(cx - r, cy - r, r * 2.0, r * 2.0), int(Qt.AlignmentFlag.AlignCenter), str(self._snip_count))
        p.restore()

    def _draw_button(self, p: QPainter, a: float) -> None:
        c = self._btn_center()
        rad = BTN_D / 2 + 1.0 * self._hover - (1.0 if self._pressed else 0.0) + BUTTON_GROW * self._pa
        self._button_halo(p, c, rad, a)
        p.setPen(Qt.PenStyle.NoPen)
        p.setOpacity(a)
        p.setBrush(QColor(255, 255, 255, int(16 + 26 * self._hover + (22 if self._pressed else 0))))
        p.drawEllipse(c, rad, rad)
        if self._pm > 0.003:                                   # paused: tint the button with the accent
            p.setBrush(QColor(*theme.color("accent"), int(90 * self._pm)))
            p.drawEllipse(c, rad, rad)
        icon = QColor(*theme.color("text"))
        p.setBrush(icon)
        if self._pm < 0.997:                                   # pause icon: two bars
            p.setOpacity(a * (1.0 - self._pm))
            p.drawRoundedRect(QRectF(c.x() - 5.0, c.y() - 5.0, 3.2, 10.0), 1.2, 1.2)
            p.drawRoundedRect(QRectF(c.x() + 1.8, c.y() - 5.0, 3.2, 10.0), 1.2, 1.2)
        if self._pm > 0.003:                                   # play icon: a triangle
            p.setOpacity(a * self._pm)
            tri = QPainterPath()
            tri.moveTo(c.x() - 3.0, c.y() - 5.5)
            tri.lineTo(c.x() - 3.0, c.y() + 5.5)
            tri.lineTo(c.x() + 5.5, c.y())
            tri.closeSubpath()
            p.drawPath(tri)

    def _draw_confirm_blobs(self, p: QPainter, a: float) -> None:
        """Two independent circles right of the island: green tick (yes) and red cross (no).
        Island-colored backing circle keeps contrast without growing past CONFIRM_BLOB_D;
        faint colored glow shows on hover only."""
        ca = self._confirm_a
        if ca <= 0.01:
            return
        e = 1.0 - (1.0 - ca) ** 2
        slide = (1.0 - e) * -10.0
        scale = 0.72 + 0.28 * e
        alpha = a * e
        c_yes, c_no = self._confirm_blob_centers()
        green = tuple(round(v * 0.95) for v in theme.color("success"))   # 5% darker green
        red = theme.color("accent")
        specs = (
            (c_yes, green, QColor(12, 58, 36), self._hover_yes, self._pressed_yes, True),
            (c_no, red, QColor(86, 16, 16), self._hover_no, self._pressed_no, False),
        )
        surf = QColor(*theme.surface_rgba())
        rim = QColor(*theme.border_rgba())
        for center, fill_rgb, icon_col, hover, pressed, is_tick in specs:
            c = QPointF(center.x() + slide, center.y())
            outer_rad = (CONFIRM_BLOB_D / 2.0) * scale + 2.0 * hover - (1.5 if pressed else 0.0)
            inner_rad = max(1.0, outer_rad - 3.5 * scale)
            p.setPen(Qt.PenStyle.NoPen)
            for dy, sal in ((2.0, 38), (4.0, 22), (7.0, 12)):      # soft shadow matching the pill
                p.setOpacity(alpha)
                p.setBrush(QColor(0, 0, 0, sal))
                p.drawEllipse(QPointF(c.x(), c.y() + dy), outer_rad + 1.0, outer_rad + 1.0)
            if hover > 0.01:                                       # faint green/red glow on hover only
                for i, gal in ((3, 10), (2, 18), (1, 28)):
                    p.setOpacity(alpha)
                    p.setBrush(QColor(fill_rgb[0], fill_rgb[1], fill_rgb[2], int(gal * hover)))
                    p.drawEllipse(c, outer_rad + 2.0 * i, outer_rad + 2.0 * i)
            p.setOpacity(alpha)                                    # island-colored backing circle for contrast
            p.setPen(QPen(rim, 1.0))
            p.setBrush(surf)
            p.drawEllipse(c, outer_rad - 0.5, outer_rad - 0.5)
            p.setPen(Qt.PenStyle.NoPen)                            # inner colored circle
            p.setBrush(QColor(*fill_rgb))
            p.drawEllipse(c, inner_rad, inner_rad)
            if hover > 0.01:                                       # subtle highlight on hover
                p.setBrush(QColor(255, 255, 255, int(24 * hover)))
                p.drawEllipse(c, inner_rad, inner_rad)
            if pressed:                                            # tactile darken on press
                p.setBrush(QColor(0, 0, 0, 32))
                p.drawEllipse(c, inner_rad, inner_rad)
            k = inner_rad / (CONFIRM_BLOB_D / 2.0)                 # scale icon to fit the inset circle
            pen = QPen(icon_col, (2.6 if is_tick else 2.4) * k)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(pen)
            if is_tick:
                tick = QPainterPath()
                tick.moveTo(c.x() - 6.0 * k, c.y() + 0.4 * k)
                tick.lineTo(c.x() - 1.6 * k, c.y() + 4.8 * k)
                tick.lineTo(c.x() + 6.4 * k, c.y() - 4.4 * k)
                p.drawPath(tick)
            else:
                d = 4.9 * k
                p.drawLine(QPointF(c.x() - d, c.y() - d), QPointF(c.x() + d, c.y() + d))
                p.drawLine(QPointF(c.x() + d, c.y() - d), QPointF(c.x() - d, c.y() + d))


if __name__ == "__main__":
    # Demo: states, then a fake exchange with a tool and a long reply, no Q needed.
    from PySide6.QtWidgets import QApplication

    app = QApplication(sys.argv)
    theme.apply(app)
    island = StatusIsland()
    island.listening_changed.connect(lambda on: print("[demo] listening ->", on))
    island.enable_welcome(True)
    island.enter_welcome()            # hover over the pill during the first 5 s to test cutout + scatter

    fake = QTimer()
    fake.timeout.connect(lambda: island.set_level(abs(math.sin(time.perf_counter() * 3)) ** 1.5))
    fake.start(32)
    steps = (
        (5000, lambda: island.on_active_changed(True)),
        (6500, island.show_listening),
        (8500, island.show_thinking),
        (8600, lambda: island.begin_exchange("Open Brave and tell me what the weather is like today")),
        (9300, lambda: island.on_tool_started("open_app")),
        (10200, lambda: island.on_tool_finished("open_app", "Opened brave.")),
        (10800, lambda: island.on_speaking_changed(True)),
        (10900, lambda: island.append_reply("[deadpan] Brave is open.")),
        (12200, lambda: island.append_reply("As for the weather, I have no window, so I suggest you look outside.")),
        (16000, lambda: island.append_reply("Meanwhile, Microsoft is accelerating quantum-safe encryption because AI may soon test today's cryptography, Google shipped new agent tools promising faster work, and everyone is still wondering whether the bill will be worth it.")),
        (28500, lambda: island.append_reply("Do try not to melt, it would make the desk untidy.")),
        (31500, lambda: island.on_speaking_changed(False)),     # the card lingers 3 s, then folds
        (36500, lambda: island.show_notice("Backup voice")),
        (40500, lambda: island.on_active_changed(False)),       # returns to welcome_mode
        (43000, app.quit),
    )
    timers = []                      # keep references, or Qt drops the timers
    for ms, fn in steps:
        t = QTimer(app)
        t.setSingleShot(True)
        t.setTimerType(Qt.TimerType.PreciseTimer)    # the default coarse timer can reorder steps 100 ms apart
        t.timeout.connect(fn)
        t.start(ms)
        timers.append(t)
    sys.exit(app.exec())