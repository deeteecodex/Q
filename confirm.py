"""confirm.py - the spoken confirmation gate, and Q's record of what I approved and refused.

A tool marked PERMISSION = "risky" never runs by itself. When the model calls one, tools.run_tool() hands it to
ConfirmGate.request(), which BLOCKS the brain's worker thread while Q asks me out loud and waits for my answer:

  1. request() (worker thread) builds the question in Q's voice and signals the main thread.
  2. The main thread speaks it (tts.speak: a complete speech, so the mic un-mutes after it) and the island shows
     an amber "Your call" chip with the action.
  3. When Q has finished the question, a 10 second answer window opens (ANSWER_TIMEOUT_S).
  4. My next turn is NOT sent to the brain: TurnManager hands it to try_answer(), which reads it with plain code
     (parse_answer), never with the model. A clear yes approves. Anything else cancels.
  5. The worker thread wakes up with a Verdict and the tool either runs or comes back as "Cancelled: ...".

One-shot: a confirmation belongs to exactly ONE pending action. It is spent the moment it is used, a later yes
cannot approve anything, and there is no "yes to everything". Silence, a clear no, an unclear answer, Pause,
dismissing Q and the hard cap all cancel. Only one confirmation can wait at a time.

DecisionLog keeps what I approved and refused per tool (data/memory/decisions.json, plain text: delete it to
reset). Q uses it twice: the question changes when I refused the same action before, and a short summary goes into
the system prompt so Q can tell me what I approved or refused and takes a refusal seriously.

Threading: request() runs on the brain's worker thread; everything else runs on the main thread. A lock guards the
one pending action, and it can only be resolved once (_finish).
"""

import json
import random
import re
import threading
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Signal

# ---- Tunables: play with these ------------------------------------------
ANSWER_TIMEOUT_S = 10.0     # silence this long after Q finishes the question = no
SPEAK_FALLBACK_S = 20.0     # if the voice never reports that it finished, open the answer window anyway
HARD_CAP_S = 45.0           # the worker thread never waits longer than this, whatever happens
MAX_SUMMARY_CHARS = 80
MAX_LOG = 30                # decisions kept in decisions.json
LOG_PATH = Path(__file__).parent / "data" / "memory" / "decisions.json"

# Q's questions. Tweak the wording freely: {action} is "delete report.docx", {Action} the same with a capital,
# {times} is "once" / "twice" / "3 times", {n} is how often I approved it. Never write [audio tags]: the voice adds
# [deadpan][quick] by itself. Keep them short: each one is spoken (and billed) every time.
ASK_LINES = [
    "You want me to {action}. Say yes and it's done. Say anything else and it isn't.",
    "{Action}, is it? A plain yes will do.",
    "I'm to {action}. For the record, you asked. Yes, or no?",
    "{Action}. Rather final, that. Shall I?",
    "Right. {Action}. Say yes if you mean it.",
]
ASK_LINES_REFUSED_BEFORE = [      # used when I refused this same action before
    "You turned this one down {times} before. Still want me to {action}?",
    "You refused this {times} before. Has something changed? Shall I {action}?",
]
ASK_LINES_HABIT = [               # used now and then when I have approved this action many times
    "You've approved this {n} times now. I'll still ask. Shall I {action}?",
    "Again? That's {n} yeses so far. {Action}: yes or no?",
]
# --------------------------------------------------------------------------

_YES_START = {"yes", "yeah", "yep", "yup", "yea", "sure", "okay", "ok", "affirmative", "absolutely", "definitely",
              "proceed", "confirmed", "confirm", "please", "alright"}
_YES_PHRASES = ("go ahead", "do it", "go for it", "by all means", "all right")
_NO_WORDS = {"no", "nope", "nah", "not", "don't", "dont", "stop", "cancel", "never", "negative", "abort",
             "wait", "hold", "halt", "nevermind", "nvm", "wrong", "nothing"}


def parse_answer(text: str) -> str:
    """'yes', 'no' or 'unclear'. Plain rules, no model. Any no-word wins over a yes: when in doubt, do nothing."""
    words = re.findall(r"[a-z']+", text.lower().replace("\u2019", "'"))
    if not words:
        return "unclear"
    if any(w in _NO_WORDS for w in words):
        return "no"
    if len(words) > 6:
        return "unclear"                   # a long sentence is not a yes
    joined = " ".join(words)
    if words[0] in _YES_START or joined.startswith(_YES_PHRASES):
        return "yes"
    return "unclear"


@dataclass
class Verdict:
    approved: bool
    outcome: str       # approved | denied | unclear | no_answer | cancelled | busy
    reason: str        # a short phrase in my voice, put into the tool result ("I said no")


@dataclass
class _Pending:
    pid: int
    name: str
    summary: str
    question: str
    event: threading.Event = field(default_factory=threading.Event)
    verdict: Verdict | None = None
    asked: bool = False         # the main thread has shown and spoken the question
    saw_speaking: bool = False  # the voice started talking after the question was asked
    armed: bool = False         # the answer window is open
    done: bool = False
    silent: bool = False        # the tool never speaks: the island shows the question and the answer window opens at once


def _ago(iso: str) -> str:
    try:
        seconds = (datetime.now().astimezone() - datetime.fromisoformat(iso)).total_seconds()
    except ValueError:
        return "some time ago"
    if seconds < 90:
        return "just now"
    if seconds < 3600:
        return f"{int(seconds // 60)} minutes ago"
    if seconds < 86400:
        return f"{int(seconds // 3600)} hours ago"
    return f"{int(seconds // 86400)} days ago"


_OUTCOME_WORDS = {"approved": "approved", "denied": "refused", "no_answer": "left unanswered",
                  "unclear": "answered unclearly", "cancelled": "cancelled"}


class DecisionLog:
    """What I approved and refused, per tool. Plain JSON, written atomically."""

    def __init__(self, path: Path = LOG_PATH) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        self._data: dict = {"tools": {}, "log": []}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("tools"), dict) and isinstance(raw.get("log"), list):
                self._data = {"tools": raw["tools"], "log": raw["log"][-MAX_LOG:]}
        except (OSError, ValueError):
            pass                            # no file yet, or a damaged one: start fresh

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._data, indent=2, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.path)
        except OSError as exc:
            print(f"[confirm] could not save decisions: {exc}")

    def record(self, tool: str, summary: str, outcome: str) -> None:
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        with self._lock:
            t = self._data["tools"].setdefault(
                tool, {"approved": 0, "denied": 0, "ignored": 0, "streak_denied": 0, "last": "", "last_at": ""})
            if outcome == "approved":
                t["approved"] += 1
                t["streak_denied"] = 0
            elif outcome == "denied":
                t["denied"] += 1
                t["streak_denied"] += 1
            elif outcome in ("no_answer", "unclear"):
                t["ignored"] += 1
            if outcome != "cancelled":      # pause / dismiss says nothing about the action itself
                t["last"], t["last_at"] = outcome, now
            self._data["log"] = (self._data["log"] + [{"tool": tool, "action": summary, "outcome": outcome,
                                                       "at": now}])[-MAX_LOG:]
            self._save()

    def counts(self, tool: str) -> tuple[int, int]:
        with self._lock:
            t = self._data["tools"].get(tool, {})
            return int(t.get("approved", 0)), int(t.get("denied", 0))

    def denied_streak(self, tool: str) -> int:
        with self._lock:
            return int(self._data["tools"].get(tool, {}).get("streak_denied", 0))

    def prompt_block(self) -> str:
        """A few lines for the system prompt, or '' while there is nothing to say."""
        with self._lock:
            tools = {k: v for k, v in self._data["tools"].items()
                     if v.get("approved", 0) + v.get("denied", 0) + v.get("ignored", 0) > 0}
            recent = list(self._data["log"][-5:])
        if not tools:
            return ""
        lines = ["My record on risky actions, from my own spoken answers. Tell me when I ask. Take a refusal "
                 "seriously: never argue with one, and never retry a refused action unless I ask for it again."]
        for name, t in list(tools.items())[:6]:
            line = f"- {name}: approved {t['approved']}, refused {t['denied']}, left unanswered {t['ignored']}"
            if t.get("last"):
                line += f"; last was {_OUTCOME_WORDS.get(t['last'], t['last'])} {_ago(t['last_at'])}"
            lines.append(line)
        if recent:
            lines.append("Most recent: " + "; ".join(
                f"{_OUTCOME_WORDS.get(e['outcome'], e['outcome'])} \"{e['action']}\" ({_ago(e['at'])})"
                for e in recent))
        return "\n".join(lines)


_LOG: DecisionLog | None = None


def get_log() -> DecisionLog:
    """The one shared DecisionLog (the brain reads it for the prompt, the gate writes to it)."""
    global _LOG
    if _LOG is None:
        _LOG = DecisionLog()
    return _LOG


class ConfirmGate(QObject):
    speak_requested = Signal(str)        # the question, for tts.speak (a complete speech)
    pending_started = Signal(str, str)   # (tool name, action summary): the island shows the chip
    resolved = Signal(str, str)          # (tool name, outcome): the island updates the chip
    _asked = Signal(int)                 # worker thread -> main thread: "pending action N is ready to be asked"

    def __init__(self, log: DecisionLog | None = None, parent=None) -> None:
        super().__init__(parent)
        self.log = log if log is not None else get_log()
        self._lock = threading.Lock()
        self._pending: _Pending | None = None
        self._seq = 0
        self._rng = random.Random()
        self._last_line: tuple[str, int] | None = None   # (pool, index): never the same line twice in a row
        self.silent_check = None         # set by main.py: callable(tool name) -> True when that tool must not speak its question
        self._answer_timer = QTimer(self)
        self._answer_timer.setSingleShot(True)
        self._answer_timer.timeout.connect(self._on_answer_timeout)
        self._fallback_timer = QTimer(self)
        self._fallback_timer.setSingleShot(True)
        self._fallback_timer.timeout.connect(self._on_fallback)
        self._asked.connect(self._on_asked)
        self.resolved.connect(self._on_resolved)

    # ---- worker thread: called by tools.run_tool() for a risky tool ----------
    def request(self, name: str, args: dict, summary: str) -> Verdict:
        """Ask me out loud and block until I answer. Returns my verdict. Never raises."""
        summary = " ".join(str(summary).split())[:MAX_SUMMARY_CHARS] or f"use {name}"
        with self._lock:
            if self._pending is not None:
                return Verdict(False, "busy", "another confirmation was already waiting")
            self._seq += 1
            try:
                silent = bool(self.silent_check and self.silent_check(name))
            except Exception:
                silent = False
            p = _Pending(self._seq, name, summary, self._question(name, summary), silent=silent)
            self._pending = p
        self._asked.emit(p.pid)
        p.event.wait(HARD_CAP_S)
        if not p.done:
            self._finish(p, "no_answer", "I did not answer in time")
        return p.verdict

    # ---- main thread -----------------------------------------------------------
    def waiting_for_answer(self) -> bool:
        """True while Q has asked and is waiting for my yes or no (the turn manager skips its extra waiting)."""
        with self._lock:
            p = self._pending
            return p is not None and p.asked and not p.done

    def try_answer(self, text: str) -> bool:
        """My finished turn arrives here first. True = it was my answer to the pending question (consumed:
        it never reaches the brain). False = nothing is pending, so the turn is a normal one."""
        with self._lock:
            p = self._pending
            if p is None or not p.asked or p.done:
                return False
        answer = parse_answer(text)
        print(f"[confirm] {p.name}: heard {text!r} -> {answer}")
        if answer == "yes":
            self._finish(p, "approved", "I said yes")
        elif answer == "no":
            self._finish(p, "denied", "I said no")
        else:
            self._finish(p, "unclear", "I did not give a clear yes")
        return True

    def respond(self, approved: bool) -> bool:
        """Secondary click answer (green tick / red cross beside the island). One-shot, same lock as voice."""
        with self._lock:
            p = self._pending
            if p is None or not p.asked or p.done:
                return False
        if approved:
            self._finish(p, "approved", "I clicked yes")
        else:
            self._finish(p, "denied", "I clicked no")
        return True

    def cancel(self, reason: str = "Q is shutting down") -> None:
        """Pause, dismiss or quit: whatever is pending is cancelled and the worker thread is released."""
        with self._lock:
            p = self._pending
        if p is not None:
            self._finish(p, "cancelled", reason)

    def on_speaking_changed(self, speaking: bool) -> None:
        """Connect to tts.speaking_changed. The answer window opens once Q has finished the question."""
        with self._lock:
            p = self._pending
            if p is None or not p.asked or p.armed:
                return
            if speaking:
                p.saw_speaking = True
                return
            if not p.saw_speaking:
                return
        self._arm(p)

    # ---- internals ---------------------------------------------------------------
    def _on_asked(self, pid: int) -> None:
        with self._lock:
            p = self._pending
            if p is None or p.pid != pid or p.done:
                return
            p.asked = True
        self.pending_started.emit(p.name, p.summary)
        if p.silent:                         # no spoken question (it costs credits): the island shows it, sounds answer
            self._arm(p)                     # ...and the answer window opens right away
            return
        self.speak_requested.emit(p.question)
        self._fallback_timer.start(int(SPEAK_FALLBACK_S * 1000))

    def _arm(self, p: _Pending) -> None:
        with self._lock:
            if p.done or p.armed:
                return
            p.armed = True
        self._fallback_timer.stop()
        self._answer_timer.start(int(ANSWER_TIMEOUT_S * 1000))

    def _on_fallback(self) -> None:
        with self._lock:
            p = self._pending
        if p is not None and p.asked:
            self._arm(p)

    def _on_answer_timeout(self) -> None:
        with self._lock:
            p = self._pending
            armed = p is not None and p.armed
        if armed:
            self._finish(p, "no_answer", "I did not answer in time")

    def _on_resolved(self, name: str, outcome: str) -> None:
        self._answer_timer.stop()
        self._fallback_timer.stop()

    def _finish(self, p: _Pending, outcome: str, reason: str) -> bool:
        """Resolve a pending action exactly once, from whichever thread gets there first."""
        with self._lock:
            if p.done:
                return False
            p.done = True
            p.verdict = Verdict(outcome == "approved", outcome, reason)
            if self._pending is p:
                self._pending = None
        self.log.record(p.name, p.summary, outcome)
        print(f"[confirm] {p.name}: {outcome} ({reason})")
        self.resolved.emit(p.name, outcome)
        p.event.set()
        return True

    def _question(self, name: str, summary: str) -> str:
        """Q's question: a plain one, a pointed one if I refused this before, a wry one if I always approve it."""
        approved, denied = self.log.counts(name)
        if self.log.denied_streak(name) >= 1:
            key, pool = "refused", ASK_LINES_REFUSED_BEFORE
        elif approved >= 3 and denied == 0 and self._rng.random() < 0.5:
            key, pool = "habit", ASK_LINES_HABIT
        else:
            key, pool = "plain", ASK_LINES
        choices = [i for i in range(len(pool)) if self._last_line != (key, i)] or list(range(len(pool)))
        index = self._rng.choice(choices)
        self._last_line = (key, index)
        times = "once" if denied == 1 else "twice" if denied == 2 else f"{denied} times"
        return pool[index].format(action=summary, Action=summary[:1].upper() + summary[1:], times=times, n=approved)
