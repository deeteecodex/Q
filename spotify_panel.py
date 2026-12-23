"""spotify_panel.py - Spacious Spotify control panel for Q's Dock v2.

Features:
* Default mode: GSMTC (controls Spotify Web in Brave via Windows Global System
  Media Transport Controls + instant Win32 media keys). Zero API key or Premium required.
* Fetches real album artwork thumbnail from GSMTC and renders an ambient tinted
  liquid-glass wash with subtle drifting particles across the spacious player.
* Smooth monotonic timeline tracking so minutes & scrubber stay fluid even when
  Brave leaves GSMTC TimelineProperties.Position frozen at 0:00 or stale.
* Crossfade Play/Pause icon morph.
* Optional mode: API (Premium) — hold the top-right mode pill for 0.75s to switch.
"""

from __future__ import annotations

import base64
import ctypes
import json
import math
import random
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from env_vault import _BackCircleButton, read_env
from ui_fx import CODE_FONT, UI_FONT, crisp_font, draw_vector_icon

HOLD_SWITCH_SECONDS = 0.75
POLL_INTERVAL_MS = 2200

VK_MEDIA_NEXT_TRACK = 0xB0
VK_MEDIA_PREV_TRACK = 0xB1
VK_MEDIA_PLAY_PAUSE = 0xB3
KEYEVENTF_KEYUP = 0x0002

_CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

_GSMTC_PS = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager, Windows.Media.Control, ContentType=WindowsRuntime]
$null = [Windows.Storage.Streams.IRandomAccessStreamWithContentType, Windows.Storage.Streams, ContentType=WindowsRuntime]
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
Function Await($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    $netTask.Result
}
$mgr = Await ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager]::RequestAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager])
$sessions = $mgr.GetSessions()
$target = $null
foreach ($sess in $sessions) {
    $aid = "$($sess.SourceAppUserModelId)".ToLower()
    if ($aid -match 'brave|spotify') { $target = $sess; break }
}
if (-not $target) { $target = $mgr.GetCurrentSession() }
if (-not $target) {
    @{ ok = $false } | ConvertTo-Json -Compress
    exit 0
}
$props = Await ($target.TryGetMediaPropertiesAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties])
$pb = $target.GetPlaybackInfo()
$tl = $target.GetTimelineProperties()
$asStreamMethod = [System.IO.WindowsRuntimeStreamExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsStreamForRead' -and $_.GetParameters().Count -eq 1
} | Select-Object -First 1
$thumbB64 = ""
try {
    if ($props.Thumbnail -ne $null -and $asStreamMethod -ne $null) {
        $stream = Await ($props.Thumbnail.OpenReadAsync()) ([Windows.Storage.Streams.IRandomAccessStreamWithContentType])
        if ($stream -ne $null) {
            $netStream = $asStreamMethod.Invoke($null, @($stream))
            $ms = New-Object System.IO.MemoryStream
            $netStream.CopyTo($ms)
            $bytes = $ms.ToArray()
            $ms.Dispose()
            $netStream.Dispose()
            if ($bytes.Length -gt 0 -and $bytes.Length -lt 3000000) {
                $thumbB64 = [Convert]::ToBase64String($bytes)
            }
        }
    }
} catch { $thumbB64 = "" }
$lastUpd = ""
try { $lastUpd = $tl.LastUpdatedTime.ToString("o") } catch { $lastUpd = "" }
@{
    ok = $true
    app = "$($target.SourceAppUserModelId)"
    title = "$($props.Title)"
    artist = "$($props.Artist)"
    album = "$($props.AlbumTitle)"
    status = "$($pb.PlaybackStatus)"
    pos = [math]::Round($tl.Position.TotalSeconds, 2)
    end = [math]::Round($tl.EndTime.TotalSeconds, 2)
    last_upd = $lastUpd
    thumb = $thumbB64
} | ConvertTo-Json -Compress
"""


def _fmt_time(seconds: float) -> str:
    s = max(0, int(seconds))
    m, sec = divmod(s, 60)
    return f"{m}:{sec:02d}"


def _send_media_key(vk: int) -> None:
    if sys.platform != "win32":
        return
    try:
        u32 = ctypes.windll.user32
        u32.keybd_event(vk, 0, 0, 0)
        u32.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)
    except Exception:
        pass


def _extract_dominant_color(img: QImage) -> QColor:
    """Fast dominant color sampling from thumbnail for ambient glow."""
    if img.isNull():
        return QColor("#1ED760")
    tiny = img.scaled(24, 24, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.FastTransformation)
    r_sum = g_sum = b_sum = w_sum = 0.0
    for y in range(tiny.height()):
        for x in range(tiny.width()):
            c = tiny.pixelColor(x, y)
            # Favor vivid pixels so black/white covers still give a subtle nice tint
            sat = c.hsvSaturationF()
            val = c.valueF()
            if val < 0.14 or val > 0.96:
                continue
            w = 0.25 + sat * 1.6
            r_sum += c.red() * w
            g_sum += c.green() * w
            b_sum += c.blue() * w
            w_sum += w
    if w_sum <= 0.1:
        return QColor("#1ED760")
    out = QColor(int(r_sum / w_sum), int(g_sum / w_sum), int(b_sum / w_sum))
    # Ensure pleasant luminance
    h, s, v, _ = out.getHsvF()
    out.setHsvF(max(0.0, h), min(0.75, max(0.32, s)), min(0.82, max(0.45, v)))
    return out


@dataclass
class MediaSnapshot:
    ok: bool = False
    title: str = ""
    artist: str = ""
    album: str = ""
    app: str = ""
    is_playing: bool = False
    position_s: float = 0.0
    duration_s: float = 0.0
    last_upd: str = ""
    thumb_bytes: bytes = b""
    fetched_at: float = field(default_factory=time.monotonic)


def query_gsmtc() -> MediaSnapshot:
    """Query active Brave / Spotify media session (+ cover art thumbnail) via Windows GSMTC."""
    if sys.platform != "win32":
        return MediaSnapshot()
    try:
        r = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _GSMTC_PS],
            capture_output=True,
            text=True,
            timeout=6.0,
            creationflags=_CREATE_NO_WINDOW,
        )
        if r.returncode != 0 or not r.stdout.strip():
            return MediaSnapshot()
        data = json.loads(r.stdout.strip().splitlines()[-1])
        if not data.get("ok"):
            return MediaSnapshot()
        tb = b""
        raw_b64 = data.get("thumb") or ""
        if raw_b64:
            try:
                tb = base64.b64decode(raw_b64)
            except Exception:
                tb = b""
        return MediaSnapshot(
            ok=True,
            title=str(data.get("title") or "").strip(),
            artist=str(data.get("artist") or "").strip(),
            album=str(data.get("album") or "").strip(),
            app=str(data.get("app") or "").strip(),
            is_playing=str(data.get("status") or "").lower() == "playing",
            position_s=float(data.get("pos") or 0.0),
            duration_s=float(data.get("end") or 0.0),
            last_upd=str(data.get("last_upd") or ""),
            thumb_bytes=tb,
            fetched_at=time.monotonic(),
        )
    except Exception:
        return MediaSnapshot()


class _ModeSwitchPill(QPushButton):
    """Hold 0.75s to toggle between GSMTC · Brave and API · Premium."""

    mode_switched = Signal(str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._mode = "gsmtc"
        self._hovered = False
        self._holding = False
        self._hold_start = 0.0
        self._sweep = 0.0
        self._last_t = time.monotonic()
        self.setFixedSize(166, 26)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Hold 0.75s to switch between GSMTC (Free) and Spotify API (Premium)")

        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)

    @property
    def mode(self) -> str:
        return self._mode

    def enterEvent(self, event) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._holding = True
            self._hold_start = time.monotonic()
            self._last_t = self._hold_start
            if not self._timer.isActive():
                self._timer.start()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._holding = False
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def _tick(self) -> None:
        now = time.monotonic()
        dt = min(0.06, max(0.001, now - self._last_t))
        self._last_t = now
        if self._holding:
            self._sweep = min(1.0, (now - self._hold_start) / HOLD_SWITCH_SECONDS)
            if self._sweep >= 1.0:
                self._holding = False
                self._sweep = 0.0
                self._mode = "api" if self._mode == "gsmtc" else "gsmtc"
                self._timer.stop()
                self.update()
                self.mode_switched.emit(self._mode)
                return
        else:
            self._sweep = max(0.0, self._sweep - dt * 4.0)
            if self._sweep <= 0.001:
                self._sweep = 0.0
                self._timer.stop()
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        w, h = float(self.width()), float(self.height())
        rect = QRectF(0.75, 0.75, w - 1.5, h - 1.5)
        r = rect.height() * 0.5
        path = QPainterPath()
        path.addRoundedRect(rect, r, r)

        accent = QColor("#1ED760") if self._mode == "gsmtc" else QColor("#F5B95E")
        p.save()
        p.setClipPath(path)
        p.fillPath(path, QColor(accent.red(), accent.green(), accent.blue(), 42 if self._hovered else 28))
        if self._sweep > 0.0:
            sx = w * self._sweep
            grad = QLinearGradient(0, 0, sx, 0)
            grad.setColorAt(0.0, QColor(accent.red(), accent.green(), accent.blue(), 70))
            grad.setColorAt(1.0, QColor(244, 247, 255, 175))
            p.fillRect(QRectF(0.0, 0.0, sx, h), grad)
            p.fillRect(QRectF(max(0.0, sx - 2.0), 0.0, 2.0, h), QColor(255, 255, 255, 235))
        p.restore()

        p.setPen(QPen(QColor(accent.red(), accent.green(), accent.blue(), 130 if self._hovered else 85), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(accent)
        p.drawEllipse(QPointF(12.0, h * 0.5), 3.0, 3.0)

        label = "GSMTC · Brave" if self._mode == "gsmtc" else "API · Premium"
        hint = "hold: API" if self._mode == "gsmtc" else "hold: GSMTC"
        p.setFont(crisp_font(UI_FONT, 11, QFont.Weight.DemiBold))
        p.setPen(QColor("#D8FFE5") if self._mode == "gsmtc" else QColor("#FFE8BE"))
        p.drawText(QRectF(20.0, 0.0, 90.0, h), int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), label)

        p.setFont(crisp_font(UI_FONT, 9, QFont.Weight.Medium))
        p.setPen(QColor(210, 224, 216, 175))
        p.drawText(QRectF(96.0, 0.0, w - 106.0, h), int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight), hint)


class _TransportButton(QPushButton):
    """Crisp vector transport button with crossfade morph on Play <-> Pause."""

    def __init__(self, kind: str, size: int = 44, parent=None) -> None:
        super().__init__(parent)
        self._kind = kind
        self._playing = False
        self._blend = 1.0
        self._hovered = False
        self._pressed = False
        self._accent = QColor("#1ED760")
        self._last_t = time.monotonic()
        self.setFixedSize(size, size)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        self._anim = QTimer(self)
        self._anim.setInterval(16)
        self._anim.timeout.connect(self._tick)

    def set_accent(self, color: QColor) -> None:
        self._accent = QColor(color)
        self.update()

    def set_playing(self, playing: bool) -> None:
        if self._playing == playing:
            return
        self._playing = playing
        self._blend = 0.0
        self._last_t = time.monotonic()
        if not self._anim.isActive():
            self._anim.start()
        self.update()

    def _tick(self) -> None:
        now = time.monotonic()
        dt = min(0.05, max(0.001, now - self._last_t))
        self._last_t = now
        self._blend = min(1.0, self._blend + dt * 7.5)
        if self._blend >= 1.0:
            self._anim.stop()
        self.update()

    def enterEvent(self, event) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self._pressed = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = True
            self.update()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        self._pressed = False
        self.update()
        super().mouseReleaseEvent(event)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = float(self.width()), float(self.height())
        cx, cy = w * 0.5, h * 0.5
        a = self._accent

        if self._kind == "play":
            glow = QRadialGradient(cx, cy, w * 0.56)
            glow.setColorAt(0.0, QColor(a.red(), a.green(), a.blue(), 110 if self._hovered else 72))
            glow.setColorAt(1.0, QColor(a.red(), a.green(), a.blue(), 0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(glow)
            p.drawEllipse(QRectF(0, 0, w, h))

            pad = 5.5 if self._pressed else 4.0
            circle = QRectF(pad, pad, w - pad * 2.0, h - pad * 2.0)
            p.setBrush(QColor(255, 255, 255) if not self._hovered else QColor(242, 255, 248))
            p.setPen(QPen(QColor(a.red(), a.green(), a.blue(), 160), 1.2))
            p.drawEllipse(circle)

            t = 1.0 - (1.0 - self._blend) ** 3
            icon_r = QRectF(-w * 0.23, -h * 0.23, w * 0.46, h * 0.46)
            new_ic = "pause" if self._playing else "play"
            old_ic = "play" if self._playing else "pause"
            if t < 1.0:
                p.save()
                p.translate(cx, cy)
                s = 1.0 - 0.35 * t
                p.scale(s, s)
                c = QColor("#0B0C10")
                c.setAlphaF(max(0.0, 1.0 - t))
                draw_vector_icon(p, old_ic, icon_r, c)
                p.restore()
            p.save()
            p.translate(cx, cy)
            s = 0.68 + 0.32 * t
            p.scale(s, s)
            c = QColor("#0B0C10")
            c.setAlphaF(max(0.0, min(1.0, t)))
            draw_vector_icon(p, new_ic, icon_r, c)
            p.restore()
            return

        # Prev / Next glass circle button
        p.setBrush(QColor(255, 255, 255, 34 if self._hovered else 14))
        p.setPen(QPen(QColor(255, 255, 255, 64 if self._hovered else 28), 1.0))
        pad = 3.0 if self._pressed else 2.0
        p.drawEllipse(QRectF(pad, pad, w - pad * 2.0, h - pad * 2.0))

        p.setBrush(QColor(250, 250, 252) if self._hovered else QColor(214, 218, 226))
        p.setPen(Qt.PenStyle.NoPen)
        if self._kind == "prev":
            p.drawRoundedRect(QRectF(cx - 6.5, cy - 6.0, 2.5, 12.0), 1.1, 1.1)
            tri = QPainterPath()
            tri.moveTo(cx + 6.2, cy - 6.0)
            tri.lineTo(cx - 3.0, cy)
            tri.lineTo(cx + 6.2, cy + 6.0)
            tri.closeSubpath()
            p.drawPath(tri)
        else:
            p.drawRoundedRect(QRectF(cx + 4.0, cy - 6.0, 2.5, 12.0), 1.1, 1.1)
            tri = QPainterPath()
            tri.moveTo(cx - 6.2, cy - 6.0)
            tri.lineTo(cx + 3.0, cy)
            tri.lineTo(cx - 6.2, cy + 6.0)
            tri.closeSubpath()
            p.drawPath(tri)


class _AlbumArtTile(QWidget):
    """Crisp rounded album art card — shows real GSMTC cover art or minimal obsidian/emerald fallback."""

    def __init__(self, size: int = 128, parent=None) -> None:
        super().__init__(parent)
        self._pixmap = QPixmap()
        self._accent = QColor("#1ED760")
        self._playing = False
        self.setFixedSize(size, size)

    def set_artwork(self, pix: QPixmap, accent: QColor) -> None:
        self._pixmap = pix
        self._accent = QColor(accent)
        self.update()

    def set_playing(self, playing: bool) -> None:
        if self._playing != playing:
            self._playing = playing
            self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        w, h = float(self.width()), float(self.height())
        rect = QRectF(4.0, 4.0, w - 8.0, h - 8.0)
        rad = 22.0
        path = QPainterPath()
        path.addRoundedRect(rect, rad, rad)

        # Soft halo shadow behind cover art
        a = self._accent
        glow = QRadialGradient(w * 0.5, h * 0.54, w * 0.52)
        glow.setColorAt(0.0, QColor(a.red(), a.green(), a.blue(), 110 if self._playing else 55))
        glow.setColorAt(1.0, QColor(a.red(), a.green(), a.blue(), 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(glow)
        p.drawEllipse(QRectF(0, 0, w, h))

        p.save()
        p.setClipPath(path)
        if not self._pixmap.isNull():
            scaled = self._pixmap.scaled(
                int(rect.width()), int(rect.height()),
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
            )
            sx = (scaled.width() - rect.width()) * 0.5
            sy = (scaled.height() - rect.height()) * 0.5
            p.drawPixmap(rect, scaled, QRectF(sx, sy, rect.width(), rect.height()))
        else:
            bg = QLinearGradient(0, 0, w, h)
            bg.setColorAt(0.0, QColor(20, 46, 32))
            bg.setColorAt(1.0, QColor(11, 14, 18))
            p.fillPath(path, bg)
            cx, cy = w * 0.5, h * 0.5
            for r, alpha in ((34.0, 70), (23.0, 110), (13.0, 165)):
                p.setPen(QPen(QColor(30, 215, 96, alpha), 1.6))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawEllipse(QPointF(cx, cy), r, r)
            p.setBrush(QColor("#1ED760"))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QPointF(cx, cy), 4.2, 4.2)
        p.restore()

        # Subtle liquid-glass rim highlight
        rim = QLinearGradient(0, rect.top(), 0, rect.bottom())
        rim.setColorAt(0.0, QColor(255, 255, 255, 115))
        rim.setColorAt(0.5, QColor(a.red(), a.green(), a.blue(), 80))
        rim.setColorAt(1.0, QColor(255, 255, 255, 28))
        p.setPen(QPen(rim, 1.2))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)


class _ProgressBar(QWidget):
    """Spacious emerald/accent-tinted scrubber bar."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._frac = 0.0
        self._accent = QColor("#1ED760")
        self.setFixedHeight(14)

    def set_accent(self, color: QColor) -> None:
        self._accent = QColor(color)
        self.update()

    def set_fraction(self, frac: float) -> None:
        clamped = max(0.0, min(1.0, frac))
        if abs(clamped - self._frac) >= 0.0015:
            self._frac = clamped
            self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w = float(self.width())
        cy = self.height() * 0.5
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 42))
        p.drawRoundedRect(QRectF(0.0, cy - 2.5, w, 5.0), 2.5, 2.5)
        if self._frac > 0.004:
            fw = max(5.0, w * self._frac)
            a = self._accent
            grad = QLinearGradient(0, 0, fw, 0)
            grad.setColorAt(0.0, QColor(a.red(), a.green(), a.blue(), 220))
            grad.setColorAt(1.0, QColor(242, 255, 248, 245))
            p.setBrush(grad)
            p.drawRoundedRect(QRectF(0.0, cy - 2.5, fw, 5.0), 2.5, 2.5)
            # Subtle playhead dot
            p.setBrush(QColor(255, 255, 255, 245))
            p.drawEllipse(QPointF(min(w - 4.0, max(4.0, fw)), cy), 4.2, 4.2)


class _AmbientStage(QFrame):
    """Spacious smoked liquid-glass stage with album-art tint wash + subtle floating particles."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._accent = QColor("#1ED760")
        self._playing = False
        self._bg_tint = QPixmap()
        self._particles = [
            {
                "x": random.random(),
                "y": random.random(),
                "vx": random.uniform(-0.012, 0.012),
                "vy": random.uniform(-0.022, -0.006),
                "r": random.uniform(1.3, 3.0),
                "a": random.uniform(0.10, 0.28),
                "ph": random.uniform(0.0, math.tau),
            }
            for _ in range(22)
        ]
        self._last_t = time.monotonic()
        self._timer = QTimer(self)
        self._timer.setInterval(33)  # ~30fps calm ambient drift
        self._timer.timeout.connect(self._tick)

    def start(self) -> None:
        self._last_t = time.monotonic()
        if not self._timer.isActive():
            self._timer.start()

    def stop(self) -> None:
        self._timer.stop()

    def set_playing(self, playing: bool) -> None:
        self._playing = playing
        self.update()

    def set_theme(self, accent: QColor, blurred_bg: QPixmap) -> None:
        self._accent = QColor(accent)
        self._bg_tint = blurred_bg
        self.update()

    def _tick(self) -> None:
        now = time.monotonic()
        dt = min(0.08, max(0.001, now - self._last_t))
        self._last_t = now
        speed = 1.0 if self._playing else 0.35
        for pt in self._particles:
            pt["x"] = (pt["x"] + pt["vx"] * dt * speed) % 1.0
            pt["y"] += pt["vy"] * dt * speed
            pt["ph"] += dt * 1.4
            if pt["y"] < -0.04:
                pt["y"] = 1.04
                pt["x"] = random.random()
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        w, h = float(self.width()), float(self.height())
        rect = QRectF(0.75, 0.75, w - 1.5, h - 1.5)
        rad = 22.0
        path = QPainterPath()
        path.addRoundedRect(rect, rad, rad)

        p.save()
        p.setClipPath(path)

        # Base smoked glass fill
        p.fillPath(path, QColor(12, 14, 19, 178))

        # Ultra-soft stretched artwork wash (mirrors Quick Settings vibe inside smoked glass)
        if not self._bg_tint.isNull():
            p.setOpacity(0.24)
            p.drawPixmap(rect, self._bg_tint, QRectF(0, 0, self._bg_tint.width(), self._bg_tint.height()))
            p.setOpacity(1.0)

        a = self._accent
        g1 = QRadialGradient(w * 0.28, h * 0.32, w * 0.65)
        g1.setColorAt(0.0, QColor(a.red(), a.green(), a.blue(), 82 if self._playing else 42))
        g1.setColorAt(1.0, QColor(a.red(), a.green(), a.blue(), 0))
        p.fillRect(rect, g1)

        g2 = QRadialGradient(w * 0.86, h * 0.85, w * 0.52)
        g2.setColorAt(0.0, QColor(a.red(), a.green(), a.blue(), 42 if self._playing else 20))
        g2.setColorAt(1.0, QColor(0, 0, 0, 0))
        p.fillRect(rect, g2)

        # Subtle floating particles
        p.setPen(Qt.PenStyle.NoPen)
        now_mul = 1.0 if self._playing else 0.55
        for pt in self._particles:
            twinkle = 0.65 + 0.35 * math.sin(pt["ph"])
            alpha = int(max(12, min(115, 255 * pt["a"] * twinkle * now_mul)))
            c = QColor(a.red(), a.green(), a.blue(), alpha)
            px = pt["x"] * w
            py = pt["y"] * h
            r = pt["r"]
            p.setBrush(c)
            p.drawEllipse(QPointF(px, py), r, r)

        p.restore()

        # Subtle gradient liquid-glass border
        rim = QLinearGradient(0, 0, w, h)
        rim.setColorAt(0.0, QColor(a.red(), a.green(), a.blue(), 130))
        rim.setColorAt(0.5, QColor(255, 255, 255, 58))
        rim.setColorAt(1.0, QColor(a.red(), a.green(), a.blue(), 42))
        p.setPen(QPen(rim, 1.15))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)


class SpotifyPanel(QWidget):
    """Spacious full-cover Spotify player inside Q's Dock v2 (no lyrics, real cover art + particles)."""

    back_requested = Signal()
    open_keys_requested = Signal()
    _media_ready = Signal(object)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._snap = MediaSnapshot()
        self._track_key = ""
        self._last_thumb_len = -1
        self._last_reported_pos = -1.0
        self._last_reported_upd = ""
        self._elapsed_base = 0.0
        self._elapsed_anchor = time.monotonic()
        self._poll_busy = False
        self._active = False
        self._accent = QColor("#1ED760")

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(POLL_INTERVAL_MS)
        self._poll_timer.timeout.connect(self._request_poll)

        self._clock_timer = QTimer(self)
        self._clock_timer.setInterval(250)
        self._clock_timer.timeout.connect(self._tick_timeline)

        self._media_ready.connect(self._on_media_ready)
        self._build_ui()

    def _build_ui(self) -> None:
        self.setStyleSheet("background: transparent;")
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        # ---- Header: [←] Spotify     [GSMTC · Brave | hold: API] ----
        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        back_btn = _BackCircleButton()
        back_btn.clicked.connect(self.back_requested.emit)
        hdr.addWidget(back_btn)

        title = QLabel("Spotify")
        title.setFont(crisp_font(UI_FONT, 15, QFont.Weight.DemiBold))
        title.setStyleSheet("color: #e7f8ee; background: transparent;")
        hdr.addWidget(title)
        hdr.addStretch(1)

        self._mode_pill = _ModeSwitchPill()
        self._mode_pill.mode_switched.connect(self._on_mode_switched)
        hdr.addWidget(self._mode_pill)
        root.addLayout(hdr)

        # ---- API mode notice banner (smooth sweep-up/down reveal) ----
        self._api_banner = QFrame()
        self._api_banner.setMaximumHeight(0)
        self._api_banner.setStyleSheet("""
            QFrame {
                background-color: rgba(245, 185, 94, 24);
                border: 1px solid rgba(245, 185, 94, 88);
                border-radius: 10px;
            }
        """)
        ab = QHBoxLayout(self._api_banner)
        ab.setContentsMargins(10, 5, 8, 5)
        ab_lbl = QLabel("Add SPOTIFY_CLIENT_ID in Keys vault to enable Premium Web API")
        ab_lbl.setFont(crisp_font(UI_FONT, 11, QFont.Weight.Medium))
        ab_lbl.setStyleSheet("color: #ffe6b8; border: none; background: transparent;")
        ab_btn = QPushButton("Open Keys")
        ab_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        ab_btn.setFont(crisp_font(UI_FONT, 10, QFont.Weight.DemiBold))
        ab_btn.setStyleSheet("""
            QPushButton {
                background: rgba(245, 185, 94, 48); color: #ffffff;
                border: 1px solid rgba(245, 185, 94, 120); border-radius: 8px; padding: 3px 9px;
            }
            QPushButton:hover { background: rgba(245, 185, 94, 80); }
        """)
        ab_btn.clicked.connect(self.open_keys_requested.emit)
        ab.addWidget(ab_lbl, 1)
        ab.addWidget(ab_btn)
        self._api_banner.hide()
        self._banner_anim = None
        root.addWidget(self._api_banner)

        # ---- Spacious Ambient Player Stage (takes full remaining space) ----
        self._stage = _AmbientStage()
        sl = QVBoxLayout(self._stage)
        sl.setContentsMargins(24, 24, 24, 22)
        sl.setSpacing(14)

        sl.addStretch(1)

        # Centered album art + track metadata row
        art_wrap = QHBoxLayout()
        art_wrap.setSpacing(20)
        self._art = _AlbumArtTile(size=128)
        art_wrap.addWidget(self._art, 0, Qt.AlignmentFlag.AlignVCenter)

        meta = QVBoxLayout()
        meta.setSpacing(5)
        self._source_lbl = QLabel("BRAVE · NOW PLAYING")
        self._source_lbl.setFont(crisp_font(CODE_FONT, 10, QFont.Weight.DemiBold))
        self._source_lbl.setStyleSheet("color: #8ee8ac; letter-spacing: 0.8px; border: none; background: transparent;")
        self._title_lbl = QLabel("Nothing playing")
        self._title_lbl.setWordWrap(True)
        self._title_lbl.setFont(crisp_font(UI_FONT, 20, QFont.Weight.DemiBold))
        self._title_lbl.setStyleSheet("color: #ffffff; border: none; background: transparent;")
        self._artist_lbl = QLabel("Open Spotify Web in Brave")
        self._artist_lbl.setWordWrap(True)
        self._artist_lbl.setFont(crisp_font(UI_FONT, 13, QFont.Weight.Medium))
        self._artist_lbl.setStyleSheet("color: #c2d0c8; border: none; background: transparent;")
        self._album_lbl = QLabel("")
        self._album_lbl.setFont(crisp_font(UI_FONT, 11, QFont.Weight.Normal))
        self._album_lbl.setStyleSheet("color: #90a09a; border: none; background: transparent;")
        meta.addStretch(1)
        meta.addWidget(self._source_lbl)
        meta.addWidget(self._title_lbl)
        meta.addWidget(self._artist_lbl)
        meta.addWidget(self._album_lbl)
        meta.addStretch(1)
        art_wrap.addLayout(meta, 1)
        sl.addLayout(art_wrap)

        sl.addStretch(1)

        # Progress bar + timestamps
        prog_row = QHBoxLayout()
        prog_row.setSpacing(10)
        self._pos_lbl = QLabel("0:00")
        self._pos_lbl.setFont(crisp_font(CODE_FONT, 11, QFont.Weight.Medium))
        self._pos_lbl.setStyleSheet("color: #c6d0cc; border: none; background: transparent;")
        self._bar = _ProgressBar()
        self._end_lbl = QLabel("0:00")
        self._end_lbl.setFont(crisp_font(CODE_FONT, 11, QFont.Weight.Medium))
        self._end_lbl.setStyleSheet("color: #9ca8a4; border: none; background: transparent;")
        prog_row.addWidget(self._pos_lbl)
        prog_row.addWidget(self._bar, 1)
        prog_row.addWidget(self._end_lbl)
        sl.addLayout(prog_row)

        # Transport controls centered with generous breathing room
        ctrl = QHBoxLayout()
        ctrl.setSpacing(22)
        ctrl.addStretch(1)
        self._btn_prev = _TransportButton("prev", size=44)
        self._btn_play = _TransportButton("play", size=58)
        self._btn_next = _TransportButton("next", size=44)
        self._btn_prev.clicked.connect(lambda: _send_media_key(VK_MEDIA_PREV_TRACK))
        self._btn_play.clicked.connect(self._on_play_pause)
        self._btn_next.clicked.connect(lambda: _send_media_key(VK_MEDIA_NEXT_TRACK))
        ctrl.addWidget(self._btn_prev)
        ctrl.addWidget(self._btn_play)
        ctrl.addWidget(self._btn_next)
        ctrl.addStretch(1)
        sl.addLayout(ctrl)

        root.addWidget(self._stage, 1)

    def start_polling(self) -> None:
        self._active = True
        self._update_api_banner()
        self._stage.start()
        self._request_poll()
        if not self._poll_timer.isActive():
            self._poll_timer.start()
        if not self._clock_timer.isActive():
            self._clock_timer.start()

    def stop_polling(self) -> None:
        self._active = False
        self._poll_timer.stop()
        self._clock_timer.stop()
        self._stage.stop()

    def _on_mode_switched(self, mode: str) -> None:
        self._update_api_banner()
        self._request_poll()

    def _update_api_banner(self) -> None:
        from PySide6.QtCore import QEasingCurve, QPropertyAnimation
        show_banner = False
        if self._mode_pill.mode == "api":
            env = read_env()
            show_banner = not bool(env.get("SPOTIFY_CLIENT_ID", "").strip())
        target_h = 36 if show_banner else 0
        if self._banner_anim is not None:
            self._banner_anim.stop()
        if show_banner:
            self._api_banner.show()
        anim = QPropertyAnimation(self._api_banner, b"maximumHeight", self)
        anim.setDuration(260)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.setStartValue(self._api_banner.maximumHeight())
        anim.setEndValue(target_h)
        if not show_banner:
            anim.finished.connect(lambda: self._api_banner.hide() if self._api_banner.maximumHeight() == 0 else None)
        self._banner_anim = anim
        anim.start()

    def _current_elapsed(self) -> float:
        pos = self._elapsed_base
        if self._snap.is_playing:
            pos += max(0.0, time.monotonic() - self._elapsed_anchor)
        if self._snap.duration_s > 0:
            pos = min(self._snap.duration_s, pos)
        return max(0.0, pos)

    def _on_play_pause(self) -> None:
        _send_media_key(VK_MEDIA_PLAY_PAUSE)
        if self._snap.ok:
            # Freeze or resume our local smooth clock instantaneously
            self._elapsed_base = self._current_elapsed()
            self._elapsed_anchor = time.monotonic()
            self._snap.is_playing = not self._snap.is_playing
            self._art.set_playing(self._snap.is_playing)
            self._btn_play.set_playing(self._snap.is_playing)
            self._stage.set_playing(self._snap.is_playing)

    def _request_poll(self) -> None:
        if not self._active or self._poll_busy:
            return
        self._poll_busy = True

        def _worker() -> None:
            snap = query_gsmtc()
            self._media_ready.emit(snap)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_media_ready(self, snap: MediaSnapshot) -> None:
        self._poll_busy = False
        now = time.monotonic()

        if not snap.ok:
            self._snap = snap
            self._track_key = ""
            self._last_thumb_len = -1
            self._title_lbl.setText("Nothing playing")
            self._artist_lbl.setText("Open Spotify Web in Brave")
            self._album_lbl.setText("")
            self._source_lbl.setText("WAITING FOR MEDIA")
            self._art.set_artwork(QPixmap(), QColor("#1ED760"))
            self._art.set_playing(False)
            self._btn_play.set_playing(False)
            self._stage.set_playing(False)
            self._stage.set_theme(QColor("#1ED760"), QPixmap())
            self._pos_lbl.setText("0:00")
            self._end_lbl.setText("0:00")
            self._bar.set_fraction(0.0)
            return

        key = f"{snap.artist}|||{snap.title}"
        is_new_track = key != self._track_key
        was_playing = self._snap.is_playing
        self._snap = snap

        # Smart timeline clock (resilient to Brave leaving GSMTC position frozen)
        if is_new_track:
            self._track_key = key
            self._elapsed_base = snap.position_s if snap.position_s > 0 else 0.0
            self._elapsed_anchor = now
            self._last_reported_pos = snap.position_s
            self._last_reported_upd = snap.last_upd
        else:
            predicted = self._elapsed_base + (max(0.0, now - self._elapsed_anchor) if was_playing else 0.0)
            pos_changed = (
                snap.last_upd != self._last_reported_upd
                or abs(snap.position_s - self._last_reported_pos) >= 1.5
            )
            if pos_changed and snap.position_s > 0.0 and abs(snap.position_s - predicted) > 2.2:
                self._elapsed_base = snap.position_s
                self._elapsed_anchor = now
            elif was_playing != snap.is_playing:
                self._elapsed_base = predicted
                self._elapsed_anchor = now
            self._last_reported_pos = snap.position_s
            self._last_reported_upd = snap.last_upd

        # Real GSMTC album artwork + ambient color wash
        if snap.thumb_bytes and (is_new_track or len(snap.thumb_bytes) != self._last_thumb_len):
            self._last_thumb_len = len(snap.thumb_bytes)
            img = QImage()
            if img.loadFromData(snap.thumb_bytes):
                accent = _extract_dominant_color(img)
                pix = QPixmap.fromImage(img)
                # Cheap smooth blur-like down/up scale for ambient stage backdrop
                tiny = img.scaled(12, 12, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
                bg_pix = QPixmap.fromImage(tiny.scaled(96, 96, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation))
                self._accent = accent
                self._art.set_artwork(pix, accent)
                self._bar.set_accent(accent)
                self._btn_play.set_accent(accent)
                self._stage.set_theme(accent, bg_pix)
                self._source_lbl.setStyleSheet(f"color: {accent.lighter(135).name()}; letter-spacing: 0.8px; border: none; background: transparent;")
        elif is_new_track and not snap.thumb_bytes:
            self._last_thumb_len = 0
            self._accent = QColor("#1ED760")
            self._art.set_artwork(QPixmap(), self._accent)
            self._bar.set_accent(self._accent)
            self._btn_play.set_accent(self._accent)
            self._stage.set_theme(self._accent, QPixmap())
            self._source_lbl.setStyleSheet("color: #8ee8ac; letter-spacing: 0.8px; border: none; background: transparent;")

        app_name = "BRAVE" if "brave" in snap.app.lower() else ("SPOTIFY" if "spotify" in snap.app.lower() else "MEDIA")
        self._source_lbl.setText(f"{app_name} · {'PLAYING' if snap.is_playing else 'PAUSED'}")
        self._title_lbl.setText(snap.title or "Unknown track")
        self._artist_lbl.setText(snap.artist or app_name.title())
        self._album_lbl.setText(snap.album)
        self._album_lbl.setVisible(bool(snap.album))
        self._art.set_playing(snap.is_playing)
        self._btn_play.set_playing(snap.is_playing)
        self._stage.set_playing(snap.is_playing)
        self._end_lbl.setText(_fmt_time(snap.duration_s))
        self._tick_timeline()

    def _tick_timeline(self) -> None:
        if not self._snap.ok:
            return
        pos = self._current_elapsed()
        if self._snap.duration_s > 0:
            self._bar.set_fraction(pos / self._snap.duration_s)
        else:
            self._bar.set_fraction(0.0)
        self._pos_lbl.setText(_fmt_time(pos))
