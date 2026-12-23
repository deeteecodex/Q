"""eyes_check.py - read-only check of what pywinauto can see in a window.

I run this by hand. It does NOT touch Q, the brain, the hands or any API (free).
It never clicks anything. It reads the focused window's UI elements, prints them,
and tells me how long the scan took and how big the JSON is (what I would send to the LLM).

Run:   python eyes_check.py            (5 s countdown: focus the window I want to scan)
       python eyes_check.py --depth 12 (limit how deep the scan goes; Brave can be huge)
       python eyes_check.py --wait 8   (longer countdown)

Install first:  uv pip install --no-cache pywinauto
Output: eyes_out/<window title>.json (every kept element)
"""
import argparse
import ctypes
import json
import re
import sys
import time
import warnings
from pathlib import Path

warnings.simplefilter("ignore")

# DPI awareness FIRST, so every rectangle is in real screen pixels (125% / 150% scaling).
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

from pywinauto import Desktop  # noqa: E402  (must come after the DPI call)

# The element types worth sending to an LLM. "Document" is how Brave shows the page itself.
INTERACTIVE = {
    "Button", "Edit", "MenuItem", "TabItem", "Hyperlink", "CheckBox", "RadioButton",
    "ComboBox", "ListItem", "TreeItem", "SplitButton", "Slider", "Spinner",
}
NAME_OPTIONAL = {"Edit", "ComboBox"}  # a text box is useful even with no label
OUT_DIR = Path(__file__).parent / "eyes_out"

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32
# 64-bit handles: declare the types, or ctypes cuts them to 32 bits (the same bug as perf_check.py)
user32.GetDC.restype = ctypes.c_void_p
user32.GetDC.argtypes = [ctypes.c_void_p]
user32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
user32.GetForegroundWindow.restype = ctypes.c_void_p
gdi32.CreatePen.restype = ctypes.c_void_p
gdi32.CreatePen.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint]
gdi32.GetStockObject.restype = ctypes.c_void_p
gdi32.GetStockObject.argtypes = [ctypes.c_int]
gdi32.SelectObject.restype = ctypes.c_void_p
gdi32.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
gdi32.Rectangle.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]


def window_title(hwnd) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetWindowTextW(ctypes.c_void_p(hwnd), buf, 256)
    return buf.value


def scan(hwnd, depth):
    """Returns (kept_elements, total_seen, seconds, counts_by_type)."""
    win = Desktop(backend="uia").window(handle=hwnd).wrapper_object()
    info = win.element_info
    t0 = time.perf_counter()
    try:
        elements = info.descendants(depth=depth) if depth else info.descendants()
    except TypeError:  # this pywinauto version has no depth argument
        elements = info.descendants()
    kept, counts = [], {}
    for el in elements:
        try:
            ctype = el.control_type
            counts[ctype] = counts.get(ctype, 0) + 1
            if ctype not in INTERACTIVE or not el.visible:
                continue
            name = (el.name or "").strip()
            if not name and ctype not in NAME_OPTIONAL:
                continue
            r = el.rectangle
            if r.right - r.left <= 0 or r.bottom - r.top <= 0:
                continue
            kept.append({
                "id": len(kept) + 1,
                "type": ctype,
                "name": name[:80],
                "rect": [r.left, r.top, r.right, r.bottom],
                "enabled": bool(el.enabled),
            })
        except Exception:
            continue  # elements can vanish mid-scan; skip them
    return kept, len(elements), time.perf_counter() - t0, counts


def outline(rect, seconds=4.0):
    """Draws a red box on the screen at rect (screen pixels). Proves the coordinates are right."""
    l, t, r, b = rect
    hdc = user32.GetDC(None)
    pen = gdi32.CreatePen(0, 3, 0x0000FF)  # BGR: red
    old_pen = gdi32.SelectObject(hdc, pen)
    old_brush = gdi32.SelectObject(hdc, gdi32.GetStockObject(5))  # NULL_BRUSH: outline only
    end = time.time() + seconds
    while time.time() < end:  # redraw, because windows repaint over it
        gdi32.Rectangle(hdc, l, t, r, b)
        time.sleep(0.05)
    gdi32.SelectObject(hdc, old_brush)
    gdi32.SelectObject(hdc, old_pen)
    gdi32.DeleteObject(pen)
    user32.ReleaseDC(None, hdc)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--wait", type=int, default=5, help="countdown seconds")
    ap.add_argument("--depth", type=int, default=0, help="max scan depth (0 = unlimited)")
    ap.add_argument("--show", type=int, default=50, help="how many elements to print")
    args = ap.parse_args()

    print(f"Focus the window I should scan. Starting in {args.wait} s...")
    for s in range(args.wait, 0, -1):
        print(f"  {s}", end="\r", flush=True)
        time.sleep(1)
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        print("No focused window found.")
        sys.exit(1)
    title = window_title(hwnd)
    print(f"\nScanning: '{title}'  (depth limit: {args.depth or 'none'})")

    kept, total, secs, counts = scan(hwnd, args.depth)
    payload = json.dumps(kept, separators=(",", ":"), ensure_ascii=False)

    print(f"\nScan time:      {secs:.2f} s")
    print(f"Elements seen:  {total}   kept (interactive, visible, named): {len(kept)}")
    print(f"JSON size:      {len(payload):,} chars  (about {len(payload) // 4:,} tokens)")
    top = sorted(counts.items(), key=lambda kv: -kv[1])[:8]
    print("Most common types: " + ", ".join(f"{k} {v}" for k, v in top))
    print(f"Page content (Brave check): Document {counts.get('Document', 0)}, "
          f"Text {counts.get('Text', 0)}, Hyperlink {counts.get('Hyperlink', 0)}")

    OUT_DIR.mkdir(exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", title)[:60] or "window"
    out = OUT_DIR / f"{safe}.json"
    out.write_text(json.dumps(kept, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"Saved: {out}")

    print(f"\nFirst {min(args.show, len(kept))} elements:")
    for e in kept[:args.show]:
        l, t, r, b = e["rect"]
        flag = "" if e["enabled"] else "  (disabled)"
        print(f"  {e['id']:>3}  {e['type']:<10} {e['name'][:50]!r:<54} centre=({(l + r) // 2},{(t + b) // 2}){flag}")

    print("\nType an element id to outline it on screen (proves the coordinates). Enter to quit.")
    by_id = {e["id"]: e for e in kept}
    while True:
        try:
            raw = input("id> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not raw:
            break
        if raw.isdigit() and int(raw) in by_id:
            print("  drawing for 4 s...")
            outline(by_id[int(raw)]["rect"])
        else:
            print("  no such id")


if __name__ == "__main__":
    main()
