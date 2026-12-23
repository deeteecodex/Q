"""google_panels.py - Gmail (Triage Only) & GCal/Tasks panels for Q's Dock v2.

Highlights:
* Gmail: newest unread across all tabs, 48h initial window + 'Tap to load more (+10)',
  1-hour memory cache, rolling unread odometer, shimmer refresh, icon-only actions
  (Copy OTP, Summarize, Draft via Q, Mark Read), 0.5s hover-accordion showing full
  body inline (with '..more' scrollable overlay), dates/times, spring swipe actions,
  and elastic rubber-band overscroll.
* GCal & Tasks: unified chronological timeline merging Calendar events & Tasks
  (including smart time parsing from task title/notes), distinct vector icons &
  visual styling, dynamic space allocation based on item count, shimmer refresh,
  and spring swipe actions.
"""

from __future__ import annotations

import base64
import datetime
from email.message import EmailMessage
from email.utils import getaddresses
import html as html_mod
import json
import os
import re
import shutil
import subprocess
import threading
import time
import webbrowser
from pathlib import Path

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QPropertyAnimation,
    QRectF,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import QColor, QFont, QGuiApplication, QPainter
from PySide6.QtWidgets import (
    QCompleter,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QStackedWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)
from PySide6.QtCore import QStringListModel

from env_vault import _BackCircleButton
from ui_fx import (
    CODE_FONT,
    UI_FONT,
    CrossfadeIconButton,
    OdometerBadge,
    RubberBandScrollArea,
    ShimmerCard,
    SwipeableCard,
    crisp_font,
    draw_vector_icon,
)

DATA_DIR = Path(__file__).parent / "data"
CREDS_FILE = DATA_DIR / "google_credentials.json"
TOKEN_FILE = DATA_DIR / "google_token.json"
CONTACTS_CACHE_FILE = DATA_DIR / "gmail_contacts.json"
SCOPES = [
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/gmail.compose",
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/tasks",
]

CACHE_TTL_S = 3600.0
_OTP_RE = re.compile(r"\b(\d{4,8})\b")
_OTP_CTX_RE = re.compile(r"(otp|code|verification|verify|passcode|pin|2fa)", re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_HTML_STYLE_RE = re.compile(r"<(style|script)[^>]*>.*?</\1>", re.IGNORECASE | re.DOTALL)
_WS_RE = re.compile(r"[ \t\r\f\v]+")
_BLANK_LINES_RE = re.compile(r"\n{3,}")
_TASK_TIME_RE = re.compile(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b|\b([01]?\d|2[0-3]):([0-5]\d)\b", re.IGNORECASE)


def extract_otp(subject: str, snippet: str) -> str:
    """Fast regex OTP extractor (zero AI tokens)."""
    blob = f"{subject} {snippet}"
    if not _OTP_CTX_RE.search(blob):
        return ""
    m = _OTP_RE.search(blob)
    return m.group(1) if m else ""


def format_email_time(internal_ms: int | str | None) -> str:
    """Format Gmail internalDate (ms epoch) as '14:05', 'Yest · 19:22', or 'Dec 19 · 08:11'."""
    if not internal_ms:
        return ""
    try:
        ts = int(internal_ms) / 1000.0
        dt = datetime.datetime.fromtimestamp(ts)
    except Exception:
        return ""
    today = datetime.date.today()
    d = dt.date()
    hm = dt.strftime("%H:%M")
    if d == today:
        return hm
    if d == today - datetime.timedelta(days=1):
        return f"Yest · {hm}"
    return f"{dt.strftime('%b %d')} · {hm}"


def _decode_body_part(payload: dict) -> str:
    """Extract clean readable plain text from a Gmail message payload."""
    plain_chunks: list[str] = []
    html_chunks: list[str] = []

    def _walk(part: dict) -> None:
        mime = (part.get("mimeType") or "").lower()
        body = part.get("body") or {}
        data = body.get("data")
        if data:
            try:
                raw = base64.urlsafe_b64decode(data + "==").decode("utf-8", errors="replace")
            except Exception:
                raw = ""
            if raw:
                if "text/plain" in mime:
                    plain_chunks.append(raw)
                elif "text/html" in mime:
                    html_chunks.append(raw)
        for sub in part.get("parts") or []:
            _walk(sub)

    _walk(payload)
    if plain_chunks:
        txt = "\n".join(plain_chunks)
    elif html_chunks:
        raw = "\n".join(html_chunks)
        raw = _HTML_STYLE_RE.sub(" ", raw)
        raw = re.sub(r"<(br|p|div|li|tr|h[1-6])[^>]*>", "\n", raw, flags=re.IGNORECASE)
        raw = _HTML_TAG_RE.sub("", raw)
        txt = html_mod.unescape(raw)
    else:
        return ""
    txt = txt.replace("\r\n", "\n").replace("\r", "\n")
    lines = [_WS_RE.sub(" ", ln).strip() for ln in txt.split("\n")]
    txt = "\n".join(lines)
    txt = _BLANK_LINES_RE.sub("\n\n", txt).strip()
    return txt


def parse_task_sort_time(task: dict) -> tuple[bool, datetime.time, str]:
    """Return (has_explicit_time, sort_time, display_label) for a Google Task.

    Google Tasks API drops time-of-day in `due` (usually T00:00:00.000Z), so we
    check non-midnight `due` first and then look for explicit times like '7 AM'
    or '07:30' inside the title/notes.
    """
    due_raw = str(task.get("due") or "").strip()
    if due_raw and "T" in due_raw:
        try:
            iso = due_raw.replace("Z", "+00:00")
            dt = datetime.datetime.fromisoformat(iso)
            if dt.hour != 0 or dt.minute != 0:
                local_dt = dt.astimezone()
                return True, local_dt.time(), local_dt.strftime("%H:%M")
        except Exception:
            pass
    blob = f"{task.get('title', '')} {task.get('notes', '')}"
    m = _TASK_TIME_RE.search(blob)
    if m:
        if m.group(1) is not None and m.group(3) is not None:
            hr = int(m.group(1))
            mn = int(m.group(2) or 0)
            mer = m.group(3).lower()
            if mer == "pm" and hr < 12:
                hr += 12
            if mer == "am" and hr == 12:
                hr = 0
            if 0 <= hr <= 23 and 0 <= mn <= 59:
                t = datetime.time(hr, mn)
                return True, t, t.strftime("%H:%M")
        elif m.group(4) is not None and m.group(5) is not None:
            hr = int(m.group(4))
            mn = int(m.group(5))
            if 0 <= hr <= 23 and 0 <= mn <= 59:
                t = datetime.time(hr, mn)
                return True, t, t.strftime("%H:%M")
    return False, datetime.time(23, 59), "Task"


def open_in_brave_app(url: str) -> None:
    """Open a Google web app in its own clean Brave --app window (falls back to default browser)."""
    candidates = [
        shutil.which("brave.exe"),
        shutil.which("brave"),
        r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
        r"C:\Program Files (x86)\BraveSoftware\Brave-Browser\Application\brave.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\BraveSoftware\Brave-Browser\Application\brave.exe"),
    ]
    for exe in candidates:
        if exe and Path(exe).exists():
            try:
                subprocess.Popen([exe, f"--app={url}"])
                return
            except Exception:
                pass
    try:
        webbrowser.open(url)
    except Exception:
        pass


def create_gmail_draft(to_addr: str, subject: str, body_text: str) -> dict:
    """Save a real draft in Gmail Drafts (NEVER sends automatically)."""
    from googleapiclient.discovery import build
    creds = _load_creds(interactive=False)
    if not creds or not creds.valid:
        raise RuntimeError("Google account is not signed in yet. Open Gmail and click Refresh once.")
    svc = build("gmail", "v1", credentials=creds, cache_discovery=False)
    msg = EmailMessage()
    if to_addr:
        msg["To"] = to_addr
    msg["Subject"] = subject or "(No subject)"
    msg.set_content(body_text or "")
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")
    return svc.users().drafts().create(userId="me", body={"message": {"raw": raw}}).execute()


def create_calendar_event(summary: str, start_dt: datetime.datetime, end_dt: datetime.datetime, description: str = "") -> dict:
    """Create a real event on the user's primary Google Calendar."""
    from googleapiclient.discovery import build
    creds = _load_creds(interactive=False)
    if not creds or not creds.valid:
        raise RuntimeError("Google account is not signed in yet. Open GCal and click Refresh once.")
    svc = build("calendar", "v3", credentials=creds, cache_discovery=False)
    local_tz = datetime.datetime.now().astimezone().tzinfo
    if start_dt.tzinfo is None:
        start_dt = start_dt.replace(tzinfo=local_tz)
    if end_dt.tzinfo is None:
        end_dt = end_dt.replace(tzinfo=local_tz)
    body = {
        "summary": summary or "Blocked time",
        "description": description or "",
        "start": {"dateTime": start_dt.isoformat()},
        "end": {"dateTime": end_dt.isoformat()},
    }
    return svc.events().insert(calendarId="primary", body=body).execute()


def create_google_task(title: str, due_date: datetime.date | None = None, notes: str = "") -> dict:
    """Create a real task in Google Tasks (@default list) using the existing tasks scope."""
    from googleapiclient.discovery import build
    creds = _load_creds(interactive=False)
    if not creds or not creds.valid:
        raise RuntimeError("Google account is not signed in yet. Open GCal and click Refresh once.")
    svc = build("tasks", "v1", credentials=creds, cache_discovery=False)
    body: dict = {"title": title or "New task"}
    if notes:
        body["notes"] = notes
    if due_date is not None:
        # Google Tasks API expects RFC3339 date at UTC midnight
        body["due"] = f"{due_date.isoformat()}T00:00:00.000Z"
    return svc.tasks().insert(tasklist="@default", body=body).execute()


def delete_calendar_event(event_id: str) -> None:
    """Delete an event from the user's primary Google Calendar."""
    from googleapiclient.discovery import build
    creds = _load_creds(interactive=False)
    if not creds or not creds.valid:
        raise RuntimeError("Google account is not signed in yet.")
    svc = build("calendar", "v3", credentials=creds, cache_discovery=False)
    svc.events().delete(calendarId="primary", eventId=event_id).execute()


def delete_google_task(task_id: str) -> None:
    """Permanently delete a task from Google Tasks (@default list)."""
    from googleapiclient.discovery import build
    creds = _load_creds(interactive=False)
    if not creds or not creds.valid:
        raise RuntimeError("Google account is not signed in yet.")
    svc = build("tasks", "v1", credentials=creds, cache_discovery=False)
    svc.tasks().delete(tasklist="@default", task=task_id).execute()


def list_google_schedule(days_ahead: int = 2) -> dict:
    """Return upcoming Calendar events and open Tasks so Q can observe state before mutating."""
    from googleapiclient.discovery import build
    creds = _load_creds(interactive=False)
    if not creds or not creds.valid:
        raise RuntimeError("Google account is not signed in yet. Open GCal and click Refresh once.")
    days = max(1, min(14, int(days_ahead or 2)))
    cal = build("calendar", "v3", credentials=creds, cache_discovery=False)
    day_start = datetime.datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).astimezone(datetime.timezone.utc)
    end_dt = day_start + datetime.timedelta(days=days)
    ev_res = cal.events().list(
        calendarId="primary",
        timeMin=day_start.isoformat(),
        timeMax=end_dt.isoformat(),
        maxResults=25,
        singleEvents=True,
        orderBy="startTime",
    ).execute()
    events = [
        {
            "id": ev.get("id", ""),
            "summary": ev.get("summary", "(Untitled)"),
            "start": ev.get("start", {}).get("dateTime") or ev.get("start", {}).get("date", ""),
            "end": ev.get("end", {}).get("dateTime") or ev.get("end", {}).get("date", ""),
        }
        for ev in ev_res.get("items", [])
    ]
    t_svc = build("tasks", "v1", credentials=creds, cache_discovery=False)
    t_res = t_svc.tasks().list(tasklist="@default", showCompleted=False, maxResults=25).execute()
    tasks = [
        {
            "id": t.get("id", ""),
            "title": t.get("title", ""),
            "due": t.get("due", ""),
            "notes": t.get("notes", ""),
        }
        for t in t_res.get("items", [])
    ]
    return {"events": events, "tasks": tasks}


def load_cached_contacts() -> list[str]:
    """Load cached 'Name <email@domain>' entries from data/gmail_contacts.json."""
    try:
        if CONTACTS_CACHE_FILE.exists():
            data = json.loads(CONTACTS_CACHE_FILE.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return [str(x) for x in data if "@" in str(x)]
    except Exception:
        pass
    return []


def fetch_gmail_contacts(limit: int = 60) -> list[str]:
    """Collect unique recent contacts from Gmail headers (no extra People API scope needed)."""
    from googleapiclient.discovery import build
    creds = _load_creds(interactive=False)
    if not creds or not creds.valid:
        return load_cached_contacts()
    svc = build("gmail", "v1", credentials=creds, cache_discovery=False)
    res = svc.users().messages().list(userId="me", maxResults=limit).execute()
    refs = res.get("messages", [])
    seen: dict[str, str] = {}
    for item in load_cached_contacts():
        m = re.search(r"<([^>]+)>", item)
        addr = (m.group(1) if m else item).strip().lower()
        if addr and addr not in seen:
            seen[addr] = item
    for ref in refs:
        try:
            m = svc.users().messages().get(
                userId="me", id=ref["id"], format="metadata",
                metadataHeaders=["From", "To", "Cc"],
            ).execute()
            hdr_vals = [h["value"] for h in m.get("payload", {}).get("headers", [])]
            for name, addr in getaddresses(hdr_vals):
                addr = (addr or "").strip()
                if not addr or "@" not in addr:
                    continue
                low = addr.lower()
                if any(skip in low for skip in ("noreply", "no-reply", "notifications@", "mailer-daemon")):
                    continue
                clean_name = name.strip().strip('"')
                display = f"{clean_name} <{addr}>" if clean_name and clean_name.lower() != low else addr
                if low not in seen or ("<" not in seen[low] and "<" in display):
                    seen[low] = display
        except Exception:
            continue
    out = sorted(seen.values(), key=lambda s: s.lower())
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        CONTACTS_CACHE_FILE.write_text(json.dumps(out, indent=2), encoding="utf-8")
    except Exception:
        pass
    return out


def _google_libs_ok() -> bool:
    try:
        import google.oauth2.credentials  # noqa: F401
        import googleapiclient.discovery  # noqa: F401
        return True
    except Exception:
        return False


def _load_creds(interactive: bool = False):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    creds = None
    if TOKEN_FILE.exists():
        creds = Credentials.from_authorized_user_file(str(TOKEN_FILE), SCOPES)
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
        TOKEN_FILE.write_text(creds.to_json(), encoding="utf-8")
    if (not creds or not creds.valid) and interactive:
        if not CREDS_FILE.exists():
            raise FileNotFoundError(f"Place OAuth JSON at {CREDS_FILE}")
        from google_auth_oauthlib.flow import InstalledAppFlow
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        flow = InstalledAppFlow.from_client_secrets_file(str(CREDS_FILE), SCOPES)
        creds = flow.run_local_server(port=0)
        TOKEN_FILE.write_text(creds.to_json(), encoding="utf-8")
    return creds


def _clear_layout(lay: QVBoxLayout) -> None:
    while lay.count():
        item = lay.takeAt(0)
        w = item.widget()
        if w is not None:
            w.deleteLater()


class _IconBadge(QWidget):
    """Small circular/rounded vector icon tile used to visually separate Events vs Tasks."""

    def __init__(self, icon_name: str, color: str, size: int = 30, parent=None) -> None:
        super().__init__(parent)
        self._icon = icon_name
        self._color = QColor(color)
        self.setFixedSize(size, size)

    def set_icon(self, name: str, color: str | None = None) -> None:
        self._icon = name
        if color:
            self._color = QColor(color)
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = float(self.width()), float(self.height())
        c = self._color
        p.setBrush(QColor(c.red(), c.green(), c.blue(), 34))
        p.setPen(QColor(c.red(), c.green(), c.blue(), 110))
        p.drawRoundedRect(QRectF(0.75, 0.75, w - 1.5, h - 1.5), 9.0, 9.0)
        draw_vector_icon(p, self._icon, QRectF(3.0, 3.0, w - 6.0, h - 6.0), c.lighter(120), stroke=1.6)


# ---- Gmail Hover-Accordion Card -----------------------------------------
class _EmailCardWidget(SwipeableCard):
    """Dynamic hover-accordion email row with inline body, '..more', draft prompt, and icons."""

    hovered_changed = Signal(str, bool)   # (msg_id, entered)
    summarize_clicked = Signal(dict)
    mark_read_clicked = Signal(dict)
    draft_submitted = Signal(dict, str)
    more_clicked = Signal(dict)

    NORMAL_H = 62
    COMPACT_H = 38
    EXPANDED_H = 166
    EXPANDED_DRAFT_H = 204

    def __init__(self, item: dict, parent=None) -> None:
        super().__init__(
            right_label="Read",
            right_icon="mark_read",
            right_color="#7EF2A6",
            left_label="Q",
            left_icon="q_mark",
            left_color="#5EC8F5",
            radius=12.0,
            dismiss_on_right=True,
            dismiss_on_left=True,
            parent=parent,
        )
        self.item = item
        self.msg_id = str(item.get("id") or "")
        self._state = "normal"  # "normal" | "compact" | "expanded"
        self._draft_open = False
        self._otp = extract_otp(item.get("subject", ""), item.get("snippet", ""))

        self._cur_h = float(self.NORMAL_H)
        self._target_h = float(self.NORMAL_H)
        self.swiped_right.connect(lambda: self.mark_read_clicked.emit(self.item))
        self.swiped_left.connect(lambda: self.summarize_clicked.emit(self.item))

        self.setFixedHeight(self.NORMAL_H)
        self._build()

    def _build(self) -> None:
        border = "rgba(94,200,245,108)" if self._otp else "rgba(255,255,255,30)"
        bg = "rgba(94,200,245,20)" if self._otp else "rgba(255,255,255,13)"
        self.body.setStyleSheet(
            f"#SwipeBody {{ background: {bg}; border: 1px solid {border}; border-radius: 12px; }}"
        )
        root = QVBoxLayout(self.body)
        root.setContentsMargins(11, 7, 8, 7)
        root.setSpacing(5)

        # Row 1: Sender + OTP chip + Date/Time + Icon actions
        top = QHBoxLayout()
        top.setSpacing(6)

        sender_txt = self.item.get("sender") or "Unknown"
        self._sender_lbl = QLabel(sender_txt)
        self._sender_lbl.setFont(crisp_font(UI_FONT, 12, QFont.Weight.DemiBold))
        self._sender_lbl.setStyleSheet("color: #f4f6fa; border: none; background: transparent;")
        top.addWidget(self._sender_lbl, 1)

        if self._otp:
            otp_pill = QLabel(f"OTP {self._otp}")
            otp_pill.setFont(crisp_font(CODE_FONT, 10, QFont.Weight.DemiBold))
            otp_pill.setStyleSheet(
                "color: #a9e6ff; background: rgba(94,200,245,42); "
                "border: 1px solid rgba(94,200,245,100); border-radius: 7px; padding: 1px 6px;"
            )
            top.addWidget(otp_pill)

        self._time_lbl = QLabel(self.item.get("time_label") or "")
        self._time_lbl.setFont(crisp_font(CODE_FONT, 10, QFont.Weight.Medium))
        self._time_lbl.setStyleSheet("color: #96a2b0; border: none; background: transparent;")
        top.addWidget(self._time_lbl)

        self._actions_wrap = QWidget()
        self._actions_wrap.setStyleSheet("background: transparent; border: none;")
        al = QHBoxLayout(self._actions_wrap)
        al.setContentsMargins(2, 0, 0, 0)
        al.setSpacing(4)

        if self._otp:
            self._btn_copy = CrossfadeIconButton(
                "copy", size=24, accent="#5EC8F5", fg="#A9E6FF", stroke=1.7, tooltip=f"Copy OTP {self._otp}",
            )
            self._btn_copy.clicked.connect(self._copy_otp)
            al.addWidget(self._btn_copy)

        self._btn_sum = CrossfadeIconButton(
            "q_mark", size=24, accent="#5EC8F5", fg="#D0EBFA", stroke=1.9, tooltip="Summarize with Q",
        )
        self._btn_sum.clicked.connect(lambda: self.summarize_clicked.emit(self.item))

        self._btn_draft = CrossfadeIconButton(
            "draft", size=24, accent="#D894E0", fg="#E6C8EC", stroke=1.75, tooltip="Ask Q to draft a reply",
        )
        self._btn_draft.clicked.connect(self._toggle_draft_bar)

        self._btn_read = CrossfadeIconButton(
            "mark_read", size=24, accent="#7EF2A6", fg="#BFEFD0", stroke=1.75, tooltip="Mark as read",
        )
        self._btn_read.clicked.connect(self._on_mark_read)

        al.addWidget(self._btn_sum)
        al.addWidget(self._btn_draft)
        al.addWidget(self._btn_read)
        top.addWidget(self._actions_wrap)
        root.addLayout(top)

        # Row 2: Subject
        self._sub_lbl = QLabel(self.item.get("subject") or "(No subject)")
        self._sub_lbl.setFont(crisp_font(UI_FONT, 11, QFont.Weight.Medium))
        self._sub_lbl.setStyleSheet("color: #cad3de; border: none; background: transparent;")
        root.addWidget(self._sub_lbl)

        # Row 3: Expanded body preview + clickable '..more'
        self._body_wrap = QWidget()
        self._body_wrap.setStyleSheet("background: transparent; border: none;")
        bl = QVBoxLayout(self._body_wrap)
        bl.setContentsMargins(0, 2, 0, 0)
        bl.setSpacing(2)

        self._body_lbl = QLabel("")
        self._body_lbl.setWordWrap(True)
        self._body_lbl.setFont(crisp_font(UI_FONT, 11, QFont.Weight.Normal))
        self._body_lbl.setStyleSheet("color: #aeb9c6; border: none; background: transparent;")
        bl.addWidget(self._body_lbl, 1)

        self._more_btn = QPushButton("..more")
        self._more_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._more_btn.setFont(crisp_font(UI_FONT, 11, QFont.Weight.DemiBold))
        self._more_btn.setStyleSheet(
            "QPushButton { color: #5EC8F5; background: transparent; border: none; text-align: left; padding: 0; }"
            "QPushButton:hover { color: #a9e6ff; text-decoration: underline; }"
        )
        self._more_btn.clicked.connect(lambda: self.more_clicked.emit(self.item))
        bl.addWidget(self._more_btn, 0, Qt.AlignmentFlag.AlignLeft)
        self._body_wrap.hide()
        root.addWidget(self._body_wrap, 1)

        # Row 4: Inline Draft prompt bar ("Tell Q what to reply")
        self._draft_wrap = QFrame()
        self._draft_wrap.setStyleSheet(
            "QFrame { background: rgba(216,148,224,22); border: 1px solid rgba(216,148,224,90); border-radius: 9px; }"
        )
        dl = QHBoxLayout(self._draft_wrap)
        dl.setContentsMargins(8, 2, 4, 2)
        dl.setSpacing(4)
        self._draft_in = QLineEdit()
        self._draft_in.setFont(crisp_font(UI_FONT, 11, QFont.Weight.Normal))
        self._draft_in.setPlaceholderText("Tell Q what to say in the draft...")
        self._draft_in.setStyleSheet("QLineEdit { background: transparent; color: #f6eff8; border: none; }")
        self._draft_in.returnPressed.connect(self._submit_draft)
        dl.addWidget(self._draft_in, 1)
        d_send = CrossfadeIconButton("arrow_right", size=22, accent="#D894E0", fg="#F5DCF9", tooltip="Ask Q to draft")
        d_send.clicked.connect(self._submit_draft)
        dl.addWidget(d_send)
        self._draft_wrap.hide()
        root.addWidget(self._draft_wrap)

        self._update_body_text()

    def _copy_otp(self) -> None:
        QGuiApplication.clipboard().setText(self._otp)
        self._btn_copy.set_icon_name("check", "#7EF2A6")
        QTimer.singleShot(950, lambda: self._btn_copy.set_icon_name("copy", "#A9E6FF"))

    def _on_mark_read(self) -> None:
        self._btn_read.set_icon_name("check", "#7EF2A6")
        self.animate_dismiss(1.0, on_done=lambda: self.mark_read_clicked.emit(self.item))

    def _toggle_draft_bar(self) -> None:
        self._draft_open = not self._draft_open
        self._draft_wrap.setVisible(self._draft_open)
        if self._draft_open:
            self.set_accordion_state("expanded")
            self._draft_in.setFocus()
        else:
            self.set_accordion_state(self._state)

    def _submit_draft(self) -> None:
        instr = self._draft_in.text().strip()
        if not instr:
            return
        self._draft_in.clear()
        self._draft_open = False
        self._draft_wrap.hide()
        self.draft_submitted.emit(self.item, instr)

    def set_full_body(self, text: str) -> None:
        self.item["body"] = text
        self._update_body_text()

    def _update_body_text(self) -> None:
        full = (self.item.get("body") or "").strip()
        if not full:
            snip = (self.item.get("snippet") or "Loading message...").strip()
            self._body_lbl.setText(snip)
            self._more_btn.setVisible(True)
            return
        lines = [ln for ln in full.splitlines() if ln.strip()]
        preview = "\n".join(lines[:4])
        is_long = len(full) > 220 or len(lines) > 4
        if is_long and len(preview) > 220:
            preview = preview[:218].rstrip() + "..."
        self._body_lbl.setText(preview)
        self._more_btn.setVisible(is_long)

    def set_accordion_state(self, state: str) -> float:
        """Update visual sub-elements immediately and return target height for unified panel animation."""
        self._state = state
        if state == "expanded":
            target = self.EXPANDED_DRAFT_H if self._draft_open else self.EXPANDED_H
            self._sub_lbl.show()
            self._body_wrap.show()
            self._actions_wrap.show()
            self._sender_lbl.setStyleSheet("color: #ffffff; border: none; background: transparent;")
        elif state == "compact":
            target = self.COMPACT_H
            self._sub_lbl.hide()
            self._body_wrap.hide()
            self._draft_wrap.hide()
            self._draft_open = False
            self._actions_wrap.hide()
            self._sender_lbl.setStyleSheet("color: #a6b0bc; border: none; background: transparent;")
        else:
            target = self.EXPANDED_DRAFT_H if self._draft_open else self.NORMAL_H
            self._sub_lbl.show()
            self._body_wrap.setVisible(self._draft_open)
            self._actions_wrap.show()
            self._sender_lbl.setStyleSheet("color: #f4f6fa; border: none; background: transparent;")
        self._target_h = float(target)
        return self._target_h

    def enterEvent(self, event) -> None:
        self.hovered_changed.emit(self.msg_id, True)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.hovered_changed.emit(self.msg_id, False)
        super().leaveEvent(event)


class GmailPanel(QWidget):
    """Full-cover Gmail triage screen with 48h window, pagination, 1h cache, hover-accordion & '..more'."""

    back_requested = Signal()
    ask_q_requested = Signal(str)
    _loaded = Signal(object, str, bool, str)      # (messages, next_page_token, append, error)
    _body_ready = Signal(str, str)                # (msg_id, body_text)
    _marked_read = Signal(str, str)               # (msg_id, error)
    _contacts_ready = Signal(object)              # list[str]

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._busy = False
        self._messages: list[dict] = []
        self._msg_ids: set[str] = set()
        self._body_cache: dict[str, str] = {}
        self._body_fetching: set[str] = set()
        self._cards: dict[str, _EmailCardWidget] = {}
        self._next_page_token = ""
        self._last_loaded_at = 0.0
        self._contacts_fetching = False
        self._contacts_model = QStringListModel(load_cached_contacts(), self)
        self._hover_target_id = ""
        self._expanded_id = ""
        self._hover_lock_until = 0.0
        self._acc_last_t = time.monotonic()

        self._hover_timer = QTimer(self)
        self._hover_timer.setSingleShot(True)
        self._hover_timer.setInterval(750)
        self._hover_timer.timeout.connect(self._apply_hover_expand)

        self._leave_timer = QTimer(self)
        self._leave_timer.setSingleShot(True)
        self._leave_timer.setInterval(260)
        self._leave_timer.timeout.connect(self._relax_accordion)

        self._acc_timer = QTimer(self)
        self._acc_timer.setInterval(16)
        self._acc_timer.timeout.connect(self._tick_accordion)

        self._loaded.connect(self._on_loaded)
        self._body_ready.connect(self._on_body_ready)
        self._marked_read.connect(self._on_marked_read)
        self._contacts_ready.connect(self._on_contacts_ready)
        self._build_ui()

    def _build_ui(self) -> None:
        self.setStyleSheet("background: transparent;")
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)

        # ---- Header ----
        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        self._back_btn = _BackCircleButton()
        self._back_btn.clicked.connect(self._on_back)
        hdr.addWidget(self._back_btn)

        self._title_lbl = QLabel("Gmail")
        self._title_lbl.setFont(crisp_font(UI_FONT, 15, QFont.Weight.DemiBold))
        self._title_lbl.setStyleSheet("color: #e8f5fc; background: transparent;")
        hdr.addWidget(self._title_lbl)
        hdr.addStretch(1)

        self._odometer = OdometerBadge("unread", "#5EC8F5")
        hdr.addWidget(self._odometer)

        self._new_draft_btn = CrossfadeIconButton(
            "draft", size=26, accent="#D894E0", fg="#E6C8EC", stroke=1.75,
            tooltip="Draft a new email with Q",
        )
        self._new_draft_btn.clicked.connect(self._toggle_new_draft_bar)
        hdr.addWidget(self._new_draft_btn)

        mail_btn = QPushButton("Mail ↗")
        mail_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        mail_btn.setFont(crisp_font(UI_FONT, 11, QFont.Weight.Medium))
        mail_btn.setToolTip("Open Gmail in Brave app window")
        mail_btn.setStyleSheet(
            "QPushButton { background: transparent; color: #9cdcff; border: none; padding: 2px 4px; }"
            "QPushButton:hover { color: #ffffff; }"
        )
        mail_btn.clicked.connect(lambda: open_in_brave_app("https://mail.google.com/"))
        hdr.addWidget(mail_btn)

        self._rf_btn = CrossfadeIconButton(
            "refresh", size=22, accent="#5EC8F5", fg="#DCE8F2", stroke=2.0,
            tooltip="Refresh inbox",
        )
        self._rf_btn.clicked.connect(lambda: self.refresh(interactive=not TOKEN_FILE.exists(), force=True))
        hdr.addWidget(self._rf_btn)
        root.addLayout(hdr)

        # ---- Inline New-Email Draft Prompt Bar (hidden until pencil clicked) ----
        self._compose_bar = QFrame()
        self._compose_bar.setStyleSheet(
            "QFrame { background: rgba(216,148,224,20); border: 1px solid rgba(216,148,224,88); border-radius: 12px; }"
        )
        cbl = QHBoxLayout(self._compose_bar)
        cbl.setContentsMargins(10, 4, 6, 4)
        cbl.setSpacing(6)
        self._compose_to = QLineEdit()
        self._compose_to.setFixedWidth(182)
        self._compose_to.setFont(crisp_font(UI_FONT, 11, QFont.Weight.Medium))
        self._compose_to.setPlaceholderText("To (@ for contacts)")
        self._compose_to.setStyleSheet("QLineEdit { background: rgba(0,0,0,65); color: #f6eff8; border: 1px solid rgba(255,255,255,24); border-radius: 7px; padding: 3px 7px; }")
        self._completer = QCompleter(self._contacts_model, self._compose_to)
        self._completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self._completer.setFilterMode(Qt.MatchFlag.MatchContains)
        self._completer.setMaxVisibleItems(6)
        popup = self._completer.popup()
        popup.setFont(crisp_font(UI_FONT, 11, QFont.Weight.Medium))
        popup.setStyleSheet("""
            QListView {
                background: #14161e;
                color: #eef1f7;
                border: 1px solid rgba(216,148,224,110);
                border-radius: 10px;
                padding: 4px;
                outline: none;
            }
            QListView::item {
                padding: 5px 8px;
                border-radius: 6px;
            }
            QListView::item:selected, QListView::item:hover {
                background: rgba(216,148,224,62);
                color: #ffffff;
            }
        """)
        self._compose_to.setCompleter(self._completer)
        self._compose_to.textEdited.connect(self._on_compose_to_edited)
        self._completer.activated.connect(self._on_contact_picked)
        self._compose_msg = QLineEdit()
        self._compose_msg.setFont(crisp_font(UI_FONT, 11, QFont.Weight.Normal))
        self._compose_msg.setPlaceholderText("What should Q write in the draft? (Enter)")
        self._compose_msg.setStyleSheet("QLineEdit { background: transparent; color: #f6eff8; border: none; }")
        self._compose_msg.returnPressed.connect(self._submit_new_draft)
        c_send = CrossfadeIconButton("arrow_right", size=24, accent="#D894E0", fg="#F5DCF9", tooltip="Ask Q to draft")
        c_send.clicked.connect(self._submit_new_draft)
        cbl.addWidget(self._compose_to)
        cbl.addWidget(self._compose_msg, 1)
        cbl.addWidget(c_send)
        self._compose_bar.hide()
        root.addWidget(self._compose_bar)

        # ---- Stacked view: [0] List | [1] Scrollable '..more' full email overlay ----
        self._stack = QStackedWidget()
        self._stack.setStyleSheet("background: transparent;")

        self._scroll = RubberBandScrollArea()
        self._list = self._scroll.content_layout
        self._stack.addWidget(self._scroll)

        # Full-body overlay
        overlay = QFrame()
        overlay.setStyleSheet(
            "QFrame { background: rgba(12,15,22,190); border: 1px solid rgba(94,200,245,62); border-radius: 16px; }"
        )
        ol = QVBoxLayout(overlay)
        ol.setContentsMargins(14, 12, 14, 12)
        ol.setSpacing(6)
        oh = QHBoxLayout()
        oh.setSpacing(6)
        self._ov_sender = QLabel("")
        self._ov_sender.setFont(crisp_font(UI_FONT, 13, QFont.Weight.DemiBold))
        self._ov_sender.setStyleSheet("color: #ffffff; border: none; background: transparent;")
        self._ov_time = QLabel("")
        self._ov_time.setFont(crisp_font(CODE_FONT, 10, QFont.Weight.Medium))
        self._ov_time.setStyleSheet("color: #93a3b5; border: none; background: transparent;")
        oh.addWidget(self._ov_sender, 1)
        oh.addWidget(self._ov_time)
        ol.addLayout(oh)

        self._ov_subj = QLabel("")
        self._ov_subj.setWordWrap(True)
        self._ov_subj.setFont(crisp_font(UI_FONT, 12, QFont.Weight.Medium))
        self._ov_subj.setStyleSheet("color: #cbefff; border: none; background: transparent;")
        ol.addWidget(self._ov_subj)

        self._ov_body = QTextBrowser()
        self._ov_body.setOpenExternalLinks(True)
        self._ov_body.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._ov_body.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._ov_body.setFont(crisp_font(UI_FONT, 12, QFont.Weight.Normal))
        self._ov_body.setStyleSheet("""
            QTextBrowser {
                background: rgba(6,8,12,110); color: #dce4ee;
                border: 1px solid rgba(255,255,255,18); border-radius: 10px; padding: 8px;
            }
        """)
        ol.addWidget(self._ov_body, 1)

        ofoot = QHBoxLayout()
        ofoot.setSpacing(10)
        self._ov_sum = CrossfadeIconButton("q_mark", size=26, accent="#5EC8F5", fg="#D0EBFA", stroke=1.9, tooltip="Summarize with Q")
        self._ov_draft = CrossfadeIconButton("draft", size=26, accent="#D894E0", fg="#E6C8EC", stroke=1.75, tooltip="Ask Q to draft a reply")
        self._ov_read = CrossfadeIconButton("mark_read", size=26, accent="#7EF2A6", fg="#BFEFD0", stroke=1.75, tooltip="Mark as read")
        ofoot.addWidget(self._ov_sum)
        ofoot.addWidget(self._ov_draft)
        ofoot.addWidget(self._ov_read)
        ofoot.addStretch(1)
        ol.addLayout(ofoot)
        self._ov_item: dict = {}
        self._ov_sum.clicked.connect(lambda: self._summarize_item(self._ov_item))
        self._ov_draft.clicked.connect(lambda: self._draft_item(self._ov_item, "Draft a concise, polite reply."))
        self._ov_read.clicked.connect(lambda: (self._mark_read_item(self._ov_item), self._close_overlay()))

        self._stack.addWidget(overlay)
        root.addWidget(self._stack, 1)

        note = QLabel("Hover to preview  ·  Swipe → Read  ·  Swipe ← Q")
        note.setAlignment(Qt.AlignmentFlag.AlignCenter)
        note.setFont(crisp_font(UI_FONT, 10, QFont.Weight.Medium))
        note.setStyleSheet("color: #84909d; background: transparent;")
        root.addWidget(note)

        self._show_connect_state()

    def _toggle_new_draft_bar(self) -> None:
        show = not self._compose_bar.isVisible()
        self._compose_bar.setVisible(show)
        if show:
            self._compose_to.setFocus()
            self._refresh_contacts_async()

    def _refresh_contacts_async(self) -> None:
        if self._contacts_fetching or not TOKEN_FILE.exists() or not _google_libs_ok():
            return
        self._contacts_fetching = True

        def _worker() -> None:
            try:
                items = fetch_gmail_contacts(limit=60)
                self._contacts_ready.emit(items)
            except Exception:
                pass
            finally:
                self._contacts_fetching = False

        threading.Thread(target=_worker, daemon=True).start()

    def _on_contacts_ready(self, items: list) -> None:
        self._contacts_model.setStringList(items)
        # If user already typed '@' or letters while contacts were loading, pop up immediately
        if self._compose_bar.isVisible() and self._compose_to.hasFocus() and self._compose_to.text().strip():
            prefix = "" if self._compose_to.text().strip() == "@" else self._compose_to.text().strip()
            self._completer.setCompletionPrefix(prefix)
            self._completer.complete()

    def _on_compose_to_edited(self, text: str) -> None:
        if not text:
            return
        # Typing '@' shows ALL saved contacts cleanly (like Gmail's autofiller)
        if text.strip() == "@":
            self._completer.setCompletionPrefix("")
            self._completer.complete()
            if not self._contacts_model.stringList():
                self._refresh_contacts_async()
        elif "@" in text or len(text.strip()) >= 2:
            self._completer.setCompletionPrefix(text.strip().lstrip("@"))
            self._completer.complete()

    def _on_contact_picked(self, entry: str) -> None:
        m = re.search(r"<([^>]+)>", entry)
        addr = m.group(1).strip() if m else entry.strip()
        QTimer.singleShot(0, lambda a=addr: (self._compose_to.setText(a), self._compose_msg.setFocus()))

    def _submit_new_draft(self) -> None:
        to_val = self._compose_to.text().strip()
        instr = self._compose_msg.text().strip()
        if not instr:
            return
        self._compose_to.clear()
        self._compose_msg.clear()
        self._compose_bar.hide()
        to_part = f" to {to_val}" if to_val else ""
        self.ask_q_requested.emit(
            f"Draft a NEW Gmail email (save to Drafts, do NOT send){to_part}. Instructions: {instr}"
        )

    def _on_back(self) -> None:
        if self._stack.currentIndex() == 1:
            self._close_overlay()
            return
        self.back_requested.emit()

    def _open_overlay(self, item: dict) -> None:
        self._ov_item = item
        self._ov_sender.setText(item.get("sender") or "Unknown")
        self._ov_time.setText(item.get("time_label") or "")
        self._ov_subj.setText(item.get("subject") or "(No subject)")
        body = self._body_cache.get(item.get("id", "")) or item.get("body") or item.get("snippet") or ""
        self._ov_body.setPlainText(body)
        self._title_lbl.setText("Message")
        self._stack.setCurrentIndex(1)
        if item.get("id") and item["id"] not in self._body_cache:
            self._fetch_body_async(item["id"])

    def _close_overlay(self) -> None:
        self._title_lbl.setText("Gmail")
        self._stack.setCurrentIndex(0)

    def _show_connect_state(self, msg: str = "") -> None:
        _clear_layout(self._list)
        self._cards.clear()
        card = QFrame()
        card.setStyleSheet(
            "QFrame { background: rgba(12,16,22,165); border: 1px solid rgba(94,200,245,60); border-radius: 14px; }"
        )
        cl = QVBoxLayout(card)
        cl.setContentsMargins(16, 18, 16, 18)
        cl.setSpacing(6)
        text = msg or (
            "Drop Google OAuth client JSON at:\n"
            f"{CREDS_FILE}\n\n"
            "Then click Refresh to connect Gmail, Calendar & Tasks in one sign-in."
        )
        lbl = QLabel(text)
        lbl.setWordWrap(True)
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl.setFont(crisp_font(UI_FONT, 11, QFont.Weight.Medium))
        lbl.setStyleSheet("color: #d0dbe4; border: none; background: transparent;")
        cl.addWidget(lbl)
        self._list.addWidget(card)
        self._list.addStretch(1)

    def refresh(self, interactive: bool = False, force: bool = False) -> None:
        if self._busy:
            return
        # 1-hour memory cache across dock close/reopen
        if not force and self._messages and (time.monotonic() - self._last_loaded_at) < CACHE_TTL_S:
            return
        if not _google_libs_ok():
            self._show_connect_state(
                "Install Google API libs to enable live triage:\n"
                "uv pip install google-api-python-client google-auth-oauthlib"
            )
            return
        if not TOKEN_FILE.exists() and not interactive:
            self._show_connect_state()
            return
        self._fetch_messages(interactive=interactive, append=False, page_token="")

    def _load_more(self) -> None:
        if self._busy:
            return
        self._fetch_messages(interactive=False, append=True, page_token=self._next_page_token)

    def _show_shimmer_cards(self, count: int) -> None:
        _clear_layout(self._list)
        self._cards.clear()
        n = max(3, min(8, count))
        for i in range(n):
            self._list.addWidget(ShimmerCard(height=62, radius=12.0, phase_offset=i * 0.14))
        self._list.addStretch(1)

    def _fetch_messages(self, interactive: bool, append: bool, page_token: str) -> None:
        self._busy = True
        self._rf_btn.set_spinning(True)
        if not append:
            self._show_shimmer_cards(len(self._messages) or 5)

        def _worker() -> None:
            try:
                from googleapiclient.discovery import build
                creds = _load_creds(interactive=interactive)
                if not creds or not creds.valid:
                    self._loaded.emit([], "", append, "Not signed in.")
                    return
                svc = build("gmail", "v1", credentials=creds, cache_discovery=False)
                if append:
                    kwargs = {"userId": "me", "q": "is:unread", "maxResults": 10}
                    if page_token:
                        kwargs["pageToken"] = page_token
                else:
                    since_48h = int(time.time() - 48 * 3600)
                    kwargs = {"userId": "me", "q": f"is:unread after:{since_48h}", "maxResults": 12}
                res = svc.users().messages().list(**kwargs).execute()
                tok = str(res.get("nextPageToken") or "")
                refs = res.get("messages", [])
                msgs = []
                for ref in refs:
                    m = svc.users().messages().get(
                        userId="me",
                        id=ref["id"],
                        format="metadata",
                        metadataHeaders=["From", "Subject"],
                    ).execute()
                    hdrs = {h["name"].lower(): h["value"] for h in m.get("payload", {}).get("headers", [])}
                    frm_raw = hdrs.get("from", "Unknown")
                    sender_name = frm_raw.split("<")[0].strip().strip('"') or frm_raw
                    msgs.append({
                        "id": ref["id"],
                        "sender": sender_name,
                        "from_raw": frm_raw,
                        "subject": hdrs.get("subject", "(No subject)"),
                        "snippet": m.get("snippet", ""),
                        "internal_date": m.get("internalDate"),
                        "time_label": format_email_time(m.get("internalDate")),
                        "body": self._body_cache.get(ref["id"], ""),
                    })
                self._loaded.emit(msgs, tok, append, "")
            except Exception as exc:
                self._loaded.emit([], "", append, str(exc))
            finally:
                self._busy = False

        threading.Thread(target=_worker, daemon=True).start()

    def _on_loaded(self, msgs: list, next_tok: str, append: bool, err: str) -> None:
        self._rf_btn.set_spinning(False)
        if err:
            self._show_connect_state(err)
            return
        if not append:
            self._messages = []
            self._msg_ids.clear()
            self._last_loaded_at = time.monotonic()
        for m in msgs:
            mid = m.get("id", "")
            if mid and mid not in self._msg_ids:
                self._msg_ids.add(mid)
                self._messages.append(m)
        self._next_page_token = next_tok
        self._rebuild_list()

    def _rebuild_list(self) -> None:
        _clear_layout(self._list)
        self._cards.clear()
        self._expanded_id = ""
        self._odometer.set_value(len(self._messages))

        if not self._messages:
            card = QFrame()
            card.setStyleSheet(
                "QFrame { background: rgba(12,16,22,165); border: 1px solid rgba(94,200,245,56); border-radius: 14px; }"
            )
            cl = QVBoxLayout(card)
            cl.setContentsMargins(16, 18, 16, 18)
            cl.setSpacing(10)
            lbl = QLabel("No unread emails in the last 48 hours.")
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl.setFont(crisp_font(UI_FONT, 12, QFont.Weight.Medium))
            lbl.setStyleSheet("color: #d0dbe4; border: none; background: transparent;")
            cl.addWidget(lbl)
            more = self._make_load_more_btn("Tap to load older unread")
            cl.addWidget(more, 0, Qt.AlignmentFlag.AlignCenter)
            self._list.addWidget(card)
            self._list.addStretch(1)
            return

        for m in self._messages:
            c = _EmailCardWidget(m)
            c.hovered_changed.connect(self._on_card_hover)
            c.summarize_clicked.connect(self._summarize_item)
            c.mark_read_clicked.connect(self._mark_read_item)
            c.draft_submitted.connect(self._draft_item)
            c.more_clicked.connect(self._open_overlay)
            self._cards[m["id"]] = c
            self._list.addWidget(c)

        # Always show 'Tap to load more (+10)' so user can pull older unread anytime
        more_btn = self._make_load_more_btn("Tap to load more")
        self._list.addWidget(more_btn)
        self._list.addStretch(1)

    def _make_load_more_btn(self, text: str) -> QPushButton:
        b = QPushButton(text)
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.setFixedHeight(34)
        b.setFont(crisp_font(UI_FONT, 11, QFont.Weight.DemiBold))
        b.setStyleSheet(
            "QPushButton { background: rgba(94,200,245,20); color: #bceaff; "
            "border: 1px dashed rgba(94,200,245,92); border-radius: 11px; padding: 4px 14px; }"
            "QPushButton:hover { background: rgba(94,200,245,42); color: #ffffff; }"
        )
        b.clicked.connect(self._load_more)
        return b

    # ---- Hover accordion (0.75s dwell, single-ticker smooth + auto-focus) ----
    def _on_card_hover(self, msg_id: str, entered: bool) -> None:
        if entered:
            self._leave_timer.stop()
            if msg_id == self._expanded_id:
                return
            # Ignore stray enter jitter caused by cards shifting under the cursor during expand
            if time.monotonic() < self._hover_lock_until:
                return
            self._hover_target_id = msg_id
            self._hover_timer.start()
        else:
            if time.monotonic() < self._hover_lock_until:
                return
            if self._hover_target_id == msg_id:
                self._hover_timer.stop()
            self._leave_timer.start()

    def _apply_hover_expand(self) -> None:
        target = self._hover_target_id
        if not target or target not in self._cards:
            return
        self._expanded_id = target
        self._hover_lock_until = time.monotonic() + 0.36
        for mid, card in self._cards.items():
            card.set_accordion_state("expanded" if mid == target else "compact")
        self._start_accordion_anim()
        target_card = self._cards[target]
        QTimer.singleShot(80, lambda c=target_card: self._scroll.smooth_scroll_to_widget(c, margin=14))
        QTimer.singleShot(300, lambda c=target_card: self._scroll.smooth_scroll_to_widget(c, margin=14))
        if target not in self._body_cache:
            self._fetch_body_async(target)

    def _relax_accordion(self) -> None:
        # Don't collapse while user is typing in a draft bar
        for card in self._cards.values():
            if card._draft_open:
                return
        self._expanded_id = ""
        for card in self._cards.values():
            card.set_accordion_state("normal")
        self._start_accordion_anim()

    def _start_accordion_anim(self) -> None:
        self._acc_last_t = time.monotonic()
        if not self._acc_timer.isActive():
            self._acc_timer.start()

    def _tick_accordion(self) -> None:
        now = time.monotonic()
        dt = min(0.04, max(0.001, now - self._acc_last_t))
        self._acc_last_t = now
        rate = min(1.0, dt * 13.5)
        moving = False
        for card in list(self._cards.values()):
            if getattr(card, "_dismissing", False):
                continue
            cur = card._cur_h
            tgt = card._target_h
            if abs(tgt - cur) > 0.6:
                nh = cur + (tgt - cur) * rate
                card._cur_h = nh
                card.setFixedHeight(int(round(nh)))
                moving = True
            elif int(round(cur)) != int(round(tgt)):
                card._cur_h = tgt
                card.setFixedHeight(int(round(tgt)))
        if not moving:
            self._acc_timer.stop()

    def _fetch_body_async(self, msg_id: str) -> None:
        if msg_id in self._body_fetching or msg_id in self._body_cache:
            return
        self._body_fetching.add(msg_id)

        def _worker() -> None:
            try:
                from googleapiclient.discovery import build
                creds = _load_creds(interactive=False)
                if not creds or not creds.valid:
                    return
                svc = build("gmail", "v1", credentials=creds, cache_discovery=False)
                m = svc.users().messages().get(userId="me", id=msg_id, format="full").execute()
                body = _decode_body_part(m.get("payload") or {}) or m.get("snippet", "")
                self._body_ready.emit(msg_id, body)
            except Exception:
                pass
            finally:
                self._body_fetching.discard(msg_id)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_body_ready(self, msg_id: str, body: str) -> None:
        self._body_cache[msg_id] = body
        card = self._cards.get(msg_id)
        if card is not None:
            card.set_full_body(body)
        if self._stack.currentIndex() == 1 and self._ov_item.get("id") == msg_id:
            self._ov_body.setPlainText(body)

    # ---- Actions ----
    def _summarize_item(self, item: dict) -> None:
        body = self._body_cache.get(item.get("id", "")) or item.get("snippet", "")
        self.ask_q_requested.emit(
            f"Summarize this email from {item.get('sender', 'Unknown')} "
            f"(Subject: '{item.get('subject', '')}'):\n{body[:1400]}"
        )

    def _draft_item(self, item: dict, instruction: str) -> None:
        self.ask_q_requested.emit(
            f"Draft a Gmail reply (save to Drafts, do NOT send) to {item.get('from_raw') or item.get('sender')} "
            f"for email '{item.get('subject', '')}'. Instructions: {instruction}"
        )

    def _mark_read_item(self, item: dict) -> None:
        mid = item.get("id", "")
        if not mid:
            return

        def _worker() -> None:
            try:
                from googleapiclient.discovery import build
                creds = _load_creds(interactive=False)
                if not creds or not creds.valid:
                    self._marked_read.emit(mid, "Not signed in.")
                    return
                svc = build("gmail", "v1", credentials=creds, cache_discovery=False)
                svc.users().messages().modify(
                    userId="me", id=mid, body={"removeLabelIds": ["UNREAD"]},
                ).execute()
                self._marked_read.emit(mid, "")
            except Exception as exc:
                self._marked_read.emit(mid, str(exc))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_marked_read(self, msg_id: str, err: str) -> None:
        if err:
            if "insufficientPermissions" in err or "403" in err:
                self._show_connect_state(
                    "Mark as Read needs the updated Gmail scope.\n"
                    f"Delete {TOKEN_FILE.name} in data/ and click Refresh once to re-consent."
                )
            return
        self._messages = [m for m in self._messages if m.get("id") != msg_id]
        self._msg_ids.discard(msg_id)
        self._rebuild_list()


# ---- GCal & Tasks Chronological Panel -----------------------------------
class GCalPanel(QWidget):
    """Unified chronological Google Calendar & Tasks view with distinct icons & dynamic sizing."""

    back_requested = Signal()
    ask_q_requested = Signal(str)
    _loaded = Signal(object, object, str)
    _task_completed = Signal(str, str)
    _item_deleted = Signal(str, str, str)   # (kind: "event"|"task", item_id, err)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._busy = False
        self._events: list[dict] = []
        self._tasks: list[dict] = []
        self._last_loaded_at = 0.0
        self._loaded.connect(self._on_loaded)
        self._task_completed.connect(self._on_task_completed)
        self._item_deleted.connect(self._on_item_deleted)
        self._build_ui()

    def _build_ui(self) -> None:
        self.setStyleSheet("background: transparent;")
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)

        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        back = _BackCircleButton()
        back.clicked.connect(self.back_requested.emit)
        hdr.addWidget(back)

        title = QLabel("GCal & Tasks")
        title.setFont(crisp_font(UI_FONT, 15, QFont.Weight.DemiBold))
        title.setStyleSheet("color: #fcebeb; background: transparent;")
        hdr.addWidget(title)
        hdr.addStretch(1)

        self._pill = QLabel(datetime.date.today().strftime("%a %d"))
        self._pill.setFont(crisp_font(UI_FONT, 11, QFont.Weight.DemiBold))
        self._pill.setStyleSheet(
            "background: rgba(255,97,97,36); color: #ffd1d1; "
            "border: 1px solid rgba(255,97,97,86); border-radius: 10px; padding: 3px 10px;"
        )
        hdr.addWidget(self._pill)

        open_both_btn = QPushButton("Open ↗")
        open_both_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        open_both_btn.setFont(crisp_font(UI_FONT, 11, QFont.Weight.Medium))
        open_both_btn.setToolTip("Open Google Calendar & Tasks in two Brave app windows")
        open_both_btn.setStyleSheet(
            "QPushButton { background: transparent; color: #ffc89c; border: none; padding: 2px 4px; }"
            "QPushButton:hover { color: #ffffff; }"
        )
        def _open_cal_and_tasks() -> None:
            open_in_brave_app("https://calendar.google.com/")
            open_in_brave_app("https://tasks.google.com/")
        open_both_btn.clicked.connect(_open_cal_and_tasks)
        hdr.addWidget(open_both_btn)

        self._rf_btn = CrossfadeIconButton(
            "refresh", size=22, accent="#FF6161", fg="#F2D8D8", stroke=2.0,
            tooltip="Refresh schedule",
        )
        self._rf_btn.clicked.connect(lambda: self.refresh(interactive=not TOKEN_FILE.exists(), force=True))
        hdr.addWidget(self._rf_btn)
        root.addLayout(hdr)

        self._scroll = RubberBandScrollArea()
        self._list = self._scroll.content_layout
        root.addWidget(self._scroll, 1)

        # Natural-language quick-book bar
        bar = QFrame()
        bar.setFixedHeight(42)
        bar.setStyleSheet(
            "QFrame { background: rgba(8,9,13,188); border: 1px solid rgba(255,255,255,40); border-radius: 21px; }"
        )
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(14, 4, 6, 4)
        bl.setSpacing(6)
        self._book_in = QLineEdit()
        self._book_in.setFont(crisp_font(UI_FONT, 12, QFont.Weight.Normal))
        self._book_in.setPlaceholderText("Task 3pm Chemistry  ·  or  Block 2h tomorrow for Physics...")
        self._book_in.setStyleSheet("QLineEdit { background: transparent; color: #f6f6f8; border: none; }")
        self._book_in.returnPressed.connect(self._submit_book)
        bl.addWidget(self._book_in, 1)

        send = QPushButton("↑")
        send.setFixedSize(30, 30)
        send.setCursor(Qt.CursorShape.PointingHandCursor)
        send.setFont(crisp_font(UI_FONT, 14, QFont.Weight.Bold))
        send.setStyleSheet(
            "QPushButton { background: #ffffff; color: #0d0d10; border: none; border-radius: 15px; padding-bottom: 2px; }"
            "QPushButton:hover { background: #e8e8ec; }"
        )
        send.clicked.connect(self._submit_book)
        bl.addWidget(send)
        self._book_bar = bar
        root.addWidget(bar)

        self._show_connect_state()

    def _submit_book(self) -> None:
        raw = self._book_in.text().strip()
        if not raw:
            return
        self._book_in.clear()
        # Subtle pulse feedback on send before transitioning smoothly to Chat
        self._book_bar.setStyleSheet(
            "QFrame { background: rgba(255,97,97,36); border: 1px solid rgba(255,140,140,150); border-radius: 21px; }"
        )
        def _send_go() -> None:
            self._book_bar.setStyleSheet(
                "QFrame { background: rgba(8,9,13,188); border: 1px solid rgba(255,255,255,40); border-radius: 21px; }"
            )
            self.ask_q_requested.emit(raw)
        QTimer.singleShot(140, _send_go)

    def _show_connect_state(self, msg: str = "") -> None:
        _clear_layout(self._list)
        card = QFrame()
        card.setStyleSheet(
            "QFrame { background: rgba(16,12,14,165); border: 1px solid rgba(255,97,97,64); border-radius: 14px; }"
        )
        cl = QVBoxLayout(card)
        cl.setContentsMargins(16, 18, 16, 18)
        text = msg or (
            "Shares the same Google OAuth sign-in as Gmail.\n"
            f"Place OAuth JSON at {CREDS_FILE} and click Refresh."
        )
        lbl = QLabel(text)
        lbl.setWordWrap(True)
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl.setFont(crisp_font(UI_FONT, 11, QFont.Weight.Medium))
        lbl.setStyleSheet("color: #dfd0d0; border: none; background: transparent;")
        cl.addWidget(lbl)
        self._list.addWidget(card)
        self._list.addStretch(1)

    def _show_shimmer_cards(self, count: int) -> None:
        _clear_layout(self._list)
        n = max(2, min(6, count))
        ch = 88 if n <= 2 else (70 if n <= 4 else 54)
        for i in range(n):
            self._list.addWidget(ShimmerCard(height=ch, radius=14.0, phase_offset=i * 0.16))
        self._list.addStretch(1)

    def refresh(self, interactive: bool = False, force: bool = False) -> None:
        if self._busy:
            return
        if not force and (self._events or self._tasks) and (time.monotonic() - self._last_loaded_at) < 300.0:
            return
        if not _google_libs_ok():
            self._show_connect_state(
                "Install Google API libs to enable live Calendar & Tasks:\n"
                "uv pip install google-api-python-client google-auth-oauthlib"
            )
            return
        if not TOKEN_FILE.exists() and not interactive:
            self._show_connect_state()
            return
        self._busy = True
        self._rf_btn.set_spinning(True)
        self._show_shimmer_cards(len(self._events) + len(self._tasks) or 3)

        def _worker() -> None:
            try:
                from googleapiclient.discovery import build
                creds = _load_creds(interactive=interactive)
                if not creds or not creds.valid:
                    self._loaded.emit([], [], "Not signed in.")
                    return
                cal = build("calendar", "v3", credentials=creds, cache_discovery=False)
                now_dt = datetime.datetime.now(datetime.timezone.utc)
                day_start = datetime.datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).astimezone(datetime.timezone.utc)
                end_dt = now_dt + datetime.timedelta(days=1)
                ev_res = cal.events().list(
                    calendarId="primary",
                    timeMin=day_start.isoformat(),
                    timeMax=end_dt.isoformat(),
                    maxResults=12,
                    singleEvents=True,
                    orderBy="startTime",
                ).execute()
                events = ev_res.get("items", [])

                t_svc = build("tasks", "v1", credentials=creds, cache_discovery=False)
                t_res = t_svc.tasks().list(tasklist="@default", showCompleted=False, maxResults=12).execute()
                tasks = t_res.get("items", [])
                self._loaded.emit(events, tasks, "")
            except Exception as exc:
                self._loaded.emit([], [], str(exc))
            finally:
                self._busy = False

        threading.Thread(target=_worker, daemon=True).start()

    def _on_loaded(self, events: list, tasks: list, err: str) -> None:
        self._rf_btn.set_spinning(False)
        if err:
            self._show_connect_state(err)
            return
        self._events = events
        self._tasks = tasks
        self._last_loaded_at = time.monotonic()
        self._render_timeline()

    def _complete_task(self, task: dict) -> None:
        tid = task.get("id", "")
        if not tid:
            return

        def _worker() -> None:
            try:
                from googleapiclient.discovery import build
                creds = _load_creds(interactive=False)
                if not creds or not creds.valid:
                    self._task_completed.emit(tid, "Not signed in.")
                    return
                t_svc = build("tasks", "v1", credentials=creds, cache_discovery=False)
                t_svc.tasks().patch(tasklist="@default", task=tid, body={"status": "completed"}).execute()
                self._task_completed.emit(tid, "")
            except Exception as exc:
                self._task_completed.emit(tid, str(exc))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_task_completed(self, task_id: str, err: str) -> None:
        if err:
            return
        self._tasks = [t for t in self._tasks if t.get("id") != task_id]
        self._render_timeline()

    def _delete_item(self, kind: str, item: dict) -> None:
        iid = str(item.get("id") or "")
        if not iid:
            return

        def _worker() -> None:
            try:
                if kind == "event":
                    delete_calendar_event(iid)
                else:
                    delete_google_task(iid)
                self._item_deleted.emit(kind, iid, "")
            except Exception as exc:
                self._item_deleted.emit(kind, iid, str(exc))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_item_deleted(self, kind: str, item_id: str, err: str) -> None:
        if err:
            print(f"[gcal] delete {kind} failed: {err}")
            return
        if kind == "event":
            self._events = [e for e in self._events if e.get("id") != item_id]
        else:
            self._tasks = [t for t in self._tasks if t.get("id") != item_id]
        self._render_timeline()

    def _render_timeline(self) -> None:
        _clear_layout(self._list)
        unified: list[tuple[tuple[int, int, int], str, dict, str]] = []

        for ev in self._events:
            start = ev.get("start", {}).get("dateTime", ev.get("start", {}).get("date", ""))
            if "T" in start:
                try:
                    dt = datetime.datetime.fromisoformat(start.replace("Z", "+00:00")).astimezone()
                    sk = (0, dt.hour, dt.minute)
                    tlabel = dt.strftime("%H:%M")
                except Exception:
                    sk = (0, 23, 59)
                    tlabel = start[11:16]
            else:
                sk = (1, 0, 0)
                tlabel = "All day"
            unified.append((sk, "event", ev, tlabel))

        for t in self._tasks:
            has_t, tm, tlabel = parse_task_sort_time(t)
            sk = (0, tm.hour, tm.minute) if has_t else (2, 0, 0)
            unified.append((sk, "task", t, tlabel))

        unified.sort(key=lambda item: item[0])
        if not unified:
            self._show_connect_state("Clear schedule — no upcoming events or open tasks.")
            return

        # Dynamic space allocation based on item count
        count = len(unified)
        if count <= 2:
            card_h, title_px, sub_show = 96, 15, True
            self._list.setSpacing(12)
        elif count <= 4:
            card_h, title_px, sub_show = 72, 13, True
            self._list.setSpacing(9)
        else:
            card_h, title_px, sub_show = 54, 12, False
            self._list.setSpacing(6)

        for _, kind, data, tlabel in unified:
            if kind == "event":
                sw = SwipeableCard(
                    right_label="Prep",
                    right_icon="q_mark",
                    right_color="#5EC8F5",
                    left_label="Resched",
                    left_icon="defer",
                    left_color="#FF8585",
                    radius=14.0,
                    dismiss_on_right=True,
                    dismiss_on_left=True,
                )
                sw.setFixedHeight(card_h)
                sw.swiped_right.connect(lambda d=data: self.ask_q_requested.emit(
                    f"Give me quick prep notes for my calendar event: {d.get('summary', '(Untitled)')}"
                ))
                sw.swiped_left.connect(lambda d=data: self.ask_q_requested.emit(
                    f"Help me reschedule my event: {d.get('summary', '(Untitled)')}"
                ))
                sw.body.setStyleSheet(
                    "#SwipeBody { background: rgba(255,97,97,18); border: 1px solid rgba(255,97,97,66); border-radius: 14px; }"
                )
                rl = QHBoxLayout(sw.body)
                rl.setContentsMargins(12, 10, 12, 10)
                rl.setSpacing(12)

                bar = QFrame()
                bar.setFixedSize(4, max(24, card_h - 30))
                bar.setStyleSheet("background: #FF6161; border-radius: 2px; border: none;")
                rl.addWidget(bar)

                rl.addWidget(_IconBadge("calendar", "#FF6161", size=34 if count <= 3 else 28))

                col = QVBoxLayout()
                col.setSpacing(2)
                top_r = QHBoxLayout()
                top_r.setSpacing(8)
                tag = QLabel("EVENT")
                tag.setFont(crisp_font(CODE_FONT, 10, QFont.Weight.DemiBold))
                tag.setStyleSheet("color: #ff9c9c; border: none; background: transparent;")
                tl = QLabel(tlabel)
                tl.setFont(crisp_font(CODE_FONT, 11, QFont.Weight.DemiBold))
                tl.setStyleSheet("color: #ffd6d6; border: none; background: transparent;")
                top_r.addWidget(tag)
                top_r.addWidget(tl)
                top_r.addStretch(1)
                col.addLayout(top_r)

                nm = QLabel(data.get("summary", "(Untitled)"))
                nm.setFont(crisp_font(UI_FONT, title_px, QFont.Weight.DemiBold))
                nm.setStyleSheet("color: #ffffff; border: none; background: transparent;")
                col.addWidget(nm)
                if sub_show and data.get("location"):
                    loc = QLabel(str(data.get("location")))
                    loc.setFont(crisp_font(UI_FONT, 11, QFont.Weight.Normal))
                    loc.setStyleSheet("color: #d6b6b6; border: none; background: transparent;")
                    col.addWidget(loc)
                rl.addLayout(col, 1)

                del_btn = CrossfadeIconButton(
                    "trash", size=28,
                    accent="#FF6161", fg="#c99a9a", stroke=1.7,
                    tooltip="Delete event",
                )
                del_btn.clicked.connect(
                    lambda _=False, d=data, card=sw: card.animate_dismiss(-1.0, on_done=lambda dd=d: self._delete_item("event", dd))
                )
                rl.addWidget(del_btn)
                self._list.addWidget(sw)
            else:
                sw = SwipeableCard(
                    right_label="Done",
                    right_icon="check_circle",
                    right_color="#7EF2A6",
                    left_label="Defer",
                    left_icon="defer",
                    left_color="#F5B95E",
                    radius=14.0,
                    dismiss_on_right=True,
                    dismiss_on_left=True,
                )
                sw.setFixedHeight(card_h)
                sw.swiped_right.connect(lambda d=data: self._complete_task(d))
                sw.swiped_left.connect(lambda d=data: self.ask_q_requested.emit(
                    f"Help me defer or break down task: {d.get('title', '')}"
                ))
                sw.body.setStyleSheet(
                    "#SwipeBody { background: rgba(245,185,94,18); border: 1px solid rgba(245,185,94,68); border-radius: 14px; }"
                )
                rl = QHBoxLayout(sw.body)
                rl.setContentsMargins(12, 10, 12, 10)
                rl.setSpacing(12)

                bar = QFrame()
                bar.setFixedSize(4, max(24, card_h - 30))
                bar.setStyleSheet("background: #F5B95E; border-radius: 2px; border: none;")
                rl.addWidget(bar)

                chk_btn = CrossfadeIconButton(
                    "circle", size=34 if count <= 3 else 28,
                    accent="#7EF2A6", fg="#F5B95E", stroke=1.9,
                    tooltip="Mark task complete",
                )
                chk_btn.clicked.connect(lambda _=False, d=data, b=chk_btn, card=sw: (b.set_icon_name("check_circle", "#7EF2A6"), card.animate_dismiss(1.0, on_done=lambda dd=d: self._complete_task(dd))))
                rl.addWidget(chk_btn)

                col = QVBoxLayout()
                col.setSpacing(2)
                top_r = QHBoxLayout()
                top_r.setSpacing(8)
                tag = QLabel("TASK")
                tag.setFont(crisp_font(CODE_FONT, 10, QFont.Weight.DemiBold))
                tag.setStyleSheet("color: #f5b95e; border: none; background: transparent;")
                tl = QLabel(tlabel)
                tl.setFont(crisp_font(CODE_FONT, 11, QFont.Weight.DemiBold))
                tl.setStyleSheet("color: #ffe8c2; border: none; background: transparent;")
                top_r.addWidget(tag)
                top_r.addWidget(tl)
                top_r.addStretch(1)
                col.addLayout(top_r)

                nm = QLabel(data.get("title", ""))
                nm.setFont(crisp_font(UI_FONT, title_px, QFont.Weight.DemiBold))
                nm.setStyleSheet("color: #fff6e6; border: none; background: transparent;")
                col.addWidget(nm)
                if sub_show and data.get("notes"):
                    clean_note = "\n".join(
                        ln for ln in str(data.get("notes")).splitlines()
                        if not ln.strip().lower().startswith("time:")
                    ).strip()
                    if clean_note:
                        nt = QLabel(clean_note[:80])
                        nt.setFont(crisp_font(UI_FONT, 11, QFont.Weight.Normal))
                        nt.setStyleSheet("color: #d6c5a4; border: none; background: transparent;")
                        col.addWidget(nt)
                rl.addLayout(col, 1)

                del_btn = CrossfadeIconButton(
                    "trash", size=28,
                    accent="#FF6161", fg="#c9b492", stroke=1.7,
                    tooltip="Delete task",
                )
                del_btn.clicked.connect(
                    lambda _=False, d=data, card=sw: card.animate_dismiss(-1.0, on_done=lambda dd=d: self._delete_item("task", dd))
                )
                rl.addWidget(del_btn)
                self._list.addWidget(sw)

        if count <= 3:
            self._list.addStretch(1)
        else:
            self._list.addStretch(1)
