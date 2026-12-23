"""brave_check.py - does Q see the elements of a web page in Brave that I opened by hand? (read-only, free: no clicks, no API)

Chromium switches its page accessibility on by itself when a UI Automation client (like Q) asks, and switches it off again
after about 30 s without such calls. So the first scan of a freshly opened page may be empty and a later one full. This script
scans the focused window several times with a short pause and shows what appears, so I know whether Q needs a "wake up and
scan again" step, or Brave needs a launch flag.

  1. Open Brave BY HAND on a page with a search box (YouTube is the test case) and click into the page.
  2. python brave_check.py            (you get 5 s to focus the Brave window)
     python brave_check.py --idle     (also scans once more after 40 s without any scan, like Q does between requests)
"""

import sys
import time
from collections import Counter

from eyes import Eyes, EyesError


def scan(eyes: Eyes, label: str) -> None:
    t = time.perf_counter()
    try:
        els = eyes.look()
    except EyesError as exc:
        print(f"{label}: {exc}")
        return
    took = time.perf_counter() - t
    types = Counter(e["type"] for e in els)
    print(f"{label}: {len(els)} elements in {took:.2f}s | window: {eyes.title!r}")
    print("   types:", dict(types))
    edits = [e for e in els if e["type"] == "Edit"]
    print("   text boxes:", [f"{e['id']}:{e['name'] or '(no name)'}" for e in edits][:6] or "none")
    searchy = [e for e in els if "search" in e["name"].lower()]
    print("   'search' elements:", [f"{e['id']}:{e['type']}:{e['name']}" for e in searchy][:6] or "none")


def main() -> None:
    print("Focus the Brave window (open by hand, on YouTube). Scanning in 5 s...")
    time.sleep(5)
    eyes = Eyes()
    for i in range(1, 5):
        scan(eyes, f"scan {i}")
        time.sleep(2)
    if "--idle" in sys.argv:
        print("\nWaiting 40 s with no scans (keep Brave focused)...")
        time.sleep(40)
        scan(eyes, "scan after idle")
    print("\nSend me this output. Pattern to look for: scan 1 empty and later scans full = a retry step is enough; "
          "all empty = Brave needs a launch flag or its accessibility setting.")


if __name__ == "__main__":
    main()
