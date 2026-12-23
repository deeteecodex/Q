"""context_action: Q right-clicks one item on screen and picks an action from the LIVE context menu in ONE call.

No hardcoded menu JSON: after right-clicking, eyes.find_menu_item() scans the live popup menu (Explorer, Brave,
Desktop Win11 PopupHost, classic #32768 menus) and glides the ghost cursor straight onto the matching MenuItem.

One model call, one confirmation when risky (e.g. Delete, Cut), zero voice credits.
"""

import time

from . import click_element, read_window

PERMISSION = "risky"
ABILITY = "right-click an item on screen and choose a menu action (like Delete, Copy, Rename, Inspect or Properties) in one step"
SILENT = True                            # no spoken question and no spoken report: the island asks, sounds answer
TERMINAL = False                         # keep the loop open so Q can chain further actions if asked

SCHEMA = {
    "type": "function",
    "name": "context_action",
    "description": "Right-click ONE item in the focused window (from read_window) and click an action from its live context menu "
                   "in a single step — e.g. action='Delete', 'Copy', 'Cut', 'Rename', 'Properties', 'Copy as path', 'Reload', 'Inspect'. "
                   "Use this whenever I ask to delete, copy, cut, rename, share, inspect, or check properties of a file or item on screen. "
                   "NEVER left-click a file with click_element when I asked to delete/copy/rename it. Call read_window first in the same turn.",
    "parameters": {
        "type": "object",
        "properties": {
            "element_id": {"type": "integer", "description": "The id of the item to right-click, from the latest read_window result."},
            "action": {"type": "string", "description": "The context menu item to choose, e.g. 'Delete', 'Copy', 'Rename', 'Properties', 'Inspect'."},
        },
        "required": ["element_id", "action"],
        "additionalProperties": False,
    },
    "strict": True,
}


def describe(element_id: int, action: str) -> str:
    """Short phrase for the island confirmation card, e.g. delete 'test.txt' in File Explorer."""
    act = " ".join(str(action).split())[:24].lower() or "right-click"
    eyes = read_window.get_eyes()
    label = eyes.label(element_id)
    if label is None:
        return f"{act} element {element_id}, which I never scanned"
    name = label[1].replace("'", "").replace('"', "")[:36]
    title = eyes.title.replace("'", "").replace('"', "")[:28]
    return f"{act} '{name}' in {title}" if title else f"{act} '{name}'"


def run(element_id: int, action: str) -> str:
    if not read_window.listening():
        return "Refused: I am paused, so I did nothing."
    want = " ".join(str(action).split())
    if not want:
        return "Refused: no context menu action was given. Nothing was done."
    eyes = read_window.get_eyes()
    label = eyes.label(element_id)
    target = label[1] if label else f"element {element_id}"
    try:
        _el, rect = eyes.resolve(element_id)
    except Exception as exc:
        return f"Refused: {exc}"

    cx, cy = (rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2
    if click_element.fly is not None:
        if not click_element.fly(cx, cy, None) or not read_window.listening():
            return "Cancelled: I was interrupted before the right-click. Nothing was done."
    click_element.sound("click")
    res = eyes.click(element_id, button="right")
    if res.startswith(("Refused", "Failed")):
        return res

    match = None
    seen_names = []
    for _ in range(10):                                      # poll up to ~1.5 s for the popup menu to render
        if not read_window.listening():
            return "Cancelled: I was interrupted after opening the menu. Nothing more was done."
        time.sleep(0.15)
        match, seen_names = eyes.find_menu_item(want)
        if match is not None:
            break

    if match is None:
        avail = ", ".join(seen_names[:8]) if seen_names else "no menu items detected"
        return f"Refused: opened the menu on '{target}', but could not find '{want}'. Seen: {avail}."

    menu_el, menu_rect, menu_name = match
    mcx, mcy = (menu_rect[0] + menu_rect[2]) // 2, (menu_rect[1] + menu_rect[3]) // 2
    if click_element.fly is not None:
        if not click_element.fly(mcx, mcy, (cx, cy)) or not read_window.listening():
            return "Cancelled: I was interrupted before picking the menu action. Nothing more was done."
    click_element.sound("click")
    click_res = eyes.click_live(menu_el, menu_rect, menu_name)
    if click_res.startswith(("Refused", "Failed")):
        return click_res
    return f"Right-clicked '{target}' and chose '{menu_name}'."
