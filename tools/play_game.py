"""play_game: unified dispatcher for Q's local single-player game solvers.

Collapses 4 separate tool schemas (~1,078 tokens) into 1 compact schema (~130 tokens)
while keeping every solver isolated in its own module (play_2048, play_wordle,
play_minesweeper, play_sudoku). Zero extra latency.
"""

from __future__ import annotations

from typing import Callable

from . import play_2048, play_dino, play_minesweeper, play_snake, play_sudoku, play_wordle

PERMISSION = "safe"
ABILITY = "auto-play live 2048, Wordle, Minesweeper, Sudoku, Chrome Dino, or Snake locally"
SILENT = True
TERMINAL = False

_GAMES = {
    "2048": play_2048,
    "wordle": play_wordle,
    "minesweeper": play_minesweeper,
    "sudoku": play_sudoku,
    "dino": play_dino,
    "snake": play_snake,
}


def set_swipe_visual(fn: Callable[..., None] | None) -> None:
    """Wire the non-blocking ghost-cursor glide into every game solver."""
    for mod in _GAMES.values():
        mod.swipe_visual = fn


SCHEMA = {
    "type": "function",
    "name": "play_game",
    "description": (
        "Auto-play a live game in the focused window locally (no Hands mode/approval). "
        "ONLY call when I explicitly ask to play/solve it; for hints or questions use look_screen. "
        "Rejects static images and stops on Pause, focus change, or mouse movement."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "game": {
                "type": "string",
                "enum": ["2048", "wordle", "minesweeper", "sudoku", "dino", "snake"],
                "description": "Which game is on screen.",
            },
            "visual_cursor": {
                "type": "boolean",
                "description": "Show ghost cursor glide (default true).",
                "default": True,
            },
        },
        "required": ["game"],
        "additionalProperties": False,
    },
}


def run(game: str, visual_cursor: bool = True) -> str:
    key = (game or "").strip().lower()
    mod = _GAMES.get(key)
    if mod is None:
        return f"Error: unsupported game '{game}'. Supported: {', '.join(_GAMES)}."
    return mod.run(visual_cursor=visual_cursor)
