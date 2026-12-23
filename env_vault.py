"""env_vault.py - Atomic .env editor panel for Q's Dock v2 API Keys vault.

Reads/writes .env safely while preserving comments, blank lines, ordering, and
untouched keys (e.g. OPENAI_TOPUP_USD / OPENAI_TOPUP_DATE). Each row supports
masked editing with a painted eye/eye-slash reveal toggle, and "Save & Quit"
writes atomically before invoking the same shutdown hook as Ctrl+Alt+Q.
"""

from __future__ import annotations

import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

UI_FONT = "Google Sans"
CODE_FONT = "Google Sans Code"
DEFAULT_ENV_PATH = Path(__file__).parent / ".env"


@dataclass(frozen=True)
class KeySpec:
    name: str
    hint: str
    required: bool = False


KEY_SPECS: tuple[KeySpec, ...] = (
    KeySpec("OPENAI_API_KEY", "brain & vision", required=True),
    KeySpec("ELEVENLABS_API_KEY", "voice TTS", required=True),
    KeySpec("SPOTIFY_CLIENT_ID", "optional · Premium API mode"),
    KeySpec("OPENAI_ADMIN_KEY", "optional · cost tracking"),
    KeySpec("ELEVENLABS_VOICE_ID", "optional · voice ID"),
)

_ENV_LINE_RE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$")


def _strip_quotes(raw: str) -> str:
    s = raw.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ('"', "'"):
        return s[1:-1]
    return s


def _format_env_value(val: str) -> str:
    s = val.strip()
    if not s:
        return ""
    if any(ch in s for ch in (" ", "\t", "#", '"', "'")):
        escaped = s.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return s


def read_env(path: Path = DEFAULT_ENV_PATH) -> dict[str, str]:
    """Read key -> unquoted value pairs from a .env file."""
    data: dict[str, str] = {}
    if not path.exists():
        return data
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.lstrip().startswith("#"):
            continue
        m = _ENV_LINE_RE.match(line)
        if not m:
            continue
        data[m.group(1)] = _strip_quotes(m.group(2))
    return data


def write_env_updates(updates: dict[str, str], path: Path = DEFAULT_ENV_PATH) -> None:
    """Atomically update keys in .env while preserving comments and other keys."""
    existing_lines: list[str] = []
    if path.exists():
        existing_lines = path.read_text(encoding="utf-8", errors="replace").splitlines()

    remaining = {k: v.strip() for k, v in updates.items()}
    new_lines: list[str] = []

    for line in existing_lines:
        if line.lstrip().startswith("#"):
            new_lines.append(line)
            continue
        m = _ENV_LINE_RE.match(line)
        if not m:
            new_lines.append(line)
            continue
        key = m.group(1)
        if key in remaining:
            val = remaining.pop(key)
            if val:
                new_lines.append(f"{key}={_format_env_value(val)}")
            # Empty cleared optional key: remove the line cleanly
            continue
        new_lines.append(line)

    for key, val in remaining.items():
        if val:
            new_lines.append(f"{key}={_format_env_value(val)}")

    content = "\n".join(new_lines) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".env.tmp.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _crisp_font(family: str, px: int, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
    f = QFont(family)
    if family == CODE_FONT:
        f.setFamilies([CODE_FONT, "Cascadia Mono", "Consolas"])
    else:
        f.setFamilies([UI_FONT, "Segoe UI Variable", "Segoe UI"])
    f.setPixelSize(px)
    f.setWeight(weight)
    f.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    f.setStyleStrategy(QFont.StyleStrategy.PreferAntialias | QFont.StyleStrategy.PreferQuality)
    return f


class _EyeToggleButton(QPushButton):
    """Crisp vector eye / eye-slash button for revealing masked API keys."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._hovered = False
        self.setCheckable(True)
        self.setFixedSize(26, 26)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Show / hide key")

    def enterEvent(self, event) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)

        bg_a = 48 if self._hovered else 22
        p.setBrush(QColor(255, 255, 255, bg_a))
        p.setPen(QPen(QColor(255, 255, 255, 62 if self._hovered else 30), 1.0))
        p.drawRoundedRect(rect, 13.0, 13.0)

        cx, cy = self.width() * 0.5, self.height() * 0.5
        col = QColor(245, 185, 94) if self.isChecked() else QColor(224, 226, 232)
        p.setPen(QPen(col, 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(Qt.BrushStyle.NoBrush)

        eye = QPainterPath()
        eye.moveTo(cx - 6.0, cy)
        eye.quadTo(cx, cy - 4.8, cx + 6.0, cy)
        eye.quadTo(cx, cy + 4.8, cx - 6.0, cy)
        p.drawPath(eye)

        p.setBrush(col)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QPointF(cx, cy), 1.9, 1.9)

        if not self.isChecked():
            # Masked state shows clean diagonal slash
            p.setPen(QPen(col, 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(QPointF(cx - 5.2, cy + 4.8), QPointF(cx + 5.2, cy - 4.8))


class _BackCircleButton(QPushButton):
    """Minimal smoked-glass circle back arrow button (shared look across dock views)."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._hovered = False
        self.setFixedSize(28, 28)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Back to main menu")

    def enterEvent(self, event) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(0.75, 0.75, self.width() - 1.5, self.height() - 1.5)
        p.setBrush(QColor(255, 255, 255, 44 if self._hovered else 22))
        p.setPen(QPen(QColor(255, 255, 255, 84 if self._hovered else 44), 1.0))
        p.drawEllipse(rect)

        cx, cy = self.width() * 0.5, self.height() * 0.5
        p.setPen(QPen(QColor(244, 244, 246), 1.65, Qt.PenStyle.SolidLine,
                      Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.drawLine(QPointF(cx + 4.5, cy), QPointF(cx - 4.0, cy))
        p.drawLine(QPointF(cx - 0.5, cy - 3.8), QPointF(cx - 4.5, cy))
        p.drawLine(QPointF(cx - 0.5, cy + 3.8), QPointF(cx - 4.5, cy))


class KeysVaultPanel(QWidget):
    """Full-cover API Keys (.env) editor inside Q's Dock v2."""

    back_requested = Signal()

    def __init__(self, env_path: Path = DEFAULT_ENV_PATH, parent=None) -> None:
        super().__init__(parent)
        self._env_path = env_path
        self._inputs: dict[str, QLineEdit] = {}
        self._dots: dict[str, QFrame] = {}
        self._eyes: dict[str, _EyeToggleButton] = {}
        self.on_save_and_quit: Callable[[], None] = lambda: None

        self._build_ui()
        self.reload_keys()

    def _build_ui(self) -> None:
        self.setStyleSheet("background: transparent;")
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)

        # ---- Header: [←]  API Keys   [.env vault] ----
        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        back_btn = _BackCircleButton()
        back_btn.clicked.connect(self.back_requested.emit)
        hdr.addWidget(back_btn)

        title = QLabel("API Keys")
        title.setFont(_crisp_font(UI_FONT, 14, QFont.Weight.DemiBold))
        title.setStyleSheet("color: #fcf4e4; background: transparent;")
        hdr.addWidget(title)
        hdr.addStretch(1)

        pill = QLabel(".env vault")
        pill.setFont(_crisp_font(CODE_FONT, 11, QFont.Weight.DemiBold))
        pill.setStyleSheet(
            "background-color: rgba(245, 185, 94, 34); color: #ffe6b8; "
            "border: 1px solid rgba(245, 185, 94, 88); border-radius: 10px; padding: 2px 10px;"
        )
        hdr.addWidget(pill)
        root.addLayout(hdr)

        # ---- Scrollable key rows ----
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setStyleSheet("""
            QScrollArea { background: transparent; border: none; }
            QScrollBar:vertical { background: transparent; width: 6px; margin: 2px 0; }
            QScrollBar::handle:vertical { background: rgba(255,255,255,44); border-radius: 3px; }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }
        """)

        host = QWidget()
        host.setStyleSheet("background: transparent;")
        list_lay = QVBoxLayout(host)
        list_lay.setContentsMargins(0, 2, 2, 2)
        list_lay.setSpacing(6)

        for spec in KEY_SPECS:
            row_card = QFrame()
            border_rgba = "rgba(245, 185, 94, 52)" if spec.name == "SPOTIFY_CLIENT_ID" else "rgba(255, 255, 255, 28)"
            bg_rgba = "rgba(245, 185, 94, 15)" if spec.name == "SPOTIFY_CLIENT_ID" else "rgba(255, 255, 255, 13)"
            row_card.setStyleSheet(f"""
                QFrame {{
                    background-color: {bg_rgba};
                    border: 1px solid {border_rgba};
                    border-radius: 12px;
                }}
            """)
            rl = QHBoxLayout(row_card)
            rl.setContentsMargins(11, 7, 8, 7)
            rl.setSpacing(8)

            col = QVBoxLayout()
            col.setSpacing(2)

            top = QHBoxLayout()
            top.setSpacing(6)
            dot = QFrame()
            dot.setFixedSize(6, 6)
            dot.setStyleSheet("background-color: #8a939e; border-radius: 3px; border: none;")
            self._dots[spec.name] = dot
            top.addWidget(dot, 0, Qt.AlignmentFlag.AlignVCenter)

            lbl = QLabel(spec.name)
            lbl.setFont(_crisp_font(CODE_FONT, 11, QFont.Weight.DemiBold))
            lbl.setStyleSheet("color: #eef1f5; border: none; background: transparent;")
            top.addWidget(lbl)

            hint = QLabel(spec.hint)
            hint.setFont(_crisp_font(UI_FONT, 11, QFont.Weight.Normal))
            hint.setStyleSheet("color: #9aa3ae; border: none; background: transparent;")
            top.addWidget(hint)
            top.addStretch(1)
            col.addLayout(top)

            edit = QLineEdit()
            edit.setFont(_crisp_font(CODE_FONT, 12, QFont.Weight.Normal))
            edit.setEchoMode(QLineEdit.EchoMode.Password)
            edit.setPlaceholderText("Not set")
            edit.setStyleSheet(
                "QLineEdit { background: transparent; color: #f6f7f9; border: none; "
                "padding: 1px 0px; selection-background-color: rgba(245, 185, 94, 110); }"
            )
            edit.textChanged.connect(lambda txt, name=spec.name: self._sync_dot(name, txt))
            self._inputs[spec.name] = edit
            col.addWidget(edit)

            rl.addLayout(col, 1)

            eye = _EyeToggleButton()
            eye.toggled.connect(lambda shown, e=edit: e.setEchoMode(
                QLineEdit.EchoMode.Normal if shown else QLineEdit.EchoMode.Password
            ))
            self._eyes[spec.name] = eye
            rl.addWidget(eye, 0, Qt.AlignmentFlag.AlignVCenter)

            list_lay.addWidget(row_card)

        list_lay.addStretch(1)
        scroll.setWidget(host)
        root.addWidget(scroll, 1)

        # ---- Footer: status note + Save & Quit ----
        foot = QHBoxLayout()
        foot.setContentsMargins(2, 2, 2, 0)
        foot.setSpacing(8)

        note_col = QVBoxLayout()
        note_col.setSpacing(1)
        self._status_lbl = QLabel("Relaunch Q with Ctrl+Alt+Space after saving")
        self._status_lbl.setFont(_crisp_font(UI_FONT, 11, QFont.Weight.Medium))
        self._status_lbl.setStyleSheet("color: #c4c6cf; background: transparent;")
        path_lbl = QLabel(str(self._env_path))
        path_lbl.setFont(_crisp_font(CODE_FONT, 10, QFont.Weight.Normal))
        path_lbl.setStyleSheet("color: #868e98; background: transparent;")
        note_col.addWidget(self._status_lbl)
        note_col.addWidget(path_lbl)
        foot.addLayout(note_col, 1)

        save_btn = QPushButton("Save && Quit")
        save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        save_btn.setFixedHeight(32)
        save_btn.setStyleSheet(f"""
            QPushButton {{
                background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
                    stop:0 rgba(255, 92, 92, 128), stop:1 rgba(158, 31, 46, 165));
                color: #ffffff;
                border: 1px solid rgba(255, 133, 133, 155);
                border-radius: 16px;
                padding: 0px 16px;
                font-family: "{UI_FONT}", "Segoe UI Variable", "Segoe UI";
                font-size: 12px;
                font-weight: 600;
            }}
            QPushButton:hover {{
                background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
                    stop:0 rgba(255, 108, 108, 160), stop:1 rgba(182, 42, 60, 195));
                border: 1px solid rgba(255, 168, 168, 195);
            }}
            QPushButton:pressed {{
                background: rgba(185, 36, 52, 210);
            }}
        """)
        save_btn.clicked.connect(self._save_and_quit)
        foot.addWidget(save_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addLayout(foot)

    def _sync_dot(self, name: str, text: str) -> None:
        dot = self._dots.get(name)
        if dot is None:
            return
        color = "#1ed760" if text.strip() else "#8a939e"
        dot.setStyleSheet(f"background-color: {color}; border-radius: 3px; border: none;")

    def reload_keys(self) -> None:
        vals = read_env(self._env_path)
        for spec in KEY_SPECS:
            edit = self._inputs[spec.name]
            val = vals.get(spec.name, "")
            edit.blockSignals(True)
            edit.setText(val)
            edit.setEchoMode(QLineEdit.EchoMode.Password)
            edit.blockSignals(False)
            eye = self._eyes[spec.name]
            eye.blockSignals(True)
            eye.setChecked(False)
            eye.blockSignals(False)
            self._sync_dot(spec.name, val)
        self._status_lbl.setText("Relaunch Q with Ctrl+Alt+Space after saving")
        self._status_lbl.setStyleSheet(
            f'color: #b4b4be; font-family: "{UI_FONT}", "Segoe UI Variable", "Segoe UI"; '
            f'font-size: 10px; font-weight: 500; background: transparent;'
        )

    def _save_and_quit(self) -> None:
        updates = {spec.name: self._inputs[spec.name].text().strip() for spec in KEY_SPECS}
        try:
            write_env_updates(updates, self._env_path)
        except Exception as exc:
            self._status_lbl.setText(f"Save failed: {exc}")
            self._status_lbl.setStyleSheet(
                f'color: #ff8585; font-family: "{UI_FONT}", "Segoe UI Variable", "Segoe UI"; '
                f'font-size: 10px; font-weight: 600; background: transparent;'
            )
            return
        self._status_lbl.setText("Saved .env — shutting down Q...")
        self._status_lbl.setStyleSheet(
            f'color: #7ef2a6; font-family: "{UI_FONT}", "Segoe UI Variable", "Segoe UI"; '
            f'font-size: 10px; font-weight: 600; background: transparent;'
        )
        self.on_save_and_quit()
