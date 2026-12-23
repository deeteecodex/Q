"""draft_email: save a draft in Gmail Drafts (NEVER sends automatically)."""

from google_panels import create_gmail_draft

PERMISSION = "safe"
ABILITY = "save an email draft in Gmail (never sends)"

SCHEMA = {
    "type": "function",
    "name": "draft_email",
    "description": (
        "Write and save an email draft to my Gmail Drafts folder. NEVER sends emails. "
        "Use when I ask to draft or prepare an email."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "to": {
                "type": "string",
                "description": "Recipient email address if known, otherwise ''.",
            },
            "subject": {
                "type": "string",
                "description": "Email subject line.",
            },
            "body": {
                "type": "string",
                "description": "Full plain-text email body.",
            },
        },
        "required": ["to", "subject", "body"],
        "additionalProperties": False,
    },
    "strict": True,
}


def run(to: str, subject: str, body: str) -> str:
    safe_to = (to or "").strip()
    if "@" not in safe_to:
        safe_to = ""
    subj = (subject or "").strip() or "(No subject)"
    text = (body or "").strip()
    if not text:
        return "Refused: email body is empty. No draft saved."
    try:
        create_gmail_draft(safe_to, subj, text)
    except Exception as exc:
        return f"Failed to save draft: {exc}"
    target = safe_to or "(no recipient yet)"
    return f"Saved Gmail draft '{subj}' to {target}."
