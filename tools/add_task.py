"""add_task: create a real task in Google Tasks (@default list).

Structured args come from the model (so casual phrasing like "Yoo, add a task at 11PM for work"
becomes title="Work", due_date="2026-12-22", time_24h="23:00").
Google Tasks API strips time-of-day from `due`, so we store `Time: HH:MM` in `notes`
so GCalPanel sorts tasks chronologically alongside Calendar events.
"""

import datetime

from google_panels import create_google_task

PERMISSION = "safe"
ABILITY = "add a task or reminder to Google Tasks"

SCHEMA = {
    "type": "function",
    "name": "add_task",
    "description": (
        "Add a task or reminder to my Google Tasks list. Use whenever I ask to add, create, "
        "or set a task, todo, or reminder — whether from Chat, Voice, or the GCal & Tasks box. "
        "Extract ONLY the clean task title (never include greetings like 'Yo' or phrases like "
        "'add a task at 11PM')."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "title": {
                "type": "string",
                "description": "Short, clean task title only (e.g. 'Work', 'Chemistry homework', 'Call Mom').",
            },
            "due_date": {
                "type": "string",
                "description": "Due date in YYYY-MM-DD format (use today's date from the clock if not specified).",
            },
            "time_24h": {
                "type": "string",
                "description": "Optional time in 24-hour HH:MM format (e.g. '23:00' for 11 PM, '00:00' for 12 AM), or '' if no time given.",
            },
            "notes": {
                "type": "string",
                "description": "Optional extra notes ('' if none).",
            },
        },
        "required": ["title", "due_date", "time_24h", "notes"],
        "additionalProperties": False,
    },
    "strict": True,
}


def run(title: str, due_date: str = "", time_24h: str = "", notes: str = "") -> str:
    clean_title = (title or "").strip()
    if not clean_title:
        return "Refused: missing task title. Nothing was added."
    try:
        d = datetime.date.fromisoformat(due_date.strip()) if due_date.strip() else datetime.date.today()
    except ValueError:
        d = datetime.date.today()
    t = (time_24h or "").strip()
    parts = []
    if t:
        parts.append(f"Time: {t}")
    if (notes or "").strip():
        parts.append(notes.strip())
    final_notes = "\n".join(parts)
    try:
        create_google_task(title=clean_title, due_date=d, notes=final_notes)
    except Exception as exc:
        return f"Failed to add task: {exc}"
    when = d.strftime("%a %b %d") + (f" at {t}" if t else "")
    return f"Added Google Task '{clean_title}' for {when}."
