# Q

**A local-first desktop voice & computer-use assistant for Windows 11 — bring your own model (Ollama, LM Studio, or Cloud).**

Cloud computer-use agents stream your screen to remote servers. **Q doesn't.** UI inspection runs locally through Windows UI Automation (UIA), speech recognition runs locally on your GPU, and you choose the LLM engine — 100% local or your own API key.

---

https://github.com/user-attachments/assets/91133b8b-17f2-4aa4-a728-38a3c7a50661

---

## Highlights

- **Local-first privacy:** No background screen recording or streaming. Actions inspect the UIA tree locally; screenshots are captured in memory only when you ask.
- **Bring your own LLM:** Hot-swap live between **Ollama**, **LM Studio**, and **OpenAI** inside **Dock → Config** — no restart. Mix cloud + local per role via `.env`.
- **Fast local voice:** **NVIDIA Parakeet TDT 0.6B v2** (`int8`, ~0 MB VRAM) + Silero VAD for STT; **ElevenLabs** streaming TTS with automatic free local **Kokoro** fallback.
- **Eyes & Hands control:** Multi-step desktop agent with a click-through ghost cursor, Start Menu app launcher, window switching, scrolling, allow-listed keys, swipes, context menus, and spoken confirmation for risky actions.
- **Web scraping, search & logs:** Lazy-loaded Playwright page scraper (`0 MB` idle RAM), automatic `web_search` (OpenAI hosted or local SearXNG/DuckDuckGo), and read-only local `read_file` crash-log/traceback reader (blocks `.env`/keys and redacts secrets).
- **Safe self-modification (Phase 4):** Q can draft standalone custom tools or review-only `.patch` files, audit and test them in an isolated zero-secret subprocess, ask for spoken confirmation, and hot-reload them live with zero restart.
- **Ambient Windows UI:** D3D11 top-edge aurora, screenshot-invisible overlays (`WDA_EXCLUDEFROMCAPTURE`), Dynamic Island, split-pill timers, Circle-to-Search (with native Screenshots saving), and pull-down **Dock v2** (`Chat`, `Debug` + PowerShell, `Config`, `Spotify`, `Gmail`, `GCal & Tasks`, `CTA`, `Keys`).
- **Persistent local memory:** Plain files in `data/memory/` with automatic secret filtering.

---

## Quick Start (Windows 11)

### 1. Install
```powershell
git clone https://github.com/deeteecodex/Q.git
cd Q
uv venv
.\.venv\Scripts\activate
uv pip install -r requirements.txt
```
*(Or use standard `python -m venv .venv` and `pip install -r requirements.txt`.)*

### 2. Configure `.env`
```powershell
copy .env.example .env
```

- **Local (Ollama):** Set `OLLAMA_CONTEXT_LENGTH=8192`, pull a tool-calling model (`ollama pull qwen2.5:7b`), and set:
  ```env
  LLM_PROVIDER=ollama
  LLM_FAST_MODEL=qwen2.5:7b
  # LLM_VISION=false   # for text-only models
  ```
- **Cloud (OpenAI):**
  ```env
  LLM_PROVIDER=openai
  OPENAI_API_KEY=your-key-here
  ```
- **Voice:** Leave `ELEVENLABS_API_KEY` blank for free local **Kokoro** TTS, or add your own ElevenLabs key + voice ID.
- **Optional Google Workspace (`Gmail`, `GCal & Tasks`):** Place your Desktop OAuth client JSON at `data/google_credentials.json`.

### 3. Optional: Cached Voice Clips
Generate local `.wav` reaction clips and weekday greetings once (requires `USER_NAME`, `ELEVENLABS_API_KEY`, and `ELEVENLABS_VOICE_ID`):
```powershell
.\.venv\Scripts\python.exe make_clips.py --play
.\.venv\Scripts\python.exe make_greetings.py --play
```

### 4. Run
```powershell
# With console output
.\.venv\Scripts\python.exe main.py

# Or silent background launcher (~6 MB RAM when Q is closed)
wscript.exe run_q_launcher.vbs
```

---

## Controls

| Action | Control |
| --- | --- |
| **Summon / dismiss Q** | `Ctrl+Alt+Space` *(also relaunches after `Ctrl+Alt+Q`)* |
| **Exit Q** | `Ctrl+Alt+Q` or **Dock → Config → Quit Q** |
| **Quit launcher** | `Ctrl+Alt+Shift+Q` |
| **Eyes & Hands** | Hold the island pill (`1 s`) or Dock `Hands` button (`0.75 s`) |
| **Dictation** | Enable mic button on island, then hold `Right Ctrl` to speak |
| **Circle to Search** | Click the Circle button on the island, circle anything, optionally Save |
| **Pause / Resume** | Island Pause button (or `/pause` / `/resume`) |
| **Dock v2** | Hold `Left Shift` on desktop and click the peeking lip |

**Slash commands** (`/help` in Chat): `/hands`, `/pause`, `/resume`, `/voice`, `/say`, `/timer 5m [label]`, `/mem`, `/cost`, `/season`, `/debug`, `/clear [all]`, `/quit`.

---

## Games

Q includes local Python solvers for 6 single-player classics via a single `play_game` tool — **$0 per move**, no Hands mode required, with static-image, Pause, and focus-loss guards:

| Game | Solver | Supports |
| --- | --- | --- |
| **2048** | Depth 3–5 expectimax + transposition cache | Classic & `play2048.co`, desktop apps |
| **Wordle** | Shannon entropy (`2,305` words) | NYT Light / Dark / Colorblind |
| **Minesweeper** | Global mine-count CSP + chording | Classic, `minesweeper.online`, Google |
| **Sudoku & Killer** | Bitmask MRV + Killer cage solver (`sum == 405`) | `sudoku.com`, NYT, WebSudoku, Killer clones |
| **Chrome Dino** | Live TTI velocity tracker | `chrome://dino`, `brave://dino`, web clones |
| **Snake** | Near-Hamiltonian cycle + safe shortcuts | Google Snake (`15×17`) & grid clones |

*(Single-player classics only.)*

---

## Safe Self-Modification (Phase 4)

Q can extend itself at runtime through `draft_tool` (`self_mod.py`) without ever rewriting core code or touching your secrets:

```text
draft_tool(draft) -> data/drafts/<name>.draft.py
   -> ast.parse + secret/import audit (blocks .env, os.environ, subprocess, ctypes, eval/exec)
   -> isolated child subprocess tests (scrubbed OS-only env, zero API keys, 8 s timeout)
   -> spoken ConfirmGate summary (hard-refused if unavailable or denied)
   -> atomic install to tools/custom/<name>.py + importlib hot-reload (with .bak rollback)
```

**Why this matters:**
- **Zero-restart iteration:** Ask Q for a new helper tool and use it on the very next turn.
- **No silent core edits:** Core files stay untouched; proposed changes to existing code can only be saved as review-only `.patch` files under `data/drafts/`.
- **Strict secret isolation:** Drafted code is statically audited *and* executed in a scrubbed subprocess with zero API keys or `.env` variables, so secrets can never leak or be rewritten.
- **Fails safe before asking:** Syntax errors, unsafe imports, and failing tests are caught automatically before `ConfirmGate` ever prompts you.
- **Instant rollback & local ownership:** Custom tools live in gitignored `tools/custom/` (separate from built-ins), keep backups on update, roll back automatically if hot-reload fails, and can be listed or removed anytime (`action=list` / `action=remove`).

---

## Architecture

```text
Mic -> Silero VAD -> Parakeet TDT 0.6B v2 (local int8) -> TurnManager
   -> BrainWorker (OpenAI Responses OR Ollama/LM Studio)
      -> tools/ (UIA, Playwright scraper, read_file, draft_tool, Google Workspace, play_game, search)
      -> tools/custom/ (user-approved Phase 4 plugins, hot-reloaded via importlib)
      -> ConfirmGate (code-enforced safety)
      -> MemoryStore (data/memory/)
   -> TtsWorker (ElevenLabs -> local Kokoro fallback)
   -> D3D11 Aurora + Dynamic Island + Split Pill + Dock v2
```

## Privacy & License

- `.env`, `data/`, `logs/`, `models/`, `tools/custom/`, and `*.lnk` are gitignored.
- Risky actions are gated in Python (`ConfirmGate`), and `MemoryStore` blocks secret-like strings.
- **MIT License** — see [LICENSE](LICENSE).
