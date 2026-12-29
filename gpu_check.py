"""GPU check for Parakeet STT (onnx-asr + ONNX Runtime GPU).

Why a separate script: if an NVIDIA library is missing, the process can fail
loading CUDA DLLs instead of raising a normal Python error. Better to find that
out here than inside Q. Each step prints what it tests.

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
import stt

# ---- Settings to test: the same ones Q uses ------------------------------
MODEL = stt.STT_MODEL
QUANTIZATION = stt.STT_QUANTIZATION
# --------------------------------------------------------------------------


def vram_used() -> str:
    out = subprocess.run(
        ["nvidia-smi", "--query-gpu=memory.used,memory.total", "--format=csv,noheader"],
        capture_output=True, text=True,
    )
    return out.stdout.strip() or "(nvidia-smi unavailable)"


print("1) Registering NVIDIA DLL folders from pip packages...")
added = add_nvidia_dll_dirs()
print("   added:", len(added), "dirs" if added else "NOTHING (are nvidia-*-cu12 packages installed?)")

import numpy as np
import onnxruntime as ort

print("2) Asking ONNX Runtime about your GPU...")
print("   ORT version:", ort.__version__)
print("   providers:", ort.get_available_providers())
ort.preload_dlls(cuda=True, cudnn=True, msvc=True)

print(f"3) Loading '{MODEL}' ({QUANTIZATION or 'default'}) on CUDA... (models/hf)")
print("   VRAM before:", vram_used())
t0 = time.perf_counter()
model = stt._load_parakeet(["CUDAExecutionProvider", "CPUExecutionProvider"])
print(f"   loaded in {time.perf_counter() - t0:.1f}s")
print("   VRAM after: ", vram_used())

print("4) Transcribing 3 seconds of silence, twice (first run includes warm-up)...")
audio = np.zeros(16_000 * 3, dtype=np.float32)
for attempt in (1, 2):
    t0 = time.perf_counter()
    out = model.recognize(audio, sample_rate=16_000)
    print(f"   run {attempt}: {time.perf_counter() - t0:.2f}s -> {out!r}")

print("\nIf you got here with no error, the GPU STT path works.")
