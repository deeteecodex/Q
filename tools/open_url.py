"""open_url: open a web page in Brave.

So "open YouTube" or "open Aternos" needs no eyes: the page opens straight away. The model passes the address;
this file decides what is allowed (the rules live in OUR code, never in the model):
  - only http and https (no file:, javascript:, ms-settings: ... those could run things on my PC)
  - a real host name with a dot (no bare "localhost"), no spaces or control characters, no user:password@ tricks
  - a bare "youtube.com" gets https:// added
Brave is started WITHOUT a shell: the address is passed as one plain argument, so a "&" or ";" in an address
can never become a command. If Brave cannot be found, the page opens in the default browser instead (and the
result says so).

One honest risk: a web page the model reads during a search could talk it into opening a link. The prompt only
lets it call tools when I clearly ask, and this tool can only open pages, never run anything. If that ever
worries me, the fix is a spoken confirmation for sites I have not opened before.
"""

import os
import shutil
import subprocess
import winreg
from pathlib import Path
from urllib.parse import urlsplit

PERMISSION = "safe"
ABILITY = "open a website in my browser"
SILENT = True                            # the site opens visibly: no voice reply or second model call
TERMINAL = False                           # keep the loop open so Q can act on the opened page if asked

SCHEMA = {
    "type": "function",
    "name": "open_url",
    "description": "Open a website directly in my browser. Use when the site is NOT already visible on screen (for example "
                   "when the browser is closed, in the background, or not on the New Tab page), OR when I explicitly ask to open "
                   "the URL directly / quickly without clicking. If my browser is in front on the New Tab page (or showing a visible "
                   "shortcut tile or link for that site), use read_window + click_element instead so the cursor clicks it.",
    "parameters": {
        "type": "object",
        "properties": {
            "url": {"type": "string", "description": "The full web address, starting with https://"},
        },
        "required": ["url"],
        "additionalProperties": False,
    },
    "strict": True,
}

_BROWSERS: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "brave": (
        "Brave",
        r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\brave.exe",
        (
            r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
            r"C:\Program Files (x86)\BraveSoftware\Brave-Browser\Application\brave.exe",
            r"%LOCALAPPDATA%\BraveSoftware\Brave-Browser\Application\brave.exe",
        ),
    ),
    "chrome": (
        "Chrome",
        r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe",
        (
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe",
        ),
    ),
    "edge": (
        "Edge",
        r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe",
        (
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            r"%LOCALAPPDATA%\Microsoft\Edge\Application\msedge.exe",
        ),
    ),
}


def _clean(url: str) -> str | None:
    """The address if it is a normal web address, otherwise None."""
    url = url.strip()
    if not url or len(url) > 2000 or any(ch.isspace() or ord(ch) < 32 for ch in url):
        return None
    if "://" not in url:
        url = "https://" + url
    try:
        parts = urlsplit(url)
        host = parts.hostname
        parts.port                              # raises ValueError on a broken port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not host or "." not in host:
        return None
    if parts.username or parts.password:        # https://google.com@evil.com style tricks
        return None
    return url


def _find_browser_key(key: str) -> str | None:
    _label, app_paths, fallbacks = _BROWSERS[key]
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            with winreg.OpenKey(hive, app_paths) as reg_key:
                path = str(winreg.QueryValueEx(reg_key, "")[0]).strip('"')
            if path and Path(path).exists():
                return path
        except OSError:
            continue
    exe = shutil.which(key) or shutil.which(Path(app_paths).name)
    if exe:
        return exe
    for raw in fallbacks:
        p = os.path.expandvars(raw)
        if p and Path(p).exists():
            return p
    return None


def find_browser() -> tuple[str, str | None]:
    """Return (display_name, exe_path_or_None). Honours PREFERRED_BROWSER in .env (brave|chrome|edge|default)."""
    pref = (os.getenv("PREFERRED_BROWSER") or "").strip().lower()
    if pref == "default":
        return "your default browser", None
    if pref in _BROWSERS:
        exe = _find_browser_key(pref)
        if exe:
            return _BROWSERS[pref][0], exe
    for key in ("brave", "chrome", "edge"):
        exe = _find_browser_key(key)
        if exe:
            return _BROWSERS[key][0], exe
    return "your default browser", None


def _brave_path() -> str | None:
    """Backwards-compatible alias: returns the preferred/detected Chromium browser exe path, or None."""
    return find_browser()[1]


def run(url: str) -> str:
    clean = _clean(url)
    if clean is None:
        return ("Refused: that is not a normal web address (only http and https sites are allowed). "
                "Nothing was opened.")
    host = urlsplit(clean).hostname
    name, exe = find_browser()
    try:
        if exe:
            subprocess.Popen([exe, clean], close_fds=True)   # no shell: the address is one plain argument
            return f"Opened {host} in {name}."
        os.startfile(clean)                                  # default browser, still no shell
        return f"Opened {host} in the default browser."
    except OSError as exc:
        return f"Failed: Windows could not open {host} ({exc}). Nothing was opened."
