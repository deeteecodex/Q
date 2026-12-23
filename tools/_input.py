"""_input.py - put text into the focused window the way a person would: through the clipboard and Ctrl+V.

Used by the scripted browsing tool (new_tab_search). It runs on the brain's worker thread, never on the GUI thread, and uses the
Windows clipboard API directly (no Qt). Safety rules:
* My clipboard is saved and restored afterwards when it held plain text (or nothing).
* If it holds something that is NOT text (an image, files), the paste is refused: restoring that is not possible and I must
  never lose it. The caller then falls back to the accessibility "set value" route.
* The pasted text is marked "exclude from clipboard history / cloud sync", so Win+V does not keep it.
"""

import ctypes
import time
from ctypes import wintypes

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_user32.OpenClipboard.argtypes = [wintypes.HWND]
_user32.OpenClipboard.restype = wintypes.BOOL
_user32.CloseClipboard.restype = wintypes.BOOL
_user32.EmptyClipboard.restype = wintypes.BOOL
_user32.GetClipboardData.argtypes = [wintypes.UINT]
_user32.GetClipboardData.restype = wintypes.HANDLE
_user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
_user32.SetClipboardData.restype = wintypes.HANDLE
_user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
_user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
_user32.CountClipboardFormats.restype = ctypes.c_int
_user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
_user32.RegisterClipboardFormatW.restype = wintypes.UINT
_user32.GetForegroundWindow.argtypes = []
_user32.GetForegroundWindow.restype = wintypes.HWND
_user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
_user32.GetWindowRect.restype = wintypes.BOOL
_user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_user32.GetWindowTextW.restype = ctypes.c_int
_user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_user32.GetClassNameW.restype = ctypes.c_int
_user32.IsWindowVisible.argtypes = [wintypes.HWND]
_user32.IsWindowVisible.restype = wintypes.BOOL
_user32.IsIconic.argtypes = [wintypes.HWND]
_user32.IsIconic.restype = wintypes.BOOL
_user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
_user32.ShowWindow.restype = wintypes.BOOL
_user32.SetForegroundWindow.argtypes = [wintypes.HWND]
_user32.SetForegroundWindow.restype = wintypes.BOOL
_user32.BringWindowToTop.argtypes = [wintypes.HWND]
_user32.BringWindowToTop.restype = wintypes.BOOL
_WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
_user32.EnumWindows.argtypes = [_WNDENUMPROC, wintypes.LPARAM]
_user32.EnumWindows.restype = wintypes.BOOL
SW_RESTORE = 9
_kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
_kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
_kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
_kernel32.GlobalLock.restype = wintypes.LPVOID
_kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
_kernel32.GlobalUnlock.restype = wintypes.BOOL


def _open(retries: int = 12) -> bool:
    for _ in range(retries):                     # another program may hold the clipboard for a moment
        if _user32.OpenClipboard(None):
            return True
        time.sleep(0.02)
    return False


def get_clipboard():
    """('empty', '') / ('text', the text) / ('other', '') / ('busy', '')."""
    if not _open():
        return "busy", ""
    try:
        if _user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
            handle = _user32.GetClipboardData(CF_UNICODETEXT)
            ptr = _kernel32.GlobalLock(handle) if handle else None
            if not ptr:
                return "other", ""
            try:
                return "text", ctypes.wstring_at(ptr)
            finally:
                _kernel32.GlobalUnlock(handle)
        return ("empty", "") if _user32.CountClipboardFormats() == 0 else ("other", "")
    finally:
        _user32.CloseClipboard()


def _global_from_text(text: str):
    data = (text + "\0").encode("utf-16-le")
    handle = _kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
    if not handle:
        return None
    ptr = _kernel32.GlobalLock(handle)
    if not ptr:
        return None
    ctypes.memmove(ptr, data, len(data))
    _kernel32.GlobalUnlock(handle)
    return handle


def set_clipboard(text: str, hidden: bool) -> bool:
    """Replace the clipboard with `text` ('' = empty it). hidden=True keeps it out of the clipboard history."""
    if not _open():
        return False
    try:
        _user32.EmptyClipboard()
        if not text:
            return True
        handle = _global_from_text(text)
        if not handle or not _user32.SetClipboardData(CF_UNICODETEXT, handle):
            return False
        if hidden:
            fmt = _user32.RegisterClipboardFormatW("ExcludeClipboardContentFromMonitorProcessing")
            flag = _kernel32.GlobalAlloc(GMEM_MOVEABLE, 4)
            if fmt and flag:
                _user32.SetClipboardData(fmt, flag)
        return True
    finally:
        _user32.CloseClipboard()


def paste_text(text: str) -> bool:
    """Ctrl+V `text` into the focused control, then put my clipboard back. False = not done (nothing was pasted)."""
    from pywinauto import keyboard
    kind, old = get_clipboard()
    if kind in ("other", "busy"):
        return False                              # never destroy a copied image or files
    if not set_clipboard(text, hidden=True):
        return False
    time.sleep(0.05)
    keyboard.send_keys("^v", pause=0.02)
    time.sleep(0.3)                               # let the app read the clipboard before it is restored
    set_clipboard(old if kind == "text" else "", hidden=False)
    return True


def press_enter() -> None:
    from pywinauto import keyboard
    keyboard.send_keys("{ENTER}", pause=0.02)


# ---- Win32 window state helpers (no pywinauto import, < 1 ms) ----
def _window_title(hwnd) -> str:
    if not hwnd:
        return ""
    buf = ctypes.create_unicode_buffer(256)
    _user32.GetWindowTextW(hwnd, buf, 256)
    return buf.value.strip()


def _window_class(hwnd) -> str:
    if not hwnd:
        return ""
    buf = ctypes.create_unicode_buffer(128)
    _user32.GetClassNameW(hwnd, buf, 128)
    return buf.value


_BROWSER_SUFFIXES = (
    (" - brave", "brave", "Brave"),
    (" - google chrome", "google chrome", "Chrome"),
    (" - microsoft\u200b edge", "microsoft edge", "Edge"),
    (" - microsoft edge", "microsoft edge", "Edge"),
)


def _browser_name_for_hwnd(hwnd) -> str | None:
    if not hwnd or not _user32.IsWindowVisible(hwnd):
        return None
    title = _window_title(hwnd).lower()
    for suffix, exact, label in _BROWSER_SUFFIXES:
        if title.endswith(suffix) or title == exact:
            return label if _window_class(hwnd) == "Chrome_WidgetWin_1" else None
    return None


def _is_brave_hwnd(hwnd) -> bool:
    return _browser_name_for_hwnd(hwnd) is not None


def foreground_title() -> str:
    return _window_title(_user32.GetForegroundWindow())


def foreground_rect() -> tuple[int, int, int, int] | None:
    """Bounds (left, top, right, bottom) in real screen pixels of the foreground window, or None if invalid."""
    hwnd = _user32.GetForegroundWindow()
    if not hwnd:
        return None
    rect = wintypes.RECT()
    if not _user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return None
    if rect.right <= rect.left or rect.bottom <= rect.top:
        return None
    return rect.left, rect.top, rect.right, rect.bottom


def foreground_center() -> tuple[int, int] | None:
    """Centre (x, y) in real screen pixels of the foreground window, or None if no valid window."""
    r = foreground_rect()
    return ((r[0] + r[2]) // 2, (r[1] + r[3]) // 2) if r else None


def is_brave_front() -> bool:
    return _is_brave_hwnd(_user32.GetForegroundWindow())


def find_brave_window():
    """Return the hwnd of a visible Brave window (preferring the foreground one), or None."""
    fg = _user32.GetForegroundWindow()
    if _is_brave_hwnd(fg):
        return fg
    found = []

    def _cb(hwnd, _lparam):
        if _is_brave_hwnd(hwnd):
            found.append(hwnd)
            return False
        return True

    _user32.EnumWindows(_WNDENUMPROC(_cb), 0)
    return found[0] if found else None


def focus_window(hwnd, timeout_s: float = 1.5) -> bool:
    """Restore (if minimized) and bring a window to the front. True once it owns focus."""
    if not hwnd:
        return False
    if _user32.IsIconic(hwnd):
        _user32.ShowWindow(hwnd, SW_RESTORE)
    _user32.BringWindowToTop(hwnd)
    _user32.SetForegroundWindow(hwnd)
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if _user32.GetForegroundWindow() == hwnd:
            return True
        time.sleep(0.05)
    return _user32.GetForegroundWindow() == hwnd


def window_status_line() -> str:
    """One short line for the system prompt: focused window title + whether a Chromium browser is open."""
    title = foreground_title().replace("'", "")[:60]
    fg_name = _browser_name_for_hwnd(_user32.GetForegroundWindow())
    if fg_name:
        state = f"{fg_name} is open and in front"
    else:
        bg_hwnd = find_brave_window()
        bg_name = _browser_name_for_hwnd(bg_hwnd) if bg_hwnd is not None else None
        if bg_name:
            state = f"{bg_name} is open in the background"
        else:
            state = "Browser is not open"
    label = f"'{title}'" if title else "none"
    return f"Focused window: {label} ({state})."
