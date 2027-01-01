"""play_sudoku: hybrid vision/local reader + pure-Python MRV bitmask backtracking solver for Sudoku.

Works in browsers (sudoku.com, websudoku.com, NYT Sudoku, sudoku.coach, sudokuexchange.com, dark/light clones)
AND desktop Sudoku apps — no Hands mode or confirmation needed:
  1. Theme-agnostic local 9x9 grid detector (mss + numpy, in-memory only):
     - Finds the exact 10x10 horizontal/vertical line lattice (box borders 0, 3, 6, 9 weighted strongest).
     - Falls back to one-shot vision board localization if an unusual borderless skin hides lines.
  2. Hybrid clue reader:
     - Detects empty vs filled cells locally first (immune to blue/gray selection highlights and corner notes).
     - Primary reader: ONE vision.ask() call on the tightly cropped 9x9 grid (handles any font/theme/dark mode).
     - Cross-checks local shape + Sudoku validity + solvability (retries once if a clue conflicts).
     - Offline / no-vision fallback: built-in PIL multi-font template matcher (zero extra dependencies).
  3. Pure-Python MRV + bitmask constraint-propagation solver:
     - Solves even the hardest 17-clue Sudoku in milliseconds ($0 per move).
  4. Non-blocking ghost cursor glides across every empty cell + click-and-type input (works on every clone).

Anti-fake / static-picture guard (3 layers):
  1. Rejects image viewers, editors, PDF readers, desktop wallpaper, and static image tabs immediately.
  2. Live probe verification: types the first empty cell's digit and checks THAT cell changed (never diluted by 81 cells).
  3. Strict focus lock, Pause gate, and 34 px mouse-takeover abort before every single cell.
"""

from __future__ import annotations

import ctypes
import json
import math
import re
import time
from pathlib import Path
from typing import Callable

import mss
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from . import _input, read_window

PERMISSION = "safe"
ABILITY = "play and solve a live 9x9 Sudoku puzzle locally using bitmask MRV backtracking"
SILENT = True
TERMINAL = False

# main.py wires this to ghost.swipe_async(x0, y0, x1, y1, dur_s, bounds_rect) — non-blocking visual cue only.
swipe_visual: Callable[..., None] | None = None

_MSS = getattr(mss, "MSS", None) or mss.mss
_user32 = ctypes.windll.user32
_user32.GetForegroundWindow.restype = ctypes.c_void_p

USER_MOUSE_TAKEOVER_PX = 34
_JSON_ARR_RE = re.compile(r"\[\s*\[[\s\S]*\]\s*\]")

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
    "name": "play_sudoku",
    "description": (
        "Play and solve a live 9x9 Sudoku puzzle in the focused browser tab or desktop app using a fast "
        "local bitmask MRV backtracking solver (0 LLM calls per move; at most 1 vision read for the initial clues, "
        "with an offline font-template fallback). Supports sudoku.com, websudoku.com, NYT Sudoku, sudoku.coach, "
        "and dark/light clones. Refuses static images/screenshots and stops immediately on Pause, focus change, "
        "or mouse movement. ONLY call when I explicitly ask you to play or solve Sudoku for me — for questions "
        "like 'give me a hint', 'what goes here?', or 'help me with this Sudoku', use look_screen instead. "
        "No Hands mode or confirmation needed."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "delay_ms": {
                "type": "integer",
                "description": "Delay between filled cells in milliseconds (15..250, default 45).",
                "default": 45,
            },
            "visual_cursor": {
                "type": "boolean",
                "description": "Glide Q's ghost cursor across cells while filling (default true).",
                "default": True,
            },
        },
        "additionalProperties": False,
    },
}


# ---- Window Guards ----------------------------------------------------------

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
            return f"'{title}' looks like an image viewer or editor, not a live Sudoku game."
    for ext in _STATIC_IMAGE_EXTS:
        if ext in low and ("browser" not in low or low.endswith(ext) or f"{ext} -" in low or f"{ext} (" in low):
            return f"'{title}' looks like a static image file, not a live Sudoku game."
    return None


def _grab_window_rgb(rect: tuple[int, int, int, int]) -> tuple[np.ndarray, tuple[int, int, int, int]]:
    with _MSS() as sct:
        virt = sct.monitors[0]
        vl, vt = virt["left"], virt["top"]
        vr, vb = vl + virt["width"], vt + virt["height"]
        l = max(vl, int(rect[0]))
        t = max(vt, int(rect[1]))
        r = min(vr, int(rect[2]))
        b = min(vb, int(rect[3]))
        if r - l < 120 or b - t < 120:
            raise RuntimeError("focused window is too small or off-screen")
        shot = sct.grab({"left": l, "top": t, "width": r - l, "height": b - t})
        arr = np.frombuffer(shot.bgra, dtype=np.uint8).reshape(shot.height, shot.width, 4)
        rgb = arr[:, :, [2, 1, 0]].copy()
        return rgb, (l, t, r, b)


# ---- Pure-Python Bitmask MRV Sudoku Solver ----------------------------------

_BIT = [0] + [1 << d for d in range(1, 10)]
_ALL_MASK = 0b1111111110  # bits 1..9


def _box_idx(r: int, c: int) -> int:
    return (r // 3) * 3 + (c // 3)


def find_conflicts(grid: list[list[int]]) -> list[str]:
    """Return human-readable conflict descriptions for duplicate non-zero clues."""
    conflicts: list[str] = []
    for r in range(9):
        seen: dict[int, int] = {}
        for c in range(9):
            v = grid[r][c]
            if v:
                if v in seen:
                    conflicts.append(f"row {r + 1} has duplicate {v} (cols {seen[v] + 1} & {c + 1})")
                seen[v] = c
    for c in range(9):
        seen = {}
        for r in range(9):
            v = grid[r][c]
            if v:
                if v in seen:
                    conflicts.append(f"col {c + 1} has duplicate {v} (rows {seen[v] + 1} & {r + 1})")
                seen[v] = r
    for br in range(3):
        for bc in range(3):
            seen_b: dict[int, tuple[int, int]] = {}
            for dr in range(3):
                for dc in range(3):
                    r, c = br * 3 + dr, bc * 3 + dc
                    v = grid[r][c]
                    if v:
                        if v in seen_b:
                            pr, pc = seen_b[v]
                            conflicts.append(f"box ({br + 1},{bc + 1}) has duplicate {v} at ({pr + 1},{pc + 1}) & ({r + 1},{c + 1})")
                        seen_b[v] = (r, c)
    return conflicts


def _propagate(
    board: list[list[int]],
    rows: list[int],
    cols: list[int],
    boxes: list[int],
) -> list[tuple[int, int]] | None:
    """Fill all forced naked singles. Returns list of cells filled (for undo) or None on contradiction."""
    filled: list[tuple[int, int]] = []
    changed = True
    while changed:
        changed = False
        for r in range(9):
            row_mask = rows[r]
            for c in range(9):
                if board[r][c] != 0:
                    continue
                b = _box_idx(r, c)
                cands = _ALL_MASK & ~(row_mask | cols[c] | boxes[b])
                if cands == 0:
                    for fr, fc in filled:
                        d = board[fr][fc]
                        bit = _BIT[d]
                        board[fr][fc] = 0
                        rows[fr] &= ~bit
                        cols[fc] &= ~bit
                        boxes[_box_idx(fr, fc)] &= ~bit
                    return None
                if cands & (cands - 1) == 0:
                    d = cands.bit_length() - 1
                    board[r][c] = d
                    rows[r] |= cands
                    cols[c] |= cands
                    boxes[b] |= cands
                    row_mask = rows[r]
                    filled.append((r, c))
                    changed = True
    return filled


def solve_sudoku(grid: list[list[int]]) -> list[list[int]] | None:
    """Solve a 9x9 Sudoku grid (0 = empty). Returns a solved copy or None if invalid/unsolvable."""
    if len(grid) != 9 or any(len(row) != 9 for row in grid):
        return None
    if find_conflicts(grid):
        return None

    board = [row[:] for row in grid]
    rows = [0] * 9
    cols = [0] * 9
    boxes = [0] * 9
    for r in range(9):
        for c in range(9):
            d = board[r][c]
            if d < 0 or d > 9:
                return None
            if d:
                bit = _BIT[d]
                rows[r] |= bit
                cols[c] |= bit
                boxes[_box_idx(r, c)] |= bit

    def _undo(filled: list[tuple[int, int]]) -> None:
        for fr, fc in filled:
            d = board[fr][fc]
            bit = _BIT[d]
            board[fr][fc] = 0
            rows[fr] &= ~bit
            cols[fc] &= ~bit
            boxes[_box_idx(fr, fc)] &= ~bit

    def _search() -> bool:
        filled = _propagate(board, rows, cols, boxes)
        if filled is None:
            return False

        # Pick empty cell with fewest candidates (MRV).
        best_r = best_c = -1
        best_cands = 0
        best_cnt = 10
        for r in range(9):
            rm = rows[r]
            for c in range(9):
                if board[r][c] == 0:
                    cands = _ALL_MASK & ~(rm | cols[c] | boxes[_box_idx(r, c)])
                    cnt = cands.bit_count()
                    if cnt < best_cnt:
                        best_cnt = cnt
                        best_r, best_c, best_cands = r, c, cands
                        if cnt == 2:
                            break
            if best_cnt == 2:
                break

        if best_r == -1:
            return True  # solved!

        b = _box_idx(best_r, best_c)
        cands = best_cands
        while cands:
            bit = cands & -cands
            cands ^= bit
            d = bit.bit_length() - 1
            board[best_r][best_c] = d
            rows[best_r] |= bit
            cols[best_c] |= bit
            boxes[b] |= bit
            if _search():
                return True
            board[best_r][best_c] = 0
            rows[best_r] &= ~bit
            cols[best_c] &= ~bit
            boxes[b] &= ~bit

        _undo(filled)
        return False

    return board if _search() else None


# ---- Killer Sudoku Cage Validator, Parser & Solver ---------------------------

def validate_killer_cages(cages: list[tuple[int, list[tuple[int, int]]]]) -> str | None:
    """Validate a Killer Sudoku cage partition (including exact sum == 405). Returns error string or None."""
    if not cages:
        return "no cages provided"
    seen: set[tuple[int, int]] = set()
    total = 0
    for idx, (target, cells) in enumerate(cages, start=1):
        k = len(cells)
        if k < 1 or k > 9:
            return f"cage #{idx} has invalid size {k} (must be 1..9)"
        min_sum = k * (k + 1) // 2
        max_sum = k * (19 - k) // 2
        if not (min_sum <= target <= max_sum):
            return f"cage #{idx} sum {target} is impossible for {k} unique digit(s) (valid {min_sum}..{max_sum})"
        for r, c in cells:
            if not (0 <= r < 9 and 0 <= c < 9):
                return f"cage #{idx} has out-of-bounds cell ({r},{c})"
            if (r, c) in seen:
                return f"cell ({r},{c}) appears in more than one cage"
            seen.add((r, c))
        total += target
    if len(seen) != 81:
        return f"cages cover {len(seen)}/81 cells"
    if total != 405:
        return f"cage sum total is {total}, expected 405"
    return None


def parse_killer_cages_json(raw: str) -> tuple[list[tuple[int, list[tuple[int, int]]]] | None, str | None]:
    """Parse JSON list of {'sum': int, 'cells': [[r, c], ...]} into validated Killer Sudoku cages."""
    text = (raw or "").strip()
    start = text.find("[")
    end = text.rfind("]")
    if start < 0 or end <= start:
        return None, "no JSON array found"
    try:
        arr = json.loads(text[start:end + 1])
    except Exception as exc:
        return None, f"invalid JSON ({exc})"
    if not isinstance(arr, list):
        return None, "JSON root is not a list"
    cages: list[tuple[int, list[tuple[int, int]]]] = []
    for idx, item in enumerate(arr, start=1):
        if not isinstance(item, dict) or "sum" not in item or "cells" not in item:
            return None, f"cage #{idx} missing 'sum' or 'cells'"
        try:
            target = int(item["sum"])
            cells = [(int(rc[0]), int(rc[1])) for rc in item["cells"]]
        except Exception:
            return None, f"cage #{idx} has invalid sum/cell coordinates"
        cages.append((target, cells))
    err = validate_killer_cages(cages)
    if err is not None:
        return None, err
    return cages, None


def _vision_read_killer_cages(
    img: np.ndarray,
    board_rect: tuple[int, int, int, int],
    error_hint: str = "",
) -> tuple[list[tuple[int, list[tuple[int, int]]]] | None, str | None]:
    """Read dashed Killer Sudoku cages and corner sums via one-shot high-detail vision."""
    try:
        import vision
        l, t, r, b = board_rect
        pad = 8
        crop = Image.fromarray(img[max(0, t - pad):min(img.shape[0], b + pad), max(0, l - pad):min(img.shape[1], r + pad)])
        jpeg = vision._to_jpeg(crop, 1024)
        extra = f"\nPrevious read failed validation: {error_hint}. Fix the missing/overlapping cells or misread sum." if error_hint else ""
        prompt = (
            "Read all dashed cages in this 9x9 Killer Sudoku puzzle. Rows and columns are 0-indexed (0..8). "
            "Every cell must belong to exactly one cage, and the sum of all cage totals must equal 405. "
            f"{extra}\n"
            'Reply ONLY with a JSON array like [{"sum":15,"cells":[[0,0],[0,1]]}, ...].'
        )
        ans = vision.ask(jpeg, prompt, detail="high")
        return parse_killer_cages_json(ans or "")
    except Exception as exc:
        return None, str(exc)


def solve_killer_sudoku(
    cages: list[tuple[int, list[tuple[int, int]]]],
    grid: list[list[int]] | None = None,
) -> list[list[int]] | None:
    """Solve a Killer Sudoku given validated cages (total == 405) and optional given clues."""
    if validate_killer_cages(cages) is not None:
        return None
    board = [row[:] for row in grid] if grid is not None else [[0] * 9 for _ in range(9)]
    if find_conflicts(board):
        return None

    rows = [0] * 9
    cols = [0] * 9
    boxes = [0] * 9
    cell_cage = [[-1] * 9 for _ in range(9)]
    cage_targets: list[int] = []
    cage_cells: list[list[tuple[int, int]]] = []
    cage_used: list[int] = []
    cage_sum: list[int] = []
    cage_rem: list[int] = []

    for ci, (target, cells) in enumerate(cages):
        cage_targets.append(target)
        cage_cells.append(cells)
        used = 0
        s = 0
        rem = 0
        for r, c in cells:
            cell_cage[r][c] = ci
            d = board[r][c]
            if d < 0 or d > 9:
                return None
            if d:
                bit = _BIT[d]
                if used & bit:
                    return None
                used |= bit
                s += d
                rows[r] |= bit
                cols[c] |= bit
                boxes[_box_idx(r, c)] |= bit
            else:
                rem += 1
        if s > target or (rem == 0 and s != target):
            return None
        cage_used.append(used)
        cage_sum.append(s)
        cage_rem.append(rem)

    combos_cache: dict[tuple[int, int], list[int]] = {}

    def _valid_cage_mask(ci: int) -> int:
        rem = cage_rem[ci]
        need = cage_targets[ci] - cage_sum[ci]
        if rem == 0:
            return 0 if need == 0 else -1
        if rem == 1:
            if 1 <= need <= 9 and not (cage_used[ci] & _BIT[need]):
                return _BIT[need]
            return -1
        key = (rem, need)
        combos = combos_cache.get(key)
        if combos is None:
            combos = []
            def _gen(start_d: int, left: int, target_s: int, mask: int) -> None:
                if left == 0:
                    if target_s == 0:
                        combos.append(mask)
                    return
                for d in range(start_d, 10):
                    if d > target_s:
                        break
                    _gen(d + 1, left - 1, target_s - d, mask | _BIT[d])
            _gen(1, rem, need, 0)
            combos_cache[key] = combos
        used = cage_used[ci]
        union_mask = 0
        for m in combos:
            if not (m & used):
                union_mask |= m
        return union_mask if union_mask else -1

    def _cell_cands(r: int, c: int) -> int:
        ci = cell_cage[r][c]
        cm = _valid_cage_mask(ci)
        if cm <= 0:
            return 0
        return cm & _ALL_MASK & ~(rows[r] | cols[c] | boxes[_box_idx(r, c)] | cage_used[ci])

    def _place(r: int, c: int, d: int) -> None:
        bit = _BIT[d]
        ci = cell_cage[r][c]
        board[r][c] = d
        rows[r] |= bit
        cols[c] |= bit
        boxes[_box_idx(r, c)] |= bit
        cage_used[ci] |= bit
        cage_sum[ci] += d
        cage_rem[ci] -= 1

    def _unplace(r: int, c: int, d: int) -> None:
        bit = _BIT[d]
        ci = cell_cage[r][c]
        board[r][c] = 0
        rows[r] &= ~bit
        cols[c] &= ~bit
        boxes[_box_idx(r, c)] &= ~bit
        cage_used[ci] &= ~bit
        cage_sum[ci] -= d
        cage_rem[ci] += 1

    def _search() -> bool:
        placed: list[tuple[int, int, int]] = []
        changed = True
        while changed:
            changed = False
            for r in range(9):
                for c in range(9):
                    if board[r][c] != 0:
                        continue
                    cands = _cell_cands(r, c)
                    if cands == 0:
                        for pr, pc, pd in reversed(placed):
                            _unplace(pr, pc, pd)
                        return False
                    if cands & (cands - 1) == 0:
                        d = cands.bit_length() - 1
                        _place(r, c, d)
                        placed.append((r, c, d))
                        changed = True

        best_r = best_c = -1
        best_cands = 0
        best_cnt = 10
        for r in range(9):
            for c in range(9):
                if board[r][c] == 0:
                    cands = _cell_cands(r, c)
                    if cands == 0:
                        for pr, pc, pd in reversed(placed):
                            _unplace(pr, pc, pd)
                        return False
                    cnt = cands.bit_count()
                    if cnt < best_cnt:
                        best_cnt = cnt
                        best_r, best_c, best_cands = r, c, cands
                        if cnt == 2:
                            break
            if best_cnt == 2:
                break

        if best_r == -1:
            return True

        cands = best_cands
        while cands:
            bit = cands & -cands
            cands ^= bit
            d = bit.bit_length() - 1
            _place(best_r, best_c, d)
            if _search():
                return True
            _unplace(best_r, best_c, d)

        for pr, pc, pd in reversed(placed):
            _unplace(pr, pc, pd)
        return False

    return board if _search() else None


# ---- Theme-Agnostic 9x9 Grid Detector ---------------------------------------

def _cluster_peaks(profile: np.ndarray, min_frac: float = 0.36, min_gap: int = 8) -> list[tuple[int, float]]:
    """Cluster 1D line-energy peaks (handles 2–4 px thick box borders cleanly)."""
    peak_max = float(profile.max()) if profile.size else 0.0
    if peak_max < 1e-4:
        return []
    thresh = max(peak_max * min_frac, float(np.percentile(profile, 80)) * 0.9)
    idx = np.flatnonzero(profile >= thresh)
    if idx.size == 0:
        return []
    groups: list[list[int]] = [[int(idx[0])]]
    for x in idx[1:]:
        xi = int(x)
        if xi - groups[-1][-1] <= min_gap:
            groups[-1].append(xi)
        else:
            groups.append([xi])
    peaks: list[tuple[int, float]] = []
    for g in groups:
        vals = profile[g]
        center = int(round(sum(x * float(v) for x, v in zip(g, vals)) / max(float(vals.sum()), 1e-6)))
        peaks.append((center, float(vals.max())))
    return peaks


def _best_10_line_lattice(profile: np.ndarray, min_step: int = 24, max_step: int = 120) -> tuple[int, int, float, float] | None:
    """Find the strongest 10-line (9-interval) equally spaced grid lattice in a 1D projection.

    Returns (start, end, step, score) where lines 0, 3, 6, 9 (Sudoku 3x3 box borders) get extra weight.
    """
    n = len(profile)
    if n < min_step * 9:
        return None
    pmax = float(profile.max())
    if pmax < 0.08:
        return None
    norm = profile / pmax

    peaks = _cluster_peaks(profile, min_frac=0.22, min_gap=7)
    if len(peaks) < 4:
        return None
    peak_pos = [p[0] for p in peaks]

    best: tuple[int, int, float, float] | None = None
    # Estimate candidate step sizes directly from pairs of strong peaks (supports step, 3*step, etc.)
    cand_steps: set[float] = set()
    for i in range(len(peak_pos)):
        for j in range(i + 1, len(peak_pos)):
            d = peak_pos[j] - peak_pos[i]
            for div in (1, 2, 3, 6, 9):
                s = d / div
                if min_step <= s <= max_step:
                    cand_steps.add(round(s, 1))

    # Keep candidate scan fast by bucketing to 0.5 px
    seen_s: list[float] = []
    for s in sorted(cand_steps):
        if not seen_s or s - seen_s[-1] >= 0.45:
            seen_s.append(s)

    def _at(pos: float) -> float:
        lo = max(0, int(round(pos)) - 2)
        hi = min(n, int(round(pos)) + 3)
        return float(norm[lo:hi].max()) if hi > lo else 0.0

    for step in seen_s:
        span = 9.0 * step
        if span >= n:
            continue
        # Only anchor starts near detected peaks (huge speedup & pixel-exact alignment).
        anchors = set()
        for px in peak_pos:
            if px + span < n + 3:
                anchors.add(px)
            if px - span >= -3:
                anchors.add(int(round(px - span)))
        for start in anchors:
            if start < 0 or start + int(round(span)) >= n:
                continue
            vals = [_at(start + k * step) for k in range(10)]
            if min(vals[0], vals[3], vals[6], vals[9]) < 0.25:
                continue
            # All 10 lines should exist (inner thin lines may be softer than box lines).
            hits = sum(1 for v in vals if v >= 0.14)
            if hits < 8:
                continue
            box_score = (vals[0] + vals[3] + vals[6] + vals[9]) * 0.25
            inner_score = (vals[1] + vals[2] + vals[4] + vals[5] + vals[7] + vals[8]) / 6.0
            score = box_score * 1.4 + inner_score * 1.0 + (hits - 8) * 0.15
            if best is None or score > best[3]:
                end = int(round(start + span))
                best = (int(start), end, step, score)
    return best


def _score_candidate_rect(
    gray: np.ndarray,
    l: int,
    t: int,
    r: int,
    b: int,
    gx_full: np.ndarray | None = None,
    gy_full: np.ndarray | None = None,
) -> float:
    """Verify a candidate square truly contains strong vertical+horizontal 10-line Sudoku borders."""
    H, W = gray.shape
    h, w = b - t, r - l
    if h < 180 or w < 180 or l < 0 or t < 0 or r >= W or b >= H:
        return -1.0
    aspect = w / float(h)
    if not (0.88 <= aspect <= 1.14):
        return -1.0
    p = 5
    yl, yr = max(0, t - p), min(H, b + p + 1)
    xl, xr = max(0, l - p), min(W, r + p + 1)
    if gx_full is None:
        gx_full = np.abs(np.diff(gray, axis=1, prepend=gray[:, :1])) >= 9.0
    if gy_full is None:
        gy_full = np.abs(np.diff(gray, axis=0, prepend=gray[:1, :])) >= 9.0
    xs = [int(round(l + k * (r - l) / 9.0)) for k in (0, 3, 6, 9)]
    ys = [int(round(t + k * (b - t) / 9.0)) for k in (0, 3, 6, 9)]
    v_scores = [float(gx_full[t:b + 1, max(xl, x - 3):min(xr, x + 4)].max(axis=1).mean()) for x in xs]
    h_scores = [float(gy_full[max(yl, y - 3):min(yr, y + 4), l:r + 1].max(axis=0).mean()) for y in ys]
    if min(v_scores) < 0.45 or min(h_scores) < 0.45:
        return -1.0
    # Critical anti-shift check: EVERY corner cell's outer border segment must actually exist!
    # Stops boards like NYT from shifting down by 1 row onto the bottom window border (where sides are blank).
    ch_seg = max(12, h // 9)
    cw_seg = max(12, w // 9)
    corner_edges = [
        float(gx_full[t:t + ch_seg, max(xl, l - 3):min(xr, l + 4)].max(axis=1).mean()),
        float(gx_full[b - ch_seg:b + 1, max(xl, l - 3):min(xr, l + 4)].max(axis=1).mean()),
        float(gx_full[t:t + ch_seg, max(xl, r - 3):min(xr, r + 4)].max(axis=1).mean()),
        float(gx_full[b - ch_seg:b + 1, max(xl, r - 3):min(xr, r + 4)].max(axis=1).mean()),
        float(gy_full[max(yl, t - 3):min(yr, t + 4), l:l + cw_seg].max(axis=0).mean()),
        float(gy_full[max(yl, t - 3):min(yr, t + 4), r - cw_seg:r + 1].max(axis=0).mean()),
        float(gy_full[max(yl, b - 3):min(yr, b + 4), l:l + cw_seg].max(axis=0).mean()),
        float(gy_full[max(yl, b - 3):min(yr, b + 4), r - cw_seg:r + 1].max(axis=0).mean()),
    ]
    if min(corner_edges) < 0.65:
        return -1.0
    # Also check the 6 thinner inner cell lines exist (distinguishes 9x9 Sudoku from a plain 3x3 grid!)
    ixs = [int(round(l + k * (r - l) / 9.0)) for k in (1, 2, 4, 5, 7, 8)]
    iys = [int(round(t + k * (b - t) / 9.0)) for k in (1, 2, 4, 5, 7, 8)]
    iv = [float(gx_full[t:b + 1, max(xl, x - 2):min(xr, x + 3)].max(axis=1).mean()) for x in ixs]
    ih = [float(gy_full[max(yl, y - 2):min(yr, y + 3), l:r + 1].max(axis=0).mean()) for y in iys]
    inner_mean = (sum(iv) + sum(ih)) / 12.0
    if inner_mean < 0.30:
        return -1.0
    return (sum(v_scores) + sum(h_scores)) / 8.0 * 1.5 + inner_mean + min(corner_edges) * 0.5


def _find_sudoku_line_clusters(gray: np.ndarray) -> list[tuple[int, int, int, int]]:
    """Find contiguous high-edge regions likely to contain a 9x9 Sudoku board (ignores navbars/sidebars)."""
    H, W = gray.shape
    gx = np.abs(np.diff(gray, axis=1, prepend=gray[:, :1])) >= 9.0
    gy = np.abs(np.diff(gray, axis=0, prepend=gray[:1, :])) >= 9.0
    # Keep rows/cols that have long continuous horizontal/vertical line strokes.
    row_line = gy.mean(axis=1)
    col_line = gx.mean(axis=0)
    # Build connected bands where row_line / col_line spike above background
    r_idx = np.flatnonzero(row_line >= 0.14)
    c_idx = np.flatnonzero(col_line >= 0.14)
    bands: list[tuple[int, int, int, int]] = []
    if r_idx.size >= 2 and c_idx.size >= 2:
        bands.append((max(0, int(r_idx[0]) - 8), min(H, int(r_idx[-1]) + 9), max(0, int(c_idx[0]) - 8), min(W, int(c_idx[-1]) + 9)))
    # Also scan coarse 2D blocks of line crossings so distant sidebars don't pollute projections
    blk = 24
    gh, gw = H // blk, W // blk
    if gh >= 6 and gw >= 6:
        crop = (gx[:gh * blk, :gw * blk] | gy[:gh * blk, :gw * blk]).reshape(gh, blk, gw, blk).mean(axis=(1, 3))
        # A Sudoku grid has moderate uniform border density across a square region
        active = (crop >= 0.04) & (crop <= 0.45)
        seen = np.zeros_like(active, dtype=bool)
        for ry in range(gh):
            for cx in range(gw):
                if not active[ry, cx] or seen[ry, cx]:
                    continue
                stack = [(ry, cx)]
                seen[ry, cx] = True
                r0 = r1 = ry
                c0 = c1 = cx
                cnt = 0
                while stack:
                    y, x = stack.pop()
                    cnt += 1
                    r0, r1 = min(r0, y), max(r1, y)
                    c0, c1 = min(c0, x), max(c1, x)
                    for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                        ny, nx = y + dy, x + dx
                        if 0 <= ny < gh and 0 <= nx < gw and active[ny, nx] and not seen[ny, nx]:
                            seen[ny, nx] = True
                            stack.append((ny, nx))
                if cnt >= 18:
                    bands.append((
                        max(0, r0 * blk - 10),
                        min(H, (r1 + 1) * blk + 10),
                        max(0, c0 * blk - 10),
                        min(W, (c1 + 1) * blk + 10),
                    ))
    bands.append((0, H, 0, W))
    return bands


def _refine_outer_border(gray: np.ndarray, l: int, t: int, r: int, b: int) -> tuple[int, int, int, int]:
    """Snap each of the 4 outer edges to the weighted center of the border line (±4 px)."""
    H, W = gray.shape
    def _center_1d(prof: np.ndarray, offset: int, fallback: int) -> int:
        pmax = float(prof.max()) if prof.size else 0.0
        if pmax < 1.0:
            return fallback
        idxs = np.flatnonzero(prof >= pmax * 0.55)
        if idxs.size == 0:
            return fallback
        vals = prof[idxs]
        return offset + int(round(float((idxs * vals).sum() / max(float(vals.sum()), 1e-6))))
    def _snap_v(x: int) -> int:
        lo, hi = max(1, x - 4), min(W - 2, x + 5)
        if hi <= lo:
            return x
        prof = np.abs(np.diff(gray[t:b + 1, lo - 1:hi + 1], axis=1)).mean(axis=0)
        return _center_1d(prof, lo - 1, x)
    def _snap_h(y: int) -> int:
        lo, hi = max(1, y - 4), min(H - 2, y + 5)
        if hi <= lo:
            return y
        prof = np.abs(np.diff(gray[lo - 1:hi + 1, l:r + 1], axis=0)).mean(axis=1)
        return _center_1d(prof, lo - 1, y)
    return (_snap_v(l), _snap_h(t), _snap_v(r), _snap_h(b))


def _detect_box_from_dark_edges(gray: np.ndarray, gx: np.ndarray, gy: np.ndarray) -> tuple[int, int, int, int] | None:
    """Fast direct finder for crisp 4-sided Sudoku outer borders (NYT, sudoku.com, printable themes)."""
    H, W = gray.shape
    col_peaks = sorted(_cluster_peaks(gx.mean(axis=0), min_frac=0.35, min_gap=8), key=lambda p: -p[1])[:16]
    row_peaks = sorted(_cluster_peaks(gy.mean(axis=1), min_frac=0.35, min_gap=8), key=lambda p: -p[1])[:16]
    if len(col_peaks) < 2 or len(row_peaks) < 2:
        return None
    xs = sorted(p[0] for p in col_peaks)
    ys = sorted(p[0] for p in row_peaks)
    best_rect: tuple[int, int, int, int] | None = None
    best_sc = -1.0
    for i in range(len(xs)):
        l = xs[i]
        for j in range(i + 1, len(xs)):
            r = xs[j]
            w = r - l
            if w < 220 or w > min(H, W) - 4:
                continue
            for ii in range(len(ys)):
                t = ys[ii]
                for jj in range(ii + 1, len(ys)):
                    b = ys[jj]
                    h = b - t
                    if not (0.90 <= w / max(float(h), 1.0) <= 1.11):
                        continue
                    sc = _score_candidate_rect(gray, l, t, r, b, gx, gy)
                    if sc > best_sc:
                        best_sc = sc
                        best_rect = (l, t, r, b)
    if best_rect is not None and best_sc >= 1.25:
        return _refine_outer_border(gray, *best_rect)
    return None


def detect_sudoku_grid(img: np.ndarray) -> tuple[int, int, int, int] | None:
    """Locate a live 9x9 Sudoku board as (left, top, right, bottom) in image coordinates."""
    gray = img.astype(np.float32).mean(axis=2)
    H, W = gray.shape
    if H < 200 or W < 200:
        return None

    gx_full = np.abs(np.diff(gray, axis=1, prepend=gray[:, :1])) >= 9.0
    gy_full = np.abs(np.diff(gray, axis=0, prepend=gray[:1, :])) >= 9.0

    best_rect: tuple[int, int, int, int] | None = None
    best_score = -1.0

    for yt, yb, xl, xr in _find_sudoku_line_clusters(gray):
        if yb - yt < 220 or xr - xl < 220:
            continue
        sub_gx = gx_full[yt:yb, xl:xr]
        sub_gy = gy_full[yt:yb, xl:xr]
        x_lat = _best_10_line_lattice(sub_gx.mean(axis=0), min_step=24, max_step=120)
        y_lat = _best_10_line_lattice(sub_gy.mean(axis=1), min_step=24, max_step=120)
        if x_lat is None or y_lat is None:
            continue
        l, r = xl + x_lat[0], xl + x_lat[1]
        t, b = yt + y_lat[0], yt + y_lat[1]
        if l < 0 or t < 0 or r >= W or b >= H:
            continue
        tight_gy = gy_full[max(0, t - 12):min(H, b + 12), l:r + 1].mean(axis=1)
        tight_gx = gx_full[t:b + 1, max(0, l - 12):min(W, r + 12)].mean(axis=0)
        y_lat2 = _best_10_line_lattice(tight_gy, min_step=24, max_step=120)
        x_lat2 = _best_10_line_lattice(tight_gx, min_step=24, max_step=120)
        if y_lat2 is not None:
            y_off = max(0, t - 12)
            t, b = y_off + y_lat2[0], y_off + y_lat2[1]
        if x_lat2 is not None:
            x_off = max(0, l - 12)
            l, r = x_off + x_lat2[0], x_off + x_lat2[1]
        l, t, r, b = _refine_outer_border(gray, l, t, r, b)
        sc = _score_candidate_rect(gray, l, t, r, b, gx_full, gy_full)
        if sc > best_score:
            best_score = sc
            best_rect = (l, t, r, b)

    if best_rect is not None and best_score >= 1.25:
        return best_rect
    return _detect_box_from_dark_edges(gray, gx_full, gy_full)


def _vision_find_board(img: np.ndarray) -> tuple[int, int, int, int] | None:
    """Fallback one-shot vision board localization for unusual borderless themes."""
    try:
        import vision
        H, W, _ = img.shape
        jpeg = vision._to_jpeg(Image.fromarray(img), 1024)
        ans = vision.ask(
            jpeg,
            "Find the 9x9 Sudoku puzzle grid in this screenshot. "
            "Reply ONLY with a JSON object {\"l\":0.0,\"t\":0.0,\"r\":0.0,\"b\":0.0} giving normalized "
            "coordinates (0.0 to 1.0) of the outer square border of the 9x9 grid.",
            detail="low",
        )
        m = re.search(r"\{[^{}]*\}", ans or "")
        if not m:
            return None
        d = json.loads(m.group(0))
        l = int(round(float(d["l"]) * W))
        t = int(round(float(d["t"]) * H))
        r = int(round(float(d["r"]) * W))
        b = int(round(float(d["b"]) * H))
        if r - l < 180 or b - t < 180 or l < 0 or t < 0 or r > W or b > H:
            return None
        if not (0.85 <= (r - l) / float(b - t) <= 1.18):
            return None
        return (l, t, r, b)
    except Exception:
        return None


# ---- Cell Bounds & Empty/Filled Detector ------------------------------------

def _cell_bounds(board_rect: tuple[int, int, int, int], r: int, c: int) -> tuple[int, int, int, int]:
    l, t, rx, by = board_rect
    cw = (rx - l) / 9.0
    ch = (by - t) / 9.0
    return (
        int(round(l + c * cw)),
        int(round(t + r * ch)),
        int(round(l + (c + 1) * cw)),
        int(round(t + (r + 1) * ch)),
    )


def _cell_ink_mask(patch: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Return (inner_rgb, bool_ink_mask) for a single cell, stripping borders & background highlights."""
    h, w, _ = patch.shape
    px, py = max(3, int(w * 0.16)), max(3, int(h * 0.16))
    inner = patch[py:h - py, px:w - px].astype(np.float32)
    if inner.size == 0:
        return inner, np.zeros((0, 0), dtype=bool)
    corners = np.vstack([
        inner[:2, :2].reshape(-1, 3),
        inner[:2, -2:].reshape(-1, 3),
        inner[-2:, :2].reshape(-1, 3),
        inner[-2:, -2:].reshape(-1, 3),
    ])
    bg = np.median(corners, axis=0)
    dist = np.max(np.abs(inner - bg), axis=2)
    ink = dist >= 42.0
    return inner, ink


def _is_cell_filled(patch: np.ndarray) -> bool:
    """True if a single cell contains a real centered digit (ignores corner notes and solid blue/orange/yellow highlights)."""
    _, ink = _cell_ink_mask(patch)
    if ink.size == 0:
        return False
    ys, xs = np.nonzero(ink)
    frac = float(ink.mean())
    if frac < 0.022:
        return False
    ih, iw = ink.shape
    v_span = (int(ys.max()) - int(ys.min()) + 1) / float(ih)
    h_span = (int(xs.max()) - int(xs.min()) + 1) / float(iw)
    cy = float(ys.mean()) / float(ih)
    cx = float(xs.mean()) / float(iw)
    centered = (0.20 <= cy <= 0.80) and (0.20 <= cx <= 0.80)
    return centered and v_span >= 0.36 and h_span >= 0.14


def detect_filled_mask(img: np.ndarray, board_rect: tuple[int, int, int, int]) -> list[list[bool]]:
    """Locally detect which cells contain a main clue digit (ignores corner pencil notes & highlight colors)."""
    mask: list[list[bool]] = []
    for r in range(9):
        row: list[bool] = []
        for c in range(9):
            l, t, rx, by = _cell_bounds(board_rect, r, c)
            patch = img[max(0, t):min(img.shape[0], by), max(0, l):min(img.shape[1], rx)]
            row.append(_is_cell_filled(patch))
        mask.append(row)
    return mask


# ---- Hybrid Clue Reader (Vision primary + local PIL template fallback) -------

_TEMPLATES: dict[int, list[np.ndarray]] | None = None


def _norm_glyph(binary: np.ndarray, out_h: int = 24, out_w: int = 20) -> np.ndarray | None:
    ys, xs = np.nonzero(binary)
    if ys.size < 4:
        return None
    crop = binary[int(ys.min()):int(ys.max()) + 1, int(xs.min()):int(xs.max()) + 1].astype(np.uint8) * 255
    pil = Image.fromarray(crop)
    # Fit inside (out_w-2, out_h-2) preserving aspect ratio on a centered canvas
    cw, ch = pil.size
    scale = min((out_w - 2) / max(cw, 1), (out_h - 2) / max(ch, 1))
    nw, nh = max(1, int(round(cw * scale))), max(1, int(round(ch * scale)))
    pil = pil.resize((nw, nh), Image.Resampling.BILINEAR)
    canvas = Image.new("L", (out_w, out_h), 0)
    canvas.paste(pil, ((out_w - nw) // 2, (out_h - nh) // 2))
    arr = np.asarray(canvas, dtype=np.float32) / 255.0
    nrm = float(np.linalg.norm(arr))
    return arr / nrm if nrm > 1e-6 else None


def _get_templates() -> dict[int, list[np.ndarray]]:
    """Build normalized digit templates (1..9) once from crisp Windows system fonts."""
    global _TEMPLATES
    if _TEMPLATES is not None:
        return _TEMPLATES
    font_dirs = [Path(r"C:\Windows\Fonts")]
    font_names = [
        "segoeui.ttf", "segoeuib.ttf", "segoeuil.ttf",
        "arial.ttf", "arialbd.ttf",
        "calibri.ttf", "calibrib.ttf",
        "verdana.ttf", "tahoma.ttf",
        "times.ttf", "georgia.ttf",
    ]
    fonts: list[ImageFont.FreeTypeFont | ImageFont.ImageFont] = []
    for d in font_dirs:
        for fn in font_names:
            p = d / fn
            if p.is_file():
                try:
                    fonts.append(ImageFont.truetype(str(p), 44))
                except Exception:
                    pass
    if not fonts:
        fonts.append(ImageFont.load_default())

    tpls: dict[int, list[np.ndarray]] = {d: [] for d in range(1, 10)}
    for d in range(1, 10):
        ch = str(d)
        for font in fonts:
            im = Image.new("L", (64, 64), 0)
            draw = ImageDraw.Draw(im)
            draw.text((16, 6), ch, fill=255, font=font)
            arr = np.asarray(im, dtype=np.uint8) >= 96
            g = _norm_glyph(arr)
            if g is not None:
                tpls[d].append(g)
    _TEMPLATES = tpls
    return tpls


def _local_read_board(
    img: np.ndarray,
    board_rect: tuple[int, int, int, int],
    filled_mask: list[list[bool]],
) -> list[list[int]]:
    """Offline fallback digit reader using normalized multi-font template cosine similarity."""
    tpls = _get_templates()
    grid = [[0] * 9 for _ in range(9)]
    for r in range(9):
        for c in range(9):
            if not filled_mask[r][c]:
                continue
            l, t, rx, by = _cell_bounds(board_rect, r, c)
            patch = img[max(0, t):min(img.shape[0], by), max(0, l):min(img.shape[1], rx)]
            _, ink = _cell_ink_mask(patch)
            g = _norm_glyph(ink)
            if g is None:
                continue
            best_d = 0
            best_s = -1.0
            for d in range(1, 10):
                for tpl in tpls[d]:
                    sim = float(np.sum(g * tpl))
                    if sim > best_s:
                        best_s = sim
                        best_d = d
            grid[r][c] = best_d
    return grid


def _parse_grid_json(raw: str) -> list[list[int]] | None:
    m = _JSON_ARR_RE.search(raw or "")
    if not m:
        return None
    try:
        arr = json.loads(m.group(0))
    except Exception:
        return None
    if not isinstance(arr, list) or len(arr) != 9:
        return None
    out: list[list[int]] = []
    for row in arr:
        if not isinstance(row, list) or len(row) != 9:
            return None
        parsed_row: list[int] = []
        for x in row:
            if isinstance(x, bool):
                return None
            try:
                v = int(x)
            except Exception:
                return None
            if not (0 <= v <= 9):
                return None
            parsed_row.append(v)
        out.append(parsed_row)
    return out


def _vision_read_board(
    img: np.ndarray,
    board_rect: tuple[int, int, int, int],
    conflict_hint: str = "",
) -> list[list[int]] | None:
    """One-shot vision read of the tightly cropped 9x9 Sudoku grid."""
    try:
        import vision
        l, t, r, b = board_rect
        pad = 8
        crop = Image.fromarray(img[max(0, t - pad):min(img.shape[0], b + pad), max(0, l - pad):min(img.shape[1], r + pad)])
        jpeg = vision._to_jpeg(crop, 896)
        extra = f"\nYour previous read had a conflict: {conflict_hint}. Double-check that row/column/box carefully." if conflict_hint else ""
        prompt = (
            "Read this 9x9 Sudoku puzzle accurately, row by row from top (row 1) to bottom (row 9), "
            "and left (col 1) to right (col 9). Use 0 for empty cells (ignore tiny corner pencil notes/candidates "
            "and highlight colors). Be extremely careful distinguishing 1/7, 3/8, 5/6, 6/8, 2/7, and 4/9."
            f"{extra}\n"
            "Reply ONLY with a JSON 9x9 array of integers (0..9), e.g. [[5,3,0,...],[6,0,0,...],...]."
        )
        ans = vision.ask(jpeg, prompt, detail="high")
        return _parse_grid_json(ans or "")
    except Exception:
        return None


def _reconcile_with_mask(grid: list[list[int]], filled_mask: list[list[bool]]) -> list[list[int]]:
    """Zero out stray digits that vision invented in cells verified empty locally."""
    out = [row[:] for row in grid]
    for r in range(9):
        for c in range(9):
            if not filled_mask[r][c] and out[r][c] != 0:
                out[r][c] = 0
    return out


def read_sudoku_clues(
    img: np.ndarray,
    board_rect: tuple[int, int, int, int],
) -> tuple[list[list[int]] | None, list[list[bool]], str]:
    """Read clues using local filled-cell mask + one-shot vision (fallback: offline templates).

    Returns (clues_or_none, filled_mask, reader_label).
    """
    filled_mask = detect_filled_mask(img, board_rect)
    givens_count = sum(1 for r in range(9) for c in range(9) if filled_mask[r][c])

    # Try vision first (accurate across every font, theme, and dark mode).
    v_grid = _vision_read_board(img, board_rect)
    if v_grid is not None:
        rec = _reconcile_with_mask(v_grid, filled_mask)
        if solve_sudoku(rec) is not None:
            return rec, filled_mask, "vision"
        # Retry once with exact conflict/unsolvable feedback
        conflicts = find_conflicts(rec)
        hint = "; ".join(conflicts[:3]) if conflicts else "the grid had no valid solution (likely one misread digit)"
        v_grid2 = _vision_read_board(img, board_rect, conflict_hint=hint)
        if v_grid2 is not None:
            rec2 = _reconcile_with_mask(v_grid2, filled_mask)
            if solve_sudoku(rec2) is not None:
                return rec2, filled_mask, "vision-retry"
        # Also test unreconciled vision read in case filled_mask missed a faint clue
        if solve_sudoku(v_grid) is not None:
            return v_grid, [[v_grid[r][c] != 0 for c in range(9)] for r in range(9)], "vision-raw"
        if v_grid2 is not None and solve_sudoku(v_grid2) is not None:
            return v_grid2, [[v_grid2[r][c] != 0 for c in range(9)] for r in range(9)], "vision-raw-retry"

    # Offline / no-vision fallback: local PIL template matching.
    l_grid = _local_read_board(img, board_rect, filled_mask)
    if givens_count > 0 and solve_sudoku(l_grid) is not None:
        return l_grid, filled_mask, "local-templates"

    return None, filled_mask, "failed"


# ---- Mouse & Keyboard Actions -----------------------------------------------

def _user_moved_mouse(last_set_xy: tuple[float, float] | None) -> bool:
    if last_set_xy is None:
        return False
    try:
        import win32api
        cx, cy = win32api.GetCursorPos()
        return math.hypot(cx - last_set_xy[0], cy - last_set_xy[1]) > USER_MOUSE_TAKEOVER_PX
    except Exception:
        return False


def _press_digit_vk(digit: int) -> None:
    """Send a genuine Win32 virtual-key + hardware scan-code press for 1..9 (works on React/canvas/browser apps)."""
    vk = ord(str(digit))
    scan = _user32.MapVirtualKeyW(vk, 0)
    _user32.keybd_event(vk, scan, 0, 0)
    time.sleep(0.022)
    _user32.keybd_event(vk, scan, 0x0002, 0)  # KEYEVENTF_KEYUP


def _fill_cell(
    board_screen: tuple[int, int, int, int],
    r: int,
    c: int,
    digit: int,
    visual: bool = True,
    prev_xy: tuple[float, float] | None = None,
) -> tuple[float, float]:
    import win32api
    import win32con

    l, t, rx, by = _cell_bounds(board_screen, r, c)
    cx = (l + rx) * 0.5
    cy = (t + by) * 0.5
    if visual and swipe_visual is not None and prev_xy is not None:
        try:
            swipe_visual(prev_xy[0], prev_xy[1], cx, cy, 0.055, board_screen)
        except Exception:
            pass
    win32api.SetCursorPos((int(round(cx)), int(round(cy))))
    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
    time.sleep(0.012)
    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
    time.sleep(0.035)
    _press_digit_vk(digit)
    return (cx, cy)


# ---- Tool Entry Point -------------------------------------------------------

def run(delay_ms: int = 45, visual_cursor: bool = True) -> str:
    if not read_window.listening():
        return "Refused: I am paused, so I did not play Sudoku."

    delay_s = max(15, min(250, int(delay_ms))) / 1000.0
    start_hwnd = int(_user32.GetForegroundWindow() or 0)
    title = _window_title(start_hwnd)
    bad = _is_non_game_window(title)
    if bad:
        return f"Refused: {bad}"

    win_rect = _input.foreground_rect()
    if win_rect is None:
        return "Failed: could not read the focused window bounds."

    try:
        img, clamped = _grab_window_rgb(win_rect)
    except Exception as exc:
        return f"Failed: could not capture the screen ({exc})."

    board_rect = detect_sudoku_grid(img)
    if board_rect is None:
        board_rect = _vision_find_board(img)
    if board_rect is None:
        return "Failed: could not find a live 9x9 Sudoku grid. Make sure the full board is visible, then try again."

    is_killer = "killer" in title.lower()
    solved = None
    clues = None
    reader = ""
    empty_cells: list[tuple[int, int]] = []
    t_solve = time.perf_counter()

    if not is_killer:
        clues, filled_mask, reader = read_sudoku_clues(img, board_rect)
        if clues is not None:
            givens_count = sum(1 for r in range(9) for c in range(9) if clues[r][c] != 0)
            if givens_count >= 17:
                empty_cells = [(r, c) for r in range(9) for c in range(9) if clues[r][c] == 0]
                if not empty_cells:
                    return "This Sudoku board is already filled."
                solved = solve_sudoku(clues)
            else:
                is_killer = True

    if is_killer:
        cages, c_err = _vision_read_killer_cages(img, board_rect)
        if cages is None:
            cages, c_err = _vision_read_killer_cages(img, board_rect, error_hint=c_err or "")
        if cages is None:
            return f"Refused: could not validate Killer Sudoku cages ({c_err})."
        base_grid = [[0] * 9 for _ in range(9)]
        clues = base_grid
        solved = solve_killer_sudoku(cages, base_grid)
        reader = f"killer-vision ({len(cages)} cages, sum=405)"
        if solved is None:
            return "Failed: the parsed Killer Sudoku cages (sum=405) have no valid solution."
        empty_cells = [(r, c) for r in range(9) for c in range(9) if clues[r][c] == 0]

    solve_ms = (time.perf_counter() - t_solve) * 1000.0
    if clues is None or solved is None:
        return "Failed: could not read a valid, solvable Sudoku puzzle from the board. Make sure digits are clear and unobstructed."

    cl, ct, _, _ = clamped
    board_screen = (cl + board_rect[0], ct + board_rect[1], cl + board_rect[2], ct + board_rect[3])

    filled_count = 0
    prev_xy: tuple[float, float] | None = None
    t0 = time.perf_counter()

    # Live probe on the very first empty cell: verify DIGIT INK actually appeared (not just a blue/orange click highlight!)
    r0, c0 = empty_cells[0]
    d0 = solved[r0][c0]
    tl, tt, tr, tb = _cell_bounds(board_rect, r0, c0)
    prev_xy = _fill_cell(board_screen, r0, c0, d0, visual=visual_cursor, prev_xy=prev_xy)
    filled_count += 1
    time.sleep(0.28)
    try:
        after_img, _ = _grab_window_rgb(clamped)
        after_cell = after_img[max(0, tt):min(after_img.shape[0], tb), max(0, tl):min(after_img.shape[1], tr)]
        digit_appeared = _is_cell_filled(after_cell)
    except Exception:
        digit_appeared = True

    if not digit_appeared:
        # Retry once with slightly longer settle in case the browser tab needed a frame to focus the board.
        time.sleep(0.10)
        _press_digit_vk(d0)
        time.sleep(0.25)
        try:
            after_img2, _ = _grab_window_rgb(clamped)
            after_cell2 = after_img2[max(0, tt):min(after_img2.shape[0], tb), max(0, tl):min(after_img2.shape[1], tr)]
            digit_appeared = _is_cell_filled(after_cell2)
        except Exception:
            digit_appeared = True

    if not digit_appeared:
        return (
            f"Refused: '{title}' highlighted or ignored my click without entering a digit — "
            "looks like a static picture, wrong input mode (e.g. pencil/notes), or keyboard input was blocked."
        )

    # Track initial board luminance so a dimmed "Game Over" modal stops filling immediately.
    init_board_luma = float(img[board_rect[1]:board_rect[3], board_rect[0]:board_rect[2]].mean())
    for idx, (r, c) in enumerate(empty_cells[1:], start=1):
        if not read_window.listening():
            return f"Stopped (paused) after filling {filled_count}/{len(empty_cells)} cells."
        if int(_user32.GetForegroundWindow() or 0) != start_hwnd:
            return f"Stopped (window focus changed) after filling {filled_count}/{len(empty_cells)} cells."
        if _user_moved_mouse(prev_xy):
            return f"Stopped (you moved the mouse) after filling {filled_count}/{len(empty_cells)} cells."
        if idx % 3 == 0:
            try:
                chk_img, _ = _grab_window_rgb(clamped)
                cur_luma = float(chk_img[board_rect[1]:board_rect[3], board_rect[0]:board_rect[2]].mean())
                if init_board_luma > 90.0 and cur_luma < init_board_luma * 0.72:
                    return f"Stopped (board dimmed / popup appeared) after filling {filled_count}/{len(empty_cells)} cells."
            except Exception:
                pass
        prev_xy = _fill_cell(board_screen, r, c, solved[r][c], visual=visual_cursor, prev_xy=prev_xy)
        filled_count += 1
        time.sleep(delay_s)

    dt = time.perf_counter() - t0
    return f"Solved Sudoku! Filled {filled_count} cells in {dt:.1f}s (solver {solve_ms:.1f} ms, read via {reader})."
