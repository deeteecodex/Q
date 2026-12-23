"""voice_check_http.py - ElevenLabs v4 Turbo over plain HTTP *streaming*, no WebSocket.

Why HTTP streaming: Q sends COMPLETE sentences, which is exactly what the "Stream speech"
endpoint is for. Audio comes back in chunks while it is still being generated.

This script checks:
  1) key + voice id + model work from Python on your machine
  2) time to first byte / first 0.2 s of audio  (the number you actually feel)
  3) what the quota counter charges per character (do tags cost credits?)
It plays every line, so LISTEN. A full run sends about 350 characters.

.env needs:  ELEVENLABS_API_KEY=...   and   ELEVENLABS_VOICE_ID=...
Run:         python voice_check_http.py        (httpx comes with the openai package, nothing to install)
"""
import os
import time
import wave
from pathlib import Path

import httpx
import numpy as np
import sounddevice as sd
from dotenv import load_dotenv

load_dotenv(Path(__file__).parent / ".env")
API_KEY = (os.getenv("ELEVENLABS_API_KEY") or "").strip().strip("\"'")
VOICE_ID = (os.getenv("ELEVENLABS_VOICE_ID") or "").strip().strip("\"'")
if not API_KEY or not VOICE_ID:
    raise SystemExit("Put ELEVENLABS_API_KEY and ELEVENLABS_VOICE_ID in the .env file next to this script.")
print("Key and voice id found.")

# ---- Tunables ---------------------------------------------------------
MODEL_ID = "eleven_v4_turbo"
OUTPUT_FORMAT = "pcm_24000"        # raw 16-bit mono PCM at 24 kHz, same rate Kokoro plays at
SAMPLE_RATE = 24000
STABILITY = 0.5                    # lower = more range and more tag response, higher = steadier
SIMILARITY = 0.75
TAIL_PAD_S = 0.3                   # silence appended before playback (tests the clipped-ending theory)
PACE_TAG = "[deadpan]"              # prefixed to every line to slow the voice; "" to hear it without
# -----------------------------------------------------------------------

BASE = "https://api.elevenlabs.io"
LINES = [
    "Hey there, good to hear you. What are we working on today?",
    "[laughing] Okay, that one actually got me. Why did the scarecrow get promoted? He was outstanding in his field.",
    "[sigh] That sounds like a rough day. Want to tell me what happened, or would you rather just unwind for a bit?",
    "[whispering] Don't tell anyone, but I think we're getting somewhere.",
]

# ONE client for the whole script. It keeps the connection open between requests, so only the
# very first request pays the connection setup. Q will do the same.
client = httpx.Client(headers={"xi-api-key": API_KEY}, timeout=httpx.Timeout(30.0))


def quota_used():
    """Characters used so far this period, as ElevenLabs counts them (None if the lookup fails)."""
    try:
        resp = client.get(f"{BASE}/v1/user/subscription")
        resp.raise_for_status()
        data = resp.json()
        print(f"Quota: {data.get('character_count')} of {data.get('character_limit')} used")
        return data.get("character_count")
    except Exception as exc:
        print(f"(quota lookup skipped: {type(exc).__name__}: {exc})")
        return None


def speak_line(text: str, previous_text):
    """One sentence = one streamed request. Returns timings, the audio, and the billing header."""
    payload = f"{PACE_TAG} {text}" if PACE_TAG else text
    body = {
        "text": payload,
        "model_id": MODEL_ID,
        "voice_settings": {"stability": STABILITY, "similarity_boost": SIMILARITY},
    }
    if previous_text:
        body["previous_text"] = previous_text   # helps the voice flow from the last sentence

    t0 = time.perf_counter()
    first_byte = None
    first_200ms = None
    pcm = bytearray()
    with client.stream("POST", f"{BASE}/v1/text-to-speech/{VOICE_ID}/stream",
                       params={"output_format": OUTPUT_FORMAT}, json=body) as resp:
        if resp.status_code != 200:
            resp.read()
            # THE useful part of any rejected request is the server's own explanation:
            raise RuntimeError(f"HTTP {resp.status_code}: {resp.text}")
        cost = resp.headers.get("character-cost")
        for chunk in resp.iter_bytes():
            now = time.perf_counter() - t0
            if first_byte is None:
                first_byte = now
            pcm += chunk
            if first_200ms is None and len(pcm) >= 9600:    # 9600 bytes = 0.2 s at 24 kHz, 16-bit
                first_200ms = now
    total = time.perf_counter() - t0
    if len(pcm) % 2:
        pcm = pcm[:-1]                                      # drop half a sample, if any
    samples = np.frombuffer(bytes(pcm), dtype="<i2").astype(np.float32) / 32768.0
    return payload, first_byte, first_200ms, total, samples, cost


def save_wav(index: int, samples) -> Path:
    """Save the exact audio we received, so you can play it in a normal player."""
    out = Path(__file__).parent / "voice_check_out"
    out.mkdir(exist_ok=True)
    path = out / f"line{index}.wav"
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes((np.clip(samples, -1.0, 1.0) * 32767).astype("<i2").tobytes())
    return path


def tail_report(samples) -> None:
    """Does the audio itself fade out naturally, or does it stop while still loud?"""
    peak = float(np.max(np.abs(samples))) or 1e-9
    n = int(0.05 * SAMPLE_RATE)                              # the last 50 ms
    tail = float(np.sqrt(np.mean(samples[-n:] ** 2)))
    print(f"   tail check: last 50 ms is {tail / peak * 100:.0f}% of the peak level "
          f"(near 0 = natural fade-out, high = the audio itself ends abruptly)")


def fmt(seconds):
    return " n/a " if seconds is None else f"{seconds:.2f}s"


print()
quota_before = quota_used()     # this call also opens the connection, so line 1 is not penalised
chars_sent = 0
previous = None
for i, line in enumerate(LINES, 1):
    print(f"\n[{i}] {line}")
    try:
        payload, first_byte, first_200ms, total, samples, cost = speak_line(line, previous)
    except Exception as exc:
        print(f"   FAILED -> {type(exc).__name__}: {exc}")
        break
    chars_sent += len(payload)
    previous = line
    print(f"   first byte {fmt(first_byte)} | first 0.2 s of audio {fmt(first_200ms)} | "
          f"all audio {fmt(total)} | {len(samples) / SAMPLE_RATE:.1f}s of speech | character-cost header: {cost}")
    path = save_wav(i, samples)
    print(f"   saved: {path}")
    tail_report(samples)
    padded = np.concatenate([samples, np.zeros(int(TAIL_PAD_S * SAMPLE_RATE), dtype=np.float32)])
    sd.play(padded, SAMPLE_RATE)
    sd.wait()

print(f"\nSent {chars_sent} characters this run (tags and the pace tag included).")
quota_after = quota_used()
if quota_before is not None and quota_after is not None:
    print(f"The quota counter moved by {quota_after - quota_before} for {chars_sent} characters sent.")
print("Did it sound like Q?")
