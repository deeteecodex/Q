"""gcal_actions.py - Local-first Google Tasks & Calendar booking + Gmail draft creator.

* Task requests (containing 'task' / 'todo' / 'remind') are parsed 100% LOCALLY
  with ZERO AI calls and inserted directly into Google Tasks (@default).
* Calendar event requests try fast local parsing first (falls back to OpenAI JSON
  only for ambiguous natural language), then insert into Google Calendar.
* Gmail drafts use OpenAI to compose text and save to Gmail Drafts (NEVER sends).
"""

from __future__ import annotations

import datetime
import json
import os
import re

from google_panels import create_calendar_event, create_google_task, create_gmail_draft

_DUR_H_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:h|hr|hrs|hour|hours)\b", re.IGNORECASE)
_DUR_M_RE = re.compile(r"(\d+)\s*(?:m|min|mins|minute|minutes)\b", re.IGNORECASE)
_TIME_RE = re.compile(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b|\b([01]?\d|2[0-3]):([0-5]\d)\b", re.IGNORECASE)
_IS_TASK_RE = re.compile(r"\b(task|todo|to-do|to do|checklist|remind)\b", re.IGNORECASE)


def is_task_request(raw: str) -> bool:
    return bool(_IS_TASK_RE.search(raw or ""))


def _extract_json(text: str) -> dict:
    s = (text or "").strip()
    m = re.search(r"\{.*\}", s, re.DOTALL)
    if not m:
        return {}
    try:
        return json.loads(m.group(0))
    except Exception:
        return {}


def _extract_time_hm(raw: str) -> tuple[int, int] | None:
    mt = _TIME_RE.search(raw or "")
    if not mt:
        return None
    if mt.group(1) is not None and mt.group(3) is not None:
        hr = int(mt.group(1))
        mn = int(mt.group(2) or 0)
        mer = mt.group(3).lower()
        if mer == "pm" and hr < 12:
            hr += 12
        if mer == "am" and hr == 12:
            hr = 0
        if 0 <= hr <= 23 and 0 <= mn <= 59:
            return hr, mn
    elif mt.group(4) is not None and mt.group(5) is not None:
        return int(mt.group(4)), int(mt.group(5))
    return None


def _extract_date(raw: str) -> datetime.date:
    low = (raw or "").lower()
    today = datetime.date.today()
    if "day after tomorrow" in low:
        return today + datetime.timedelta(days=2)
    if "tomorrow" in low:
        return today + datetime.timedelta(days=1)
    return today


def parse_task_local(raw: str) -> tuple[str, datetime.date, str]:
    """Parse 'Create a task at 3PM - Chemistry' locally (ZERO AI calls).

    Returns (title, due_date, notes_time_str).
    """
    due_date = _extract_date(raw)
    hm = _extract_time_hm(raw)
    time_str = f"{hm[0]:02d}:{hm[1]:02d}" if hm is not None else ""

    # Clean casual greetings, boilerplate prefixes & punctuation so the title stays crisp
    title = raw.strip()
    title = re.sub(r"^(?:yo+|hey+|hi+|hello+|ok(?:ay)?|uh+|um+|please)[\s,!.:;-]+", "", title, flags=re.IGNORECASE)
    title = re.sub(r"^(?:please\s+)?(?:can you\s+|could you\s+)?(?:create|add|make|new|set|schedule)\s+(?:a\s+|an\s+|me\s+a\s+)?(?:google\s+)?(?:task|to-?do|reminder)\s*", "", title, flags=re.IGNORECASE)
    title = re.sub(r"\b(?:day after tomorrow|tomorrow|today)\b", "", title, flags=re.IGNORECASE)
    title = re.sub(r"\b(?:at|by)\s+(?:\d{1,2}(?::\d{2})?\s*(?:am|pm)|(?:[01]?\d|2[0-3]):[0-5]\d)\b", "", title, flags=re.IGNORECASE)
    title = re.sub(r"\b(?:\d{1,2}(?::\d{2})?\s*(?:am|pm)|(?:[01]?\d|2[0-3]):[0-5]\d)\b", "", title, flags=re.IGNORECASE)
    title = re.sub(r"^[\s\-:–—,]+|[\s\-:–—,]+$", "", title)
    title = re.sub(r"^(?:for|to|about)\s+", "", title, flags=re.IGNORECASE)
    title = re.sub(r"^[\s\-:–—,]+|[\s\-:–—,]+$", "", title)
    title = re.sub(r"\s{2,}", " ", title).strip()
    if not title:
        title = raw.strip()
    return title[:120], due_date, time_str


def create_task_local(raw_request: str) -> str:
    """Create a real Google Task with ZERO AI calls."""
    title, due_date, time_str = parse_task_local(raw_request)
    # Google Tasks API strips time-of-day from `due`, so storing HH:MM in notes lets
    # GCalPanel.parse_task_sort_time() sort this task chronologically (e.g. 15:00).
    notes = f"Time: {time_str}" if time_str else ""
    create_google_task(title=title, due_date=due_date, notes=notes)
    when = f"{due_date.strftime('%a %b %d')}" + (f" · {time_str}" if time_str else "")
    return f"Added Google Task: {title} ({when})."


def _fallback_parse_booking(raw: str) -> dict:
    now = datetime.datetime.now()
    day = _extract_date(raw)

    dur_min = 60
    mh = _DUR_H_RE.search(raw)
    mm = _DUR_M_RE.search(raw)
    if mh:
        dur_min = int(round(float(mh.group(1)) * 60))
    elif mm:
        dur_min = int(mm.group(1))

    hm = _extract_time_hm(raw)
    if hm is not None:
        hr, mn = hm
    elif day == now.date():
        next_hr = (now + datetime.timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
        hr, mn = next_hr.hour, 0
    else:
        hr, mn = 10, 0

    title = raw.strip()
    m_for = re.search(r"\bfor\s+(.+)$", raw, re.IGNORECASE)
    if m_for and not _DUR_H_RE.match(m_for.group(1).strip()) and not _DUR_M_RE.match(m_for.group(1).strip()):
        title = m_for.group(1).strip().rstrip(".")
    start = datetime.datetime.combine(day, datetime.time(hr, mn))
    return {
        "title": title[:80] or "Blocked time",
        "start_iso": start.isoformat(),
        "duration_minutes": max(15, min(720, dur_min)),
        "notes": raw,
    }


def _openai_json(system_prompt: str, user_prompt: str) -> dict:
    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not api_key:
        return {}
    try:
        from openai import OpenAI
        client = OpenAI(api_key=api_key, timeout=15.0)
        model = os.getenv("BRAIN_MODEL", "gpt-4o-mini").strip() or "gpt-4o-mini"
        resp = client.responses.create(
            model=model,
            instructions=system_prompt,
            input=user_prompt,
        )
        return _extract_json(getattr(resp, "output_text", "") or "")
    except Exception:
        return {}


def book_calendar_nl(raw_request: str) -> str:
    """Smart router: task requests go straight to Google Tasks (ZERO AI); events go to Calendar."""
    if is_task_request(raw_request):
        return create_task_local(raw_request)

    now = datetime.datetime.now().astimezone()
    sys_p = (
        f"Current local datetime: {now.isoformat()}. "
        "Convert the user's scheduling request into STRICT JSON with keys: "
        '{"title": str, "start_iso": "YYYY-MM-DDTHH:MM:00", "duration_minutes": int, "notes": str}. '
        "If no time is given, choose a sensible default (e.g. 10:00). Output JSON only."
    )
    data = _openai_json(sys_p, raw_request)
    if not data or not data.get("start_iso"):
        data = _fallback_parse_booking(raw_request)

    try:
        start_dt = datetime.datetime.fromisoformat(str(data["start_iso"]).replace("Z", "+00:00"))
    except Exception:
        fb = _fallback_parse_booking(raw_request)
        start_dt = datetime.datetime.fromisoformat(fb["start_iso"])
        data = fb

    dur = max(15, min(720, int(data.get("duration_minutes") or 60)))
    end_dt = start_dt + datetime.timedelta(minutes=dur)
    title = str(data.get("title") or "Blocked time").strip()
    notes = str(data.get("notes") or "").strip()

    create_calendar_event(title, start_dt, end_dt, notes)
    when = f"{start_dt.strftime('%a %b %d, %H:%M')}–{end_dt.strftime('%H:%M')}"
    return f"Booked on Google Calendar: {title} ({when})."


def draft_gmail_nl(prompt_text: str) -> str:
    """Generate a draft via OpenAI and save it into Gmail Drafts (never auto-sends)."""
    sys_p = (
        "Write a clear, natural email draft from the user's request. "
        "Output STRICT JSON only with keys: "
        '{"to": str, "subject": str, "body": str}. '
        "If no email address is present for 'to', leave 'to' as the name or empty string."
    )
    data = _openai_json(sys_p, prompt_text)
    if not data or not data.get("body"):
        return "Couldn't generate the draft text — check OPENAI_API_KEY and try again."
    to_addr = str(data.get("to") or "").strip()
    safe_to = to_addr if "@" in to_addr else ""
    subject = str(data.get("subject") or "(No subject)").strip()
    body = str(data.get("body") or "").strip()
    create_gmail_draft(safe_to, subject, body)
    to_note = safe_to if safe_to else f"(add recipient: {to_addr})" if to_addr else "(no recipient yet)"
    return f"Saved to Gmail Drafts — To: {to_note} · Subject: {subject}\n\n{body}\n\n(Open Mail ↗ to tweak & send.)"
