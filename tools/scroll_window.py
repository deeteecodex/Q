"""scroll_window: Q scrolls the focused window up, down, or to the top/bottom using real mouse wheel events.

PERMISSION = "safe": scrolling changes nothing destructive, so it runs immediately without asking.
SILENT = True, TERMINAL = False                         # keep the loop open so Q can inspect or click after scrolling: no voice reply or second model call; the done chime confirms it.
"""

from . import _input, read_window

PERMISSION = "safe"
ABILITY = "scroll up, down, or to the top or bottom of the focused window"
SILENT = True
TERMINAL = False                         # keep the loop open so Q can inspect or click after scrolling

DIST_MAP = {"small": 2, "medium": 5, "large": 10}

SCHEMA = {
    "type": "function",
    "name": "scroll_window",
    "description": "Scroll the currently focused window up, down, or to the top or bottom. "
                   "No confirmation needed and do not call read_window first. Use 'small' for a little bit, 'medium' "
                   "for a normal scroll, 'large' for a big jump, or direction 'top'/'bottom' to jump all the way to "
                   "the very start/end.",
    "parameters": {
        "type": "object",
        "properties": {
            "direction": {"type": "string", "enum": ["down", "up", "top", "bottom"], "description": "Which way to scroll."},
            "amount": {"type": "string", "enum": ["small", "medium", "large"], "description": "How far to scroll (used for up/down)."},
        },
        "required": ["direction", "amount"],
        "additionalProperties": False,
    },
    "strict": True,
}


def run(direction: str = "down", amount: str = "medium") -> str:
    if not read_window.listening():
        return "Refused: I am paused, so I did not scroll. Nothing was done."
    dir_key = str(direction).lower()
    if dir_key in ("top", "bottom"):
        from pywinauto import keyboard
        key = "^{HOME}" if dir_key == "top" else "^{END}"
        try:
            keyboard.send_keys(key, pause=0.02)
            return f"Scrolled to the {dir_key}."
        except Exception as exc:
            return f"Failed: could not scroll to the {dir_key} ({exc})."
    elif dir_key == "up":
        wheel = DIST_MAP.get(str(amount).lower(), DIST_MAP["medium"])
    elif dir_key == "down":
        wheel = -DIST_MAP.get(str(amount).lower(), DIST_MAP["medium"])
    else:
        return f"Refused: unknown scroll direction '{direction}'. Use up, down, top or bottom."

    center = _input.foreground_center()
    if center is None:
        return "Failed: could not find the focused window to scroll."

    from pywinauto import mouse
    try:
        mouse.scroll(coords=center, wheel_dist=wheel)
    except Exception as exc:
        return f"Failed: could not scroll ({exc})."

    return f"Scrolled {dir_key} ({amount})."
