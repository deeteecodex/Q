"""list_schedule: read upcoming Google Calendar events and open Google Tasks.

Lets Q observe the current schedule before creating/deleting items (avoids duplicates
and gives Q exact item IDs for delete_item).
"""

import json

from google_panels import list_google_schedule

PERMISSION = "read"
ABILITY = "check my upcoming Google Calendar events and Google Tasks"

SCHEMA = {
    "type": "function",
    "name": "list_schedule",
    "description": (
        "Read my upcoming Google Calendar events and open Google Tasks (with exact IDs). "
        "Call this BEFORE adding a task or event to check if it already exists, when I ask "
        "what's on my schedule/todo list, or to find the exact id before calling delete_item."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "days_ahead": {
                "type": "integer",
                "description": "How many days ahead to check (1 to 14; default 2).",
            },
        },
        "required": ["days_ahead"],
        "additionalProperties": False,
    },
    "strict": True,
}


def run(days_ahead: int = 2) -> str:
    try:
        data = list_google_schedule(days_ahead=days_ahead)
    except Exception as exc:
        return f"Failed to read schedule: {exc}"
    return json.dumps(data, ensure_ascii=False)
