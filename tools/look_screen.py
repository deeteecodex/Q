"""look_screen: Q looks at my screen and tells me what is on it.

One screenshot of the primary monitor, taken only when I ask ("what's on my screen?", "what am I looking at?").
The picture goes straight to the vision model and is never saved. Pause is a hard gate: while the island says
"Paused", nothing is captured (main.py sets `listening` to the island's flag).
"""

from vision import ask, grab_jpeg

PERMISSION = "read"                      # looks only, changes nothing: runs without asking
ABILITY = "look at my screen and say what is on it"

# main.py replaces this with `lambda: island.listening`. The default is True so the tool also works in a test script.
listening = lambda: True                 # noqa: E731

SCHEMA = {
    "type": "function",
    "name": "look_screen",
    "description": "Take one look at my screen and answer a question about it. Use only when I clearly ask what is on "
                   "my screen, what I am looking at, or something that needs the screen to answer. Never use it "
                   "on your own. Pass my question in plain words.",
    "parameters": {
        "type": "object",
        "properties": {
            "question": {"type": "string",
                         "description": "What I want to know about the screen, e.g. 'What is on my screen?'"},
            "read_small_text": {"type": "boolean",
                                "description": "True only if I asked you to read text or fine details; false for an overview."},
        },
        "required": ["question", "read_small_text"],
        "additionalProperties": False,
    },
    "strict": True,
}


def run(question: str, read_small_text: bool = False) -> str:
    if not listening():
        return "Refused: I am paused, so I did not look at the screen. Nothing was captured."
    jpeg = grab_jpeg()
    answer = ask(jpeg, question or "What is on my screen?", detail="high" if read_small_text else "low")
    return answer or "I looked, but the vision model gave no answer."
