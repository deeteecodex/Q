"""make_greetings.py - Q's weekday greetings: WRITTEN by Q itself, then recorded ONCE in the live voice.

Q plays today's greeting the first time I summon it each calendar day (main.py, clips.todays_greeting_category()).
The greeting is a file in data/clips/ named <weekday>_1.wav, so playing it costs nothing and starts instantly.

How the lines are made, so they sound like Q talking and not like a recording: Q's own persona prompt
(brain.SYSTEM_PROMPT) plus a short brief: welcome me warmly in your own dry way, speak like a person, say the day
naturally. The model writes one line per weekday into data/greetings.json. Nothing is recorded (no ElevenLabs credits
are spent) until I approve the lines. A line that mentions the time of day is rewritten automatically, because the
clip is chosen by weekday only and I may summon Q at any hour.

Run:  python make_greetings.py                  write the missing lines, show them, ask what to do
      python make_greetings.py --play           also play each clip right after it is recorded
      python make_greetings.py --text           only write and show the lines (no recording, no credits)
      python make_greetings.py --redo all       write new lines for every day  (or:  --redo monday friday)
At the prompt:  y = record,  r = rewrite all,  a day name (like tuesday) = rewrite that day,  e = I edit the file myself.
Editing data/greetings.json by hand is fine: a changed line is re-recorded, an unchanged one is left alone.
"""

import json
import re
import sys
import wave
from pathlib import Path

from clips import WEEKDAYS

ROOT = Path(__file__).parent
LINES_FILE = ROOT / "data" / "greetings.json"
OUT_DIR = ROOT / "data" / "clips"
SAMPLE_RATE = 24000
MIN_CHARS, MAX_CHARS = 55, 140          # a greeting is one or two short sentences
ATTEMPTS = 4                            # tries per day before accepting the best of them

DAY_HINTS = {
    "monday": "the week is just starting",
    "tuesday": "the week is under way and nothing dramatic has happened yet",
    "wednesday": "the very middle of the week",
    "thursday": "the end of the week is in sight",
    "friday": "the week is nearly done",
    "saturday": "the weekend, and yet here I am at the desk",
    "sunday": "the quiet last day of the week",
}

BRIEF = (
    "I have just summoned you for the first time today, and today is {Day} ({hint}). Welcome me. "
    "Be genuinely welcoming, with a dry smile: warmer than your usual deadpan, as if you are pleased I turned up, "
    "but still unmistakably Q. Speak like a person talking, not like a notice: contractions, a natural pause or two, "
    "no stiff phrases. Mention the day of the week once, naturally. "
    "One or two short sentences, {lo} to {hi} characters in total. "
    "Do not mention the time of day (morning, afternoon, evening, night), because I may summon you at any hour. "
    "Do not ask how I am, and do not start with 'Q here'. No emoji, no markdown, no [tags]. English only. "
    "{avoid}Write only the greeting itself."
)

TIME_OF_DAY = re.compile(r"\b(morning|afternoon|evening|night|tonight|midnight|noon|dawn|dusk)\b", re.IGNORECASE)


def clean_line(text: str) -> str:
    """Whatever the model returned -> one plain spoken line (no quotes, markdown, [tags] or a 'Q:' label)."""
    text = re.sub(r"\[[^\]]*\]", "", text or "")
    text = re.sub(r"[*_`#>]+", "", text)
    text = re.sub(r"^\s*Q\s*[:\-]\s*", "", text.strip())
    text = " ".join(text.split()).strip(" \"'\u201c\u201d")
    return text


def problems(day: str, text: str) -> list[str]:
    """Why a line is not good enough (empty list = fine)."""
    found = []
    if not text:
        return ["empty"]
    if TIME_OF_DAY.search(text):
        found.append("mentions the time of day")
    if not re.search(rf"\b{day}s?\b", text, re.IGNORECASE):
        found.append(f"does not mention {day.capitalize()}")
    if len(text) < MIN_CHARS:
        found.append(f"too short ({len(text)} characters)")
    if len(text) > MAX_CHARS + 25:
        found.append(f"too long ({len(text)} characters)")
    return found


def load() -> dict:
    try:
        data = json.loads(LINES_FILE.read_text(encoding="utf-8"))
        return {"lines": dict(data.get("lines", {})), "recorded": dict(data.get("recorded", {}))}
    except (OSError, ValueError, AttributeError):
        return {"lines": {}, "recorded": {}}


def save(data: dict) -> None:
    LINES_FILE.parent.mkdir(parents=True, exist_ok=True)
    LINES_FILE.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def to_record(data: dict) -> list[str]:
    """Days whose line is new or changed since it was recorded, or whose clip file is missing."""
    return [d for d in WEEKDAYS
            if data["lines"].get(d) and (data["lines"][d] != data["recorded"].get(d) or not (OUT_DIR / f"{d}_1.wav").exists())]


def write_line(client, day: str, others: list[str]) -> str:
    """Ask Q (its own persona prompt + the brief) for one greeting; retry while it breaks the rules."""
    from brain import EFFORT, MODEL, SYSTEM_PROMPT
    avoid = ("Make it sound different from these greetings I already have: " + " | ".join(others) + ". ") if others else ""
    brief = BRIEF.format(Day=day.capitalize(), hint=DAY_HINTS[day], lo=MIN_CHARS, hi=MAX_CHARS, avoid=avoid)
    best, best_problems = "", ["empty"]
    for attempt in range(1, ATTEMPTS + 1):
        if hasattr(client, "complete_text"):
            raw = client.complete_text(instructions=SYSTEM_PROMPT, prompt=brief, model=MODEL, effort=EFFORT)
        else:
            response = client.responses.create(model=MODEL, reasoning={"effort": EFFORT}, instructions=SYSTEM_PROMPT,
                                               input=brief, store=False)
            raw = response.output_text
        text = clean_line(raw)
        found = problems(day, text)
        if not found:
            return text
        print(f"    ({day}: attempt {attempt} rejected: {', '.join(found)})")
        if len(found) < len(best_problems) or not best:
            best, best_problems = text, found
    print(f"    ({day}: using the best attempt anyway; fix it by hand in {LINES_FILE.name} if you like)")
    return best


def show(data: dict, style_tag: str, per_char: float) -> None:
    print()
    for d in WEEKDAYS:
        text = data["lines"].get(d, "")
        if not text:
            continue
        mark = "recorded" if data["recorded"].get(d) == text and (OUT_DIR / f"{d}_1.wav").exists() else "to record"
        print(f"  {d.capitalize():<10} [{mark}]  {text}")
    todo = to_record(data)
    chars = sum(len(data["lines"][d]) + (len(style_tag) + 1 if style_tag else 0) for d in todo)
    print(f"\n  {len(todo)} to record: about {chars} characters = roughly {chars * per_char:.0f} credits "
          f"(style tag {style_tag!r} in front of each).")


def record(data: dict, voice, play: bool) -> None:
    from tts_eleven import VoiceError
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    if play:
        import numpy as np
        import sounddevice as sd
    voice.open()
    try:
        for day in to_record(data):
            text = data["lines"][day]
            try:
                pcm = b"".join(voice.stream(text))
            except VoiceError as exc:
                print(f"FAILED on {day}: {exc.kind}: {exc}")
                break
            pcm = pcm[: len(pcm) - len(pcm) % 2]                    # never half a sample
            with wave.open(str(OUT_DIR / f"{day}_1.wav"), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(SAMPLE_RATE)
                wf.writeframes(pcm)
            data["recorded"][day] = text
            save(data)                                               # progress survives an interruption
            print(f"  {day + '_1.wav':<14} {len(pcm) / 2 / SAMPLE_RATE:.1f}s  {voice.last_cost:.0f} credits  {text!r}")
            if play:
                samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
                sd.play(np.concatenate([samples, np.zeros(int(0.4 * SAMPLE_RATE), dtype=np.float32)]), SAMPLE_RATE)
                sd.wait()
    finally:
        voice.close()


def main(argv=None, client=None, voice=None, ask=input) -> None:
    from dotenv import load_dotenv
    from tts_eleven import CREDITS_PER_CHAR, STYLE_TAG, ElevenVoice

    load_dotenv(ROOT / ".env")
    argv = sys.argv[1:] if argv is None else argv
    play, text_only = "--play" in argv, "--text" in argv
    redo: list[str] = []
    if "--redo" in argv:
        rest = [a.lower() for a in argv[argv.index("--redo") + 1:] if not a.startswith("--")]
        redo = list(WEEKDAYS) if "all" in rest or not rest else [d for d in rest if d in WEEKDAYS]

    data = load()

    def get_client():
        nonlocal client
        if client is None:
            from llm_backend import get_backend
            backend = get_backend("brain")
            if not backend.is_configured:
                raise SystemExit("Configure LLM_PROVIDER in .env (OpenAI key or local Ollama/LM Studio), "
                                 f"or edit {LINES_FILE} by hand.")
            print(f"  (using {backend.config.label()})")
            client = backend
        return client

    def write(days: list[str]) -> None:
        if not days:
            return
        active = get_client()
        for day in days:
            others = [t for d, t in data["lines"].items() if d != day and t]
            print(f"  writing {day.capitalize()} ...")
            data["lines"][day] = write_line(active, day, others)
            save(data)

    write([d for d in WEEKDAYS if not data["lines"].get(d) or d in redo])
    while True:
        show(data, STYLE_TAG, CREDITS_PER_CHAR)
        if text_only:
            print(f"\nLines are in {LINES_FILE}. Run again without --text to record them.")
            return
        if not to_record(data):
            print("\nEverything is recorded. (--redo <day> writes a new line for one day.)")
            return
        choice = ask("\n  y = record these   r = rewrite all   <day> = rewrite that day   e = I'll edit the file   > ").strip().lower()
        if choice in ("y", "yes"):
            break
        if choice == "r":
            write(list(WEEKDAYS))
        elif choice in WEEKDAYS:
            write([choice])
        elif choice == "e":
            print(f"\nEdit {LINES_FILE}, save, then run this again: only changed lines are recorded.")
            return
        else:
            print("  (did not understand that)")

    if voice is None:
        voice = ElevenVoice()
        if not voice.configured:
            raise SystemExit("Put ELEVENLABS_API_KEY and ELEVENLABS_VOICE_ID in the .env file next to this script.")
    record(data, voice, play)
    print(f"\nDone. This month so far: {voice.meter.credits:,.0f} credits.")


if __name__ == "__main__":
    main()
