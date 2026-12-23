"""Pre-recorded reaction clips, and the little timer that decides when to play a "thinking" one.

The clips are made once by make_clips.py and live in data/clips/ as <category>_<number>.wav
(24 kHz, 16-bit mono, the same format the speaker queue plays). Playing one costs nothing.

ClipLibrary  - loads the clips and picks one at random (never the same one twice in a row).
ThinkingCue  - after I finish a turn, if the brain has not started answering after
               THINK_DELAY_S, it asks for a "thinking" clip, so the wait feels shorter.
"""

import datetime
import random
import wave
from pathlib import Path

import numpy as np
from PySide6.QtCore import QObject, QTimer, Signal

CLIPS_DIR = Path(__file__).parent / "data" / "clips"

# The weekday greetings are clips too: data/clips/monday_1.wav ... sunday_1.wav (made by make_greetings.py).
# The category is the English weekday name, so the loader below needs no special case.
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def todays_greeting_category(today: datetime.date | None = None) -> str:
    """Which greeting clip is today's: the English weekday name, read from the PC clock ('monday' ... 'sunday')."""
    return WEEKDAYS[(today or datetime.date.today()).weekday()]

# ---- Tunables: play with these ------------------------------------------
THINK_DELAY_S = 2.7        # how long the brain gets to answer before a "thinking" clip plays
THINK_CLIP_CHANCE = 1.0    # play one on this share of turns (1.0 = every time, 0 = never)
# --------------------------------------------------------------------------


class ClipLibrary:
    def __init__(self) -> None:
        self._clips: dict[str, list[np.ndarray]] = {}
        self._last: dict[str, int] = {}                # index of the clip played last, per category
        for path in sorted(CLIPS_DIR.glob("*.wav")):
            category = path.stem.split("_")[0]
            self._clips.setdefault(category, []).append(self._read(path))

    @staticmethod
    def _read(path: Path) -> np.ndarray:
        with wave.open(str(path), "rb") as wf:
            if wf.getnchannels() != 1 or wf.getsampwidth() != 2 or wf.getframerate() != 24000:
                raise ValueError(f"{path.name} must be 24 kHz 16-bit mono")
            raw = wf.readframes(wf.getnframes())
        return np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0

    def pick(self, category: str) -> np.ndarray | None:
        clips = self._clips.get(category)
        if not clips:
            return None
        choices = [i for i in range(len(clips)) if i != self._last.get(category)] or [0]
        index = random.choice(choices)
        self._last[category] = index
        return clips[index]

    def summary(self) -> str:
        if not self._clips:
            return "no clips found (run make_clips.py once)"
        total = sum(len(v) for v in self._clips.values())
        parts = ", ".join(f"{name} {len(v)}" for name, v in sorted(self._clips.items()))
        return f"{total} clips loaded ({parts})"


class ThinkingCue(QObject):
    """Lives on the main thread. If the brain is slow to start answering, asks for a clip."""

    play_requested = Signal(str)       # the clip category to play

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(lambda: self.play_requested.emit("thinking"))
        self.muted = False

    def on_turn(self, *_) -> None:
        """A finished turn was just handed to the brain: maybe start the countdown."""
        if self.muted:
            return
        if random.random() < THINK_CLIP_CHANCE:
            self._timer.start(int(THINK_DELAY_S * 1000))

    def cancel(self, *_) -> None:
        """The brain answered in time, or Q was dismissed: no clip needed."""
        self._timer.stop()

    def on_tool_started(self, name: str = "", *_) -> None:
        """The brain is about to run a tool: drop the thinking countdown and play an "ack" clip instead.
        A silent tool (the click tool) plays no clip: its sounds and the island do the talking."""
        self._timer.stop()
        if self.muted:
            return
        import tools                   # here, not at the top: clips.py stays importable on its own
        if tools.is_silent(name):
            return
        self.play_requested.emit("ack")


class HereCue(QObject):
    """After a web search the link toast waits for Q's short 'here' clip and sweeps in the moment that clip starts
    playing, so the toast follows the voice, not the brain (which finishes seconds earlier). Main thread only."""

    show_requested = Signal(list)      # the sources to show in the toast

    def __init__(self, tts, parent=None) -> None:
        super().__init__(parent)
        self._tts = tts
        self._pending: list | None = None

    def on_sources(self, sources: list) -> None:
        """The brain cited links: hold them and queue a 'here' clip (it plays after the reply's last sentence)."""
        self._pending = sources
        if not self._tts.play_here():          # no 'here' clips recorded yet: show the toast right away, silently
            self.on_clip_started("here")

    def on_clip_started(self, category: str) -> None:
        if category == "here" and self._pending:
            sources, self._pending = self._pending, None
            self.show_requested.emit(sources)

    def discard(self, *_) -> None:
        """A new turn, or Q was dismissed / paused: the held links are stale."""
        self._pending = None
