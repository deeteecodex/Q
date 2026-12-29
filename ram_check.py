"""ram_check.py - free, read-only. Loads Q's heavy parts one by one and prints this process's RAM after each,
so I can see which one costs what. Run:  python ram_check.py
(private = memory only this process owns; Task Manager's "Memory" column is close to it.)"""
import ctypes
import os
import sys
import time
from ctypes import wintypes
from pathlib import Path

os.chdir(Path(__file__).parent)
sys.path.insert(0, str(Path(__file__).parent))


class _PMC(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t),
                ("PrivateUsage", ctypes.c_size_t)]


def mb() -> tuple[float, float]:
    pmc = _PMC()
    pmc.cb = ctypes.sizeof(pmc)
    k32, psapi = ctypes.windll.kernel32, ctypes.windll.psapi
    k32.GetCurrentProcess.restype = wintypes.HANDLE          # 64-bit: without these the handle gets cut to 32 bits and the call fails (my bug: all zeros)
    psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PMC), wintypes.DWORD]
    psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
    h = k32.GetCurrentProcess()
    if not psapi.GetProcessMemoryInfo(h, ctypes.byref(pmc), pmc.cb):
        raise OSError(ctypes.get_last_error() or "GetProcessMemoryInfo failed")
    return pmc.WorkingSetSize / 2**20, pmc.PrivateUsage / 2**20


last = [0.0]


def step(label: str) -> None:
    ws, priv = mb()
    print(f"{label:<34} working set {ws:7.0f} MB | private {priv:7.0f} MB | step {priv - last[0]:+6.0f} MB")
    last[0] = priv


step("start (python only)")

import numpy as np                                    # noqa: E402
import sounddevice                                    # noqa: E402,F401
step("numpy + sounddevice")

from PySide6.QtWidgets import QApplication            # noqa: E402
app = QApplication([])
step("Qt widgets app")

from PySide6 import QtQuick, QtQml                    # noqa: E402,F401
step("Qt Quick / QML imported")

from silero_vad_lite import SileroVAD                 # noqa: E402
SileroVAD(16000)
step("Silero VAD")

import stt                                            # noqa: E402  (sets HF_HOME + CUDA dll dirs)
import onnxruntime as ort                             # noqa: E402
ort.preload_dlls(cuda=True, cudnn=True, msvc=True)
t0 = time.perf_counter()
model = stt._load_parakeet(["CUDAExecutionProvider", "CPUExecutionProvider"])
step(f"Parakeet loaded ({time.perf_counter() - t0:.0f}s)")
model.recognize(np.zeros(16000, dtype=np.float32), sample_rate=16000)
step("Parakeet warm-up run")

from kokoro_onnx import Kokoro                        # noqa: E402
import tts                                            # noqa: E402
t0 = time.perf_counter()
k = Kokoro(str(tts.MODEL_DIR / tts.MODEL_FILE), str(tts.MODEL_DIR / tts.VOICES_FILE))
step(f"Kokoro loaded ({time.perf_counter() - t0:.0f}s)")
k.create("Warming up.", voice="am_michael", speed=1.0, lang="en-us")
step("Kokoro warm-up synth")

from clips import ClipLibrary                         # noqa: E402
ClipLibrary()
step("clips")

print("\nDone. The big 'step' numbers are where the RAM goes.")
