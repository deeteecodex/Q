"""demo_risky: a harmless tool that exists ONLY to test the spoken confirmation gate by voice.

It does nothing on my PC. It is switched off by default, so Q never even hears about it. To test:
  1. set ENABLED = True below and restart Q
  2. say "run the demo" (or "test the confirmation")
  3. Q asks out loud; answer yes, no, nothing, or something unrelated, and watch the island card
  4. set ENABLED = False again when done

When a real risky tool exists (a click, a delete), copy this file's shape: PERMISSION = "risky", a describe()
that returns a short verb phrase for the question, and a run() that does the work.
"""

ENABLED = False

PERMISSION = "risky"
ABILITY = "run the harmless confirmation demo"

SCHEMA = {
    "type": "function",
    "name": "demo_risky",
    "description": "A harmless demo action that does nothing on my PC. Use only when I ask you to run the demo "
                   "or test the confirmation.",
    "parameters": {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
    "strict": True,
}


def describe() -> str:
    return "run the harmless demo"


def run() -> str:
    return "The demo action ran. Nothing on the PC was touched."
