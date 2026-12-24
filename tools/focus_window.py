"""focus_window: bring an already-open desktop window to the foreground by title."""

from __future__ import annotations

import ctypes

from .list_windows import get_open_windows

PERMISSION = "safe"
ABILITY = "switch focus to an already-open desktop window"
SILENT = True
TERMINAL = False

_user32 = ctypes.windll.user32
_SW_RESTORE = 9

SCHEMA = {
    "type": "function",
    "name": "focus_window",
    "description": (
        "Bring an already-open desktop window to the front (matching part of its title). "
        "Use before read_window when the app or site I asked for is in another open window."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "title": {
                "type": "string",
                "description": "Substring of the target window title (e.g. 'Brave', 'YouTube', 'Spotify', 'Notepad').",
            },
        },
        "required": ["title"],
        "additionalProperties": False,
    },
    "strict": True,
}


def run(title: str) -> str:
    needle = (title or "").strip().lower()
    if not needle:
        return "Refused: empty window title."
    wins = get_open_windows()
    match = next(((h, t) for h, t in wins if needle in t.lower()), None)
    if match is None:
        return f"Not found: no open window matches '{title}'."
    hwnd, full_title = match
    try:
        if _user32.IsIconic(hwnd):
            _user32.ShowWindow(hwnd, _SW_RESTORE)
        _user32.SetForegroundWindow(hwnd)
    except Exception as exc:
        return f"Failed to focus '{full_title}': {exc}"
    res = f"Focused '{full_title}'."
    from . import read_window
    if read_window.auto_refresh:
        return read_window.append_snapshot(res, wait_s=0.25)
    return res
