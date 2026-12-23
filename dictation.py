"""dictation.py - Flow-style dictation: what I say is put into whatever text box has focus.

How it works:
* The island's third button turns it on. Q is paused (no brain, no voice, no eyes), but the mic, the VAD and Whisper stay
  on. Every finished utterance (after the Whisper hallucination filter) goes into the focused window.
* METHOD "paste" (default): the text goes on the clipboard and Ctrl+V is pressed, then my old clipboard is put back
  (every format it had, once the burst of dictation is over). Why not typing: sending keystrokes faster than a slow app
  (the new Notepad) can read them makes the queued ones all come out as the LAST character sent (a row of "." and
  "ppppp" in 2026-12-11's test). Paste has no such race: four key events per utterance, however long the text.
  METHOD "type" is the old way (unicode keystrokes, paced slowly); keep it only as a fallback.
* The island never takes keyboard focus, so clicking its button does not move my cursor out of the text box.
* The text arrives about one second after each pause (VAD silence + Whisper). A space is put BEFORE every chunk except
  the first of a session, so the last chunk never leaves a trailing space.
* Turning it off, pausing, resuming Q or dismissing Q stops it at once and drops anything still waiting.
* Windows blocks keystrokes into windows that run as administrator (UIPI): the log says so once.
* The dictated text is marked "exclude from clipboard history", so it does not pile up in Win+V (if Windows honours it).

Everything here is free: no API call, no credits.
"""

import ctypes
import queue
import struct
import sys
import threading
import time
import wave
from collections import deque
from ctypes import wintypes
from pathlib import Path

import numpy as np
from PySide6.QtCore import QMimeData, QObject, QTimer, Signal
from PySide6.QtGui import QGuiApplication

from audio_in import SAMPLE_RATE

# ---- Tunables ------------------------------------------------------------
METHOD = "paste"         # "paste" (reliable) or "type" (unicode keystrokes: can garble in slow apps)
PASTE_SETTLE_S = 0.06    # after putting the text on the clipboard, wait this long before pressing Ctrl+V
PASTE_RESTORE_S = 0.35   # after Ctrl+V, wait this long (the app reads the clipboard) before my clipboard comes back
CHUNK_CHARS = 8          # "type" method only: characters per call
CHUNK_PAUSE_S = 0.02     # "type" method only: pause between calls
MAX_CHARS = 2000         # the longest single utterance that gets dictated
CLEAN = True             # Luna tidies each utterance first (fillers, self-corrections, punctuation); False = raw Whisper text
PUSH_TO_TALK = True      # True = HOLD PTT_KEY and speak, the whole recording is sent on release (the Wispr Flow way); False = the old silence-based chunks
PTT_KEY = "ctrl_r"       # a pynput Key name: "ctrl_r", "shift_r", "caps_lock", "f13"... (not Alt: tapping Alt alone opens the menu bar)
PTT_KEY_NAME = "Right Ctrl"   # how the island names it
PTT_TAIL_S = 0.25        # keep recording this long after I let go (the last word is not cut)
MIN_HOLD_S = 0.3         # a shorter hold is an accidental tap and is ignored
MAX_HOLD_S = 60.0        # a hold is sent automatically after this long
SAVE_AUDIO = True        # keep the last KEEP_WAVS recordings in data/dictation_audio/ (to re-test Whisper models on real clips)
KEEP_WAVS = 20
AUDIO_DIR = Path(__file__).parent / "data" / "dictation_audio"
# --------------------------------------------------------------------------

INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
VK_CONTROL = 0x11
VK_V = 0x56
EXCLUDE_FORMAT = 'application/x-qt-windows-mime;value="ExcludeClipboardContentFromMonitorProcessing"'

_user32 = None
if sys.platform == "win32":
    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]

    class _InputUnion(ctypes.Union):      # all three members, so the struct has the size Windows expects
        _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]

    class INPUT(ctypes.Structure):
        _anonymous_ = ("u",)
        _fields_ = [("type", wintypes.DWORD), ("u", _InputUnion)]

    try:
        _user32 = ctypes.WinDLL("user32", use_last_error=True)
        _user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
        _user32.SendInput.restype = wintypes.UINT
    except Exception as exc:
        print(f"[dictate] keyboard input unavailable: {exc}")
        _user32 = None


def press_ctrl_v() -> bool:
    """Press Ctrl+V in the focused window. False = Windows refused (or input is unavailable)."""
    if _user32 is None:
        return False
    events = (INPUT * 4)()
    for ev, (vk, flags) in zip(events, ((VK_CONTROL, 0), (VK_V, 0), (VK_V, KEYEVENTF_KEYUP),
                                         (VK_CONTROL, KEYEVENTF_KEYUP))):
        ev.type = INPUT_KEYBOARD
        ev.ki = KEYBDINPUT(vk, 0, flags, 0, 0)
    return _user32.SendInput(4, events, ctypes.sizeof(INPUT)) == 4


def type_text(text: str, keep_going=lambda: True) -> bool:
    """The old way: unicode keystrokes. False = Windows refused. `keep_going()` is checked between chunks."""
    if _user32 is None:
        return False
    data = text.encode("utf-16-le")
    units = struct.unpack(f"<{len(data) // 2}H", data)       # UTF-16 code units: what SendInput wants
    for start in range(0, len(units), CHUNK_CHARS):
        if not keep_going():
            return True
        part = units[start:start + CHUNK_CHARS]
        events = (INPUT * (2 * len(part)))()
        for i, unit in enumerate(part):
            for j, flags in enumerate((KEYEVENTF_UNICODE, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP)):
                ev = events[2 * i + j]
                ev.type = INPUT_KEYBOARD
                ev.ki = KEYBDINPUT(0, unit, flags, 0, 0)
        if _user32.SendInput(len(events), events, ctypes.sizeof(INPUT)) != len(events):
            return False
        time.sleep(CHUNK_PAUSE_S)
    return True


class Dictation(QObject):
    """Main-thread object. Its slots receive the transcripts. "paste" runs entirely on the main thread (clipboard and
    timers); "type" hands the text to a small worker thread."""

    cleaned = Signal(int, str)           # (session, text) from the cleaner thread, delivered on the main thread

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.active = False
        self._gen = 0                    # bumped on every on / off: work from an old session is dropped
        self._typed_any = False          # has this session dictated something yet (decides the leading space)
        self._warned = False
        self._dictated = ""              # the text dictated this session (the tail is context for Whisper)
        # paste method
        self._pending: deque = deque()   # texts waiting for their turn
        self._busy = False               # one paste is in flight (clipboard set, Ctrl+V not yet done + restored)
        self._in_burst = False           # my clipboard is saved and still to be put back
        self._saved = None               # a copy of my clipboard (QMimeData) taken at the start of a burst
        # type method
        self._jobs: "queue.Queue" = queue.Queue()
        threading.Thread(target=self._run, name="dictation", daemon=True).start()
        # the cleaner: one utterance at a time, in order, on its own thread (the API call must never block the GUI)
        self._clean_jobs: "queue.Queue" = queue.Queue()
        self._clean_off = False          # set when the cleaner cannot work (no key): raw text from then on
        self.cleaned.connect(self._on_cleaned)
        threading.Thread(target=self._clean_run, name="dictation-clean", daemon=True).start()

    # ---- slots ---------------------------------------------------------------
    def set_active(self, on: bool) -> None:
        if on == self.active:
            return
        self.active = on
        self._gen += 1
        self._typed_any = False
        self._warned = False
        self._dictated = ""
        self._pending.clear()
        if not on and self._in_burst and not self._busy:
            self._end_burst()
        print(f"[dictate] {'on (' + METHOD + (', cleanup' if CLEAN else '') + '): what I say goes into the focused text box' if on else 'off'}")
        if on and CLEAN and not self._clean_off:
            self._clean_jobs.put((self._gen, ""))      # an empty job = warm the connection up before my first sentence

    def on_transcript(self, text: str) -> None:
        if not self.active:
            return
        clean = "".join(ch for ch in " ".join(text.split()) if ch.isprintable())[:MAX_CHARS]
        if not clean:
            return
        if CLEAN and not self._clean_off:
            self._clean_jobs.put((self._gen, clean))   # the cleaner thread edits it, then `cleaned` delivers it in order
        else:
            self._deliver(clean)

    def _on_cleaned(self, gen: int, text: str) -> None:
        if gen == self._gen and self.active and text.strip():
            self._deliver(text.strip())

    def _deliver(self, clean: str) -> None:
        """Put one finished chunk into the focused window (main thread)."""
        if self._typed_any:
            clean = " " + clean
        self._typed_any = True
        self._dictated = (self._dictated + clean)[-400:]
        if METHOD == "paste":
            self._pending.append(clean)
            self._pump()
        else:
            self._jobs.put((self._gen, clean))

    def context(self) -> str:
        """The end of what I dictated this session: given to Whisper as its 'previous text'."""
        return self._dictated[-300:].strip()

    def save_audio(self, audio) -> None:
        """Keep the recording as a WAV (the last KEEP_WAVS), so a mishearing can be re-tested with another model."""
        if not SAVE_AUDIO:
            return

        def work() -> None:
            try:
                AUDIO_DIR.mkdir(parents=True, exist_ok=True)
                path = AUDIO_DIR / f"{time.strftime('%Y%m%d_%H%M%S')}_{int(time.time() * 1000) % 1000:03d}.wav"
                pcm = (np.clip(audio, -1.0, 1.0) * 32767).astype(np.int16)
                with wave.open(str(path), "wb") as w:
                    w.setnchannels(1)
                    w.setsampwidth(2)
                    w.setframerate(SAMPLE_RATE)
                    w.writeframes(pcm.tobytes())
                for old in sorted(AUDIO_DIR.glob("*.wav"))[:-KEEP_WAVS]:
                    old.unlink(missing_ok=True)
                print(f"[dictate] saved {path.name}")
            except Exception as exc:
                print(f"[dictate] could not save the audio: {exc!r}")

        threading.Thread(target=work, name="dictation-audio", daemon=True).start()

    def _clean_run(self) -> None:
        """The cleaner thread. It handles one utterance at a time, so the text it dictated before is always the context."""
        import dictation_clean
        session, previous = -1, ""
        while True:
            gen, raw = self._clean_jobs.get()
            if gen != self._gen:
                continue                              # from a session that has ended
            if gen != session:
                session, previous = gen, ""           # a new session starts without context
            if not raw:
                dictation_clean.warm_up()
                continue
            t0 = time.perf_counter()
            out = dictation_clean.clean(raw, previous)
            took = time.perf_counter() - t0
            if out is None:
                if dictation_clean.disabled:
                    self._clean_off = True            # no key / no package: stop trying
                out = raw                             # any failure: my raw words
            elif out != raw:
                print(f"[dictate] cleaned in {took:.1f}s: {raw!r} -> {out!r}")
            else:
                print(f"[dictate] nothing to clean ({took:.1f}s)")
            if out:
                previous = (previous + " " + out)[-400:]
            self.cleaned.emit(gen, out)

    # ---- the paste method (main thread) ------------------------------------------
    @staticmethod
    def _snapshot(cb):
        """A copy of whatever is on the clipboard now (every format Qt can read). None = could not copy it."""
        try:
            src = cb.mimeData()
            copy = QMimeData()
            if src is None:
                return copy
            for fmt in src.formats():
                copy.setData(fmt, src.data(fmt))
            if src.hasImage():
                copy.setImageData(src.imageData())
            return copy
        except Exception as exc:
            print(f"[dictate] could not copy my clipboard, it will not be restored: {exc!r}")
            return None

    def _pump(self) -> None:
        if self._busy or not self._pending or not self.active:
            return
        self._busy = True
        text = self._pending.popleft()
        cb = QGuiApplication.clipboard()
        if not self._in_burst:
            self._saved = self._snapshot(cb)
            self._in_burst = True
        md = QMimeData()
        md.setText(text)
        try:
            md.setData(EXCLUDE_FORMAT, b"\x01\x00\x00\x00")    # keep it out of Win+V history and cloud sync
        except Exception:
            pass
        cb.setMimeData(md)
        gen = self._gen
        QTimer.singleShot(int(PASTE_SETTLE_S * 1000), lambda: self._paste(gen, len(text.strip())))

    def _paste(self, gen: int, n: int) -> None:
        if gen == self._gen and self.active:
            if press_ctrl_v():
                print(f"[dictate] pasted {n} characters")
            elif not self._warned:
                self._warned = True
                print("[dictate] Windows refused the keystrokes (the focused app may be running as administrator)")
        QTimer.singleShot(int(PASTE_RESTORE_S * 1000), lambda: self._after_paste(gen))

    def _after_paste(self, gen: int) -> None:
        self._busy = False
        if gen == self._gen and self.active and self._pending:
            self._pump()                 # the next chunk of the same burst: keep my saved clipboard for the end
            return
        self._end_burst()

    def _end_burst(self) -> None:
        """Dictation is quiet again: put my clipboard back."""
        if not self._in_burst:
            return
        self._in_burst = False
        saved, self._saved = self._saved, None
        if saved is not None:
            QGuiApplication.clipboard().setMimeData(saved)

    # ---- the "type" method (worker thread) ---------------------------------------------
    def _run(self) -> None:
        while True:
            gen, text = self._jobs.get()
            if gen != self._gen:
                continue                 # from a session that has ended
            ok = type_text(text, keep_going=lambda: gen == self._gen)
            if ok:
                print(f"[dictate] typed {len(text.strip())} characters")
            elif not self._warned:
                self._warned = True
                print("[dictate] Windows refused the keystrokes (the focused app may be running as administrator)")
