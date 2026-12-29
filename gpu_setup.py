"""Helper for running ONNX Runtime (Parakeet STT) on an NVIDIA GPU under Windows.

ONNX Runtime GPU needs NVIDIA CUDA 12 / cuDNN 9 libraries at runtime. The pip
packages `nvidia-*-cu12` put their .dll files inside site-packages, but Windows
does not look there by default. This points Windows at them.

Call add_nvidia_dll_dirs() BEFORE importing onnxruntime.
"""

import importlib.util
import os
from pathlib import Path


def add_nvidia_dll_dirs() -> list[str]:
    """Register the NVIDIA DLL folders from pip packages. Returns the folders it added."""
    added: list[str] = []
    if os.name != "nt":
        return added                       # only needed on Windows

    for pkg in ("nvidia.cublas", "nvidia.cudnn", "nvidia.cufft", "nvidia.cuda_runtime", "nvidia.cuda_nvrtc", "nvidia.nvjitlink"):
        try:
            spec = importlib.util.find_spec(pkg)
        except ModuleNotFoundError:        # the `nvidia` package isn't installed at all
            continue
        if spec is None or not spec.submodule_search_locations:
            continue
        for base in spec.submodule_search_locations:
            bin_dir = Path(base) / "bin"
            if bin_dir.is_dir():
                os.add_dll_directory(str(bin_dir))                                   # Python's own loader
                os.environ["PATH"] = str(bin_dir) + os.pathsep + os.environ["PATH"]  # native code's loader
                added.append(str(bin_dir))
    return added