"""open_app: launch an installed Windows app (Start Menu auto-discovery + safety blocklist).

Replaces the old 4-app hardcoded list: scans `Get-StartApps` once in a background thread
(atomic dict swap), keeps instant core shortcuts, and blocks dangerous admin/shell/uninstaller apps.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading

PERMISSION = "safe"
ABILITY = "open installed Windows apps (like Brave, Notepad, Calculator, Settings, Netflix, Spotify, etc.)"
SILENT = True
TERMINAL = False                                   # keep the loop open so Q can chain steps after opening an app

# Instant built-in entries (available even before the background Start-menu scan finishes)
_BROWSER_ALIASES = {"browser", "web browser", "internet browser"}
_CORE_ALIASES = {
    "brave": "brave", "google brave": "brave",
    "notepad": "notepad",
    "calculator": "calculator", "calc": "calculator",
    "settings": "settings",
    "explorer": "explorer", "file explorer": "explorer", "files": "explorer",
}
_CORE_LAUNCH = {
    "brave": "brave",
    "notepad": "notepad",
    "calculator": "calc",
    "settings": "ms-settings:",
    "explorer": "explorer",
}

# Safety blocklist: never auto-launch shells, registry tools, or uninstallers by voice/chat
_BLOCKED_SUBSTRINGS = (
    "powershell", "pwsh", "command prompt", "cmd.exe", "terminal",
    "registry editor", "regedit", "uninstall", "remove ", "disk cleanup",
    "system configuration", "task scheduler", "services", "local security",
    "group policy", "computer management", "hyper-v",
)

# Atomically swapped by the background scan: {normalized_name: (display_name, app_id)}
_START_APPS: dict[str, tuple[str, str]] = {}
_SCAN_STARTED = False
_SCAN_DONE = threading.Event()
_SCAN_LOCK = threading.Lock()

SCHEMA = {
    "type": "function",
    "name": "open_app",
    "description": (
        "Open an installed application on my PC (e.g. Brave, Netflix, Spotify, VS Code, Notepad, "
        "Calculator, Settings, File Explorer). Pass the app name as I said it. If the app is not "
        "installed locally, use open_url for web services instead."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "app": {"type": "string", "description": "The app name as I said it, for example Netflix or Brave."},
        },
        "required": ["app"],
        "additionalProperties": False,
    },
    "strict": True,
}


def _normalize(name: str) -> str:
    n = (name or "").strip().strip(".,!?\"'").lower()
    if n.startswith("the "):
        n = n[4:]
    return " ".join(n.split())


def _is_blocked(name_low: str) -> bool:
    return any(b in name_low for b in _BLOCKED_SUBSTRINGS)


def _scan_start_apps() -> None:
    global _START_APPS
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-Command", "Get-StartApps | ConvertTo-Json -Compress"],
            capture_output=True,
            text=True,
            timeout=12,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        raw = (proc.stdout or "").strip()
        if raw:
            data = json.loads(raw)
            if isinstance(data, dict):
                data = [data]
            fresh: dict[str, tuple[str, str]] = {}
            for entry in data:
                dname = str(entry.get("Name") or "").strip()
                appid = str(entry.get("AppID") or "").strip()
                if not dname or not appid:
                    continue
                low = _normalize(dname)
                if not low or _is_blocked(low):
                    continue
                fresh[low] = (dname, appid)
            _START_APPS = fresh
    except Exception:
        pass
    finally:
        _SCAN_DONE.set()


def _ensure_scan_started(wait_s: float = 0.0) -> None:
    global _SCAN_STARTED
    with _SCAN_LOCK:
        if not _SCAN_STARTED:
            _SCAN_STARTED = True
            threading.Thread(target=_scan_start_apps, name="start-apps-scan", daemon=True).start()
    if wait_s > 0.0 and not _SCAN_DONE.is_set():
        _SCAN_DONE.wait(timeout=wait_s)


def _match_start_app(query: str) -> tuple[str, str] | None:
    apps = _START_APPS
    if not apps:
        return None
    if query in apps:
        return apps[query]
    # Exact word / substring match preferring shortest display name
    hits = [(len(k), v) for k, v in apps.items() if query in k or k in query]
    if hits:
        hits.sort(key=lambda x: x[0])
        return hits[0][1]
    # Token overlap fallback (helps minor Whisper variations like "vs code" vs "visual studio code")
    q_toks = set(query.split())
    if q_toks:
        best = None
        best_score = 0
        for k, v in apps.items():
            kt = set(k.split())
            score = len(q_toks & kt)
            if score > best_score and score >= len(q_toks):
                best_score = score
                best = v
        if best is not None:
            return best
    return None


def run(app: str) -> str:
    query = _normalize(app)
    if not query:
        return "Refused: empty app name. Nothing was opened."
    if _is_blocked(query):
        return f"Refused: '{app}' is blocked for safety. Nothing was opened."

    if query in _BROWSER_ALIASES:
        from . import open_url
        name, exe = open_url.find_browser()
        if exe:
            try:
                subprocess.Popen([exe], close_fds=True)
                return f"Launched {name}."
            except OSError as exc:
                return f"Failed: Windows could not start {name} ({exc}). Nothing was opened."
        try:
            os.startfile("https://")
            return "Launched your default browser."
        except OSError as exc:
            return f"Failed: Windows could not start your default browser ({exc}). Nothing was opened."

    core_key = _CORE_ALIASES.get(query)
    if core_key is not None:
        try:
            os.startfile(_CORE_LAUNCH[core_key])
        except OSError as exc:
            return f"Failed: Windows could not start {core_key} ({exc}). Nothing was opened."
        return f"Launched {core_key}."

    # Wait briefly on the very first non-core launch so the Start-menu scan completes
    _ensure_scan_started(wait_s=4.0)
    match = _match_start_app(query)
    if match is None:
        return (
            f"Not installed: couldn't find '{app}' in Windows Start Menu apps. "
            "If it's a website or streaming service (like Netflix), try open_url instead."
        )
    display_name, app_id = match
    try:
        subprocess.Popen(
            ["explorer.exe", f"shell:AppsFolder\\{app_id}"],
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError as exc:
        return f"Failed: Windows could not start {display_name} ({exc}). Nothing was opened."
    return f"Launched {display_name}."


# Kick off the non-blocking Start-menu index on import
_ensure_scan_started(wait_s=0.0)
