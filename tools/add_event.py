"""add_event: create a real event on Google Calendar (primary calendar)."""

import datetime

from google_panels import create_calendar_event

PERMISSION = "safe"
ABILITY = "create an event on Google Calendar"

SCHEMA = {
    "type": "function",
    "name": "add_event",
    "description": (
        "Book an event or time block on my primary Google Calendar. Use whenever I ask to "
        "schedule, book, or block time for an event or meeting (use add_task for simple todos/tasks). "
        "Extract ONLY the clean event title."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "title": {
                "type": "string",
                "description": "Short, clean event title (e.g. 'Physics study', 'Dentist').",
            },
            "start_iso": {
                "type": "string",
                "description": "Start local datetime in YYYY-MM-DDTHH:MM:00 format.",
            },
            "duration_minutes": {
                "type": "integer",
                "description": "Event duration in minutes (default 60 if not specified; 15 to 720).",
            },
            "notes": {
                "type": "string",
                "description": "Optional description/notes ('' if none).",
            },
        },
        "required": ["title", "start_iso", "duration_minutes", "notes"],
        "additionalProperties": False,
    },
    "strict": True,
}


def run(title: str, start_iso: str, duration_minutes: int = 60, notes: str = "") -> str:
    clean_title = (title or "").strip() or "Blocked time"
    try:
        start_dt = datetime.datetime.fromisoformat(str(start_iso).strip().replace("Z", "+00:00"))
    except ValueError:
        return f"Failed: invalid start time '{start_iso}'. Nothing was booked."
    dur = max(15, min(720, int(duration_minutes or 60)))
    end_dt = start_dt + datetime.timedelta(minutes=dur)
    try:
        create_calendar_event(clean_title, start_dt, end_dt, (notes or "").strip())
    except Exception as exc:
        return f"Failed to book calendar event: {exc}"
    when = f"{start_dt.strftime('%a %b %d, %H:%M')}–{end_dt.strftime('%H:%M')}"
    return f"Booked '{clean_title}' on Google Calendar ({when})."
