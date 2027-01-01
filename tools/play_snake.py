"""play_snake: local BFS + tail-safety + flood-fill solver for Snake (Google Snake & grid clones).

Works on Google Snake (classic green checkerboard, blue snake, red apple) and generic
high-contrast grid clones — zero LLM calls per move, no Hands mode or approval needed:
  1. Theme-agnostic board detector (mss + numpy, in-memory only):
     - Priority 1: Google Snake alternating green checkerboard detector (recovers exact rows x cols).
     - Priority 2: Generic bounded rectangular grid detector (estimates cell size from food/snake).
  2. Real-time frame reader:
     - Tracks snake body, food, and exact head cell (uses Google Snake eye-pixel hint on frame 0
       and frame-to-frame frontier tracking afterwards).
  3. Grandmaster path planner:
     - Tier 1: BFS shortest path to food, ONLY accepted if virtually eating still leaves a path
       to the snake's own tail (prevents self-trapping!).
     - Tier 2: Tail-chasing / safe stalling move maximizing flood-fill reachable space.
     - Tier 3: Largest reachable flood-fill fallback.
     - Late-game safety: switches smoothly to a Hamiltonian-like wall-safe sweep when >= 60% full.
  4. Zero mouse hijacking: 100% keyboard-only (hardware scan-code Arrow keys; real mouse stays free).

Anti-fake / static-picture guard (3 layers):
  1. Rejects image viewers, editors, PDF readers, wallpaper, and static image tabs immediately.
  2. Live start probe: presses Right and verifies pixels inside the board animate.
  3. Strict focus lock, Pause gate, Game-Over / dimmed-modal detector, and max_seconds cap.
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
ABILITY = "play Snake locally using BFS pathfinding with tail-safety checks"
SILENT = True
TERMINAL = False

swipe_visual: Callable[..., None] | None = None

_MSS = getattr(mss, "MSS", None) or mss.mss
_user32 = ctypes.windll.user32
_user32.GetForegroundWindow.restype = ctypes.c_void_p

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002

_DIR_VK = {
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
}
_DIR_DELTA = {
    "up": (-1, 0),
    "down": (1, 0),
    "left": (0, -1),
    "right": (0, 1),
}
_OPP = {
    "up": "down",
    "down": "up",
    "left": "right",
    "right": "left",
}
_DIRS = ("up", "right", "down", "left")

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
    "name": "play_snake",
    "description": "Auto-play Snake locally using BFS pathfinding and tail-safety planning.",
    "parameters": {
        "type": "object",
        "properties": {
            "max_seconds": {"type": "integer", "description": "Safety cap in seconds (10-600, default 180)."},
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
            return f"'{title}' looks like an image viewer or editor, not a live Snake game."
    for ext in _STATIC_IMAGE_EXTS:
        if ext in low and ("browser" not in low or low.endswith(ext) or f"{ext} -" in low or f"{ext} (" in low):
            return f"'{title}' looks like a static image file, not a live Snake game."
    return None


def _press_arrow(direction: str) -> None:
    vk = _DIR_VK[direction]
    scan = _user32.MapVirtualKeyW(vk, 0)
    _user32.keybd_event(vk, scan, KEYEVENTF_EXTENDEDKEY, 0)
    time.sleep(0.012)
    _user32.keybd_event(vk, scan, KEYEVENTF_EXTENDEDKEY | KEYEVENTF_KEYUP, 0)


def _grab_rgb(sct, rect: tuple[int, int, int, int]) -> np.ndarray:
    l, t, r, b = rect
    shot = sct.grab({"left": l, "top": t, "width": r - l, "height": b - t})
    arr = np.frombuffer(shot.bgra, dtype=np.uint8).reshape(shot.height, shot.width, 4)
    return arr[:, :, [2, 1, 0]].copy()


def _clamp_rect(sct, rect: tuple[int, int, int, int]) -> tuple[int, int, int, int] | None:
    virt = sct.monitors[0]
    vl, vt = virt["left"], virt["top"]
    vr, vb = vl + virt["width"], vt + virt["height"]
    l = max(vl, int(rect[0]))
    t = max(vt, int(rect[1]))
    r = min(vr, int(rect[2]))
    b = min(vb, int(rect[3]))
    if r - l < 200 or b - t < 200:
        return None
    return (l, t, r, b)


# ---- Pure-Python Grandmaster Snake Planner ----------------------------------

def _bfs_path(
    start: tuple[int, int],
    goal: tuple[int, int],
    blocked: set[tuple[int, int]],
    rows: int,
    cols: int,
) -> list[tuple[int, int]] | None:
    """Return shortest path [next_cell, ..., goal] avoiding blocked cells, or None."""
    if start == goal:
        return []
    q = deque([start])
    parent: dict[tuple[int, int], tuple[int, int] | None] = {start: None}
    while q:
        r, c = q.popleft()
        for d in _DIRS:
            dr, dc = _DIR_DELTA[d]
            nr, nc = r + dr, c + dc
            if 0 <= nr < rows and 0 <= nc < cols and (nr, nc) not in parent:
                if (nr, nc) in blocked and (nr, nc) != goal:
                    continue
                parent[(nr, nc)] = (r, c)
                if (nr, nc) == goal:
                    path: list[tuple[int, int]] = []
                    cur: tuple[int, int] | None = (nr, nc)
                    while cur is not None and cur != start:
                        path.append(cur)
                        cur = parent[cur]
                    path.reverse()
                    return path
                q.append((nr, nc))
    return None


def _flood_fill_count(
    start: tuple[int, int],
    blocked: set[tuple[int, int]],
    rows: int,
    cols: int,
) -> int:
    q = deque([start])
    seen = {start}
    while q:
        r, c = q.popleft()
        for d in _DIRS:
            dr, dc = _DIR_DELTA[d]
            nr, nc = r + dr, c + dc
            if 0 <= nr < rows and 0 <= nc < cols and (nr, nc) not in seen and (nr, nc) not in blocked:
                seen.add((nr, nc))
                q.append((nr, nc))
    return len(seen)


def _dir_between(a: tuple[int, int], b: tuple[int, int]) -> str:
    dr, dc = b[0] - a[0], b[1] - a[1]
    if dr == -1:
        return "up"
    if dr == 1:
        return "down"
    if dc == -1:
        return "left"
    return "right"


_CYCLE_CACHE: dict[tuple[int, int], tuple[list[tuple[int, int]], dict[tuple[int, int], int], tuple[int, int] | None]] = {}


def build_hamiltonian_cycle(rows: int, cols: int) -> tuple[list[tuple[int, int]], dict[tuple[int, int], int], tuple[int, int] | None]:
    """Build a closed cycle covering every cell when rows or cols is even, or (rows*cols - 1)
    cells (the mathematical maximum) on odd x odd boards like 15x17 Google Snake.

    Returns (cycle_cells, index_by_cell, skipped_cell_or_none).
    """
    key = (rows, cols)
    cached = _CYCLE_CACHE.get(key)
    if cached is not None:
        return cached
    if rows < 2 or cols < 2:
        res = ([], {}, None)
        _CYCLE_CACHE[key] = res
        return res

    skipped: tuple[int, int] | None = None
    cycle: list[tuple[int, int]] = []
    if rows % 2 == 0:
        # Row 0 left->right, then zig-zag rows 1..rows-1 right->left, return up col 0.
        for c in range(cols):
            cycle.append((0, c))
        for r in range(1, rows):
            if r % 2 == 1:
                for c in range(cols - 1, 0, -1):
                    cycle.append((r, c))
            else:
                for c in range(1, cols):
                    cycle.append((r, c))
        for r in range(rows - 1, 0, -1):
            cycle.append((r, 0))
    elif cols % 2 == 0:
        # Transpose of even-rows construction so col 0 runs down and returns along row 0.
        base, _, _ = build_hamiltonian_cycle(cols, rows)
        cycle = [(c, r) for r, c in base]
    else:
        # Odd x Odd (e.g. 15x17 = 255 cells): optimal 254-cell closed cycle skipping (rows-1, 0).
        skipped = (rows - 1, 0)
        for c in range(cols):
            cycle.append((0, c))
        # Rows 1..rows-3: standard zig-zag across cols 1..cols-1 (rows-3 is even, ends at col 1).
        for r in range(1, rows - 2):
            if r % 2 == 1:
                for c in range(cols - 1, 0, -1):
                    cycle.append((r, c))
            else:
                for c in range(1, cols):
                    cycle.append((r, c))
        # Last two rows (rows-2 and rows-1): weave right->left across cols 1..cols-1 skipping (rows-1, 0).
        r_hi, r_lo = rows - 2, rows - 1
        for c in range(cols - 1, 0, -1):
            if (cols - 1 - c) % 2 == 0:
                cycle.append((r_hi, c))
                cycle.append((r_lo, c))
            else:
                cycle.append((r_lo, c))
                cycle.append((r_hi, c))
        # Climb straight back up col 0 from (rows-2, 0) to (1, 0) -> closes to (0, 0)!
        for r in range(r_hi, 0, -1):
            cycle.append((r, 0))

    idx = {cell: i for i, cell in enumerate(cycle)}
    # Sanity-check closure & 4-neighbor adjacency (if anything fails, disable cycle gracefully).
    n = len(cycle)
    ok = n >= 4 and len(idx) == n
    if ok:
        for i in range(n):
            a = cycle[i]
            b = cycle[(i + 1) % n]
            if abs(a[0] - b[0]) + abs(a[1] - b[1]) != 1:
                ok = False
                break
    res = (cycle, idx, skipped) if ok else ([], {}, None)
    _CYCLE_CACHE[key] = res
    return res


def _hamiltonian_shortcut_move(
    head: tuple[int, int],
    body_order: list[tuple[int, int]],
    valid_dirs: list[tuple[str, tuple[int, int]]],
    food: tuple[int, int] | None,
    rows: int,
    cols: int,
) -> str | None:
    """Near-Hamiltonian cycle follower with safe cyclic shortcutting (deadlock-free for 150-240+ apples)."""
    cycle, idx, skipped = build_hamiltonian_cycle(rows, cols)
    n = len(cycle)
    if n == 0:
        return None
    # Special recovery: if our head just dipped into the single skipped corner of an odd x odd board,
    # step right back onto the cycle at its forward neighbor (keeps the entire body monotone!).
    if skipped is not None and head == skipped:
        on_cyc = [c for c in body_order if c in idx]
        if len(on_cyc) < 2:
            return None
        prev_h = on_cyc[0]
        tail_c = on_cyc[-1]
        ph_i, t_i = idx[prev_h], idx[tail_c]
        d_tail_p = (t_i - ph_i) % n
        best_exit: tuple[int, str] | None = None
        for d, nxt in valid_dirs:
            if nxt in idx:
                step = (idx[nxt] - ph_i) % n
                if 0 < step < d_tail_p:
                    if best_exit is None or step < best_exit[0]:
                        best_exit = (step, d)
        return best_exit[1] if best_exit is not None else None

    if head not in idx:
        return None
    # Filter out the single optional skipped-corner detour cell so the rest stays strictly monotone!
    on_cyc_body = [cell for cell in body_order if cell in idx]
    if len(on_cyc_body) < 2 or any(cell != skipped and cell not in idx for cell in body_order):
        return None
    tail = on_cyc_body[-1]
    h_idx = idx[head]
    t_idx = idx[tail]
    span = (h_idx - t_idx) % n
    # Ensure no body segment wraps past the head ahead of tail.
    last_d = -1
    for cell in reversed(on_cyc_body):
        d_from_t = (idx[cell] - t_idx) % n
        if d_from_t <= last_d or d_from_t > span:
            return None
        last_d = d_from_t

    fill = len(body_order) / float(n)
    d_tail = (t_idx - h_idx) % n
    if d_tail == 0:
        return None

    # Special case on odd x odd boards: if food sits on the single skipped corner and we're adjacent,
    # dip in ONLY if stepping back out returns safely forward on the cycle behind our tail.
    if skipped is not None and food == skipped and d_tail > 2:
        for d, nxt in valid_dirs:
            if nxt == skipped:
                for d2 in _DIRS:
                    dr, dc = _DIR_DELTA[d2]
                    exit_c = (nxt[0] + dr, nxt[1] + dc)
                    if exit_c in idx and exit_c != head:
                        if 0 < (idx[exit_c] - h_idx) % n < d_tail - 1:
                            return d

    d_food = ((idx[food] - h_idx) % n) if (food is not None and food in idx) else None
    # Safe cyclic move: step forward strictly behind the tail (leaving room to grow by +1 if eating!).
    next_cycle_cell = cycle[(h_idx + 1) % n]
    safe_moves: list[tuple[int, str, tuple[int, int]]] = []
    for d, nxt in valid_dirs:
        if nxt not in idx:
            continue
        step = (idx[nxt] - h_idx) % n
        if step == 0 or step >= d_tail:
            continue
        # When eating food right on nxt, tail doesn't vacate next turn, so keep at least 1 spare gap behind tail.
        if nxt == food and d_tail <= 1:
            continue
        safe_moves.append((step, d, nxt))

    if not safe_moves:
        return None

    # Early/mid game: take the largest safe shortcut that doesn't overshoot the food.
    if d_food is not None and fill < 0.72:
        # Leave tighter shortcut budget as the snake grows so we don't starve tail space.
        max_jump = int(n * (0.48 if fill < 0.35 else (0.30 if fill < 0.55 else 0.16)))
        best: tuple[int, str] | None = None
        for step, d, _ in safe_moves:
            if step <= d_food and (step == 1 or step <= max(2, max_jump)):
                if step == d_food or (d_food < d_tail and step < d_tail - 1):
                    if best is None or step > best[0]:
                        best = (step, d)
        if best is not None:
            return best[1]

    # Default: follow the exact cycle edge (guarantees up to rows*cols - 1 apples without self-trapping!).
    for _, d, nxt in safe_moves:
        if nxt == next_cycle_cell:
            return d
    # Fallback: smallest safe forward step along the cycle.
    safe_moves.sort(key=lambda t: t[0])
    return safe_moves[0][1]


def choose_snake_move(
    head: tuple[int, int],
    body_order: list[tuple[int, int]] | None,
    body_set: set[tuple[int, int]],
    food: tuple[int, int] | None,
    rows: int,
    cols: int,
    current_dir: str,
) -> str | None:
    """Choose the safest grandmaster direction: near-Hamiltonian cycle with safe shortcuts,
    with BFS + virtual tail-safety + flood-fill fallback when off-cycle."""
    forbidden = _OPP.get(current_dir)
    tail = body_order[-1] if (body_order and len(body_order) >= 2) else None
    snake_len = max(len(body_set), 1)
    # Tail vacates on the very next non-eating step, so exclude it from static obstacles.
    nav_blocked = set(body_set)
    if tail is not None:
        nav_blocked.discard(tail)

    valid_dirs: list[tuple[str, tuple[int, int]]] = []
    for d in _DIRS:
        if d == forbidden and snake_len > 1:
            continue
        dr, dc = _DIR_DELTA[d]
        nr, nc = head[0] + dr, head[1] + dc
        if 0 <= nr < rows and 0 <= nc < cols and (nr, nc) not in nav_blocked:
            valid_dirs.append((d, (nr, nc)))
    if not valid_dirs:
        return None

    # Tier 0: Near-Hamiltonian cycle + safe cyclic shortcutting (scales cleanly to 150-240+ apples!).
    if body_order is not None and len(body_order) >= 2:
        h_move = _hamiltonian_shortcut_move(head, body_order, valid_dirs, food, rows, cols)
        if h_move is not None:
            return h_move

    # Tier 1: BFS shortest path to food, ONLY if eating still leaves a path to our tail (or ample space)!
    if food is not None:
        path = _bfs_path(head, food, nav_blocked, rows, cols)
        if path:
            first_step = path[0]
            first_dir = _dir_between(head, first_step)
            if first_dir != forbidden or snake_len == 1:
                safe = False
                if body_order is not None and len(body_order) >= 2:
                    # Simulate virtual snake after walking the full path and eating the food.
                    full_seq = list(body_order[::-1]) + path  # tail -> ... -> head -> ... -> food
                    new_snake = full_seq[-(len(body_order) + 1):]
                    new_head = new_snake[-1]
                    new_tail = new_snake[0]
                    new_blocked = set(new_snake) - {new_tail}
                    # Require genuine path back to the snake's own tail after virtually eating!
                    safe = _bfs_path(new_head, new_tail, new_blocked, rows, cols) is not None
                else:
                    # Without exact tail order (first frame fallback), require ample open space from food.
                    area = _flood_fill_count(food, body_set, rows, cols)
                    safe = area >= max(snake_len + 4, int(rows * cols * 0.22))
                if safe:
                    return first_dir

    # Tier 2: Strict tail-chasing stall — prefer moves that reach our tail AND stay compact/farthest from tail
    # (prevents creating unreachable pockets while waiting for a safe path to food).
    best_d: str | None = None
    best_key = (-1, -1, -1, -1)
    for d, nxt in valid_dirs:
        step_blocked = set(body_set)
        if tail is not None and nxt != tail:
            step_blocked.discard(tail)
        can_reach_tail = 0
        tail_dist = 0
        if tail is not None:
            new_tail = body_order[-2] if (body_order and len(body_order) >= 3) else tail
            check_blocked = (set(body_set) | {nxt}) - {new_tail}
            if nxt == new_tail:
                can_reach_tail = 1
                tail_dist = 0
            else:
                tpath = _bfs_path(nxt, new_tail, check_blocked, rows, cols)
                if tpath is not None:
                    can_reach_tail = 1
                    tail_dist = len(tpath)
        area = _flood_fill_count(nxt, step_blocked | {nxt}, rows, cols)
        keep_dir = 1 if d == current_dir else 0
        key = (can_reach_tail, area if can_reach_tail == 0 else tail_dist, area, keep_dir)
        if key > best_key:
            best_key = key
            best_d = d
    return best_d


# ---- Theme-Agnostic Board Detector ------------------------------------------

def _periodic_step(edges_1d: np.ndarray, min_step: int = 16, max_step: int = 72) -> tuple[int, int, float] | None:
    """Detect the dominant grid cell period from alternating checkerboard color-step edges."""
    n = len(edges_1d)
    if n < min_step * 6:
        return None
    thresh = max(0.28, float(np.percentile(edges_1d, 85)) * 0.5)
    ticks = np.flatnonzero(edges_1d >= thresh)
    if ticks.size < 5:
        return None
    # Cluster adjacent edge pixels (2-3 px wide)
    centers: list[int] = []
    g = [int(ticks[0])]
    for x in ticks[1:]:
        xi = int(x)
        if xi - g[-1] <= 3:
            g.append(xi)
        else:
            centers.append(int(round(sum(g) / len(g))))
            g = [xi]
    centers.append(int(round(sum(g) / len(g))))
    if len(centers) < 4:
        return None
    diffs = [centers[i + 1] - centers[i] for i in range(len(centers) - 1)]
    valid = [d for d in diffs if min_step <= d <= max_step]
    if len(valid) < 3:
        return None
    step = float(np.median(valid))
    # Count how many centers agree with that step
    inliers = sum(1 for d in valid if abs(d - step) <= max(2.5, step * 0.12))
    if inliers < 3:
        return None
    return (centers[0], centers[-1], step)


def detect_google_snake_board(rgb: np.ndarray) -> dict | None:
    """Detect Google Snake's alternating bright-green checkerboard arena (exact rows x cols)."""
    f = rgb.astype(np.float32)
    r, g, b = f[:, :, 0], f[:, :, 1], f[:, :, 2]
    # Google Snake light tile ~(170, 215, 81), dark tile ~(162, 209, 73)
    is_tile = (g > r + 24.0) & (g > b + 95.0) & (r >= 130.0) & (r <= 200.0) & (g >= 180.0) & (g <= 240.0) & (b <= 115.0)
    # Also allow Google Snake blue/red snake & apple inside the bounding mask (row/col fill ratio absorbs them!)
    if float(is_tile.mean()) < 0.08:
        return None
    rows_m = np.flatnonzero(is_tile.mean(axis=1) >= 0.16)
    cols_m = np.flatnonzero(is_tile.mean(axis=0) >= 0.16)
    if rows_m.size < 120 or cols_m.size < 120:
        return None
    t, b_y = int(rows_m[0]), int(rows_m[-1]) + 1
    l, r_x = int(cols_m[0]), int(cols_m[-1]) + 1
    sub = f[t:b_y, l:r_x]
    # Alternating tile checkerboard produces crisp ~8-12 RGB jumps at EVERY row & column boundary!
    gx = np.abs(np.diff(sub, axis=1, prepend=sub[:, :1])).max(axis=2) >= 5.0
    gy = np.abs(np.diff(sub, axis=0, prepend=sub[:1, :])).max(axis=2) >= 5.0
    x_res = _periodic_step(gx.mean(axis=0), min_step=16, max_step=72)
    y_res = _periodic_step(gy.mean(axis=1), min_step=16, max_step=72)
    if x_res and y_res:
        sx, sy = x_res[2], y_res[2]
        if 0.88 <= sx / sy <= 1.14:
            step = (sx + sy) * 0.5
            cols = max(6, int(round((r_x - l) / step)))
            rows = max(6, int(round((b_y - t) / step)))
            if 6 <= cols <= 32 and 6 <= rows <= 28:
                return {"rect": (l, t, r_x, b_y), "rows": rows, "cols": cols, "theme": "google"}
    # Standard Google Snake fallback (17x15 if aspect ratio matches cleanly)
    w, h = r_x - l, b_y - t
    aspect = w / max(float(h), 1.0)
    if 1.05 <= aspect <= 1.22:
        return {"rect": (l, t, r_x, b_y), "rows": 15, "cols": 17, "theme": "google"}
    if 0.92 <= aspect <= 1.08:
        return {"rect": (l, t, r_x, b_y), "rows": 16, "cols": 16, "theme": "google"}
    return None


def detect_generic_snake_board(rgb: np.ndarray) -> dict | None:
    """Fallback detector for dark/classic checkerboard Snake clones."""
    # Check alternating dark/light squares with a crisp outer border (e.g. playsnake.org / dark mode clones).
    f = rgb.astype(np.float32)
    gray = f.mean(axis=2)
    H, W = gray.shape
    gx = np.abs(np.diff(gray, axis=1, prepend=gray[:, :1])) >= 8.0
    gy = np.abs(np.diff(gray, axis=0, prepend=gray[:1, :])) >= 8.0
    # Find largest uniform region containing a vivid food dot (red/orange/pink)
    red_food = (f[:, :, 0] > f[:, :, 1] + 75.0) & (f[:, :, 0] > f[:, :, 2] + 75.0) & (f[:, :, 0] > 170.0)
    if int(red_food.sum()) < 20:
        return None
    # Estimate cell size from the compact red food dot bounding box
    ys, xs = np.nonzero(red_food)
    # Pick tight median region
    my, mx = float(np.median(ys)), float(np.median(xs))
    if not (40 <= my <= H - 40 and 40 <= mx <= W - 40):
        return None
    # Scan periodic grid edges inside the surrounding centered window
    wl = max(0, int(mx - 420))
    wr = min(W, int(mx + 420))
    wt = max(0, int(my - 360))
    wb = min(H, int(my + 360))
    x_res = _periodic_step(gx[wt:wb, wl:wr].mean(axis=0), min_step=16, max_step=64)
    y_res = _periodic_step(gy[wt:wb, wl:wr].mean(axis=1), min_step=16, max_step=64)
    if not x_res or not y_res:
        return None
    sx, sy = x_res[2], y_res[2]
    if not (0.88 <= sx / sy <= 1.14):
        return None
    l, r_x = wl + x_res[0], wl + x_res[1]
    t, b_y = wt + y_res[0], wt + y_res[1]
    cols = max(8, int(round((r_x - l) / sx)))
    rows = max(8, int(round((b_y - t) / sy)))
    if not (8 <= cols <= 32 and 8 <= rows <= 28):
        return None
    return {"rect": (l, t, r_x, b_y), "rows": rows, "cols": cols, "theme": "generic"}


def detect_snake_board(rgb: np.ndarray) -> dict | None:
    return detect_google_snake_board(rgb) or detect_generic_snake_board(rgb)


# ---- Frame State Reader -----------------------------------------------------

def read_snake_cells(
    board_rgb: np.ndarray,
    rows: int,
    cols: int,
    theme: str,
) -> tuple[set[tuple[int, int]], tuple[int, int] | None, tuple[int, int] | None]:
    """Read (snake_cells, food_cell, eye_head_hint) from the cropped board RGB image."""
    H, W, _ = board_rgb.shape
    ch = H / float(rows)
    cw = W / float(cols)
    snake_cells: set[tuple[int, int]] = set()
    food_cell: tuple[int, int] | None = None
    best_food_score = 0.0
    head_hint: tuple[int, int] | None = None
    best_head_score = 0.0

    f = board_rgb.astype(np.float32)
    # For generic theme, estimate median background RGB from the whole board.
    bg_med = np.median(f.reshape(-1, 3), axis=0) if theme != "google" else None

    for r in range(rows):
        y0 = int(round(r * ch))
        y1 = min(H, int(round((r + 1) * ch)))
        py = max(1, int((y1 - y0) * 0.14))
        for c in range(cols):
            x0 = int(round(c * cw))
            x1 = min(W, int(round((c + 1) * cw)))
            px = max(1, int((x1 - x0) * 0.14))
            patch = f[y0 + py:y1 - py, x0 + px:x1 - px]
            if patch.size == 0:
                continue
            pr, pg, pb = patch[:, :, 0], patch[:, :, 1], patch[:, :, 2]

            if theme == "google":
                # Blue snake pixels (dominant blue channel)
                blue_frac = float(((pb > pr + 38.0) & (pb > pg + 10.0) & (pb >= 120.0)).mean())
                if blue_frac >= 0.24:
                    snake_cells.add((r, c))
                    # Google Snake head has bright white sclera eyes inside the blue head cell!
                    white_frac = float(((pr > 215.0) & (pg > 215.0) & (pb > 215.0)).mean())
                    if white_frac > best_head_score and white_frac >= 0.025:
                        best_head_score = white_frac
                        head_hint = (r, c)
                    continue
                # Red apple pixels
                red_frac = float(((pr > pg + 60.0) & (pr > pb + 60.0) & (pr >= 150.0)).mean())
                if red_frac > best_food_score and red_frac >= 0.16:
                    best_food_score = red_frac
                    food_cell = (r, c)
            else:
                # Generic theme: vivid red food vs distinct non-background snake cells
                red_frac = float(((pr > pg + 65.0) & (pr > pb + 65.0) & (pr >= 155.0)).mean())
                if red_frac > best_food_score and red_frac >= 0.18:
                    best_food_score = red_frac
                    food_cell = (r, c)
                    continue
                diff = float(np.max(np.abs(patch - bg_med), axis=2).mean())
                if diff >= 36.0:
                    snake_cells.add((r, c))

    return snake_cells, food_cell, head_hint


def _init_body_order(
    snake_cells: set[tuple[int, int]],
    head_hint: tuple[int, int] | None,
) -> list[tuple[int, int]]:
    """Order connected snake cells from [head, ..., tail] on frame 0."""
    if not snake_cells:
        return []
    head = head_hint if (head_hint in snake_cells) else max(snake_cells, key=lambda p: (p[1], p[0]))
    order = [head]
    rem = set(snake_cells) - {head}
    cur = head
    while rem:
        nxt = None
        for d in _DIRS:
            dr, dc = _DIR_DELTA[d]
            cand = (cur[0] + dr, cur[1] + dc)
            if cand in rem:
                nxt = cand
                break
        if nxt is None:
            break
        order.append(nxt)
        rem.remove(nxt)
        cur = nxt
    return order


# ---- Tool Entry Point -------------------------------------------------------

def run(max_seconds: int = 180, visual_cursor: bool = True) -> str:
    if not read_window.listening():
        return "Refused: I am paused, so I did not play Snake."

    max_s = max(10, min(600, int(max_seconds)))
    start_hwnd = int(_user32.GetForegroundWindow() or 0)
    title = _window_title(start_hwnd)
    bad = _is_non_game_window(title)
    if bad:
        return f"Refused: {bad}"

    win_rect = _input.foreground_rect()
    if win_rect is None:
        return "Failed: could not read the focused window bounds."

    apples = 0
    moves = 0
    t_start = time.perf_counter()

    try:
        with _MSS() as sct:
            clamped = _clamp_rect(sct, win_rect)
            if clamped is None:
                return "Failed: focused window is too small or off-screen."
            full_rgb = _grab_rgb(sct, clamped)
            info = detect_snake_board(full_rgb)
            if info is None:
                return (
                    "Failed: could not find a live Snake grid. Make sure Google Snake or a grid-based "
                    "Snake game is visible in the focused window."
                )

            bl, bt, br, bb = info["rect"]
            rows, cols, theme = info["rows"], info["cols"], info["theme"]
            cl, ct, _, _ = clamped
            board_screen = (cl + bl, ct + bt, cl + br, ct + bb)

            if visual_cursor and swipe_visual is not None:
                try:
                    cy = (board_screen[1] + board_screen[3]) * 0.5
                    swipe_visual(board_screen[0] + 20, cy, board_screen[2] - 20, cy, 0.18, board_screen)
                except Exception:
                    pass

            init_board = _grab_rgb(sct, board_screen)
            init_luma = float(init_board.mean())
            snake_cells, food_cell, head_hint = read_snake_cells(init_board, rows, cols, theme)
            if not snake_cells:
                return "Failed: detected the Snake grid, but could not find the snake sprite inside it."

            body_order = _init_body_order(snake_cells, head_hint)
            head = body_order[0]
            current_dir = "right"
            if len(body_order) >= 2:
                current_dir = _dir_between(body_order[1], body_order[0])

            # Layer 2 live probe: press current_dir (starts Google Snake automatically!) and check animation.
            _press_arrow(current_dir)
            time.sleep(0.28)
            after_board = _grab_rgb(sct, board_screen)
            adiff = np.abs(after_board.astype(np.float32) - init_board.astype(np.float32))
            if float(adiff.mean()) < 0.25 and int((adiff.max(axis=2) >= 18.0).sum()) < 40:
                return (
                    f"Refused: '{title}' did not respond when I pressed Arrow keys — looks like a static picture "
                    "or the Snake game was not focused."
                )

            t_start = time.perf_counter()
            last_head_move = t_start
            last_sent_for_head: tuple[int, int] | None = None
            prev_cells = snake_cells
            prev_food = food_cell

            while True:
                now = time.perf_counter()
                elapsed = now - t_start
                if elapsed >= max_s:
                    break
                if not read_window.listening():
                    return f"Stopped (paused) after {elapsed:.1f}s ({apples} apple(s), {moves} turns, len {len(body_order)})."
                if int(_user32.GetForegroundWindow() or 0) != start_hwnd:
                    return f"Stopped (window focus changed) after {elapsed:.1f}s ({apples} apple(s), {moves} turns, len {len(body_order)})."

                board = _grab_rgb(sct, board_screen)
                if init_luma > 70.0 and float(board.mean()) < init_luma * 0.72:
                    return f"Game Over! Survived {elapsed:.1f}s ({apples} apple(s), {moves} turns, len {len(body_order)})."

                cells, food, eye_head = read_snake_cells(board, rows, cols, theme)
                if not cells:
                    if now - last_head_move >= 0.8:
                        return f"Game Over! Survived {elapsed:.1f}s ({apples} apple(s), {moves} turns, len {len(body_order)})."
                    time.sleep(0.01)
                    continue

                # Track newly occupied cell -> exact moving head!
                added = cells - prev_cells
                removed = prev_cells - cells
                if added:
                    last_head_move = now
                    new_head = None
                    if eye_head in added:
                        new_head = eye_head
                    else:
                        # Prefer adjacent cell to previous head along current_dir
                        for cand in added:
                            if abs(cand[0] - head[0]) + abs(cand[1] - head[1]) == 1:
                                new_head = cand
                                break
                        if new_head is None:
                            new_head = next(iter(added))
                    if abs(new_head[0] - head[0]) + abs(new_head[1] - head[1]) == 1:
                        current_dir = _dir_between(head, new_head)
                    head = new_head
                    body_order.insert(0, head)
                    if food_cell is not None and head == prev_food:
                        apples += 1
                    elif removed:
                        for rc in removed:
                            if rc in body_order:
                                body_order.remove(rc)
                    while len(body_order) > len(cells):
                        body_order.pop()
                    prev_cells = cells
                    if food is not None:
                        prev_food = food
                        food_cell = food
                elif (now - last_head_move) >= 1.25:
                    return f"Game Over! Survived {elapsed:.1f}s ({apples} apple(s), {moves} turns, len {len(body_order)})."

                # Only issue a turn decision once per new head cell!
                if head != last_sent_for_head:
                    if len(cells) >= rows * cols:
                        return f"Won Snake! Filled {cols}x{rows} board ({apples} apples, {elapsed:.1f}s)!"
                    d = choose_snake_move(head, body_order, cells, food_cell or food, rows, cols, current_dir)
                    if d is not None and d != current_dir:
                        _press_arrow(d)
                        current_dir = d
                        moves += 1
                    last_sent_for_head = head

                time.sleep(0.008)
    except Exception as exc:
        return f"Error: Snake loop stopped ({type(exc).__name__}: {exc})."

    elapsed = time.perf_counter() - t_start
    return f"Stopped at {max_s}s safety cap ({apples} apple(s), {moves} turns, len {len(body_order)})."
