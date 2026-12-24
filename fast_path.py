"""fast_path.py - safe, zero-API-call shortcuts for completely unambiguous desktop commands.

Only triggers on exact, short, single-intent phrases (scroll, swipe, arrow/nav key, single core app
launch, or 'open YouTube/Google/Wikipedia and search for X'). Anything nuanced, multi-step, or
ambiguous returns None so the LLM handles it with full intelligence.
"""

from __future__ import annotations

import json
import re

# Single exact core apps safe to launch directly without an LLM call.
_EXACT_APPS = {
    "brave": "brave",
    "browser": "browser",
    "the browser": "browser",
    "web browser": "browser",
    "notepad": "notepad",
    "calculator": "calculator",
    "calc": "calculator",
    "settings": "settings",
    "file explorer": "file explorer",
    "explorer": "explorer",
    "files": "files",
    "spotify": "spotify",
}

_SCROLL_RE = re.compile(
    r"^\s*(?:please\s+|can you\s+|could you\s+)?"
    r"scroll\s+(?:a\s+(?:little|bit)\s+)?(up|down|to\s+the\s+top|to\s+top|top|to\s+the\s+bottom|to\s+bottom|bottom)"
    r"(?:\s+(a\s+little|a\s+bit|slightly|a\s+lot|far))?[.!?]?\s*$",
    re.IGNORECASE,
)

_SWIPE_RE = re.compile(
    r"^\s*(?:please\s+|can you\s+|could you\s+)?"
    r"swipe\s+(up|down|left|right)(?:\s+(short|medium|long))?[.!?]?\s*$",
    re.IGNORECASE,
)

_KEY_RE = re.compile(
    r"^\s*(?:please\s+|can you\s+|could you\s+)?"
    r"(?:press|hit|tap)\s+(?:the\s+)?(up|down|left|right|enter|return|space|spacebar|escape|esc|tab|page\s+up|page\s+down|home|end)"
    r"(?:\s+key)?(?:\s+(\d{1,2})\s+times?)?[.!?]?\s*$",
    re.IGNORECASE,
)

_SITE_SEARCH_RE = re.compile(
    r"^\s*(?:please\s+|can you\s+|could you\s+)?"
    r"(?:open|go to|switch to)\s+(youtube|google|wikipedia|brave|chrome|edge|my browser|the browser)\s+"
    r"and\s+(?:just\s+)?search((?:\s+(?:on|for|youtube|google|wikipedia))*)\s+"
    r"(?!.*\b(?:then|and\s+(?:play|click|open|select|press|scroll|type|download|share|like|subscribe))\b)"
    r"([^,.!?]+)[.!?]?\s*$",
    re.IGNORECASE,
)

_OPEN_APP_RE = re.compile(
    r"^\s*(?:please\s+|can you\s+|could you\s+)?(?:open|launch|start)\s+(?:the\s+)?([a-z ]+?)[.!?]?\s*$",
    re.IGNORECASE,
)

_KEY_NORM = {
    "return": "enter",
    "spacebar": "space",
    "esc": "escape",
    "page up": "page_up",
    "page down": "page_down",
}


def match_command(user_text: str) -> tuple[str, str] | None:
    """Return (tool_name, arguments_json) for an unambiguous fast-path command, or None to use the LLM."""
    text = (user_text or "").strip()
    if not text or len(text) > 120:
        return None
    low = text.lower()

    # 1. Scroll
    m = _SCROLL_RE.match(text)
    if m:
        raw_dir = m.group(1).lower()
        if "top" in raw_dir:
            direction, amount = "top", "medium"
        elif "bottom" in raw_dir:
            direction, amount = "bottom", "medium"
        else:
            direction = raw_dir
            mod = (m.group(2) or "").lower()
            if "little" in mod or "bit" in mod or "slightly" in mod or "little" in low or "bit" in low:
                amount = "small"
            elif "lot" in mod or "far" in mod:
                amount = "large"
            else:
                amount = "medium"
        return "scroll_window", json.dumps({"direction": direction, "amount": amount})

    # 2. Swipe
    m = _SWIPE_RE.match(text)
    if m:
        direction = m.group(1).lower()
        distance = (m.group(2) or "medium").lower()
        return "swipe", json.dumps({"direction": direction, "distance": distance})

    # 3. Single safe keyboard key press
    m = _KEY_RE.match(text)
    if m:
        raw_key = " ".join(m.group(1).lower().split())
        key = _KEY_NORM.get(raw_key, raw_key)
        repeat = max(1, min(10, int(m.group(2)))) if m.group(2) else 1
        return "press_key", json.dumps({"key": key, "repeat": repeat})

    # 4. One-call browser search ('open YouTube and search for Eminem')
    m = _SITE_SEARCH_RE.match(text)
    if m:
        target = m.group(1).lower()
        middle = (m.group(2) or "").lower()
        query = m.group(3).strip().strip("\"'")
        if not query:
            return None
        if target in ("youtube", "google", "wikipedia"):
            site = target
        elif "youtube" in middle:
            site = "youtube"
        elif "wikipedia" in middle:
            site = "wikipedia"
        else:
            site = "google"
        return "new_tab_search", json.dumps({"query": query, "site": site})

    # 5. Exact single core app launch ('open spotify', 'open notepad', 'open browser')
    m = _OPEN_APP_RE.match(text)
    if m:
        app = " ".join(m.group(1).lower().split())
        if app in _EXACT_APPS:
            return "open_app", json.dumps({"app": _EXACT_APPS[app]})

    return None
