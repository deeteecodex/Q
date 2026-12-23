"""eyes.py - Q's eyes for desktop windows (UIA tree via pywinauto). No LLM in here.

Flow: look() scans the FOCUSED window and remembers each element by id.
The LLM only ever sees id / type / name (to_json), never pixels.
click(id) re-reads the live element first (resolve), so a window that moved
since the scan can't cause a mis-click; if anything changed, it refuses in words.

NOT in here (the tools must do it): check `island.listening` before look() / click(),
and send click() through the spoken confirmation gate.
Needs: uv pip install --no-cache pywinauto
"""
import ctypes
import json
import re
import time
import warnings

warnings.simplefilter("ignore")

try:  # real screen pixels; harmless if Qt already set it
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    pass

from pywinauto import Desktop, mouse  # noqa: E402
from pywinauto.controls.uiawrapper import UIAWrapper  # noqa: E402

INTERACTIVE = {
    "Button", "Edit", "Document", "MenuItem", "TabItem", "Hyperlink", "CheckBox", "RadioButton",
    "ComboBox", "ListItem", "TreeItem", "SplitButton", "Slider", "Spinner",
}
NAME_OPTIONAL = {"Edit", "ComboBox", "Document"}
MAX_ELEMENTS = 250  # cap what the LLM gets (about 6k tokens)

user32 = ctypes.windll.user32
user32.GetForegroundWindow.restype = ctypes.c_void_p
user32.IsWindow.argtypes = [ctypes.c_void_p]
user32.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]


class EyesError(Exception):
    """A plain-words reason Q can say out loud."""


class Eyes:
    def __init__(self):
        self._hwnd = None
        self._title = ""
        self._win_info = None
        self._items = {}  # id -> (element_info, type, name)

    # ---- looking ----
    def look(self, depth: int = 0) -> list:
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            raise EyesError("I can't see a focused window.")
        buf = ctypes.create_unicode_buffer(256)
        user32.GetWindowTextW(hwnd, buf, 256)
        win = Desktop(backend="uia").window(handle=hwnd).wrapper_object()
        info = win.element_info
        try:
            elements = info.descendants(depth=depth) if depth else info.descendants()
        except TypeError:
            elements = info.descendants()
        items, out = {}, []
        for el in elements:
            if len(out) >= MAX_ELEMENTS:
                break
            try:
                ctype = el.control_type
                if ctype not in INTERACTIVE or not el.visible:
                    continue
                name = (el.name or "").strip()
                if not name and ctype not in NAME_OPTIONAL:
                    continue
                if ctype == "Document":
                    # Skip read-only web page roots (Chromium/Brave); keep editable desktop docs (e.g. Win11 Notepad).
                    if el.class_name == "Chrome_RenderWidgetHostHWND":
                        continue
                    try:
                        if UIAWrapper(el).iface_value.CurrentIsReadOnly:
                            continue
                    except Exception:
                        pass
                    if not name:
                        name = "Text editor"
                r = el.rectangle
                if r.right - r.left <= 0 or r.bottom - r.top <= 0:
                    continue
                i = len(out) + 1
                items[i] = (el, ctype, name)
                out.append({"id": i, "type": ctype, "name": name[:80]})
            except Exception:
                continue
        self._hwnd, self._title, self._win_info, self._items = hwnd, buf.value, info, items
        return out

    def to_json(self, elements: list) -> str:
        """What the LLM gets: window title plus id / type / name. No coordinates."""
        return json.dumps({"window": self._title, "elements": elements},
                          separators=(",", ":"), ensure_ascii=False)

    # ---- safety re-check ----
    def resolve(self, element_id: int):
        """Re-reads the live element. Returns (element_info, (l, t, r, b)) or raises EyesError."""
        if not self._items or self._hwnd is None:
            raise EyesError("I haven't looked at the screen yet.")
        if element_id not in self._items:
            raise EyesError("I don't have an element with that number.")
        if not user32.IsWindow(self._hwnd):
            raise EyesError("That window is gone.")
        if user32.GetForegroundWindow() != self._hwnd:
            raise EyesError("The focused window changed since I looked.")
        el, ctype, name = self._items[element_id]
        try:
            if (el.name or "").strip() != name:
                raise EyesError(f"'{name}' changed, so I won't click it.")
            if not el.visible:
                raise EyesError(f"'{name}' isn't visible any more.")
            if not el.enabled:
                raise EyesError(f"'{name}' is disabled.")
            r = el.rectangle
            wr = self._win_info.rectangle
        except EyesError:
            raise
        except Exception:
            raise EyesError(f"'{name}' is gone.")
        cx, cy = (r.left + r.right) // 2, (r.top + r.bottom) // 2
        if r.right <= r.left or r.bottom <= r.top:
            raise EyesError(f"'{name}' has no size on screen.")
        if not (wr.left <= cx <= wr.right and wr.top <= cy <= wr.bottom):
            raise EyesError(f"'{name}' is outside its window.")
        return el, (r.left, r.top, r.right, r.bottom)

    # ---- describing (for the spoken question; never touches the live window) ----
    @property
    def title(self) -> str:
        return self._title

    def label(self, element_id: int):
        """(type, name) of a scanned element, or None if there is no such id."""
        item = self._items.get(element_id)
        return (item[1], item[2]) if item else None

    def is_password(self, element_id: int) -> bool:
        """True if the scanned element reports UIA IsPassword=True."""
        item = self._items.get(element_id)
        if not item:
            return False
        raw = getattr(item[0], "element", None)
        if raw is None:
            return False
        try:
            return bool(raw.CurrentIsPassword)
        except Exception:
            return False

    def element_hint(self, element_id: int) -> str:
        """Extra UIA accessibility metadata (AriaRole, HelpText, AutomationId) for unnamed controls."""
        item = self._items.get(element_id)
        if not item:
            return ""
        raw = getattr(item[0], "element", None)
        if raw is None:
            return ""
        parts = []
        for attr in ("CurrentAriaRole", "CurrentHelpText", "CurrentAutomationId"):
            try:
                val = str(getattr(raw, attr, "") or "").strip()
                if val:
                    parts.append(val)
            except Exception:
                continue
        return " ".join(parts)

    def neighbor_labels(self, element_id: int, deltas=(-1, 1, 2)) -> list[tuple[str, str]]:
        """(type, name) of nearby scanned elements around element_id in scan order."""
        out = []
        for d in deltas:
            item = self._items.get(element_id + d)
            if item:
                out.append((item[1], item[2]))
        return out

    # ---- keyboard focus and text (no mouse) ----
    def focus(self, element_id: int) -> str:
        """Put the keyboard focus on the element through accessibility (SetFocus: the real mouse does not move)."""
        try:
            el, _rect = self.resolve(element_id)
        except EyesError as e:
            return f"Refused: {e}"
        name = self._items[element_id][2]
        try:
            UIAWrapper(el).set_focus()
            return f"Focused '{name}'."
        except Exception as e:
            return f"Failed: could not focus '{name}' ({e})."

    def set_value(self, element_id: int, text: str) -> bool:
        """Set a text box's value through accessibility (no clipboard, no keys). True = done."""
        try:
            el, _rect = self.resolve(element_id)
            UIAWrapper(el).iface_value.SetValue(text)
            return True
        except Exception:
            return False

    # ---- acting ----
    def click(self, element_id: int, button: str = "left") -> str:
        """Left click: invoke() first (no coordinates at all); else click at the LIVE centre.
        Right click: always clicks at the LIVE centre to open the context menu."""
        try:
            el, rect = self.resolve(element_id)
        except EyesError as e:
            return f"Refused: {e}"
        name = self._items[element_id][2]
        btn = "right" if str(button).lower() == "right" else "left"
        if btn == "left":
            try:
                UIAWrapper(el).invoke()
                return f"Pressed '{name}'."
            except Exception:
                pass  # this element has no invoke pattern: fall back to a real click
        cx, cy = (rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2
        try:
            mouse.click(button=btn, coords=(cx, cy))
            return f"Right-clicked '{name}'." if btn == "right" else f"Clicked '{name}'."
        except Exception as e:
            return f"Failed: could not {btn}-click '{name}' ({e})."

    # ---- live right-click context menu lookup (no hardcoded JSON) ----
    def find_menu_item(self, action: str) -> tuple[tuple | None, list[str]]:
        """Scan open popup / context menus (Win11 XAML PopupHost, #32768, Brave/Explorer Menu)
        and match `action`. Returns ((el, rect, name) or None, list_of_seen_names)."""
        popup_classes = {
            "#32768", "XamlExplorerHostIslandWindow", "XamlExplorerHostIslandWindow_WASDK",
            "Microsoft.UI.Content.PopupWindowSiteBridge", "MenuDropDown",
        }
        item_types = {"MenuItem", "Button", "SplitButton", "ListItem"}
        raw_items = []
        seen = set()

        def _collect(root_info) -> None:
            try:
                desc = root_info.descendants()
            except Exception:
                return
            for el in desc:
                if len(raw_items) >= 80:
                    return
                try:
                    if el.control_type not in item_types or not el.visible:
                        continue
                    name = (el.name or "").strip()
                    if not name:
                        continue
                    r = el.rectangle
                    if r.right <= r.left or r.bottom <= r.top:
                        continue
                    cx, cy = (r.left + r.right) // 2, (r.top + r.bottom) // 2
                    key = (name.lower(), cx, cy)
                    if key in seen:
                        continue
                    seen.add(key)
                    raw_items.append((el, (r.left, r.top, r.right, r.bottom), name))
                except Exception:
                    continue

        desk = Desktop(backend="uia")
        # 1. Menu nodes inside the foreground window (File Explorer, Brave, Electron/Antigravity)
        fg_hwnd = user32.GetForegroundWindow()
        if fg_hwnd:
            try:
                fg = desk.window(handle=fg_hwnd).wrapper_object().element_info
                for el in fg.descendants():
                    try:
                        if el.visible and el.control_type == "Menu":
                            _collect(el)
                    except Exception:
                        continue
            except Exception:
                pass
        # 2. Top-level popup windows (Desktop Win11 PopupHost, classic #32768 menus)
        try:
            for w in desk.windows(visible_only=True):
                try:
                    info = w.element_info
                    cls = info.class_name or ""
                    ctype = info.control_type or ""
                    name = (info.name or "").strip().lower()
                    if cls in popup_classes or ctype == "Menu" or "popup" in name or "context" in name:
                        _collect(info)
                except Exception:
                    continue
        except Exception:
            pass

        names = [item[2] for item in raw_items]
        match = _match_menu_item(raw_items, action)
        return match, names

    def click_live(self, el, rect, name: str) -> str:
        """Click an already-located live menu item (invoke first, else live centre click)."""
        try:
            UIAWrapper(el).invoke()
            return f"Pressed '{name}'."
        except Exception:
            pass
        cx, cy = (rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2
        try:
            mouse.click(button="left", coords=(cx, cy))
            return f"Clicked '{name}'."
        except Exception as e:
            return f"Failed: could not click '{name}' ({e})."


_SHORTCUT_TAIL_RE = re.compile(r"\s+(ctrl|alt|shift)\+.+$", re.IGNORECASE)
_ACTION_ALIASES = {
    "del": "delete", "remove": "delete", "trash": "delete", "recycle": "delete",
    "refresh": "reload", "save": "save as", "devtools": "inspect", "dev tools": "inspect",
    "source": "view page source", "info": "properties", "details": "properties",
    "copy path": "copy as path", "duplicate": "copy",
}


def _clean_menu_label(label: str) -> str:
    s = _SHORTCUT_TAIL_RE.sub("", label.strip()).replace("…", "").replace("...", "")
    return " ".join(s.lower().split())


def _match_menu_item(items: list, action: str):
    """Best match for `action`: exact cleaned label > prefix > word/substring.
    Ensures 'copy' picks 'Copy' instead of 'Copy as path'."""
    want = " ".join(str(action).lower().split()).replace("…", "").replace("...", "")
    want = _ACTION_ALIASES.get(want, want)
    if not want:
        return None
    for item in items:                                  # 1. exact cleaned label
        if _clean_menu_label(item[2]) == want:
            return item
    for item in items:                                  # 2. cleaned label starts with word
        lbl = _clean_menu_label(item[2])
        if lbl.startswith(want + " ") or lbl == want:
            return item
    for item in items:                                  # 3. prefix match
        if _clean_menu_label(item[2]).startswith(want):
            return item
    for item in items:                                  # 4. substring match
        if want in _clean_menu_label(item[2]):
            return item
    return None


if __name__ == "__main__":
    e = Eyes()
    print("Focus a window. Scanning in 4 s...")
    time.sleep(4)
    els = e.look()
    print(f"{len(els)} elements, {len(e.to_json(els))} chars")
