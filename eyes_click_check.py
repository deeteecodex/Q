"""eyes_click_check.py - proves eyes.py survives a moved window, and refuses when things change.

Uses Notepad's File/Edit/View menu button (harmless: it only opens a menu).
No Q, no API, free.

Run:  python eyes_click_check.py
Steps (it tells me each one):
  TEST 1: scan Notepad, I SNAP/MOVE the window, then it clicks. Should still land.
  TEST 2: scan, I focus ANOTHER window, then it tries to click. Should refuse.
"""
import time

from eyes import Eyes, EyesError
from eyes_check import outline  # draws a red box at a screen rect

HARMLESS = ("View", "Edit", "File", "Format")


def countdown(msg, seconds):
    print(f"\n{msg}")
    for s in range(seconds, 0, -1):
        print(f"  {s}", end="\r", flush=True)
        time.sleep(1)
    print("  go ")


def pick(eyes, els):
    for want in HARMLESS:
        for e in els:
            if e["name"] == want and e["type"] in ("MenuItem", "Button"):
                return e["id"], want
    return None, None


def main():
    eyes = Eyes()

    # TEST 1: moved window
    countdown("TEST 1: open Notepad and FOCUS it (click on it).", 6)
    els = eyes.look()
    eid, name = pick(eyes, els)
    print(f"Scanned {len(els)} elements. Target: id {eid} '{name}'")
    if eid is None:
        print("No File/Edit/View element found. Is Notepad the focused window?")
        return
    old = eyes._items[eid][0].rectangle
    countdown("Now MOVE or SNAP the Notepad window (Win+Left, drag, anything), then click on it.", 7)
    try:
        el, rect = eyes.resolve(eid)
    except EyesError as e:
        print("resolve refused:", e)
        return
    print(f"Old rect at scan time: ({old.left},{old.top},{old.right},{old.bottom})")
    print(f"LIVE rect now:         {rect}")
    print("Drawing a red box on the LIVE position for 2 s (it should sit on the menu button)...")
    outline(rect, 2.0)
    print("Result:", eyes.click(eid))
    print("-> Did the menu open? If yes, TEST 1 PASSED.")

    # TEST 2: focus changed
    countdown("TEST 2: close the menu (Esc), FOCUS Notepad again.", 6)
    els = eyes.look()
    eid, name = pick(eyes, els)
    countdown("Now click on a DIFFERENT window (Brave, the terminal, anything).", 6)
    print("Result:", eyes.click(eid))
    print("-> It should say 'Refused: The focused window changed...'. If yes, TEST 2 PASSED.")


if __name__ == "__main__":
    main()
