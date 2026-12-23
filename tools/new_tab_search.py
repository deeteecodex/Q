"""new_tab_search: Q opens a new tab in Brave and searches a site, as a person would, with ONE spoken yes.

"Open a new tab and search YouTube for Kanye West" is a fixed little script, so it is approved once as a whole (not once per
click): if Brave is closed it is launched, if it is in the background it is focused, then the ghost cursor flies to Brave's
"+" (new tab) button and presses it (skipped on a freshly launched New Tab window), flies on to the address bar, the search
page address is pasted in (through the clipboard, which is restored afterwards) and Enter is pressed. It runs in plain code on
the brain's thread: one model call, no read_window first, no voice, and the island shows the question.

Only these sites (the address is built here, never taken from the model): see SITES. For anything else, or for a fast direct
URL without the cursor/confirmation, the model uses open_url. Every step re-checks the live window (eyes.resolve), pause or
dismiss stops the script between steps, and the clipboard is never overwritten when it holds something that is not text.
"""

import subprocess
import time
from urllib.parse import quote_plus

from . import _input, click_element, open_url, read_window

PERMISSION = "risky"
ABILITY = "open a new tab in my browser (opening or focusing it if needed) and search Google, YouTube or Wikipedia, only after I say yes out loud"
SILENT = True                            # no spoken question and no spoken report: the island asks, sounds answer
TERMINAL = False                         # keep the loop open so Q can interact with results if asked

SITES = {
    "youtube": ("YouTube", "https://www.youtube.com/results?search_query={q}"),
    "google": ("Google", "https://www.google.com/search?q={q}"),
    "wikipedia": ("Wikipedia", "https://en.wikipedia.org/w/index.php?search={q}"),
}
ALIASES = {"yt": "youtube", "you tube": "youtube", "web": "google", "wiki": "wikipedia"}
MAX_QUERY = 120

SCHEMA = {
    "type": "function",
    "name": "new_tab_search",
    "description": "Search Google, YouTube or Wikipedia in a NEW TAB in my browser, with the cursor doing it visibly. Works whether "
                   "the browser is already in front, open in the background, or closed (opens or focuses it automatically after I "
                   "say yes). Do NOT call read_window first: this tool does everything itself. Use open_url instead when opening "
                   "a specific site/service directly (like Spotify, Myntra, Netflix) rather than searching. "
                   "I am asked once before it runs, so do not announce it. If it is refused or cancelled, say so and do not try "
                   "again unless I ask.",
    "parameters": {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "What to search for, exactly as I said it."},
            "site": {"type": "string", "description": "google, youtube or wikipedia. ALWAYS use google when I did not name a site — ONLY use youtube when I explicitly say YouTube, video, song, or watch."},
        },
        "required": ["query", "site"],
        "additionalProperties": False,
    },
    "strict": True,
}


class _Stop(Exception):
    """The script ends here; the message is the plain-words result."""


def _site(site: str) -> str | None:
    key = " ".join(str(site).lower().split())
    key = ALIASES.get(key, key)
    return key if key in SITES else None


def describe(query: str, site: str = "google") -> str:
    key = _site(site)
    label = SITES[key][0] if key else str(site)[:20]
    q = " ".join(str(query).split())[:50]
    bname, _ = open_url.find_browser()
    if _input.is_brave_front():
        return f"open a new tab and search {label} for '{q}'"
    if _input.find_brave_window() is not None:
        return f"switch to {bname}, open a new tab and search {label} for '{q}'"
    return f"open {bname} and search {label} for '{q}'"


def _find(elements: list, ctype: str, matches) -> int | None:
    for el in elements:
        if el["type"] == ctype and matches(el["name"].lower()):
            return el["id"]
    return None


def _glide(eyes, element_id: int, start):
    """Fly the cursor to the element's LIVE centre (continuing from `start`) and play the click sound there."""
    try:
        _el, rect = eyes.resolve(element_id)
    except Exception as exc:
        raise _Stop(f"Refused: {exc}")
    cx, cy = (rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2
    if click_element.fly is not None:
        if not click_element.fly(cx, cy, start) or not read_window.listening():
            raise _Stop("Cancelled: I was interrupted. Nothing more was done.")
    click_element.sound("click")
    return cx, cy


def _check(message: str) -> None:
    if message.startswith(("Refused", "Failed")):
        raise _Stop(message)


def _ensure_brave() -> tuple[bool, str | None]:
    """Make sure Brave is open and focused. Returns (need_new_tab, error_message)."""
    if _input.is_brave_front():
        return True, None
    hwnd = _input.find_brave_window()
    if hwnd is not None:
        if not _input.focus_window(hwnd):
            return False, "Failed: Brave is open, but I could not bring it to the front."
        time.sleep(0.15)
        return True, None
    brave = open_url._brave_path()
    if not brave:
        return False, "Refused: Brave could not be found on this PC. Nothing was done."
    try:
        subprocess.Popen([brave], close_fds=True)              # no shell; opens a fresh New Tab window
    except OSError as exc:
        return False, f"Failed: Windows could not open Brave ({exc}). Nothing was done."
    deadline = time.monotonic() + 6.0
    while time.monotonic() < deadline:
        if not read_window.listening():
            return False, "Cancelled: I was interrupted. Nothing more was done."
        hwnd = _input.find_brave_window()
        if hwnd is not None:
            if not _input.is_brave_front():
                _input.focus_window(hwnd, timeout_s=1.0)
            return False, None                                  # freshly launched Brave already has a new tab
        time.sleep(0.2)
    return False, "Failed: Brave launched, but its window did not appear in time."


def run(query: str, site: str = "google") -> str:
    if not read_window.listening():
        return "Refused: I am paused, so I did nothing."
    key = _site(site)
    if key is None:
        return f"Refused: I can only search {', '.join(v[0] for v in SITES.values())} this way. Use open_url for other sites."
    q = " ".join(str(query).split())[:MAX_QUERY]
    if not q:
        return "Refused: there was nothing to search for."
    label, template = SITES[key]
    url = template.format(q=quote_plus(q))

    need_new_tab, err = _ensure_brave()
    if err is not None:
        return err
    if not read_window.listening():
        return "Cancelled: I was interrupted. Nothing more was done."

    eyes = read_window.get_eyes()
    try:
        spot = None
        if need_new_tab:
            try:
                elements = eyes.look()
            except Exception as exc:
                return f"Failed: could not read the window ({exc})."
            if not _input.is_brave_front():
                return "Refused: Brave is not the window in front. Nothing was done."
            plus = _find(elements, "Button", lambda n: n.startswith("new tab"))
            if plus is None:
                return "Refused: I could not find Brave's new tab button. Nothing was done."
            spot = _glide(eyes, plus, None)                     # 1. fly to the "+" and press it
            _check(eyes.click(plus))
        bar = None
        attempts = 8 if need_new_tab else 12
        for _ in range(attempts):                               # 2. find the tab's address bar
            if not read_window.listening():
                raise _Stop("Cancelled: I was interrupted. Nothing more was done.")
            time.sleep(0.25)
            try:
                elements = eyes.look()
            except Exception:
                continue
            bar = _find(elements, "Edit", lambda n: "address and search bar" in n)
            if bar is not None:
                break
        if bar is None:
            raise _Stop("Failed: Brave opened, but I could not find its address bar.")
        _glide(eyes, bar, spot)                                 # 3. fly on to the address bar
        _check(eyes.focus(bar))
        if not read_window.listening():
            raise _Stop("Cancelled: I was interrupted. Nothing more was done.")
        if not _input.paste_text(url) and not eyes.set_value(bar, url):     # 4. put the search address in
            raise _Stop("Failed: I could not type into the address bar.")
        time.sleep(0.2)
        _input.press_enter()                                    # 5. go
        time.sleep(0.15)
    except _Stop as stop:
        return str(stop)
    except Exception as exc:                                    # never raise into the brain: say it
        return f"Failed: the search stopped ({exc})."
    return f"Searched {label} for '{q}' in a new tab." if need_new_tab else f"Opened {open_url.find_browser()[0]} and searched {label} for '{q}'."
