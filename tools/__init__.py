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

import json

from . import add_event, add_task, click_element, context_action, delete_item, demo_risky, draft_email, focus_window, list_schedule, list_windows, local_search, look_screen, new_tab_search, open_app, open_url, play_2048, play_wordle, press_key, read_window, scrape_page, scroll_window, swipe, type_text, web_search

TOOLS = [open_app, open_url, list_windows, focus_window, list_schedule, add_task, add_event, delete_item, draft_email, look_screen, read_window, click_element, context_action, type_text, press_key, swipe, scroll_window, play_2048, play_wordle, new_tab_search, scrape_page, web_search, local_search] + ([demo_risky] if demo_risky.ENABLED else [])   # the demo only exists while ENABLED

SCHEMAS = [tool.SCHEMA for tool in TOOLS if not getattr(tool, "LOCAL_ONLY", False)]
_BY_NAME = {tool.SCHEMA["name"]: tool for tool in TOOLS if tool.SCHEMA.get("type") == "function"}  # hosted tools (web_search) are run by OpenAI, not by us
RUNNABLE = ("read", "safe")            # permission levels that run without asking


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
