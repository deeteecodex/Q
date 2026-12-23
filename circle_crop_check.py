"""circle_crop_check.py - offline check of vision.crop_for_path (no overlay, no mic, free unless --ask).

It fakes three mouse paths on a real screenshot and saves the crops to circle_out/ so I can LOOK at them:
  1_loop.jpg      an oval around the middle of the screen: inside normal, outside dimmed, thin red line
  2_tap.jpg       one point: a 240 px square of context, nothing dimmed
  3_underline.jpg a flat line: nothing enclosed, so nothing dimmed
These test images are the only thing ever saved, and only here. Delete circle_out/ whenever.

Run:  python circle_crop_check.py          (5 s countdown: put something readable in the middle of the screen)
      python circle_crop_check.py --ask    (also sends the loop crop to Luna, a fraction of a cent)
"""
import math
import sys
import time
from pathlib import Path

import vision

OUT = Path(__file__).parent / "circle_out"


def main():
    ask = "--ask" in sys.argv
    print("Put something readable in the middle of the screen. Capturing in 5 s...")
    time.sleep(5)
    screen = vision._screen_image()
    W, H = screen.size
    cx, cy = W // 2, H // 2
    print(f"Screen capture: {W}x{H}")

    loop = [(cx + 320 * math.cos(a / 40 * 2 * math.pi), cy + 160 * math.sin(a / 40 * 2 * math.pi)) for a in range(40)]
    tests = {
        "1_loop": loop,
        "2_tap": [(cx, cy)],
        "3_underline": [(cx - 200 + i * 10, cy + 3 * math.sin(i)) for i in range(41)],
    }
    OUT.mkdir(exist_ok=True)
    loop_jpeg = None
    for name, pts in tests.items():
        jpeg = vision.crop_for_path(pts, screen=screen)
        (OUT / f"{name}.jpg").write_bytes(jpeg)
        print(f"{name}: {len(jpeg) // 1024} KB saved to {OUT / (name + '.jpg')}")
        if name == "1_loop":
            loop_jpeg = jpeg

    # off-screen path must refuse, not crash
    try:
        vision.crop_for_path([(W + 500, H + 500)], screen=screen)
        print("off-screen: UNEXPECTED, no error")
    except ValueError as e:
        print(f"off-screen: refused as expected ({e})")

    if ask:
        t0 = time.perf_counter()
        answer = vision.ask(loop_jpeg, "What is this?", detail="high", instructions=vision.CIRCLE_INSTRUCTIONS)
        print(f"\nLuna ({time.perf_counter() - t0:.2f} s): {answer}")


if __name__ == "__main__":
    main()
