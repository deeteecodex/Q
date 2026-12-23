"""vision_check.py - isolated check: can Luna look at a screenshot, how fast, how many tokens?

Costs a few cents (3 small API calls). Nothing is saved to disk. No Q, no mic, no voice.
Needs: uv pip install --no-cache mss pillow

Run:  python vision_check.py
Test A: full screen, 1280 px wide, detail "low"
Test B: full screen, 1280 px wide, detail "high"
Test C: a centre crop (about 640x400), detail "high"  (what circle-to-search would send)
Look at the answer quality, 'first text' time and input tokens, then decide the defaults.
"""
import base64
import ctypes
import io
import os
import time

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    pass

import mss
from dotenv import load_dotenv
from openai import OpenAI
from PIL import Image

load_dotenv()
MODEL = "gpt-6-luna"
EFFORT = "low"
PROMPT = "In one or two short sentences, what is on my screen?"


def grab(region=None, max_w=1280):
    """Screenshot (whole primary monitor, or region=(l,t,r,b)) -> JPEG bytes, scaled to max_w."""
    with mss.mss() as sct:
        mon = sct.monitors[1]
        box = mon if region is None else {
            "left": mon["left"] + region[0], "top": mon["top"] + region[1],
            "width": region[2] - region[0], "height": region[3] - region[1]}
        shot = sct.grab(box)
    img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
    full = img.size
    if img.width > max_w:
        img = img.resize((max_w, round(img.height * max_w / img.width)), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=80)
    return buf.getvalue(), full, img.size


def ask(client, jpeg, detail):
    b64 = base64.b64encode(jpeg).decode()
    t0 = time.perf_counter()
    first, text, usage = None, "", None
    stream = client.responses.create(
        model=MODEL, reasoning={"effort": EFFORT}, store=False, stream=True,
        input=[{"role": "user", "content": [
            {"type": "input_text", "text": PROMPT},
            {"type": "input_image", "image_url": f"data:image/jpeg;base64,{b64}", "detail": detail},
        ]}])
    for ev in stream:
        if ev.type == "response.output_text.delta":
            if first is None:
                first = time.perf_counter() - t0
            text += ev.delta
        elif ev.type == "response.completed":
            usage = ev.response.usage
    total = time.perf_counter() - t0
    return text.strip(), first, total, usage


def main():
    if not os.getenv("OPENAI_API_KEY"):
        print("No OPENAI_API_KEY in .env")
        return
    client = OpenAI()
    print("Put something interesting on screen. Starting in 5 s...")
    time.sleep(5)

    with mss.mss() as sct:
        mw, mh = sct.monitors[1]["width"], sct.monitors[1]["height"]
    cw, ch = min(640, mw), min(400, mh)
    crop = ((mw - cw) // 2, (mh - ch) // 2, (mw - cw) // 2 + cw, (mh - ch) // 2 + ch)

    tests = [("A full, low", None, "low"), ("B full, high", None, "high"), ("C crop, high", crop, "high")]
    # one throwaway call so the first real test is not a cold connection
    jpeg, _, _ = grab(None)
    ask(client, jpeg, "low")

    for label, region, detail in tests:
        jpeg, full, sent = grab(region)
        try:
            text, first, total, usage = ask(client, jpeg, detail)
        except Exception as e:
            print(f"\n{label}: FAILED -> {e}")
            continue
        tok = getattr(usage, "input_tokens", "?")
        print(f"\n{label}: captured {full[0]}x{full[1]}, sent {sent[0]}x{sent[1]}, "
              f"{len(jpeg) // 1024} KB, input tokens {tok}")
        print(f"  first text {first:.2f} s, total {total:.2f} s" if first else "  no text came back")
        print(f"  answer: {text}")


if __name__ == "__main__":
    main()
