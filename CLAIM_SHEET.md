# Q — Claim Sheet

> **Every number, feature, and claim below is directly verified against this codebase and local run logs.** No vaporware, no inflated benchmarks.

**One-liner:**  
*Q is a local-first, zero-screen-streaming desktop voice & computer-use assistant for Windows 11 — bring your own model (Ollama, LM Studio, OpenAI, or any OpenAI-compatible API), with hardware-accelerated UI, local NVIDIA Parakeet STT, neural TTS, safe self-modification, Q-Notes, Q-Snip, and code-enforced safety gates.*

---

## Most Eye-Catching Highlights

- **Zero background screen streaming** — Unlike cloud computer-use agents that continuously stream your desktop video to remote servers, Q inspects the live Windows UI Automation (UIA) tree locally (element types, names, bounds only). Screenshots are captured **in memory only** when you explicitly ask (`look_screen`, Circle to Search) — and Q-Snip saves screenshots strictly locally into Windows' native Screenshots folder.
- **True Cloud + Local Coexistence** — Switch live between **OpenAI**, **Ollama** (`localhost:11434`), **LM Studio** (`127.0.0.1:1234`), or any OpenAI-compatible endpoint inside **Dock → Config → LLM Engine** with **zero restart**. Mix & match per role (e.g. cloud brain + free local memory curator/dictation cleanup/vision).
- **No Lock-In on Voice Either** — Expressive **ElevenLabs** streaming TTS works alongside **both** cloud and local LLMs, with automatic fallback to **100% free local Kokoro** TTS (loads in **~1.8–3.9s** in logs) when offline, without a key, or at your monthly credit cap. Live-verified **PortAudio headphone unplug/replug hot-swap** onto laptop mic/speakers.
- **Safe Self-Modification (Phase 4 — `self_mod.py`, `tools/draft_tool.py`)** — Q can draft standalone custom tools or review-only `.patch` files under `data/drafts/`, run `ast.parse` + strict secret/import audit (blocking `.env`, `os.environ`, `getenv`, `dotenv`, `env_vault`, `subprocess`, `ctypes`, `winreg`, `eval`/`exec`, and built-in collisions), test inside an **isolated child subprocess with scrubbed OS-only env (zero API keys, 8s timeout)**, obtain explicit spoken **`ConfirmGate`** approval, and atomically install + **hot-reload via `importlib`** into gitignored `tools/custom/` with automatic `.bak` rollback.
- **Q-Notes (`notes_window.py`)** — Floating smoked liquid-glass desktop notes replacing clunky translucent apps: **background glass alpha is completely independent of text opacity** (text stays 100% crisp at any transparency), **true `Win+D` desktop persistence** (attaches `GWLP_HWNDPARENT` to `Progman`/`SHELLDLL_DefView`), one-click **Pin** (`HWND_TOPMOST`), **vertical `NOTES` edge-dock tab** with fixed-canvas zero-shake subpixel morph and a **vertical liquid-mitosis Pin droplet** (`split_pill.py` physics, clipped cleanly outside parent tab), **magnetic desktop corners**, minimal iOS-style open/fade-out close, smooth animated sidebar & inline Accessibility bar, checklists, and `5 s` soft-undo delete.
- **Q-Snip + Left-Side `BasketPill` (`qsnip.py`)** — Works even while Q is paused or in Welcome mode. Trigger via **`Ctrl+Alt+S`**, the merged viewfinder Q-Snip slot on the left of `StatusIsland` in Normal mode, or the hover-revealed left liquid-mitosis split pill in Welcome mode (double-click / right-click opens Windows' Screenshots folder): quick tap captures hovered window, `0.2 s` hold captures full monitor, hold+drag draws a crisp DPI-exact rectangle. Every capture auto-copies to clipboard (`Ctrl+V`), saves lossless PNG to Windows' native Screenshots folder, and flies with a curved wiggle animation into the left-docked smoked-glass **`BasketPill`** strip (up to **10** snips stacking leftward, arrival recoil + emerald checkmark + toast, damped sweep-down high-opacity hover preview, native drag-and-drop with image + `file://` URL). **Circle to Search** is cleanly reverted to pure crop-to-Q (no Save button).
- **Read-Only Local File & Crash-Log Reader (`tools/read_file.py`)** — Reads local logs/files directly (`tail`, `head`, `range`, `traceback`, substring `query`, `path="latest_log"`) with bounded seeks for multi-GB logs, pause gating, binary refusal, `.env`/OAuth/SSH key blocking, and inline secret redaction (`sk-...`, `Bearer ...`, `*_API_KEY=...`).
- **Upgraded Local Game Solvers (`play_game`)** — Plays live **2048**, **Wordle**, **Minesweeper**, **Sudoku & Killer Sudoku**, **Chrome Dino Runner**, and **Snake** in browsers or desktop apps with **no Hands mode and no approval needed**, all wrapped in one compact enum tool schema:
  - **`2048` (`play_2048.py`):** Adaptive **depth 3–5 expectimax** + persistent `_EVAL_CACHE` + 4-corner snake gradient, monotonicity, smoothness, mergeability, and corner-lock heuristic (`0.004` prob cutoff so `4`-spawns stay intact).
  - **`Wordle` (`play_wordle.py`):** Pure-Python **Shannon information-entropy** solver (`2,305` offline words, **100/100** sim wins, **3.59** avg guesses) + edge-pair `6×5` detector (Light/Dark/Colorblind).
  - **`Minesweeper` (`play_minesweeper.py`):** Constraint propagation + subset subtraction + connected-component CSP + **exact global mine-count CSP** (`math.comb` DP across frontier components + interior cells) + **single-click chording** (middle-click classic/dark, left-click Google, with automatic fallback).
  - **`Sudoku & Killer Sudoku` (`play_sudoku.py`):** Bitmask MRV backtracking (**0.19 ms** Classic, **1.08 ms** AI Escargot, **44.96 ms** hard 17-clue) + **Killer Sudoku** nested-JSON-safe cage parser, strict **`total == 405`** & 81-cell partition validator, and bitmask MRV cage solver (**20.6 ms** full 81-cell solve in verification).
  - **`Chrome Dino` (`play_dino.py`):** Live **TTI velocity-tracking** player (`0.5–1.3 ms/frame`, non-blocking jump/duck/fast-drop, 100% keyboard-only, day↔night inversion immune, auto-start/restart). Live `brave://dino` run: **`32.8s`, `24 jumps`, `6 ducks`, `score 415`, `peak vx = 891 px/s`**.
  - **`Snake` (`play_snake.py`):** **Near-Hamiltonian cycle** (exact on even boards, optimal `254/255` closed cycle on odd×odd `15×17` Google Snake) with safe cyclic shortcutting + odd×odd corner detour recovery + BFS/tail-safety fallback. Sim check: **`230` apples in `12,692` steps, zero deaths** on `15×17`.
  - **3-layer anti-fake guard** on every game (rejects image viewers/editors/wallpaper/static image tabs, runs a live single-cell/board/animation response probe, stops on Pause / focus loss / mouse movement).
- **Double-Reply Hold/Merge + Smart Refusal Routing (`brain.py`)** — `vad.speech_started` holds outgoing sentences/history/sources while you keep talking so TTS never talks over you or freezes VAD mid-utterance, cancels/merges into one turn (preserving attached circled crops), and flushes cleanly on cough/blip aborts. `"Refused:"` tool/guard outputs stay on `gpt-6-luna` instead of escalating to `gpt-6.1-terra`.
- **Measured Local Speech Speed (Parakeet v2)** — Local `nvidia/parakeet-tdt-0.6b-v2` (ONNX `int8`, `616 MB`, via `onnx-asr` on CPU) loads in **~1.8–2.4s**, uses **~11 MiB VRAM** (down from **`+2,359 MiB`** on `fp16`), and transcribes **0.8–4.0s commands in 0.14–0.31s** — zero GPU contention. *(Leftover unused Whisper helpers removed.)*
- **Turn-Scoped Seamless Ghost Cursor** — Click-through, transparent overlay dart that **never steals focus or hijacks your real mouse**. Emerges from the Dynamic Island once, stays parked at 30 Hz between LLM rounds, **auto-chains** across multi-step hops with no blink, and glides at 120 Hz across game boards using a locked window rect to prevent Windows DWM jitter.
- **Code-Enforced Safety (Not Prompt-Only)** — Risky desktop actions go through a Python-level **ConfirmGate** (spoken yes/no or tick/cross blobs), dangerous keys are excluded from `press_key`, destructive keywords force confirmation back ON even in Hands mode, unnamed password fields (`CurrentIsPassword`) are hard-blocked, and `MemoryStore` blocks secret-like strings before writing to disk.
- **Lazy-Loaded Playwright Deep Scraper (`scrape_page`)** — Auto-scrolls lazy sections, safely expands collapsed `<details>` / `[aria-expanded="false"]` / FAQ toggles, formats HTML tables as Markdown, and closes Chromium immediately (**0 MB RAM at startup/idle**).
- **Screenshot-Invisible Floating Overlays (`capture_guard.py`)** — Uses Win32 `WDA_EXCLUDEFROMCAPTURE` (`0x11`) so the Dynamic Island, mitosis pills, Q-Snip basket, aurora, toast, pull-lip, and ghost cursor disappear cleanly from screenshots/OBS/Discord/Zoom — while staying crisp to human eyes (toggleable in Config; Dock and Q-Notes remain capturable).
- **~6 MB RAM / 0 MB VRAM Standby Watchdog** — `q_launcher.pyw` keeps Q completely unloaded (`Ctrl+Alt+Q` frees 100% of VRAM/model RAM for gaming) and relaunches it instantly on `Ctrl+Alt+Space`.

---

## Verified Stats Snapshot

| Metric | Value | Source |
| --- | --- | --- |
| Tracked Python files | **99** (`.py` / `.pyw`, excl. `.venv`/cache/`tools/custom`) | Working tree count |
| Tracked Python lines | **38,086** | Working tree count |
| Registered tools | **25** (**24** active OpenAI schemas + `LOCAL_ONLY` `local_search`) | `tools/__init__.py` |
| Tool schema overhead | **13,133 chars (~3,283 tok)** (incl. compact `read_file` ~172 tok & `draft_tool` ~169 tok) | Live measurement |
| Local Parakeet STT latency | **0.14–0.31s** for 0.8–4.0s clips (`int8` CPU, **+11 MiB VRAM**, `616 MB` model) | Live A/B benchmark |
| Local Kokoro TTS startup | **~1.8–3.9s** | `logs/` |
| `play_2048` live browser speed | **361 moves in 62.96s** (~5.7 moves/sec w/ ghost cursor) | `logs/q_20261224_033224.log` |
| `play_wordle` sim accuracy | **100/100 wins**, **3.59** avg guesses (`max=5`) | Local benchmark |
| `play_minesweeper` sim wins | **27/30** Beginner (`9×9/10`), **14/20** Intermediate (`16×16/40`) | Local benchmark |
| `play_sudoku` solve speed | **0.19 ms** Classic, **1.08 ms** AI Escargot, **44.96 ms** 17-clue, **20.6 ms** Killer (`sum=405`) | Local benchmark |
| `play_dino` live browser run | **32.8s, 24 jumps, 6 ducks, score 415 (`peak vx=891 px/s`)** | Live `brave://dino` run |
| `play_snake` sim (near-Hamiltonian) | **230 apples, 12,692 steps, 0 deaths** on `15×17` Google Snake | Offline simulation |
| Watchdog launcher footprint | **~6 MB RAM, 0 MB VRAM, 0% CPU** | `q_launcher.pyw` |
| Ghost cursor flight / idle rate | **120 Hz** active (`8 ms`) / **30 Hz** parked (`33 ms`) | `ghost_cursor.py` |
| Hands mode agent loop cap | **20 rounds** (`12` in standard mode) | `brain.py` |
| Public repo secrets/personal data | **0** (`.env`, `data/`, `logs/`, `models/`, `tools/custom/`, `*.lnk` gitignored) | `.gitignore` & `git log` audit |

---

## Full Capability Matrix

### Desktop Control ("Eyes & Hands")
- `read_window` — UIA tree scan with automatic Chromium SPA hydration wait
- `click_element` — Live re-verified invoke/click (refuses moved/disabled/changed elements)
- `context_action` — Right-click + live popup menu selection in one call
- `type_text` — Clipboard-preserving paste + smart search-box detection
- `press_key` — Strictly allow-listed safe navigation/game keys
- `swipe` / `scroll_window` — Smooth drag gestures & mouse-wheel scrolling
- `open_app` / `open_url` — Dynamic Start Menu discovery (`Get-StartApps`) & safe `http`/`https` launch
- `list_windows` / `focus_window` — Zero-screenshot Win32 window listing & switching
- `new_tab_search` — Single-call browser search (defaults to Google)
- `look_screen` — On-demand in-memory screenshot vision query
- `read_file` — Read-only local file/crash-log reader (`tail`/`head`/`range`/`traceback`, `.env` blocked, secret redaction)
- `draft_tool` — Phase 4 safe self-modification (`ast.parse` + audit + scrubbed subprocess tests + spoken confirm + `importlib` hot-reload)
- `scrape_page` — Lazy-loaded headless Playwright scraper (0 MB idle RAM)
- `play_game` — Unified local solver for **2048**, **Wordle**, **Minesweeper**, **Sudoku & Killer Sudoku**, **Chrome Dino**, and **Snake**

### Ambient Windows 11 UI
- GPU-accelerated **Direct3D 11 top-edge aurora skylight** (CPU fallback)
- **Screenshot-invisible floating overlays** (`capture_guard.py` / `WDA_EXCLUDEFROMCAPTURE`)
- **Dynamic Island** with Q-Snip, Dictation, Circle-to-Search, Pause/Resume controls, live tool chips, and hover cost/model readout
- **Q-Snip + Left-Side `BasketPill`** (`Ctrl+Alt+S` — window/fullscreen/drag capture, 10-snip smoked-glass clipboard basket, `0.5 s` hover zoom, drag-and-drop, auto-save)
- Mitosis **Split Pill** timers (`/timer 5m [label]`) on the right edge
- **Q-Notes** (`notes_window.py` — smoked liquid-glass floating notes, `Win+D` desktop owner, vertical `NOTES` edge-dock tab + vertical mitosis Pin droplet, magnet corners)
- Bottom-right **LinkToast** synced to pre-recorded `"here"` clip
- Pull-down **Dock v2** (`3+3` grid: `Spotify`, `Gmail`, `GCal`, `CTA`, `Notes`, `Keys` + `Chat`, `Debug`/PowerShell, `Config`)
- **Circle to Search** (pure crop-to-Q, zero Save button)
- **Hold-to-talk Dictation** (local Parakeet STT + optional LLM cleanup)

### Voice, Memory & Integrations
- **Web search everywhere:** Hosted OpenAI `web_search` on cloud, auto-swapped to zero-dependency **SearXNG** or **DuckDuckGo Lite** (`local_search`) on local backends
- **Persistent plain-text memory:** `data/memory/` (`facts.json`, `summary.md`, `history.json`) with secret-string blocking
- **Zero-credit cached voice clips:** `make_clips.py` and `make_greetings.py`
- **Bring-your-own Google Workspace:** Gmail, Calendar, Tasks (gitignored `data/google_credentials.json`)
- **MIT Licensed**

---

## Ready-to-Use Pitch Lines

**Short (X / GitHub tagline):**  
> Local-first desktop voice & computer-use assistant for Windows 11. Zero screen streaming, BYO model (Ollama, LM Studio, or OpenAI), local NVIDIA Parakeet STT (~0.14–0.31s), free Kokoro TTS fallback, safe hot-reloading self-modification, Q-Notes, Q-Snip basket, code-enforced safety gates, and 6 upgraded zero-LLM local game solvers.

**Resume / Portfolio bullet:**  
> Engineered **Q**, a 38k+ LOC Windows 11 voice & computer-use assistant (PySide6, D3D11, `onnx-asr`/Parakeet v2, UIA, Playwright) featuring hot-swappable OpenAI/Ollama/LM Studio backends, a sandboxed Phase 4 self-modification pipeline (`ast.parse` + scrubbed subprocess tests + `ConfirmGate` + `importlib` hot-reload), floating `Win+D`-persistent Q-Notes, Q-Snip with a 10-snip drag-and-drop basket pill, complexity-score model routing, double-reply `vad.speech_started` hold/merge, screenshot-invisible overlays (`WDA_EXCLUDEFROMCAPTURE`), a read-only secret-redacting log reader, and 6 upgraded local game solvers (incl. Killer Sudoku, near-Hamiltonian Snake, global-CSP Minesweeper, and depth 3–5 2048).

---

## Honest Scope Notes (Avoid Overclaiming)
- **Windows 11 primary** (uses UIA, Win32, D3D11, `Get-StartApps`, GSMTC).
- **All 6 roadmap game solvers are built and upgraded** (`2048`, `Wordle`, `Minesweeper`, `Classic & Killer 9×9 Sudoku`, `Chrome Dino Runner`, `Snake`).
- **Killer Sudoku cage parsing** relies on one-shot high-detail vision validated strictly to `total == 405` and full 81-cell partition (refuses cleanly if validation fails instead of typing wrong digits).
- **Local tool-calling quality depends on model size:** 7B–14B+ tool-calling models handle multi-step Hands mode best; 3B–4B models shine for chat, dictation cleanup, and memory curation.
- **On OpenAI mode**, explicit on-demand `look_screen` / Circle to Search / Killer Sudoku / unseen-tile calibration sends an in-memory JPEG to OpenAI (point `LLM_PROVIDER` or `VISION_PROVIDER` to local Ollama to keep images 100% local).
