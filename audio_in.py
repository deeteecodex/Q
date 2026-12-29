"""Microphone input: captures audio, measures loudness, reports it via a Qt signal.

The sounddevice callback runs on a real-time audio thread. Rules there:
be fast, never touch widgets. We only do math and emit a signal.
"""

import math
import queue
import threading
from collections import deque

import numpy as np
import sounddevice as sd
from PySide6.QtCore import QObject, Signal

SAMPLE_RATE = 16_000   # samples per second (what Whisper / Silero expect)
BLOCK_SIZE = 512       # samples per block -> 512 / 16000 = 32 ms
DB_FLOOR = -75.0       # at or below this loudness -> level 0.0
DB_CEIL = -45.0        # at or above this loudness -> level 1.0
PRE_ROLL_BLOCKS = 10   # ~320 ms of audio kept just before a hold-to-talk press, so the first syllable is not clipped


def rms_to_level(rms: float) -> float:
    """Raw RMS (0..1 scale) -> perceptual level 0..1, via decibels."""
    db = 20 * math.log10(rms + 1e-9)   # +1e-9 because log10(0) is undefined
    level = (db - DB_FLOOR) / (DB_CEIL - DB_FLOOR)
    return max(0.0, min(1.0, level))


class MicListener(QObject):
    level_changed = Signal(float)   # 0..1 loudness, once per audio block
    error = Signal(str)             # short notice for the island if the mic cannot start

    def __init__(self, device=None, blocks=None, parent=None) -> None:
        super().__init__(parent)
        self._device = device       # None = system default input
        self._blocks = blocks       # optional queue: raw audio blocks for the VAD worker
        self._muted = False
        self._stream = None
        self._ring = deque(maxlen=PRE_ROLL_BLOCKS)   # the latest blocks (for the pre-roll of a hold-to-talk recording)
        self._ring_lock = threading.Lock()
        self._capture = None        # a list while a hold-to-talk recording runs (audio thread appends to it)
        # PortAudio open/close takes ~80-115 ms on Windows; do it on a background thread so summon/dismiss stays instant.
        self._ctl_cond = threading.Condition()
        self._desired_active: bool | None = None
        self._ctl_quit = False
        self._ctl_thread = threading.Thread(target=self._control_loop, name="mic-ctl", daemon=True)
        self._ctl_thread.start()

    def _control_loop(self) -> None:
        while True:
            with self._ctl_cond:
                while not self._ctl_quit and self._desired_active is None:
                    self._ctl_cond.wait()
                if self._ctl_quit:
                    return
                want = self._desired_active
                self._desired_active = None
            if want:
                self.start()
            else:
                self._stop_stream()

    def set_active(self, active: bool) -> None:
        with self._ctl_cond:
            self._desired_active = bool(active)
            self._ctl_cond.notify()

    def set_muted(self, muted: bool) -> None:
        self._muted = muted

    def start(self) -> None:
        if self._stream is not None:
            return                  # already running

        def _open(dev):
            st = sd.InputStream(
                samplerate=SAMPLE_RATE,
                channels=1,
                dtype="float32",
                blocksize=BLOCK_SIZE,
                device=dev,
                callback=self._on_audio,
            )
            st.start()
            return st

        stream = None
        try:
            stream = _open(self._device)
        except Exception as exc:
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    pass
                stream = None
            # Graceful fallback: if a pinned device ID died/unplugged, try system default once
            if self._device is not None:
                print(f"[mic] configured device {self._device!r} failed ({exc}); trying system default")
                try:
                    stream = _open(None)
                    self._stream = stream
                    self.error.emit("Mic switched to default")
                    return
                except Exception as exc2:
                    exc = exc2
                    if stream is not None:
                        try:
                            stream.close()
                        except Exception:
                            pass
                        stream = None
            self._stream = None
            print(f"[mic] failed to start: {exc}")
            low = str(exc).lower()
            if "no default" in low or "invalid device" in low:
                self.error.emit("No microphone detected")
            else:
                self.error.emit("Mic unavailable")
            return
        self._stream = stream

    def _stop_stream(self) -> None:
        if self._stream is None:
            return
        self._capture = None
        with self._ring_lock:
            self._ring.clear()
        stream, self._stream = self._stream, None
        try:
            stream.stop()
            stream.close()
        except Exception as exc:
            print(f"[mic] error while stopping: {exc}")
        self.level_changed.emit(0.0)   # let the glow settle

    def reopen_stream(self) -> None:
        """Close and re-open the mic stream onto the current Windows default input (if currently active)."""
        was_open = self._stream is not None
        self._stop_stream()
        if was_open:
            self.start()

    def close_stream(self) -> bool:
        """Close the mic stream temporarily for PortAudio re-init. Returns True if it was open."""
        was_open = self._stream is not None
        self._stop_stream()
        return was_open

    def stop(self) -> None:
        with self._ctl_cond:
            self._ctl_quit = True
            self._desired_active = None
            self._ctl_cond.notify()
        if self._ctl_thread.is_alive():
            self._ctl_thread.join(timeout=1.5)
        self._stop_stream()

    def start_capture(self) -> None:
        """Hold-to-talk begins: keep the pre-roll and every block from now on, until stop_capture()."""
        with self._ring_lock:
            self._capture = list(self._ring)

    def stop_capture(self):
        """The recording as one float32 array, or None if none was running."""
        with self._ring_lock:
            cap, self._capture = self._capture, None
        return np.concatenate(cap) if cap else None

    def _on_audio(self, indata, frames, time_info, status) -> None:
        """Called by PortAudio ~31x/sec on the audio thread. Keep it tiny."""
        if self._muted:
            return
        if status:
            print("audio status:", status)   # e.g. input overflow
        rms = float(np.sqrt(np.mean(indata ** 2)))
        #print(round(20 * math.log10(rms + 1e-9)))      #practice drill
        self.level_changed.emit(rms_to_level(rms))

        block = indata[:, 0].copy()      # .copy() because PortAudio reuses the indata buffer after we return
        with self._ring_lock:            # tiny: one deque append
            self._ring.append(block)
            if self._capture is not None:
                self._capture.append(block)

        if self._blocks is not None:
            try:
                self._blocks.put_nowait(block)
            except queue.Full:
                pass   # worker fell behind: drop audio rather than block the audio thread
