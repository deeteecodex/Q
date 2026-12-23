"""ptt.py - hold-to-talk for dictation (the Wispr Flow way).

While dictation mode is on (the island's mic button), I HOLD the key (PTT_KEY in dictation.py, Right Ctrl) and speak.
The mic keeps the audio from just before the press (the pre-roll) and everything while the key is down, plus a short tail
after I let go. On release the WHOLE recording goes to Whisper in one pass, together with the text I already dictated as
context. No silence detector decides when I am "done", so a pause to think never ends a sentence, and the cleanup sees
the whole thought at once instead of one chunk per pause.

Threads: pynput listens for the key on its own thread and only emits a Signal; everything else runs on the main thread.
Keystrokes injected by Q itself (the Ctrl+V of the paste) are ignored, so dictating can never trigger itself.

The VAD is switched off during dictation (main.py), so nothing else feeds Whisper while this is on.
"""

import time

from pynput import keyboard
from PySide6.QtCore import QObject, QTimer, Signal

from audio_in import SAMPLE_RATE
from dictation import MAX_HOLD_S, MIN_HOLD_S, PTT_KEY, PTT_TAIL_S

LLKHF_INJECTED = 0x10     # the key event was injected by a program (SendInput), not typed on the keyboard


class PushToTalk(QObject):
    held_changed = Signal(bool)     # True while I am recording (the island's label follows it)
    _key = Signal(bool)             # pynput thread -> main thread: True = key down, False = key up

    def __init__(self, mic, stt, dictation, parent=None) -> None:
        super().__init__(parent)
        self._mic, self._stt, self._dictation = mic, stt, dictation
        self._target = getattr(keyboard.Key, PTT_KEY)
        self._enabled = False       # True while dictation mode is on
        self._holding = False       # key is down and the mic is recording
        self._tail = False          # key is up, but the mic still records the tail
        self._t0 = 0.0              # when the key went down
        self._gen = 0               # bumped on every recording: a stale timer does nothing
        self._down = False          # pynput thread only: swallows the key's auto-repeat
        self._listener = None
        self._key.connect(self._on_key)

    # ---- lifecycle ---------------------------------------------------------------
    def start(self) -> None:
        try:
            try:
                self._listener = keyboard.Listener(on_press=self._press, on_release=self._release,
                                                   win32_event_filter=self._filter)
            except TypeError:       # an older pynput without the filter: still works, it just cannot skip injected keys
                self._listener = keyboard.Listener(on_press=self._press, on_release=self._release)
            self._listener.start()
        except Exception as exc:
            print(f"[ptt] could not listen for the key: {exc!r}")

    def stop(self) -> None:
        if self._listener is not None:
            self._listener.stop()

    def set_enabled(self, on: bool) -> None:
        """Dictation mode on / off. Turning it off while I hold the key throws that recording away."""
        if on == self._enabled:
            return
        self._enabled = on
        if not on:
            was = self._holding
            self._gen += 1
            self._holding = self._tail = False
            self._mic.stop_capture()
            if was:
                self.held_changed.emit(False)

    # ---- pynput thread: only emit a signal --------------------------------------
    @staticmethod
    def _filter(msg, data) -> bool:
        return not (data.flags & LLKHF_INJECTED)       # False = skip keys that Q injected itself

    def _press(self, key) -> None:
        if key == self._target and not self._down:
            self._down = True
            self._key.emit(True)

    def _release(self, key) -> None:
        if key == self._target and self._down:
            self._down = False
            self._key.emit(False)

    # ---- main thread -------------------------------------------------------------
    def _on_key(self, down: bool) -> None:
        if not self._enabled:
            return
        if down:
            if self._tail:
                self._finish(self._gen)                # pressed again during the tail: close the old recording first
            self._begin()
        elif self._holding:
            self._release_now()

    def _begin(self) -> None:
        self._gen += 1
        self._holding = True
        self._t0 = time.perf_counter()
        self._mic.start_capture()
        self.held_changed.emit(True)
        gen = self._gen
        QTimer.singleShot(int(MAX_HOLD_S * 1000), lambda: self._max_hold(gen))

    def _max_hold(self, gen: int) -> None:
        if gen == self._gen and self._holding:
            print(f"[ptt] held for {MAX_HOLD_S:.0f}s: sending it now")
            self._release_now()

    def _release_now(self) -> None:
        self._holding = False
        self._tail = True
        self.held_changed.emit(False)
        gen = self._gen
        QTimer.singleShot(int(PTT_TAIL_S * 1000), lambda: self._finish(gen))

    def _finish(self, gen: int) -> None:
        if gen != self._gen or not self._tail:
            return
        self._tail = False
        audio = self._mic.stop_capture()
        held = time.perf_counter() - self._t0
        if audio is None or not self._dictation.active:
            return
        if held < MIN_HOLD_S:
            print(f"[ptt] held for only {held:.2f}s: ignored")
            return
        print(f"[ptt] {len(audio) / SAMPLE_RATE:.1f}s of audio -> Whisper")
        self._dictation.save_audio(audio)
        self._stt.transcribe(audio, self._dictation.context())
