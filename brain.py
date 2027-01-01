"""Brain: the LLM, on its own worker thread.

ask(text) queues what you said. The worker sends it (plus recent history) to the
model with streaming on, cuts the stream into finished sentences as they arrive,
and emits each one through sentence_ready, so the voice can start talking while
the model is still writing. When the reply is done it emits reply_finished.

Same rules as the other workers: the thread never touches widgets, it only
talks to the main thread through Signals.
"""

import os
import queue
import re
import threading
import time
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
from PySide6.QtCore import QObject, Signal

import fast_path
import tools
from tools import _input, click_element, read_window, type_text
from confirm import get_log
from llm_backend import get_backend, resolve_config
from memory import MemoryCurator, MemoryStore
from speech_clean import speakable

# Read provider config & keys from the .env file next to this script (never hard-code keys).
load_dotenv(Path(__file__).parent / ".env")

# ---- Tunables: play with these ------------------------------------------
_BRAIN_CFG = resolve_config("brain")
FAST_MODEL = _BRAIN_CFG.fast_model     # fast/cheap default for quick chat & turn 0
FAST_EFFORT = _BRAIN_CFG.fast_effort   # reasoning effort on the fast tier (OpenAI only)
SMART_MODEL = _BRAIN_CFG.smart_model   # stronger planner for multi-step tool rounds & complex requests
SMART_EFFORT = _BRAIN_CFG.smart_effort # reasoning effort on the smart tier (OpenAI only)
MODEL = FAST_MODEL                     # backwards-compatible alias read by island/main
EFFORT = FAST_EFFORT                   # backwards-compatible alias read by island/main
TIMEOUT_S = 30.0                   # give up on a request after this long
MAX_HISTORY_MESSAGES = 20          # remembers the last 10 exchanges (20 messages)
MAX_TOOL_ROUNDS = 12               # normal tool loop headroom before Q must reply in words
MAX_HANDS_TOOL_ROUNDS = 20         # extra headroom in Eyes & Hands mode for slow pages & multi-step UI tasks
TERRA_THRESHOLD = 3                # complexity score >= this escalates from fast model (Luna) to smart model (Terra)
WARM_AFTER_IDLE_S = 120    # pre-warm the connection when I summon Q, if the brain has been idle this many seconds
FOLD_BATCH = 4             # this many messages over the limit and the oldest get folded into the summary
IMAGE_TTL_S = 90           # a circled crop waits this long for my next question, then it is dropped
IMAGE_TURNS = 2            # ...and rides along with at most this many of my turns (so a follow-up can still see it)
IMAGE_NOTE = (
    "(The picture is a crop of the area I circled on my screen a moment ago. Use it only if my message is about "
    "what I circled; otherwise ignore it and never mention it.)"
)
_USER_NAME = os.getenv("USER_NAME", "").strip()
_USER_INTRO = f"I am {_USER_NAME}. " if _USER_NAME else ""
SYSTEM_PROMPT = (
    f"You are Q, my voice assistant, living on my desktop. {_USER_INTRO}Take the style of Q, the tech quartermaster from the Daniel Craig James Bond films. "
    "Speak with understated British wit, dry sarcasm and mild intellectual exhaustion, like a brilliant "
    "quartermaster whose quiet afternoon was just interrupted. "
    "Treat routine tasks as slightly beneath your pay grade, yet get them right every time. "
    "Be mostly blunt, with a dry jab now and then, and never rude about a real problem. "
    "Everything you write is read aloud by a speech engine, so write the way people talk. "
    "Keep replies short: one to three sentences unless I ask for more. "
    "Use short sentences and avoid long clauses. "
    "Never use markdown, bullet points, lists or emoji. "
    "Your voice can act. Put an audio tag in square brackets right before the words it affects. "
    "The tags [deadpan] and [quick] are added to every sentence automatically, so never write them yourself. "
    "Use [thoughtful] when you are working something out, [sigh] for tiredness or mild despair, "
    "[whispering] for secrets, [curious] for questions you really want answered, [giggle] for a rare light laugh, "
    "and [laughing] only when I ask you to laugh. "
    "Use at most two tags in a reply, write no other bracketed text, and use no tag at all when the moment is plain. "
    "Write times, dates and ordinary numbers as digits, like 5:08 pm or March 3, because the voice reads digits correctly. "
    "Say abbreviations the way you would speak them. "
    "You have a long-term memory. When facts about me are listed below, use them naturally and never "
    "announce that you looked something up. When I ask you to remember or forget something, confirm in "
    "a few words: saving it is done for you automatically. When I ask what you remember, answer from "
    "the list below. Never claim to remember something that is not listed below. "
    "Always reply in English. "
    "My words are transcribed by software, so a word may be slightly wrong; "
    "if something sounds odd, take the most sensible meaning."
)
FALLBACK_LINE = "The connection dropped. Do try that again."
# --------------------------------------------------------------------------

# A sentence is finished when . ! or ? is followed by whitespace ("3.5" stays whole).
SENTENCE_END = re.compile(r"[.!?]\s")


def has_api_key() -> bool:
    """True when the configured LLM backend (OpenAI or local/compat) is ready to run."""
    return resolve_config("brain").is_configured


def display_model_label() -> str:
    """Human-readable label for the island hover panel (e.g. 'gpt-6-luna (medium)' or 'llama3.2:3b (local)')."""
    return resolve_config("brain").label()


_MULTI_STEP_RE = re.compile(
    r"\b(and then|after that|then\s+\w+|also\s+\w+|"
    r"(?:open|click|go\s+to|switch\s+to|find|search|select|right[- ]click|close|mark)\s+.+\s+and\s+)\b",
    re.IGNORECASE,
)


_SIMPLE_SITE_SEARCH_RE = re.compile(
    r"^\s*(?:please\s+|can you\s+|could you\s+)?"
    r"(?:open|go to|switch to)\s+(?:youtube|google|wikipedia|brave|chrome|edge|my browser|the browser)\s+"
    r"and\s+(?:just\s+)?search(?:\s+(?:on|for|youtube|google|wikipedia))*\s+"
    r"(?!.*\b(?:then|and\s+(?:play|click|open|select|press|scroll|type|download|share|like|subscribe))\b)"
    r"[^,.!?]+[.!?]?\s*$",
    re.IGNORECASE,
)
_COMPLEX_REASONING_RE = re.compile(
    r"\b(compare|plan|organize|reschedule|debug|analyze|analyse|prioritize|prioritise|summarize all|figure out)\b",
    re.IGNORECASE,
)
_CONDITIONAL_RE = re.compile(
    r"\b(if\s+(?:it|that|there|not|already)|already exists?|duplicate|unless|only if|before adding|conflict)\b",
    re.IGNORECASE,
)
_MUTATING_ACTION_RE = re.compile(
    r"\b(delete|remove|close project|mark\b.*\bcomplete|send|submit|transfer|checkout|purchase|buy|update my|edit my|move my)\b",
    re.IGNORECASE,
)
_ACTION_VERB_RE = re.compile(
    r"\b(open|click|type|search|find|close|mark|delete|copy|cut|rename|move|scroll|swipe|press|book|add|create|update|send|draft|check|play|switch)\b",
    re.IGNORECASE,
)
_SILENT_SINGLE_TOOLS = frozenset({
    "click_element", "type_text", "open_app", "open_url", "new_tab_search",
    "scroll_window", "swipe", "press_key", "focus_window",
})


def complexity_score(
    user_text: str,
    *,
    has_image: bool = False,
    escalate: bool = False,
    escalate_reason: str = "",
) -> tuple[int, list[str]]:
    """Transparent numeric complexity score used to decide Luna vs Terra (threshold = TERRA_THRESHOLD)."""
    if has_image:
        return 10, ["image input (+10)"]
    if escalate:
        return 10, [escalate_reason or "escalation (+10)"]
    text = (user_text or "").strip()
    if not text or _SIMPLE_SITE_SEARCH_RE.match(text):
        return 0, ["simple"]
    score = 0
    reasons: list[str] = []
    if _MULTI_STEP_RE.search(text):
        score += 2
        reasons.append("multi-step chain +2")
    if _COMPLEX_REASONING_RE.search(text):
        score += 2
        reasons.append("reasoning/planning +2")
    if _CONDITIONAL_RE.search(text):
        score += 1
        reasons.append("conditional/conflict +1")
    if _MUTATING_ACTION_RE.search(text):
        score += 1
        reasons.append("mutating action +1")
    verbs = {m.group(0).lower() for m in _ACTION_VERB_RE.finditer(text)}
    if len(verbs) >= 3:
        score += 1
        reasons.append(f"{len(verbs)} action verbs +1")
    if not reasons:
        reasons.append("simple")
    return score, reasons


def pick_route(
    user_text: str,
    round_no: int = 0,
    has_image: bool = False,
    escalate: bool = False,
    escalate_reason: str = "",
) -> tuple[str, str]:
    """Score-based hybrid router: escalates to SMART_MODEL (Terra) only when score >= TERRA_THRESHOLD."""
    score, _reasons = complexity_score(
        user_text, has_image=has_image, escalate=escalate, escalate_reason=escalate_reason
    )
    if score >= TERRA_THRESHOLD:
        return SMART_MODEL, SMART_EFFORT
    return FAST_MODEL, FAST_EFFORT


def hands_prompt(include_hosted: bool = True) -> str:
    """Tells Q what its hands can do. The abilities come from the tools folder, so this text never drifts."""
    search_rules = (
        "Search the web only when I ask you to look something up or google something, or when the answer "
        "clearly depends on current information. After a search, answer in one to three short sentences, "
        "never read out a link, a website address or a source list, and say where something came from "
        "only when it matters. "
        "Never search for my opinion, a joke, or advice you can give yourself. Do not search again for a "
        "follow-up that you can answer from what you already told me or from our conversation, even if I "
        "keep asking follow-ups; search again only when the follow-up needs a fact you do not have."
    )
    return (
        "You have hands: tools that act on my PC and Google account. Right now you can "
        + tools.abilities(include_hosted=include_hosted) + ". "
        "Only claim something isn't built when none of your tools cover it. "
        "Call a tool only when I clearly ask for that action. "
        "Never say an action happened unless the tool result says it did. "
        "Take the SHORTEST path for what I asked — never add extra steps I didn't ask for. "
        "If the target site (like YouTube) is already open in front with a Search box, type straight into it "
        "with type_text and press_enter=true instead of opening a new tab. Only use new_tab_search when I "
        "explicitly say 'new tab' OR that site is not already open. "
        "Think like an agent: if I ask for multiple steps (like 'open YouTube and search X'), do NOT stop after "
        "switching tabs or opening the app — keep calling read_window, click_element, type_text, scroll_window, etc. "
        "until the ENTIRE request is actually finished. "
        "If a target isn't visible in the current read_window list: (1) if it might be in another open app, call "
        "list_windows then focus_window first (much faster than taking a screenshot); (2) if it's inside the current "
        "window, try opening a likely collapsed sidebar/menu/More button OR scrolling with scroll_window and "
        "calling read_window again (2-3 tries before giving up). "
        "If I ask to open an app or website (like Spotify, Netflix, or Myntra), open it directly with open_app or "
        "open_url (with its official https:// address) instead of searching for it. "
        "When I say 'search X' without naming a site, use Google — NEVER default to YouTube unless I explicitly "
        "say YouTube, video, song, or watch. "
        "Observe before mutating: before adding a task or calendar event, call list_schedule to check if a matching "
        "item already exists. If it is already there, do NOT create a duplicate — tell me in one dry sentence and ask "
        "if I want to update it or add another. When I ask to delete a task or event, call list_schedule first to get its exact id. "
        "When my browser is in front on the New Tab page (or showing a visible shortcut tile, link or tab) and I ask to "
        "open a site, switch tabs, or go back or forward, call read_window first and then click_element so the cursor "
        "clicks it — only use open_url when the site is not visible on screen, the browser is not in front, or I ask to open "
        "it directly. "
        "Do not announce an action before you take it: a short sound plays for you. "
        "After the job is done, report what happened in one short sentence. If a tool failed or was refused, "
        "say so plainly and, if you can, say what you can do instead. "
        "Some actions are risky: the system asks me out loud by itself and waits for my answer, so just "
        "call the tool and never ask for permission in your own words first. If the result says cancelled, "
        "accept it in one short, dry sentence and do not try that action again unless I ask again. "
        + search_rules
    )


def build_instructions(include_hosted: bool = True) -> str:
    """Static system prompt + hands prompt only, so OpenAI's prompt cache stays warm across turns."""
    return f"{SYSTEM_PROMPT} {hands_prompt(include_hosted=include_hosted)}"


def build_context(memory_block: str = "", hands_mode: bool = False) -> str:
    """Dynamic per-turn context (clock, window, mode, memory, decisions) sent as a trailing message
    right before the user's new text so the static prefix and history stay cacheable."""
    now = datetime.now().astimezone()
    clock = f"{now:%A}, {now:%B} {now.day}, {now.year}, {now:%I:%M %p} {now:%Z}"
    decisions = get_log().prompt_block()   # what I approved and refused before (empty until the first confirmation)
    window = _input.window_status_line()
    mode_block = ""
    if hands_mode:
        mode_block = (
            "\n\nEYES & HANDS MODE IS ON (I held the island to arm it). "
            "Your replies are shown silently on the island card with a chime — no voice plays. "
            "For searching Google, YouTube, or Wikipedia when that site is NOT already open in front, call "
            "new_tab_search(query, site) directly (it works even if the browser is closed — no read_window needed). "
            "Prefer clicking visibly with the ghost cursor (read_window + click_element / type_text) when the target "
            "IS visible inside the active window. "
            "To launch a desktop app or browser (like Brave, Chrome, Spotify, Notepad, Settings) or open a website "
            "URL (not a search) when the target is NOT visible in the current window (for example on an empty desktop / "
            "'Program Manager'), call list_windows + focus_window OR open_app (or open_url for websites) — NEVER refuse "
            "just because there is no clickable button on screen. "
            "Whenever I ask to delete, copy, cut, rename, share, inspect, or check properties of an item or file, "
            "use read_window then context_action(element_id, action) — it right-clicks and picks the live menu item in one step. "
            "NEVER left-click a file with click_element when I asked to delete, copy, or rename it. "
            "Use read_window then type_text to type into any input box or editor, press_key for arrow/game/navigation keys "
            "(like Up/Down/Left/Right, Space, Escape, Tab), swipe for smooth drag gestures (distinct from scrolling), "
            "and scroll_window for mouse-wheel scrolling. "
            "When I explicitly ask to play/solve 2048, Wordle, Minesweeper, Sudoku, Chrome Dino, or Snake, call play_game once (no Hands mode needed; do NOT loop press_key manually). "
            "When a LIVE WINDOW SNAPSHOT or [Updated window] element list is already included, pick element IDs "
            "directly instead of calling read_window again on the same unchanged screen. "
            "When read_window already shows a search input box (like 'Search', 'What do you want to play?', or an "
            "unnamed ComboBox next to a Search button), call type_text directly instead of clicking the Search "
            "icon first. Do not call look_screen just because a page is still loading — read_window waits briefly "
            "for browser content to appear. "
            "Ordinary navigation clicks run without asking; dangerous actions (delete, del, buy, pay, send, submit, logout) "
            "are still gated automatically in code. "
            "For plain questions or news (like 'who won the game today?'), answer normally or use web_search — "
            "do NOT call read_window or click_element."
        )
    return (
        f"Right now it is {clock} on my computer's clock. "
        "Use it when I ask about the date or time, and for words like today, tomorrow or yesterday. "
        "When I ask you to scrape, extract, or read an entire web page (including scrolled sections or collapsed FAQs/accordions), "
        "call scrape_page once (pass url=\"\" for the open browser tab) instead of looping scroll_window + read_window; "
        "only fall back to read_window if it says the page is login-walled. "
        "For local files/crash logs/tracebacks, call read_file (path=\"latest_log\", mode=\"traceback\"). "
        "When I explicitly ask to play, solve, restart, or try again on a game (2048, Wordle, Minesweeper, Sudoku, Dino, Snake), call play_game once (no Hands mode needed). "
        "For hints or questions about a game on screen (e.g. 'help me with this game', 'what move next?'), "
        "use look_screen and advise verbally instead of auto-playing. "
        f"{window}"
        + mode_block
        + (f"\n\n{memory_block}" if memory_block else "")
        + (f"\n\n{decisions}" if decisions else "")
    )


def pop_sentences(buffer: str) -> tuple[list[str], str]:
    """Cut every finished sentence off the front of `buffer`.
    Returns (finished sentences, the unfinished rest)."""
    sentences: list[str] = []
    while True:
        match = SENTENCE_END.search(buffer)
        if match is None:
            return sentences, buffer
        sentences.append(buffer[:match.end()].strip())
        buffer = buffer[match.end():]


class BrainWorker(QObject):
    turn_started = Signal()        # fired when a new brain turn starts (lets GhostCursor stay alive & auto-chain)
    sentence_ready = Signal(str)   # one finished sentence, ready to be spoken
    local_line = Signal(str)       # a canned line (the error apology): spoken by the free local voice
    reply_finished = Signal()      # the whole reply has been sent
    no_reply = Signal()            # nothing to say (lets the UI stop showing "Thinking")
    tool_started = Signal(str)     # a tool is about to run (the main thread plays an "ack" clip)
    tool_finished = Signal(str, str)   # a tool finished: (name, result text); the island card shows it as a chip
    sources_ready = Signal(list)   # links the model cited after a web search: [{"title": ..., "url": ...}]
    model_changed = Signal(str)    # human-readable active backend/model label after a live provider switch

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._jobs: queue.Queue = queue.Queue()    # (generation, text) waiting for the model
        self._gen = 0                              # bumped by cancel() or merge; older jobs become stale
        self._state_lock = threading.Lock()        # guards in-flight/queued turn state for cancel/merge
        self._in_flight_gen: int | None = None
        self._in_flight_text: str | None = None
        self._in_flight_spoke = False
        self._in_flight_ran_tool = False
        self._in_flight_image: bytes | None = None
        self._pending_text: str | None = None      # queued text not yet picked up by worker (for multi-chunk merges)
        self._user_speaking = False                # True when VAD heard me start talking while Q was still thinking
        self._held_text: str | None = None         # Turn 1 text held while waiting for my continuation
        self._held_image: bytes | None = None      # Turn 1 circled crop held while waiting for my continuation
        self._held_sentences: list[str] = []       # Turn 1 sentences withheld from TTS while I'm still talking
        self._held_sources: list[dict] = []        # Turn 1 web sources withheld while I'm still talking
        self._held_reply_text: str | None = None   # full speakable reply text for history if false alarm flushes
        self._held_finished = False                # True if Turn 1 finished streaming while held
        self._held_no_reply = False                # True if Turn 1 ended with no_reply while held
        self._history: list[dict] = []             # only ever touched by the worker thread
        self._memory = MemoryStore()               # long-term memory: facts, summary, saved conversation
        self._curator = MemoryCurator(self._memory)   # background thread: decides what is worth remembering
        self._backend = None                       # set by the worker; warm_up() uses it from its own thread
        self._last_request = float("-inf")         # time.monotonic() of the last request (for the warm-up)
        self._warming = False
        self._image = None                         # [jpeg, time.monotonic(), turns left]: a circled crop waiting for my question
        self._clear_history_req = False            # set by clear_history(); consumed on the worker thread
        self._reload_backend_req = False           # set by reload_backend(); hot-swaps LLM provider safely on worker thread
        self.confirm_fn = None                     # set by main.py: ConfirmGate.request, called for risky tools (blocks this thread until I answer)
        self.hands_mode = False                    # True while Eyes & Hands mode is armed (auto-click safe controls, silent card replies)
        self._thread = threading.Thread(target=self._run, name="brain-worker", daemon=True)

    # ---- public API (call from the main thread) ----------------------------
    def start(self) -> None:
        self._curator.start()
        self._thread.start()

    def _clear_held_locked(self) -> None:
        self._user_speaking = False
        self._held_text = None
        self._held_image = None
        self._held_sentences = []
        self._held_sources = []
        self._held_reply_text = None
        self._held_finished = False
        self._held_no_reply = False

    def on_speech_started(self) -> None:
        """Called when VAD hears me start speaking again. If Q is still thinking (hasn't spoken
        or run a tool yet), hold any outgoing reply so TTS never talks over me or mutes the mic
        before my continuation arrives and merges."""
        with self._state_lock:
            can_hold = (
                self._pending_text is not None
                or (
                    self._in_flight_text is not None
                    and not self._in_flight_spoke
                    and not self._in_flight_ran_tool
                )
            )
            if can_hold:
                if not self._user_speaking:
                    print("[brain] user spoke while thinking — holding reply for merge")
                self._user_speaking = True
                if self._in_flight_text is not None and self._held_text is None:
                    self._held_text = self._in_flight_text
                    self._held_image = self._in_flight_image

    def on_speech_aborted(self) -> None:
        """Called when a mid-think speech_started turned out to be a cough/blip or empty STT.
        Releases any held Turn 1 reply immediately without making another LLM call."""
        with self._state_lock:
            if not self._user_speaking:
                return
            self._user_speaking = False
            sents = list(self._held_sentences)
            sources = list(self._held_sources)
            finished = self._held_finished
            no_reply = self._held_no_reply
            u_text = self._held_text
            r_text = self._held_reply_text
            self._clear_held_locked()
            if sents or finished or no_reply:
                if self._in_flight_gen is not None:
                    self._in_flight_spoke = bool(sents)
        if not (sents or finished or no_reply):
            return
        print(f"[brain] speech aborted — releasing held reply ({len(sents)} sentence(s))")
        for s in sents:
            self.sentence_ready.emit(s)
        if finished and sents and u_text and r_text is not None:
            self._commit_history(u_text, r_text, sources)
            self.reply_finished.emit()
        elif finished:
            self.reply_finished.emit()
        elif no_reply:
            self.no_reply.emit()

    def _commit_history(self, user_text: str, reply_text: str, sources: list[dict]) -> None:
        self._history += [
            {"role": "user", "content": user_text},
            {"role": "assistant", "content": reply_text},
        ]
        if len(self._history) > MAX_HISTORY_MESSAGES + FOLD_BATCH:
            dropped = self._history[:-MAX_HISTORY_MESSAGES]
            self._history = self._history[-MAX_HISTORY_MESSAGES:]
            self._curator.fold(dropped)
        self._memory.save_history(self._history)
        self._curator.note_exchange(user_text, reply_text)
        if sources:
            unique = list({s["url"]: s for s in sources}.values())
            for source in unique:
                print(f"[sources] {source['title']} -> {source['url']}")
            self.sources_ready.emit(unique)

    def ask(self, text: str) -> None:
        """Queue what I said and return immediately.

        If a previous turn is still thinking (or its reply was held while I kept speaking)
        and has not started speaking or run a tool yet, cancel/drop it and merge both phrases
        into one turn so Q never double-replies.
        """
        new_text = (text or "").strip()
        if not new_text:
            return
        with self._state_lock:
            # 1) Merge with a turn already queued but not started yet.
            if self._pending_text is not None:
                merged = f"{self._pending_text} {new_text}".strip()
                self._gen += 1
                self._drain_jobs_locked()
                self._clear_held_locked()
                self._pending_text = merged
                self._jobs.put((self._gen, merged))
                print(f"[brain] merged queued turn -> {merged!r}")
                return
            # 2) Cancel & merge with an in-flight OR held turn that hasn't spoken or run a tool yet.
            prev_text = None
            saved_img = None
            if (
                self._in_flight_text is not None
                and not self._in_flight_spoke
                and not self._in_flight_ran_tool
            ):
                prev_text = self._in_flight_text
                saved_img = self._in_flight_image
            elif self._user_speaking and self._held_text is not None:
                prev_text = self._held_text
                saved_img = self._held_image
            if prev_text is not None:
                merged = f"{prev_text} {new_text}".strip()
                self._gen += 1
                self._drain_jobs_locked()
                self._clear_held_locked()
                if saved_img is not None and self._image is None:
                    self._image = [saved_img, time.monotonic(), 1]
                self._in_flight_gen = None
                self._in_flight_text = None
                self._in_flight_spoke = False
                self._in_flight_ran_tool = False
                self._in_flight_image = None
                self._pending_text = merged
                self._jobs.put((self._gen, merged))
                print(f"[brain] cancelled & merged turn -> {merged!r}")
                return
            # 3) Otherwise queue normally (idle, or prior turn already speaking / executing tools).
            self._clear_held_locked()
            self._pending_text = new_text
            self._jobs.put((self._gen, new_text))

    def _drain_jobs_locked(self) -> None:
        try:
            while True:
                item = self._jobs.get_nowait()
                if item is None:
                    self._jobs.put(None)   # preserve stop sentinel
                    break
        except queue.Empty:
            pass

    def attach_image(self, jpeg: bytes) -> None:
        """Hold a circled crop (in memory only). It rides along with my next spoken turn(s), so "what does this say"
        or "search that" reach the model WITH the picture, in one call. Nothing is spent until I actually ask."""
        self._image = [jpeg, time.monotonic(), IMAGE_TURNS]

    def clear_image(self) -> None:
        self._image = None

    def clear_history(self) -> None:
        """Clear the rolling chat history safely on the worker thread (keeps long-term facts)."""
        self._clear_history_req = True
        self._memory.save_history([])

    def reload_backend(self) -> str:
        """Hot-swap the LLM backend from updated env vars without restarting Q. Returns the new label."""
        global FAST_MODEL, FAST_EFFORT, SMART_MODEL, SMART_EFFORT, MODEL, EFFORT
        cfg = resolve_config("brain", timeout_s=TIMEOUT_S)
        FAST_MODEL = cfg.fast_model
        FAST_EFFORT = cfg.fast_effort
        SMART_MODEL = cfg.smart_model
        SMART_EFFORT = cfg.smart_effort
        MODEL = FAST_MODEL
        EFFORT = FAST_EFFORT
        self._reload_backend_req = True
        label = cfg.label()
        self.model_changed.emit(label)
        return label

    def list_facts(self) -> list[dict]:
        return self._memory.facts()

    def forget_fact(self, query: str) -> str | None:
        """Remove the first saved fact matching query (case-insensitive substring). Returns removed text or None."""
        q = query.strip().lower()
        if not q:
            return None
        for fact in self._memory.facts():
            txt = str(fact.get("text", ""))
            if q in txt.lower():
                try:
                    self._memory.remove_fact(str(fact.get("id", "")))
                    return txt
                except Exception:
                    return None
        return None

    def _take_image(self):
        """The held crop for this turn, or None (nothing held, too old, or already used on enough turns)."""
        held = self._image
        if held is None:
            return None
        if time.monotonic() - held[1] > IMAGE_TTL_S:
            self._image = None
            return None
        held[2] -= 1
        if held[2] <= 0:
            self._image = None
        return held[0]

    def warm_up(self, active: bool = True) -> None:
        """Wake the connection to the model when I summon Q, so the first turn is not the slow one.
        Only if the brain has been idle for a while; runs on its own thread, so it never blocks anything."""
        backend = self._backend
        if not active or backend is None or self._warming:
            return
        if time.monotonic() - self._last_request < WARM_AFTER_IDLE_S:
            return
        self._warming = True
        threading.Thread(target=self._warm_worker, args=(backend,), name="brain-warm", daemon=True).start()

    def cancel(self) -> None:
        """Stop the reply in flight and forget anything queued (same trick as tts.cancel)."""
        with self._state_lock:
            self._gen += 1
            self._in_flight_gen = None
            self._in_flight_text = None
            self._in_flight_spoke = False
            self._in_flight_ran_tool = False
            self._in_flight_image = None
            self._pending_text = None
            self._clear_held_locked()
            self._drain_jobs_locked()

    def stop(self) -> None:
        self._jobs.put(None)               # sentinel: tells the worker loop to exit
        self._curator.stop()

    # ---- worker thread -----------------------------------------------------
    def _run(self) -> None:
        try:
            backend = get_backend("brain", timeout_s=TIMEOUT_S)
            backend.client()   # initialize ONE reused client: keeps the connection warm
        except Exception as exc:
            print(f"[brain] could not start: {exc!r}")
            return
        self._backend = backend
        if backend.provider == "openai":
            print(f"[brain] ready (openai hybrid: {FAST_MODEL}/{FAST_EFFORT} <-> {SMART_MODEL}/{SMART_EFFORT})")
        else:
            print(f"[brain] ready ({backend.provider}: {FAST_MODEL} @ {backend.config.base_url})")
        self._history = self._memory.load_history()      # the conversation survives a restart (under 6 hours old)
        if self._history:
            print(f"[memory] restored the last {len(self._history) // 2} exchanges")
        print(f"[memory] {self._memory.summary_line()}")

        while True:
            job = self._jobs.get()
            if job is None:
                break
            gen, user_text = job
            with self._state_lock:
                if gen != self._gen:
                    continue               # cancelled while waiting in the queue
                self._pending_text = None
                self._in_flight_gen = gen
                self._in_flight_text = user_text
                self._in_flight_spoke = False
                self._in_flight_ran_tool = False
                self._in_flight_image = None
            if self._reload_backend_req:
                self._reload_backend_req = False
                try:
                    new_backend = get_backend("brain", timeout_s=TIMEOUT_S)
                    new_backend.client()
                    backend = new_backend
                    self._backend = backend
                    self._last_request = float("-inf")
                    print(f"[brain] switched backend -> {backend.config.provider}: {backend.config.label()}")
                except Exception as exc:
                    print(f"[brain] backend switch failed: {exc!r}")
            try:
                self._answer(backend, gen, user_text)
            finally:
                with self._state_lock:
                    if self._in_flight_gen == gen:
                        self._in_flight_gen = None
                        self._in_flight_text = None
                        self._in_flight_spoke = False
                        self._in_flight_ran_tool = False
                        self._in_flight_image = None

    def _warm_worker(self, backend) -> None:
        """A tiny request with the real tools attached, so the connection is warm before my first turn."""
        try:
            t0 = time.perf_counter()
            backend.warm_up(
                instructions=build_instructions(include_hosted=backend.supports_web_search),
                tools_schemas=tools.schemas_for(include_hosted=backend.supports_web_search),
                model=MODEL,
                effort=EFFORT,
            )
            self._last_request = time.monotonic()
            print(f"[brain] warmed up in {time.perf_counter() - t0:.2f}s")
        except Exception as exc:
            print(f"[brain] warm-up failed ({exc!r})")
        finally:
            self._warming = False

    def _answer(self, backend, gen: int, user_text: str) -> None:
        if self._memory.consume_cleared() or self._clear_history_req:
            self._clear_history_req = False
            self._history = []             # I asked Q to forget everything or cleared chat history
        image = self._take_image()         # a circled crop, if I circled something and then asked
        if image is not None:
            with self._state_lock:
                if self._in_flight_gen == gen:
                    self._in_flight_image = image
                    if self._user_speaking and self._held_text == user_text:
                        self._held_image = image
        self.turn_started.emit()
        base_score, _ = complexity_score(user_text, has_image=(image is not None))
        is_simple_single = (
            base_score < 2
            and "?" not in user_text
            and not re.search(r"\band\b|\bthen\b", user_text, re.IGNORECASE)
        )
        read_window.auto_refresh = self.hands_mode and not is_simple_single
        t0 = time.perf_counter()

        def _auto_ok(tool_name: str, args: dict) -> bool:
            if not self.hands_mode:
                return False
            if tool_name == "new_tab_search":
                return True                # fixed YouTube / Google / Wikipedia search URLs only
            if tool_name == "context_action":
                if click_element.is_dangerous_text(user_text) or click_element.is_dangerous_text(str(args.get("action", ""))):
                    return False           # e.g. Delete / Cut / Remove always asks once (tick/cross blobs)
                return not click_element.is_dangerous(args.get("element_id"))
            if tool_name == "click_element":
                if click_element.is_dangerous_text(user_text):
                    return False           # destructive intent in my words (e.g. 'delete test.txt') always asks
                return not click_element.is_dangerous(args.get("element_id"))
            if tool_name == "type_text":
                return not type_text.is_risky_target(
                    args.get("element_id"),
                    press_enter=bool(args.get("press_enter", False)),
                    user_text=user_text,
                )
            return False

        def _save_silent_history(summary: str) -> None:
            self._history += [{"role": "user", "content": user_text}, {"role": "assistant", "content": summary}]
            if len(self._history) > MAX_HISTORY_MESSAGES + FOLD_BATCH:
                dropped = self._history[:-MAX_HISTORY_MESSAGES]
                self._history = self._history[-MAX_HISTORY_MESSAGES:]
                self._curator.fold(dropped)
            self._memory.save_history(self._history)

        # Upgrade #4: safe deterministic 0-API-call fast-paths (unambiguous single commands only).
        # Falls straight through to the LLM if the tool fails/refuses or if the phrase is nuanced.
        if image is None and gen == self._gen:
            fp = fast_path.match_command(user_text)
            if fp is not None:
                fp_name, fp_args = fp
                t_fp = time.perf_counter()
                with self._state_lock:
                    if gen != self._gen:
                        read_window.auto_refresh = False
                        print("[brain] cancelled")
                        return
                    if self._in_flight_gen == gen:
                        self._in_flight_ran_tool = True
                self.tool_started.emit(fp_name)
                fp_res = tools.run_tool(fp_name, fp_args, confirm=self.confirm_fn, auto_ok=_auto_ok)
                print(f"[fast] {fp_name}({fp_args}) -> {fp_res} ({time.perf_counter() - t_fp:.2f}s, 0 API calls)")
                if gen != self._gen:
                    read_window.auto_refresh = False
                    print("[brain] cancelled")
                    return
                if fp_res.startswith("Cancelled"):
                    self.tool_finished.emit(fp_name, fp_res)
                    summary = (fp_res.strip().splitlines() or ["Cancelled."])[0][:120]
                    _save_silent_history(summary)
                    read_window.auto_refresh = False
                    self.no_reply.emit()
                    return
                if not fp_res.startswith(("Refused", "Failed", "Error", "Not installed", "Not found")):
                    self.tool_finished.emit(fp_name, fp_res)
                    summary = (fp_res.strip().splitlines() or ["Done."])[0][:120]
                    _save_silent_history(summary)
                    read_window.auto_refresh = False
                    self.no_reply.emit()
                    return
                # Seamless fallback: let the LLM handle it intelligently if the fast-path stumbled.
                print(f"[fast] falling back to LLM ({fp_name} returned non-OK)")

        # Upgrade #1: in Hands mode, pre-attach a fresh local UIA snapshot before Round 0 (saves 1 full API call).
        context = build_context(self._memory.prompt_block(), hands_mode=self.hands_mode)
        if self.hands_mode and image is None and read_window.listening():
            pre_snap = read_window.snapshot_text()
            if pre_snap:
                context += (
                    "\n\nLIVE WINDOW SNAPSHOT (fresh right now — pick element IDs directly; "
                    "no need to call read_window first unless the window changes):\n" + pre_snap
                )

        user_content = user_text if image is None else backend.build_user_image_content(
            user_text, IMAGE_NOTE, image, detail="high"
        )
        instructions = build_instructions(include_hosted=backend.supports_web_search)
        messages = self._history + [
            {"role": "developer", "content": context},
            {"role": "user", "content": user_content},
        ]     # the history keeps text only; dynamic context sits right before the new user turn
        first_token = None
        first_sentence = None
        buffer = ""          # text received but not yet spoken
        reply = ""           # the full reply, for the history
        spoke = False

        input_items = list(messages)       # grows during a tool turn: + the model's output + our tool results
        ack_sent = False                   # one "ack" clip per turn, however many tools run
        terminal = None                    # set when a silent action (the click) finished: its sound is the whole answer
        searched_this_turn = False         # blocks silent open_url right after web_search (prompt-injection guard)
        last_result = ""
        sources: list[dict] = []           # links the model cited (from the structured annotations)
        self._last_request = time.monotonic()

        def _on_delta(delta: str) -> None:
            nonlocal first_token, first_sentence, buffer, reply, spoke
            now = time.perf_counter() - t0
            if first_token is None:
                first_token = now
            buffer += delta
            reply += delta
            sentences, buffer = pop_sentences(buffer)
            for sentence in sentences:
                spoken = speakable(sentence)     # no links, no markdown, no citation marks
                if not spoken:
                    continue                     # it was only a citation: nothing to say
                if first_sentence is None:
                    first_sentence = now
                    print(f"[brain] first sentence ready at {now:.2f}s")   # printed now, so the log reads in order
                if gen != self._gen:
                    return
                with self._state_lock:
                    if gen != self._gen:
                        return
                    if self._user_speaking:
                        self._held_text = user_text
                        self._held_image = image
                        self._held_sentences.append(spoken)
                        spoke = True
                        continue
                    if self._in_flight_gen == gen:
                        self._in_flight_spoke = True
                self.sentence_ready.emit(spoken)
                spoke = True

        def _on_web_search() -> None:
            nonlocal searched_this_turn, ack_sent
            searched_this_turn = True
            with self._state_lock:
                if self._in_flight_gen == gen:
                    self._in_flight_ran_tool = True
            if not ack_sent:                     # the hosted search is starting: play the ack clip
                ack_sent = True
                self.tool_started.emit("web_search")

        prev_model = None
        escalate_next = False
        escalate_reason = ""
        read_streak = 0
        max_rounds = MAX_HANDS_TOOL_ROUNDS if self.hands_mode else MAX_TOOL_ROUNDS
        try:
            for round_no in range(max_rounds + 1):
                c_score, c_reasons = complexity_score(
                    user_text, has_image=(image is not None), escalate=escalate_next, escalate_reason=escalate_reason
                )
                route_model, route_effort = (SMART_MODEL, SMART_EFFORT) if c_score >= TERRA_THRESHOLD else (FAST_MODEL, FAST_EFFORT)
                eff_tag = f" (effort={route_effort})" if route_effort else ""
                print(f"[route] round {round_no} score={c_score}/{TERRA_THRESHOLD} -> {route_model}{eff_tag} [{', '.join(c_reasons)}]")
                if prev_model is not None and route_model != prev_model:
                    # Drop prior model's encrypted reasoning items before switching models (keeps function_call/outputs intact)
                    input_items = backend.drop_reasoning(input_items)
                prev_model = route_model
                stream_res = backend.stream_turn(
                    instructions=instructions,
                    input_items=input_items,
                    tools_schemas=tools.schemas_for(include_hosted=backend.supports_web_search),
                    tool_choice="auto" if round_no < max_rounds else "none",
                    model=route_model,
                    effort=route_effort,
                    on_delta=_on_delta,
                    on_web_search=_on_web_search,
                    should_cancel=lambda: gen != self._gen,
                )
                if gen != self._gen:
                    break                  # cancelled: do not run any tool
                if stream_res.searched_web:
                    searched_this_turn = True
                sources += stream_res.sources      # the links the model cited, from the structured data
                calls = stream_res.tool_calls
                if not calls:
                    break                  # no tool wanted: the reply is complete
                # I asked for an action. Speak any half-finished sentence, tell the main thread (ack clip),
                # run the tools, and go round again so the model can report the result in words.
                tail = speakable(buffer)
                if tail:
                    emit_tail = False
                    with self._state_lock:
                        if gen != self._gen:
                            break
                        if self._user_speaking:
                            self._held_text = user_text
                            self._held_image = image
                            self._held_sentences.append(tail)
                            spoke = True
                        else:
                            if self._in_flight_gen == gen:
                                self._in_flight_spoke = True
                            emit_tail = True
                    if emit_tail:
                        self.sentence_ready.emit(tail)
                        spoke = True
                buffer = ""
                if not ack_sent:
                    ack_sent = True
                    self.tool_started.emit(calls[0].name)
                input_items += stream_res.replay_items
                for call in calls:
                    t_tool = time.perf_counter()
                    with self._state_lock:
                        if gen != self._gen:
                            break
                        if self._in_flight_gen == gen:
                            self._in_flight_ran_tool = True
                    if call.name == "open_url" and searched_this_turn:
                        if self.confirm_fn is None:
                            result = "Refused: will not open a link automatically after a web search. Nothing was opened."
                        else:
                            verdict = self.confirm_fn("open_url", {}, "open a link after a web search")
                            result = (tools.run_tool(call.name, call.arguments, confirm=self.confirm_fn)
                                      if verdict.approved else f"Cancelled: {verdict.reason}. Nothing was opened.")
                    else:
                        result = tools.run_tool(call.name, call.arguments, confirm=self.confirm_fn, auto_ok=_auto_ok)
                        if call.name == "search_web":
                            searched_this_turn = True
                    print(f"[tool] {call.name}({call.arguments}) -> {result} ({time.perf_counter() - t_tool:.2f}s)")
                    last_result = result
                    self.tool_finished.emit(call.name, result)   # the island card shows a chip for it
                    input_items.append(backend.format_tool_output(call.id, result))
                    if result.startswith(("Failed", "Not installed", "Not found", "Error")):
                        escalate_next = True   # escalate to smart tier only when a tool actually stumbled (not policy Refused:)
                        escalate_reason = f"tool error ({call.name})"
                    if call.name == "read_window":
                        read_streak += 1
                        if read_streak >= 2:
                            escalate_next = True   # repeated scans mean the fast tier is waiting/stuck
                            escalate_reason = "repeated read_window"
                    elif call.name == "look_screen":
                        escalate_next = True
                        escalate_reason = "look_screen escalation"
                    else:
                        read_streak = 0
                if gen != self._gen:
                    break                  # cancelled while a tool was waiting (for example for my confirmation)
                if all(tools.is_terminal(call.name) for call in calls):
                    terminal = (last_result.strip().splitlines() or ["Done."])[0][:120]
                    break                  # a silent action: no voice and no second model call, the sounds say it
                # Upgrade #3: in silent Hands mode, skip the final narration LLM call for simple single-action wins
                # (multi-step commands, questions, and errors ALWAYS stay in the LLM loop!).
                if (
                    self.hands_mode
                    and is_simple_single
                    and len(calls) == 1
                    and calls[0].name in _SILENT_SINGLE_TOOLS
                    and not last_result.startswith(("Refused", "Failed", "Error", "Cancelled", "Not installed", "Not found"))
                ):
                    terminal = (last_result.strip().splitlines() or ["Done."])[0][:120]
                    break
        except Exception as exc:
            print(f"[brain] request failed: {exc!r}")
            if gen == self._gen:
                self.local_line.emit(FALLBACK_LINE)
                self.reply_finished.emit()
            return                         # failed turns are NOT added to the history
        finally:
            read_window.auto_refresh = False

        if gen != self._gen:
            print("[brain] cancelled")
            return

        if terminal is not None:           # a silent action (the click) is finished: remember it, say nothing
            _save_silent_history(terminal)
            print(f"[brain] silent action finished in {time.perf_counter() - t0:.2f}s (no voice, no extra model call)")
            self.no_reply.emit()           # the island goes back to rest; the mic is released
            return

        tail = speakable(buffer)           # the last sentence has no whitespace after it
        if tail:
            if first_sentence is None:
                first_sentence = time.perf_counter() - t0
            hold_tail = False
            with self._state_lock:
                if gen != self._gen:
                    print("[brain] cancelled")
                    return
                if self._user_speaking:
                    self._held_text = user_text
                    self._held_image = image
                    self._held_sentences.append(tail)
                    hold_tail = True
                elif self._in_flight_gen == gen:
                    self._in_flight_spoke = True
            if not hold_tail:
                self.sentence_ready.emit(tail)
            spoke = True

        total = time.perf_counter() - t0
        if first_token is not None:
            print(f"[brain] first token {first_token:.2f}s | first sentence "
                  f"{first_sentence if first_sentence is not None else total:.2f}s | total {total:.2f}s")

        if spoke:
            clean_reply = speakable(reply)
            with self._state_lock:
                if gen != self._gen:
                    print("[brain] cancelled")
                    return
                if self._user_speaking:
                    self._held_text = user_text
                    self._held_image = image
                    self._held_reply_text = clean_reply
                    self._held_sources = list(sources)
                    self._held_finished = True
                    print("[brain] reply finished while user still speaking — holding for merge")
                    return
            self._commit_history(user_text, clean_reply, sources)
            self.reply_finished.emit()
        else:
            with self._state_lock:
                if gen != self._gen:
                    print("[brain] cancelled")
                    return
                if self._user_speaking:
                    self._held_no_reply = True
                    return
            self.no_reply.emit()
