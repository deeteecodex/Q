"""Q's hands: the tool registry.

One file per tool in this folder. Each tool file defines:
    SCHEMA      what the model sees (name, description, arguments)
    PERMISSION  "read" or "safe" run at once. "risky" never runs by itself: the spoken confirmation gate (confirm.py)
                asks me out loud first and the tool only runs after a clear yes. A risky tool also needs
                describe(**args) -> str, a short verb phrase for the question ("delete report.docx")
    ABILITY     one short phrase for the system prompt, e.g. "open Chrome, Notepad or the Calculator"
    run(**args) -> str   does the thing and returns a plain sentence the model can report

To add a tool: write its file, import it below, add it to TOOLS. The rules (allow-lists, permissions) live
in OUR code, never in the model. run_tool() never raises: every failure comes back as a string, so the
model can tell me in words.
"""

import importlib.util
import json
import threading
from pathlib import Path

from . import add_event, add_task, click_element, context_action, delete_item, demo_risky, draft_email, draft_tool, focus_window, list_schedule, list_windows, local_search, look_screen, new_tab_search, open_app, open_url, play_game, press_key, read_file, read_window, scrape_page, scroll_window, swipe, type_text, web_search

_BUILTIN_TOOLS = [open_app, open_url, list_windows, focus_window, list_schedule, add_task, add_event, delete_item, draft_email, draft_tool, look_screen, read_window, read_file, click_element, context_action, type_text, press_key, swipe, scroll_window, play_game, new_tab_search, scrape_page, web_search, local_search] + ([demo_risky] if demo_risky.ENABLED else [])   # the demo only exists while ENABLED
_BUILTIN_NAMES = frozenset(t.SCHEMA["name"] for t in _BUILTIN_TOOLS if t.SCHEMA.get("type") == "function")
CUSTOM_TOOLS_DIR = Path(__file__).resolve().parent / "custom"

_REGISTRY_LOCK = threading.RLock()
_CUSTOM_TOOLS: list = []
_CUSTOM_NAMES: set[str] = set()

TOOLS = list(_BUILTIN_TOOLS)
SCHEMAS = [tool.SCHEMA for tool in TOOLS if not getattr(tool, "LOCAL_ONLY", False)]
_BY_NAME = {tool.SCHEMA["name"]: tool for tool in TOOLS if tool.SCHEMA.get("type") == "function"}  # hosted tools (web_search) are run by OpenAI, not by us
RUNNABLE = ("read", "safe")            # permission levels that run without asking


def builtin_tool_names() -> frozenset[str]:
    return _BUILTIN_NAMES


def custom_tool_names() -> list[str]:
    with _REGISTRY_LOCK:
        return sorted(_CUSTOM_NAMES)


def reload_custom_tools() -> list[str]:
    """Safely (re)load approved custom tools from `tools/custom/*.py` via importlib."""
    loaded_mods: list = []
    loaded_names: set[str] = set()
    if CUSTOM_TOOLS_DIR.is_dir():
        for path in sorted(CUSTOM_TOOLS_DIR.glob("*.py")):
            if path.name.startswith("_"):
                continue
            mod_name = f"tools.custom.{path.stem}"
            try:
                spec = importlib.util.spec_from_file_location(mod_name, path)
                if spec is None or spec.loader is None:
                    continue
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                schema = getattr(mod, "SCHEMA", None)
                t_name = schema.get("name") if isinstance(schema, dict) else None
                if (
                    not t_name
                    or t_name in _BUILTIN_NAMES
                    or t_name in loaded_names
                    or getattr(mod, "PERMISSION", None) not in ("read", "safe", "risky")
                    or not callable(getattr(mod, "run", None))
                ):
                    print(f"[tools] skipped invalid custom tool '{path.name}'")
                    continue
                loaded_mods.append(mod)
                loaded_names.add(t_name)
            except Exception as exc:
                print(f"[tools] failed loading custom tool '{path.name}': {exc!r}")

    with _REGISTRY_LOCK:
        global _CUSTOM_TOOLS, _CUSTOM_NAMES, TOOLS, SCHEMAS, _BY_NAME
        _CUSTOM_TOOLS = loaded_mods
        _CUSTOM_NAMES = loaded_names
        TOOLS = list(_BUILTIN_TOOLS) + list(_CUSTOM_TOOLS)
        SCHEMAS = [tool.SCHEMA for tool in TOOLS if not getattr(tool, "LOCAL_ONLY", False)]
        _BY_NAME = {tool.SCHEMA["name"]: tool for tool in TOOLS if tool.SCHEMA.get("type") == "function"}
    return sorted(loaded_names)


reload_custom_tools()


def _active_tools(include_hosted: bool = True) -> list:
    if include_hosted:
        return [t for t in TOOLS if not getattr(t, "LOCAL_ONLY", False)]
    return [t for t in TOOLS if t.SCHEMA.get("type") == "function"]


def schemas_for(include_hosted: bool = True) -> list[dict]:
    """Tool schemas matching the active backend: hosted web_search on OpenAI, local_search on non-OpenAI."""
    return [tool.SCHEMA for tool in _active_tools(include_hosted=include_hosted)]


def abilities(include_hosted: bool = True) -> str:
    """What the hands can do right now, as one phrase for the system prompt."""
    return "; ".join(tool.ABILITY for tool in _active_tools(include_hosted=include_hosted))


def is_silent(name: str) -> bool:
    """True for a tool that never speaks: no spoken question, no spoken report (the island and the sounds do it)."""
    return bool(getattr(_BY_NAME.get(name), "SILENT", False))


def is_terminal(name: str) -> bool:
    """True for a tool whose result needs no spoken report: the turn ends right after it (no second model call)."""
    return bool(getattr(_BY_NAME.get(name), "TERMINAL", False))


def run_tool(name: str, arguments_json: str, confirm=None, auto_ok=None) -> str:
    """Run one tool. `confirm(name, args, summary)` is the spoken gate (ConfirmGate.request): it blocks until I
    answer and returns an object with .approved and .reason. Without it a risky tool is refused.
    `auto_ok(name, args) -> bool` lets Eyes & Hands mode skip confirmation for safe non-destructive actions."""
    tool = _BY_NAME.get(name)
    if tool is None:
        return f"Error: there is no tool called '{name}'. Nothing was done."
    try:
        args = json.loads(arguments_json or "{}")
    except json.JSONDecodeError:
        return "Error: the tool arguments were not valid JSON. Nothing was done."
    if tool.PERMISSION not in RUNNABLE:
        if tool.PERMISSION != "risky":
            return "Refused: that action needs a spoken confirmation and there is no way to ask right now. Nothing was done."
        skip_confirm = False
        if auto_ok is not None:
            try:
                skip_confirm = bool(auto_ok(name, args))
            except Exception:
                skip_confirm = False
        if not skip_confirm:
            if confirm is None:
                return "Refused: that action needs a spoken confirmation and there is no way to ask right now. Nothing was done."
            try:
                summary = tool.describe(**args) if hasattr(tool, "describe") else f"use {name}"
            except Exception:
                summary = f"use {name}"
            try:
                verdict = confirm(name, args, summary)       # blocks until I answer (or cancel, or time runs out)
            except Exception as exc:
                return f"Error: the confirmation failed ({type(exc).__name__}: {exc}). Nothing was done."
            if not verdict.approved:
                return f"Cancelled: {verdict.reason}. Nothing was done. Do not try it again unless I ask again."
    try:
        return str(tool.run(**args))
    except Exception as exc:               # a tool must never crash the brain thread
        return f"Error: {name} failed ({type(exc).__name__}: {exc}). Nothing was done."
