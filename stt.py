"""Speech-to-text: NVIDIA Parakeet TDT 0.6B v2 (via onnx-asr / ONNX Runtime) on its own worker thread.

Utterances (numpy audio) go in through transcribe(); text comes out through
the transcript_ready signal. The model is loaded on the worker thread at
startup, because loading takes seconds and must never block the GUI.
"""

import os
import queue
import re
import threading
import time
from pathlib import Path
from dotenv import load_dotenv

load_dotenv(Path(__file__).parent / ".env")
# Keep Hugging Face downloads on D: (inside this project), not on C:.
# This MUST run before huggingface_hub / onnx_asr get imported below.
os.environ["HF_HOME"] = str(Path(__file__).parent / "models" / "hf")
os.environ["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"

# Tell Windows where the NVIDIA CUDA/cuDNN DLLs live. MUST run before onnxruntime is imported.
from gpu_setup import add_nvidia_dll_dirs
add_nvidia_dll_dirs()

import numpy as np
import onnxruntime as ort
import onnx_asr
from PySide6.QtCore import QObject, Signal

from audio_in import SAMPLE_RATE

# ---- Tunables: play with these ------------------------------------------
STT_MODEL = os.getenv("STT_MODEL", "nemo-parakeet-tdt-0.6b-v2").strip() or "nemo-parakeet-tdt-0.6b-v2"
STT_QUANTIZATION = (os.getenv("STT_QUANTIZATION", "fp16").strip() or None)  # "fp16" on RTX Tensor Cores; "int8" for CPU-only
DEVICE = (os.getenv("STT_DEVICE") or "cuda").strip().lower()                # "cuda" on NVIDIA GPUs, auto-falls back to "cpu"
VOCAB: list[str] = []     # Parakeet TDT takes no Whisper initial_prompt; previous vocab backed up in data/stt_vocab_backup.txt
INITIAL_PROMPT = ""
DROPPED_LOG = Path(__file__).parent / "data" / "stt_dropped.log"
# --------------------------------------------------------------------------

_HAS_WORD = re.compile(r"[A-Za-z0-9]")
_ANNOTATION = re.compile(r"^\s*[\[\(\*<].*[\]\)\*>]\s*$|[\u266a\u266b\u2669]")
_REPEATED_WORD = re.compile(r"\b(\w+)(?:\W+\1\b){4,}", re.IGNORECASE)


def _log_dropped(text: str, reason: str, audio_s: float) -> None:
    """Console line + a line in data/stt_dropped.log for anything filtered out."""
    print(f"[stt] dropped: {text!r} ({reason})")
    try:
        DROPPED_LOG.parent.mkdir(parents=True, exist_ok=True)
        with DROPPED_LOG.open("a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} | {audio_s:.1f}s audio | {text!r} | {reason}\n")
    except OSError:
        pass


def _clean_text(raw: str, audio_s: float) -> str:
    """Light sanity check for transducer output (Parakeet does not hallucinate Whisper prompts)."""
    text = (raw or "").strip()
    if not text:
        return ""
    if _ANNOTATION.search(text):
        _log_dropped(text, "sound annotation, not speech", audio_s)
        return ""
    if not _HAS_WORD.search(text):
        _log_dropped(text, "no words", audio_s)
        return ""
    if _REPEATED_WORD.search(text):
        _log_dropped(text, "repetition loop", audio_s)
        return ""
    return text


def _make_session_options() -> ort.SessionOptions:
    opts = ort.SessionOptions()
    # Extended/all fusion corrupts Parakeet fp16 activations on CUDAExecutionProvider (blanks / <unk>).
    # ORT_ENABLE_BASIC stays exact, loads in ~2s, and runs ~100ms per utterance on RTX 3050.
    opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_BASIC
    # Keep CPU threads modest so ORT doesn't starve Qt's 60 Hz island or PortAudio's mic callback.
    opts.intra_op_num_threads = 2
    opts.inter_op_num_threads = 1
    opts.log_severity_level = 3  # errors only (suppresses harmless Memcpy/ScatterND warnings)
    return opts


def _load_parakeet(providers: list[str]):
    return onnx_asr.load_model(
        STT_MODEL,
        quantization=STT_QUANTIZATION,
        sess_options=_make_session_options(),
        providers=providers,
        # Keep the tiny 0.1 MB mel preprocessor on CPU so CUDA VRAM stays lean.
        preprocessor_config={"providers": ["CPUExecutionProvider"], "sess_options": _make_session_options()},
    )


class SttWorker(QObject):
    transcript_ready = Signal(str)   # the transcribed text
    no_transcript = Signal()         # STT heard nothing usable (lets the UI stop showing "Thinking")

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._jobs: queue.Queue = queue.Queue()
        self._thread = threading.Thread(target=self._run, name="stt-worker", daemon=True)

    def start(self) -> None:
        self._thread.start()               # loads the model in the background

    def transcribe(self, audio: np.ndarray, context: str = "") -> None:
        """Queue an utterance and return immediately. The result arrives via the signal.
        `context` is accepted for dictation/PTT compatibility (Parakeet needs no previous-text prompt)."""
        self._jobs.put((audio, context))

    def stop(self) -> None:
        self._jobs.put(None)               # sentinel: tells the worker loop to exit

    def _run(self) -> None:
        quant_label = STT_QUANTIZATION or "default"
        print(f"[stt] loading '{STT_MODEL}' ({quant_label}) on {DEVICE}...")
        t0 = time.perf_counter()

        model = None
        active_device = "cpu"
        if DEVICE != "cpu":
            try:
                ort.preload_dlls(cuda=True, cudnn=True, msvc=True)
            except Exception as exc:
                print(f"[stt] CUDA DLL preload warning: {exc!r}")
            try:
                model = _load_parakeet(["CUDAExecutionProvider", "CPUExecutionProvider"])
                active_device = "cuda"
            except Exception as exc:
                print(f"[stt] CUDA load failed ({exc!r}); falling back to CPU...")

        if model is None:
            try:
                model = _load_parakeet(["CPUExecutionProvider"])
                active_device = "cpu"
            except Exception as exc:
                print(f"[stt] could not load the model on CPU either: {exc!r}")
                return

        # Warm-up: the first real transcription allocates CUDA/cuDNN buffers, so do a dummy one now.
        try:
            model.recognize(np.zeros(SAMPLE_RATE, dtype=np.float32), sample_rate=SAMPLE_RATE)
        except Exception as exc:
            if active_device == "cuda":
                print(f"[stt] CUDA warm-up failed ({exc!r}); reloading on CPU...")
                try:
                    model = _load_parakeet(["CPUExecutionProvider"])
                    active_device = "cpu"
                    model.recognize(np.zeros(SAMPLE_RATE, dtype=np.float32), sample_rate=SAMPLE_RATE)
                except Exception as cpu_exc:
                    print(f"[stt] CPU warm-up failed too: {cpu_exc!r}")
                    return
            else:
                print(f"[stt] warm-up failed: {exc!r}")
                return

        print(f"[stt] model ready in {time.perf_counter() - t0:.1f}s ({active_device})")

        while True:
            job = self._jobs.get()         # blocks until there is work
            if job is None:
                break
            audio, _context = job
            pcm = np.ascontiguousarray(audio, dtype=np.float32).reshape(-1)
            audio_s = len(pcm) / SAMPLE_RATE

            t0 = time.perf_counter()
            try:
                raw = model.recognize(pcm, sample_rate=SAMPLE_RATE)
            except Exception as exc:
                print(f"[stt] recognize error: {exc!r}")
                self.no_transcript.emit()
                continue
            took = time.perf_counter() - t0
            text = _clean_text(raw, audio_s)
            print(f"[stt] {took:.2f}s to transcribe {audio_s:.1f}s of audio")
            if text:
                self.transcript_ready.emit(text)
            else:
                self.no_transcript.emit()      # nothing real was said: no brain call, no voice, no credits
