"""sfx_check.py - listen to Q's sounds and test the headset wake-up, with no Q running (free: no API, no credits).

  python sfx_check.py              interactive: type a sound name to hear it, `all` plays every sound in order,
                                   `awake` runs the wake-up test, `export` writes WAVs to sfx_out/, `q` quits
  python sfx_check.py summon       plays that one sound (a few times) and exits
  python sfx_check.py awake        the wake-up test only
  python sfx_check.py export       write every sound to sfx_out/<name>.wav (open them in any player, or a waveform editor)

The wake-up test: my USB headset swallowed the first ~0.2-0.3 s of audio after it had been idle (it clipped the start of the
weekday greeting). Three trials, each: the stream is open and silent for 10 s, then the 'click' (the shortest, so the most
exposed) and the 'summon' play. Listen to whether the START of each sound is whole:
  1 plain      nothing special
  2 lead-in    0.35 s of silence in front of every sound
  3 keep-awake an inaudible trickle of noise keeps the device awake
"""

import sys
import time
import wave
from pathlib import Path

import numpy as np

import sfx

OUT_DIR = Path(__file__).parent / "sfx_out"
IDLE_S = 10


def play_and_wait(player: sfx.SfxPlayer, name: str) -> None:
    player.play(name)
    time.sleep(len(player.sounds[name]) / sfx.SR + 0.25 + player.lead_in_s)


def listen(player: sfx.SfxPlayer, name: str, times: int = 2) -> None:
    for _ in range(times):
        print(f"  > {name}")
        play_and_wait(player, name)
        time.sleep(0.4)


def play_all(player: sfx.SfxPlayer) -> None:
    for name in sfx.RECIPES:
        print(f"  > {name}")
        play_and_wait(player, name)
        time.sleep(0.7)


def export() -> None:
    OUT_DIR.mkdir(exist_ok=True)
    for name, data in ((n, sfx.build(n)) for n in sfx.RECIPES):
        pcm = (np.clip(data * sfx.VOLUME, -1, 1) * 32767).astype(np.int16)
        with wave.open(str(OUT_DIR / f"{name}.wav"), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(sfx.SR)
            w.writeframes(pcm.tobytes())
    print(f"wrote {len(sfx.RECIPES)} WAVs to {OUT_DIR}")


def awake_test() -> None:
    trials = (("1 hiss -66 dB", "noise", -66.0), ("2 hum 25 Hz -52 dB", "tone", -52.0), ("3 hum 25 Hz -42 dB", "tone", -42.0))
    for label, mode, db in trials:
        player = sfx.SfxPlayer(keep_awake=True, awake_mode=mode, awake_db=db)
        player.start()
        print(f"\ntrial {label}: stream open, idle for {IDLE_S} s ... (stay quiet, do not touch the volume; listen for any hiss or hum)")
        time.sleep(IDLE_S)
        print("  now: click, hover, summon")
        play_and_wait(player, "click")
        time.sleep(0.6)
        play_and_wait(player, "hover")
        time.sleep(0.6)
        play_and_wait(player, "summon")
        player.stop()
        time.sleep(1.0)
    print("\nTell me for each trial (1, 2, 3): were click, hover and summon heard WHOLE, clipped, or silent? And did the signal itself hiss or hum?")


def main() -> None:
    arg = sys.argv[1] if len(sys.argv) > 1 else ""
    if arg == "export":
        export()
        return
    if arg == "awake":
        awake_test()
        return
    player = sfx.SfxPlayer(keep_awake=False, lead_in_s=0.0)
    player.start()
    time.sleep(0.5)
    try:
        if arg in sfx.RECIPES:
            listen(player, arg, 3)
            return
        print("sounds:", ", ".join(sfx.RECIPES))
        while True:
            cmd = input("sound name / all / awake / export / q > ").strip().lower()
            if cmd in ("q", "quit", ""):
                break
            if cmd == "all":
                play_all(player)
            elif cmd == "export":
                export()
            elif cmd == "awake":
                player.stop()
                awake_test()
                player = sfx.SfxPlayer(keep_awake=False, lead_in_s=0.0)
                player.start()
            elif cmd in sfx.RECIPES:
                listen(player, cmd)
            else:
                print("  unknown. sounds:", ", ".join(sfx.RECIPES))
    finally:
        player.stop()


if __name__ == "__main__":
    main()
