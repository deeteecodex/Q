"""q_launcher.pyw - invisible tiny launcher/watchdog for Q (~6 MB RAM, 0 MB VRAM, 0% CPU).

Uses native Win32 RegisterHotKey (zero pynput, zero keyboard-hook conflicts with Q):
  * On launch / login: starts Q (main.py via pythonw.exe) straight into welcome_mode.
  * While Q is RUNNING: registers NO hotkeys at all and simply waits on Q's process handle.
      - Ctrl+Alt+Space summons / dismisses Q (handled solely by Q).
      - Ctrl+Alt+Q exits Q completely (0 MB VRAM, 0 MB model RAM for gaming).
  * The instant Q EXITS: registers Ctrl+Alt+Space (relaunch Q) and Ctrl+Alt+Shift+Q (quit launcher)
    via Win32 RegisterHotKey and blocks on GetMessageW.
  * Pressing Ctrl+Alt+Space unregisters both hotkeys, relaunches Q, and waits again.

Single-instance protected via a named Windows mutex. Logs every step to logs/launcher.log.
"""

import ctypes
import datetime
import subprocess
import sys
import traceback
from ctypes import wintypes
from pathlib import Path

HERE = Path(__file__).resolve().parent
LOG_FILE = HERE / "logs" / "launcher.log"
PYTHONW = HERE / ".venv" / "Scripts" / "pythonw.exe"
MAIN_PY = HERE / "main.py"
MUTEX_NAME = "Local\\QAssistantLauncher_SingleInstance"

# Win32 hotkey constants
WM_HOTKEY = 0x0312
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_NOREPEAT = 0x4000
VK_SPACE = 0x20
VK_Q = 0x51
ID_RELAUNCH = 1
ID_QUIT_LAUNCHER = 2

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
_user32.RegisterHotKey.restype = wintypes.BOOL
_user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
_user32.UnregisterHotKey.restype = wintypes.BOOL
_user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
_user32.GetMessageW.restype = ctypes.c_int
_kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
_kernel32.CreateMutexW.restype = wintypes.HANDLE

_mutex_handle = None


def _log(msg: str) -> None:
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with open(LOG_FILE, "a", encoding="utf-8") as fh:
            fh.write(f"[{stamp}] {msg}\n")
    except Exception:
        pass


def _setup_streams() -> None:
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        fh = open(LOG_FILE, "a", encoding="utf-8", buffering=1)
        if sys.stdout is None or sys.executable.lower().endswith("pythonw.exe"):
            sys.stdout = fh
            sys.stderr = fh
    except Exception:
        pass


def _acquire_single_instance() -> bool:
    """Return False if another q_launcher.pyw is already running."""
    global _mutex_handle
    handle = _kernel32.CreateMutexW(None, False, MUTEX_NAME)
    if not handle:
        return True
    _mutex_handle = handle
    ERROR_ALREADY_EXISTS = 183
    return ctypes.get_last_error() != ERROR_ALREADY_EXISTS


def _spawn_q() -> subprocess.Popen | None:
    if not PYTHONW.exists() or not MAIN_PY.exists():
        _log(f"ERROR missing executable or main.py: {PYTHONW} | {MAIN_PY}")
        return None
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    try:
        proc = subprocess.Popen(
            [str(PYTHONW), str(MAIN_PY)],
            cwd=str(HERE),
            creationflags=flags,
            close_fds=True,
        )
        _log(f"spawned Q pid={proc.pid}")
        return proc
    except Exception as exc:
        _log(f"ERROR spawning Q: {exc!r}")
        return None


def _register_standby_hotkeys() -> bool:
    ok1 = bool(_user32.RegisterHotKey(None, ID_RELAUNCH, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_SPACE))
    if not ok1:
        _log(f"ERROR RegisterHotKey(Ctrl+Alt+Space) failed (err={ctypes.get_last_error()})")
    ok2 = bool(_user32.RegisterHotKey(None, ID_QUIT_LAUNCHER, MOD_CONTROL | MOD_ALT | MOD_SHIFT | MOD_NOREPEAT, VK_Q))
    if not ok2:
        _log(f"WARNING RegisterHotKey(Ctrl+Alt+Shift+Q) failed (err={ctypes.get_last_error()})")
    return ok1


def _unregister_standby_hotkeys() -> None:
    _user32.UnregisterHotKey(None, ID_RELAUNCH)
    _user32.UnregisterHotKey(None, ID_QUIT_LAUNCHER)


def _wait_for_hotkey() -> str:
    """Block on Win32 GetMessageW (0% CPU) until Ctrl+Alt+Space or Ctrl+Alt+Shift+Q."""
    msg = wintypes.MSG()
    while _user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        if msg.message == WM_HOTKEY:
            if msg.wParam == ID_RELAUNCH:
                return "relaunch"
            if msg.wParam == ID_QUIT_LAUNCHER:
                return "quit"
    return "quit"


def _wait_with_pynput() -> str:
    """Fallback if RegisterHotKey is blocked (e.g. another app owns Ctrl+Alt+Space):
    use pynput ONLY while Q is dead, so there is never a hook conflict with Q."""
    import threading
    from pynput import keyboard

    result = {"action": "quit"}
    done = threading.Event()

    def _on_relaunch() -> None:
        result["action"] = "relaunch"
        done.set()

    def _on_quit() -> None:
        result["action"] = "quit"
        done.set()

    listener = keyboard.GlobalHotKeys(
        {
            "<ctrl>+<alt>+<space>": _on_relaunch,
            "<ctrl>+<alt>+<shift>+q": _on_quit,
        }
    )
    listener.start()
    _log("standby ready (pynput fallback): Ctrl+Alt+Space relaunches Q, Ctrl+Alt+Shift+Q quits launcher")
    try:
        while not done.wait(0.5):
            if not listener.is_alive():
                _log("WARNING pynput standby listener died; restarting")
                listener = keyboard.GlobalHotKeys(
                    {
                        "<ctrl>+<alt>+<space>": _on_relaunch,
                        "<ctrl>+<alt>+<shift>+q": _on_quit,
                    }
                )
                listener.start()
    finally:
        try:
            listener.stop()
        except Exception:
            pass
    return result["action"]


def main() -> None:
    _setup_streams()
    if not _acquire_single_instance():
        _log("another launcher is already running; exiting")
        return
    _log("launcher started")
    try:
        while True:
            proc = _spawn_q()
            if proc is not None:
                rc = proc.wait()
                _log(f"Q pid={proc.pid} exited (rc={rc}); entering standby")
            if _register_standby_hotkeys():
                _log("standby ready (Win32 RegisterHotKey): Ctrl+Alt+Space relaunches Q, Ctrl+Alt+Shift+Q quits launcher")
                action = _wait_for_hotkey()
                _unregister_standby_hotkeys()
            else:
                _unregister_standby_hotkeys()
                _log("falling back to pynput standby (Ctrl+Alt+Space may already be registered by another app)")
                action = _wait_with_pynput()
            if action == "quit":
                _log("Ctrl+Alt+Shift+Q pressed; launcher exiting")
                return
            _log("Ctrl+Alt+Space pressed in standby; relaunching Q")
    except Exception:
        _log(f"FATAL in launcher main:\n{traceback.format_exc()}")


if __name__ == "__main__":
    main()
