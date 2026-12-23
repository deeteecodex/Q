"""GPU check for Whisper. Run this BEFORE switching Q to the GPU.

Why a separate script: if an NVIDIA library is missing, the process can die
abruptly with a message about a .dll instead of raising a normal Python error.
Better to find that out here than inside Q. Each step prints what it tests.

Run:  python gpu_check.py
"""

import os
import subprocess
import time
from pathlib import Path

# Same model cache location as the rest of the project (D:, not C:).
os.environ["HF_HOME"] = str(Path(__file__).parent / "models" / "hf")
os.environ["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"

from gpu_setup import add_nvidia_dll_dirs

# ---- Settings to test: the same three Q will use ---------------------
MODEL = "distil-large-v3"      # English-only distilled large model
COMPUTE_TYPE = "int8_float16"  # small VRAM footprint on an RTX 3050
# --------------------------------------------------------------------------


def vram_used() -> str:
    out = subprocess.run(
        ["nvidia-smi", "--query-gpu=memory.used,memory.total", "--format=csv,noheader"],
        capture_output=True, text=True,
    )
    return out.stdout.strip() or "(nvidia-smi unavailable)"


print("1) Registering NVIDIA DLL folders from pip packages...")
added = add_nvidia_dll_dirs()
print("   added:", added if added else "NOTHING (are nvidia-cublas-cu12 / nvidia-cudnn-cu12 installed?)")

import ctranslate2
import numpy as np
from faster_whisper import WhisperModel

print("2) Asking CTranslate2 about your GPU...")
print("   CUDA devices found:", ctranslate2.get_cuda_device_count())
if ctranslate2.get_cuda_device_count() > 0:
    print("   supported compute types:", sorted(ctranslate2.get_supported_compute_types("cuda")))

print(f"3) Loading '{MODEL}' on the GPU ({COMPUTE_TYPE})... first run downloads ~1.5 GB to models/hf")
print("   VRAM before:", vram_used())
t0 = time.perf_counter()
model = WhisperModel(MODEL, device="cuda", compute_type=COMPUTE_TYPE)
print(f"   loaded in {time.perf_counter() - t0:.1f}s")
print("   VRAM after: ", vram_used())

print("4) Transcribing 3 seconds of silence, twice (first run includes warm-up)...")
audio = np.zeros(16_000 * 3, dtype=np.float32)
for attempt in (1, 2):
    t0 = time.perf_counter()
    segments, _info = model.transcribe(audio, language="en")
    list(segments)   # the work happens while looping over the generator
    print(f"   run {attempt}: {time.perf_counter() - t0:.2f}s")

print("\nIf you got here with no crash, the GPU path works.")
print("Compare run 2 to your CPU number (~1.7s). That gap is your latency win.")
