"""vision.py - Q's screenshot + one vision call.

Everything stays in memory: a capture is never written to disk, never kept, and only happens when a tool asks
for it (never in the background). Used by tools/look_screen.py and by circle to search.
Needs: uv pip install --no-cache mss pillow
Self-test: python vision.py   (captures the screen once, asks what is on it, prints the answer; costs a fraction of a cent)
"""
import ctypes
import datetime
import io
import time
import uuid
from pathlib import Path

import mss
from dotenv import load_dotenv
from PIL import Image

from llm_backend import get_backend

load_dotenv()

MODEL = "gpt-6-luna"
EFFORT = "low"
MAX_WIDTH = 1280          # full-screen captures are scaled down to this width (measured: 192 tokens at detail "low")
JPEG_QUALITY = 80
MAX_OUTPUT_TOKENS = 400
CROP_PAD = 24             # circle to search: padding around a plain tap, in screenshot pixels
CROP_MIN = 240            # ...and the smallest crop for a tap (so a tap still gets context).
DRAG_CROP_PAD = 6         # tight padding around a dragged loop (lets you isolate a single line)
DRAG_CROP_MIN = 16        # minimum box dimension for a dragged/resized loop in screenshot pixels

INSTRUCTIONS = (
    "You are the eyes of my voice assistant. I will show you a screenshot of my screen and a question. "
    "Answer in one to three short plain sentences that will be spoken aloud: no markdown, no lists, no links, "
    "no emoji. Say only what is really visible; if something is too small or unclear to read, say so instead of "
    "guessing. Never read out passwords, card numbers or other secrets you can see."
)

CIRCLE_INSTRUCTIONS = (
    "You are the eyes of my voice assistant. I circled something on my screen with the mouse and I will show you a crop "
    "of that area. What I circled is at the centre of the crop; the rest of the crop is surrounding context. Answer my "
    "question about what I circled, in one to three short plain sentences that will be spoken aloud: no markdown, no "
    "lists, no links, no emoji. If I give no question, say what it is. Say only what is really visible; if it is too "
    "small or unclear, say so instead of guessing. Never read out passwords, card numbers or other secrets you can see."
)

_MSS = getattr(mss, "MSS", None) or mss.mss     # newer mss renamed the class (the old name warns)
_backend = None


def _screen_image() -> Image.Image:
    """The whole primary monitor as a PIL image, in real screen pixels."""
    with _MSS() as sct:
        shot = sct.grab(sct.monitors[1])
    return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")


def _to_jpeg(img: Image.Image, max_width: int) -> bytes:
    if img.width > max_width:
        img = img.resize((max_width, round(img.height * max_width / img.width)), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=JPEG_QUALITY)
    return buf.getvalue()


def grab_jpeg(region=None, max_width: int = MAX_WIDTH) -> bytes:
    """Screenshot of the primary monitor (or region=(left, top, right, bottom) in screen pixels) as JPEG bytes."""
    img = _screen_image()
    if region is not None:
        img = img.crop(tuple(int(v) for v in region))
    return _to_jpeg(img, max_width)


def crop_box(points, size, pad: int = CROP_PAD, min_size: int = CROP_MIN):
    """The rectangle (left, top, right, bottom) in screenshot pixels that circle to search sends:
    the path's bounding box plus `pad`, at least `min_size` square, clamped to the screen (size = (width, height)).
    circle.py uses this too, so the box it animates is exactly the picture Luna gets."""
    if not points:
        raise ValueError("empty path")
    W, H = size
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    l, t, r, b = min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad
    if r - l < min_size:
        c = (l + r) / 2
        l, r = c - min_size / 2, c + min_size / 2
    if b - t < min_size:
        c = (t + b) / 2
        t, b = c - min_size / 2, c + min_size / 2
    l, t, r, b = max(0, int(l)), max(0, int(t)), min(W, int(r)), min(H, int(b))
    if r - l < 2 or b - t < 2:
        raise ValueError("the path is off the screen")
    return l, t, r, b


def crop_for_path(points, pad: int = CROP_PAD, min_size: int = CROP_MIN, max_width: int = MAX_WIDTH,
                  screen: Image.Image = None) -> bytes:
    """Circle to search: a plain rectangular JPEG of the area around a hand-drawn path (no mask, no marks).
    points = [(x, y), ...] in real screen pixels of the primary monitor. `screen` lets a caller pass a capture
    it took earlier (circle.py takes it before the dim layer appears)."""
    img = screen or _screen_image()
    return _to_jpeg(img.crop(crop_box(points, img.size, pad, min_size)), max_width)


def _known_folder(guid_str: str) -> Path | None:
    """Resolve a Windows Known Folder GUID via SHGetKnownFolderPath (follows OneDrive redirects)."""
    try:
        guid = uuid.UUID(guid_str).bytes_le
        buf = ctypes.c_wchar_p()
        hr = ctypes.windll.shell32.SHGetKnownFolderPath(guid, 0, None, ctypes.byref(buf))
        try:
            if hr == 0 and buf.value:
                return Path(buf.value)
        finally:
            if buf:
                ctypes.windll.ole32.CoTaskMemFree(buf)
    except Exception:
        pass
    return None


def windows_screenshots_dir() -> Path:
    """Return Windows' native Screenshots folder (respects OneDrive redirection)."""
    path = _known_folder("{B7BEDE81-DF94-4682-A7D8-57A52620B86F}")
    if path is not None:
        return path
    pics = _known_folder("{33E28130-4E1E-4676-835A-98395C3BC3BB}")
    if pics is not None:
        return pics / "Screenshots"
    return Path.home() / "Pictures" / "Screenshots"


def save_crop_png(img: Image.Image, folder: Path | None = None) -> Path:
    """Save a cropped PIL image as a lossless PNG in Windows' native Screenshots folder."""
    target_dir = Path(folder) if folder is not None else windows_screenshots_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    stem = f"Screenshot {datetime.datetime.now():%Y-%m-%d %H%M%S}"
    out = target_dir / f"{stem}.png"
    idx = 2
    while out.exists():
        out = target_dir / f"{stem} ({idx}).png"
        idx += 1
    img.save(out, "PNG")
    return out


def ask(jpeg: bytes, question: str, detail: str = "low", instructions: str = None) -> str:
    """One vision call. detail "low" = cheap overview, "high" = can read small text. Returns plain text."""
    global _backend
    if _backend is None:
        _backend = get_backend("vision", default_fast_model=MODEL, default_fast_effort=EFFORT)
    return _backend.describe_image(
        jpeg=jpeg,
        question=question,
        instructions=instructions or INSTRUCTIONS,
        detail=detail,
        max_output_tokens=MAX_OUTPUT_TOKENS,
    )


if __name__ == "__main__":
    print("Looking in 3 s...")
    time.sleep(3)
    t0 = time.perf_counter()
    jpeg = grab_jpeg()
    t1 = time.perf_counter()
    answer = ask(jpeg, "What is on my screen?")
    t2 = time.perf_counter()
    print(f"capture {t1 - t0:.2f} s, vision {t2 - t1:.2f} s, {len(jpeg) // 1024} KB")
    print(answer)
