"""Turn manager: decides when I have actually finished my turn.

The VAD only knows "there was silence". This sits between Whisper and the brain
and decides what to do with each transcript:

  * the thought sounds finished   -> send it to the brain right away
  * it sounds cut off ("and...")  -> wait for more, and MERGE the next chunk into the same turn
  * nothing more comes            -> after MAX_WAIT_S, send what we have anyway

It lives on the main thread. The worker threads reach it through Signals (queued
connections), and it uses a QTimer for the hard cap, so no locks are needed.

is_complete() is the one swappable judge. Version 1 uses cheap rules; a later
version can ask an LLM instead without touching anything else in this file.
"""

import re

from PySide6.QtCore import QObject, QTimer, Signal

# ---- Tunables: play with these ------------------------------------------
MAX_WAIT_S = 3.5   # after a chunk that is clearly cut off ("and...", "the"), wait this long for more before sending anyway
SHORT_WAIT_S = 1.2  # after a chunk that only lacks final punctuation (Whisper often skips the period), wait this long
# A sentence ending on one of these words was almost certainly cut off mid-thought.
INCOMPLETE_ENDINGS = {
    "and", "but", "because", "or", "if", "when", "while", "also",
    "the", "a", "an", "to", "of", "with",
    "um", "uh", "uhm", "er", "erm", "hmm", "like",
}
# --------------------------------------------------------------------------


def is_complete(text: str) -> bool:
    """Version 1: rules. Does this transcript sound like a finished thought?"""
    text = text.strip()
    if not text:
        return False
    if text.endswith(("?", "!")):
        return True                        # a finished question or exclamation
    if text.endswith(("...", "\u2026")):
        return False                       # trailing off
    if not text.endswith("."):
        return False                       # Whisper ends finished thoughts with punctuation
    words = re.findall(r"[a-z']+", text.lower())
    if words and words[-1] in INCOMPLETE_ENDINGS:
        return False                       # "...and." / "...um." means I am not done
    return True


def wait_seconds(text: str) -> float:
    """How long to wait for more speech after is_complete() said no.
    Clearly cut off (trailing off, or ending on 'and', 'the', 'um'...) -> the long wait.
    Otherwise it only lacks final punctuation, which Whisper often leaves off -> the short wait."""
    text = text.strip()
    if text.endswith(("...", "\u2026")):
        return MAX_WAIT_S
    words = re.findall(r"[a-z']+", text.lower())
    if words and words[-1] in INCOMPLETE_ENDINGS:
        return MAX_WAIT_S
    return SHORT_WAIT_S


class TurnManager(QObject):
    turn_ready = Signal(str)               # one complete (possibly merged) turn, for the brain

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._pending = ""                 # transcript pieces of the turn so far
        self._user_speaking = False        # True between speech_started and speech_ended
        # Hooks for the spoken confirmation gate (set in main.py). While Q waits for a yes or no, a short turn is
        # sent at once (no punctuation wait), and the gate gets the turn BEFORE the brain: if it takes it, it is consumed.
        self.interceptor = None            # callable(text) -> bool; True = the gate consumed this turn
        self.short_answer_mode = None      # callable() -> bool; True while Q waits for my yes or no
        self.suspended = False             # True while dictation owns the transcripts: the brain never sees them
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._on_timeout)

    # ---- slots, connected in main.py ---------------------------------------
    def on_speech_started(self) -> None:
        self._user_speaking = True
        self._timer.stop()                 # I am talking again: no hard cap while I speak

    def on_speech_ended(self) -> None:
        self._user_speaking = False        # the transcript of this chunk is on its way

    def on_speech_dropped(self) -> None:
        self._user_speaking = False        # too short to count (click, cough)
        self._decide()

    def on_no_transcript(self) -> None:
        self._decide()                     # Whisper heard nothing: re-check what we already hold

    def on_transcript(self, text: str) -> None:
        if self.suspended:
            return                         # dictation is typing it, not Q
        self._pending = f"{self._pending} {text}".strip()   # merge into the same turn
        self._decide()

    def cancel(self) -> None:
        """Q was dismissed: forget any half-finished turn."""
        self._timer.stop()
        self._pending = ""
        self._user_speaking = False

    # ---- the logic ---------------------------------------------------------
    def _decide(self) -> None:
        if not self._pending:
            return
        if self._user_speaking:
            return                         # I started another chunk: wait for its transcript
        if self.short_answer_mode is not None and self.short_answer_mode() and len(self._pending.split()) <= 6:
            self._flush()                  # Q just asked a yes / no question: do not wait for punctuation
            return
        if is_complete(self._pending):
            self._flush()
        else:
            wait = wait_seconds(self._pending)
            print(f"[turn] sounds unfinished, waiting up to {wait:.1f}s for more")
            self._timer.start(int(wait * 1000))

    def _on_timeout(self) -> None:
        if self._pending and not self._user_speaking:
            print("[turn] nothing more came, sending what we have")
            self._flush()

    def _flush(self) -> None:
        self._timer.stop()
        text, self._pending = self._pending, ""
        print(f"[turn] sending: {text}")
        if self.interceptor is not None and self.interceptor(text):
            return                         # it was my answer to a confirmation question: the brain never sees it
        self.turn_ready.emit(text)
