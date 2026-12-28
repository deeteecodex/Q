"""play_wordle: local, pure-Python Shannon information-entropy solver for Wordle (browser OR desktop app).

Works on NYT Wordle (light, dark, and colorblind modes), Wordle Unlimited, clones, and desktop apps:
  1. Exact base-3 duplicate-aware feedback scoring + Shannon entropy optimizer (starts with 'slate' on an
     empty board — 0 LLM calls, 0 vision calls on a fresh game).
  2. Theme-agnostic local 6x5 square-grid detector (mss + numpy, in-memory only) with corner-strip median
     sampling so centered letters never skew tile color classification (green/yellow/gray + colorblind orange/blue).
  3. Mid-game resume: if rows are already colored, runs ONE vision.ask() call on just the filled rows to
     read the already-typed letters, filters the candidate pool, and finishes the game locally.
  4. Invalid-word recovery: if a clone rejects a guess (row doesn't flip), backspaces 5 times and tries the next word.

Anti-fake / static-picture guard (3 layers):
  1. Rejects image viewers, editors, PDF readers, desktop wallpaper, and static image tabs immediately.
  2. Live probe verification: checks that submitting the first guess actually flips all 5 tiles into colored feedback.
  3. Strict focus lock & Pause gate: checks read_window.listening() and GetForegroundWindow() == start_hwnd before
     every guess and poll.
"""

from __future__ import annotations

import colorsys
import ctypes
import io
import json
import math
import re
import time
from collections import Counter
from typing import Callable

import mss
import numpy as np
from PIL import Image

from . import _input, read_window
from .wordle_words import ALL_GUESSES, SOLUTIONS

PERMISSION = "safe"
ABILITY = "play and solve a live Wordle game locally using an information-entropy solver"
SILENT = True
TERMINAL = False

# main.py wires this to ghost.swipe_async(x0, y0, x1, y1, dur_s, bounds_rect) — non-blocking visual cue only.
swipe_visual: Callable[..., None] | None = None

_MSS = getattr(mss, "MSS", None) or mss.mss
_user32 = ctypes.windll.user32
_user32.GetForegroundWindow.restype = ctypes.c_void_p

OPENER = "slate"  # universally accepted across NYT + clones, top-tier entropy (~5.87 bits)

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
_JSON_ARR_RE = re.compile(r"\[[^\]]*\]", re.DOTALL)
_JSON_OBJ_RE = re.compile(r"\{[^{}]*\}")
_WORD_RE = re.compile(r"\b[A-Za-z]{5}\b")

# ---- Entropy Solver (100% local pure Python) --------------------------------

_POW3 = (1, 3, 9, 27, 81)
WIN_PATTERN = 2 + 2 * 3 + 2 * 9 + 2 * 27 + 2 * 81  # 242 == (2, 2, 2, 2, 2)


def score_guess(guess: str, answer: str) -> int:
    """Exact Wordle feedback encoded as base-3 int 0..242 (0=gray, 1=yellow, 2=green)."""
    res = [0, 0, 0, 0, 0]
    counts: dict[str, int] = {}
    for i in range(5):
        a = answer[i]
        if guess[i] == a:
            res[i] = 2
        else:
            counts[a] = counts.get(a, 0) + 1
    for i in range(5):
        if res[i] == 0:
            g = guess[i]
            rem = counts.get(g, 0)
            if rem > 0:
                res[i] = 1
                counts[g] = rem - 1
    return res[0] + res[1] * 3 + res[2] * 9 + res[3] * 27 + res[4] * 81


def pattern_to_str(pat: int) -> str:
    chars = []
    for _ in range(5):
        d = pat % 3
        chars.append("G" if d == 2 else ("Y" if d == 1 else "."))
        pat //= 3
    return "".join(chars)


def tuple_to_pattern(tiles: tuple[int, int, int, int, int]) -> int:
    return sum(tiles[i] * _POW3[i] for i in range(5))


def filter_candidates(candidates: list[str], guess: str, pattern: int) -> list[str]:
    return [w for w in candidates if score_guess(guess, w) == pattern]


def entropy_of(guess: str, candidates: list[str]) -> float:
    n = len(candidates)
    if n <= 1:
        return 0.0
    bins: dict[int, int] = {}
    for ans in candidates:
        p = score_guess(guess, ans)
        bins[p] = bins.get(p, 0) + 1
    ent = 0.0
    for c in bins.values():
        prob = c / n
        ent -= prob * math.log2(prob)
    return ent


def best_guess(
    candidates: list[str],
    banned: set[str] | None = None,
    row_idx: int = 0,
    guesses_left: int = 6,
) -> str:
    """Pick the highest Shannon-entropy guess. Uses OPENER on an empty board."""
    banned = banned or set()
    live_cands = [w for w in candidates if w not in banned]
    if row_idx == 0 and OPENER not in banned:
        return OPENER
    if not live_cands:
        # Fallback if a clone's answer isn't in our offline word list
        pool = [w for w in ALL_GUESSES if w not in banned]
        return pool[0] if pool else OPENER
    if len(live_cands) <= 2 or guesses_left <= 1:
        return live_cands[0]

    cand_set = set(live_cands)
    # When candidates are small (<= 60) and we have room, include strategic probe words to bust _ATCH/_IGHT traps.
    if len(live_cands) <= 60 and guesses_left >= 2:
        # Fast pre-filter probes by distinct letters present in varying positions of candidates
        pos_sets = [set(w[i] for w in live_cands) for i in range(5)]
        varying = set().union(*(s for s in pos_sets if len(s) > 1))
        scored_probes = sorted(
            (w for w in ALL_GUESSES if w not in banned and w not in cand_set),
            key=lambda w: len(set(w) & varying),
            reverse=True,
        )[:250]
        pool = live_cands + scored_probes
    elif len(live_cands) <= 220:
        pool = live_cands
    else:
        # Very fast top-220 letter-frequency shortlist for large pools
        freq = Counter(ch for w in live_cands for ch in set(w))
        pool = sorted(live_cands, key=lambda w: sum(freq[c] for c in set(w)), reverse=True)[:220]

    best_w = live_cands[0]
    best_s = -1.0
    for w in pool:
        s = entropy_of(w, live_cands)
        if w in cand_set:
            s += 1e-4  # prefer possible answers on exact entropy ties
        if s > best_s:
            best_s = s
            best_w = w
    return best_w


# ---- Screen Capture & Theme-Agnostic 6x5 Board Detector ---------------------

def _window_title(hwnd: int) -> str:
    n = _user32.GetWindowTextLengthW(hwnd)
    if n <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(n + 1)
    _user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value.strip()


def _is_non_game_window(title: str) -> str | None:
    low = (title or "").lower()
    if not low:
        return "no focused window detected."
    for bad in _NON_GAME_TITLE_PARTS:
        if bad in low:
            return f"'{title}' looks like a viewer/editor or wallpaper, not a live Wordle game."
    for ext in _STATIC_IMAGE_EXTS:
        if ext in low:
            return f"'{title}' looks like a static image file, not a live Wordle game."
    return None


def _grab_window_rgb(rect: tuple[int, int, int, int]) -> tuple[np.ndarray, tuple[int, int, int, int]]:
    l, t, r, b = rect
    with _MSS() as sct:
        mon = sct.monitors[1]
        ml, mt = int(mon["left"]), int(mon["top"])
        mr, mb = ml + int(mon["width"]), mt + int(mon["height"])
        cl, ct, cr, cb = max(ml, l), max(mt, t), min(mr, r), min(mb, b)
        if cr - cl < 180 or cb - ct < 200:
            raise ValueError("focused window is too small to contain a Wordle board.")
        shot = sct.grab({"left": cl, "top": ct, "width": cr - cl, "height": cb - ct})
    arr = np.frombuffer(shot.bgra, dtype=np.uint8).reshape(shot.height, shot.width, 4)[:, :, [2, 1, 0]]
    return arr.copy(), (cl, ct, cr, cb)


def _find_runs_1d(mask: np.ndarray, min_len: int = 24, max_gap: int = 3) -> list[tuple[int, int]]:
    """Find contiguous True spans allowing tiny `max_gap` holes (e.g. anti-aliased thin borders)."""
    idx = np.flatnonzero(mask)
    if len(idx) == 0:
        return []
    runs: list[tuple[int, int]] = []
    start = prev = int(idx[0])
    for v in idx[1:]:
        iv = int(v)
        if iv - prev <= max_gap + 1:
            prev = iv
        else:
            if prev - start + 1 >= min_len:
                runs.append((start, prev + 1))
            start = prev = iv
    if prev - start + 1 >= min_len:
        runs.append((start, prev + 1))
    return runs


def _edge_lines(mask: np.ndarray, axis_len: int, frac: float = 0.35, min_len: int = 1) -> list[tuple[int, int]]:
    """Find contiguous 1D spans where at least `frac` of the cross-axis matches `mask`."""
    den = mask.mean(axis=1) if mask.ndim == 2 else mask
    return _find_runs_1d(den >= frac, min_len=min_len, max_gap=1)


def _pair_edge_spans(edges: list[tuple[int, int]], expected: int, min_cell: int = 26) -> tuple[int, int, float] | None:
    """From detected thin border lines (each a (start, end) span), find `expected` evenly spaced cells.
    Returns (outer_start, outer_end, cell_size) or None."""
    centers = [(a + b) * 0.5 for a, b in edges]
    m = len(centers)
    if m < expected + 1:
        return None
    # Each cell has a left/top border and right/bottom border; adjacent cells have a gap or share a border.
    # For 5 tiles -> 10 borders (with gaps) OR 6 borders (touching). Check every contiguous slice of 2*expected!
    best = None
    best_err = float("inf")
    if m >= 2 * expected:
        for i in range(m - 2 * expected + 1):
            sl = edges[i:i + 2 * expected]
            cells = [((sl[2 * k][0] + sl[2 * k][1]) * 0.5, (sl[2 * k + 1][0] + sl[2 * k + 1][1]) * 0.5) for k in range(expected)]
            sizes = [c1 - c0 for c0, c1 in cells]
            s_med = float(np.median(sizes))
            if s_med < min_cell or max(abs(s - s_med) for s in sizes) > max(4.0, s_med * 0.16):
                continue
            gaps = [cells[k + 1][0] - cells[k][1] for k in range(expected - 1)]
            if any(g < -3.0 or g > s_med * 0.45 for g in gaps):
                continue
            g_med = float(np.median(gaps))
            if max(abs(g - g_med) for g in gaps) > max(4.0, s_med * 0.16):
                continue
            err = sum(abs(s - s_med) for s in sizes) + sum(abs(g - g_med) for g in gaps)
            if err < best_err:
                best_err = err
                best = (sl[0][0], sl[-1][1], s_med)
    if best is None and m >= expected + 1:
        # Touching grid (no gaps) fallback
        for i in range(m - expected):
            sl = edges[i:i + expected + 1]
            cs = [(a + b) * 0.5 for a, b in sl]
            sizes = [cs[k + 1] - cs[k] for k in range(expected)]
            s_med = float(np.median(sizes))
            if s_med < min_cell or max(abs(s - s_med) for s in sizes) > max(4.0, s_med * 0.16):
                continue
            err = sum(abs(s - s_med) for s in sizes)
            if err < best_err:
                best_err = err
                best = (sl[0][0], sl[-1][1], s_med)
    return best


def _detect_wordle_grid(img: np.ndarray) -> tuple[int, int, int, int] | None:
    """Detect a 6x5 Wordle grid box (left, top, right, bottom) inside img (RGB uint8) in <15 ms.
    Works on light mode, dark mode, high-contrast/colorblind mode, fresh empty boards, and mid-game boards."""
    H, W, _ = img.shape
    f = img.astype(np.float32)

    # Sharp orthogonal border gradients catch BOTH empty thin-bordered tiles AND solid colored tiles!
    gx = np.abs(np.diff(f, axis=1, prepend=f[:, :1])).max(axis=2) >= 12.0   # vertical borders (left/right of tiles)
    gy = np.abs(np.diff(f, axis=0, prepend=f[:1, :])).max(axis=2) >= 12.0   # horizontal borders (top/bottom of tiles)

    best_score = -1e9
    best_box: tuple[int, int, int, int] | None = None

    # First pass: locate the 5-column horizontal span via vertical tile borders in the main board band.
    for frac_t, frac_b in ((0.10, 0.80), (0.06, 0.90), (0.14, 0.70)):
        yt, yb = int(H * frac_t), int(H * frac_b)
        if yb - yt < 180:
            continue
        col_den = gx[yt:yb, :].mean(axis=0)
        for v_thresh in (0.35, 0.25, 0.18):
            v_edges = _find_runs_1d(col_den >= v_thresh, min_len=1, max_gap=1)
            # Filter out wide solid chunks (keep thin border lines <= 8px)
            v_thin = [e for e in v_edges if e[1] - e[0] <= 8]
            x_res = _pair_edge_spans(v_thin, expected=5, min_cell=26)
            if x_res is None:
                continue
            xl, xr, cw_est = x_res
            bw = xr - xl
            if bw < 150 or bw > min(W * 0.78, H * 0.90):
                continue
            # Inside [xl:xr], find the 6-row vertical span via horizontal tile borders!
            row_den = gy[yt:yb, xl:xr].mean(axis=1)
            for h_thresh in (0.45, 0.30, 0.20):
                h_edges = _find_runs_1d(row_den >= h_thresh, min_len=1, max_gap=1)
                h_thin = [e for e in h_edges if e[1] - e[0] <= 8]
                y_res = _pair_edge_spans(h_thin, expected=6, min_cell=26)
                if y_res is None:
                    continue
                by0, by1, ch_est = yt + y_res[0], yt + y_res[1], y_res[2]
                bh = by1 - by0
                aspect = bw / max(1.0, bh)
                cell_ratio = cw_est / max(1.0, ch_est)
                if not (0.72 <= aspect <= 0.96) or not (0.85 <= cell_ratio <= 1.18):
                    continue
                # Score favors exact 5:6 aspect, near-square cells, horizontal centering, and clear size.
                score = (
                    -abs(aspect - (5.0 / 6.0)) * 220.0
                    -abs(cell_ratio - 1.0) * 180.0
                    -abs((xl + xr) * 0.5 - W * 0.5) / W * 25.0
                    + bh * 0.03
                )
                if score > best_score:
                    best_score = score
                    best_box = (xl, by0, xr, by1)
            if best_box is not None:
                break
        if best_box is not None:
            break
    return best_box


def _vision_find_board(img: np.ndarray) -> tuple[int, int, int, int] | None:
    """One-shot vision calibration fallback only when the local detector misses a custom Wordle theme."""
    try:
        import vision
        pil = Image.fromarray(img)
        jpeg = vision._to_jpeg(pil, 1024)
        ans = vision.ask(
            jpeg,
            "Locate the 6-row by 5-column Wordle letter grid in this window. "
            "Reply ONLY with JSON: {\"left\":0-1000,\"top\":0-1000,\"right\":0-1000,\"bottom\":0-1000} "
            "in normalized 0..1000 coordinates of the grid edges, or {\"found\":false} if there is no Wordle grid.",
            detail="low",
        )
        m = _JSON_OBJ_RE.search(ans or "")
        if not m:
            return None
        d = json.loads(m.group(0))
        if d.get("found") is False:
            return None
        H, W, _ = img.shape
        l = int(round(float(d["left"]) * W / 1000.0))
        t = int(round(float(d["top"]) * H / 1000.0))
        r = int(round(float(d["right"]) * W / 1000.0))
        b = int(round(float(d["bottom"]) * H / 1000.0))
        if r - l < 140 or b - t < 168:
            return None
        return (max(0, l), max(0, t), min(W, r), min(H, b))
    except Exception:
        return None


# ---- Tile Sampling & Theme-Agnostic Color Classification --------------------

def _cell_rect(board: tuple[int, int, int, int], row: int, col: int) -> tuple[int, int, int, int]:
    l, t, r, b = board
    cw = (r - l) / 5.0
    ch = (b - t) / 6.0
    return (
        int(round(l + col * cw)),
        int(round(t + row * ch)),
        int(round(l + (col + 1) * cw)),
        int(round(t + (row + 1) * ch)),
    )


def _sample_tile_rgb(img: np.ndarray, cell: tuple[int, int, int, int]) -> tuple[int, int, int]:
    """Sample median RGB from the 4 inner border-free strips (skips outer grid line AND center letter)."""
    l, t, r, b = cell
    w, h = r - l, b - t
    if w < 12 or h < 12:
        patch = img[max(0, t):max(1, b), max(0, l):max(1, r)].reshape(-1, 3)
    else:
        x0, x1 = l + int(w * 0.14), r - int(w * 0.14)
        y0, y1 = t + int(h * 0.14), b - int(h * 0.14)
        band_x = max(2, int(w * 0.12))
        band_y = max(2, int(h * 0.12))
        strips = [
            img[y0:y0 + band_y, x0:x1].reshape(-1, 3),
            img[y1 - band_y:y1, x0:x1].reshape(-1, 3),
            img[y0:y1, x0:x0 + band_x].reshape(-1, 3),
            img[y0:y1, x1 - band_x:x1].reshape(-1, 3),
        ]
        patch = np.vstack([s for s in strips if len(s) > 0])
    med = np.median(patch, axis=0)
    return int(med[0]), int(med[1]), int(med[2])


def _color_dist(a: tuple[int, int, int], b: tuple[int, int, int]) -> float:
    return math.sqrt((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2)


def _estimate_empty_rgb(img: np.ndarray, board: tuple[int, int, int, int]) -> tuple[int, int, int]:
    """Estimate empty-tile background from the bottom row (most likely unplayed)."""
    rgbs = [_sample_tile_rgb(img, _cell_rect(board, 5, c)) for c in range(5)]
    arr = np.array(rgbs, dtype=np.float32)
    med = np.median(arr, axis=0)
    return int(med[0]), int(med[1]), int(med[2])


def classify_tile_color(rgb: tuple[int, int, int], empty_rgb: tuple[int, int, int]) -> int | None:
    """Classify tile RGB -> 2 (green/orange), 1 (yellow/blue), 0 (gray absent), or None (empty/unflipped)."""
    r, g, b = rgb[0] / 255.0, rgb[1] / 255.0, rgb[2] / 255.0
    h, s, v = colorsys.rgb_to_hsv(r, g, b)
    hue = h * 360.0

    # High-contrast / colorblind mode: orange = correct, sky blue = present
    if s >= 0.42 and 8.0 <= hue <= 34.0 and v >= 0.45:
        return 2
    if s >= 0.30 and 185.0 <= hue <= 232.0 and v >= 0.45:
        return 1
    # Classic / dark Wordle: green = correct, yellow/gold = present
    if s >= 0.18 and 75.0 <= hue <= 165.0 and v >= 0.28:
        return 2
    if s >= 0.24 and 35.0 <= hue < 75.0 and v >= 0.38:
        return 1

    # Neutral tile: distinguish filled gray (absent) from empty tile background
    dist = _color_dist(rgb, empty_rgb)
    if dist < 24.0:
        return None
    # Dark mode: empty is ~#121213 (v~0.07), absent is ~#3a3a3c (v~0.23) -> dist ~69
    # Light mode: empty is ~#ffffff (v~1.00), absent is ~#787c7e (v~0.49) -> dist ~220
    return 0


def read_row_colors(
    img: np.ndarray,
    board: tuple[int, int, int, int],
    row: int,
    empty_rgb: tuple[int, int, int],
) -> tuple[int, int, int, int, int] | None:
    vals = []
    for c in range(5):
        rgb = _sample_tile_rgb(img, _cell_rect(board, row, c))
        cls = classify_tile_color(rgb, empty_rgb)
        if cls is None:
            return None
        vals.append(cls)
    return (vals[0], vals[1], vals[2], vals[3], vals[4])


def _vision_read_prefilled_words(img: np.ndarray, board: tuple[int, int, int, int], n_rows: int) -> list[str] | None:
    """One-shot vision call ONLY when resuming a mid-game board with already-colored rows."""
    try:
        import vision
        l, t, r, b = board
        row_h = (b - t) / 6.0
        crop_b = min(img.shape[0], int(round(t + n_rows * row_h + 6)))
        crop = Image.fromarray(img[max(0, t - 6):crop_b, max(0, l - 6):min(img.shape[1], r + 6)])
        jpeg = vision._to_jpeg(crop, 768)
        ans = vision.ask(
            jpeg,
            f"This image shows the first {n_rows} completed row(s) of a Wordle game. "
            "Read the 5-letter word in each row from top to bottom. "
            f"Reply ONLY with a JSON array of exactly {n_rows} lowercase 5-letter words.",
            detail="high",
        )
        m = _JSON_ARR_RE.search(ans or "")
        words = json.loads(m.group(0)) if m else _WORD_RE.findall(ans or "")
        cleaned = [str(w).strip().lower() for w in words if len(str(w).strip()) == 5 and str(w).strip().isalpha()]
        if len(cleaned) != n_rows:
            return None
        return cleaned
    except Exception:
        return None


# ---- Input Helpers ----------------------------------------------------------

def _type_word(word: str) -> None:
    from pywinauto import keyboard
    for ch in word.upper():
        keyboard.send_keys(ch, pause=0.025)
        time.sleep(0.02)
    keyboard.send_keys("{ENTER}", pause=0.02)


def _clear_row() -> None:
    from pywinauto import keyboard
    for _ in range(5):
        keyboard.send_keys("{BACKSPACE}", pause=0.02)
        time.sleep(0.015)


def _visual_sweep_row(board_screen: tuple[int, int, int, int], row: int) -> None:
    if swipe_visual is None:
        return
    try:
        l, t, r, b = board_screen
        ch = (b - t) / 6.0
        cy = t + (row + 0.5) * ch
        swipe_visual(l + 12, cy, r - 12, cy, 0.16, board_screen)
    except Exception:
        pass


def _wait_row_feedback(
    win_rect: tuple[int, int, int, int],
    board: tuple[int, int, int, int],
    row: int,
    empty_rgb: tuple[int, int, int],
    start_hwnd: int,
    timeout_s: float = 3.2,
) -> tuple[tuple[int, int, int, int, int] | None, str | None]:
    """Wait until row flips into 5 colored tiles and stabilizes across 2 reads."""
    deadline = time.monotonic() + timeout_s
    prev: tuple[int, int, int, int, int] | None = None
    while time.monotonic() < deadline:
        if not read_window.listening():
            return None, "paused"
        if int(_user32.GetForegroundWindow() or 0) != start_hwnd:
            return None, "focus_lost"
        time.sleep(0.24)
        try:
            img, _ = _grab_window_rgb(win_rect)
        except Exception:
            continue
        cur = read_row_colors(img, board, row, empty_rgb)
        if cur is not None:
            if cur == prev:
                return cur, None
            prev = cur
        else:
            prev = None
    return None, "timeout"


# ---- Tool Entry Point -------------------------------------------------------

SCHEMA = {
    "type": "function",
    "name": "play_wordle",
    "description": (
        "Play and solve a live Wordle game in the focused browser tab or desktop app locally using a "
        "pure-Python Shannon information-entropy solver (0 LLM calls per guess on a fresh board). "
        "Works in light, dark, and colorblind modes, supports resuming mid-game, and refuses static pictures. "
        "ONLY call when I explicitly ask you to play or solve Wordle for me — for questions like "
        "'what does this Wordle say?', 'help me with this Wordle', or 'give me a hint', use look_screen instead "
        "and do NOT touch the keyboard. "
        "No Hands mode or confirmation needed."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "visual_cursor": {
                "type": "boolean",
                "description": "Glide the ghost cursor softly across each row as Q types each guess.",
            },
        },
        "required": ["visual_cursor"],
        "additionalProperties": False,
    },
    "strict": True,
}


def run(visual_cursor: bool = True) -> str:
    if not read_window.listening():
        return "Refused: I am paused, so I did not play Wordle."

    start_hwnd = int(_user32.GetForegroundWindow() or 0)
    title = _window_title(start_hwnd)
    bad = _is_non_game_window(title)
    if bad:
        return f"Refused: {bad}"

    win_rect = _input.foreground_rect()
    if win_rect is None:
        return "Failed: could not read the focused window bounds."

    try:
        img, clamped_rect = _grab_window_rgb(win_rect)
    except Exception as exc:
        return f"Failed: could not capture the screen ({exc})."

    board = _detect_wordle_grid(img)
    used_vision_board = False
    if board is None:
        board = _vision_find_board(img)
        used_vision_board = board is not None
    if board is None:
        return "Failed: could not find a live 6x5 Wordle board. Make sure the full grid is visible, then try again."

    cl, ct, cr, cb = clamped_rect
    board_screen = (cl + board[0], ct + board[1], cl + board[2], ct + board[3])
    empty_rgb = _estimate_empty_rgb(img, board)

    # Check for already-played rows (mid-game resume!)
    filled_rows: list[tuple[int, int, int, int, int]] = []
    for r in range(6):
        rc = read_row_colors(img, board, r, empty_rgb)
        if rc is None:
            break
        filled_rows.append(rc)

    candidates = list(SOLUTIONS)
    banned: set[str] = set()
    history: list[tuple[str, int]] = []
    start_row = 0

    if filled_rows:
        if all(all(v == 2 for v in rc) for rc in filled_rows[-1:]):
            return "That Wordle board is already solved!"
        if len(filled_rows) >= 6:
            return "That Wordle board already has all 6 guesses filled."
        prev_words = _vision_read_prefilled_words(img, board, len(filled_rows))
        if prev_words is None:
            return "Failed: detected existing guesses on the board but could not read the letters cleanly."
        for w, rc in zip(prev_words, filled_rows):
            pat = tuple_to_pattern(rc)
            history.append((w, pat))
            candidates = filter_candidates(candidates, w, pat)
        start_row = len(filled_rows)

    # Gentle click inside the board to ensure keyboard focus is on the game (not the address bar).
    if not read_window.listening() or int(_user32.GetForegroundWindow() or 0) != start_hwnd:
        return "Stopped: paused or window focus changed before starting Wordle."
    try:
        import win32api
        import win32con
        cx = int((board_screen[0] + board_screen[2]) * 0.5)
        cy = int(board_screen[1] + (board_screen[3] - board_screen[1]) * 0.5)
        win32api.SetCursorPos((cx, cy))
        win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
        win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
        time.sleep(0.12)
    except Exception:
        pass

    t0 = time.perf_counter()
    row = start_row
    invalid_tries = 0
    MAX_INVALID_PER_ROW = 5

    while row < 6:
        if not read_window.listening():
            return f"Stopped (paused) after {len(history)} guess(es)."
        if int(_user32.GetForegroundWindow() or 0) != start_hwnd:
            return f"Stopped (window focus changed) after {len(history)} guess(es)."

        guess = best_guess(candidates, banned=banned, row_idx=row, guesses_left=6 - row)
        if visual_cursor:
            _visual_sweep_row(board_screen, row)
        _type_word(guess)

        fb, err = _wait_row_feedback(clamped_rect, board, row, empty_rgb, start_hwnd)
        if err == "paused":
            return f"Stopped (paused) after {len(history)} guess(es)."
        if err == "focus_lost":
            return f"Stopped (window focus changed) after {len(history)} guess(es)."
        if fb is None:
            # Row didn't flip -> either static picture (row 0, first attempt) or word not in clone dictionary!
            if row == start_row and invalid_tries == 0:
                _clear_row()
                return (
                    f"Refused: '{title}' did not respond to '{guess.upper()}' — looks like a static picture "
                    "or the game wasn't ready for keyboard input."
                )
            invalid_tries += 1
            banned.add(guess)
            _clear_row()
            if invalid_tries >= MAX_INVALID_PER_ROW:
                return f"Stopped after {len(history)} guess(es): too many words rejected by the game's dictionary."
            continue

        invalid_tries = 0
        pat = tuple_to_pattern(fb)
        history.append((guess, pat))
        dt = time.perf_counter() - t0
        trail = ", ".join(f"{w.upper()} ({pattern_to_str(p)})" for w, p in history)

        if pat == WIN_PATTERN:
            extra = " (vision board locate)" if used_vision_board else ""
            return f"Solved Wordle in {len(history)}/6 ({dt:.1f}s){extra}: {guess.upper()}! Guesses: {trail}"

        candidates = filter_candidates(candidates, guess, pat)
        row += 1

    dt = time.perf_counter() - t0
    trail = ", ".join(f"{w.upper()} ({pattern_to_str(p)})" for w, p in history)
    rem_note = f" Remaining candidates: {', '.join(w.upper() for w in candidates[:5])}." if candidates else ""
    return f"Missed Wordle (6/6, {dt:.1f}s). Guesses: {trail}.{rem_note}"
