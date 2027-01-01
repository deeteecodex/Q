"""draft_tool: Phase 4 safe self-modification tool for Q.

Lets Q draft a standalone custom tool (or review-only `.patch` file) with strict safety:
  1. `ast.parse` + secret/env isolation audit (zero `.env`, zero `os.environ`, zero unsafe imports).
  2. Isolated subprocess test run with scrubbed environment (zero API keys).
  3. Explicit spoken confirmation via `ConfirmGate` summarizing the verified tool.
  4. Atomic install to `tools/custom/<name>.py` + live `importlib` hot-reload with rollback.

`PERMISSION = "safe"` in the registry only so steps 1-2 run BEFORE bothering the user with a
confirmation prompt; step 3 ALWAYS enforces `confirm_fn` in code (hard-refuses if missing!).
"""

from __future__ import annotations

import self_mod

PERMISSION = "safe"
ABILITY = "draft, verify, confirm, and hot-reload custom tools (no .env access) or save .patch drafts"
SILENT = False
TERMINAL = False

# Wired in main.py to gate.request (ConfirmGate). Without it, installation is hard-refused.
confirm_fn = None

SCHEMA = {
    "type": "function",
    "name": "draft_tool",
    "description": "Draft/verify/hot-reload a standalone custom tool (no core/.env edits; asks confirmation). action=patch saves a .patch draft.",
    "parameters": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "description": "draft|patch|remove|list"},
            "name": {"type": "string", "description": "Tool name (3-32 lowercase/digits/_) or ''."},
            "code": {"type": "string", "description": "Python module (SCHEMA,PERMISSION,ABILITY,run) or patch."},
            "test_code": {"type": "string", "description": "Asserts using `mod`, or ''."},
        },
        "required": ["action", "name", "code", "test_code"],
        "additionalProperties": False,
    },
    "strict": True,
}


def run(action: str = "draft", name: str = "", code: str = "", test_code: str = "") -> str:
    import tools

    act = (action or "draft").strip().lower()
    if act == "list":
        custom = sorted(tools.custom_tool_names())
        if not custom:
            return "No custom tools installed in tools/custom/ yet."
        return "Installed custom tools: " + ", ".join(custom) + "."

    if act == "remove":
        if confirm_fn is None:
            return "Refused: removing a custom tool requires spoken confirmation and none is available."
        clean_name = (name or "").strip().lower()
        verdict = confirm_fn("draft_tool", {"action": "remove", "name": clean_name}, f"remove custom tool '{clean_name}'")
        if not verdict.approved:
            return f"Cancelled: {verdict.reason}. Nothing was removed."
        return self_mod.remove_custom_tool(clean_name, tools.reload_custom_tools)

    if act == "patch":
        if not (code or "").strip():
            return "Refused: patch content is empty."
        out = self_mod.save_patch_draft(name or "proposed", code)
        return f"Saved review-only patch to '{out}'. Core files were not modified."

    if act != "draft":
        return f"Refused: unknown action '{action}'. Use draft, patch, remove, or list."

    builtins = set(tools.builtin_tool_names())
    ver = self_mod.verify_draft(name, code, test_code=test_code, existing_builtins=builtins)
    if not ver.ok:
        detail = ver.summary
        if ver.stderr:
            detail += f"\n{ver.stderr.strip()[-400:]}"
        return f"Failed ({ver.stage}): {detail}"

    if confirm_fn is None:
        return (
            f"Refused: '{name}' passed checks ({ver.summary}), but installing a custom tool "
            "requires spoken confirmation and none is available. Draft saved in data/drafts/."
        )

    clean_name = name.strip().lower()
    summary = self_mod.summarize_for_confirm(clean_name, ver)
    verdict = confirm_fn("draft_tool", {"name": clean_name, "permission": ver.permission}, summary)
    if not verdict.approved:
        return (
            f"Cancelled: {verdict.reason}. '{clean_name}' was NOT installed "
            "(verified draft remains inert in data/drafts/)."
        )

    assert ver.draft_path is not None
    ok, msg = self_mod.install_and_reload(clean_name, ver.draft_path, tools.reload_custom_tools)
    return msg if ok else f"Failed: {msg}"
