"""Q's long-term memory: plain files on D:, plus a background "curator".

Three kinds of memory, all in data/memory/ (plain files you can open, edit or delete):
  facts.json    short facts I STATED myself ("Works as a solo freelancer"), at most MAX_FACTS
  summary.md    a rolling summary (~200 words) of older conversations that no longer fit in the window
  history.json  the recent messages, so a restart does not wipe the conversation (kept 6 hours)

MemoryStore   reads and writes those files. Thread-safe, saves atomically, validates everything.
MemoryCurator a worker thread. After each reply it asks a small model "did I say anything
              worth remembering?" and applies the answer. It is never on the reply's critical
              path: if it is slow or fails, Q just answers as usual.

Privacy: everything in memory is sent to OpenAI inside every prompt, and the files are not
encrypted. Secrets never go in: the curator is told not to store them, and looks_secret()
rejects them again in code, because a prompt rule alone is not a guarantee.
"""

import json
import os
import queue
import re
import threading
from datetime import datetime, timedelta
from pathlib import Path

from llm_backend import get_backend

MEMORY_DIR = Path(__file__).parent / "data" / "memory"

# ---- Tunables: play with these ------------------------------------------
CURATOR_MODEL = "gpt-6-luna"
CURATOR_EFFORT = "low"
CURATOR_TIMEOUT_S = 30.0
MAX_FACTS = 60               # more than this and the curator must update or remove, not add
MAX_FACT_CHARS = 200
MAX_PROMPT_CHARS = 6000      # about 1,500 tokens of facts go into each prompt (newest kept first)
MAX_OPS_PER_CALL = 5         # a single exchange can change at most this many facts
HISTORY_FRESH_HOURS = 6      # on restart, the last conversation is restored only if it is newer than this
MAX_HISTORY_KEEP = 24
# --------------------------------------------------------------------------

# Things that must never be stored, whatever the model says.
SECRET_PATTERNS = [
    re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}"),                  # OpenAI-style keys
    re.compile(r"\b[A-Za-z0-9_\-]{32,}\b"),                   # any long token-like string
    re.compile(r"\b(?:\d[ -]?){13,19}\b"),                    # card-number-like runs of digits
    re.compile(r"\b(?:password|passcode|passwd|api[ _-]?key|secret key|private key)\b", re.I),
]
# "clear_all" is only honoured if my own words asked for it.
CLEAR_REQUEST = re.compile(r"\b(forget|erase|wipe|clear|delete)\b.*\b(everything|all|memory|memories)\b", re.I)
TAG_RE = re.compile(r"\[[^\]]*\]")

# I said "remember ..." (a request to STORE something) as opposed to "do you remember ...?" (a recall question).
REMEMBER_TRIGGER = re.compile(r"\b(remember|memorize|memorise)\b", re.I)
RECALL_QUESTION = re.compile(
    r"\b(do|did|don't|didn't)\s+you\s+(still\s+)?remember\b|\bwhat\s+do\s+you\s+remember\b"
    r"|\bremember\s+(what|when|where|who|how|which|anything)\b", re.I)
REMEMBER_NOTICE = (
    "\n\nEXPLICIT REQUEST: I asked you to remember something in this exchange. You MUST add (or update) a "
    "fact for it, unless it is a secret. Do not skip it for seeming minor, or because a word was garbled by "
    "the speech recognition: store your best clean reading."
)


def is_remember_request(text: str) -> bool:
    """True for "remember that..." or "could you remember..."; False for "do you remember...?"."""
    return bool(REMEMBER_TRIGGER.search(text)) and not RECALL_QUESTION.search(text)


def looks_secret(text: str) -> bool:
    return any(p.search(text) for p in SECRET_PATTERNS)


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


class MemoryStore:
    def __init__(self, directory: Path | None = None) -> None:
        self._dir = directory or MEMORY_DIR
        self._lock = threading.RLock()
        self._facts: list[dict] = []
        self._next_id = 1
        self._summary = ""
        self._cleared = False                  # set by clear_all(); the brain empties its RAM history
        self._load()

    # ---- file helpers --------------------------------------------------------
    def _path(self, name: str) -> Path:
        return self._dir / name

    def _write(self, name: str, text: str) -> None:
        self._dir.mkdir(parents=True, exist_ok=True)
        tmp = self._path(name + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, self._path(name))      # atomic: a crash never leaves a half-written file

    def _read_json(self, name: str):
        path = self._path(name)
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (json.JSONDecodeError, OSError, ValueError):
            print(f"[memory] {name} is damaged; moved aside as {name}.corrupt and starting that part fresh")
            try:
                os.replace(path, self._path(name + ".corrupt"))
            except OSError:
                pass
            return None

    def _load(self) -> None:
        with self._lock:
            data = self._read_json("facts.json")
            if isinstance(data, dict):
                self._facts = [f for f in data.get("facts", [])
                               if isinstance(f, dict) and isinstance(f.get("id"), str) and isinstance(f.get("text"), str)]
                try:
                    self._next_id = int(data.get("next_id", len(self._facts) + 1))
                except (TypeError, ValueError):
                    self._next_id = len(self._facts) + 1
            try:
                self._summary = self._path("summary.md").read_text(encoding="utf-8").strip()
            except FileNotFoundError:
                self._summary = ""

    def _save_facts(self) -> None:
        self._write("facts.json", json.dumps({"next_id": self._next_id, "facts": self._facts},
                                             indent=2, ensure_ascii=False))

    # ---- facts ---------------------------------------------------------------
    @property
    def facts(self) -> list[dict]:
        with self._lock:
            return [dict(f) for f in self._facts]

    def _validate(self, text: str) -> str:
        text = _clean(text)[:MAX_FACT_CHARS]
        if not text:
            raise ValueError("empty fact")
        if looks_secret(text):
            raise ValueError("looks like a secret, never stored")
        return text

    def add_fact(self, text: str) -> dict:
        text = self._validate(text)
        with self._lock:
            if len(self._facts) >= MAX_FACTS:
                raise ValueError(f"memory is full ({MAX_FACTS} facts)")
            if any(_clean(f["text"]).lower() == text.lower() for f in self._facts):
                raise ValueError("already known")
            fact = {"id": f"f{self._next_id}", "text": text, "added": datetime.now().strftime("%Y-%m-%d")}
            self._next_id += 1
            self._facts.append(fact)
            self._save_facts()
            return dict(fact)

    def update_fact(self, fact_id: str, text: str) -> dict:
        text = self._validate(text)
        with self._lock:
            for fact in self._facts:
                if fact["id"] == fact_id:
                    fact["text"] = text
                    self._save_facts()
                    return dict(fact)
        raise ValueError(f"no fact {fact_id}")

    def remove_fact(self, fact_id: str) -> dict:
        with self._lock:
            for i, fact in enumerate(self._facts):
                if fact["id"] == fact_id:
                    removed = self._facts.pop(i)
                    self._save_facts()
                    return dict(removed)
        raise ValueError(f"no fact {fact_id}")

    def clear_all(self) -> None:
        """Forget everything: facts, summary and the saved conversation."""
        with self._lock:
            self._facts = []
            self._summary = ""
            self._cleared = True
            self._save_facts()
            self._write("summary.md", "")
            try:
                self._path("history.json").unlink()
            except FileNotFoundError:
                pass

    def consume_cleared(self) -> bool:
        """True once after clear_all(), so the brain can empty its in-RAM history too."""
        with self._lock:
            was, self._cleared = self._cleared, False
            return was

    # ---- summary -------------------------------------------------------------
    @property
    def summary(self) -> str:
        with self._lock:
            return self._summary

    def set_summary(self, text: str) -> None:
        text = text.strip()
        if looks_secret(text):
            print("[memory] summary rejected: it contained something that looks like a secret")
            return
        with self._lock:
            self._summary = text
            self._write("summary.md", text)

    # ---- recent conversation -------------------------------------------------
    def save_history(self, messages: list[dict]) -> None:
        data = {"saved": datetime.now().isoformat(timespec="seconds"), "messages": messages}
        with self._lock:
            self._write("history.json", json.dumps(data, indent=2, ensure_ascii=False))

    def load_history(self) -> list[dict]:
        with self._lock:
            data = self._read_json("history.json")
        if not isinstance(data, dict):
            return []
        try:
            saved = datetime.fromisoformat(str(data.get("saved", "")))
        except ValueError:
            return []
        if datetime.now() - saved > timedelta(hours=HISTORY_FRESH_HOURS):
            return []                          # too old: start a fresh conversation (facts and summary stay)
        messages = [m for m in data.get("messages", [])
                    if isinstance(m, dict) and m.get("role") in ("user", "assistant")
                    and isinstance(m.get("content"), str)]
        return messages[-MAX_HISTORY_KEEP:]

    # ---- what goes into every prompt -----------------------------------------
    def prompt_block(self) -> str:
        with self._lock:
            facts = list(self._facts)
            summary = self._summary
        parts = []
        if facts:
            lines, used = [], 0
            for fact in reversed(facts):       # newest first, so the size cap drops the OLDEST
                line = f"- {fact['text']}"
                if used + len(line) > MAX_PROMPT_CHARS:
                    break
                lines.append(line)
                used += len(line) + 1
            lines.reverse()
            parts.append("What you know about me (I told you these; trust them unless I correct you):\n"
                         + "\n".join(lines))
        if summary:
            parts.append("Summary of your earlier conversations with me:\n" + summary)
        return "\n\n".join(parts)

    def summary_line(self) -> str:
        with self._lock:
            words = len(self._summary.split())
            return f"{len(self._facts)} facts, summary of {words} words"


# ---------------------------------------------------------------------------------
from dotenv import load_dotenv

load_dotenv(Path(__file__).parent / ".env")

_USER_NAME = os.getenv("USER_NAME", "").strip()
_USER_INTRO = f"I am {_USER_NAME}. " if _USER_NAME else ""
_USER_TAG = f" ({_USER_NAME})" if _USER_NAME else ""
CURATOR_RULES = (
    f"You maintain the long-term memory of Q, my voice assistant. {_USER_INTRO}"
    "After each exchange you decide how the list of remembered facts should change, and return operations.\n\n"
    "Store a fact only when BOTH are true:\n"
    "- I STATED it myself in this exchange (never infer, guess or deduce), and\n"
    "- it is durable and useful later: who I am, what I work on, my preferences, routines, people and pets, "
    "goals, how I want Q to behave, or anything I explicitly ask you to remember.\n\n"
    "Do NOT store: small talk; questions I asked; things that only matter right now (a mood, the weather, what "
    "I am doing this minute); facts about the world; anything Q said; one-off requests.\n\n"
    "Never store, even if I ask: passwords, API keys, tokens, card or bank numbers, government ID numbers or "
    "any other secret. "
    "Store sensitive personal matters (health, religion, politics, sexuality, money details, legal trouble) "
    "ONLY if I explicitly ask you to remember them, and only if I state them as fact, not as a guess.\n\n"
    "My words are transcribed from speech by software, so names and unusual words can be wrong. Store a name "
    "or a spelling only when I state it clearly (\"my name is...\", \"call me...\", or I spell it). If a "
    "name looks garbled, skip it. But if an ordinary fact contains a garbled word, store your best clean reading "
    "of it (for example PiCharm means PyCharm), and never skip something I explicitly asked you to remember.\n\n"
    "Operations:\n"
    "- add: a new fact. One short, self-contained sentence about me, written without pronouns "
    "(\"Works as a solo freelancer\"). Set id to null.\n"
    "- update: change an existing fact when I correct it or it has changed. Give its id and the full new text.\n"
    "- remove: delete a fact when I ask you to forget it, say it is wrong, or it is clearly outdated. Give its id.\n"
    "- clear_all: ONLY when I explicitly ask you to forget everything or wipe your whole memory. "
    "Set id and text to null.\n"
    "Prefer update over add when something changes. Never add a duplicate of an existing fact. If memory is "
    "full, update or remove instead of adding.\n"
    "Most exchanges need no change at all: then return an empty ops list."
)

SUMMARY_RULES = (
    f"You keep a running summary of the conversations between me{_USER_TAG} and my voice assistant Q. "
    "Merge the new conversation into the current summary and keep the result under 200 words, in plain prose, "
    "past tense, written from my point of view (I and me for me, Q for Q). Keep: topics discussed, decisions made, open questions, things Q was asked "
    "to do or remember, and how things went. Drop: small talk, exact wording, details that are already stored "
    "as long-term facts, and anything secret (passwords, keys, card or ID numbers). Output only the new summary."
)

OPS_SCHEMA = {
    "type": "object",
    "properties": {
        "ops": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "op": {"type": "string", "enum": ["add", "update", "remove", "clear_all"]},
                    "id": {"type": ["string", "null"]},
                    "text": {"type": ["string", "null"]},
                },
                "required": ["op", "id", "text"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["ops"],
    "additionalProperties": False,
}


class MemoryCurator:
    """Decides what is worth remembering. Runs on its own thread, so it never slows a reply."""

    def __init__(self, store: MemoryStore) -> None:
        self._store = store
        self._jobs: queue.Queue = queue.Queue()
        self._thread = threading.Thread(target=self._run, name="memory-curator", daemon=True)

    # ---- public API (called from the brain thread) ---------------------------
    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._jobs.put(None)

    def note_exchange(self, user_text: str, reply_text: str) -> None:
        """One finished exchange: maybe there is a fact in it."""
        explicit = re.search(r"remember|forget", user_text, re.I)
        if len(user_text.split()) < 3 and not explicit:
            return                                     # "yes", "thanks": nothing to learn, save the call
        self._jobs.put(("exchange", user_text, TAG_RE.sub("", reply_text)))

    def fold(self, dropped: list[dict]) -> None:
        """Messages that just fell out of the window: fold them into the summary."""
        self._jobs.put(("fold", dropped))

    # ---- worker thread -------------------------------------------------------
    def _run(self) -> None:
        try:
            backend = get_backend(
                "curator",
                default_fast_model=CURATOR_MODEL,
                default_fast_effort=CURATOR_EFFORT,
                timeout_s=CURATOR_TIMEOUT_S,
            )
            if not backend.is_configured():
                print(f"[memory] curator off: {backend.provider} is not configured")
                return
            backend.client()
        except Exception as exc:
            print(f"[memory] curator could not start: {exc!r}")
            return
        while True:
            job = self._jobs.get()
            if job is None:
                break
            try:
                if job[0] == "exchange":
                    self.curate(backend, job[1], job[2])
                elif job[0] == "fold":
                    self.fold_now(backend, job[1])
            except Exception as exc:                   # memory is best-effort: never crash, never block
                print(f"[memory] curator failed this time: {exc!r}")

    def curate(self, backend, user_text: str, reply_text: str) -> list[dict]:
        """Ask the model what should change, apply it, return the operations it proposed."""
        facts = self._store.facts
        listing = "\n".join(f"{f['id']}: {f['text']}" for f in facts) or "(none yet)"
        prompt = (
            f"Facts you already hold ({len(facts)} of {MAX_FACTS} allowed):\n{listing}\n\n"
            f"The exchange that just happened:\nI said: {user_text}\nQ replied: {reply_text}"
            + (REMEMBER_NOTICE if is_remember_request(user_text) else "")
        )
        data = backend.complete_json(
            instructions=CURATOR_RULES,
            prompt=prompt,
            schema_name="memory_ops",
            schema=OPS_SCHEMA,
            timeout=CURATOR_TIMEOUT_S,
        )
        ops = data.get("ops", [])
        changed = self._apply(ops, user_text)
        if is_remember_request(user_text) and not changed:
            self._remember_literally(user_text)    # I said "remember": it must end up in memory
        return ops

    def _apply(self, ops: list[dict], user_text: str) -> bool:
        """Apply the proposed operations. True if a fact was added or updated (or was already known)."""
        changed = False
        for op in ops[:MAX_OPS_PER_CALL]:
            kind = op.get("op")
            try:
                if kind == "add":
                    fact = self._store.add_fact(op.get("text") or "")
                    print(f"[memory] + {fact['id']}: {fact['text']}  ({len(self._store.facts)} facts)")
                    changed = True
                elif kind == "update":
                    fact = self._store.update_fact(op.get("id") or "", op.get("text") or "")
                    print(f"[memory] ~ {fact['id']}: {fact['text']}")
                    changed = True
                elif kind == "remove":
                    fact = self._store.remove_fact(op.get("id") or "")
                    print(f"[memory] - {fact['id']}: forgot {fact['text']!r}")
                elif kind == "clear_all":
                    if CLEAR_REQUEST.search(user_text):
                        self._store.clear_all()
                        print("[memory] cleared everything (facts, summary and saved conversation)")
                    else:
                        print("[memory] ignored clear_all: my words did not ask for it")
            except ValueError as exc:
                print(f"[memory] skipped {kind}: {exc}")
                if "already known" in str(exc):
                    changed = True      # it IS in memory, which is all "remember" wanted
        return changed

    def _remember_literally(self, user_text: str) -> None:
        """Safety net: I said "remember" but nothing storable came back. Keep my own words."""
        if looks_secret(user_text):
            return                       # a secret in my message: never keep any part of it
        match = re.search(r"\b(?:remember|memorize|memorise)\b(?:\s+that|\s+this)?[,:]?\s*(.*)", user_text, re.I)
        phrase = _clean((match.group(1) if match else "") or user_text).rstrip(" .?!")
        if len(phrase) < 3 or re.fullmatch(r"(it|this|that)( for me)?", phrase, re.I):
            return                       # nothing meaningful after "remember"
        try:
            fact = self._store.add_fact(f"Asked to remember: {phrase}")
            print(f"[memory] + {fact['id']}: {fact['text']}  (my own words: the model proposed nothing)")
        except ValueError as exc:
            print(f"[memory] could not keep my words: {exc}")

    def fold_now(self, backend, dropped: list[dict]) -> None:
        lines = []
        for message in dropped:
            who = "Me" if message["role"] == "user" else "Q"
            lines.append(f"{who}: {TAG_RE.sub('', message['content']).strip()}")
        prompt = (f"Current summary:\n{self._store.summary or '(empty)'}\n\n"
                  "New conversation to merge in:\n" + "\n".join(lines))
        text = backend.complete_text(
            instructions=SUMMARY_RULES,
            prompt=prompt,
            timeout=CURATOR_TIMEOUT_S,
        )
        if text:
            self._store.set_summary(text)
            print(f"[memory] summary updated ({len(text.split())} words)")
