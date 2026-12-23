"""audio_devices.py - Lightweight Windows audio input/output plug watcher.

Reads HKLM\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\MMDevices\\Audio\\{Capture,Render}
directly via winreg (< 2 ms, zero subprocesses, zero PortAudio resets, full friendly names).
Emits plain-English device messages whenever a mic, headset, or speaker connects or unplugs.
"""

from __future__ import annotations

import sys
import threading
import time
from dataclasses import dataclass

from PySide6.QtCore import QObject, Signal

POLL_S = 1.5
DEVICE_STATE_ACTIVE = 1

_REG_BASE = r"SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio"
_KEY_DESC = "{a45c254e-df1c-4efd-8020-67d146a850e0},2"    # e.g. "Microphone Array" / "Headset"
_KEY_ADAPTER = "{b3f8fa53-0004-438e-9003-51a46e139bfc},6" # e.g. "Realtek(R) Audio" / "boAt Rockerz"


@dataclass(frozen=True)
class AudioEndpoint:
    flow: str       # "in" or "out"
    endpoint_id: str
    desc: str
    adapter: str

    @property
    def label(self) -> str:
        d = self.desc.strip()
        a = self.adapter.strip()
        if a and a.lower() not in d.lower():
            # Clean verbose suffixes for compact pill text
            short_a = a.replace("(R)", "").replace("  ", " ").strip()
            combined = f"{d} ({short_a})"
            return combined if len(combined) <= 38 else (a[:35] + "..." if len(a) > 38 else short_a)
        return d if len(d) <= 38 else d[:35] + "..."


def query_active_endpoints() -> dict[tuple[str, str], AudioEndpoint]:
    """Return {(flow, endpoint_id): AudioEndpoint} for all active Windows audio endpoints."""
    out: dict[tuple[str, str], AudioEndpoint] = {}
    if sys.platform != "win32":
        return out
    import winreg
    for reg_flow, flow in (("Capture", "in"), ("Render", "out")):
        path = rf"{_REG_BASE}\{reg_flow}"
        try:
            root = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path)
        except OSError:
            continue
        with root:
            try:
                count = winreg.QueryInfoKey(root)[0]
            except OSError:
                continue
            for i in range(count):
                try:
                    sub_id = winreg.EnumKey(root, i)
                    with winreg.OpenKey(root, sub_id) as sk:
                        state, _ = winreg.QueryValueEx(sk, "DeviceState")
                        if state != DEVICE_STATE_ACTIVE:
                            continue
                        with winreg.OpenKey(sk, "Properties") as pk:
                            try:
                                desc, _ = winreg.QueryValueEx(pk, _KEY_DESC)
                            except OSError:
                                desc = "Audio device"
                            try:
                                adapter, _ = winreg.QueryValueEx(pk, _KEY_ADAPTER)
                            except OSError:
                                adapter = ""
                            out[(flow, sub_id)] = AudioEndpoint(flow, sub_id, str(desc), str(adapter))
                except OSError:
                    continue
    return out


class AudioDeviceWatcher(QObject):
    """Background daemon watcher emitting (plain_english_msg, accent_hex) on plug/unplug."""

    device_changed = Signal(str, str)  # (text, accent_hex)

    def __init__(self, poll_s: float = POLL_S, parent=None) -> None:
        super().__init__(parent)
        self._poll_s = max(0.5, float(poll_s))
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._known: dict[tuple[str, str], AudioEndpoint] = {}

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._known = query_active_endpoints()
        self._thread = threading.Thread(target=self._loop, name="audio-dev-watch", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.5)

    def _loop(self) -> None:
        while not self._stop.wait(self._poll_s):
            try:
                cur = query_active_endpoints()
            except Exception:
                continue
            prev = self._known
            self._known = cur
            if not prev:
                continue
            added = [cur[k] for k in cur if k not in prev]
            removed = [prev[k] for k in prev if k not in cur]
            for ep in added:
                if ep.flow == "in":
                    self.device_changed.emit(f"Mic connected: {ep.label}", "#5EC8F5")
                else:
                    self.device_changed.emit(f"Output active: {ep.label}", "#7EF2A6")
            for ep in removed:
                if ep.flow == "in":
                    self.device_changed.emit(f"Mic removed: {ep.label}", "#FF6161")
                else:
                    self.device_changed.emit(f"Output removed: {ep.label}", "#F5B95E")
