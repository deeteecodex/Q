# Brief for Codex: style Q with the Raycast design system

You are styling a PySide6 (Qt 6) desktop app on Windows. The app is "Q", a voice assistant that lives on my desktop as a few small frameless, always-on-top, translucent windows plus a full-screen glow. I want its look to follow the Raycast design system.

READ ONLY these two files (do not read any other design folder, and do not read project .py files):
  D:\Downloads\Designs\awesome-design-md-main\awesome-design-md-main\design-md\raycast\DESIGN.md
  D:\Downloads\Designs\awesome-design-md-main\awesome-design-md-main\design-md\raycast\README.md

WRITE EXACTLY TWO FILES into the current working directory (the project root), and change nothing else. Do NOT edit any .py file.

## FILE 1: theme.qss

A valid Qt Style Sheet (QSS), dark theme only. QSS is NOT full CSS. Rules:
- No CSS variables, no box-shadow, backdrop-filter, transition, animation, gap, flex, grid, calc(), rem/em units, or !important. Use px units.
- Allowed and useful: color, background-color, qlineargradient()/qradialgradient(), border, border-radius, padding, margin, font-family, font-size, font-weight, min/max-width/height, selection-background-color, and rgba(r, g, b, a) with a as 0-255.
- Pseudo-states: :hover, :pressed, :focus, :checked, :disabled.
- Web fonts are not installed. Use a font stack of fonts that exist on Windows, starting with the design's font if it is a common installed one, then "Segoe UI Variable", "Segoe UI", sans-serif. Today the app uses Segoe UI.

Style these objectNames (I will build the widgets to match; keep these exact names):
- #LinkToast (QFrame): a floating card that shows a web link Q found. Children: #LinkToastTitle (QLabel, the source title), #LinkToastUrl (QLabel, the host, muted), #LinkToastHint (QLabel, small, e.g. "click to open"), #LinkToastClose (QPushButton, a small "x" button).
- #ToggleWidget (QFrame): a small floating pill. Children: #ToggleButton (checkable QPushButton; checked = Q is listening, unchecked = I paused it and took over), #ToggleLabel (QLabel).
- #TextFeedWindow (QWidget, a later window where I type to Q). Children: #TextFeedLog (read-only QPlainTextEdit), #TextFeedInput (QLineEdit), #TextFeedSend (QPushButton).
- Also generic: QToolTip and QScrollBar (vertical and horizontal) so they match.

The top-level windows are frameless and translucent, so the visible background lives on the QFrame / QWidget with the objectName above. Keep hover, pressed, focus, checked and disabled states consistent with Raycast's feel (restrained, dark, one accent, subtle borders).
Start the file with a comment block: which parts of DESIGN.md you used, and the palette.

## FILE 2: theme_tokens.json

Some of my widgets are hand-painted with QPainter and ignore QSS, so they need plain values. Write compact JSON with this shape (6-digit hex colors only, alpha as a separate integer 0-255):

{
  "font_family": "...",
  "font_fallbacks": ["Segoe UI Variable", "Segoe UI"],
  "colors": {"bg": "#rrggbb", "surface": "#rrggbb", "surface_alpha": 235, "border": "#rrggbb", "border_alpha": 45,
             "text": "#rrggbb", "text_muted": "#rrggbb", "accent": "#rrggbb", "accent_soft": "#rrggbb",
             "warning": "#rrggbb", "success": "#rrggbb"},
  "radius": {"pill": 999, "card": 12, "button": 8},
  "state_colors": {"listening": "#rrggbb", "thinking": "#rrggbb", "speaking": "#rrggbb", "notice": "#rrggbb"},
  "aurora": {"colors": ["#rrggbb", "#rrggbb", "#rrggbb"]},
  "notes": "where you deviated from the design and why, one or two sentences"
}

For reference, the CURRENT hand-painted look is: a near-black pill (14,14,16, alpha 235) with a white border at alpha 45, equalizer bars that are red (255,60,60) while listening, light grey (235,235,235) while thinking, soft red (255,120,120) while speaking and amber (255,190,70) for notices, label text Segoe UI DemiBold in near-white (240,240,240), and a full-screen glow border that is a black / white / red gradient. Map the Raycast palette onto those roles. Raycast's signature accent is red, so keep the red as the accent where it fits.

## VALIDATE

After writing both files, validate the QSS with the project's own Python, using a temporary script you delete afterwards: `.venv\Scripts\python.exe`.
Run it with the environment variable QT_QPA_PLATFORM=offscreen: create a QApplication, create one widget per objectName above (QFrame/QLabel/QPushButton/QPlainTextEdit/QLineEdit/QWidget), call setStyleSheet with the contents of theme.qss on the QApplication, show nothing, and capture stderr. Qt prints "Could not parse stylesheet" or "Unknown property" for problems. Fix anything it reports. Also check that theme_tokens.json loads with json.load.
Leave no extra files behind (this brief file stays).

## REPLY FORMAT

Reply in at most 25 short lines: the palette you chose (hex values), which DESIGN.md sections you used, any deviations, and the validation result (what you ran and whether stderr was clean). Do not paste the file contents.
