"""Voice activity detection (VAD) on a worker thread.

Audio blocks arrive from the mic callback through a queue. This worker asks
Silero "is this block speech?" and turns that stream of yes/no answers into
utterances: speech_started, then speech_ended carrying the audio.
"""

import queue
import threading
from collections import deque

import numpy as np
from PySide6.QtCore import QObject, Signal
from silero_vad_lite import SileroVAD

from audio_in import BLOCK_SIZE, SAMPLE_RATE

BLOCK_S = BLOCK_SIZE / SAMPLE_RATE   # seconds per block (0.032)


def _block_db(block: np.ndarray) -> float:
    """Loudness of one block in dB (same math as audio_in's rms_to_level)."""
    rms = float(np.sqrt(np.mean(block ** 2)))
    return 20 * float(np.log10(rms + 1e-9))

# ---- Tunables: play with these ------------------------------------------
START_PROB = 0.5        # speech probability that counts as "speaking"
STOP_PROB = 0.35        # below this counts as silence (lower than START = hysteresis)
START_BLOCKS = 3        # consecutive speech blocks to declare a start (~96 ms)
SILENCE_END_S = 0.6     # this much continuous silence ends the utterance
PRE_ROLL_BLOCKS = 10    # ~320 ms kept from BEFORE the start, so the first syllable isn't clipped
MIN_SPEECH_S = 0.3      # ignore blips shorter than this (clicks, coughs)
GATE_DB = -55.0         # a block must be at least this loud to START an utterance (TV is quieter than me)
# --------------------------------------------------------------------------


class VadWorker(QObject):
    speech_started = Signal()
    speech_ended = Signal(object)    # numpy float32 array: the whole utterance
    speech_dropped = Signal()        # it started, but was too short to count

    def __init__(self, blocks: queue.Queue, parent=None) -> None:
        super().__init__(parent)
        self._blocks = blocks
        self._vad = SileroVAD(SAMPLE_RATE)
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()

    def set_active(self, active: bool) -> None:
        if active:
            self.start()
        else:
            self.stop()

    def start(self) -> None:
        if self._thread is not None:
            return                              # already running
        while not self._blocks.empty():         # throw away stale audio
            self._blocks.get_nowait()
        self._vad.reset()
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, name="vad-worker", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        if self._thread is None:
            return
        self._stop_event.set()
        self._thread.join(timeout=1.0)
        self._thread = None

    def _run(self) -> None:
        """The worker loop: runs on its own thread until stop() is called."""
        pre_roll = deque(maxlen=PRE_ROLL_BLOCKS)   # rolling window of the latest blocks
        utterance: list = []
        speaking = False
        speech_run = 0       # consecutive speech blocks (while idle)
        silence_s = 0.0      # continuous silence (while speaking)

        while not self._stop_event.is_set():
            try:
                block = self._blocks.get(timeout=0.1)   # wake up regularly to check stop
            except queue.Empty:
                continue

            # The library wants raw bytes of float32 samples, exactly 512 of them.
            prob = self._vad.process(block.tobytes())

            if not speaking:
                pre_roll.append(block)
                loud_enough = _block_db(block) >= GATE_DB
                speech_run = speech_run + 1 if (prob >= START_PROB and loud_enough) else 0
                if speech_run >= START_BLOCKS:
                    speaking = True
                    utterance = list(pre_roll)    # include the audio from just before
                    silence_s = 0.0
                    self.speech_started.emit()
                continue

            utterance.append(block)
            silence_s = silence_s + BLOCK_S if prob < STOP_PROB else 0.0

            if silence_s >= SILENCE_END_S:
                audio = np.concatenate(utterance)
                speech_s = len(audio) / SAMPLE_RATE - silence_s   # don't count trailing silence
                speaking = False
                speech_run = 0
                pre_roll.clear()
                utterance = []
                if speech_s >= MIN_SPEECH_S:
                    self.speech_ended.emit(audio)
                else:
                    self.speech_dropped.emit()
