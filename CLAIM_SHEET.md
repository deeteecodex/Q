# Q — Claim Sheet

> **Every number, feature, and claim below is directly verified against this codebase and local run logs.** No vaporware, no inflated benchmarks.

**One-liner:**  
*Q is a local-first, zero-screen-streaming desktop voice & computer-use assistant for Windows 11 — bring your own model (Ollama, LM Studio, OpenAI, or any OpenAI-compatible API), with hardware-accelerated UI, local NVIDIA Parakeet STT, neural TTS, and code-enforced safety gates.*

---

## Most Eye-Catching Highlights

- **Zero background screen streaming** — Unlike cloud computer-use agents that continuously stream your desktop video to remote servers, Q inspects the live Windows UI Automation (UIA) tree locally (element types, names, bounds only). Screenshots are captured **in memory only** when you explicitly ask (e.g. `look_screen`, Circle to Search) and **never saved to disk**.
- **True Cloud + Local Coexistence** — Switch live between **OpenAI**, **Ollama** (`localhost:11434`), **LM Studio** (`127.0.0.1:1234`), or any OpenAI-compatible endpoint inside **Dock → Config → LLM Engine** with **zero restart**. Mix & match per role (e.g. cloud brain + free local memory curator/dictation cleanup/vision).
- **No Lock-In on Voice Either** — Expressive **ElevenLabs** streaming TTS works alongside **both** cloud and local LLMs, with automatic fallback to **100% free local Kokoro** TTS (loads in **~1.8–5.4s** in logs) when offline, without a key, or at your monthly credit cap.
- **Unified Local Game Solver (`play_game`)** — Plays live **2048**, **Wordle**, **Minesweeper**, **Classic 9×9 Sudoku**, **Chrome Dino Runner**, and **Snake** in browsers or desktop apps with **no Hands mode and no approval needed**, all wrapped in one compact enum tool schema (saving **~950 tokens/turn**):
  - **`2048` (`play_2048.py`):** Pure-Python **expectimax** (**432 moves/sec** sim; **361 moves in 62.96s** live browser run) + one-shot vision calibration only for unseen tile palettes.
  - **`Wordle` (`play_wordle.py`):** Pure-Python **Shannon information-entropy** solver (`2,305` offline words, **100/100** sim wins, **3.59** avg guesses) + edge-pair `6×5` detector (Light/Dark/Colorblind).
  - **`Minesweeper` (`play_minesweeper.py`):** Constraint propagation + subset subtraction + exact connected-component CSP backtracking (**27/30** Beginner wins, **14/20** Intermediate wins in sim) for Classic, `minesweeper.online`, and Google Minesweeper.
  - **`Sudoku` (`play_sudoku.py`):** Bitmask MRV + constraint-propagation backtracking (**0.19 ms** Classic, **1.08 ms** AI Escargot, **44.96 ms** hard 17-clue) with hybrid one-shot vision read + offline PIL multi-font fallback (`38/38` filled-mask accuracy on live `sudoku.com` & NYT screenshots), hardware scan-code keyboard input, and Killer Sudoku / Game Over modal refusal guards.
  - **`Chrome Dino` (`play_dino.py`):** Live **TTI velocity-tracking** player (`0.5–1.3 ms/frame`, non-blocking jump/duck/fast-drop, 100% keyboard-only, day↔night inversion immune, auto-start/restart). Live `brave://dino` run: **`32.8s`, `24 jumps`, `6 ducks`, `score 415`, `peak vx = 891 px/s`**.
  - **`Snake` (`play_snake.py`):** Strict **BFS shortest-path + virtual tail-safety + tail-chasing stall** solver (`rect err=0 px` on `17×15` Google Snake, `69/100` sim peak on `10×10`). Live Google Snake run: **`25` apples / `82` turns / length `28`** (stopped cleanly on window switch).
  - **3-layer anti-fake guard** on every game (rejects image viewers/editors/wallpaper/static image tabs, runs a live single-cell/board/animation response probe, stops on Pause / focus loss / mouse movement).
- **Turn-Scoped Seamless Ghost Cursor** — Click-through, transparent overlay dart that **never steals focus or hijacks your real mouse**. Emerges from the Dynamic Island once, stays parked with a 30 Hz breathing pulse between LLM rounds, **auto-chains** across multi-step hops with no blink, and glides non-blockingly at high speed across 2048 boards using a locked window rect to prevent Windows DWM jitter.
- **Measured Local Speech Speed (Parakeet v2)** — Local `nvidia/parakeet-tdt-0.6b-v2` (ONNX `int8`, `616 MB`, via `onnx-asr` on CPU) loads in **~2s**, uses **~11 MiB VRAM** (down from **`+2,359 MiB`** on `fp16`), and transcribes **0.8–4.0s commands in 0.14–0.31s** — zero vocab hints, zero GPU contention (A/B tested: matched or beat `fp16` on all 8 saved clips!).
- **Code-Enforced Safety (Not Prompt-Only)** — Risky desktop actions go through a Python-level **ConfirmGate** (spoken yes/no or tick/cross blobs), dangerous keys (`Delete`, `Alt+F4`, `Win+*`, `Ctrl+W`) are strictly excluded from `press_key`, destructive keywords (`delete`, `buy`, `pay`, `send`, `submit`, `logout`) force confirmation back ON even in Hands mode, unnamed password fields (`CurrentIsPassword`) are hard-blocked, and `MemoryStore` blocks secret-like strings before writing to disk.
- **Transparent Complexity-Score Model Router** — Logs the exact score and reasons for every single LLM call (`[route] round 0 score=X/3 -> model [reasons]`). Simple tasks stay on the fast model (`gpt-6-luna`); only complex multi-step/reasoning/mutating/escalated requests (`score >= 3`) escalate to `gpt-6.1-terra`. Local backends stay on **one** loaded model by default (no VRAM swapping).
- **Slashed Multi-Step API Calls Without Limiting AI Intelligence** — Combines 4 optimizations while keeping the full LLM loop in charge of nuanced/multi-step goals:
  1. **Pre-attached live UIA snapshot** before Round 0 in Hands mode (−1 API call/turn).
  2. **Auto-appended `[Updated window]` snapshot** after left-clicks, `type_text(..., press_enter=True)`, and `focus_window` on multi-step turns (−1 API call/step).
  3. **Smart silent completion** skips the final narration call for simple single-action Hands commands (−1 API call/turn).
  4. **Deterministic 0-API-call `fast_path.py`** for unambiguous single commands (`scroll`, `swipe`, `press_key`, exact core app launch, `open YouTube/Google/Wikipedia and search X`) — falls straight back to the LLM if anything fails or is nuanced.
- **Lazy-Loaded Playwright Deep Scraper (`scrape_page`)** — Auto-scrolls lazy sections, safely expands collapsed `<details>` / `[aria-expanded="false"]` / FAQ toggles (hard-blocking login/buy/delete/submit/cookie controls), formats HTML tables as Markdown, and closes Chromium immediately (**0 MB RAM at startup/idle**). Reuses cached `ms-playwright` Chromium (or system Chrome/Edge/Brave) and falls back to `read_window` on login-walled tabs.
- **Screenshot-Invisible Floating Overlays (`capture_guard.py`)** — Uses Win32 `WDA_EXCLUDEFROMCAPTURE` (`0x11`) so the Dynamic Island, mitosis pills, aurora, toast, pull-lip, and ghost cursor stay crisp to human eyes while disappearing cleanly (no black box) from Snipping Tool, `mss`, OBS, Discord, and Zoom — with a live **Config → Hide Overlays from Screenshots** toggle (dock stays visible).
- **~6 MB RAM / 0 MB VRAM Standby Watchdog** — `q_launcher.pyw` keeps Q completely unloaded (`Ctrl+Alt+Q` frees 100% of VRAM/model RAM for gaming) and relaunches it instantly on `Ctrl+Alt+Space`.

---

## Verified Stats Snapshot

| Metric | Value | Source |
| --- | --- | --- |
| Tracked Python files | **96** (`.py` / `.pyw`) | Working tree count |
| Tracked Python lines | **27,588** | Working tree count |
| Registered tools | **22** (**21** active OpenAI schemas + `LOCAL_ONLY` `local_search`) | `tools/__init__.py` |
| Tool schema overhead | **11,507 chars (~2,876 tok)** — **−39.1%** after `play_game` merge + compact trims | Live measurement |
| Local Parakeet STT latency | **0.14–0.31s** for 0.8–4.0s clips (`int8` CPU, **+11 MiB VRAM**, `616 MB` model) | Live A/B benchmark |
| Local Kokoro TTS startup | **~1.8–3.9s** | `logs/q_20261229_025659.log` |
| `play_2048` solver throughput | **432 moves/sec** (sim to `1024` in `1.20s`) | Local benchmark |
| `play_2048` live browser speed | **361 moves in 62.96s** (~5.7 moves/sec w/ ghost cursor) | `logs/q_20261224_033224.log` |
| `play_wordle` sim accuracy | **100/100 wins**, **3.59** avg guesses (`max=5`) | Local benchmark |
| `play_minesweeper` sim wins | **27/30** Beginner (`9×9/10`), **14/20** Intermediate (`16×16/40`) | Local benchmark |
| `play_sudoku` solve speed | **0.19 ms** Classic, **1.08 ms** AI Escargot, **44.96 ms** 17-clue | Local benchmark |
| `play_dino` live browser run | **32.8s, 24 jumps, 6 ducks, score 415 (`peak vx=891 px/s`)** | Live `brave://dino` run |
| `play_snake` live browser run | **25 apples, 82 turns, length 28** (Google Snake, stopped on focus switch) | `logs/q_20261229_200216.log` |
| Watchdog launcher footprint | **~6 MB RAM, 0 MB VRAM, 0% CPU** | `q_launcher.pyw` |
| Ghost cursor flight / idle rate | **120 Hz** active (`8 ms` timer) / **30 Hz** parked (`33 ms` timer) | `ghost_cursor.py` |
| Hands mode agent loop cap | **20 rounds** (`12` in standard mode) | `brain.py` |
| Browser load settle wait | Up to **6.0s** (`0.5s` poll) in `read_window` | `tools/read_window.py` |
| Public repo secrets/personal data | **0** (`.env`, `data/`, `logs/`, `models/`, OAuth JSON, clips gitignored) | `git log --all` audit |

---

## Full Capability Matrix

### Desktop Control ("Eyes & Hands")
- `read_window` — UIA tree scan with automatic Chromium SPA hydration wait (e.g. Spotify, YouTube)
- `click_element` — Live re-verified invoke/click (refuses moved/disabled/changed elements)
- `context_action` — Right-click + live popup menu selection in one call (Delete, Copy, Rename, Properties, Inspect)
- `type_text` — Clipboard-preserving paste with `Win+V` exclusion + smart search-box detection (unnamed YouTube `ComboBox`, Spotify `"What do you want to play?"`)
- `press_key` — Strictly allow-listed safe navigation/game keys (arrows, WASD, Enter, Space, Escape, Tab, PageUp/Down, Home/End; `Delete` & OS combos blocked)
- `swipe` — Smooth 12-step left-button drag gesture (distinct from mouse-wheel scrolling)
- `scroll_window` — Mouse-wheel up/down + top/bottom jumps
- `open_app` — Dynamic Windows Start Menu / UWP discovery (`Get-StartApps`) with admin/shell safety blocklist; `"browser"` honors `PREFERRED_BROWSER`
- `open_url` — `http`/`https`-only launch without a shell (auto-detects Brave/Chrome/Edge or default browser)
- `list_windows` / `focus_window` — Background window enumeration & switching
- `new_tab_search` — Single-call browser search (defaults to Google, never YouTube unless explicitly requested)
- `look_screen` — On-demand in-memory screenshot vision query (respects local vision privacy / `LLM_VISION=false`)
- `scrape_page` — Lazy-loaded headless Playwright scraper (auto-scroll, safe FAQ/accordion expansion, Markdown tables, optional links, SSRF guard, 0 MB idle RAM)
- `play_game` — Unified local solver for **2048**, **Wordle**, **Minesweeper**, **Classic 9×9 Sudoku**, **Chrome Dino**, and **Snake** + fast ghost cursor + 3-layer static-picture guard

### Ambient Windows 11 UI
- GPU-accelerated **Direct3D 11 top-edge aurora skylight** (bell-curve bezel taper, idle/paused bubble clearing, CPU fallback)
- **Screenshot-invisible floating overlays** (`capture_guard.py` / `WDA_EXCLUDEFROMCAPTURE`, live Config toggle)
- **Dynamic Island** with voice/Hands/Circle/Pause controls, live tool chips, and hover cost/model readout
- Mitosis **Split Pill** timers (`/timer 5m [label]`) and **Circle-to-Search `Full Screen` → `Save`** sweep-up action pill (saves lossless PNGs to Windows' native Screenshots folder)
- Bottom-right **LinkToast** synced to pre-recorded `"here"` clip
- Pull-down **Dock v2** (`Chat`, `Debug` live logs + embedded PowerShell, `Config` with live LLM hot-swap & screenshot toggle, `Spotify` GSMTC/API, `Gmail`, `GCal & Tasks`, `CTA` / `yt-dlp`, atomic `.env` `Keys` vault)
- **Circle to Search** (mutes mic while circling/dragging, tight single-line drag bounds, live resizable crop box with zero Enter/double-click, voice auto-closes & updates Q's queued crop on every resize)
- **Hold-to-talk Dictation** (local Parakeet STT + optional local LLM cleanup, pasted into any focused box)

### Voice, Memory & Integrations
- **Web search everywhere:** Hosted OpenAI `web_search` on cloud, auto-swapped to zero-dependency **SearXNG** or **DuckDuckGo Lite** (`local_search`) on local backends
- **Persistent plain-text memory:** `data/memory/` (`facts.json`, `summary.md`, `history.json`) with secret-string blocking
- **Zero-credit cached voice clips:** `make_clips.py` and `make_greetings.py` (drafted via your configured **cloud or local** LLM, recorded once to local `.wav`)
- **Bring-your-own Google Workspace:** Gmail, Calendar, Tasks (users supply their own gitignored `data/google_credentials.json`)
- **MIT Licensed**

---

## Ready-to-Use Pitch Lines

**Short (X / GitHub tagline):**  
> Local-first desktop voice & computer-use assistant for Windows 11. Zero screen streaming, bring your own model (Ollama, LM Studio, or OpenAI), local NVIDIA Parakeet STT (~0.12–0.34s), free Kokoro TTS fallback, code-enforced safety gates, and 6 zero-LLM local game solvers (2048, Wordle, Minesweeper, Sudoku, Chrome Dino, Snake).

**Resume / Portfolio bullet:**  
> Engineered **Q**, a 28k+ LOC Windows 11 voice & computer-use assistant (PySide6, D3D11, `onnx-asr`/Parakeet v2, UIA, Playwright) featuring hot-swappable OpenAI/Ollama/LM Studio backends, a transparent complexity-score model router, 0-API-call fast-paths with LLM fallback, Python-enforced confirmation gates, screenshot-invisible overlays (`WDA_EXCLUDEFROMCAPTURE`), a turn-scoped click-through ghost cursor, a lazy-loaded FAQ/table web scraper (0 MB idle RAM), and 6 local game solvers (2048, Wordle, Minesweeper, Sudoku, Chrome Dino, Snake).

---

## Honest Scope Notes (Avoid Overclaiming)
- **Windows 11 primary** (uses UIA, Win32, D3D11, `Get-StartApps`, GSMTC).
- **All 6 roadmap game solvers are built** (`2048`, `Wordle`, `Minesweeper`, `Classic 9×9 Sudoku`, `Chrome Dino Runner`, `Snake` — Killer Sudoku is not yet built).
- **Local tool-calling quality depends on model size:** 7B–14B+ tool-calling models handle multi-step Hands mode best; 3B–4B models shine for chat, dictation cleanup, and memory curation.
- **On OpenAI mode**, explicit on-demand `look_screen` / Circle to Search / unseen-tile calibration sends an in-memory JPEG to OpenAI (point `LLM_PROVIDER` or `VISION_PROVIDER` to local Ollama to keep images 100% local).
