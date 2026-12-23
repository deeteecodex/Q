"""delete_item: remove a Google Calendar event or Google Task by ID."""

from google_panels import delete_calendar_event, delete_google_task

PERMISSION = "safe"
ABILITY = "delete a Google Calendar event or Google Task when I ask"

SCHEMA = {
    "type": "function",
    "name": "delete_item",
    "description": (
        "Delete a Google Calendar event or Google Task by its exact ID. "
        "Call list_schedule first to find the exact id. Only call this when I clearly ask to delete or remove an item."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "kind": {
                "type": "string",
                "enum": ["event", "task"],
                "description": "Whether the item is a Calendar 'event' or a Google 'task'.",
            },
            "item_id": {
                "type": "string",
                "description": "Exact id returned by list_schedule.",
            },
            "label": {
                "type": "string",
                "description": "Short human-readable title of the item being deleted (for confirmation).",
            },
        },
        "required": ["kind", "item_id", "label"],
        "additionalProperties": False,
    },
    "strict": True,
}


def run(kind: str, item_id: str, label: str = "") -> str:
    k = (kind or "").strip().lower()
    iid = (item_id or "").strip()
    name = (label or iid).strip()
    if k not in ("event", "task") or not iid:
        return "Refused: need kind ('event' or 'task') and a valid item_id from list_schedule."
    try:
        if k == "event":
            delete_calendar_event(iid)
        else:
            delete_google_task(iid)
    except Exception as exc:
        return f"Failed to delete {k} '{name}': {exc}"
    return f"Deleted {k} '{name}'."
