"""Speech-to-text: Whisper (via faster-whisper) on its own worker thread.

Utterances (numpy audio) go in through transcribe(); text comes out through
the transcript_ready signal. The model is loaded on the worker thread at
startup, because loading takes seconds and must never block the GUI.
"""

import os
import queue
import threading
import time
from pathlib import Path
from dotenv import load_dotenv

load_dotenv(Path(__file__).parent / ".env")
# Keep Hugging Face downloads on D: (inside this project), not on C:.
# This MUST run before faster_whisper / huggingface_hub get imported below.
os.environ["HF_HOME"] = str(Path(__file__).parent / "models" / "hf")
os.environ["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"

# Tell Windows where the NVIDIA cuBLAS/cuDNN DLLs live. MUST run before faster_whisper is imported.
from gpu_setup import add_nvidia_dll_dirs
add_nvidia_dll_dirs()

import numpy as np
from faster_whisper import WhisperModel
from PySide6.QtCore import QObject, Signal

from audio_in import SAMPLE_RATE
import stt_filter

# ---- Tunables: play with these ------------------------------------------
WHISPER_MODEL = os.getenv("STT_MODEL", "distil-large-v3").strip() or "distil-large-v3"  # English-only: fast & accurate
DEVICE = (os.getenv("STT_DEVICE") or "cuda").strip().lower()             # "cuda" on NVIDIA GPUs, auto-falls back to "cpu"
COMPUTE_TYPE = (os.getenv("STT_COMPUTE_TYPE") or ("int8" if DEVICE == "cpu" else "int8_float16")).strip()
LANGUAGE = (os.getenv("STT_LANGUAGE") or "en").strip() or "en"
_EXTRA_VOCAB = [v.strip() for v in os.getenv("STT_VOCAB", "").split(",") if v.strip()]
_USER_NAME = os.getenv("USER_NAME", "").strip()
VOCAB = ["Q", "browser"] + ([_USER_NAME] if _USER_NAME else []) + _EXTRA_VOCAB  # names/terms Whisper should spell right; set USER_NAME / STT_VOCAB in .env
INITIAL_PROMPT = ", ".join(VOCAB) + "."            # fed to Whisper as 'previous text' to bias its spelling
DROPPED_LOG = Path(__file__).parent / "data" / "stt_dropped.log"   # what the hallucination filter threw away, with numbers
# --------------------------------------------------------------------------


def _log_dropped(text: str, reason: str, audio_s: float) -> None:
    """Console line + a line in data/stt_dropped.log, so I can tune stt_filter.py without guessing."""
    print(f"[stt] dropped: {text!r} ({reason})")
    try:
        DROPPED_LOG.parent.mkdir(parents=True, exist_ok=True)
        with DROPPED_LOG.open("a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} | {audio_s:.1f}s audio | {text!r} | {reason}\n")
    except OSError:
        pass


class SttWorker(QObject):
    transcript_ready = Signal(str)   # the transcribed text
    no_transcript = Signal()         # Whisper heard nothing usable (lets the UI stop showing "Thinking")

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._jobs: queue.Queue = queue.Queue()
        self._thread = threading.Thread(target=self._run, name="stt-worker", daemon=True)

    def start(self) -> None:
        self._thread.start()               # loads the model in the background

    def transcribe(self, audio: np.ndarray, context: str = "") -> None:
        """Queue an utterance and return immediately. The result arrives via the signal.
        `context` (dictation only): the text I already dictated; it goes to Whisper as the 'previous text', so a hold-to-talk
        recording is spelled and punctuated in step with what came before."""
        self._jobs.put((audio, context))

    def stop(self) -> None:
        self._jobs.put(None)               # sentinel: tells the worker loop to exit

    def _run(self) -> None:
        print(f"[stt] loading '{WHISPER_MODEL}' on {DEVICE} ({COMPUTE_TYPE})...")
        t0 = time.perf_counter()
        try:
            model = WhisperModel(WHISPER_MODEL, device=DEVICE, compute_type=COMPUTE_TYPE)
        except Exception as exc:           # no CUDA / missing cuDNN -> automatic CPU fallback
            if DEVICE != "cpu":
                print(f"[stt] CUDA load failed ({exc!r}); falling back to CPU (int8)...")
                try:
                    model = WhisperModel(WHISPER_MODEL, device="cpu", compute_type="int8")
                except Exception as cpu_exc:
                    print(f"[stt] could not load the model on CPU either: {cpu_exc!r}")
                    return
            else:
                print(f"[stt] could not load the model: {exc!r}")
                return
        # Warm-up: the first real transcription is slower, so run a dummy one now.
        list(model.transcribe(np.zeros(SAMPLE_RATE, dtype=np.float32), language=LANGUAGE)[0])
        print(f"[stt] model ready in {time.perf_counter() - t0:.1f}s")

        while True:
            job = self._jobs.get()         # blocks until there is work
            if job is None:
                break
            audio, context = job
            prompt = INITIAL_PROMPT if not context else f"{INITIAL_PROMPT} {context[-300:]}"

            t0 = time.perf_counter()
            segments, _info = model.transcribe(
                audio,
                language=LANGUAGE,
                task="transcribe",         # NOT "translate": keep what was actually said
                initial_prompt=prompt,
                beam_size=5,
                vad_filter=False,          # our own VAD already trimmed this
                condition_on_previous_text=False,
            )
            # `segments` is a lazy generator: the real work happens as we loop over it.
            result = stt_filter.clean(segments, prompt=prompt)
            text = result.text
            took = time.perf_counter() - t0
            audio_s = len(audio) / SAMPLE_RATE
            print(f"[stt] {took:.2f}s to transcribe {audio_s:.1f}s of audio "
                  f"(no_speech {result.no_speech:.2f}, logprob {result.logprob:.2f})")
            for dropped_text, reason in result.dropped:
                _log_dropped(dropped_text, reason, audio_s)
            if text:
                self.transcript_ready.emit(text)
            else:
                self.no_transcript.emit()      # nothing real was said: no brain call, no voice, no credits
