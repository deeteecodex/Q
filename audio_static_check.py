"""audio_static_check.py - finds out WHAT makes the static in my wired headphones while Q is on.

Q opens two audio streams: a speaker stream (24 kHz, silence most of the time) when it starts, and a microphone
stream (16 kHz) every time it is summoned. It also runs a voice detector on the CPU and an animated full-screen glow.
Pause stops the mic stream and the voice detector, and the static went away. This script tests each suspect alone,
so I can hear which one it is. Nothing is recorded and nothing is played: it only opens streams and keeps them idle.

How: put on the wired headphones, set the volume where I heard the static, run it, and after every test answer
y (I heard static) or n (quiet). About 2 minutes.

Run:  python audio_static_check.py
"""

import sys
import threading
import time

import numpy as np
import sounddevice as sd

SECONDS = 10


def describe_devices() -> None:
    apis = sd.query_hostapis()
    din, dout = sd.default.device
    print("Host APIs:", ", ".join(a["name"] for a in apis), "| default:", apis[sd.default.hostapi]["name"])
    for label, idx in (("default INPUT ", din), ("default OUTPUT", dout)):
        try:
            d = sd.query_devices(idx)
            print(f"  {label}: [{idx}] {d['name']}  ({apis[d['hostapi']]['name']}, native {d['default_samplerate']:.0f} Hz)")
        except Exception as exc:
            print(f"  {label}: {exc}")
    print("  (If the input is the headphones' own mic, or a 'Line In' / 'Stereo Mix' of the same sound chip as the "
          "headphone jack, that is already a suspect.)")


def open_output():
    s = sd.OutputStream(samplerate=24_000, channels=1, dtype="float32", blocksize=1024,
                        callback=lambda out, frames, t, status: out.fill(0))     # exactly what Q's speaker stream does
    s.start()
    return s.close


def open_input(rate=16_000, block=512, device=None):
    s = sd.InputStream(samplerate=rate, channels=1, dtype="float32", blocksize=block, device=device,
                       callback=lambda indata, frames, t, status: None)           # Q's mic stream, doing nothing
    s.start()
    return s.close


def open_input_native():
    din = sd.default.device[0]
    rate = int(sd.query_devices(din)["default_samplerate"])
    return open_input(rate=rate, block=rate // 31)


def open_input_wasapi():
    apis = sd.query_hostapis()
    for a in apis:
        if "WASAPI" in a["name"] and a["default_input_device"] >= 0:
            dev = a["default_input_device"]
            rate = int(sd.query_devices(dev)["default_samplerate"])
            return open_input(rate=rate, block=rate // 31, device=dev)
    return None


def cpu_load():
    """About what the voice detector costs: steady CPU work on one thread, no audio at all."""
    stop = threading.Event()

    def work():
        a = np.random.rand(200, 200).astype(np.float32)
        while not stop.is_set():
            for _ in range(20):
                a @ a
            time.sleep(0.01)
    t = threading.Thread(target=work, daemon=True)
    t.start()
    return stop.set


def both():
    close_out, close_in = open_output(), open_input()
    return lambda: (close_in(), close_out())


TESTS = [
    ("quiet", "Baseline: no streams at all (is there static even now?)", lambda: (lambda: None)),
    ("out", "OUTPUT only: Q's speaker stream playing silence (24 kHz)", open_output),
    ("in16", "INPUT only: Q's mic stream (16 kHz, 512-sample blocks), callback does nothing", open_input),
    ("innative", "INPUT only at the microphone's NATIVE rate (no resampling by Windows)", open_input_native),
    ("wasapi", "INPUT only through WASAPI (a different Windows audio path)", open_input_wasapi),
    ("cpu", "CPU load only, NO audio streams (like the voice detector running)", cpu_load),
    ("both", "BOTH streams together (what Q does while summoned)", both),
]


def main() -> None:
    describe_devices()
    print("\nWear the wired headphones. Listen carefully during each 10 second test.\n")
    heard: dict[str, str] = {}
    for key, title, starter in TESTS:
        input(f"Press Enter to start:  {title}  ")
        try:
            closer = starter()
        except Exception as exc:
            print(f"   could not run this test here ({exc}); skipping")
            heard[key] = "skipped"
            continue
        if closer is None:
            print("   no WASAPI input on this PC; skipping")
            heard[key] = "skipped"
            continue
        for s in range(SECONDS, 0, -1):
            print(f"   listening... {s:2d}", end="\r")
            time.sleep(1)
        closer()
        print(" " * 30, end="\r")
        heard[key] = "y" if input("   Static during that? [y/n]: ").strip().lower().startswith("y") else "n"

    def h(k):
        return heard.get(k, "skipped") == "y"

    print("\n" + "=" * 70)
    for key, title, _ in TESTS:
        print(f"  {heard.get(key, '-'):8s} {title}")
    print("=" * 70)
    print("WHAT THIS MEANS")
    if h("quiet"):
        print("- Static even with nothing running: it is the headphones, the jack or the PC's sound hardware, not Q.")
    elif h("out") and not h("in16"):
        print("- The idle SPEAKER stream makes it. Fix: Q opens the speaker stream only while it speaks.")
    elif h("in16") or h("innative") or h("wasapi"):
        if h("in16") and not h("innative"):
            print("- The mic stream at 16 kHz makes it, the native rate does not: Windows' resampling. "
                  "Fix: open the mic at its native rate and resample myself.")
        elif h("in16") and not h("wasapi") and heard.get("wasapi") != "skipped":
            print("- The mic stream makes it on the default audio path, WASAPI is clean. Fix: switch the mic to WASAPI.")
        else:
            print("- Merely OPENING the mic makes it, on every path. That is the sound chip or the mic jack "
                  "(for example the chip's 'microphone playback' or 'Listen to this device' feeding the headphones, "
                  "or a headset jack that switches mode). Check Windows Sound > Recording > your mic > Properties > "
                  "Listen (unticked) and Levels, and the sound chip's own mixer (Realtek: Microphone playback muted). "
                  "If it persists, a USB headset or a small USB sound card avoids the shared analog chip.")
    elif h("cpu") and not (h("in16") or h("out")):
        print("- CPU load alone makes it: electrical noise from the PC leaking into the analog headphone jack "
              "(common with onboard audio). Q cannot fix that in software; a USB DAC or a ground-loop isolator does.")
    elif h("both") and not (h("in16") or h("out") or h("cpu")):
        print("- Only the two streams together make it. Tell me, and I will open them one at a time.")
    else:
        print("- No single suspect here made static. Next suspect: the aurora (GPU load); run perf_check.py and "
              "note the scenarios where you hear it.")
    print("\nSend me this table and I will make the fix.")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
