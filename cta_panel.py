"""cta_panel.py - Clipboard to Action panel for Q's Dock v2.

Listens to QGuiApplication.clipboard().dataChanged (zero polling), classifies
URLs vs local media/file paths, and offers one-click actions:
* Download via yt-dlp (1080p MP4 or MP3 audio) into last-chosen download folder
* Persistent folder picker + Open Folder button
* Convert local media to H.264 MP4 via ffmpeg
* Summarize / Ask Q (emits directly to Q's chat dock)
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont, QGuiApplication
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from env_vault import _BackCircleButton
from ui_fx import (
    CODE_FONT,
    UI_FONT,
    CrossfadeIconButton,
    crisp_font,
    load_dock_config,
    save_dock_config,
)

DEFAULT_DOWNLOADS_DIR = Path.home() / "Downloads"
_CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
_URL_RE = re.compile(r"^https?://\S+$", re.IGNORECASE)
_MEDIA_EXTS = {".mov", ".mkv", ".avi", ".webm", ".wmv", ".m4a", ".wav", ".flac", ".ogg", ".mp3", ".mp4"}


def classify_clipboard(raw: str) -> tuple[str, str]:
    """Return (kind, cleaned) where kind is 'url', 'media', 'file', or ''."""
    s = (raw or "").strip().strip('"')
    if not s or "\n" in s or len(s) > 1024:
        return "", ""
    if _URL_RE.match(s):
        return "url", s
    try:
        p = Path(s)
        if p.exists() and p.is_file():
            return ("media" if p.suffix.lower() in _MEDIA_EXTS else "file"), str(p)
    except OSError:
        pass
    return "", ""


def _load_download_dir() -> Path:
    cfg = load_dock_config()
    raw = str(cfg.get("cta_download_dir") or "").strip()
    if raw:
        p = Path(raw)
        if p.exists() and p.is_dir():
            return p
    return DEFAULT_DOWNLOADS_DIR


def _short_dir(p: Path) -> str:
    home = str(Path.home())
    s = str(p)
    if s.lower().startswith(home.lower()):
        return "~" + s[len(home):]
    return s


class CTAPanel(QWidget):
    """Full-cover Clipboard to Action screen inside Q's Dock v2."""

    back_requested = Signal()
    ask_q_requested = Signal(str)          # prompt to route into Chat tab
    clipboard_detected = Signal(str, str)  # (kind, value) for launcher pulse
    _status_msg = Signal(str, str)         # (text, hex_color)

    def __init__(self, on_picking_file: Callable[[bool], None] | None = None, parent=None) -> None:
        super().__init__(parent)
        self._kind = ""
        self._value = ""
        self._fmt = "mp4"   # "mp4" or "mp3"
        self._busy = False
        self._download_dir = _load_download_dir()
        self._on_picking_file = on_picking_file
        self._status_msg.connect(self._set_status)
        self._build_ui()

        cb = QGuiApplication.clipboard()
        if cb is not None:
            cb.dataChanged.connect(self._on_clipboard_changed)
            self._on_clipboard_changed()

    def _build_ui(self) -> None:
        self.setStyleSheet("background: transparent;")
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(12)

        # Header
        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        back = _BackCircleButton()
        back.clicked.connect(self.back_requested.emit)
        hdr.addWidget(back)

        title = QLabel("Clipboard to Action")
        title.setFont(crisp_font(UI_FONT, 15, QFont.Weight.DemiBold))
        title.setStyleSheet("color: #f4f4f6; background: transparent;")
        hdr.addWidget(title)
        hdr.addStretch(1)

        self._badge = QLabel("Waiting")
        self._badge.setFont(crisp_font(UI_FONT, 11, QFont.Weight.DemiBold))
        self._badge.setStyleSheet(
            "background: rgba(255,255,255,20); color: #d4d4dc; "
            "border: 1px solid rgba(255,255,255,48); border-radius: 10px; padding: 3px 10px;"
        )
        hdr.addWidget(self._badge)
        root.addLayout(hdr)

        # Clipboard preview bar
        preview = QFrame()
        preview.setStyleSheet(
            "QFrame { background: rgba(255,255,255,14); border: 1px solid rgba(255,255,255,34); border-radius: 14px; }"
        )
        pl = QHBoxLayout(preview)
        pl.setContentsMargins(12, 10, 9, 10)
        pl.setSpacing(6)

        self._clip_lbl = QLabel("Copy a URL or file path to trigger actions")
        self._clip_lbl.setFont(crisp_font(CODE_FONT, 11, QFont.Weight.Medium))
        self._clip_lbl.setStyleSheet("color: #dcdce4; border: none; background: transparent;")
        pl.addWidget(self._clip_lbl, 1)

        self._btn_mp4 = self._chip_btn("1080p", True)
        self._btn_mp3 = self._chip_btn("MP3", False)
        self._btn_mp4.clicked.connect(lambda: self._set_fmt("mp4"))
        self._btn_mp3.clicked.connect(lambda: self._set_fmt("mp3"))
        pl.addWidget(self._btn_mp4)
        pl.addWidget(self._btn_mp3)
        root.addWidget(preview)

        # 2x2 Action cards (spacious)
        r1 = QHBoxLayout()
        r1.setSpacing(10)
        self._act_dl = self._action_card("Download", "yt-dlp · best MP4 / MP3", "#FFFFFF", primary=True)
        self._act_sum = self._action_card("Summarize", "ask Q for a quick summary", "#5EC8F5")
        self._act_dl.clicked.connect(self._run_ytdlp)
        self._act_sum.clicked.connect(self._run_summarize)
        r1.addWidget(self._act_dl, 1)
        r1.addWidget(self._act_sum, 1)
        root.addLayout(r1, 1)

        r2 = QHBoxLayout()
        r2.setSpacing(10)
        self._act_conv = self._action_card("Convert MP4", "ffmpeg · H.264 AAC", "#D894E0")
        self._act_ask = self._action_card("Ask Q", "send straight to chat dock", "#FF8585")
        self._act_conv.clicked.connect(self._run_ffmpeg)
        self._act_ask.clicked.connect(self._run_ask_q)
        r2.addWidget(self._act_conv, 1)
        r2.addWidget(self._act_ask, 1)
        root.addLayout(r2, 1)

        # Download directory bar (persistent last-used + Open Folder)
        dir_bar = QFrame()
        dir_bar.setStyleSheet(
            "QFrame { background: rgba(12,14,20,165); border: 1px solid rgba(255,255,255,28); border-radius: 12px; }"
        )
        dl = QHBoxLayout(dir_bar)
        dl.setContentsMargins(12, 6, 6, 6)
        dl.setSpacing(8)
        dir_tag = QLabel("Save to")
        dir_tag.setFont(crisp_font(UI_FONT, 11, QFont.Weight.DemiBold))
        dir_tag.setStyleSheet("color: #96a0ac; border: none; background: transparent;")
        self._dir_lbl = QLabel(_short_dir(self._download_dir))
        self._dir_lbl.setFont(crisp_font(CODE_FONT, 11, QFont.Weight.Medium))
        self._dir_lbl.setStyleSheet("color: #e4e8ee; border: none; background: transparent;")
        self._dir_lbl.setToolTip(str(self._download_dir))

        self._pick_btn = CrossfadeIconButton(
            "folder", size=28, accent="#FFFFFF", fg="#C6CED8", stroke=1.8,
            tooltip="Choose download folder (remembered until changed)",
        )
        self._pick_btn.clicked.connect(self._choose_download_dir)

        self._open_btn = CrossfadeIconButton(
            "folder_open", size=28, accent="#7EF2A6", fg="#C6CED8", stroke=1.8,
            tooltip="Open download folder in Explorer",
        )
        self._open_btn.clicked.connect(self._open_download_dir)

        dl.addWidget(dir_tag)
        dl.addWidget(self._dir_lbl, 1)
        dl.addWidget(self._pick_btn)
        dl.addWidget(self._open_btn)
        root.addWidget(dir_bar)

        # Footer status
        foot = QHBoxLayout()
        yt_ok = shutil.which("yt-dlp") is not None
        ff_ok = shutil.which("ffmpeg") is not None
        init_txt = f"yt-dlp {'ok' if yt_ok else 'missing'}  ·  ffmpeg {'ok' if ff_ok else 'missing'}"
        self._status_lbl = QLabel(init_txt)
        self._status_lbl.setFont(crisp_font(CODE_FONT, 10, QFont.Weight.Normal))
        self._status_lbl.setStyleSheet("color: #9aa3ae; background: transparent;")
        foot.addWidget(self._status_lbl, 1)

        clr = QPushButton("Clear")
        clr.setCursor(Qt.CursorShape.PointingHandCursor)
        clr.setFont(crisp_font(UI_FONT, 11, QFont.Weight.Medium))
        clr.setStyleSheet("QPushButton { color: #a1a1aa; background: transparent; border: none; } QPushButton:hover { color: #fff; }")
        clr.clicked.connect(self._clear)
        foot.addWidget(clr)
        root.addLayout(foot)

    def _choose_download_dir(self) -> None:
        if self._on_picking_file is not None:
            self._on_picking_file(True)
        try:
            chosen = QFileDialog.getExistingDirectory(
                self, "Choose Download Folder", str(self._download_dir),
            )
        finally:
            if self._on_picking_file is not None:
                self._on_picking_file(False)
        if not chosen:
            return
        p = Path(chosen)
        if p.exists() and p.is_dir():
            self._download_dir = p
            save_dock_config({"cta_download_dir": str(p)})
            self._dir_lbl.setText(_short_dir(p))
            self._dir_lbl.setToolTip(str(p))
            self._set_status(f"Download folder set to {_short_dir(p)}", "#7ef2a6")

    def _open_download_dir(self) -> None:
        try:
            self._download_dir.mkdir(parents=True, exist_ok=True)
            if sys.platform == "win32":
                os.startfile(str(self._download_dir))  # type: ignore[attr-defined]
            else:
                subprocess.Popen(["xdg-open", str(self._download_dir)])
            self._open_btn.set_icon_name("check", "#7EF2A6")
            from PySide6.QtCore import QTimer
            QTimer.singleShot(900, lambda: self._open_btn.set_icon_name("folder_open", "#C6CED8"))
        except Exception as exc:
            self._set_status(f"Could not open folder: {exc}", "#ff8585")

    def _chip_btn(self, text: str, active: bool) -> QPushButton:
        b = QPushButton(text)
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.setFont(crisp_font(CODE_FONT, 10, QFont.Weight.DemiBold))
        self._style_chip(b, active)
        return b

    def _style_chip(self, btn: QPushButton, active: bool) -> None:
        if active:
            btn.setStyleSheet(
                "QPushButton { background: rgba(255,255,255,54); color: #ffffff; "
                "border: 1px solid rgba(255,255,255,90); border-radius: 7px; padding: 3px 8px; }"
            )
        else:
            btn.setStyleSheet(
                "QPushButton { background: rgba(255,255,255,14); color: #a9b2bc; "
                "border: 1px solid rgba(255,255,255,26); border-radius: 7px; padding: 3px 8px; }"
                "QPushButton:hover { background: rgba(255,255,255,28); color: #fff; }"
            )

    def _action_card(self, title: str, sub: str, accent: str, primary: bool = False) -> QPushButton:
        b = QPushButton(f"{title}\n{sub}")
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.setMinimumHeight(74)
        b.setFont(crisp_font(UI_FONT, 13, QFont.Weight.DemiBold))
        bg = "rgba(255,255,255,26)" if primary else "rgba(255,255,255,13)"
        bd = "rgba(255,255,255,78)" if primary else "rgba(255,255,255,30)"
        b.setStyleSheet(f"""
            QPushButton {{
                background-color: {bg};
                color: {accent};
                border: 1px solid {bd};
                border-radius: 15px;
                padding: 12px 15px;
                text-align: left;
            }}
            QPushButton:hover {{
                background-color: rgba(255,255,255,36);
                border: 1px solid {accent};
            }}
            QPushButton:pressed {{
                background-color: rgba(255,255,255,48);
            }}
        """)
        return b

    def _set_fmt(self, fmt: str) -> None:
        self._fmt = fmt
        self._style_chip(self._btn_mp4, fmt == "mp4")
        self._style_chip(self._btn_mp3, fmt == "mp3")

    def _set_status(self, text: str, color: str = "#c4c6cf") -> None:
        self._status_lbl.setText(text)
        self._status_lbl.setStyleSheet(f"color: {color}; background: transparent;")

    def _clear(self) -> None:
        self._kind = ""
        self._value = ""
        self._badge.setText("Waiting")
        self._clip_lbl.setText("Copy a URL or file path to trigger actions")

    def _on_clipboard_changed(self) -> None:
        cb = QGuiApplication.clipboard()
        if cb is None:
            return
        kind, val = classify_clipboard(cb.text())
        if not kind:
            return
        self._kind = kind
        self._value = val
        label = {"url": "URL detected", "media": "Media file", "file": "File path"}.get(kind, "Ready")
        self._badge.setText(label)
        elided = self._clip_lbl.fontMetrics().elidedText(val, Qt.TextElideMode.ElideMiddle, 320)
        self._clip_lbl.setText(elided)
        self.clipboard_detected.emit(kind, val)

    def _run_ytdlp(self) -> None:
        if self._kind != "url" or not self._value:
            self._set_status("Copy a video/audio URL first", "#ffb86c")
            return
        if self._busy:
            return
        exe = shutil.which("yt-dlp")
        if not exe:
            self._set_status("yt-dlp not found on PATH", "#ff8585")
            return
        ff_exe = shutil.which("ffmpeg")
        self._busy = True
        url = self._value
        fmt = self._fmt
        target_dir = self._download_dir
        target_dir.mkdir(parents=True, exist_ok=True)
        out_tmpl = str(target_dir / "%(title)s [%(id)s].%(ext)s")
        cmd = [exe, "--no-playlist", "--no-update", "--windows-filenames", "-o", out_tmpl]
        if ff_exe:
            cmd += ["--ffmpeg-location", str(Path(ff_exe).parent)]
        if fmt == "mp3":
            cmd += ["-x", "--audio-format", "mp3", url]
        else:
            cmd += [
                "-f", "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/bv*[height<=1080]+ba/b[height<=1080]/best",
                "--merge-output-format", "mp4",
                url,
            ]
        self._set_status(f"Downloading ({fmt.upper()}) to {_short_dir(target_dir)}...", "#5ec8f5")

        def _pick_error(stderr: str, stdout: str) -> str:
            lines = [ln.strip() for ln in (stderr or "").splitlines() if ln.strip()]
            for ln in reversed(lines):
                if "ERROR:" in ln:
                    return ln
            if lines:
                return lines[-1]
            out_lines = [ln.strip() for ln in (stdout or "").splitlines() if ln.strip()]
            return out_lines[-1] if out_lines else "yt-dlp failed"

        def _worker() -> None:
            env = {**os.environ, "PYTHONIOENCODING": "utf-8"}

            def _exec(args: list[str]):
                return subprocess.run(
                    args,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    env=env,
                    timeout=600,
                    creationflags=_CREATE_NO_WINDOW,
                )

            try:
                r = _exec(cmd)
                if r.returncode != 0 and "403" in ((r.stderr or "") + (r.stdout or "")):
                    # YouTube occasionally rejects the default player client; retry once with alternate web clients.
                    retry_cmd = [cmd[0], "--extractor-args", "youtube:player_client=web_safari,web"] + cmd[1:]
                    print(f"[cta] HTTP 403 for {url}; retrying with web_safari/web client...")
                    r = _exec(retry_cmd)
                if r.returncode == 0:
                    combined = (r.stdout or "") + "\n" + (r.stderr or "")
                    if "has already been downloaded" in combined and "Destination:" not in combined:
                        self._status_msg.emit(f"Already exists in {_short_dir(target_dir)}", "#ffb86c")
                    else:
                        self._status_msg.emit(f"Saved {fmt.upper()} to {_short_dir(target_dir)}", "#7ef2a6")
                else:
                    raw_err = _pick_error(r.stderr, r.stdout)
                    print(f"[cta] yt-dlp failed (rc={r.returncode}) for {url}: {raw_err}")
                    if r.stderr:
                        print(f"[cta] stderr:\n{r.stderr.strip()}")
                    self._status_msg.emit(f"Failed: {raw_err[:72]}", "#ff8585")
            except Exception as exc:
                print(f"[cta] yt-dlp error for {url}: {exc!r}")
                self._status_msg.emit(f"Error: {exc}", "#ff8585")
            finally:
                self._busy = False

        threading.Thread(target=_worker, daemon=True).start()

    def _run_ffmpeg(self) -> None:
        if self._kind not in ("media", "file") or not self._value:
            self._set_status("Copy a local media file path first", "#ffb86c")
            return
        if self._busy:
            return
        exe = shutil.which("ffmpeg")
        if not exe:
            self._set_status("ffmpeg not found on PATH", "#ff8585")
            return
        src = Path(self._value)
        dst = src.with_name(src.stem + "_q.mp4")
        self._busy = True
        self._set_status(f"Converting {src.name} -> MP4...", "#d894e0")
        cmd = [exe, "-y", "-i", str(src), "-c:v", "libx264", "-preset", "fast", "-crf", "22", "-c:a", "aac", str(dst)]

        def _worker() -> None:
            try:
                r = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=600,
                    creationflags=_CREATE_NO_WINDOW,
                )
                if r.returncode == 0:
                    self._status_msg.emit(f"Saved {dst.name}", "#7ef2a6")
                else:
                    print(f"[cta] ffmpeg failed (rc={r.returncode}): {(r.stderr or '').strip()[-400:]}")
                    self._status_msg.emit("ffmpeg conversion failed", "#ff8585")
            except Exception as exc:
                print(f"[cta] ffmpeg error: {exc!r}")
                self._status_msg.emit(f"Error: {exc}", "#ff8585")
            finally:
                self._busy = False

        threading.Thread(target=_worker, daemon=True).start()

    def _run_summarize(self) -> None:
        if not self._value:
            self._set_status("Copy a URL or file path first", "#ffb86c")
            return
        self.ask_q_requested.emit(f"Summarize this cleanly: {self._value}")

    def _run_ask_q(self) -> None:
        if not self._value:
            self._set_status("Copy something first", "#ffb86c")
            return
        self.ask_q_requested.emit(self._value)
