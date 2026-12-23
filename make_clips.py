"""make_clips.py - generate Q's reaction clips ONCE, in the live voice, and save them to disk.

After this, playing a clip is free: it comes from data/clips/, not from ElevenLabs.
The clips use the same STYLE_TAG as the live voice (see tts_eleven.py), so they match it.

Run:   python make_clips.py            makes only the clips that are missing
       python make_clips.py --force    makes them all again
       python make_clips.py --play     also plays each clip as it is made, so you can judge it by ear
Edit CLIPS below to change the phrases (delete a .wav from data/clips/ and re-run to redo just that one).
Filenames are  <category>_<number>.wav ; the category before the underscore is how Q finds them.
"""
import sys
import wave
from pathlib import Path

from tts_eleven import CREDITS_PER_CHAR, STYLE_TAG, ElevenVoice, VoiceError

CLIPS = {
    "thinking": ["Hmm.", "Let me think.", "One sec.", "Let me see.", "Give me a sec."],
    "ack": ["Got it.", "Sure.", "On it.", "Okay.", "Right."],
    "done": ["Done.", "All set.", "There you go.", "Finished."],
    "oops": ["Sorry, I missed that.", "Hmm, that didn't work.", "Something went wrong there.", "Let me try that again."],
    "here": ["You can look at it here.", "It's on your screen.", "Bottom right, if you're curious.", "The link's in the corner."],
    "fallback": ["The connection dropped. Do try that again."],
}
OUT_DIR = Path(__file__).parent / "data" / "clips"
SAMPLE_RATE = 24000
LEAD_IN_S = 0.32   # wake-up silence so USB headphones never eat the first syllable

force = "--force" in sys.argv
play = "--play" in sys.argv

voice = ElevenVoice()
if not voice.configured:
    raise SystemExit("Put ELEVENLABS_API_KEY and ELEVENLABS_VOICE_ID in the .env file next to this script.")
OUT_DIR.mkdir(parents=True, exist_ok=True)

todo = []   # (filename, text)
for category, phrases in CLIPS.items():
    for number, text in enumerate(phrases, 1):
        name = f"{category}_{number}.wav"
        if force or not (OUT_DIR / name).exists():
            todo.append((name, text))

if not todo:
    raise SystemExit("All clips already exist. Use --force to make them again.")

chars = sum(len(text) + (len(STYLE_TAG) + 1 if STYLE_TAG else 0) for _, text in todo)
print(f"{len(todo)} clips to make, about {chars} characters = roughly {chars * CREDITS_PER_CHAR:.0f} credits.")
print(f"Style tag in front of each clip: {STYLE_TAG!r}")
input("Press Enter to go, or Ctrl+C to cancel... ")

if play:
    import sounddevice as sd
import numpy as np

voice.open()
manifest = []
try:
    for name, text in todo:
        try:
            pcm = b"".join(voice.stream(text))
        except VoiceError as exc:
            print(f"FAILED on {text!r} -> {exc.kind}: {exc}")
            break
        pcm = pcm[: len(pcm) - len(pcm) % 2]           # never half a sample
        # Ensure at least LEAD_IN_S of leading silence (USB headset wakeup deadzone).
        samples = np.frombuffer(pcm, dtype="<i2") if pcm else np.zeros(0, dtype="<i2")
        lead = int(np.argmax(np.abs(samples) > 328)) if np.any(np.abs(samples) > 328) else len(samples)
        pad = max(0, int(LEAD_IN_S * SAMPLE_RATE) - lead)
        if pad:
            pcm = (np.concatenate([np.zeros(pad, dtype="<i2"), samples])).tobytes()
        with wave.open(str(OUT_DIR / name), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(SAMPLE_RATE)
            wf.writeframes(pcm)
        seconds = len(pcm) / 2 / SAMPLE_RATE
        print(f"  {name:<14} {seconds:.1f}s  {voice.last_cost:.0f} credits  {text!r}")
        manifest.append(f"{name}: {text}")
        if play:
            samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
            sd.play(np.concatenate([samples, np.zeros(int(0.4 * SAMPLE_RATE), dtype=np.float32)]), SAMPLE_RATE)
            sd.wait()
finally:
    voice.close()

# A human-readable list of what is in the folder (rewritten from the real files each time).
lines = []
for category, phrases in CLIPS.items():
    for number, text in enumerate(phrases, 1):
        if (OUT_DIR / f"{category}_{number}.wav").exists():
            lines.append(f"{category}_{number}.wav: {text}")
(OUT_DIR / "manifest.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
print(f"\nDone. {len(lines)} clips in {OUT_DIR}")
print(f"This month so far: {voice.meter.credits:,.0f} credits.")
