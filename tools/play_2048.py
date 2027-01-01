"""play_2048: local, zero-LLM-per-move Expectimax solver for 2048 (browser OR desktop app).

Works on classic 2048, modern redesigned play2048.co, dark-mode clones, and desktop apps:
  1. Fast local board detector (mss + numpy, in-memory only) matches classic & modern 2048 frames
     plus a theme-agnostic square-grid detector.
  2. One-shot vision calibration (uses your configured vision backend — OpenAI Luna or local Ollama):
     - Only called ONCE if a custom theme's board box cannot be found locally, OR
     - Only called ONCE per brand-new unseen tile color (tiny single-tile crop) to learn
       its RGB -> value mapping for the rest of the game.
     After calibration, every move runs locally at full speed with zero per-move LLM calls.
  3. Empty-vs-numbered check uses center pixel variance so flat empty cells are never confused with light tiles.

Anti-fake / static-picture guard (3 layers):
  1. Rejects image viewers, editors, PDF readers, and desktop wallpaper ('Program Manager') immediately.
  2. Live probe verification: before entering the main loop, sends a solver-chosen arrow key that
     MUST change the board (tries up to 2 valid directions). If the grid stays identical, refuses —
     so a static screenshot/picture of 2048 (even open in a browser tab) is never mistaken for a game.
  3. Strict focus lock & Pause gate: checks read_window.listening() and GetForegroundWindow() == start_hwnd
     before every single move, stopping cleanly if you pause, alt-tab, or close the game.
"""

import ctypes
import io
import json
import math
import re
import time
from typing import Callable

import mss
import numpy as np
from PIL import Image

from . import _input, read_window

PERMISSION = "safe"
ABILITY = "play a live 2048 game in the focused browser tab or desktop app locally with an expectimax solver and fast ghost cursor"
SILENT = True
TERMINAL = False

# main.py wires this to ghost.swipe_async(x0, y0, x1, y1, dur_s, bounds_rect) — non-blocking visual glide only.
swipe_visual: Callable[..., None] | None = None

_MSS = getattr(mss, "MSS", None) or mss.mss
_user32 = ctypes.windll.user32
_user32.GetForegroundWindow.restype = ctypes.c_void_p

# Known 2048 board-frame palettes (checked locally in <5 ms before any vision fallback).
KNOWN_FRAMES: list[tuple[str, np.ndarray]] = [
    ("classic", np.array([187, 173, 160], dtype=np.float32)),          # #bbada0 (2048game.com, github.io)
    ("play2048_modern", np.array([158, 139, 120], dtype=np.float32)),  # #9e8b78 (play2048.co redesign)
]

# Known empty-cell colors (also verified by low interior pixel variance).
KNOWN_EMPTY_COLORS: list[tuple[int, int, int]] = [
    (205, 193, 180),  # classic #cdc1b4
    (189, 172, 152),  # modern play2048.co #bdac98
]

# Standard classic 2048 tile RGBs (seeded into each run's color cache; custom themes add learned entries).
TILE_COLORS: dict[int, tuple[int, int, int]] = {
    2: (238, 228, 218),     # #eee4da
    4: (237, 224, 200),     # #ede0c8
    8: (242, 177, 121),     # #f2b179
    16: (245, 149, 99),     # #f59563
    32: (246, 124, 95),     # #f67c5f
    64: (246, 94, 59),      # #f65e3b
    128: (237, 207, 114),   # #edcf72
    256: (237, 204, 97),    # #edcc61
    512: (237, 200, 80),    # #edc850
    1024: (237, 197, 63),   # #edc53f
    2048: (237, 194, 46),   # #edc22e
    4096: (60, 58, 50),     # #3c3a32
    8192: (45, 43, 38),
}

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

DIRS = ("left", "right", "up", "down")
_KEY_TOKENS = {"left": "{LEFT}", "right": "{RIGHT}", "up": "{UP}", "down": "{DOWN}"}
_DIR_VECS = {"left": (-1, 0), "right": (1, 0), "up": (0, -1), "down": (0, 1)}
_VALID_TILES = {0} | {2 ** k for k in range(1, 16)}
_INT_RE = re.compile(r"\d+")
_JSON_RE = re.compile(r"\{[^{}]*\}")

_SNAKE_BASE = (
    15, 14, 13, 12,
    8,  9,  10, 11,
    7,  6,  5,  4,
    0,  1,  2,  3,
)
_WEIGHTS: list[tuple[float, ...]] = []
for _flip_x in (False, True):
    for _flip_y in (False, True):
        arr = [0.0] * 16
        for r in range(4):
            for c in range(4):
                sr = 3 - r if _flip_y else r
                sc = 3 - c if _flip_x else c
                arr[r * 4 + c] = 4.0 ** _SNAKE_BASE[sr * 4 + sc]
        _WEIGHTS.append(tuple(arr))
for _w in list(_WEIGHTS):
    _WEIGHTS.append(tuple(_w[c * 4 + r] for r in range(4) for c in range(4)))

_ROW_CACHE: dict[tuple[int, int, int, int], tuple[tuple[int, int, int, int], bool, int]] = {}

SCHEMA = {
    "type": "function",
    "name": "play_2048",
    "description": "Play a live 2048 game in the currently focused browser tab or desktop app (works without Hands mode or approval). "
                   "Supports classic 2048, modern play2048.co, dark-mode, and custom palettes using a fast local Python expectimax "
                   "solver + one-shot vision calibration only for unknown board themes/tile colors, plus Q's fast visual ghost cursor. "
                   "Refuses static images/screenshots of 2048 and stops immediately on Pause or focus change. "
                   "Call this tool once instead of looping press_key manually. "
                   "ONLY call when I explicitly ask you to play or solve 2048 for me — for questions like "
                   "'what does this 2048 say?', 'help me with this 2048', or 'what move should I make?', use look_screen instead.",
    "parameters": {
        "type": "object",
        "properties": {
            "target_tile": {"type": "integer", "description": "Tile to stop at (default 2048; e.g. 512, 1024, 2048, 4096)."},
            "max_moves": {"type": "integer", "description": "Safety cap on moves (default 2000; up to 5000)."},
            "visual_cursor": {"type": "boolean", "description": "True to glide the ghost cursor visually on every move."},
        },
        "required": ["target_tile", "max_moves", "visual_cursor"],
        "additionalProperties": False,
    },
    "strict": True,
}


# ---- Exact 2048 physics (tuple of 16 ints: tile values 0, 2, 4, 8, ...) -----------------------
def _slide_row_left(row: tuple[int, int, int, int]) -> tuple[tuple[int, int, int, int], bool, int]:
    cached = _ROW_CACHE.get(row)
    if cached is not None:
        return cached
    nz = [v for v in row if v]
    out: list[int] = []
    score = 0
    i = 0
    while i < len(nz):
        if i + 1 < len(nz) and nz[i] == nz[i + 1]:
            merged = nz[i] * 2
            out.append(merged)
            score += merged
            i += 2
        else:
            out.append(nz[i])
            i += 1
    while len(out) < 4:
        out.append(0)
    res = (tuple(out), tuple(out) != row, score)
    _ROW_CACHE[row] = res
    return res


def move_board(board: tuple[int, ...], direction: str) -> tuple[tuple[int, ...], bool, int]:
    """Apply one 2048 move. Returns (new_board, moved, merge_score)."""
    out = [0] * 16
    moved = False
    score = 0
    if direction == "left":
        for r in range(4):
            row = (board[r * 4], board[r * 4 + 1], board[r * 4 + 2], board[r * 4 + 3])
            nr, m, s = _slide_row_left(row)
            out[r * 4:r * 4 + 4] = nr
            moved = moved or m
            score += s
    elif direction == "right":
        for r in range(4):
            row = (board[r * 4 + 3], board[r * 4 + 2], board[r * 4 + 1], board[r * 4])
            nr, m, s = _slide_row_left(row)
            out[r * 4], out[r * 4 + 1], out[r * 4 + 2], out[r * 4 + 3] = nr[3], nr[2], nr[1], nr[0]
            moved = moved or m
            score += s
    elif direction == "up":
        for c in range(4):
            row = (board[c], board[c + 4], board[c + 8], board[c + 12])
            nr, m, s = _slide_row_left(row)
            out[c], out[c + 4], out[c + 8], out[c + 12] = nr
            moved = moved or m
            score += s
    elif direction == "down":
        for c in range(4):
            row = (board[c + 12], board[c + 8], board[c + 4], board[c])
            nr, m, s = _slide_row_left(row)
            out[c + 12], out[c + 8], out[c + 4], out[c] = nr
            moved = moved or m
            score += s
    else:
        return board, False, 0
    return tuple(out), moved, score


def legal_moves(board: tuple[int, ...]) -> list[tuple[str, tuple[int, ...], int]]:
    res = []
    for d in DIRS:
        nb, moved, sc = move_board(board, d)
        if moved:
            res.append((d, nb, sc))
    return res


_EVAL_CACHE: dict[tuple[int, ...], float] = {}
_EVAL_CACHE_MAX = 150_000
_LOG2_TABLE = {0: 0.0, **{1 << k: float(k) for k in range(1, 18)}}
# Snake-order gradient weights across all 4 corner orientations (exponentially emphasizes corner anchoring).
_SNAKE_WEIGHTS: tuple[tuple[float, ...], ...] = tuple(
    tuple(4.0 ** p for p in pat)
    for pat in (
        (15, 14, 13, 12, 8, 9, 10, 11, 7, 6, 5, 4, 0, 1, 2, 3),
        (12, 13, 14, 15, 11, 10, 9, 8, 4, 5, 6, 7, 3, 2, 1, 0),
        (0, 1, 2, 3, 7, 6, 5, 4, 8, 9, 10, 11, 15, 14, 13, 12),
        (3, 2, 1, 0, 4, 5, 6, 7, 11, 10, 9, 8, 12, 13, 14, 15),
    )
)


def _evaluate(board: tuple[int, ...]) -> float:
    """Grandmaster heuristic (cached): snake gradient, monotonicity, smoothness, merges, corner lock, empties."""
    hit = _EVAL_CACHE.get(board)
    if hit is not None:
        return hit

    logs = [_LOG2_TABLE.get(v) or (math.log2(v) if v else 0.0) for v in board]
    best_snake = 0.0
    for w in _SNAKE_WEIGHTS:
        s = 0.0
        for i in range(16):
            lv = logs[i]
            if lv:
                s += lv * w[i]
        if s > best_snake:
            best_snake = s

    empties = board.count(0)
    max_val = max(board)
    corner_bonus = 35.0 * _LOG2_TABLE.get(max_val, 0.0) if max_val in (board[0], board[3], board[12], board[15]) else -25.0 * _LOG2_TABLE.get(max_val, 0.0)

    smooth = 0.0
    merges = 0
    mono = [0.0, 0.0, 0.0, 0.0]  # up, down, left, right
    for r in range(4):
        base = r * 4
        for c in range(3):
            a, b = logs[base + c], logs[base + c + 1]
            if a and b:
                smooth -= abs(a - b)
                if a == b:
                    merges += 1
            if a > b:
                mono[2] += b - a
            elif b > a:
                mono[3] += a - b
    for c in range(4):
        for r in range(3):
            a, b = logs[r * 4 + c], logs[(r + 1) * 4 + c]
            if a and b:
                smooth -= abs(a - b)
                if a == b:
                    merges += 1
            if a > b:
                mono[0] += b - a
            elif b > a:
                mono[1] += a - b

    mono_score = max(mono[0], mono[1]) + max(mono[2], mono[3])
    val = (
        math.log2(best_snake + 1.0) * 14.0
        + best_snake * 2.5e-7
        + empties * 28.0
        + mono_score * 1.35
        + smooth * 0.9
        + merges * 4.5
        + corner_bonus
    )
    if len(_EVAL_CACHE) >= _EVAL_CACHE_MAX:
        _EVAL_CACHE.clear()
    _EVAL_CACHE[board] = val
    return val


def choose_best_move(board: tuple[int, ...], depth: int | None = None) -> str | None:
    """Choose the best direction using depth 3-5 expectimax with transposition caching."""
    moves = legal_moves(board)
    if not moves:
        return None
    if len(moves) == 1:
        return moves[0][0]
    empties = board.count(0)
    if depth is None:
        if empties <= 2:
            depth = 5
        elif empties <= 5:
            depth = 4
        else:
            depth = 3
    cache: dict[tuple[tuple[int, ...], int, bool], float] = {}

    def _expect(b: tuple[int, ...], d: int, is_player: bool, prob: float) -> float:
        if d <= 0 or prob < 0.004:
            return _evaluate(b)
        key = (b, d, is_player)
        hit = cache.get(key)
        if hit is not None:
            return hit
        if is_player:
            ms = legal_moves(b)
            if not ms:
                val = -1e7
            else:
                # Try highest merge-score moves first for better cache locality.
                ms.sort(key=lambda t: t[2], reverse=True)
                val = max(_expect(nb, d - 1, False, prob) for _, nb, _ in ms)
        else:
            zero_idxs = [i for i, v in enumerate(b) if v == 0]
            if not zero_idxs:
                return _evaluate(b)
            # Evaluate every empty cell when sparse (<= 6) or shallow; cap wide early nodes to 6 spread cells.
            if d >= 2 and len(zero_idxs) > 6:
                step = max(1, len(zero_idxs) // 6)
                zero_idxs = zero_idxs[::step][:6]
            inv_n = 1.0 / len(zero_idxs)
            total = 0.0
            lst = list(b)
            for idx in zero_idxs:
                lst[idx] = 2
                total += 0.9 * _expect(tuple(lst), d - 1, True, prob * 0.9 * inv_n)
                if d <= 2 or prob * 0.1 * inv_n >= 0.004:
                    lst[idx] = 4
                    total += 0.1 * _expect(tuple(lst), d - 1, True, prob * 0.1 * inv_n)
                else:
                    total += 0.1 * _evaluate(tuple(lst))
                lst[idx] = 0
            val = total * inv_n
        cache[key] = val
        return val

    best_dir = moves[0][0]
    best_score = float("-inf")
    for d_name, nb, _ in moves:
        val = _expect(nb, depth - 1, False, 1.0)
        if val > best_score:
            best_score = val
            best_dir = d_name
    return best_dir


# ---- Adaptive Palette Cache + One-Shot Vision Calibration ------------------------------------
class _TilePalette:
    """Maps cell median RGB -> tile value. Starts with known classic/modern colors, learns any
    unseen theme color once via a tiny single-tile vision crop, then runs locally at 0 cost."""

    def __init__(self, use_vision: bool = True) -> None:
        self.use_vision = use_vision
        self.vision_calls = 0
        self.vision_budget = 14                 # max calibration calls per game (1 per unseen tile color)
        self.entries: list[tuple[np.ndarray, int]] = [
            (np.array(rgb, dtype=np.float32), 0) for rgb in KNOWN_EMPTY_COLORS
        ] + [
            (np.array(rgb, dtype=np.float32), val) for val, rgb in TILE_COLORS.items()
        ]
        self._empty_std_max = 6.0               # empty cells have near-zero variance across the center

    def _nearest(self, rgb: np.ndarray, *, empty_only: bool = False) -> tuple[int | None, float]:
        best_val = None
        best_dist = float("inf")
        for ref, val in self.entries:
            if empty_only and val != 0:
                continue
            if not empty_only and val == 0:
                continue
            d = float(np.linalg.norm(ref - rgb))
            if d < best_dist:
                best_dist = d
                best_val = val
        return best_val, best_dist

    def classify_cell(self, cell_rgb: np.ndarray, allow_vision: bool = True) -> int | None:
        ch, cw = cell_rgb.shape[:2]
        if ch < 8 or cw < 8:
            return None
        # Sample background swatch away from center digits.
        bg_patch = cell_rgb[int(ch * 0.14):int(ch * 0.34), int(cw * 0.14):int(cw * 0.34)]
        if bg_patch.size == 0:
            return None
        med = np.median(bg_patch.reshape(-1, 3), axis=0).astype(np.float32)

        # Measure full inner patch variance (includes the centered digit if present, avoids rounded corners/borders).
        inner = cell_rgb[int(ch * 0.22):int(ch * 0.78), int(cw * 0.22):int(cw * 0.78)].astype(np.float32)
        if inner.size == 0:
            return None
        diffs = np.linalg.norm(inner - med, axis=2)
        # Empty tiles are solid flat color (almost no pixels differ meaningfully from background median).
        ink_ratio = float((diffs > 28.0).mean())
        if ink_ratio < 0.015:
            # Definitely empty! Remember this empty background color if new.
            _, ed = self._nearest(med, empty_only=True)
            if ed > 18.0:
                self.entries.append((med.copy(), 0))
            return 0

        # Non-empty tile: match against known/learned tile colors first (0 LLM cost).
        val, dist = self._nearest(med, empty_only=False)
        if val is not None and dist <= 22.0:
            return val

        # Brand-new unseen tile color (custom/modern/dark-mode theme) -> identify once via tiny crop!
        if allow_vision and self.use_vision and self.vision_calls < self.vision_budget:
            learned = _identify_tile_via_vision(cell_rgb)
            self.vision_calls += 1
            if learned is not None:
                self.entries.append((med.copy(), learned))
                return learned

        # Without vision (or if vision couldn't read it), fall back to closest known tile if reasonably close.
        return val if (val is not None and dist <= 45.0) else None


def _rgb_to_jpeg(rgb: np.ndarray, max_width: int = 1024, upscale_min: int = 0) -> bytes:
    img = Image.fromarray(rgb, mode="RGB")
    if upscale_min and min(img.width, img.height) < upscale_min:
        scale = upscale_min / float(max(1, min(img.width, img.height)))
        img = img.resize((max(1, int(img.width * scale)), max(1, int(img.height * scale))), Image.BICUBIC)
    if img.width > max_width:
        img = img.resize((max_width, max(1, round(img.height * max_width / img.width))), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=88)
    return buf.getvalue()


def _identify_tile_via_vision(cell_rgb: np.ndarray) -> int | None:
    """One tiny vision call to read the number on a single unseen 2048 tile color."""
    try:
        import vision
        jpeg = _rgb_to_jpeg(cell_rgb, max_width=256, upscale_min=160)
        raw = vision.ask(
            jpeg,
            "What single integer is printed on this 2048 game tile? Reply with ONLY the digits (e.g. 2, 4, 8, 16, 2048), or 0 if blank.",
            detail="low",
            instructions="Reply with a single integer only. No words, no punctuation.",
        )
    except Exception:
        return None
    m = _INT_RE.search(str(raw or ""))
    if not m:
        return None
    val = int(m.group(0))
    return val if val in _VALID_TILES else None


def _locate_board_via_vision(rgb: np.ndarray) -> tuple[int, int, int, int] | None:
    """One-shot vision fallback when a custom/dark-mode 2048 board isn't found by local grid search.
    Returns (left, top, right, bottom) relative to rgb, or None."""
    try:
        import vision
        jpeg = _rgb_to_jpeg(rgb, max_width=1024)
        raw = vision.ask(
            jpeg,
            "Locate the 4x4 2048 game board grid ONLY (exclude buttons/scores/header outside the board). "
            'Reply ONLY with JSON: {"found": true, "left": 0-1000, "top": 0-1000, "right": 0-1000, "bottom": 0-1000} '
            'where coordinates are normalized 0..1000 of the image width/height, or {"found": false}.',
            detail="low",
            instructions="Output strict JSON only, no markdown, no extra text.",
        )
    except Exception:
        return None
    m = _JSON_RE.search(str(raw or ""))
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except Exception:
        return None
    if not data.get("found"):
        return None
    h, w = rgb.shape[:2]
    try:
        l = int(round(float(data["left"]) / 1000.0 * w))
        t = int(round(float(data["top"]) / 1000.0 * h))
        r = int(round(float(data["right"]) / 1000.0 * w))
        b = int(round(float(data["bottom"]) / 1000.0 * h))
    except Exception:
        return None
    l, t = max(0, l), max(0, t)
    r, b = min(w, r), min(h, b)
    if r - l < 120 or b - t < 120:
        return None
    return l, t, r, b


# ---- Fast local board detector (browser OR desktop app; theme-agnostic + known frames) ------
def _largest_span(indices: np.ndarray, max_gap: int) -> tuple[int, int] | None:
    if len(indices) == 0:
        return None
    best_s = best_e = s = e = int(indices[0])
    for v in indices[1:]:
        vi = int(v)
        if vi - e <= max_gap:
            e = vi
        else:
            if e - s > best_e - best_s:
                best_s, best_e = s, e
            s = e = vi
    if e - s > best_e - best_s:
        best_s, best_e = s, e
    return (best_s, best_e) if (best_e - best_s) >= 60 else None


def _box_from_frame_mask(mask: np.ndarray, scale: int, full_w: int, full_h: int) -> tuple[int, int, int, int] | None:
    row_counts = mask.sum(axis=1)
    col_counts = mask.sum(axis=0)
    min_run_r = max(20, int(mask.shape[1] * 0.06))
    min_run_c = max(20, int(mask.shape[0] * 0.06))
    ys = np.where(row_counts >= min_run_r)[0]
    xs = np.where(col_counts >= min_run_c)[0]
    if len(ys) < 8 or len(xs) < 8:
        return None
    xspan = _largest_span(xs, max_gap=max(24, mask.shape[1] // 3))
    yspan = _largest_span(ys, max_gap=max(24, mask.shape[0] // 3))
    if yspan is None or xspan is None:
        return None

    # Refine tightly: true 4x4 grid borders span nearly the FULL width/height inside the board,
    # rejecting headers, logos, 'New Game' buttons, and overlays above/below the grid.
    x0, x1 = xspan[0], xspan[1] + 1
    y0, y1 = yspan[0], yspan[1] + 1
    strict_r = mask[:, x0:x1].sum(axis=1)
    strict_ys = np.where(strict_r >= int((x1 - x0) * 0.65))[0]
    if len(strict_ys) >= 4:
        r_span = _largest_span(strict_ys, max_gap=max(24, (y1 - y0) // 2))
        if r_span is not None:
            yspan = r_span
            y0, y1 = yspan[0], yspan[1] + 1
    strict_c = mask[y0:y1, :].sum(axis=0)
    strict_xs = np.where(strict_c >= int((y1 - y0) * 0.65))[0]
    if len(strict_xs) >= 4:
        c_span = _largest_span(strict_xs, max_gap=max(24, (x1 - x0) // 2))
        if c_span is not None:
            xspan = c_span

    top, bottom = yspan[0] * scale, (yspan[1] + 1) * scale
    left, right = xspan[0] * scale, (xspan[1] + 1) * scale
    bw, bh = right - left, bottom - top
    if bw < 140 or bh < 140 or not (0.78 <= bw / float(bh) <= 1.28):
        return None
    side = min(bw, bh)
    cx, cy = (left + right) // 2, (top + bottom) // 2
    left, right = max(0, cx - side // 2), min(full_w, cx + side // 2)
    top, bottom = max(0, cy - side // 2), min(full_h, cy + side // 2)
    return (left, top, right, bottom) if (right - left >= 120 and bottom - top >= 120) else None


def _board_looks_like_4x4(rgb: np.ndarray, rect: tuple[int, int, int, int]) -> bool:
    """Quick structural sanity check: outer strips share a border tone distinct from most cell interiors."""
    left, top, right, bottom = rect
    bw, bh = right - left, bottom - top
    if bw < 120 or bh < 120:
        return False
    # At least one empty-ish flat cell + at least two non-empty-ish cells or clear 4x4 layout.
    flat = 0
    nonflat = 0
    for r in range(4):
        for c in range(4):
            y0 = top + int((r + 0.14) * bh / 4.0)
            y1 = top + int((r + 0.86) * bh / 4.0)
            x0 = left + int((c + 0.14) * bw / 4.0)
            x1 = left + int((c + 0.86) * bw / 4.0)
            cell = rgb[y0:max(y0 + 2, y1), x0:max(x0 + 2, x1)]
            if cell.size == 0:
                return False
            bg = rgb[y0:max(y0 + 2, top + int((r + 0.34) * bh / 4.0)),
                     x0:max(x0 + 2, left + int((c + 0.34) * bw / 4.0))]
            med = np.median(bg.reshape(-1, 3), axis=0).astype(np.float32)
            ink = float((np.linalg.norm(cell.astype(np.float32) - med, axis=2) > 28.0).mean())
            if ink < 0.015:
                flat += 1
            else:
                nonflat += 1
    return nonflat >= 1 and (flat + nonflat) == 16


def find_board_rect_local(rgb: np.ndarray) -> tuple[int, int, int, int] | None:
    """Locate a 2048 4x4 board rect in rgb locally (classic palette, modern play2048.co palette)."""
    h, w = rgb.shape[:2]
    if h < 160 or w < 160:
        return None
    scale = 2 if max(h, w) > 900 else 1
    small = rgb[::scale, ::scale].astype(np.float32)

    # 1. Known frame colors (classic #bbada0, modern play2048.co #9e8b78).
    for _name, frame_rgb in KNOWN_FRAMES:
        mask = np.linalg.norm(small - frame_rgb, axis=2) < 24.0
        if int(mask.sum()) < 220:
            continue
        rect = _box_from_frame_mask(mask, scale, w, h)
        if rect is not None and _board_looks_like_4x4(rgb, rect):
            return rect
    return None


def find_board_in_rgb(
    rgb: np.ndarray,
    palette: _TilePalette | None = None,
    allow_vision: bool = False,
) -> tuple[tuple[int, int, int, int], tuple[int, ...]] | None:
    """Locate and decode a 2048 board inside rgb. Uses local search first; optional one-shot vision fallback."""
    pal = palette or _TilePalette(use_vision=allow_vision)
    rect = find_board_rect_local(rgb)
    if rect is None and allow_vision and pal.use_vision:
        rect = _locate_board_via_vision(rgb)
    if rect is None:
        return None
    board = read_cells_from_rgb(rgb, rect, palette=pal, allow_vision=allow_vision)
    if board is None:
        return None
    return rect, board


def read_cells_from_rgb(
    rgb: np.ndarray,
    rect: tuple[int, int, int, int],
    palette: _TilePalette | None = None,
    allow_vision: bool = False,
) -> tuple[int, ...] | None:
    """Read the 16 cell values from a known board rect inside rgb."""
    left, top, right, bottom = rect
    bw, bh = right - left, bottom - top
    if bw < 120 or bh < 120:
        return None
    pal = palette or _TilePalette(use_vision=allow_vision)
    cells: list[int] = []
    for r in range(4):
        for c in range(4):
            y0 = top + int((r + 0.08) * bh / 4.0)
            y1 = top + int((r + 0.92) * bh / 4.0)
            x0 = left + int((c + 0.08) * bw / 4.0)
            x1 = left + int((c + 0.92) * bw / 4.0)
            cell = rgb[y0:max(y0 + 4, y1), x0:max(x0 + 4, x1)]
            val = pal.classify_cell(cell, allow_vision=allow_vision)
            if val is None:
                return None
            cells.append(val)
    if sum(1 for v in cells if v > 0) < 2:
        return None
    return tuple(cells)


def _grab_region_rgb(sct, rect: tuple[int, int, int, int]) -> np.ndarray:
    left, top, right, bottom = rect
    shot = sct.grab({"left": int(left), "top": int(top), "width": int(right - left), "height": int(bottom - top)})
    arr = np.frombuffer(shot.bgra, dtype=np.uint8).reshape(shot.height, shot.width, 4)
    return arr[:, :, [2, 1, 0]]  # BGRA -> RGB


def _is_non_game_window(title: str) -> str | None:
    low = (title or "").strip().lower()
    if not low:
        return "no focused window title"
    for part in _NON_GAME_TITLE_PARTS:
        if part in low:
            return f"'{title}' looks like an image viewer, editor, or desktop rather than a playable game"
    for ext in _STATIC_IMAGE_EXTS:
        if ext in low and ("brave" in low or "chrome" in low or "edge" in low or low.endswith(ext)):
            return f"'{title}' looks like a static image file rather than a playable game"
    return None


def _send_arrow(direction: str) -> None:
    from pywinauto import keyboard
    keyboard.send_keys(_KEY_TOKENS[direction], pause=0.02)


def _cursor_glide(board_rect: tuple[int, int, int, int], direction: str, dur_s: float = 0.095) -> None:
    if swipe_visual is None:
        return
    dx, dy = _DIR_VECS[direction]
    left, top, right, bottom = board_rect
    cx, cy = (left + right) * 0.5, (top + bottom) * 0.5
    span = min(right - left, bottom - top) * 0.28
    try:
        swipe_visual(cx - dx * span, cy - dy * span, cx + dx * span, cy + dy * span, dur_s, board_rect)
    except TypeError:
        swipe_visual(cx - dx * span, cy - dy * span, cx + dx * span, cy + dy * span, dur_s)


def run(target_tile: int = 2048, max_moves: int = 2000, visual_cursor: bool = True) -> str:
    if not read_window.listening():
        return "Refused: I am paused, so I did not play 2048. Nothing was done."
    title = _input.foreground_title()
    block_reason = _is_non_game_window(title)
    if block_reason:
        return f"Refused: {block_reason}."
    win_rect = _input.foreground_rect()
    if win_rect is None:
        return "Failed: could not read the focused window bounds."
    start_hwnd = _user32.GetForegroundWindow()
    if not start_hwnd:
        return "Failed: no focused window."

    target = max(16, min(16384, int(target_tile or 2048)))
    cap = max(1, min(5000, int(max_moves or 2000)))
    use_cursor = bool(visual_cursor)
    palette = _TilePalette(use_vision=True)

    moves_done = 0
    best_tile = 0
    with _MSS() as sct:
        # Clamp window rect to virtual monitor bounds (maximized Win11 windows report -9px shadow borders).
        try:
            mon = sct.monitors[1]
            clamped = (
                max(int(mon["left"]), int(win_rect[0])),
                max(int(mon["top"]), int(win_rect[1])),
                min(int(mon["left"] + mon["width"]), int(win_rect[2])),
                min(int(mon["top"] + mon["height"]), int(win_rect[3])),
            )
            if clamped[2] > clamped[0] + 120 and clamped[3] > clamped[1] + 120:
                win_rect = clamped
        except Exception:
            pass
        try:
            rgb = _grab_region_rgb(sct, win_rect)
        except Exception as exc:
            return f"Failed: could not capture the window ({exc})."
        found = find_board_in_rgb(rgb, palette=palette, allow_vision=True)
        if found is None:
            return (
                f"Refused: I could not find a playable 2048 board in '{title}'. "
                "Make sure the full 4x4 2048 board is visible and focused."
            )
        rel_rect, board = found
        board_rect = (
            win_rect[0] + rel_rect[0],
            win_rect[1] + rel_rect[1],
            win_rect[0] + rel_rect[2],
            win_rect[1] + rel_rect[3],
        )
        best_tile = max(board)

        if best_tile >= target:
            return f"2048 is already at {best_tile} (target {target})."

        # Layer 2 anti-fake guard: live probe moves MUST visibly change the board.
        probe_candidates = [d for d, _, _ in legal_moves(board)][:2]
        if not probe_candidates:
            return f"2048 appears to be game over already (highest tile {best_tile})."

        probed_ok = False
        for probe_dir in probe_candidates:
            if not read_window.listening() or _user32.GetForegroundWindow() != start_hwnd:
                return "Cancelled: paused or window lost focus before starting 2048."
            if use_cursor:
                _cursor_glide(board_rect, probe_dir, 0.09)
            _send_arrow(probe_dir)
            time.sleep(0.22)
            next_rgb = _grab_region_rgb(sct, board_rect)
            next_board = read_cells_from_rgb(next_rgb, (0, 0, next_rgb.shape[1], next_rgb.shape[0]),
                                             palette=palette, allow_vision=True)
            if next_board is not None and next_board != board:
                board = next_board
                best_tile = max(best_tile, max(board))
                moves_done += 1
                probed_ok = True
                break
        if not probed_ok:
            return (
                "Refused: I found a 2048-like grid on screen, but it did not respond to arrow keys — "
                "it looks like a static image, screenshot, or unfocused game rather than a playable 2048 board."
            )

        # Main expectimax loop (local speed; vision only runs once per brand-new unseen tile color).
        pending_best = 0

        def _confirm_best(new_board: tuple[int, ...]) -> None:
            nonlocal best_tile, pending_best
            cur_max = max(new_board)
            if cur_max > best_tile:
                if cur_max == pending_best:
                    best_tile = cur_max
                    pending_best = 0
                else:
                    pending_best = cur_max
            else:
                pending_best = 0

        stale_streak = 0
        while moves_done < cap:
            if not read_window.listening():
                return f"Stopped (paused) after {moves_done} moves. Highest tile: {best_tile}."
            if _user32.GetForegroundWindow() != start_hwnd:
                return f"Stopped (window lost focus) after {moves_done} moves. Highest tile: {best_tile}."
            if best_tile >= target:
                return f"Reached {best_tile} in {moves_done} moves!"

            direction = choose_best_move(board)
            if direction is None:
                # Re-read once locally after a brief settle before declaring game over (zero API cost).
                time.sleep(0.20)
                check_rgb = _grab_region_rgb(sct, board_rect)
                check_board = read_cells_from_rgb(check_rgb, (0, 0, check_rgb.shape[1], check_rgb.shape[0]),
                                                  palette=palette, allow_vision=False)
                if check_board is not None and legal_moves(check_board):
                    board = check_board
                    _confirm_best(board)
                    continue
                return f"Game over after {moves_done} moves. Highest tile: {best_tile}."

            if use_cursor:
                _cursor_glide(board_rect, direction, 0.08)
            _send_arrow(direction)
            time.sleep(0.13)

            next_rgb = _grab_region_rgb(sct, board_rect)
            next_board = read_cells_from_rgb(next_rgb, (0, 0, next_rgb.shape[1], next_rgb.shape[0]),
                                             palette=palette, allow_vision=True)
            if next_board is None:
                stale_streak += 1
                if stale_streak >= 4:
                    return f"Stopped (2048 board disappeared or overlay appeared) after {moves_done} moves. Highest tile: {best_tile}."
                time.sleep(0.08)
                continue
            if next_board == board:
                stale_streak += 1
                # Retry all other legal directions locally with a longer settle delay (zero API cost).
                moved_alt = False
                for alt in [d for d in DIRS if d != direction]:
                    if not read_window.listening() or _user32.GetForegroundWindow() != start_hwnd:
                        break
                    if use_cursor:
                        _cursor_glide(board_rect, alt, 0.08)
                    _send_arrow(alt)
                    time.sleep(0.20)
                    alt_rgb = _grab_region_rgb(sct, board_rect)
                    alt_board = read_cells_from_rgb(alt_rgb, (0, 0, alt_rgb.shape[1], alt_rgb.shape[0]),
                                                    palette=palette, allow_vision=False)
                    if alt_board is not None and alt_board != board:
                        board = alt_board
                        _confirm_best(board)
                        moves_done += 1
                        stale_streak = 0
                        moved_alt = True
                        break
                if not moved_alt and stale_streak >= 4:
                    if not legal_moves(board):
                        return f"Game over after {moves_done} moves. Highest tile: {best_tile}."
                    return (
                        f"Stopped after {moves_done} moves because the board stopped responding to arrow keys "
                        f"(not confirmed game over; highest tile: {best_tile})."
                    )
                continue

            board = next_board
            _confirm_best(board)
            moves_done += 1
            stale_streak = 0

    cal_note = f" ({palette.vision_calls} tile calibration call(s))" if palette.vision_calls else ""
    return f"Reached move limit ({moves_done} moves). Highest tile: {best_tile}.{cal_note}"
