"""search_check.py - prove that the hosted web_search tool works with our brain setup, BEFORE touching brain.py.

Same pattern as tools_check.py: a tiny standalone script, so if something breaks we know it is the API
and not our code. web_search is a HOSTED tool: OpenAI runs the search on its side, inside the same request,
so there is no round trip through our code (unlike open_app). Nothing is opened on my PC here: the open_app
call in test C is only printed, never run.

It checks, with the setup brain.py uses (Responses API, streaming, store=False, Luna at effort low):
  A. "Could you google ..."            -> the model searches, then answers (shows how long the search adds)
  B. plain chat with search attached   -> must NOT search (and shows the normal latency)
  C. "Open Notepad" with BOTH tools    -> still calls open_app (hosted + function tools can live together)
  D. a follow-up question (text-only history from A) -> answers from context, no search items replayed

It also warns if the spoken text contains links or markdown, because the voice would read them aloud.

Cost: web search is $10 per 1,000 search calls (about 1 cent each) plus the search text at Luna's token
rates. The whole script is about 3-5 searches at most: a few cents.

Run:  python search_check.py        (reads OPENAI_API_KEY from .env)
"""
import os
import re
import time
from pathlib import Path

from dotenv import load_dotenv
from openai import OpenAI

import tools

load_dotenv(Path(__file__).parent / ".env")

# Keep these the same as in brain.py.
MODEL = "gpt-6-luna"
EFFORT = "low"
INSTRUCTIONS = (
    "You are Q, my dry British voice assistant. Your replies are spoken aloud: one to three short sentences, "
    "no markdown, and never read out links. Search the web only when I ask you to look something up or when "
    "the answer clearly depends on current information. When I ask you to open an app, call the open_app tool."
)

# The hosted tool. "low" context = faster and cheaper, plenty for a spoken answer.
# user_location is only a hint to bias results (country only, no city); delete that line to send nothing.
WEB_SEARCH = {
    "type": "web_search",
    "search_context_size": "low",
    "user_location": {"type": "approximate", "country": "IN"},
}
ALL_TOOLS = [s for s in tools.SCHEMAS if s.get("type") == "function"] + [WEB_SEARCH]      # open_app (function tool) + web_search (hosted tool)

LINK_RE = re.compile(r"https?://|\]\(|\u3010|www\.")


def run_turn(client: OpenAI, input_items: list, label: str) -> dict:
    """One streamed request. Prints timings and what the model produced, returns the details."""
    print(f"\n=== {label} ===")
    t0 = time.perf_counter()
    first_token = search_start = search_done = None
    text_parts: list[str] = []
    event_types: list[str] = []
    output = None
    usage = None
    ended_with = None

    stream = client.responses.create(
        model=MODEL,
        instructions=INSTRUCTIONS,
        input=input_items,
        tools=ALL_TOOLS,
        tool_choice="auto",
        reasoning={"effort": EFFORT},
        store=False,
        include=["reasoning.encrypted_content", "web_search_call.action.sources"],
        stream=True,
    )
    for event in stream:
        if event.type not in event_types:
            event_types.append(event.type)
        now = time.perf_counter() - t0
        if event.type == "response.output_text.delta":
            if first_token is None:
                first_token = now
            text_parts.append(event.delta)
        elif event.type == "response.output_item.added" and event.item.type == "web_search_call":
            if search_start is None:
                search_start = now                  # the model decided to search
        elif event.type == "response.output_item.done" and event.item.type == "web_search_call":
            search_done = now                       # the (last) search finished
        elif event.type in ("response.completed", "response.incomplete", "response.failed"):
            ended_with = event.type
            output = event.response.output
            usage = event.response.usage
    total = time.perf_counter() - t0

    output = list(output or [])
    text = "".join(text_parts).strip()
    searches = [item for item in output if item.type == "web_search_call"]
    calls = [item for item in output if item.type == "function_call"]

    print(f"ended with: {ended_with} | output items in order: {[item.type for item in output]}")
    print(f"first token: {first_token:.2f}s" if first_token is not None else "first token: (no text)")
    if searches:
        print(f"search started at {search_start:.2f}s, last search done at {search_done:.2f}s "
              f"(the search itself added about {search_done - search_start:.2f}s)")
    print(f"total: {total:.2f}s | tokens in/out: "
          f"{getattr(usage, 'input_tokens', '?')}/{getattr(usage, 'output_tokens', '?')}")

    for item in searches:                           # what was searched, and what was read
        action = getattr(item, "action", None)
        kind = getattr(action, "type", "?")
        query = getattr(action, "query", None) or getattr(action, "queries", None)
        sources = getattr(action, "sources", None) or []
        print(f"SEARCH ({kind}): {query}  | {len(sources)} sources, first few: "
              f"{[getattr(s, 'url', s) for s in sources[:3]]}")
    for call in calls:
        print(f"CALL: {call.name}({call.arguments})  (printed only, NOT run)")
    for item in output:                             # the cited sources (the model's own links)
        if item.type == "message":
            for part in item.content:
                for ann in getattr(part, "annotations", None) or []:
                    print(f"CITED: {getattr(ann, 'title', '')!r} -> {getattr(ann, 'url', '')}")
    if text:
        print(f"TEXT: {text}")
        if LINK_RE.search(text):
            print("WARNING: the text contains a link or markdown. The voice would read it aloud, "
                  "so brain.py needs a cleaner before the text reaches the speaker.")
    print(f"event types seen: {event_types}")
    return {"text": text, "searches": searches, "calls": calls, "output": output}


def main() -> None:
    if not os.getenv("OPENAI_API_KEY"):
        raise SystemExit("No OPENAI_API_KEY in .env")
    client = OpenAI(timeout=60.0)
    results: dict[str, bool] = {}
    a_text = ""

    try:
        a = run_turn(client, [{"role": "user", "content": "Could you google what the latest news about GTA 6 is?"}],
                     "A: 'could you google ...'")
        a_text = a["text"]
        results["A: searched, then answered in words"] = bool(a["searches"]) and bool(a["text"])
    except Exception as exc:
        print(f"A FAILED -> {type(exc).__name__}: {exc}")
        print("Read the error and bring it to Claude. If it says the model does not support web_search, "
              "we try gpt-6-sol or gpt-6-astra for search turns.")
        results["A: searched, then answered in words"] = False

    try:
        b = run_turn(client, [{"role": "user", "content": "How are you doing today?"}],
                     "B: plain chat, search attached")
        results["B: no search on plain chat"] = not b["searches"] and bool(b["text"])
    except Exception as exc:
        print(f"B FAILED -> {type(exc).__name__}: {exc}")
        results["B: no search on plain chat"] = False

    try:
        c = run_turn(client, [{"role": "user", "content": "Open Notepad for me."}],
                     "C: 'open Notepad', both tools attached")
        results["C: open_app still called with web_search attached"] = \
            any(call.name == "open_app" for call in c["calls"])
    except Exception as exc:
        print(f"C FAILED -> {type(exc).__name__}: {exc}")
        results["C: open_app still called with web_search attached"] = False

    if a_text:
        try:
            history = [
                {"role": "user", "content": "Could you google what the latest news about GTA 6 is?"},
                {"role": "assistant", "content": a_text},          # text only: the search items are NOT replayed
                {"role": "user", "content": "And when does it come out?"},
            ]
            d = run_turn(client, history, "D: follow-up from text-only history")
            results["D: follow-up answered from the text-only history"] = bool(d["text"])
        except Exception as exc:
            print(f"D FAILED -> {type(exc).__name__}: {exc}")
            results["D: follow-up answered from the text-only history"] = False
    else:
        results["D: follow-up answered from the text-only history"] = False
        print("\nSkipping D because A produced no text.")

    print("\n=== SUMMARY ===")
    for name, passed in results.items():
        print(f"{'PASS' if passed else 'FAIL'}  {name}")
    print("\nBring the whole output to Claude (or the part that FAILED).")


main()
