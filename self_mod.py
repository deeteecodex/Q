"""self_mod.py - Phase 4 safe self-modification pipeline for Q.

Pipeline (strict order, every safety rule enforced in Python code):
  1. Validate tool name (strict identifier, cannot collide with core tools or stdlib).
  2. Write draft strictly to `data/drafts/<name>.draft.py` (never touches core files or `.env`).
  3. Static AST syntax check (`ast.parse`) + secret/safety audit (zero `.env`, zero `os.environ`,
     zero `eval`/`exec`/`subprocess`/`ctypes`/`winreg`/`dotenv` access) + tool contract check.
  4. Isolated child subprocess verification with scrubbed environment (zero API keys,
     bounded timeout, verifies module imports cleanly + `SCHEMA` JSON + optional `test_code`).
  5. Caller obtains explicit spoken confirmation via `ConfirmGate` with the plain summary.
  6. Atomic promote to `tools/custom/<name>.py` (keeping `.bak` if updating) and hot-reload
     via `importlib` with automatic rollback if runtime import fails.

Also supports writing standalone review-only `.patch` files under `data/drafts/` without
ever modifying Q's core source files directly.
"""

from __future__ import annotations

import ast
import keyword
import os
import re
import shutil
import subprocess
import sys
import textwrap
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
DRAFTS_DIR = PROJECT_ROOT / "data" / "drafts"
CUSTOM_TOOLS_DIR = PROJECT_ROOT / "tools" / "custom"

_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{2,31}$")
_MAX_CODE_CHARS = 24_000
_MAX_TEST_CHARS = 8_000
_SUBPROCESS_TIMEOUT_S = 8.0

_FORBIDDEN_IMPORTS = frozenset({
    "subprocess", "shutil", "ctypes", "winreg", "pickle", "marshal",
    "dotenv", "env_vault", "keyring", "socket", "multiprocessing",
    "importlib", "runpy", "pty", "resource", "signal", "gc",
})
_FORBIDDEN_CALLS = frozenset({
    "eval", "exec", "compile", "__import__", "input", "breakpoint", "globals", "locals",
})
_FORBIDDEN_ATTRS = frozenset({
    "environ", "environb", "getenv", "putenv", "unsetenv", "system", "popen",
    "execv", "execl", "spawnl", "spawnv", "unlink", "rmdir", "rmtree",
})
_FORBIDDEN_STR_PATTERNS = (
    re.compile(r"(?:^|[\\/])\.env(?:\b|\.)", re.IGNORECASE),
    re.compile(r"google_token|google_credentials|client_secret|service_account", re.IGNORECASE),
    re.compile(r"env_vault|load_dotenv", re.IGNORECASE),
    re.compile(r"(?:^|[\\/])\.(?:ssh|aws|gnupg|azure)(?:[\\/]|$)", re.IGNORECASE),
    re.compile(r"id_(?:rsa|dsa|ecdsa|ed25519)", re.IGNORECASE),
    re.compile(r"\b(?:OPENAI_API_KEY|ELEVENLABS_API_KEY|SPOTIFY_CLIENT_SECRET)\b"),
)
_ALLOWED_PERMISSIONS = frozenset({"read", "safe", "risky"})
_SAFE_ENV_KEYS = ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATHEXT", "COMSPEC", "PYTHONIOENCODING")

_RUNNER_SCRIPT = textwrap.dedent("""
    import importlib.util, json, sys, traceback

    draft_path = sys.argv[1]
    expected_name = sys.argv[2]
    test_path = sys.argv[3] if len(sys.argv) > 3 else ""

    try:
        spec = importlib.util.spec_from_file_location(f"q_draft_{expected_name}", draft_path)
        if spec is None or spec.loader is None:
            raise RuntimeError("Could not build import spec for draft.")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        for attr in ("SCHEMA", "PERMISSION", "ABILITY", "run"):
            if not hasattr(mod, attr):
                raise ValueError(f"Draft is missing required attribute: {attr}")
        schema = getattr(mod, "SCHEMA")
        perm = getattr(mod, "PERMISSION")
        ability = getattr(mod, "ABILITY")
        if not isinstance(schema, dict) or schema.get("type") != "function":
            raise ValueError("SCHEMA must be a dict with type='function'.")
        if schema.get("name") != expected_name:
            raise ValueError(f"SCHEMA['name'] ({schema.get('name')!r}) must match tool name {expected_name!r}.")
        params = schema.get("parameters")
        if not isinstance(params, dict) or params.get("type") != "object":
            raise ValueError("SCHEMA['parameters'] must be a JSON object schema.")
        if params.get("additionalProperties") is not False:
            raise ValueError("SCHEMA['parameters']['additionalProperties'] must be False.")
        if perm not in ("read", "safe", "risky"):
            raise ValueError(f"Invalid PERMISSION: {perm!r}")
        if perm == "risky" and not callable(getattr(mod, "describe", None)):
            raise ValueError("Risky tools must define callable describe(**args) -> str.")
        if not isinstance(ability, str) or not ability.strip():
            raise ValueError("ABILITY must be a non-empty string.")
        if not callable(getattr(mod, "run")):
            raise ValueError("run must be callable.")
        json.dumps(schema)

        tests_ran = 0
        if test_path:
            with open(test_path, "r", encoding="utf-8") as tf:
                test_src = tf.read()
            if test_src.strip():
                ns = {"mod": mod, "__name__": "__draft_test__"}
                exec(compile(test_src, test_path, "exec"), ns)
                tests_ran = 1

        print(json.dumps({
            "ok": True,
            "permission": perm,
            "ability": ability.strip(),
            "tests_ran": tests_ran,
        }))
    except Exception as exc:
        print(json.dumps({
            "ok": False,
            "error": f"{type(exc).__name__}: {exc}",
            "traceback": traceback.format_exc(limit=6),
        }))
        sys.exit(2)
""").strip()


@dataclass
class AuditResult:
    ok: bool
    issues: list[str]
    permission: str = ""
    ability: str = ""
    line_count: int = 0


@dataclass
class VerifyResult:
    ok: bool
    stage: str              # "name" | "audit" | "subprocess" | "passed"
    summary: str
    permission: str = ""
    ability: str = ""
    line_count: int = 0
    draft_path: Path | None = None
    stderr: str = ""


def validate_tool_name(name: str, existing_builtins: set[str] | None = None) -> str | None:
    """Validate a custom tool name. Returns error message or None."""
    n = (name or "").strip().lower()
    if not _NAME_RE.match(n):
        return f"Invalid tool name '{name}': use 3-32 lowercase letters, digits, or underscores starting with a letter."
    if keyword.iskeyword(n):
        return f"Invalid tool name '{n}': Python reserved keyword."
    if existing_builtins and n in existing_builtins:
        return f"Refused: '{n}' collides with a built-in core tool and cannot be overwritten."
    if n in sys.stdlib_module_names:
        return f"Refused: '{n}' collides with a Python stdlib module name."
    return None


def _const_str(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def audit_code(code: str, expected_name: str = "") -> AuditResult:
    """Parse with `ast.parse` and run strict secret-isolation, safety, and tool-contract checks."""
    issues: list[str] = []
    if not code or not code.strip():
        return AuditResult(ok=False, issues=["Code is empty."])
    if len(code) > _MAX_CODE_CHARS:
        return AuditResult(ok=False, issues=[f"Code exceeds max size ({len(code)} > {_MAX_CODE_CHARS} chars)."])

    line_count = len(code.splitlines())
    try:
        tree = ast.parse(code, filename=f"{expected_name or 'draft'}.py")
    except SyntaxError as exc:
        return AuditResult(ok=False, issues=[f"SyntaxError at line {exc.lineno}: {exc.msg}"], line_count=line_count)

    top_assigns: dict[str, ast.AST] = {}
    top_defs: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name):
                    top_assigns[tgt.id] = node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
            top_assigns[node.target.id] = node.value
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            top_defs.add(node.name)

    for node in ast.walk(tree):
        # 1. Forbidden imports
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".", 1)[0]
                if root in _FORBIDDEN_IMPORTS:
                    issues.append(f"Line {node.lineno}: forbidden import '{alias.name}'.")
        elif isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".", 1)[0]
            if root in _FORBIDDEN_IMPORTS:
                issues.append(f"Line {node.lineno}: forbidden import from '{node.module}'.")
            for alias in node.names:
                if alias.name in _FORBIDDEN_ATTRS or alias.name in _FORBIDDEN_CALLS:
                    issues.append(f"Line {node.lineno}: forbidden imported symbol '{alias.name}'.")

        # 2. Forbidden calls
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in _FORBIDDEN_CALLS:
                issues.append(f"Line {node.lineno}: forbidden call '{node.func.id}()'.")
            elif isinstance(node.func, ast.Attribute) and node.func.attr in _FORBIDDEN_ATTRS:
                issues.append(f"Line {node.lineno}: forbidden method/attribute call '.{node.func.attr}()'.")

        # 3. Forbidden attribute reads (e.g. os.environ)
        elif isinstance(node, ast.Attribute) and node.attr in _FORBIDDEN_ATTRS:
            issues.append(f"Line {node.lineno}: forbidden attribute access '.{node.attr}' (secret/system isolation).")

        # 4. Forbidden string literals (.env, credentials, keys, .ssh, etc.)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            val = node.value
            for pat in _FORBIDDEN_STR_PATTERNS:
                if pat.search(val):
                    issues.append(f"Line {node.lineno}: forbidden secret/env reference {val[:60]!r}.")
                    break

    # Contract check (when checking a standalone tool draft with expected_name)
    perm = ""
    ability = ""
    if expected_name:
        for req in ("SCHEMA", "PERMISSION", "ABILITY"):
            if req not in top_assigns:
                issues.append(f"Missing top-level {req}.")
        if "run" not in top_defs:
            issues.append("Missing top-level def run(...).")
        perm_val = _const_str(top_assigns.get("PERMISSION"))
        if perm_val is None or perm_val not in _ALLOWED_PERMISSIONS:
            issues.append("PERMISSION must be a string literal: 'read', 'safe', or 'risky'.")
        else:
            perm = perm_val
            if perm == "risky" and "describe" not in top_defs:
                issues.append("Risky tools must define top-level def describe(...).")
        ab_val = _const_str(top_assigns.get("ABILITY"))
        if ab_val is None or not ab_val.strip():
            issues.append("ABILITY must be a non-empty string literal.")
        else:
            ability = ab_val.strip()

    return AuditResult(ok=(not issues), issues=issues, permission=perm, ability=ability, line_count=line_count)


def _scrubbed_env() -> dict[str, str]:
    """Minimal child environment with ZERO API keys or .env secrets."""
    env = {k: v for k, v in os.environ.items() if k in _SAFE_ENV_KEYS}
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def save_patch_draft(name: str, patch_text: str) -> Path:
    """Save a standalone review-only `.patch` file under `data/drafts/` (never applies automatically)."""
    clean_name = re.sub(r"[^a-zA-Z0-9_\-]", "_", (name or "patch").strip())[:48] or "patch"
    DRAFTS_DIR.mkdir(parents=True, exist_ok=True)
    out = DRAFTS_DIR / f"{clean_name}.patch"
    out.write_text(patch_text, encoding="utf-8")
    return out


def verify_draft(
    name: str,
    code: str,
    test_code: str = "",
    existing_builtins: set[str] | None = None,
) -> VerifyResult:
    """Stage draft in `data/drafts/`, run `ast.parse` + secret audit + isolated subprocess tests."""
    clean_name = (name or "").strip().lower()
    name_err = validate_tool_name(clean_name, existing_builtins=existing_builtins)
    if name_err is not None:
        return VerifyResult(ok=False, stage="name", summary=name_err)

    audit = audit_code(code, expected_name=clean_name)
    if not audit.ok:
        detail = "; ".join(audit.issues[:4])
        return VerifyResult(ok=False, stage="audit", summary=f"Audit failed: {detail}", line_count=audit.line_count)

    if test_code and len(test_code) > _MAX_TEST_CHARS:
        return VerifyResult(ok=False, stage="audit", summary=f"test_code too long ({len(test_code)} > {_MAX_TEST_CHARS} chars).")
    if test_code.strip():
        try:
            ast.parse(test_code, filename=f"{clean_name}_test.py")
        except SyntaxError as exc:
            return VerifyResult(ok=False, stage="audit", summary=f"Test SyntaxError at line {exc.lineno}: {exc.msg}")
        for pat in _FORBIDDEN_STR_PATTERNS:
            if pat.search(test_code):
                return VerifyResult(ok=False, stage="audit", summary="Test code contains forbidden secret/.env reference.")

    DRAFTS_DIR.mkdir(parents=True, exist_ok=True)
    draft_path = DRAFTS_DIR / f"{clean_name}.draft.py"
    draft_path.write_text(code, encoding="utf-8")
    test_path = DRAFTS_DIR / f"{clean_name}.test.py"
    if test_code.strip():
        test_path.write_text(test_code, encoding="utf-8")
        test_arg = str(test_path)
    else:
        if test_path.exists():
            test_path.unlink()
        test_arg = ""

    cmd = [sys.executable, "-c", _RUNNER_SCRIPT, str(draft_path), clean_name]
    if test_arg:
        cmd.append(test_arg)

    try:
        proc = subprocess.run(
            cmd,
            cwd=str(DRAFTS_DIR),
            env=_scrubbed_env(),
            capture_output=True,
            text=True,
            timeout=_SUBPROCESS_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired:
        return VerifyResult(
            ok=False,
            stage="subprocess",
            summary=f"Subprocess verification timed out after {_SUBPROCESS_TIMEOUT_S:.0f}s.",
            draft_path=draft_path,
            line_count=audit.line_count,
        )

    out_line = (proc.stdout or "").strip().splitlines()[-1] if (proc.stdout or "").strip() else ""
    import json
    try:
        payload = json.loads(out_line)
    except Exception:
        err_snip = (proc.stderr or proc.stdout or "no output").strip()[:300]
        return VerifyResult(
            ok=False,
            stage="subprocess",
            summary=f"Subprocess failed (exit {proc.returncode}): {err_snip}",
            draft_path=draft_path,
            stderr=proc.stderr or "",
            line_count=audit.line_count,
        )

    if not payload.get("ok"):
        return VerifyResult(
            ok=False,
            stage="subprocess",
            summary=f"Subprocess test failed: {payload.get('error', 'unknown error')}",
            draft_path=draft_path,
            stderr=payload.get("traceback", ""),
            line_count=audit.line_count,
        )

    tests_note = "and subprocess tests" if payload.get("tests_ran") else "and contract checks"
    return VerifyResult(
        ok=True,
        stage="passed",
        summary=(
            f"passed ast.parse, secret audit, {tests_note} "
            f"({audit.line_count} lines, permission={payload['permission']})"
        ),
        permission=payload["permission"],
        ability=payload["ability"],
        line_count=audit.line_count,
        draft_path=draft_path,
    )


def summarize_for_confirm(name: str, res: VerifyResult) -> str:
    """Short spoken-friendly summary for ConfirmGate."""
    return (
        f"install custom {res.permission} tool '{name}' "
        f"({res.line_count} lines, verified with zero .env access): {res.ability}"
    )


def install_and_reload(name: str, draft_path: Path, reload_fn) -> tuple[bool, str]:
    """Atomically install verified draft into `tools/custom/<name>.py` and hot-reload with rollback."""
    CUSTOM_TOOLS_DIR.mkdir(parents=True, exist_ok=True)
    init_file = CUSTOM_TOOLS_DIR / "__init__.py"
    if not init_file.exists():
        init_file.write_text('"""User-approved custom tools drafted via Phase 4."""\n', encoding="utf-8")

    target = CUSTOM_TOOLS_DIR / f"{name}.py"
    backup = DRAFTS_DIR / f"{name}.bak.py"
    had_prev = target.exists()
    if had_prev:
        DRAFTS_DIR.mkdir(parents=True, exist_ok=True)
        shutil.copy2(target, backup)

    tmp = target.with_suffix(".py.tmp")
    shutil.copy2(draft_path, tmp)
    os.replace(tmp, target)

    try:
        loaded = reload_fn()
        if name not in loaded:
            raise RuntimeError(f"Hot-reload did not register '{name}'.")
        return True, f"Installed and hot-reloaded custom tool '{name}' ({len(loaded)} custom tool(s) active)."
    except Exception as exc:
        # Roll back immediately so Q stays 100% healthy.
        if had_prev and backup.exists():
            os.replace(backup, target)
        elif target.exists():
            target.unlink()
        try:
            reload_fn()
        except Exception:
            pass
        return False, f"Failed: hot-reload rolled back '{name}' ({exc})."


def remove_custom_tool(name: str, reload_fn) -> str:
    """Remove an installed custom tool and hot-reload."""
    clean_name = (name or "").strip().lower()
    target = CUSTOM_TOOLS_DIR / f"{clean_name}.py"
    if not target.exists():
        return f"Not found: no custom tool named '{clean_name}'."
    target.unlink()
    reload_fn()
    return f"Removed custom tool '{clean_name}' and reloaded."
