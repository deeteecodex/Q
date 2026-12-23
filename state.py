"""Tiny persistent state (a JSON file) so Q remembers things between runs."""

import json
from pathlib import Path

STATE_FILE = Path(__file__).parent / "data" / "state.json"


def load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}          # first run, or the file is unreadable: start fresh


def save_state(state: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")
