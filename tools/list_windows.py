"""list_windows: list visible top-level desktop window titles (zero screenshots, ~3 ms)."""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import json

PERMISSION = "read"
ABILITY = "see which desktop windows are currently open"
SILENT = True
TERMINAL = False

_user32 = ctypes.windll.user32
_IGNORE_TITLES = {
    "Program Manager",
    "Windows Input Experience",
    "Settings",
    "Microsoft Text Input Application",
}

SCHEMA = {
    "type": "function",
    "name": "list_windows",
    "description": (
        "List the titles of currently open, visible desktop windows (free, no screenshot). "
        "Use when I ask about an app/window that might already be open in the background "
        "before calling focus_window."
    ),
    "parameters": {
        "type": "object",
        "properties": {},
        "required": [],
        "additionalProperties": False,
    },
    "strict": True,
}


def get_open_windows() -> list[tuple[int, str]]:
    """Return [(hwnd, title), ...] for real visible top-level windows."""
    found: list[tuple[int, str]] = []
    EnumProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)

    def _cb(hwnd, _lp):
        if not _user32.IsWindowVisible(hwnd):
            return True
        length = _user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        ex = _user32.GetWindowLongW(hwnd, -20)  # GWL_EXSTYLE
        # Skip tool windows (overlays, floating pills, tray helpers)
        if ex & 0x00000080:  # WS_EX_TOOLWINDOW
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        _user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if not title or title in _IGNORE_TITLES:
            return True
        found.append((int(hwnd), title[:120]))
        return True

    _user32.EnumWindows(EnumProc(_cb), 0)
    return found


def run() -> str:
    wins = get_open_windows()
    return json.dumps({"windows": [t for _, t in wins]}, ensure_ascii=False)
