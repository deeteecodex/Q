"""read_file: read-only local file & crash-log reader for Q.

Lets Q inspect local source files, logs, and Python crash tracebacks directly
without opening a window or touching `scrape_page` (which blocks `file://`).

Safety rules enforced in Python code (never trusted to the model schema):
  * Strictly read-only — never creates, modifies, or deletes files.
  * Blocks `.env` files (except `.env.example`), OAuth/credential JSONs, SSH/TLS
    private keys, password vaults, and browser profile databases.
  * Redacts common secret/token patterns (`sk-...`, `Bearer ...`, `API_KEY=...`)
    in returned content so leaked secrets never reach an LLM prompt.
  * Rejects binary files and bounds reads so multi-GB logs never stall the brain.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

PERMISSION = "read"
ABILITY = "read local files or crash logs (tail/head/range/traceback, .env blocked)"
SILENT = True
TERMINAL = False

# main.py or tests can override this if needed; read-only local inspection obeys pause.
listening = lambda: True                 # noqa: E731

PROJECT_ROOT = Path(__file__).resolve().parent.parent
LOGS_DIR = PROJECT_ROOT / "logs"

MAX_CHARS = 12_000
MAX_LINES = 400
DEFAULT_LINES = 120
TAIL_READ_BYTES = 2 * 1024 * 1024        # 2 MiB window for huge logs (fast & bounded)
SCAN_READ_BYTES = 4 * 1024 * 1024        # 4 MiB window for traceback/query scans on huge logs

_ALLOWED_ENV_TEMPLATES = frozenset({".env.example", ".env.sample", ".env.template"})
_BLOCKED_EXACT_NAMES = frozenset({
    ".netrc", "_netrc", ".git-credentials", ".npmrc", ".pypirc",
    "google_token.json", "google_credentials.json", "credentials.json",
    "secrets.json", "client_secret.json", "cookies", "login data",
    "web data", "local state", "ntuser.dat", "sam", "system", "security",
})
_BLOCKED_EXTS = frozenset({
    ".pem", ".key", ".pfx", ".p12", ".jks", ".keystore", ".kdbx", ".ppk",
    ".sqlite", ".sqlite3", ".db-wal", ".db-shm", ".exe", ".dll", ".pyd",
    ".so", ".dylib", ".bin", ".onnx", ".pt", ".pth", ".safetensors",
    ".zip", ".7z", ".rar", ".tar", ".gz", ".png", ".jpg", ".jpeg", ".gif",
    ".webp", ".wav", ".mp3", ".mp4", ".avi", ".mkv", ".pdf",
})
_BLOCKED_NAME_PATTERNS = (
    re.compile(r"^\.env(?:\..+)?$", re.IGNORECASE),
    re.compile(r"^id_(?:rsa|dsa|ecdsa|ed25519)(?:\..+)?$", re.IGNORECASE),
    re.compile(r"(?:^|[_\-.])(credentials?|client_secret|service_account|oauth_token|auth_token|api_keys?)(?:[_\-.]|$)", re.IGNORECASE),
    re.compile(r"^google_token", re.IGNORECASE),
    re.compile(r"^voice_usage\.json$", re.IGNORECASE),
)
_BLOCKED_DIR_PARTS = frozenset({
    ".ssh", ".aws", ".gnupg", ".gpg", ".azure", ".kube", ".docker",
    "user data",  # Chromium profile folders
})

_SECRET_REDACT_PATTERNS = (
    (re.compile(r"\bsk-(?:proj-|ant-|live-|test-)?[A-Za-z0-9_\-]{16,}\b"), "[REDACTED_KEY]"),
    (re.compile(r"\bsk_[A-Za-z0-9]{20,}\b"), "[REDACTED_KEY]"),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"), "[REDACTED_TOKEN]"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"), "[REDACTED_TOKEN]"),
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}\b"), "[REDACTED_KEY]"),
    (re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9\-._~+/=]{20,}"), r"\1[REDACTED_TOKEN]"),
    (
        re.compile(
            r"(?im)^(\s*(?:export\s+)?[A-Z0-9_]*(?:API_KEY|SECRET|TOKEN|PASSWORD|PASSWD|PRIVATE_KEY|CLIENT_SECRET)[A-Z0-9_]*\s*[=:]\s*)['\"]?([^\s'\"]{8,})['\"]?"
        ),
        r"\1[REDACTED]",
    ),
)

_TB_START_RE = re.compile(r"^\s*Traceback \(most recent call last\):")
_ERROR_LINE_RE = re.compile(
    r"(?:^\s*(?:[A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception|Exit|Interrupt|Failure|Warning))\s*:)"
    r"|(?:\b(?:CRITICAL|FATAL|ERROR)\b)"
    r"|(?:\brequest failed:|\bcould not load\b|\brecognize error\b|\bTraceback\b)"
)

SCHEMA = {
    "type": "function",
    "name": "read_file",
    "description": "Read a local text file/log (read-only; blocks .env/secrets). Use path='latest_log' for newest logs/q_*.log.",
    "parameters": {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "File path or 'latest_log'."},
            "mode": {"type": "string", "description": "tail|head|range|traceback"},
            "lines": {"type": "integer", "description": "Max lines (1-400)."},
            "start_line": {"type": "integer", "description": "1-based start for range."},
            "query": {"type": "string", "description": "Substring filter or ''."},
        },
        "required": ["path", "mode", "lines", "start_line", "query"],
        "additionalProperties": False,
    },
    "strict": True,
}


def _check_blocked(path: Path) -> str | None:
    """Return a refusal reason if `path` looks like a secret/credential/binary file, else None."""
    name = path.name
    low_name = name.lower()

    if low_name in _ALLOWED_ENV_TEMPLATES:
        return None
    if low_name in _BLOCKED_EXACT_NAMES:
        return f"'{name}' is blocked for secret/privacy protection."
    if path.suffix.lower() in _BLOCKED_EXTS:
        return f"'{name}' has a blocked extension ({path.suffix.lower()}); only plain-text files can be read."
    for pat in _BLOCKED_NAME_PATTERNS:
        if pat.search(name):
            return f"'{name}' is blocked for secret/credential protection."
    for part in path.parts:
        low_part = part.lower()
        if low_part in _BLOCKED_DIR_PARTS:
            return f"files inside '{part}' are blocked for privacy/security."
    return None


def _resolve_target(raw_path: str) -> tuple[Path | None, str | None]:
    p = (raw_path or "").strip().strip("\"'")
    if not p or p.lower() in ("latest_log", "latest", "last_log", "q.log"):
        if not LOGS_DIR.is_dir():
            return None, "Not found: logs/ folder does not exist yet."
        logs = sorted(LOGS_DIR.glob("q_*.log"), key=lambda f: f.stat().st_mtime, reverse=True)
        if not logs:
            return None, "Not found: no q_*.log files found in logs/."
        target = logs[0].resolve(strict=False)
    else:
        expanded = os.path.expandvars(os.path.expanduser(p))
        cand = Path(expanded)
        if not cand.is_absolute():
            cand = PROJECT_ROOT / cand
        target = cand.resolve(strict=False)

    # Check both original name and resolved target name (blocks symlink escapes into .env / .ssh)
    reason = _check_blocked(target)
    if reason is not None:
        return None, f"Refused: {reason}"
    if p:
        raw_cand = Path(os.path.expandvars(os.path.expanduser(p)))
        raw_reason = _check_blocked(raw_cand)
        if raw_reason is not None:
            return None, f"Refused: {raw_reason}"

    if not target.exists():
        return None, f"Not found: '{target}' does not exist."
    if target.is_dir():
        return None, f"Refused: '{target}' is a directory, not a file."
    return target, None


def _redact(text: str) -> str:
    out = text
    for pat, repl in _SECRET_REDACT_PATTERNS:
        out = pat.sub(repl, out)
    return out


def _is_binary(path: Path) -> bool:
    with path.open("rb") as f:
        sample = f.read(8192)
    return b"\x00" in sample


def _read_tail_lines(path: Path, max_lines: int) -> tuple[list[tuple[int, str]], bool]:
    """Return ([(line_no_or_0, line), ...], truncated_head). Uses bounded tail seek for huge files."""
    size = path.stat().st_size
    if size <= TAIL_READ_BYTES:
        raw = path.read_text(encoding="utf-8", errors="replace").splitlines()
        total = len(raw)
        start = max(0, total - max_lines)
        return [(start + i + 1, raw[start + i]) for i in range(total - start)], (start > 0)

    with path.open("rb") as f:
        f.seek(size - TAIL_READ_BYTES)
        chunk = f.read()
    text = chunk.decode("utf-8", errors="replace")
    lines = text.splitlines()
    if lines:
        lines = lines[1:]  # drop partial first line after seek
    kept = lines[-max_lines:]
    return [(0, ln) for ln in kept], True  # 0 = line number relative to truncated tail


def _read_scan_lines(path: Path) -> tuple[list[tuple[int, str]], bool]:
    """Read lines for traceback/query scans (full file if <= 4 MiB, else trailing 4 MiB window)."""
    size = path.stat().st_size
    if size <= SCAN_READ_BYTES:
        raw = path.read_text(encoding="utf-8", errors="replace").splitlines()
        return [(i + 1, ln) for i, ln in enumerate(raw)], False

    with path.open("rb") as f:
        f.seek(size - SCAN_READ_BYTES)
        chunk = f.read()
    text = chunk.decode("utf-8", errors="replace")
    lines = text.splitlines()
    if lines:
        lines = lines[1:]
    return [(0, ln) for ln in lines], True


def _extract_tracebacks(indexed_lines: list[tuple[int, str]], max_lines: int) -> list[tuple[int, str]]:
    """Extract Python traceback blocks plus standalone error/exception lines (deduped in order)."""
    n = len(indexed_lines)
    keep: set[int] = set()
    i = 0
    while i < n:
        _, ln = indexed_lines[i]
        if _TB_START_RE.match(ln):
            start = max(0, i - 1)
            j = i + 1
            # A Python traceback body consists of indented frame/code lines ending on an exception line.
            while j < n:
                _, body = indexed_lines[j]
                if not body.strip():
                    break
                if body.startswith((" ", "\t", "During handling", "The above exception")):
                    j += 1
                    continue
                # Non-indented final exception line (e.g. ValueError: bad)
                j += 1
                break
            for k in range(start, min(n, j)):
                keep.add(k)
            i = j
            continue
        if _ERROR_LINE_RE.search(ln):
            for k in range(max(0, i - 1), min(n, i + 2)):
                keep.add(k)
        i += 1

    ordered = sorted(keep)
    if len(ordered) > max_lines:
        ordered = ordered[-max_lines:]  # keep the newest crash context
    return [indexed_lines[k] for k in ordered]


def _format_lines(rows: list[tuple[int, str]], numbered: bool = True) -> str:
    if not rows:
        return ""
    if not numbered:
        return "\n".join(ln for _, ln in rows)
    out: list[str] = []
    prev_no = None
    for no, ln in rows:
        if no > 0 and prev_no is not None and no > prev_no + 1:
            out.append("...")
        out.append(f"{no}: {ln}" if no > 0 else ln)
        prev_no = no if no > 0 else prev_no
    return "\n".join(out)


def run(
    path: str = "latest_log",
    mode: str = "tail",
    lines: int = DEFAULT_LINES,
    start_line: int = 1,
    query: str = "",
) -> str:
    if not listening():
        return "Refused: I am paused, so I did not read any file."

    target, err = _resolve_target(path)
    if err is not None:
        return err
    assert target is not None

    try:
        if _is_binary(target):
            return f"Refused: '{target.name}' appears to be a binary file, not plain text."
    except OSError as exc:
        return f"Failed: could not open '{target.name}' ({exc})."

    try:
        max_lines = max(1, min(MAX_LINES, int(lines or DEFAULT_LINES)))
    except (TypeError, ValueError):
        max_lines = DEFAULT_LINES
    try:
        s_line = max(1, int(start_line or 1))
    except (TypeError, ValueError):
        s_line = 1

    norm_mode = (mode or "tail").strip().lower()
    if norm_mode not in ("tail", "head", "range", "traceback"):
        norm_mode = "tail"
    q = (query or "").strip()
    q_low = q.lower()

    try:
        truncated_window = False
        if norm_mode == "head":
            rows: list[tuple[int, str]] = []
            with target.open("r", encoding="utf-8", errors="replace") as f:
                for idx, raw_ln in enumerate(f, start=1):
                    ln = raw_ln.rstrip("\r\n")
                    if q_low and q_low not in ln.lower():
                        continue
                    rows.append((idx, ln))
                    if len(rows) >= max_lines:
                        truncated_window = True
                        break
        elif norm_mode == "range":
            rows = []
            with target.open("r", encoding="utf-8", errors="replace") as f:
                for idx, raw_ln in enumerate(f, start=1):
                    if idx < s_line:
                        continue
                    ln = raw_ln.rstrip("\r\n")
                    if q_low and q_low not in ln.lower():
                        continue
                    rows.append((idx, ln))
                    if len(rows) >= max_lines:
                        truncated_window = True
                        break
        elif norm_mode == "traceback":
            all_rows, truncated_window = _read_scan_lines(target)
            rows = _extract_tracebacks(all_rows, max_lines=max_lines)
            if q_low:
                rows = [r for r in rows if q_low in r[1].lower()]
        else:  # tail
            if q_low:
                all_rows, truncated_window = _read_scan_lines(target)
                matched = [r for r in all_rows if q_low in r[1].lower()]
                rows = matched[-max_lines:]
            else:
                rows, truncated_window = _read_tail_lines(target, max_lines=max_lines)
    except OSError as exc:
        return f"Failed: could not read '{target.name}' ({exc})."

    size_kb = target.stat().st_size / 1024.0
    label = f"Read '{target}' ({size_kb:.1f} KB, mode={norm_mode}"
    if q:
        label += f", query={q!r}"
    if truncated_window:
        label += ", truncated"
    label += f", {len(rows)} line(s))."

    if not rows:
        extra = " No Python tracebacks or error lines found." if norm_mode == "traceback" else " No matching lines."
        return label + extra

    body = _redact(_format_lines(rows, numbered=True))
    if len(body) > MAX_CHARS:
        if norm_mode in ("tail", "traceback"):
            body = "...[truncated head]...\n" + body[-MAX_CHARS:]
        else:
            body = body[:MAX_CHARS] + "\n...[truncated tail]..."
    return f"{label}\n{body}"
