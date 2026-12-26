"""capture_guard.py - Hide Q's floating overlays from screenshots & screen capture (Windows 10 2004+ / 11).

Uses Win32 SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE):
  - Windows remain 100% visible and interactive to human eyes.
  - DWM omits them cleanly (transparent pass-through, no black box) from Snipping Tool, Win+Shift+S,
    mss (Circle-to-Search / Full Screen saves), OBS, Discord, Zoom, and DXGI capture.

Automatically re-applies on Show and WinIdChange so lazy or recreated Qt handles stay covered.
"""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes

from PySide6.QtCore import QEvent, QObject

WDA_NONE = 0x00000000
WDA_EXCLUDEFROMCAPTURE = 0x00000011


def is_supported() -> bool:
    if sys.platform != "win32":
        return False
    try:
        return sys.getwindowsversion().build >= 19041
    except Exception:
        return False


def _window_obj(target):
    """Unwrap GpuAuroraOverlay -> its underlying QQuickView; leave QWidget/QWindow as-is."""
    view = getattr(target, "_view", None)
    return view if view is not None else target


def _existing_hwnd(obj) -> int:
    """Return the native HWND only if already created (avoids forcing premature handle creation)."""
    try:
        if hasattr(obj, "internalWinId"):
            wid = obj.internalWinId()
            return int(wid) if wid else 0
        if hasattr(obj, "winId"):
            wid = obj.winId()
            return int(wid) if wid else 0
    except Exception:
        pass
    return 0


def set_excluded(target, exclude: bool) -> bool:
    """Apply WDA_EXCLUDEFROMCAPTURE (or WDA_NONE) to a QWidget / QWindow / GpuAuroraOverlay."""
    if not is_supported():
        return False
    obj = _window_obj(target)
    hwnd = _existing_hwnd(obj)
    if not hwnd:
        return False
    affinity = WDA_EXCLUDEFROMCAPTURE if exclude else WDA_NONE
    try:
        user32 = ctypes.windll.user32
        user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
        user32.SetWindowDisplayAffinity.restype = wintypes.BOOL
        return bool(user32.SetWindowDisplayAffinity(wintypes.HWND(hwnd), wintypes.DWORD(affinity)))
    except Exception:
        return False


def get_affinity(target) -> int | None:
    """Read back the current Win32 display affinity DWORD (for verification/diagnostics)."""
    if not is_supported():
        return None
    obj = _window_obj(target)
    hwnd = _existing_hwnd(obj)
    if not hwnd:
        return None
    try:
        val = wintypes.DWORD(0)
        user32 = ctypes.windll.user32
        user32.GetWindowDisplayAffinity.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowDisplayAffinity.restype = wintypes.BOOL
        if user32.GetWindowDisplayAffinity(wintypes.HWND(hwnd), ctypes.byref(val)):
            return int(val.value)
    except Exception:
        pass
    return None


class CaptureGuard(QObject):
    """Tracks Q's floating overlay windows and keeps their capture affinity synced with a live toggle."""

    def __init__(self, enabled: bool = True, parent=None) -> None:
        super().__init__(parent)
        self._enabled = bool(enabled)
        self._targets: list = []

    @property
    def enabled(self) -> bool:
        return self._enabled

    def register(self, *targets) -> None:
        for t in targets:
            if t is None:
                continue
            win = _window_obj(t)
            if win in self._targets:
                continue
            self._targets.append(win)
            try:
                win.installEventFilter(self)
            except Exception:
                pass
            set_excluded(win, self._enabled)

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = bool(enabled)
        for win in self._targets:
            set_excluded(win, self._enabled)

    def eventFilter(self, obj, event) -> bool:
        if obj in self._targets and event.type() in (QEvent.Type.Show, QEvent.Type.WinIdChange):
            set_excluded(obj, self._enabled)
        return False
