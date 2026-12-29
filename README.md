# Q

**A local-first, zero-screen-streaming desktop voice assistant for Windows — bring your own model (Ollama, LM Studio, or Cloud).**

Cloud computer-use agents stream your live desktop to remote servers. **Q doesn't.** Your screen stays on your machine, UI inspection runs locally through the Windows Accessibility (UIA) tree, voice recognition runs locally on your GPU, and you pick the LLM engine — 100% local via Ollama/LM Studio, or your own OpenAI-compatible API key.

---



https://github.com/user-attachments/assets/91133b8b-17f2-4aa4-a728-38a3c7a50661



## Highlights

- **Local-first privacy:** No background screen recording, no desktop video streaming. Actions inspect the live Windows UIA tree (element names/types/bounds only) and only capture an in-memory screenshot when you explicitly ask.
- **Bring Your Own Model (`llm_backend.py`):**
  - **Local:** Auto-detects **Ollama** (`localhost:11434`) and **LM Studio** (`127.0.0.1:1234`) right inside **Dock → Config → LLM Engine**, with live hot-swapping and zero restart.
  - **Cloud:** OpenAI Responses API (`gpt-6-luna` / `gpt-6.1-terra` hybrid routing with prompt caching intact).
  - **Mix & match:** Keep a cloud model for the main brain while offloading memory curation and dictation cleanup to a free local model via `.env`.
- **Voice that coexists with local models:**
  - **STT:** Local `nvidia/parakeet-tdt-0.6b-v2` (ONNX `fp16` via `onnx-asr` + `onnxruntime-gpu`) on GPU + Silero VAD.
  - **TTS:** Expressive **ElevenLabs** (works seamlessly alongside local LLMs!) with automatic free local **Kokoro** fallback when offline, without a key, or at your monthly credit cap.
- **Eyes & Hands desktop control:** Multi-step agent loop with a visible ghost cursor, dynamic Start Menu app launcher, background window switching, scrolling, allow-listed **`press_key`** (arrow keys, WASD, navigation/game keys), smooth **`swipe`** drag gestures (distinct from mouse-wheel scrolling), context-menu actions, and a spoken **ConfirmGate** before risky actions.
- **Smart hybrid routing:** One-call tasks like `"Open YouTube and search for Eminem"` stay on the fast model (`gpt-6-luna`), while genuinely multi-step commands escalate to the smart model (`gpt-6.1-terra`). Local backends stay on a single loaded model unless you optionally set `LLM_SMART_MODEL`.
- **Ambient Windows UI:** GPU-accelerated Direct3D 11 border aurora, Dynamic Island, mitosis **Split Pill** timers (`/timer 5m`), bottom-right schedule reminders, and a pull-down **Dock v2** (`Chat`, `Debug` + PowerShell, `Config`, `Spotify`, `Gmail`, `GCal & Tasks`, `CTA`, and an atomic `.env` `Keys` vault).
- **Web search everywhere:** Uses hosted `web_search` on OpenAI, and automatically swaps in a zero-dependency local `search_web` tool (**SearXNG** if `SEARXNG_URL` is set, otherwise **DuckDuckGo Lite**) on local backends.
- **Persistent local memory:** Plain-text files in `data/memory/` (`facts.json`, `summary.md`, `history.json`) with automatic secret filtering.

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

- **100% Local (Ollama):**
  1. Install [Ollama](https://ollama.com/) and pull a tool-calling model (set context length to at least `8192`, e.g. `OLLAMA_CONTEXT_LENGTH=8192`, so Q's prompt and UIA element list don't get truncated):
     ```powershell
     ollama pull qwen2.5:7b
     ```
  2. Set in `.env` (no OpenAI key required):
     ```env
     LLM_PROVIDER=ollama
     LLM_FAST_MODEL=qwen2.5:7b
     # LLM_VISION=false   # if using a text-only model
     ```
  3. Or launch Q and pick your running Ollama / LM Studio model directly in **Dock → Config → LLM Engine**.

- **Cloud (OpenAI) + Optional Local Background Jobs:**
  ```env
  LLM_PROVIDER=openai
  OPENAI_API_KEY=your-key-here
  # Optional: offload tiny background calls to local Ollama for $0
  # CURATOR_PROVIDER=ollama
  # CURATOR_MODEL=llama3.2:3b
  # DICTATION_PROVIDER=ollama
  # DICTATION_MODEL=llama3.2:3b
  ```

- **Voice (optional):** Leave `ELEVENLABS_API_KEY` blank for 100% free local **Kokoro** TTS, or add your own ElevenLabs key + voice ID alongside any local or cloud LLM.

### 3. Optional: Voice Reaction Clips & Weekday Greetings
Q works fine without pre-recorded clips — nothing is bundled in this repo, so nobody gets stuck with someone else's name or voice. If you use **ElevenLabs**, you can generate your own cached `.wav` clips once so playing them costs **0 credits** afterwards:

1. Set `USER_NAME=YourName` (and `ELEVENLABS_API_KEY` + `ELEVENLABS_VOICE_ID`) in `.env`.
2. **Short reaction clips** (`thinking`, `ack`, `done`, `oops`, `here`, `fallback`):
   ```powershell
   .\.venv\Scripts\python.exe make_clips.py --play
   ```
   Saves 24 kHz mono `.wav` files into `data/clips/` (gitignored). Edit `CLIPS` in `make_clips.py` to change the phrases; pass `--force` to regenerate all.
3. **Daily weekday greetings** (`monday_1.wav` … `sunday_1.wav`):
   ```powershell
   # Drafts 7 weekday lines into data/greetings.json (uses your configured LLM — OpenAI or local Ollama/LM Studio), lets you review/edit, then records via ElevenLabs
   .\.venv\Scripts\python.exe make_greetings.py --play
   ```
   Use `--text` to draft lines without recording, or edit `data/greetings.json` directly and re-run to record only changed days (no LLM call needed when all lines are already present).

### 4. Run
```powershell
# Direct run (shows console logs)
.\.venv\Scripts\python.exe main.py

# Or silent background launcher (zero console window, ~6 MB RAM when Q is closed)
wscript.exe run_q_launcher.vbs
```
> **Optional auto-start on login:** Create a shortcut to `run_q_launcher.vbs` and drop it into `shell:startup`.

---

## Controls & How to Use

### Hotkeys & Gestures
| Action | Control |
| --- | --- |
| **Summon / dismiss Q** | `Ctrl+Alt+Space` *(also relaunches Q after `Ctrl+Alt+Q` when using `run_q_launcher.vbs`)* |
| **Exit Q (free RAM/VRAM)** | `Ctrl+Alt+Q` or **Dock → Config → Quit Q** |
| **Quit the background launcher** | `Ctrl+Alt+Shift+Q` *(after Q is exited)*. To start again, double-click **`run_q_launcher.vbs`** (or run `main.py`). |
| **Eyes & Hands mode** | Hold the **Dynamic Island pill** (`1 s`) or hold the **Dock `Hands` button** (`0.75 s`). Click once to turn off. |
| **Hold-to-talk Dictation** | Toggle dictation on the island's mic button, then hold **`Right Ctrl`** and speak (tidied & pasted into the focused box) |
| **Circle to Search** | Click the **Circle** button on the island pill, then circle anything on screen |
| **Pause / Resume** | Click the **Pause** button on the island pill (or `/pause` / `/resume`) |
| **Pull-down Dock v2** | Hold **`Left Shift`** on the Windows desktop and click the peeking lip |

### Dock v2 & Slash Commands
- **Menu tabs:** `Chat` (text + screenshot paste), `Debug` (live log tail + embedded PowerShell), `Config` (seasonal lip effect, schedule reminders toggle, **LLM Engine** `OpenAI` / `Local` auto-detector + hot-swap, logs, quit).
- **App blobs** (drag to reorder): `Spotify` (GSMTC or optional Premium API), `Gmail`, `GCal & Tasks`, `CTA` (Clipboard to Action / `yt-dlp`), and `Keys` (atomic `.env` vault).
- **Slash commands** (type `/help` in Chat):
  ```text
  /hands [on|off]   toggle Eyes & Hands
  /pause | /resume  pause or resume mic & VAD
  /voice [on|off]   speak dock replies aloud
  /say <text>       speak text verbatim (Kokoro)
  /timer 5m [label] start/pause/resume/stop split-pill timer
  /mem [forget x]   list or forget saved facts
  /cost             OpenAI spend + ElevenLabs credits
  /season <name>    auto|winter|summer|monsoon|autumn
  /debug            open live console tab
  /clear [all]      clear feed (all = +brain history)
  /quit             exit Q cleanly
  ```
- **Optional Google Workspace panels (`Gmail`, `GCal & Tasks`):** drop your Google Desktop OAuth client JSON at `data/google_credentials.json` (gitignored); Q creates `data/google_token.json` on first sign-in.

> **Note on local model size:** Multi-step **Hands Mode** (UIA clicking, typing, scrolling) runs reliably on **7B–14B+ tool-calling models** (8–16 GB+ VRAM). Smaller 3B–4B models work best for chat, dictation cleanup, memory curation, and simple 1-step tools.

---

## Games

Because classic single-player browser and desktop games have small, deterministic rules, Q can hand control to **local Python solver plugins** instead of calling an LLM on every move — hitting grandmaster speed at **\$0 in API tokens**, while stopping immediately on Pause or focus change:

- **`play_2048` (Done):** Works in both **browsers** (classic & redesigned `play2048.co`) and **desktop 2048 apps** — no Hands mode or approval needed. Uses a fast in-memory board detector (`mss` + `numpy`) + pure-Python **expectimax** solver with one-shot vision calibration only for unknown themes/tile colors (cached locally afterwards), sends arrow keys directly, and glides Q's non-blocking **ghost cursor** across the board on every move without hijacking your real mouse. Rejects image viewers/editors/wallpaper and runs a live probe move so a static screenshot/picture of 2048 never fools it.
- **`play_wordle` (Done):** Pure-Python **Shannon information-entropy** solver (`2,305` offline words, `100/100` sim wins, `3.59` avg guesses) — no Hands mode or approval needed. Theme-agnostic edge-pair `6×5` detector works across **NYT Light**, **NYT Dark**, and **Colorblind** modes (`1 px` error on synthetic checks), supports mid-game resume (one-shot vision read for pre-filled rows), recovers from invalid-word rejections, glides the ghost cursor across each row, and blocks static pictures / focus loss / Pause.
- **`play_minesweeper` (Done):** Pure-Python **constraint propagation + subset subtraction + exact connected-component CSP backtracking** solver (no Hands mode or approval needed). Supports **Classic Windows / `minesweeperonline.com`**, **`minesweeper.online`**, and **Google Minesweeper** green/tan checkerboard grids with local `1–8` color/digit classification, automatic right-click mine flagging, non-blocking ghost cursor glides, and 3-layer static-picture / focus-loss / Pause guards.
- **`play_sudoku` (Done):** Pure-Python **bitmask MRV + constraint-propagation backtracking** solver (no Hands mode or approval needed). Theme-agnostic `10×10` lattice detector, local filled-cell verification (ignores highlights & corner notes), hybrid one-shot vision reader with automatic offline PIL multi-font template fallback, hardware scan-code input, Killer Sudoku / Game Over guards, and non-blocking ghost cursor glides.
- **`play_dino` (Done):** High-frequency (`~100–140 Hz`) **Chrome Dino Runner** player (no Hands mode or approval needed, 100% keyboard-only so your real mouse stays free). Theme-agnostic ground-line + T-Rex detector with live per-frame sky luminance tracking (immune to day↔night inversion), speed-scaled lookahead, low-band cactus jump + high-band pterodactyl duck, static Game Over detection, and 3-layer static-picture / Pause / focus-loss guards.
- **Planned:** Snake (BFS / Hamiltonian cycle).

*(Single-player classics only — never intended for multiplayer or anti-cheat games.)*

---

## Architecture

```text
Mic (PortAudio) -> Silero VAD -> Parakeet TDT 0.6B v2 (local GPU) -> TurnManager
   -> BrainWorker (llm_backend.py: OpenAI Responses OR Ollama/OpenAI-compat Chat Completions)
      -> tools/ (UIA Eyes & Hands, dynamic app launcher, Google tools, local/hosted web search)
      -> ConfirmGate (spoken yes/no for risky actions)
      -> MemoryStore / MemoryCurator (plain files in data/memory/)
   -> TtsWorker (ElevenLabs stream -> free local Kokoro fallback)
   -> GPU Aurora (D3D11) + Dynamic Island + Dock v2 + Split Pill + LinkToast
```

---

## Security & Privacy

- `.env`, `data/`, `logs/`, `models/`, and `*.lnk` are gitignored — your keys, OAuth tokens, memory, and logs never leave your machine unless you point Q at a cloud API.
- Risky desktop actions are gated in Python code (`ConfirmGate`), never trusted solely to the LLM prompt.
- `MemoryStore` blocks secret-like strings (API keys, card numbers, passwords) in code before writing to disk.

---

## License

MIT — see [LICENSE](LICENSE).
