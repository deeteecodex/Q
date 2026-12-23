"""theme.py - the look of Q, in one place.

The look comes from two files that Codex wrote from the Raycast design system (its DESIGN.md):
  theme.qss          a Qt Style Sheet for the normal widgets (the link toast, the text window).
                     Applied once in main.py with apply(app).
  theme_tokens.json  plain values (colors, radii, font) for the widgets I paint by hand with QPainter
                     (the aurora border and the status island), because QSS cannot style those.

If a file is missing or broken, Q falls back to the look it had before the theme, so nothing can break.
To tweak the look: edit theme_tokens.json (painted parts) or theme.qss (widgets), then restart Q.

Run  python theme.py  to see what was loaded.
"""

import json
from pathlib import Path

ROOT = Path(__file__).parent
TOKENS_FILE = ROOT / "theme_tokens.json"
QSS_FILE = ROOT / "theme.qss"

# Q's look before the theme. Anything the tokens file does not provide comes from here.
_DEFAULTS = {
    "font_family": "Segoe UI",
    "font_fallbacks": ["Segoe UI"],
    "colors": {
        "bg": "#0e0e10", "surface": "#0e0e10", "surface_alpha": 235,
        "border": "#ffffff", "border_alpha": 45,
        "text": "#f0f0f0", "text_muted": "#9c9c9d",
        "accent": "#ff3c3c", "accent_soft": "#ff7878", "warning": "#ffbe46", "success": "#59d499",
    },
    "state_colors": {"listening": "#ff3c3c", "thinking": "#ebebeb", "speaking": "#ff7878", "notice": "#ffbe46"},
    "aurora": {"colors": ["#0e0e10", "#ebebeb", "#ff1919"]},       # black, white, red (in that order)
}


def _load_tokens() -> dict:
    tokens = json.loads(json.dumps(_DEFAULTS))          # a fresh deep copy of the defaults
    try:
        loaded = json.loads(TOKENS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"[theme] using the default look ({TOKENS_FILE.name}: {exc})")
        return tokens
    for key, value in loaded.items():
        if isinstance(value, dict) and isinstance(tokens.get(key), dict):
            tokens[key].update(value)
        else:
            tokens[key] = value
    return tokens


TOKENS = _load_tokens()


def _rgb(value: str) -> tuple[int, int, int]:
    try:
        v = value.lstrip("#")
        return int(v[0:2], 16), int(v[2:4], 16), int(v[4:6], 16)
    except (ValueError, AttributeError):
        print(f"[theme] bad color {value!r} in {TOKENS_FILE.name}: using magenta so I notice it")
        return 255, 0, 255


def color(role: str) -> tuple[int, int, int]:
    """A color from the 'colors' section, as (r, g, b): bg, surface, border, text, text_muted, accent, ..."""
    return _rgb(TOKENS["colors"][role])


def state_color(state: str) -> tuple[int, int, int]:
    """The island's bar color for listening / thinking / speaking / notice."""
    return _rgb(TOKENS["state_colors"][state])


def surface_rgba() -> tuple[int, int, int, int]:
    r, g, b = color("surface")
    return r, g, b, int(TOKENS["colors"]["surface_alpha"])


def border_rgba() -> tuple[int, int, int, int]:
    r, g, b = color("border")
    return r, g, b, int(TOKENS["colors"]["border_alpha"])


def aurora_colors() -> tuple[tuple, tuple, tuple]:
    """(black, white, red) for the glowing border; it blends red through black to white and back."""
    wanted = list(TOKENS["aurora"]["colors"]) + _DEFAULTS["aurora"]["colors"]   # pad with defaults if short
    return _rgb(wanted[0]), _rgb(wanted[1]), _rgb(wanted[2])


def bubble_colors() -> list[tuple[int, int, int]]:
    return [color("accent"), color("accent_soft"), color("text")]


_font_cache: str | None = None


def font_family() -> str:
    """The first font from the tokens that is really installed (Segoe UI Variable is missing on older Windows).
    Only call this once the QApplication exists, for example from a paintEvent."""
    global _font_cache
    if _font_cache is None:
        from PySide6.QtGui import QFontDatabase
        installed = set(QFontDatabase.families())
        for name in [TOKENS["font_family"], *TOKENS["font_fallbacks"], "Segoe UI"]:
            if name in installed:
                _font_cache = name
                break
        else:
            _font_cache = "Segoe UI"
    return _font_cache


def apply(app) -> bool:
    """Apply theme.qss to the whole app. The rules only match the object names I give my widgets
    (#LinkToast, #ToggleWidget, ...), so the hand-painted overlay and island are not touched."""
    try:
        qss = QSS_FILE.read_text(encoding="utf-8")
    except OSError:
        print(f"[theme] {QSS_FILE.name} not found: keeping the plain look")
        return False
    app.setStyleSheet(qss)
    print(f"[theme] {QSS_FILE.name} applied ({len(qss.splitlines())} lines)")
    return True


if __name__ == "__main__":
    import sys

    from PySide6.QtGui import QGuiApplication

    app = QGuiApplication(sys.argv)
    print("tokens file:", TOKENS_FILE.name, "| found:", TOKENS_FILE.exists())
    print("qss file:   ", QSS_FILE.name, "| found:", QSS_FILE.exists())
    print("font:", font_family())
    print("surface rgba:", surface_rgba(), "| border rgba:", border_rgba(), "| text:", color("text"))
    for state in TOKENS["state_colors"]:
        print(f"  island bars, {state}:", state_color(state))
    print("aurora (black, white, red):", aurora_colors())
    print("bubbles:", bubble_colors())
