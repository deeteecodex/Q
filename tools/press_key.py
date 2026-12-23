"""press_key: Q presses one safe navigation, game or control key in the focused window.

Strict allow-list in code (no destructive keys like Delete, no OS shortcuts like Alt+F4 / Win+* / Ctrl+W).
Great for arrow-key web games (2048, Snake, Tetris), slides, dialogs, media players, and keyboard navigation.

PERMISSION = "safe": runs immediately without asking.
SILENT = True, TERMINAL = False: no voice reply per press so Q can chain moves cleanly.
"""

import time

from . import read_window

PERMISSION = "safe"
ABILITY = "press a safe keyboard key (arrow keys, WASD, Enter, Space, Escape, Tab, Page Up/Down, Home/End) in the focused window"
SILENT = True
TERMINAL = False

MAX_REPEAT = 10

_KEY_MAP = {
    "up": "{UP}",
    "arrow_up": "{UP}",
    "arrowup": "{UP}",
    "↑": "{UP}",
    "down": "{DOWN}",
    "arrow_down": "{DOWN}",
    "arrowdown": "{DOWN}",
    "↓": "{DOWN}",
    "left": "{LEFT}",
    "arrow_left": "{LEFT}",
    "arrowleft": "{LEFT}",
    "←": "{LEFT}",
    "right": "{RIGHT}",
    "arrow_right": "{RIGHT}",
    "arrowright": "{RIGHT}",
    "→": "{RIGHT}",
    "enter": "{ENTER}",
    "return": "{ENTER}",
    "space": "{SPACE}",
    "spacebar": "{SPACE}",
    "escape": "{ESC}",
    "esc": "{ESC}",
    "tab": "{TAB}",
    "shift_tab": "+{TAB}",
    "backspace": "{BACKSPACE}",
    "home": "{HOME}",
    "end": "{END}",
    "page_up": "{PGUP}",
    "pageup": "{PGUP}",
    "page_down": "{PGDN}",
    "pagedown": "{PGDN}",
    "w": "w",
    "a": "a",
    "s": "s",
    "d": "d",
}

ALLOWED_ENUM = [
    "up", "down", "left", "right",
    "enter", "space", "escape", "tab", "shift_tab",
    "backspace", "home", "end", "page_up", "page_down",
    "w", "a", "s", "d",
]

SCHEMA = {
    "type": "function",
    "name": "press_key",
    "description": "Press one allow-listed keyboard key in the currently focused window (e.g. arrow keys for 2048/games/slides, "
                   "WASD, Enter, Space, Escape, Tab, Backspace, Home/End, Page Up/Down). No confirmation needed. "
                   "For typing words into a box use type_text; for dragging across the screen use swipe; "
                   "for mouse-wheel scrolling use scroll_window. No dangerous shortcuts or Delete key allowed.",
    "parameters": {
        "type": "object",
        "properties": {
            "key": {"type": "string", "enum": ALLOWED_ENUM, "description": "Which key to press."},
            "repeat": {"type": "integer", "description": "How many times to press the key (1 to 10; usually 1)."},
        },
        "required": ["key", "repeat"],
        "additionalProperties": False,
    },
    "strict": True,
}


def resolve_key(key: str) -> str | None:
    """Return the pywinauto send_keys token for an allow-listed key, or None if disallowed."""
    norm = " ".join(str(key or "").strip().lower().replace("-", "_").split())
    return _KEY_MAP.get(norm)


def run(key: str, repeat: int = 1) -> str:
    if not read_window.listening():
        return "Refused: I am paused, so I did not press any key. Nothing was done."
    token = resolve_key(key)
    if token is None:
        return f"Refused: '{key}' is not an allowed safe key. Nothing was done."
    try:
        count = int(repeat)
    except (TypeError, ValueError):
        count = 1
    count = max(1, min(MAX_REPEAT, count))

    from pywinauto import keyboard
    pressed = 0
    try:
        for i in range(count):
            if not read_window.listening():
                return f"Cancelled: paused after pressing '{key}' {pressed} time(s)."
            keyboard.send_keys(token, pause=0.04)
            pressed += 1
            if i + 1 < count:
                time.sleep(0.06)
    except Exception as exc:
        return f"Failed: could not press '{key}' ({exc})."

    return f"Pressed '{key}'." if pressed == 1 else f"Pressed '{key}' {pressed} times."
