"""swipe: Q performs a smooth mouse drag/swipe gesture inside the focused window.

Distinct from scroll_window (mouse wheel): this presses the left button, smoothly drags across the
focused window's center along up/down/left/right, and releases — so touch-style web games (like 2048),
carousels, card decks, maps, and canvas drags actually receive pointermove/mousemove events.

PERMISSION = "safe": drags inside the focused window only; always releases the mouse button in finally.
SILENT = True, TERMINAL = False: no voice reply per swipe so Q can chain gestures cleanly.
"""

import time

from . import _input, click_element, read_window

PERMISSION = "safe"
ABILITY = "swipe or drag left, right, up or down inside the focused window (distinct from mouse-wheel scrolling)"
SILENT = True
TERMINAL = False

DIST_FRACTION = {
    "short": 0.20,
    "medium": 0.35,
    "long": 0.50,
}
DIRECTIONS = {
    "up": (0, -1),
    "down": (0, 1),
    "left": (-1, 0),
    "right": (1, 0),
}
DRAG_STEPS = 12
DRAG_DURATION_S = 0.18
EDGE_MARGIN = 24

SCHEMA = {
    "type": "function",
    "name": "swipe",
    "description": "Perform a smooth left-button drag/swipe gesture across the center of the focused window (up, down, left, right). "
                   "Use this for touch-style games (like 2048), image carousels, sliders, card decks, or panning — NOT for ordinary "
                   "webpage scrolling (use scroll_window for mouse-wheel scrolling).",
    "parameters": {
        "type": "object",
        "properties": {
            "direction": {"type": "string", "enum": ["up", "down", "left", "right"], "description": "Which way to swipe/drag."},
            "distance": {"type": "string", "enum": ["short", "medium", "long"], "description": "How far to drag across the window."},
        },
        "required": ["direction", "distance"],
        "additionalProperties": False,
    },
    "strict": True,
}


def compute_swipe_points(
    rect: tuple[int, int, int, int],
    direction: str,
    distance: str = "medium",
) -> tuple[tuple[int, int], tuple[int, int]] | None:
    """Compute (start_xy, end_xy) clamped safely inside rect for a swipe direction & distance."""
    vec = DIRECTIONS.get(str(direction or "").strip().lower())
    if vec is None:
        return None
    left, top, right, bottom = rect
    w, h = right - left, bottom - top
    if w < 60 or h < 60:
        return None
    frac = DIST_FRACTION.get(str(distance or "medium").strip().lower(), DIST_FRACTION["medium"])
    span = min(w, h) * frac
    half = span / 2.0
    cx, cy = (left + right) / 2.0, (top + bottom) / 2.0
    dx, dy = vec
    sx = int(round(cx - dx * half))
    sy = int(round(cy - dy * half))
    ex = int(round(cx + dx * half))
    ey = int(round(cy + dy * half))

    min_x, max_x = left + EDGE_MARGIN, right - EDGE_MARGIN
    min_y, max_y = top + EDGE_MARGIN, bottom - EDGE_MARGIN
    if min_x >= max_x or min_y >= max_y:
        return None
    sx = max(min_x, min(max_x, sx))
    ex = max(min_x, min(max_x, ex))
    sy = max(min_y, min(max_y, sy))
    ey = max(min_y, min(max_y, ey))
    if sx == ex and sy == ey:
        return None
    return (sx, sy), (ex, ey)


def run(direction: str, distance: str = "medium") -> str:
    if not read_window.listening():
        return "Refused: I am paused, so I did not swipe. Nothing was done."
    rect = _input.foreground_rect()
    if rect is None:
        return "Failed: could not find the focused window to swipe."
    pts = compute_swipe_points(rect, direction, distance)
    if pts is None:
        return f"Refused: could not compute a swipe for direction '{direction}' in this window."
    start, end = pts

    if click_element.fly is not None:
        if not click_element.fly(start[0], start[1]) or not read_window.listening():
            return "Cancelled: I was interrupted before swiping. Nothing was done."
    click_element.sound("click")

    from pywinauto import mouse
    sx, sy = start
    ex, ey = end
    step_sleep = DRAG_DURATION_S / DRAG_STEPS
    pressed = False
    last_x, last_y = sx, sy
    try:
        mouse.press(button="left", coords=(sx, sy))
        pressed = True
        for i in range(1, DRAG_STEPS + 1):
            if not read_window.listening():
                return f"Cancelled: paused mid-swipe {direction}."
            t = i / DRAG_STEPS
            ix = int(round(sx + (ex - sx) * t))
            iy = int(round(sy + (ey - sy) * t))
            mouse.move(coords=(ix, iy))
            last_x, last_y = ix, iy
            time.sleep(step_sleep)
    except Exception as exc:
        return f"Failed: could not swipe {direction} ({exc})."
    finally:
        if pressed:
            try:
                mouse.release(button="left", coords=(last_x, last_y))
            except Exception:
                pass

    return f"Swiped {direction} ({distance})."
