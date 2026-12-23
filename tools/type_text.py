"""type_text: Q types (pastes) text into ONE input field, search box or editor in the focused window,
by its id from read_window.

Accepts Edit, ComboBox (YouTube's search bar is a ComboBox named 'Search'), Document (Notepad, editors),
and any focusable text control. Uses the ghost cursor (click_element.fly) so the cursor visibly glides to
the box before focusing and pasting. Preserves plain-text clipboard via _input.paste_text (refuses non-text
clipboard, falls back to eyes.set_value), and excludes the pasted text from Win+V history.

PERMISSION = "risky": asks once before typing (silent island chip + green/red blobs). In Eyes & Hands mode,
non-destructive typing into ordinary boxes can auto-run, while sensitive fields (password, card, OTP, PIN)
or hitting Enter on non-search fields (chat, email, forms) always force confirmation back ON.
"""

import re
import time

from . import _input, click_element, read_window

PERMISSION = "risky"
ABILITY = "type text into a box, search bar or editor in the focused window, only after I say yes"
SILENT = True
TERMINAL = False                         # keep the loop open so Q can verify & chain multi-step actions

MAX_TEXT = 500
SENSITIVE_FIELD_RE = re.compile(
    r"\b(password|passcode|pin|otp|verification\s+code|cvv|card\s+number|credit\s+card|ssn|secret|token|api\s*key)\b",
    re.IGNORECASE,
)
SAFE_ENTER_RE = re.compile(
    r"\b(search|address|url|find|filter|lookup|omnibox)\b",
    re.IGNORECASE,
)

SCHEMA = {
    "type": "function",
    "name": "type_text",
    "description": "Type text into ONE input box, search bar, ComboBox or editor in the focused window, by its id from "
                   "read_window (call read_window first in the same turn). Works for Edit, ComboBox (like YouTube's "
                   "'Search'), and Document controls. Set press_enter=true to submit a search or form after typing, or "
                   "false to just type the text. For searching YouTube/Google/Wikipedia in a new tab of Brave, prefer "
                   "new_tab_search instead. I am asked before it runs, so do not announce it.",
    "parameters": {
        "type": "object",
        "properties": {
            "element_id": {"type": "integer", "description": "The id of the text box/field from the latest read_window result."},
            "text": {"type": "string", "description": "The exact text to type into the box."},
            "press_enter": {"type": "boolean", "description": "True to press Enter after typing (e.g. submit search), false to just type."},
        },
        "required": ["element_id", "text", "press_enter"],
        "additionalProperties": False,
    },
    "strict": True,
}


def is_risky_target(element_id, press_enter: bool = False, user_text: str = "") -> bool:
    """True when Eyes & Hands mode must still ask for confirmation before typing."""
    if click_element.is_dangerous_text(user_text):
        return True
    try:
        eid = int(element_id)
    except (TypeError, ValueError):
        return True
    eyes = read_window.get_eyes()
    label = eyes.label(eid)
    if label is None:
        return True
    name = label[1] or ""
    if SENSITIVE_FIELD_RE.search(name) or click_element.DANGEROUS_RE.search(name):
        return True
    if press_enter and not SAFE_ENTER_RE.search(name):
        return True
    return False


def describe(element_id: int, text: str = "", press_enter: bool = False) -> str:
    eyes = read_window.get_eyes()
    label = eyes.label(element_id)
    preview = " ".join(str(text).split())
    preview = preview if len(preview) <= 32 else preview[:29] + "..."
    enter_note = " and press Enter" if press_enter else ""
    if label is None:
        return f"type '{preview}'{enter_note} into element {element_id}"
    name = label[1].replace("'", "").replace('"', "")[:32]
    title = eyes.title.replace("'", "").replace('"', "")[:24]
    where = f"'{name}' in {title}" if title else f"'{name}'"
    return f"type '{preview}'{enter_note} into {where}"


def run(element_id: int, text: str, press_enter: bool = False) -> str:
    if not read_window.listening():
        return "Refused: I am paused, so I did not type anything. Nothing was done."
    payload = str(text)
    if not payload:
        return "Refused: there was nothing to type. Nothing was done."
    if len(payload) > MAX_TEXT:
        return f"Refused: text is too long ({len(payload)} chars; limit is {MAX_TEXT}). Nothing was done."

    eyes = read_window.get_eyes()
    try:
        _el, rect = eyes.resolve(element_id)
    except Exception as exc:
        return f"Refused: {exc}"

    if click_element.fly is not None:
        cx, cy = (rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2
        if not click_element.fly(cx, cy) or not read_window.listening():
            return "Cancelled: I was interrupted before typing. Nothing was done."
    click_element.sound("click")

    focus_res = eyes.focus(element_id)
    if focus_res.startswith(("Refused", "Failed")):
        return focus_res
    time.sleep(0.08)
    if not read_window.listening():
        return "Cancelled: I was interrupted before typing. Nothing was done."

    if not _input.paste_text(payload) and not eyes.set_value(element_id, payload):
        return "Failed: I could not type into that box (clipboard may hold non-text)."

    if press_enter:
        time.sleep(0.12)
        _input.press_enter()

    label = eyes.label(element_id)
    name = label[1] if label else f"element {element_id}"
    preview = " ".join(payload.split())
    preview = preview if len(preview) <= 40 else preview[:37] + "..."
    return f"Typed '{preview}' into '{name}' and pressed Enter." if press_enter else f"Typed '{preview}' into '{name}'."
