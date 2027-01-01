"""play_minesweeper: local constraint-propagation + CSP probability solver for Minesweeper (browser OR desktop app).

Works on Classic Windows Minesweeper, minesweeperonline.com, minesweeper.online, Google Minesweeper
(green/tan checkerboard), and dark-mode clones — zero per-move LLM calls, no Hands mode or approval needed:
  1. Theme-agnostic local grid detector (mss + numpy, in-memory only):
     - Handles beveled classic grids, crisp bordered grids, AND borderless checkerboard grids (Google Minesweeper).
     - Recovers exact (rows, cols) for Beginner (9x9), Intermediate (16x16), Expert (30x16), Google (10x8/18x14/24x20),
       and custom sizes.
  2. Pure-Python solver:
     - Local rule propagation (all-safe / all-mine neighbors).
     - Coupled subset subtraction (S_a subset S_b => S_b \\ S_a constraint).
     - Exact connected-component CSP backtracking (finds 100%-certain moves AND exact mine probabilities when forced to guess).
  3. Fast cell classifier & digit reader (1..8 via HSV color + neutral-ink separation, plus flag & blast detection).

Anti-fake / static-picture guard (3 layers):
  1. Rejects image viewers, editors, PDF readers, desktop wallpaper, and static image tabs immediately.
  2. Live probe verification: checks that the first click actually changes the board pixels.
  3. Strict focus lock & Pause gate: checks read_window.listening() and GetForegroundWindow() == start_hwnd
     before every single click.
"""

from __future__ import annotations

import colorsys
import ctypes
import math
import time
from collections import defaultdict, deque
from typing import Callable

import mss
import numpy as np

from . import _input, read_window

PERMISSION = "safe"
ABILITY = "play and solve a live Minesweeper game locally using constraint propagation and CSP probability"
SILENT = True
TERMINAL = False

# main.py wires this to ghost.swipe_async(x0, y0, x1, y1, dur_s, bounds_rect) — non-blocking visual cue only.
swipe_visual: Callable[..., None] | None = None

_MSS = getattr(mss, "MSS", None) or mss.mss
_user32 = ctypes.windll.user32
_user32.GetForegroundWindow.restype = ctypes.c_void_p

# Cell state constants
UNKNOWN = -1
FLAGGED = -2
BOOM = -3

MAX_COMPONENT_VARS = 18  # exact CSP backtracking cap per connected component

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

_NEIGHBORS_8 = ((-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1))

SCHEMA = {
    "type": "function",
    "name": "play_minesweeper",
    "description": (
        "Play and solve a live Minesweeper game in the focused browser tab or desktop app locally using "
        "constraint propagation, subset subtraction, and exact CSP backtracking (0 LLM calls per move). "
        "Supports Classic Minesweeper, minesweeperonline.com, minesweeper.online, and Google Minesweeper. "
        "Refuses static images/screenshots and stops immediately on Pause or focus change. "
        "ONLY call when I explicitly ask you to play or solve Minesweeper for me — for questions like "
        "'what does this Minesweeper show?', 'help me with this board', or 'give me a hint', use look_screen instead. "
        "No Hands mode or confirmation needed."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "max_clicks": {
                "type": "integer",
                "description": "Safety cap on total clicks (default 450; up to 1000).",
            },
            "flag_mines": {
                "type": "boolean",
                "description": "Right-click deduced mines visually with flags (default true).",
            },
            "visual_cursor": {
                "type": "boolean",
                "description": "Glide the ghost cursor softly between clicks.",
            },
        },
        "required": ["max_clicks", "flag_mines", "visual_cursor"],
        "additionalProperties": False,
    },
    "strict": True,
}


# ---- Pure-Python Minesweeper CSP Solver -------------------------------------

def _neighbors(r: int, c: int, rows: int, cols: int) -> list[tuple[int, int]]:
    out = []
    for dr, dc in _NEIGHBORS_8:
        nr, nc = r + dr, c + dc
        if 0 <= nr < rows and 0 <= nc < cols:
            out.append((nr, nc))
    return out


def _build_constraints(
    board: list[list[int]],
    known_mines: set[tuple[int, int]],
) -> list[tuple[frozenset[tuple[int, int]], int]]:
    rows = len(board)
    cols = len(board[0]) if rows else 0
    seen: set[tuple[frozenset[tuple[int, int]], int]] = set()
    cons: list[tuple[frozenset[tuple[int, int]], int]] = []
    for r in range(rows):
        for c in range(cols):
            val = board[r][c]
            if not (1 <= val <= 8):
                continue
            unk = []
            mines = 0
            for nb in _neighbors(r, c, rows, cols):
                if nb in known_mines or board[nb[0]][nb[1]] == FLAGGED:
                    mines += 1
                elif board[nb[0]][nb[1]] == UNKNOWN:
                    unk.append(nb)
            rem = val - mines
            if unk and 0 <= rem <= len(unk):
                key = (frozenset(unk), rem)
                if key not in seen:
                    seen.add(key)
                    cons.append(key)
    return cons


def _csp_components(
    cons: list[tuple[frozenset[tuple[int, int]], int]],
) -> tuple[set[tuple[int, int]], set[tuple[int, int]], dict[tuple[int, int], float]]:
    """Split frontier constraints into connected components and run exact backtracking where tractable."""
    safe: set[tuple[int, int]] = set()
    mines: set[tuple[int, int]] = set()
    probs: dict[tuple[int, int], float] = {}

    if not cons:
        return safe, mines, probs

    # Build variable -> constraint index adjacency
    var_to_cons: dict[tuple[int, int], list[int]] = defaultdict(list)
    for idx, (s, _) in enumerate(cons):
        for v in s:
            var_to_cons[v].append(idx)

    visited_c: set[int] = set()
    for start_c in range(len(cons)):
        if start_c in visited_c:
            continue
        comp_c: list[int] = []
        comp_v: set[tuple[int, int]] = set()
        stack = [start_c]
        visited_c.add(start_c)
        while stack:
            ci = stack.pop()
            comp_c.append(ci)
            for v in cons[ci][0]:
                if v not in comp_v:
                    comp_v.add(v)
                    for ni in var_to_cons[v]:
                        if ni not in visited_c:
                            visited_c.add(ni)
                            stack.append(ni)

        if len(comp_v) > MAX_COMPONENT_VARS:
            # Too large for exact enumeration: estimate risk from local constraint ratios
            for v in comp_v:
                ratios = [cons[ci][1] / max(1, len(cons[ci][0])) for ci in var_to_cons[v]]
                probs[v] = sum(ratios) / len(ratios)
            continue

        vars_list = sorted(comp_v)
        v_idx = {v: i for i, v in enumerate(vars_list)}
        n_vars = len(vars_list)
        # Convert constraints to indexed lists for ultra-fast backtracking
        local_cons: list[tuple[list[int], int]] = [
            ([v_idx[v] for v in cons[ci][0]], cons[ci][1]) for ci in comp_c
        ]
        var_cons: list[list[int]] = [[] for _ in range(n_vars)]
        for li, (vs, _) in enumerate(local_cons):
            for vi in vs:
                var_cons[vi].append(li)

        assign = [-1] * n_vars
        mine_hits = [0] * n_vars
        total_sols = 0

        def _consistent(vi: int) -> bool:
            for li in var_cons[vi]:
                vs, req = local_cons[li]
                m_cnt = 0
                u_cnt = 0
                for j in vs:
                    a = assign[j]
                    if a == 1:
                        m_cnt += 1
                    elif a == -1:
                        u_cnt += 1
                if m_cnt > req or m_cnt + u_cnt < req:
                    return False
            return True

        def _bt(pos: int) -> None:
            nonlocal total_sols
            if pos == n_vars:
                total_sols += 1
                for j in range(n_vars):
                    if assign[j] == 1:
                        mine_hits[j] += 1
                return
            for val in (0, 1):
                assign[pos] = val
                if _consistent(pos):
                    _bt(pos + 1)
            assign[pos] = -1

        _bt(0)
        if total_sols > 0:
            for j, v in enumerate(vars_list):
                p = mine_hits[j] / total_sols
                probs[v] = p
                if mine_hits[j] == 0:
                    safe.add(v)
                elif mine_hits[j] == total_sols:
                    mines.add(v)

    return safe, mines, probs


def _csp_global_mine_count(
    board: list[list[int]],
    known_mines: set[tuple[int, int]],
    cons: list[tuple[frozenset[tuple[int, int]], int]],
    total_mines: int,
) -> tuple[set[tuple[int, int]], set[tuple[int, int]], dict[tuple[int, int], float]]:
    """Exact global mine-count CSP across all frontier components + untouched interior cells."""
    rows = len(board)
    cols = len(board[0]) if rows else 0
    all_unk = [
        (r, c)
        for r in range(rows)
        for c in range(cols)
        if board[r][c] == UNKNOWN and (r, c) not in known_mines
    ]
    rem_total = total_mines - len(known_mines)
    safe: set[tuple[int, int]] = set()
    mines: set[tuple[int, int]] = set()
    probs: dict[tuple[int, int], float] = {}

    if not all_unk or rem_total < 0 or rem_total > len(all_unk):
        return safe, mines, probs
    if rem_total == 0:
        return set(all_unk), mines, {v: 0.0 for v in all_unk}
    if rem_total == len(all_unk):
        return safe, set(all_unk), {v: 1.0 for v in all_unk}

    # Group frontier constraints into connected components.
    frontier_set: set[tuple[int, int]] = set()
    var_to_cons: dict[tuple[int, int], list[int]] = defaultdict(list)
    for idx, (s, _) in enumerate(cons):
        for v in s:
            frontier_set.add(v)
            var_to_cons[v].append(idx)
    interior = [v for v in all_unk if v not in frontier_set]
    n_int = len(interior)

    comp_data: list[tuple[list[tuple[int, int]], dict[int, tuple[int, list[int]]]]] = []
    visited_c: set[int] = set()
    for start_c in range(len(cons)):
        if start_c in visited_c:
            continue
        comp_c: list[int] = []
        comp_v: set[tuple[int, int]] = set()
        stack = [start_c]
        visited_c.add(start_c)
        while stack:
            ci = stack.pop()
            comp_c.append(ci)
            for v in cons[ci][0]:
                if v not in comp_v:
                    comp_v.add(v)
                    for ni in var_to_cons[v]:
                        if ni not in visited_c:
                            visited_c.add(ni)
                            stack.append(ni)
        if len(comp_v) > MAX_COMPONENT_VARS:
            return safe, mines, probs  # fallback to local CSP when a single frontier explodes

        vars_list = sorted(comp_v)
        v_idx = {v: i for i, v in enumerate(vars_list)}
        local_cons = [([v_idx[v] for v in cons[ci][0]], cons[ci][1]) for ci in comp_c]
        var_cons: list[list[int]] = [[] for _ in range(len(vars_list))]
        for li, (vs, _) in enumerate(local_cons):
            for vi in vs:
                var_cons[vi].append(li)

        # Enumerate valid solutions per component bucketed by mine count k.
        by_k: dict[int, tuple[int, list[int]]] = {}
        assign = [-1] * len(vars_list)
        acc_cnt: dict[int, int] = defaultdict(int)
        acc_hits: dict[int, list[int]] = defaultdict(lambda: [0] * len(vars_list))

        def _ok(vi: int) -> bool:
            for li in var_cons[vi]:
                vs, req = local_cons[li]
                m_cnt = u_cnt = 0
                for j in vs:
                    a = assign[j]
                    if a == 1:
                        m_cnt += 1
                    elif a == -1:
                        u_cnt += 1
                if m_cnt > req or m_cnt + u_cnt < req:
                    return False
            return True

        def _bt(pos: int, cur_m: int) -> None:
            if cur_m > rem_total:
                return
            if pos == len(vars_list):
                acc_cnt[cur_m] += 1
                hits = acc_hits[cur_m]
                for j in range(len(vars_list)):
                    if assign[j] == 1:
                        hits[j] += 1
                return
            for val in (0, 1):
                assign[pos] = val
                if _ok(pos):
                    _bt(pos + 1, cur_m + val)
            assign[pos] = -1

        _bt(0, 0)
        if not acc_cnt:
            return safe, mines, probs
        for k, cnt in acc_cnt.items():
            by_k[k] = (cnt, acc_hits[k])
        comp_data.append((vars_list, by_k))

    # DP combine component mine-count distributions with C(n_int, k_int) interior ways!
    n_comp = len(comp_data)
    prefix: list[dict[int, int]] = [{0: 1}]
    for _, by_k in comp_data:
        prev = prefix[-1]
        nxt: dict[int, int] = defaultdict(int)
        for s_prev, w_prev in prev.items():
            for k, (cnt, _) in by_k.items():
                if s_prev + k <= rem_total:
                    nxt[s_prev + k] += w_prev * cnt
        prefix.append(dict(nxt))

    suffix: list[dict[int, int]] = [{} for _ in range(n_comp + 1)]
    suffix[n_comp] = {0: 1}
    for i in range(n_comp - 1, -1, -1):
        _, by_k = comp_data[i]
        nxt_s = suffix[i + 1]
        cur_s: dict[int, int] = defaultdict(int)
        for s_after, w_after in nxt_s.items():
            for k, (cnt, _) in by_k.items():
                if s_after + k <= rem_total:
                    cur_s[s_after + k] += w_after * cnt
        suffix[i] = dict(cur_s)

    total_ways = 0
    int_mine_ways = 0
    for f_sum, w_front in prefix[n_comp].items():
        k_int = rem_total - f_sum
        if 0 <= k_int <= n_int:
            ways = w_front * math.comb(n_int, k_int)
            total_ways += ways
            int_mine_ways += ways * k_int

    if total_ways == 0:
        return safe, mines, probs

    # Compute exact posterior mine probability for every frontier cell.
    for i, (vars_list, by_k) in enumerate(comp_data):
        other: dict[int, int] = defaultdict(int)
        for s_pre, w_pre in prefix[i].items():
            for s_suf, w_suf in suffix[i + 1].items():
                if s_pre + s_suf <= rem_total:
                    other[s_pre + s_suf] += w_pre * w_suf
        cell_ways = [0] * len(vars_list)
        for k, (_cnt, hits) in by_k.items():
            mult = 0
            for s_other, w_other in other.items():
                k_int = rem_total - (s_other + k)
                if 0 <= k_int <= n_int:
                    mult += w_other * math.comb(n_int, k_int)
            if mult:
                for j in range(len(vars_list)):
                    cell_ways[j] += hits[j] * mult
        for j, v in enumerate(vars_list):
            p = cell_ways[j] / float(total_ways)
            probs[v] = p
            if cell_ways[j] == 0:
                safe.add(v)
            elif cell_ways[j] == total_ways:
                mines.add(v)

    # Interior untouched cells share exact probability E[k_int] / n_int.
    if n_int > 0:
        p_int = int_mine_ways / float(total_ways * n_int)
        for v in interior:
            probs[v] = p_int
            if int_mine_ways == 0:
                safe.add(v)
            elif int_mine_ways == total_ways * n_int:
                mines.add(v)

    return safe, mines, probs


def find_chord_targets(
    board: list[list[int]],
    known_mines: set[tuple[int, int]],
    safe_cells: set[tuple[int, int]],
) -> tuple[list[tuple[int, int]], set[tuple[int, int]]]:
    """Find satisfied number cells eligible for single-click chording, plus which safe cells they cover."""
    rows = len(board)
    cols = len(board[0]) if rows else 0
    chords: list[tuple[int, int]] = []
    covered: set[tuple[int, int]] = set()
    for r in range(rows):
        for c in range(cols):
            val = board[r][c]
            if not (1 <= val <= 8):
                continue
            nbs = _neighbors(r, c, rows, cols)
            flagged = sum(1 for nb in nbs if board[nb[0]][nb[1]] == FLAGGED)
            if flagged != val:
                continue
            unrevealed = [nb for nb in nbs if board[nb[0]][nb[1]] == UNKNOWN]
            if not unrevealed:
                continue
            # Only chord if every remaining unrevealed neighbor is proven safe (never chord a guess!).
            if all(nb in safe_cells and nb not in known_mines for nb in unrevealed):
                chords.append((r, c))
                covered.update(unrevealed)
    return chords, covered


def solve_step(
    board: list[list[int]],
    known_mines: set[tuple[int, int]],
    total_mines: int | None = None,
) -> tuple[list[tuple[int, int]], list[tuple[int, int]], tuple[int, int] | None, float]:
    """Analyze current board and return (safe_cells, mine_cells, forced_guess, guess_risk)."""
    rows = len(board)
    cols = len(board[0]) if rows else 0
    safe: set[tuple[int, int]] = set()
    mines: set[tuple[int, int]] = set()
    work_mines = set(known_mines)

    # Pass 1 + Pass 2 (fixed-point propagation + subset subtraction)
    changed = True
    while changed:
        changed = False
        cons = _build_constraints(board, work_mines)
        for s, rem in cons:
            if rem == 0:
                for cell in s:
                    if cell not in safe:
                        safe.add(cell)
                        changed = True
            elif rem == len(s):
                for cell in s:
                    if cell not in work_mines:
                        work_mines.add(cell)
                        mines.add(cell)
                        changed = True

        # Pairwise subset subtraction: if S_a subset S_b, derive (S_b - S_a, rem_b - rem_a)
        n = len(cons)
        for i in range(n):
            sa, ra = cons[i]
            if len(sa) > 6:
                continue
            for j in range(n):
                if i == j:
                    continue
                sb, rb = cons[j]
                if len(sa) < len(sb) and sa.issubset(sb):
                    diff = sb - sa
                    drem = rb - ra
                    if drem == 0:
                        for cell in diff:
                            if cell not in safe:
                                safe.add(cell)
                                changed = True
                    elif drem == len(diff):
                        for cell in diff:
                            if cell not in work_mines:
                                work_mines.add(cell)
                                mines.add(cell)
                                changed = True

    if safe or mines:
        # Remove anything already flagged on board from outgoing mines
        new_mines = sorted(m for m in mines if board[m[0]][m[1]] != FLAGGED)
        return sorted(safe), new_mines, None, 0.0

    # Pass 3: Exact connected-component CSP (plus global mine-count CSP when total_mines is known!)
    cons = _build_constraints(board, work_mines)
    if total_mines is not None and total_mines > 0:
        g_safe, g_mines, g_probs = _csp_global_mine_count(board, work_mines, cons, total_mines)
        if g_safe or g_mines:
            new_mines = sorted(m for m in g_mines if board[m[0]][m[1]] != FLAGGED)
            return sorted(g_safe), new_mines, None, 0.0
        probs = g_probs
    else:
        probs = {}
    if not probs:
        csp_safe, csp_mines, probs = _csp_components(cons)
        if csp_safe or csp_mines:
            new_mines = sorted(m for m in csp_mines if board[m[0]][m[1]] != FLAGGED)
            return sorted(csp_safe), new_mines, None, 0.0

    # Pass 4: Forced guess — pick lowest exact mine probability (center on empty board)
    all_unk = [
        (r, c)
        for r in range(rows)
        for c in range(cols)
        if board[r][c] == UNKNOWN and (r, c) not in work_mines
    ]
    if not all_unk:
        return [], [], None, 0.0
    has_revealed = any(board[r][c] >= 0 for r in range(rows) for c in range(cols))
    if not has_revealed:
        return [], [], (rows // 2, cols // 2), 0.0

    if probs:
        best_cell, best_p = min(
            ((v, probs[v]) for v in all_unk if v in probs),
            key=lambda kv: (kv[1], -abs(kv[0][0] - rows * 0.5) - abs(kv[0][1] - cols * 0.5)),
        )
        # If every constrained cell is risky (>= 0.35), prefer an untouched corner/interior cell when available
        non_frontier = [v for v in all_unk if v not in probs]
        if best_p >= 0.35 and non_frontier:
            corners = [v for v in non_frontier if v in ((0, 0), (0, cols - 1), (rows - 1, 0), (rows - 1, cols - 1))]
            pick = corners[0] if corners else non_frontier[0]
            return [], [], pick, best_p
        return [], [], best_cell, best_p

    # No constraints at all (e.g. isolated remaining pocket): pick corner or first unknown
    corners = [v for v in all_unk if v in ((0, 0), (0, cols - 1), (rows - 1, 0), (rows - 1, cols - 1))]
    return [], [], (corners[0] if corners else all_unk[0]), 0.5


# ---- Screen Capture & Theme-Agnostic Grid Detection -------------------------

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
            return f"'{title}' looks like a viewer/editor or wallpaper, not a live Minesweeper game."
    for ext in _STATIC_IMAGE_EXTS:
        if ext in low:
            return f"'{title}' looks like a static image file, not a live Minesweeper game."
    return None


def _grab_window_rgb(rect: tuple[int, int, int, int]) -> tuple[np.ndarray, tuple[int, int, int, int]]:
    l, t, r, b = rect
    with _MSS() as sct:
        mon = sct.monitors[1]
        ml, mt = int(mon["left"]), int(mon["top"])
        mr, mb = ml + int(mon["width"]), mt + int(mon["height"])
        cl, ct, cr, cb = max(ml, l), max(mt, t), min(mr, r), min(mb, b)
        if cr - cl < 160 or cb - ct < 160:
            raise ValueError("focused window is too small to contain a Minesweeper board.")
        shot = sct.grab({"left": cl, "top": ct, "width": cr - cl, "height": cb - ct})
    arr = np.frombuffer(shot.bgra, dtype=np.uint8).reshape(shot.height, shot.width, 4)[:, :, [2, 1, 0]]
    return arr.copy(), (cl, ct, cr, cb)


def _find_periodic_ticks(signal_1d: np.ndarray, min_step: int = 16, max_step: int = 90) -> tuple[int, int, float, int] | None:
    """Detect the strongest evenly-spaced periodic grid-line sequence along a 1D edge-density profile.
    Returns (start_px, end_px, step_px, count_cells) or None."""
    n = len(signal_1d)
    if n < min_step * 6:
        return None
    thresh = max(0.35, float(np.percentile(signal_1d, 90)) * 0.55)
    # Collapse adjacent above-threshold samples into single peak centers
    peaks: list[int] = []
    i = 0
    while i < n:
        if signal_1d[i] >= thresh:
            j = i
            best_k = i
            while j < n and signal_1d[j] >= thresh:
                if signal_1d[j] > signal_1d[best_k]:
                    best_k = j
                j += 1
            peaks.append(best_k)
            i = j
        else:
            i += 1
    if len(peaks) < 7:
        return None

    # Merge double-edge bevel peaks (e.g. shadow + highlight 2-5px apart on classic raised tiles).
    merged: list[int] = [peaks[0]]
    min_cluster = max(6, min_step // 2)
    for pk in peaks[1:]:
        if pk - merged[-1] < min_cluster:
            if signal_1d[pk] > signal_1d[merged[-1]]:
                merged[-1] = pk
        else:
            merged.append(pk)
    peaks = merged
    if len(peaks) < 7:
        return None

    # Find longest contiguous run of nearly-constant step sizes
    best_run: tuple[int, int, float, int] | None = None
    best_score = -1.0
    for idx in range(len(peaks) - 1):
        step = peaks[idx + 1] - peaks[idx]
        if not (min_step <= step <= max_step):
            continue
        run_pts = [peaks[idx], peaks[idx + 1]]
        cur = peaks[idx + 1]
        for nxt in peaks[idx + 2:]:
            d = nxt - cur
            if abs(d - step) <= max(2.5, step * 0.14):
                run_pts.append(nxt)
                cur = nxt
            elif d > step * 1.25:
                break
        n_cells = len(run_pts) - 1
        if n_cells < 6:
            continue
        avg_step = (run_pts[-1] - run_pts[0]) / float(n_cells)
        reg_err = sum(abs((run_pts[k + 1] - run_pts[k]) - avg_step) for k in range(n_cells)) / n_cells
        if reg_err > max(2.2, avg_step * 0.08):
            continue
        score = n_cells * 10.0 - reg_err * 8.0
        if score > best_score:
            best_score = score
            best_run = (run_pts[0], run_pts[-1], avg_step, n_cells)
    return best_run


def _find_dense_grid_components(gx: np.ndarray, gy: np.ndarray, block: int = 16) -> list[tuple[int, int, int, int]]:
    """Find compact 2D regions packed with both horizontal & vertical edges (ignores sidebars/headers)."""
    H, W = gx.shape
    bh, bw = H // block, W // block
    if bh < 4 or bw < 4:
        return []
    gx_b = gx[:bh * block, :bw * block].reshape(bh, block, bw, block).mean(axis=(1, 3))
    gy_b = gy[:bh * block, :bw * block].reshape(bh, block, bw, block).mean(axis=(1, 3))
    both = (gx_b >= 0.05) & (gy_b >= 0.05)
    vis = np.zeros_like(both)
    comps: list[tuple[int, int, int, int, int]] = []
    for r in range(bh):
        for c in range(bw):
            if both[r, c] and not vis[r, c]:
                q = deque([(r, c)])
                vis[r, c] = True
                pts = []
                while q:
                    cr, cc = q.popleft()
                    pts.append((cr, cc))
                    for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                        nr, nc = cr + dr, cc + dc
                        if 0 <= nr < bh and 0 <= nc < bw and both[nr, nc] and not vis[nr, nc]:
                            vis[nr, nc] = True
                            q.append((nr, nc))
                if len(pts) >= 24:
                    rs = [x[0] for x in pts]
                    cs = [x[1] for x in pts]
                    xl, yt = min(cs) * block, min(rs) * block
                    xr, yb = (max(cs) + 1) * block, (max(rs) + 1) * block
                    if (xr - xl) >= 120 and (yb - yt) >= 120:
                        comps.append((len(pts), yt, yb, xl, xr))
    comps.sort(reverse=True)
    return [
        (max(0, yt - block), min(H, yb + block), max(0, xl - block), min(W, xr + block))
        for _, yt, yb, xl, xr in comps[:6]
    ]


def _expand_grid_bounds(
    gx: np.ndarray,
    gy: np.ndarray,
    rect: tuple[int, int, int, int],
    rows_n: int,
    cols_n: int,
    sx: float,
    sy: float,
) -> tuple[tuple[int, int, int, int], int, int]:
    """Snap outward along exact periodic steps if an outer tile row/column border sat just below threshold."""
    H, W = gx.shape
    l, t, r, b = rect

    def _has_vline(x_est: float, yt: int, yb: int) -> int | None:
        xi = int(round(x_est))
        x0, x1 = max(0, xi - 5), min(W, xi + 6)
        if x1 <= x0:
            return None
        prof = gx[max(0, yt + 4):min(H, yb - 4), x0:x1].mean(axis=0)
        k = int(np.argmax(prof))
        if float(prof[k]) < 0.35:
            return None
        # Confirm interior horizontal row dividers actually run through this new column strip (blocks outer chrome)
        nx = x0 + k
        cx0, cx1 = (nx + 4, min(W, int(round(l - 4)))) if x_est < l else (max(0, int(round(r + 4))), nx - 4)
        if cx1 > cx0 + 6:
            hits = sum(
                1 for ri in range(1, rows_n)
                if gy[max(0, int(round(t + ri * sy)) - 2):min(H, int(round(t + ri * sy)) + 3), cx0:cx1].max(axis=0).mean() >= 0.45
            )
            if hits < max(2, int(rows_n * 0.5)):
                return None
        return nx

    def _has_hline(y_est: float, xl: int, xr: int) -> int | None:
        yi = int(round(y_est))
        y0, y1 = max(0, yi - 5), min(H, yi + 6)
        if y1 <= y0:
            return None
        prof = gy[y0:y1, max(0, xl + 4):min(W, xr - 4)].mean(axis=1)
        k = int(np.argmax(prof))
        if float(prof[k]) < 0.35:
            return None
        # Confirm interior vertical column dividers actually run through this new row strip (blocks LED/smiley header!)
        ny = y0 + k
        ry0, ry1 = (ny + 4, min(H, int(round(t - 4)))) if y_est < t else (max(0, int(round(b + 4))), ny - 4)
        if ry1 > ry0 + 6:
            hits = sum(
                1 for ci in range(1, cols_n)
                if gx[ry0:ry1, max(0, int(round(l + ci * sx)) - 2):min(W, int(round(l + ci * sx)) + 3)].max(axis=1).mean() >= 0.45
            )
            if hits < max(2, int(cols_n * 0.5)):
                return None
        return ny

    while cols_n < 40:
        nl = _has_vline(l - sx, t, b)
        if nl is None or (l - nl) < sx * 0.72:
            break
        l = nl
        cols_n += 1
    while cols_n < 40:
        nr = _has_vline(r + sx, t, b)
        if nr is None or (nr - r) < sx * 0.72:
            break
        r = nr
        cols_n += 1
    while rows_n < 30:
        nt = _has_hline(t - sy, l, r)
        if nt is None or (t - nt) < sy * 0.72:
            break
        t = nt
        rows_n += 1
    while rows_n < 30:
        nb = _has_hline(b + sy, l, r)
        if nb is None or (nb - b) < sy * 0.72:
            break
        b = nb
        rows_n += 1
    return (l, t, r, b), rows_n, cols_n


def detect_minesweeper_grid(img: np.ndarray) -> tuple[tuple[int, int, int, int], int, int, str] | None:
    """Detect a Minesweeper grid in RGB uint8 image.
    Returns (board_rect=(l, t, r, b), rows, cols, theme_hint) or None.
    Works for Classic/bordered grids, minesweeper.online (light & dark), AND Google Minesweeper checkerboards."""
    H, W, _ = img.shape
    f = img.astype(np.float32)

    # First check for Google Minesweeper checkerboard (high-saturation alternating green/tan)
    r_ch, g_ch, b_ch = f[:, :, 0], f[:, :, 1], f[:, :, 2]
    is_google_green = (g_ch > r_ch + 18.0) & (g_ch > b_ch + 45.0) & (g_ch >= 140.0) & (r_ch >= 90.0)
    is_google_tan = (r_ch > g_ch + 12.0) & (g_ch > b_ch + 20.0) & (r_ch >= 180.0) & (b_ch <= 190.0)
    google_mask = is_google_green | is_google_tan
    if google_mask.mean() > 0.08:
        rows_m = np.flatnonzero(google_mask.mean(axis=1) > 0.18)
        cols_m = np.flatnonzero(google_mask.mean(axis=0) > 0.18)
        if len(rows_m) >= 2 and (rows_m[-1] - rows_m[0]) > 100 and len(cols_m) >= 2 and (cols_m[-1] - cols_m[0]) > 100:
            gt, gb = int(rows_m[0]), int(rows_m[-1]) + 1
            gl, gr = int(cols_m[0]), int(cols_m[-1]) + 1
            sub = f[gt:gb, gl:gr]
            # Alternating checkerboard produces sharp color steps at every single cell boundary!
            gx = np.abs(np.diff(sub, axis=1, prepend=sub[:, :1])).max(axis=2) >= 6.0
            gy = np.abs(np.diff(sub, axis=0, prepend=sub[:1, :])).max(axis=2) >= 6.0
            xs_step = _find_periodic_ticks(gx.mean(axis=0), min_step=18, max_step=90)
            ys_step = _find_periodic_ticks(gy.mean(axis=1), min_step=18, max_step=90)
            if xs_step and ys_step:
                sx = xs_step[2]
                sy = ys_step[2]
                if 0.85 <= sx / sy <= 1.18:
                    cols_n = max(6, int(round((gr - gl) / sx)))
                    rows_n = max(6, int(round((gb - gt) / sy)))
                    if 6 <= cols_n <= 40 and 6 <= rows_n <= 30:
                        return ((gl, gt, gr, gb), rows_n, cols_n, "google")

    # Generic sharp-edge grid detector (Classic Windows, minesweeperonline.com, minesweeper.online, dark clones)
    gx_full = np.abs(np.diff(f, axis=1, prepend=f[:, :1])).max(axis=2) >= 10.0
    gy_full = np.abs(np.diff(f, axis=0, prepend=f[:1, :])).max(axis=2) >= 10.0

    # Priority 1: compact 2D tile clusters (ignores browser sidebars, headers, and full-height border lines!)
    search_bands = _find_dense_grid_components(gx_full, gy_full, block=16)
    # Priority 2: overall high-energy band (padded so outer borders aren't clipped)
    row_e = gy_full.mean(axis=1)
    col_e = gx_full.mean(axis=0)
    ry = np.flatnonzero(row_e >= max(0.08, float(np.percentile(row_e, 60)) * 0.5))
    cx = np.flatnonzero(col_e >= max(0.08, float(np.percentile(col_e, 60)) * 0.5))
    if len(ry) >= 2 and (ry[-1] - ry[0]) > 100 and len(cx) >= 2 and (cx[-1] - cx[0]) > 100:
        search_bands.append((max(0, int(ry[0]) - 8), min(H, int(ry[-1]) + 9), max(0, int(cx[0]) - 8), min(W, int(cx[-1]) + 9)))
    search_bands.append((0, H, 0, W))

    for yt, yb, xl, xr in search_bands:
        if yb - yt < 120 or xr - xl < 120:
            continue
        sub_gx = gx_full[yt:yb, xl:xr]
        sub_gy = gy_full[yt:yb, xl:xr]
        x_res = _find_periodic_ticks(sub_gx.mean(axis=0), min_step=16, max_step=80)
        y_res = _find_periodic_ticks(sub_gy.mean(axis=1), min_step=16, max_step=80)
        if not x_res or not y_res:
            continue
        gx0, gx1, sx, cols_n = x_res
        gy0, gy1, sy, rows_n = y_res
        if not (0.85 <= sx / sy <= 1.18):
            continue
        if not (6 <= cols_n <= 40 and 6 <= rows_n <= 30):
            continue
        rect = (xl + gx0, yt + gy0, xl + gx1, yt + gy1)
        rect, rows_n, cols_n = _expand_grid_bounds(gx_full, gy_full, rect, rows_n, cols_n, sx, sy)
        med_v = float(np.median(f[rect[1]:rect[3], rect[0]:rect[2]]))
        hint = "dark" if med_v < 110.0 else "classic"
        return (rect, rows_n, cols_n, hint)
    return None


# ---- Cell Classification & Digit Reader (100% local) ------------------------

def _cell_bounds(board_rect: tuple[int, int, int, int], rows: int, cols: int, r: int, c: int) -> tuple[int, int, int, int]:
    l, t, r_x, b_y = board_rect
    cw = (r_x - l) / float(cols)
    ch = (b_y - t) / float(rows)
    return (
        int(round(l + c * cw)),
        int(round(t + r * ch)),
        int(round(l + (c + 1) * cw)),
        int(round(t + (r + 1) * ch)),
    )


def _classify_google_cell(patch: np.ndarray) -> int:
    h, w, _ = patch.shape
    pad_x, pad_y = max(1, int(w * 0.14)), max(1, int(h * 0.14))
    inner = patch[pad_y:h - pad_y, pad_x:w - pad_x].astype(np.float32)
    if inner.size == 0:
        return UNKNOWN
    med = np.median(inner.reshape(-1, 3), axis=0)
    r, g, b = float(med[0]), float(med[1]), float(med[2])

    # Covered green checkerboard (unless flagged with strong red triangle!)
    if g > r + 15.0 and g > b + 40.0:
        red_mask = (inner[:, :, 0] > inner[:, :, 1] + 55.0) & (inner[:, :, 0] > inner[:, :, 2] + 55.0)
        if red_mask.mean() > 0.08:
            return FLAGGED
        return UNKNOWN

    # Revealed cell (tan/beige): check digit ink pixels distinct from tan background
    diff = np.max(np.abs(inner - med), axis=2)
    ink = inner[diff >= 42.0]
    if len(ink) < max(4, int(inner.shape[0] * inner.shape[1] * 0.03)):
        return 0
    return _digit_from_ink(ink)


def _estimate_revealed_bg(
    img: np.ndarray,
    board_rect: tuple[int, int, int, int],
    rows: int,
    cols: int,
    theme_hint: str,
) -> np.ndarray | None:
    """Estimate flat revealed empty-tile background RGB across the whole board (immune to chunky bold digits)."""
    samples = []
    for r in range(rows):
        for c in range(cols):
            l, t, rx, by = _cell_bounds(board_rect, rows, cols, r, c)
            patch = img[max(0, t):min(img.shape[0], by), max(0, l):min(img.shape[1], rx)]
            h, w, _ = patch.shape
            if h < 10 or w < 10:
                continue
            f = patch.astype(np.float32)
            px, py = max(2, int(w * 0.18)), max(2, int(h * 0.18))
            inner = f[py:h - py, px:w - px]
            if inner.size == 0:
                continue
            top_e = float(np.median(f[1:max(2, int(h * 0.14)), px:w - px].mean(axis=2)))
            left_e = float(np.median(f[py:h - py, 1:max(2, int(w * 0.14))].mean(axis=2)))
            bot_e = float(np.median(f[min(h - 2, int(h * 0.86)):h - 1, px:w - px].mean(axis=2)))
            right_e = float(np.median(f[py:h - py, min(w - 2, int(w * 0.86)):w - 1].mean(axis=2)))
            bevel_diff = ((top_e + left_e) * 0.5) - ((bot_e + right_e) * 0.5)
            if bevel_diff >= (18.0 if theme_hint != "dark" else 14.0):
                continue
            # Flat revealed tile: sample its inner corner pixels (digits rarely touch all 4 corners).
            corners = np.vstack([
                inner[0:2, 0:2].reshape(-1, 3),
                inner[0:2, -2:].reshape(-1, 3),
                inner[-2:, 0:2].reshape(-1, 3),
                inner[-2:, -2:].reshape(-1, 3),
            ])
            if float(np.std(corners)) < 18.0:
                samples.append(np.median(corners, axis=0))
    if not samples:
        return None
    return np.median(np.array(samples, dtype=np.float32), axis=0)


def _classify_classic_cell(
    patch: np.ndarray,
    theme_hint: str,
    revealed_bg: np.ndarray | None = None,
) -> int:
    h, w, _ = patch.shape
    if h < 10 or w < 10:
        return UNKNOWN
    f = patch.astype(np.float32)
    pad_x, pad_y = max(2, int(w * 0.18)), max(2, int(h * 0.18))
    inner = f[pad_y:h - pad_y, pad_x:w - pad_x]
    if inner.size == 0:
        return UNKNOWN

    # Boom check: intense red blast background (even when a big black mine circle hides the center median!)
    red_bg = (inner[:, :, 0] > 165.0) & (inner[:, :, 1] < 110.0) & (inner[:, :, 2] < 115.0)
    dark_mine = (inner.max(axis=2) < 42.0)
    if red_bg.mean() >= 0.25 and (red_bg.mean() >= 0.45 or dark_mine.mean() >= 0.18):
        return BOOM

    # Check 3D raised bevel (classic Windows/minesweeperonline: bright top-left edge vs dark bottom-right edge)
    top_edge = float(np.median(f[1:max(2, int(h * 0.14)), pad_x:w - pad_x].mean(axis=2)))
    left_edge = float(np.median(f[pad_y:h - pad_y, 1:max(2, int(w * 0.14))].mean(axis=2)))
    bot_edge = float(np.median(f[min(h - 2, int(h * 0.86)):h - 1, pad_x:w - pad_x].mean(axis=2)))
    right_edge = float(np.median(f[pad_y:h - pad_y, min(w - 2, int(w * 0.86)):w - 1].mean(axis=2)))
    bevel_diff = ((top_edge + left_edge) * 0.5) - ((bot_edge + right_edge) * 0.5)
    is_raised = bevel_diff >= (18.0 if theme_hint != "dark" else 14.0)

    # Flag check: bright red/orange triangle near center on a raised/covered tile
    if is_raised:
        red_mask = (inner[:, :, 0] > 175.0) & (inner[:, :, 0] > inner[:, :, 1] + 65.0) & (inner[:, :, 0] > inner[:, :, 2] + 65.0)
        if red_mask.mean() >= 0.05:
            return FLAGGED
        return UNKNOWN

    # Revealed black mine on flat tile (game over without red blast)
    if dark_mine.mean() >= 0.28 and (revealed_bg is None or float(revealed_bg.mean()) > 45.0):
        return BOOM

    # Revealed flat tile: compare against TRUE revealed background (immune to chunky bold digits like dark-mode '2'!)
    if revealed_bg is not None:
        bg = revealed_bg
    else:
        corners = np.vstack([
            inner[0:2, 0:2].reshape(-1, 3),
            inner[0:2, -2:].reshape(-1, 3),
            inner[-2:, 0:2].reshape(-1, 3),
            inner[-2:, -2:].reshape(-1, 3),
        ])
        bg = np.median(corners, axis=0)

    diff = np.max(np.abs(inner - bg), axis=2)
    ink = inner[diff >= 40.0]
    if len(ink) < max(4, int(inner.shape[0] * inner.shape[1] * 0.035)):
        return 0
    return _digit_from_ink(ink)


def _digit_from_ink(ink_rgb: np.ndarray) -> int:
    """Classify Minesweeper clue digit 1..8 from its foreground ink RGB pixels."""
    r_n = ink_rgb[:, 0] / 255.0
    g_n = ink_rgb[:, 1] / 255.0
    b_n = ink_rgb[:, 2] / 255.0
    mx = np.maximum(np.maximum(r_n, g_n), b_n)
    mn = np.minimum(np.minimum(r_n, g_n), b_n)
    sat = np.zeros_like(mx)
    np.divide(mx - mn, mx, out=sat, where=mx > 1e-4)

    if float(np.percentile(sat, 80)) >= 0.28:
        top_mask = sat >= max(0.25, float(np.percentile(sat, 70)))
        col = np.median(ink_rgb[top_mask], axis=0)
    else:
        col = np.median(ink_rgb, axis=0)

    h, s, v = colorsys.rgb_to_hsv(float(col[0]) / 255.0, float(col[1]) / 255.0, float(col[2]) / 255.0)
    hue = h * 360.0

    # Low saturation: 7 (black/very dark) or 8 (gray)
    if s < 0.22:
        return 7 if v < 0.28 else 8

    # Chromatic digits (standard across Classic, Google, minesweeper.online, and clones)
    if 160.0 <= hue < 200.0:
        return 6  # teal / cyan
    if 200.0 <= hue < 260.0:
        # 1 = bright blue, 4 = dark navy/indigo
        return 4 if v < 0.62 else 1
    if 260.0 <= hue < 330.0:
        return 4  # purple (Google Minesweeper '4')
    if 75.0 <= hue < 160.0:
        return 2  # green
    if hue >= 330.0 or hue < 22.0:
        # 3 = bright red, 5 = maroon/dark red
        return 5 if v < 0.64 else 3
    if 22.0 <= hue < 75.0:
        return 5  # orange-brown / gold fallback
    return 0


def read_board(
    img: np.ndarray,
    board_rect: tuple[int, int, int, int],
    rows: int,
    cols: int,
    theme_hint: str,
) -> list[list[int]]:
    revealed_bg = None if theme_hint == "google" else _estimate_revealed_bg(img, board_rect, rows, cols, theme_hint)
    grid: list[list[int]] = []
    for r in range(rows):
        row_vals = []
        for c in range(cols):
            l, t, rx, by = _cell_bounds(board_rect, rows, cols, r, c)
            patch = img[max(0, t):min(img.shape[0], by), max(0, l):min(img.shape[1], rx)]
            if theme_hint == "google":
                row_vals.append(_classify_google_cell(patch))
            else:
                row_vals.append(_classify_classic_cell(patch, theme_hint, revealed_bg=revealed_bg))
        grid.append(row_vals)
    return grid


# ---- Mouse Actions ----------------------------------------------------------

USER_MOUSE_TAKEOVER_PX = 34  # if the user tugs their mouse away from Q's last click, yield immediately


def _user_moved_mouse(last_set_xy: tuple[float, float] | None) -> bool:
    if last_set_xy is None:
        return False
    try:
        import win32api
        cx, cy = win32api.GetCursorPos()
        return math.hypot(cx - last_set_xy[0], cy - last_set_xy[1]) > USER_MOUSE_TAKEOVER_PX
    except Exception:
        return False


def _click_cell(
    board_screen: tuple[int, int, int, int],
    rows: int,
    cols: int,
    r: int,
    c: int,
    right: bool = False,
    middle: bool = False,
    visual: bool = True,
    prev_xy: tuple[float, float] | None = None,
) -> tuple[float, float]:
    import win32api
    import win32con
    l, t, rx, by = _cell_bounds(board_screen, rows, cols, r, c)
    cx = (l + rx) * 0.5
    cy = (t + by) * 0.5
    if visual and swipe_visual is not None and prev_xy is not None:
        try:
            swipe_visual(prev_xy[0], prev_xy[1], cx, cy, 0.085, board_screen)
        except Exception:
            pass
    win32api.SetCursorPos((int(round(cx)), int(round(cy))))
    if middle:
        win32api.mouse_event(win32con.MOUSEEVENTF_MIDDLEDOWN, 0, 0, 0, 0)
        time.sleep(0.012)
        win32api.mouse_event(win32con.MOUSEEVENTF_MIDDLEUP, 0, 0, 0, 0)
    elif right:
        win32api.mouse_event(win32con.MOUSEEVENTF_RIGHTDOWN, 0, 0, 0, 0)
        time.sleep(0.012)
        win32api.mouse_event(win32con.MOUSEEVENTF_RIGHTUP, 0, 0, 0, 0)
    else:
        win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
        time.sleep(0.012)
        win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
    return (cx, cy)


# ---- Tool Entry Point -------------------------------------------------------

def run(
    max_clicks: int = 450,
    flag_mines: bool = True,
    visual_cursor: bool = True,
    total_mines: int = 0,
    use_chording: bool = True,
) -> str:
    if not read_window.listening():
        return "Refused: I am paused, so I did not play Minesweeper."

    max_clicks = max(10, min(1000, int(max_clicks)))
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

    det = detect_minesweeper_grid(img)
    if det is None:
        return "Failed: could not find a live Minesweeper grid. Make sure the full board is visible, then try again."

    board_rect, rows, cols, theme_hint = det
    cl, ct, _, _ = clamped
    board_screen = (cl + board_rect[0], ct + board_rect[1], cl + board_rect[2], ct + board_rect[3])

    known_mines: set[tuple[int, int]] = set()
    clicks = 0
    flags = 0
    chords = 0
    guesses = 0
    chord_ok = bool(use_chording and flag_mines)
    chord_tested = False
    mine_total = int(total_mines) if total_mines and total_mines > 0 else None
    prev_xy: tuple[float, float] | None = None
    first_probe_done = False
    t0 = time.perf_counter()

    while clicks < max_clicks:
        if not read_window.listening():
            return f"Stopped (paused) after {clicks} click(s) and {flags} flag(s)."
        if int(_user32.GetForegroundWindow() or 0) != start_hwnd:
            return f"Stopped (window focus changed) after {clicks} click(s) and {flags} flag(s)."
        if _user_moved_mouse(prev_xy):
            return f"Stopped (you moved the mouse) after {clicks} click(s) and {flags} flag(s)."

        try:
            img, _ = _grab_window_rgb(clamped)
        except Exception as exc:
            return f"Stopped (capture failed: {exc}) after {clicks} click(s)."

        board = read_board(img, board_rect, rows, cols, theme_hint)
        if any(cell == BOOM for row in board for cell in row):
            dt = time.perf_counter() - t0
            return f"Hit a mine after {clicks} click(s) and {flags} flag(s) ({dt:.1f}s, {guesses} forced guess(es))."

        # Seed known_mines from any already-flagged tiles visible on the board
        for r in range(rows):
            for c in range(cols):
                if board[r][c] == FLAGGED:
                    known_mines.add((r, c))

        safe_cells, mine_cells, forced, risk = solve_step(board, known_mines, total_mines=mine_total)
        known_mines.update(mine_cells)

        if not safe_cells and not mine_cells and forced is None:
            dt = time.perf_counter() - t0
            return f"Solved {cols}x{rows} Minesweeper ({clicks} clicks, {flags} flags, {guesses} guess(es), {dt:.1f}s)!"

        # Check live probe before committing further (measure the clicked cell itself,
        # so a single revealed tile on a 9x9 / 16x16 / 30x16 board never averages below threshold).
        if not first_probe_done:
            before_crop = img[board_rect[1]:board_rect[3], board_rect[0]:board_rect[2]].copy()
            target = safe_cells[0] if safe_cells else (forced if forced is not None else None)
            if target is None:
                return "Failed: no playable cell found on the Minesweeper board."
            tl, tt, tr, tb = _cell_bounds(board_rect, rows, cols, target[0], target[1])
            before_cell = img[max(0, tt):min(img.shape[0], tb), max(0, tl):min(img.shape[1], tr)].copy()
            prev_xy = _click_cell(board_screen, rows, cols, target[0], target[1], right=False, visual=visual_cursor, prev_xy=prev_xy)
            clicks += 1
            time.sleep(0.42)
            try:
                after_img, _ = _grab_window_rgb(clamped)
                after_crop = after_img[board_rect[1]:board_rect[3], board_rect[0]:board_rect[2]]
                after_cell = after_img[max(0, tt):min(after_img.shape[0], tb), max(0, tl):min(after_img.shape[1], tr)]
                board_diff = float(np.abs(after_crop.astype(np.float32) - before_crop.astype(np.float32)).mean())
                ch = min(before_cell.shape[0], after_cell.shape[0])
                cw = min(before_cell.shape[1], after_cell.shape[1])
                if ch > 0 and cw > 0:
                    cdiff = np.abs(after_cell[:ch, :cw].astype(np.float32) - before_cell[:ch, :cw].astype(np.float32))
                    cell_diff = float(cdiff.mean())
                    cell_changed_frac = float((cdiff.max(axis=2) >= 18.0).mean())
                else:
                    cell_diff = 0.0
                    cell_changed_frac = 0.0
                after_board = read_board(after_img, board_rect, rows, cols, theme_hint)
                state_changed = after_board[target[0]][target[1]] != board[target[0]][target[1]]
            except Exception:
                board_diff = 1.0
                cell_diff = 20.0
                cell_changed_frac = 0.5
                state_changed = True
            responded = state_changed or (cell_diff >= 10.0 and cell_changed_frac >= 0.12) or board_diff >= 0.8
            if not responded:
                return (
                    f"Refused: '{title}' did not respond when I clicked the grid — looks like a static picture "
                    "or the game wasn't ready for clicks."
                )
            first_probe_done = True
            continue

        # Flag deduced mines first
        if flag_mines and mine_cells:
            for mr, mc in mine_cells:
                if not read_window.listening() or int(_user32.GetForegroundWindow() or 0) != start_hwnd:
                    return f"Stopped (paused/focus changed) after {clicks} click(s) and {flags} flag(s)."
                if _user_moved_mouse(prev_xy):
                    return f"Stopped (you moved the mouse) after {clicks} click(s) and {flags} flag(s)."
                prev_xy = _click_cell(board_screen, rows, cols, mr, mc, right=True, visual=visual_cursor, prev_xy=prev_xy)
                flags += 1
                clicks += 1
                time.sleep(0.03)

        # Chord satisfied numbers first (1 click clears all safe neighbors), then reveal any leftover safe cells.
        if safe_cells:
            remaining_safe = set(safe_cells)
            if chord_ok:
                chord_targets, covered = find_chord_targets(board, known_mines, remaining_safe)
                for cr, cc in chord_targets:
                    if clicks >= max_clicks:
                        break
                    if not read_window.listening() or int(_user32.GetForegroundWindow() or 0) != start_hwnd:
                        return f"Stopped (paused/focus changed) after {clicks} click(s) and {flags} flag(s)."
                    if _user_moved_mouse(prev_xy):
                        return f"Stopped (you moved the mouse) after {clicks} click(s) and {flags} flag(s)."
                    prev_xy = _click_cell(
                        board_screen, rows, cols, cr, cc,
                        middle=(theme_hint != "google"),
                        visual=visual_cursor, prev_xy=prev_xy,
                    )
                    clicks += 1
                    chords += 1
                    time.sleep(0.04)
                if chord_targets and not chord_tested:
                    time.sleep(0.10)
                    chord_tested = True
                    try:
                        chk_img, _ = _grab_window_rgb(clamped)
                        chk_board = read_board(chk_img, board_rect, rows, cols, theme_hint)
                        if any(chk_board[sr][sc] != UNKNOWN for sr, sc in covered):
                            remaining_safe -= covered
                        else:
                            chord_ok = False  # site disabled chording; fall back to direct safe clicks
                    except Exception:
                        chord_ok = False
                elif chord_targets:
                    remaining_safe -= covered
            for sr, sc in sorted(remaining_safe):
                if clicks >= max_clicks:
                    break
                if not read_window.listening() or int(_user32.GetForegroundWindow() or 0) != start_hwnd:
                    return f"Stopped (paused/focus changed) after {clicks} click(s) and {flags} flag(s)."
                if _user_moved_mouse(prev_xy):
                    return f"Stopped (you moved the mouse) after {clicks} click(s) and {flags} flag(s)."
                prev_xy = _click_cell(board_screen, rows, cols, sr, sc, right=False, visual=visual_cursor, prev_xy=prev_xy)
                clicks += 1
                time.sleep(0.035)
            time.sleep(0.09)
            continue

        if forced is not None:
            guesses += 1
            prev_xy = _click_cell(board_screen, rows, cols, forced[0], forced[1], right=False, visual=visual_cursor, prev_xy=prev_xy)
            clicks += 1
            time.sleep(0.14)
            continue

        time.sleep(0.08)

    dt = time.perf_counter() - t0
    return f"Stopped at safety cap ({max_clicks} clicks, {flags} flags, {guesses} guess(es), {dt:.1f}s)."
