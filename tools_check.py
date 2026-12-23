"""tools_check.py - prove that function calling works with our brain setup BEFORE touching brain.py.

Same pattern as brain_check.py: a tiny standalone script, so if something breaks we know it is the API
and not our code. The tool here is FAKE: nothing is opened on your PC, it just returns a string.

It checks, with the exact setup brain.py uses (Responses API, streaming, store=False, Luna at effort low):
  A. A normal chat question with tools attached -> must NOT call a tool (and shows the normal latency).
  B. "Open Chrome" -> must call open_app with app="chrome" (shows how fast the call arrives).
  C. The round trip: run the fake tool, send the result back, the model answers in words.
  D. "Open Photoshop" (not on our allow-list) -> the model calls the tool, OUR CODE refuses, and Q says so in words.

Run:  python tools_check.py        (costs a fraction of a cent; reads OPENAI_API_KEY from .env)
"""
import json
import os
import time
from pathlib import Path

from dotenv import load_dotenv
from openai import OpenAI

load_dotenv(Path(__file__).parent / ".env")

# Keep these the same as in brain.py.
MODEL = "gpt-6-luna"
EFFORT = "low"
INSTRUCTIONS = (
    "You are Q, a dry British voice assistant. Your replies are spoken aloud: one to three short sentences, "
    "no markdown. When I ask you to open an app, call the open_app tool with the app name as I said it. "
    "The tool tells you whether it worked: report the result in one short sentence."
)

# Responses API tool shape: flat (name, description, parameters sit at the top level), unlike Chat Completions.
# strict=True needs additionalProperties=False and every property listed in "required".
TOOLS = [{
    "type": "function",
    "name": "open_app",
    "description": "Open an application on my PC. Use only when I ask you to open or launch an app.",
    "parameters": {
        "type": "object",
        "properties": {
            "app": {"type": "string", "description": "The app name as I said it, for example Chrome or Notepad."},
        },
        "required": ["app"],
        "additionalProperties": False,
    },
    "strict": True,
}]


# The allow-list lives in OUR code, not in the model's schema: the model passes the name as I said it,
# our code decides. (A strict enum forced the model to pick an allowed app instead of refusing.)
ALLOWED_APPS = {
    "chrome": "chrome", "google chrome": "chrome", "browser": "chrome",
    "notepad": "notepad", "calculator": "calculator", "calc": "calculator",
}


def fake_open_app(app: str) -> str:
    key = ALLOWED_APPS.get(app.strip().lower())
    if key is None:
        return f"Refused: '{app}' is not on the allow-list. Nothing was opened."
    return f"Opened {key}. (fake: nothing was really opened)"


def run_turn(client: OpenAI, input_items: list, label: str) -> dict:
    """One streamed request. Prints timings and what the model produced, returns the details."""
    print(f"\n=== {label} ===")
    t0 = time.perf_counter()
    first_token = None
    call_done = None
    text_parts: list[str] = []
    event_types: list[str] = []
    output = None
    usage = None
    ended_with = None

    stream = client.responses.create(
        model=MODEL,
        instructions=INSTRUCTIONS,
        input=input_items,
        tools=TOOLS,
        reasoning={"effort": EFFORT},
        store=False,                                  # we keep our own history (same as brain.py)
        include=["reasoning.encrypted_content"],      # needed so reasoning items can be sent back with store=False
        stream=True,
    )
    for event in stream:
        if event.type not in event_types:
            event_types.append(event.type)
        if event.type == "response.output_text.delta":
            if first_token is None:
                first_token = time.perf_counter() - t0
            text_parts.append(event.delta)
        elif event.type == "response.output_item.done" and event.item.type == "function_call":
            if call_done is None:
                call_done = time.perf_counter() - t0   # the call and all its arguments are complete
        elif event.type in ("response.completed", "response.incomplete", "response.failed"):
            ended_with = event.type
            output = event.response.output
            usage = event.response.usage
    total = time.perf_counter() - t0

    text = "".join(text_parts).strip()
    item_types = [item.type for item in (output or [])]
    calls = [item for item in (output or []) if item.type == "function_call"]
    print(f"ended with: {ended_with} | output items in order: {item_types}")
    print(f"first token: {first_token:.2f}s" if first_token is not None else "first token: (no text)")
    print(f"tool call complete: {call_done:.2f}s" if call_done is not None else "tool call: none")
    print(f"total: {total:.2f}s | tokens in/out: "
          f"{getattr(usage, 'input_tokens', '?')}/{getattr(usage, 'output_tokens', '?')}")
    for call in calls:
        print(f"CALL: {call.name}({call.arguments})  call_id={call.call_id}")
    if text:
        print(f"TEXT: {text}")
    print(f"event types seen: {event_types}")
    return {"output": list(output or []), "calls": calls, "text": text}


def main() -> None:
    if not os.getenv("OPENAI_API_KEY"):
        raise SystemExit("No OPENAI_API_KEY in .env")
    client = OpenAI(timeout=30.0)
    results = {}

    # A: plain chat. Also warms the connection, so B and C are not slowed by connection setup.
    a = run_turn(client, [{"role": "user", "content": "How are you doing today?"}], "A: plain chat, tools attached")
    results["A: no tool call on plain chat"] = not a["calls"] and bool(a["text"])

    # B: the real test: should produce a function call.
    user = {"role": "user", "content": "Open Chrome for me."}
    b = run_turn(client, [user], "B: 'Open Chrome for me.'")
    ok_b = len(b["calls"]) == 1 and b["calls"][0].name == "open_app" \
        and "chrome" in json.loads(b["calls"][0].arguments).get("app", "").lower()
    results["B: open_app(chrome) was called"] = ok_b

    # C: run the fake tool, send the result back, the model answers in words.
    if ok_b:
        call = b["calls"][0]
        result = fake_open_app(json.loads(call.arguments)["app"])
        print(f"\n(running the fake tool) -> {result}")
        # Next request = what we sent + EVERYTHING the model produced (including reasoning items) + our result.
        follow_up = [user] + b["output"] + [
            {"type": "function_call_output", "call_id": call.call_id, "output": result},
        ]
        try:
            c = run_turn(client, follow_up, "C: tool result sent back")
            results["C: model answered in words after the tool result"] = bool(c["text"]) and not c["calls"]
        except Exception as exc:
            print(f"C FAILED -> {type(exc).__name__}: {exc}")
            print("Read the error bottom-up and bring it to Claude. Likely the replay of reasoning items.")
            results["C: model answered in words after the tool result"] = False
    else:
        results["C: model answered in words after the tool result"] = False
        print("\nSkipping C because B did not produce the expected call.")

    # D: an app that is not on our allow-list. The model should call the tool; OUR CODE refuses; the model says so.
    user_d = {"role": "user", "content": "Open Photoshop please."}
    d = run_turn(client, [user_d], "D: app not on the allow-list")
    passed_d = False
    if d["calls"]:
        call = d["calls"][0]
        result = fake_open_app(json.loads(call.arguments).get("app", ""))
        print(f"\n(running the fake tool) -> {result}")
        follow = [user_d] + d["output"] + [
            {"type": "function_call_output", "call_id": call.call_id, "output": result},
        ]
        d2 = run_turn(client, follow, "D2: refusal sent back")
        passed_d = result.startswith("Refused") and bool(d2["text"]) and not d2["calls"]
    else:
        passed_d = bool(d["text"])             # it refused on its own, also fine
    results["D: Photoshop refused by our code, Q says so in words"] = passed_d

    print("\n=== SUMMARY ===")
    for name, passed in results.items():
        print(f"{'PASS' if passed else 'FAIL'}  {name}")
    print("\nBring the whole output to Claude (or the part that FAILED).")


main()
