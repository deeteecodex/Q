"""click_element: Q presses one button, link or tab in the window I am using, by the id from read_window.

PERMISSION = "risky": it never runs by itself. The spoken confirmation gate (confirm.py) asks me out loud first
("click 'Send' in Notepad?") and the click only happens after a clear yes. Then eyes.click() re-reads the LIVE
element before touching it: it refuses if the window was closed or lost focus, the element's name changed, or it is
hidden, disabled or outside its window. It presses with the accessibility "invoke" action first (no coordinates at all)
and only falls back to a real mouse click at the element's live centre.

Pause is a hard gate: while the island says "Paused" nothing is clicked (the flag is read_window.listening, which
main.py points at the island).
"""

import re

from . import read_window

PERMISSION = "risky"
ABILITY = "press a button, link, tab or control in that window, only after I say yes out loud"
SILENT = True                            # no spoken question and no spoken report: the island shows the question, sounds answer
TERMINAL = False                         # keep the loop open so Q can observe & chain multi-step actions

# Code-level guardrail: even in Eyes & Hands mode (where normal clicks skip confirmation),
# any element whose label matches one of these forces the confirmation gate back ON.
DANGEROUS_RE = re.compile(
    r"\b(delete|del|remove|uninstall|buy|purchase|pay|payment|checkout|place\s+order|send|transfer|submit|"
    r"logout|log\s+out|sign\s+out|format|reset|wipe|publish|post|erase|deactivate|cancel\s+subscription|"
    r"authorize|approve|grant|confirm\s+order|trash|recycle\s+bin)\b",
    re.IGNORECASE,
)


def is_dangerous_text(text: str) -> bool:
    """True if my own words (e.g. 'delete this file') indicate a risky action."""
    return bool(DANGEROUS_RE.search(text or ""))


def is_dangerous(element_id) -> bool:
    """True if this scanned element matches a risky keyword (or cannot be identified)."""
    try:
        eid = int(element_id)
    except (TypeError, ValueError):
        return True
    eyes = read_window.get_eyes()
    label = eyes.label(eid)
    if label is None:
        return True
    return bool(DANGEROUS_RE.search(label[1] or ""))

# main.py sets these. fly(x, y) takes real screen pixels, blocks the brain thread while the ghost cursor flies, and returns True
# when it LANDED (the press follows at once). sound(name) plays a sound effect. With fly = None the click just happens.
fly = None
sound = lambda name: None                # noqa: E731

SCHEMA = {
    "type": "function",
    "name": "click_element",
    "description": "Press or right-click ONE button, link, tab, shortcut tile or other control in the window I am using, by its id from read_window. "
                   "Use button='left' normally, or button='right' to open a context menu. In File Explorer, do NOT left-click a file to delete it "
                   "(that opens the file): right-click it for the menu, or click the toolbar Delete button once selected. "
                   "Call read_window first in the same turn (ids from an earlier turn are stale). I am asked out loud before it runs, so do not announce "
                   "it or ask me yourself. If it is refused or cancelled, say so and do not try again unless I ask.",
    "parameters": {
        "type": "object",
        "properties": {
            "element_id": {"type": "integer", "description": "The id of the element, from the latest read_window result."},
            "button": {"type": "string", "enum": ["left", "right"], "description": "Use 'left' normally, or 'right' to open a context menu."},
        },
        "required": ["element_id", "button"],
        "additionalProperties": False,
    },
    "strict": True,
}


def describe(element_id: int, button: str = "left") -> str:
    """The short verb phrase for the spoken question, e.g. click 'Send' in Notepad."""
    verb = "right-click" if str(button).lower() == "right" else "click"
    eyes = read_window.get_eyes()
    label = eyes.label(element_id)
    if label is None:
        return f"{verb} element {element_id}, which I never scanned"
    name = label[1].replace("'", "").replace('"', "")[:40]
    title = eyes.title.replace("'", "").replace('"', "")[:30]
    return f"{verb} '{name}' in {title}" if title else f"{verb} '{name}'"


def run(element_id: int, button: str = "left") -> str:
    if not read_window.listening():
        return "Refused: I am paused, so I did not click anything. Nothing was done."
    eyes = read_window.get_eyes()
    if fly is not None:                       # the ghost cursor: fly to the element's LIVE position and press on the landing
        try:
            _el, rect = eyes.resolve(element_id)          # the same live checks as the click; raises in plain words
        except Exception as exc:
            return f"Refused: {exc}"
        cx, cy = (rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2
        if not fly(cx, cy) or not read_window.listening():
            return "Cancelled: I was interrupted before the click. Nothing was done."
    sound("click")                            # the click sound lands with the cursor (or right away without one)
    res = eyes.click(element_id, button=button)   # re-reads the element once more: a window that changed during the flight is refused
    if button == "left" and read_window.auto_refresh and not res.startswith(("Refused", "Failed", "Cancelled")):
        return read_window.append_snapshot(res, wait_s=0.35)
    return res
