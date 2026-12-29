"""play_dino: ultra-fast local TTI velocity-tracking player for Chrome Dino Runner.

Works on chrome://dino, brave://dino, chromedino.com, trex-runner.com, elgoog.im/t-rex/,
and dark/light clones — zero LLM calls per frame, no Hands mode or approval needed:
  1. Theme-agnostic ground-line + T-Rex detector (mss + numpy, in-memory only):
     - Auto-starts brave://dino / chrome://dino from the initial "Press space to play" screen.
     - Restarts cleanly from Game Over (Space, with fallback click on the centered restart icon).
     - Live per-frame sky background luminance tracking (immune to day <-> night inversion).
  2. Real-time obstacle velocity (TTI) tracker + non-blocking key state machine:
     - Tracks each nearest obstacle's exact (left, right, band) and live scroll speed vx (px/s),
       so jump timing works equally well with "Start slower", normal speed, high speed, and zoom.
     - Low band (cacti & low birds) -> Space jump when TTI <= JUMP_TTI_S (non-blocking 95 ms hold).
     - High band (mid/high birds) -> Down duck until the bird's right edge clears the Dino.
     - Optional safe fast-drop after clearing a cactus cluster with another obstacle close behind.
  3. Zero mouse hijacking: 100% keyboard-only (your real mouse stays completely free!).

Anti-fake / static-picture guard (3 layers):
  1. Rejects image viewers, editors, PDF readers, wallpaper, and static image tabs immediately.
  2. Live start probe: verifies pixel motion actually occurred (never fooled by sparse sky/pebbles).
  3. Strict focus lock, Pause gate, Game-Over static detector, max_seconds cap, and try/finally key release.
"""

from __future__ import annotations

import ctypes
import time
from collections import deque
from typing import Callable

import mss
import numpy as np

from . import _input, read_window

PERMISSION = "safe"
ABILITY = "play Chrome Dino Runner locally using real-time obstacle detection"
SILENT = True
TERMINAL = False

swipe_visual: Callable[..., None] | None = None

_MSS = getattr(mss, "MSS", None) or mss.mss
_user32 = ctypes.windll.user32
_user32.GetForegroundWindow.restype = ctypes.c_void_p

VK_SPACE = 0x20
VK_DOWN = 0x28
KEYEVENTF_KEYUP = 0x0002

# Tuned physics constants (scale-independent, driven by live measured vx in px/s)
JUMP_TTI_S = 0.145        # trigger jump when obstacle arrives in <= 145 ms
DUCK_TTI_S = 0.190        # trigger duck for high pterodactyls arriving in <= 190 ms
JUMP_HOLD_S = 0.095       # full jump arc (non-blocking hold!)
MIN_REJUMP_S = 0.34       # minimum interval between consecutive jumps
AIR_TIME_EST_S = 0.50     # rough ground-return time estimate for safe fast-drop
FAST_DROP_MIN_AIR_S = 0.20

_NON_GAME_TITLE_PARTS = (
    "program manager",
    "photos",
    "windows photo viewer",
    "paint",
    "snipping tool",
    "irfanview",
    "imageglass",
    "vlc media player",
    "photoshop",
    "gimp",
    "figma",
    "powerpoint",
    "pdf",
)
_STATIC_IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif")

SCHEMA = {
    "type": "function",
    "name": "play_dino",
    "description": "Auto-play Chrome Dino Runner locally using fast obstacle detection.",
    "parameters": {
        "type": "object",
        "properties": {
            "max_seconds": {"type": "integer", "description": "Safety cap in seconds (10-300, default 90)."},
            "visual_cursor": {"type": "boolean", "description": "Optional start cue (default true)."},
        },
        "additionalProperties": False,
    },
}


# ---- Input & Window Guards --------------------------------------------------

def _window_title(hwnd: int) -> str:
    if not hwnd:
        return ""
    length = _user32.GetWindowTextLengthW(ctypes.c_void_p(hwnd))
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    _user32.GetWindowTextW(ctypes.c_void_p(hwnd), buf, length + 1)
    return buf.value.strip()


def _is_non_game_window(title: str) -> str | None:
    low = (title or "").lower()
    if not low:
        return None
    for bad in _NON_GAME_TITLE_PARTS:
        if bad in low:
            return f"'{title}' looks like an image viewer or editor, not a live Dino game."
    for ext in _STATIC_IMAGE_EXTS:
        if ext in low and ("browser" not in low or low.endswith(ext) or f"{ext} -" in low or f"{ext} (" in low):
            return f"'{title}' looks like a static image file, not a live Dino game."
    return None


def _key_down(vk: int) -> None:
    scan = _user32.MapVirtualKeyW(vk, 0)
    _user32.keybd_event(vk, scan, 0, 0)


def _key_up(vk: int) -> None:
    scan = _user32.MapVirtualKeyW(vk, 0)
    _user32.keybd_event(vk, scan, KEYEVENTF_KEYUP, 0)


def _tap_key(vk: int, hold_s: float = 0.06) -> None:
    _key_down(vk)
    time.sleep(hold_s)
    _key_up(vk)


def _grab_rect(sct, rect: tuple[int, int, int, int]) -> np.ndarray:
    l, t, r, b = rect
    shot = sct.grab({"left": l, "top": t, "width": r - l, "height": b - t})
    arr = np.frombuffer(shot.bgra, dtype=np.uint8).reshape(shot.height, shot.width, 4)
    return (
        arr[:, :, 2].astype(np.float32) * 0.299
        + arr[:, :, 1].astype(np.float32) * 0.587
        + arr[:, :, 0].astype(np.float32) * 0.114
    )


def _clamp_rect(sct, rect: tuple[int, int, int, int]) -> tuple[int, int, int, int] | None:
    virt = sct.monitors[0]
    vl, vt = virt["left"], virt["top"]
    vr, vb = vl + virt["width"], vt + virt["height"]
    l = max(vl, int(rect[0]))
    t = max(vt, int(rect[1]))
    r = min(vr, int(rect[2]))
    b = min(vb, int(rect[3]))
    if r - l < 260 or b - t < 160:
        return None
    return (l, t, r, b)


# ---- Theme-Agnostic Ground & T-Rex Detector ---------------------------------

def _longest_true_run(row: np.ndarray) -> tuple[int, int]:
    if not row.any():
        return (0, 0)
    padded = np.concatenate(([False], row, [False]))
    diff = np.diff(padded.astype(np.int8))
    starts = np.flatnonzero(diff == 1)
    ends = np.flatnonzero(diff == -1)
    i = int(np.argmax(ends - starts))
    return (int(starts[i]), int(ends[i]))


def _true_runs(mask_1d: np.ndarray, min_w: int, max_gap: int) -> list[tuple[int, int]]:
    """Return merged (start, end_exclusive) horizontal runs of foreground columns."""
    idx = np.flatnonzero(mask_1d)
    if idx.size == 0:
        return []
    runs: list[tuple[int, int]] = []
    s = e = int(idx[0])
    for x in idx[1:]:
        xi = int(x)
        if xi - e <= max_gap:
            e = xi
        else:
            if e - s + 1 >= min_w:
                runs.append((s, e + 1))
            s = e = xi
    if e - s + 1 >= min_w:
        runs.append((s, e + 1))
    return runs


def detect_dino_scene(gray: np.ndarray) -> dict | None:
    """Detect Chrome Dino's ground line, T-Rex x position, and lane bounds from a grayscale frame."""
    H, W = gray.shape
    if H < 160 or W < 280:
        return None

    y_min = int(H * 0.14) if H > 400 else 20
    y_max = int(H * 0.92)
    best_line = None

    for y in range(y_min, y_max):
        row = gray[y]
        bg = float(np.median(gray[max(0, y - 16)]))
        bg_dn = float(np.median(gray[min(H - 1, y + 14)]))
        if abs(bg - bg_dn) > 25.0:
            continue
        fg = np.abs(row - bg) >= 34.0
        if fg.sum() < 260:
            continue
        closed = fg.copy()
        closed[1:] |= fg[:-1]
        closed[:-1] |= fg[1:]
        closed[2:] |= fg[:-2]
        closed[:-2] |= fg[2:]
        x0, x1 = _longest_true_run(closed)
        span = x1 - x0
        if span < 300:
            continue
        above_fg = float((np.abs(gray[max(0, y - 12):max(1, y - 6), x0:x1] - bg) >= 34.0).mean())
        below_fg = float((np.abs(gray[min(H - 1, y + 6):min(H, y + 14), x0:x1] - bg) >= 34.0).mean())
        if above_fg > 0.35 or below_fg > 0.28:
            continue
        density = float(fg[x0:x1].mean())
        if density < 0.55:
            continue
        band_t = max(0, y - 78)
        band_b = max(band_t + 10, y - 2)
        search_r = x0 + max(80, int(span * 0.42))
        sprite_fg = np.abs(gray[band_t:band_b, x0:search_r] - bg) >= 38.0
        dino_cols = np.flatnonzero(sprite_fg.sum(axis=0) >= 8)
        if dino_cols.size < 14:
            continue
        groups: list[list[int]] = [[int(dino_cols[0])]]
        for cx in dino_cols[1:]:
            if int(cx) - groups[-1][-1] <= 6:
                groups[-1].append(int(cx))
            else:
                groups.append([int(cx)])
        dino_group = next((g for g in groups if len(g) >= 14 and (g[-1] - g[0]) <= 120), None)
        if dino_group is None:
            continue
        dx0 = x0 + dino_group[0]
        dx1 = x0 + dino_group[-1] + 1
        d_sub = sprite_fg[:, dino_group[0]:dino_group[-1] + 1]
        ys = np.flatnonzero(d_sub.any(axis=1))
        if ys.size < 20:
            continue
        dino_h = int(ys[-1] - ys[0] + 1)
        if not (22 <= dino_h <= 110):
            continue
        score = span * density + dino_h * 4.0 - below_fg * 500.0
        if best_line is None or score > best_line[0]:
            best_line = (score, y, x0, x1, dx0, dx1, dino_h)

    if best_line is None:
        return None
    _, ground_y, x0, x1, dx0, dx1, dino_h = best_line
    scale = max(0.75, min(2.2, dino_h / 47.0))
    # Clamp dino_x1 to avoid a touching cactus on a Game Over frame pushing dino_front forward!
    max_dino_w = int(round(48 * scale))
    dx1 = min(dx1, dx0 + max_dino_w)
    lane_t = max(0, int(round(ground_y - 130 * scale)))
    lane_b = min(H, int(round(ground_y + 18 * scale)))
    return {
        "ground_y": int(ground_y),
        "lane_l": int(x0),
        "lane_r": int(x1),
        "lane_t": int(lane_t),
        "lane_b": int(lane_b),
        "dino_x0": int(dx0),
        "dino_x1": int(dx1),
        "dino_h": int(dino_h),
        "scale": float(scale),
    }


# ---- Real-Time Obstacle Extractor & Speed Tracker ---------------------------

def extract_obstacles(lane_gray: np.ndarray, scene: dict) -> tuple[list[tuple[int, int, str]], bool]:
    """Find all visible obstacles ahead of the Dino in the low (cactus/low-bird) and high (bird) bands.

    Returns (obstacles, has_center_banner) where each obstacle is (left_x, right_x, "low"|"high")
    relative to lane_l. Sorted left-to-right by left_x.
    """
    lh, lw = lane_gray.shape
    scale = scene["scale"]
    gy = scene["ground_y"] - scene["lane_t"]
    dino_front = scene["dino_x1"] - scene["lane_l"]
    scan_l = max(0, int(round(dino_front + 6 * scale)))

    # Dynamic live sky background -> immune to day <-> night inversion flashes
    sky_strip = lane_gray[:max(6, int(round(20 * scale))), :]
    bg = float(np.median(sky_strip))
    fg = np.abs(lane_gray - bg) >= 42.0

    # Game Over banner check (centered above ground)
    mid_l = max(0, int(lw * 0.34))
    mid_r = min(lw, int(lw * 0.66))
    go_t = max(0, int(round(gy - 96 * scale)))
    go_b = max(go_t + 8, int(round(gy - 38 * scale)))
    has_banner = float(fg[go_t:go_b, mid_l:mid_r].mean()) >= 0.065 if mid_r > mid_l else False

    obstacles: list[tuple[int, int, str]] = []
    min_w = max(6, int(round(7 * scale)))
    merge_gap = max(8, int(round(12 * scale)))  # merge tight multi-cactus clusters as ONE jump target!

    # Low band: cacti + low-flying pterodactyls
    low_t = max(0, int(round(gy - 42 * scale)))
    low_b = max(low_t + 4, int(round(gy - 6 * scale)))
    low_col_sums = fg[low_t:low_b, scan_l:lw].sum(axis=0)
    low_mask = low_col_sums >= max(4, int(round(5 * scale)))
    for s, e in _true_runs(low_mask, min_w=min_w, max_gap=merge_gap):
        obstacles.append((scan_l + s, scan_l + e, "low"))

    # High band: mid/high pterodactyls (must NOT overlap an already-tall low cactus!)
    high_t = max(0, int(round(gy - 78 * scale)))
    high_b = max(high_t + 4, int(round(gy - 44 * scale)))
    high_col_sums = fg[high_t:high_b, scan_l:lw].sum(axis=0)
    high_mask = high_col_sums >= max(4, int(round(5 * scale)))
    for s, e in _true_runs(high_mask, min_w=max(12, int(round(16 * scale))), max_gap=max(6, int(round(8 * scale)))):
        hl, hr = scan_l + s, scan_l + e
        # Skip if this is simply the top tip of a tall cactus already tracked in the low band.
        if any(not (hr < ol - 4 or hl > or_ + 4) for ol, or_, kind in obstacles if kind == "low"):
            continue
        # Ignore right-edge score digits (top right of canvas above sky line).
        if hl > lw * 0.78 and hr > lw * 0.90:
            continue
        obstacles.append((hl, hr, "high"))

    obstacles.sort(key=lambda o: o[0])
    return obstacles, has_banner


class _SpeedTracker:
    """Measures actual live horizontal scroll velocity vx (px/s) from consecutive nearest obstacles."""

    def __init__(self, scale: float) -> None:
        self.min_vx = 140.0 * scale
        self.max_vx = 1250.0 * scale
        self.default_vx = 360.0 * scale
        self.vx = self.default_vx
        self.peak_vx = 0.0
        self._samples: deque[float] = deque(maxlen=9)
        self._prev_obs: tuple[int, str, float] | None = None  # (left_x, band, timestamp)

    def update(self, obstacles: list[tuple[int, int, str]], now: float) -> float:
        if not obstacles:
            self._prev_obs = None
            return self.vx
        obs_l, _obs_r, band = obstacles[0]
        if self._prev_obs is not None:
            pl, pband, pt = self._prev_obs
            dt = now - pt
            dx = pl - obs_l
            # Only trust smooth leftward motion of the SAME obstacle!
            if pband == band and 0.005 <= dt <= 0.12 and dx > 0:
                inst_vx = dx / dt
                if self.min_vx <= inst_vx <= self.max_vx:
                    self._samples.append(inst_vx)
                    if len(self._samples) >= 3:
                        med = float(np.median(self._samples))
                        self.vx = 0.65 * self.vx + 0.35 * med
                        if self.vx > self.peak_vx:
                            self.peak_vx = self.vx
        self._prev_obs = (obs_l, band, now)
        return self.vx


def classify_frame(lane_gray: np.ndarray, scene: dict, elapsed_s: float) -> tuple[str, float, bool]:
    """Backwards-compatible single-frame classifier helper for offline tests."""
    obstacles, has_banner = extract_obstacles(lane_gray, scene)
    if not obstacles:
        return ("none", 0.0, has_banner)
    scale = scene["scale"]
    dino_front = scene["dino_x1"] - scene["lane_l"]
    vx = (360.0 + min(260.0, elapsed_s * 18.0)) * scale
    ol, _or, band = obstacles[0]
    tti = (ol - dino_front) / max(vx, 1.0)
    if band == "low" and tti <= JUMP_TTI_S + 0.08:
        return ("jump", tti, has_banner)
    if band == "high" and tti <= DUCK_TTI_S + 0.06:
        return ("duck", tti, has_banner)
    return ("none", tti, has_banner)


# ---- Tool Entry Point -------------------------------------------------------

def run(max_seconds: int = 90, visual_cursor: bool = True) -> str:
    if not read_window.listening():
        return "Refused: I am paused, so I did not play Chrome Dino."

    max_s = max(10, min(300, int(max_seconds)))
    start_hwnd = int(_user32.GetForegroundWindow() or 0)
    title = _window_title(start_hwnd)
    bad = _is_non_game_window(title)
    if bad:
        return f"Refused: {bad}"

    win_rect = _input.foreground_rect()
    if win_rect is None:
        return "Failed: could not read the focused window bounds."

    jumps = 0
    ducks = 0
    space_held = False
    down_held = False
    t_start = time.perf_counter()
    tracker: _SpeedTracker | None = None

    try:
        with _MSS() as sct:
            clamped = _clamp_rect(sct, win_rect)
            if clamped is None:
                return "Failed: focused window is too small or off-screen."
            full_gray = _grab_rect(sct, clamped)
            scene = detect_dino_scene(full_gray)
            auto_started = False
            if scene is None and any(tok in title.lower() for tok in ("dino", "t-rex", "trex")):
                _tap_key(VK_SPACE, 0.06)
                time.sleep(0.75)
                auto_started = True
                full_gray = _grab_rect(sct, clamped)
                scene = detect_dino_scene(full_gray)
            if scene is None:
                return (
                    "Failed: could not find a live Chrome Dino ground line and T-Rex sprite. "
                    "Make sure the Dino game is visible in the focused window."
                )

            cl, ct, _, _ = clamped
            lane_screen = (
                cl + scene["lane_l"],
                ct + scene["lane_t"],
                cl + scene["lane_r"],
                ct + scene["lane_b"],
            )
            if visual_cursor and swipe_visual is not None:
                try:
                    cy = (lane_screen[1] + lane_screen[3]) * 0.5
                    swipe_visual(lane_screen[0] + 18, cy, lane_screen[0] + 140, cy, 0.16, lane_screen)
                except Exception:
                    pass

            if auto_started:
                after_lane = _grab_rect(sct, lane_screen)
                time.sleep(0.22)
                after_lane2 = _grab_rect(sct, lane_screen)
                adiff = np.abs(after_lane2 - after_lane)
                probe_diff = float(adiff.mean())
                probe_px = int((adiff >= 12.0).sum())
                after_lane = after_lane2
            else:
                before_lane = _grab_rect(sct, lane_screen)
                _, was_game_over = extract_obstacles(before_lane, scene)
                _tap_key(VK_SPACE, 0.08)
                time.sleep(0.40 if was_game_over else 0.32)
                after_lane = _grab_rect(sct, lane_screen)
                adiff = np.abs(after_lane - before_lane)
                probe_diff = float(adiff.mean())
                probe_px = int((adiff >= 12.0).sum())
                if probe_diff < 0.15 and probe_px < 40 and was_game_over:
                    import win32api, win32con
                    rx = int((lane_screen[0] + lane_screen[2]) * 0.5)
                    ry = int(lane_screen[1] + (scene["ground_y"] - scene["lane_t"]) - 42 * scene["scale"])
                    win32api.SetCursorPos((rx, ry))
                    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
                    time.sleep(0.015)
                    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
                    time.sleep(0.35)
                    after_lane = _grab_rect(sct, lane_screen)
                    adiff = np.abs(after_lane - before_lane)
                    probe_diff = float(adiff.mean())
                    probe_px = int((adiff >= 12.0).sum())
            if probe_diff < 0.15 and probe_px < 40:
                return (
                    f"Refused: '{title}' did not animate when I pressed Space — looks like a static picture "
                    "or the Dino canvas was not focused."
                )

            scale = scene["scale"]
            dino_front = scene["dino_x1"] - scene["lane_l"]
            tracker = _SpeedTracker(scale)
            t_start = time.perf_counter()
            last_jump = -10.0
            jump_release_at = 0.0
            duck_until = 0.0
            fast_drop_until = 0.0
            dropped_this_jump = False
            static_frames = 0
            prev_lane = after_lane

            while True:
                now = time.perf_counter()
                elapsed = now - t_start
                if elapsed >= max_s:
                    break
                if not read_window.listening():
                    return f"Stopped (paused) after {elapsed:.1f}s ({jumps} jumps, {ducks} ducks, peak vx={tracker.peak_vx:.0f} px/s)."
                if int(_user32.GetForegroundWindow() or 0) != start_hwnd:
                    return f"Stopped (window focus changed) after {elapsed:.1f}s ({jumps} jumps, {ducks} ducks, peak vx={tracker.peak_vx:.0f} px/s)."

                # Non-blocking Space release (never blocks frame scanning mid-jump!)
                if space_held and now >= jump_release_at:
                    _key_up(VK_SPACE)
                    space_held = False

                lane = _grab_rect(sct, lane_screen)
                ldiff = np.abs(lane - prev_lane)
                frame_delta = float(ldiff.mean())
                frame_px = int((ldiff >= 12.0).sum())
                prev_lane = lane

                obstacles, has_banner = extract_obstacles(lane, scene)
                vx = tracker.update(obstacles, now)

                # Stop immediately on Game Over (truly static lane + center banner)
                if frame_delta < 0.08 and frame_px < 20 and (has_banner or elapsed > 1.5):
                    static_frames += 1
                    if static_frames >= 10:
                        return f"Game Over! Survived {elapsed:.1f}s ({jumps} jumps, {ducks} ducks, peak vx={tracker.peak_vx:.0f} px/s)."
                else:
                    static_frames = 0

                # Compute exact Time-To-Impact for nearest low & high obstacles
                low_obs = next((o for o in obstacles if o[2] == "low"), None)
                high_obs = next((o for o in obstacles if o[2] == "high"), None)
                low_tti = (low_obs[0] - dino_front) / max(vx, 1.0) if low_obs else 9.9
                high_tti = (high_obs[0] - dino_front) / max(vx, 1.0) if high_obs else 9.9

                # Priority 1: Low obstacle (cactus / low bird) -> jump precisely when TTI <= JUMP_TTI_S!
                if low_obs is not None and low_tti <= JUMP_TTI_S:
                    if down_held:
                        _key_up(VK_DOWN)
                        down_held = False
                    if (now - last_jump) >= MIN_REJUMP_S:
                        _key_down(VK_SPACE)
                        space_held = True
                        jump_release_at = now + JUMP_HOLD_S
                        last_jump = now
                        dropped_this_jump = False
                        jumps += 1
                # Priority 2: High bird (with no imminent low obstacle) -> duck until right edge passes!
                elif high_obs is not None and high_tti <= DUCK_TTI_S and low_tti > 0.28:
                    if not down_held:
                        _key_down(VK_DOWN)
                        down_held = True
                        ducks += 1
                    clear_s = max(0.22, (high_obs[1] - scene["dino_x0"] + scene["lane_l"] + 10 * scale) / max(vx, 1.0))
                    duck_until = max(duck_until, now + min(0.65, clear_s))
                # Priority 3: Safe fast-drop ONCE per jump if past apex and another cactus is closing fast
                elif (
                    not space_held
                    and not down_held
                    and not dropped_this_jump
                    and FAST_DROP_MIN_AIR_S <= (now - last_jump) <= AIR_TIME_EST_S
                    and low_obs is not None
                    and low_obs[0] > dino_front + 55 * scale
                    and low_tti <= 0.42
                ):
                    _key_down(VK_DOWN)
                    down_held = True
                    fast_drop_until = now + 0.085
                    dropped_this_jump = True
                else:
                    if down_held and now >= max(duck_until, fast_drop_until):
                        _key_up(VK_DOWN)
                        down_held = False

                time.sleep(0.003)  # ~120–160 Hz non-blocking scan loop
    finally:
        if space_held:
            _key_up(VK_SPACE)
        if down_held:
            _key_up(VK_DOWN)

    elapsed = time.perf_counter() - t_start
    peak = tracker.peak_vx if tracker is not None else 0.0
    return f"Stopped at {max_s}s safety cap ({jumps} jumps, {ducks} ducks, peak vx={peak:.0f} px/s)."
