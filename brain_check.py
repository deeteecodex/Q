"""brain_check.py - isolated test of the OpenAI API, before we build brain.py.

Checks three things:
  1) your key in .env works
  2) the model IDs exist on your account
  3) how fast each model starts talking (time to first token / first sentence)

Run:  python brain_check.py
"""
import os
import re
import time
from pathlib import Path

from dotenv import load_dotenv
from openai import OpenAI

# Read OPENAI_API_KEY from the .env file sitting next to this script.
load_dotenv(Path(__file__).parent / ".env")
if not os.getenv("OPENAI_API_KEY"):
    raise SystemExit("No OPENAI_API_KEY found. Put it in a file named .env next to this script.")
print("API key found.")

# ONE client for the whole script. It keeps its connection open between calls,
# so only the very first request pays the connection-setup cost.
client = OpenAI(timeout=30.0)

INSTRUCTIONS = (
    "You are Q, my voice assistant. Reply in short spoken English, "
    "two or three sentences. No markdown, no lists, no emoji."
)
PROMPT = "Explain why the sky is blue."

# (model id, reasoning effort). Effort "none" means: don't think first, just talk.
CONFIGS = [
    ("gpt-6-luna", "none"),
    ("gpt-6-luna", "low"),
    ("gpt-6.1-terra", "none"),
]
RUNS_PER_CONFIG = 3

# A sentence is "finished" when we see . ! or ? followed by whitespace.
SENTENCE_END = re.compile(r"[.!?]\s")


def run_once(model: str, effort: str):
    """One streamed request. Returns (first_token_s, first_sentence_s, total_s, text)."""
    t0 = time.perf_counter()
    first_token = None
    first_sentence = None
    text = ""

    stream = client.responses.create(
        model=model,
        instructions=INSTRUCTIONS,
        input=PROMPT,
        reasoning={"effort": effort},
        stream=True,
    )
    for event in stream:
        if event.type == "response.output_text.delta":
            now = time.perf_counter() - t0
            if first_token is None:
                first_token = now
            text += event.delta
            if first_sentence is None and SENTENCE_END.search(text):
                first_sentence = now
    total = time.perf_counter() - t0
    return first_token, first_sentence, total, text


def fmt(seconds):
    return "  n/a" if seconds is None else f"{seconds:5.2f}s"


for model, effort in CONFIGS:
    print(f"\n=== {model}  effort={effort} ===")
    for i in range(1, RUNS_PER_CONFIG + 1):
        try:
            tok, sent, total, text = run_once(model, effort)
        except Exception as e:  # keep going so one bad model doesn't hide the others
            print(f"  run {i}: FAILED -> {type(e).__name__}: {e}")
            break
        print(f"  run {i}: first token {fmt(tok)} | first sentence {fmt(sent)} | total {fmt(total)}")
        if i == 1:
            print(f"          reply: {text[:140]!r}")

print("\nIgnore run 1 (it includes connection setup). Compare runs 2 and 3.")
