"""Q entry point (Phase 3a: voice in, Whisper, LLM brain, ElevenLabs voice out with a Kokoro fallback)."""

import datetime
import functools
import json
import queue
import sys
import threading
from pathlib import Path


def _early_silent_log() -> None:
    """Runs BEFORE the heavy imports: under pythonw.exe stdout/stderr are None, and a library that touches them at
    import time kills Q before any log exists (that is why logs/ never appeared). Same rules as _setup_silent_log."""
    if sys.stdout is not None and sys.stderr is not None and not sys.executable.lower().endswith("pythonw.exe"):
        return
    try:
        import datetime as _dt
        log_dir = Path(__file__).parent / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        old_logs = sorted(log_dir.glob("*.log"))
        for old in old_logs[: max(0, len(old_logs) - 19)]:
            try:
                old.unlink()
            except OSError:
                pass
        stream = open(log_dir / f"q_{_dt.datetime.now():%Y%m%d_%H%M%S}.log", "w", encoding="utf-8", buffering=1)
        sys.stdout = stream
        sys.stderr = stream
    except Exception:
        pass


_early_silent_log()

from PySide6.QtCore import QObject, QPointF, Qt, QTimer, Signal
from PySide6.QtWidgets import QApplication

import theme
import vision
from audio_devices import AudioDeviceWatcher
from audio_in import SAMPLE_RATE, MicListener
from brain import FALLBACK_LINE, BrainWorker, display_model_label, has_api_key
from capture_guard import CaptureGuard
from circle import CircleOverlay
from clips import HereCue, ThinkingCue, todays_greeting_category
from confirm import ConfirmGate
from dictation import PTT_KEY_NAME, PUSH_TO_TALK, Dictation
from hotkeys import HotkeyListener
from hud import LinkToast
from island import StatusIsland
from overlay_gpu import make_overlay      # the GPU aurora (falls back to the CPU one in overlay.py by itself)
from ghost_cursor import GhostCursor
from ptt import PushToTalk
from sfx import SfxPlayer
from state import load_state, save_state
from stt import SttWorker
from split_pill import SplitPill, parse_timer_spec
from text_feed import PullLipController, PullLipWindow, TextFeedDock, install_log_tee
from notes_window import QNotesWindow
import openai_costs
import tools
from tools import click_element, draft_tool, look_screen, play_game, read_file, read_window, scrape_page
from tts import TtsWorker
from turns import TurnManager
from vad import VadWorker

# Change these if they clash with another app's shortcuts.
TOGGLE_HOTKEY = "<ctrl>+<alt>+<space>"
QUIT_HOTKEY = "<ctrl>+<alt>+q"

# None = system default mic. To list devices, run:  python -m sounddevice
MIC_DEVICE = None

SFX_ENABLED = True       # Q's sound effects (summon, buttons, hover, click...); False = silent

GREETING = "Q here. Go on, I'm listening."
GREETINGS_FILE = Path(__file__).parent / "data" / "greetings.json"
LOG_DIR = Path(__file__).parent / "logs"
MAX_LOGS = 20


def _setup_silent_log() -> None:
    """When started with pythonw.exe (no console), stdout/stderr are None and any print() crashes.
    Redirect both to a timestamped log file in logs/ (keeping the newest MAX_LOGS runs)."""
    if getattr(sys.stdout, "name", "").replace("\\", "/").endswith(".log"):
        return                                  # the early redirect at the top of this file already did it
    if sys.stdout is not None and sys.stderr is not None and not sys.executable.lower().endswith("pythonw.exe"):
        return
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        logs = sorted(LOG_DIR.glob("*.log"))
        for old in logs[: max(0, len(logs) - MAX_LOGS + 1)]:
            try:
                old.unlink()
            except OSError:
                pass
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        stream = open(LOG_DIR / f"q_{stamp}.log", "w", encoding="utf-8", buffering=1)
        sys.stdout = stream
        sys.stderr = stream
    except Exception:
        pass


def _greeting_text(category: str) -> str:
    try:
        data = json.loads(GREETINGS_FILE.read_text(encoding="utf-8"))
        return str((data.get("lines") or {}).get(category, "")).strip()
    except Exception:
        return ""


def main() -> None:
    log_tee = install_log_tee()            # captures print/log lines for the dock Debug tab
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)   # background app; hidden != finished
    theme.apply(app)                       # Raycast look from theme.qss (keeps the plain look if the file is missing)

    sfx = SfxPlayer()                      # Q's sounds, on their own output stream (with the inaudible keep-awake hum for my headset)
    sfx.enabled = SFX_ENABLED
    if SFX_ENABLED:
        sfx.start()

    # Conveyor belt between the mic (audio thread) and the VAD (worker thread).
    blocks = queue.Queue(maxsize=200)

    overlay = make_overlay()               # the aurora, starts hidden (GPU if it works on this PC, else CPU)
    overlay.demo_mode = False              # real app: never fake loudness surges/bubbles before mic starts
    island = StatusIsland()                # Dynamic-Island pill with the Pause / Resume button inside (starts hidden)
    circle = CircleOverlay()               # the circle-to-search drawing layer (starts hidden)
    toast = LinkToast()                    # sweeps in, bottom right, with the link Q found (starts hidden)
    island.play_sound = sfx.play           # the island plays its own button and hover sounds
    toast.play_sound = sfx.play
    ghost = GhostCursor()                  # the cursor that is born in the island and flies to what Q is about to click
    ghost.anchor = island.cursor_anchor
    lip = PullLipWindow()                  # smoked glass seasonal pull-lip (desktop + hold Right Alt)
    dock = TextFeedDock(log_tee=log_tee)   # iOS-inspired dropdown chat/command/debug dock
    dock.play_sound = sfx.play
    dock.on_raised = island.raise_
    dock.on_quit = app.quit
    notes_win = QNotesWindow()  # floating smoked liquid-glass desktop notes (Win+D friendly)

    def _summon_notes_from_dock() -> None:
        origin = None
        if dock.isVisible():
            origin = QPointF(dock.x() + dock.width() * 0.5, dock.y() + dock.height() - 4.0)
            dock.close_dock()
        notes_win.summon_from_dock(origin)

    dock.notes_requested.connect(_summon_notes_from_dock)
    QTimer.singleShot(250, notes_win.restore_if_was_open)
    split_pill = SplitPill(island)         # detached companion pill for live timers & quick status
    split_pill.play_sound = sfx.play
    circle_pill = SplitPill(island, extra_shift_fn=split_pill.active_right_extent)
    circle_pill.play_sound = sfx.play
    # Hide floating overlays (not the dock) from screenshots & screen capture; live-togglable in Config.
    capture_guard = CaptureGuard(enabled=dock.hide_from_capture)
    capture_guard.register(overlay, island, split_pill, circle_pill, lip, toast, ghost)
    dock.hide_from_capture_changed.connect(capture_guard.set_enabled)
    lip_ctrl = PullLipController(lip, dock, island)
    def _open_dock_from_lip() -> None:
        lip.hide_now()
        dock.open_dock()
    lip.clicked.connect(_open_dock_from_lip)
    dock.season_changed.connect(lip.set_season_override)
    click_element.fly = ghost.fly_blocking # blocks the brain thread until the cursor lands, then the real press fires
    click_element.sound = sfx.play         # the click sound plays at the landing
    play_game.set_swipe_visual(ghost.swipe_async)  # non-blocking ghost-cursor glide during local game play
    mic = MicListener(MIC_DEVICE, blocks)
    vad = VadWorker(blocks)
    stt = SttWorker()
    tts = TtsWorker()
    brain = BrainWorker() if has_api_key() else None   # no key in .env -> echo bot instead
    turns = TurnManager() if brain is not None else None   # decides when my turn is finished
    island.model_text = display_model_label() if brain is not None else "echo bot"   # shown in the hover panel
    cue = ThinkingCue() if brain is not None else None     # plays a short "thinking" clip if the brain is slow
    here = HereCue(tts) if brain is not None else None     # after a search: the 'here' clip, and the link toast in sync with it
    gate = ConfirmGate() if brain is not None else None    # spoken yes / no before any risky action
    dictation = Dictation()                                # Flow-style dictation: my speech typed into the focused text box
    ptt = PushToTalk(mic, stt, dictation) if PUSH_TO_TALK else None   # hold the key to dictate (the Wispr Flow way)
    island.dictate_idle_label = f"Hold {PTT_KEY_NAME}" if PUSH_TO_TALK else ""

    # Mic + VAD only run while Q is up; loudness flows into the glow.
    overlay.active_changed.connect(mic.set_active)
    overlay.active_changed.connect(vad.set_active)
    mic.level_changed.connect(overlay.set_level)
    mic.error.connect(lambda msg: island.show_device_banner(msg, "#FF6161", 5000))
    audio_watcher = AudioDeviceWatcher(poll_s=1.5)
    audio_watcher.device_changed.connect(lambda msg, col: island.show_device_banner(msg, col, 5000))

    # Hot-swap PortAudio streams onto the new Windows default speaker/mic on headphone plug/unplug.
    # Debounced so simultaneous mic+speaker changes trigger ONE clean stop -> re-init -> reopen cycle.
    _audio_reset_lock = threading.Lock()
    _audio_reset_timer = QTimer()
    _audio_reset_timer.setSingleShot(True)
    _audio_reset_timer.setInterval(600)

    def _rebind_audio_streams() -> None:
        def _worker() -> None:
            if not _audio_reset_lock.acquire(blocking=False):
                return
            try:
                import sounddevice as _sd
                mic_was_open = mic.close_stream()
                tts.close_stream()
                sfx.stop()
                try:
                    _sd._terminate()
                    _sd._initialize()
                except Exception as exc:
                    print(f"[audio] PortAudio re-init failed: {exc}")
                tts.open_stream()
                if SFX_ENABLED:
                    sfx.start()
                if mic_was_open:
                    mic.start()
                print("[audio] rebound mic/tts/sfx streams to current Windows default device")
            except Exception as exc:
                print(f"[audio] stream rebind error: {exc!r}")
            finally:
                _audio_reset_lock.release()

        threading.Thread(target=_worker, name="audio-rebind", daemon=True).start()

    _audio_reset_timer.timeout.connect(_rebind_audio_streams)
    audio_watcher.device_changed.connect(lambda _msg, _col: _audio_reset_timer.start())

    # What the VAD hears, then hand each finished utterance to Whisper.
    vad.speech_started.connect(lambda: print("[vad] speech started"))
    vad.speech_ended.connect(
        lambda audio: print(f"[vad] speech ended: {len(audio) / SAMPLE_RATE:.2f}s of audio")
    )
    vad.speech_dropped.connect(lambda: print("[vad] too short, ignored"))
    vad.speech_ended.connect(stt.transcribe)
    stt.transcript_ready.connect(lambda text: print(f"[you] {text}"))
    if brain is not None:
        # The brain: transcript in, sentences out. Each finished sentence goes to the
        # voice immediately, while the model is still writing the next one.
        # Transcripts go through the turn manager first: it merges chunks of one
        # thought and only hands the finished turn to the brain.
        vad.speech_started.connect(turns.on_speech_started)
        vad.speech_started.connect(lambda: brain.on_speech_started() if not turns.suspended else None)
        vad.speech_started.connect(lambda: cue.cancel() if not turns.suspended else None)
        vad.speech_ended.connect(turns.on_speech_ended)
        vad.speech_dropped.connect(turns.on_speech_dropped)
        vad.speech_dropped.connect(lambda: brain.on_speech_aborted() if not turns._pending else None)
        stt.transcript_ready.connect(turns.on_transcript)
        stt.no_transcript.connect(turns.on_no_transcript)
        stt.no_transcript.connect(lambda: brain.on_speech_aborted() if not turns._pending else None)
        turns.turn_ready.connect(brain.ask)
        turns.turn_ready.connect(tts.warm_up)   # wake the cloud voice while the brain is thinking
        # Reaction clips: if the brain has not started answering after a moment, play a short
        # "thinking" clip. Any answer (or dismissing Q) cancels the countdown.
        turns.turn_ready.connect(cue.on_turn)
        cue.play_requested.connect(tts.play_clip)
        for signal in (brain.sentence_ready, brain.local_line, brain.reply_finished, brain.no_reply):
            signal.connect(cue.cancel)
        brain.no_reply.connect(tts.end_speech)  # a clip may have started "speaking": always release the mic
        overlay.active_changed.connect(brain.warm_up)   # wake the brain's connection when I summon Q (only if it has been idle)
        brain.tool_started.connect(cue.on_tool_started)   # bound QObject method: runs safely on main thread
        # Spoken confirmation: a risky tool blocks the brain's thread while Q asks out loud (tts.speak) and my next
        # turn goes to the gate instead of the brain. The island shows the question as a chip.
        brain.confirm_fn = gate.request
        draft_tool.confirm_fn = gate.request               # Phase 4: require spoken confirmation after audit + subprocess tests
        look_screen.listening = lambda: island.listening   # hard gate: no screen capture while Q is paused
        read_window.listening = lambda: island.listening   # hard gate: no window reading and no clicks while Q is paused
        read_file.listening = lambda: island.listening     # hard gate: no local file/log reading while Q is paused
        scrape_page.listening = lambda: island.listening   # hard gate: no scraping while Q is paused (click_element uses this flag too)
        turns.interceptor = gate.try_answer
        turns.short_answer_mode = gate.waiting_for_answer
        gate.speak_requested.connect(tts.speak)
        gate.silent_check = lambda name: True if island.hands_mode else tools.is_silent(name)   # silent in Eyes & Hands too
        # Sounds for the click flow: asking, my answer, the click, the result. (These slots run on whichever thread
        # emits; SfxPlayer.play is thread-safe.) The thinking clip must not fire while Q waits for my yes.
        def on_ask(name: str, summary: str) -> None:
            cue.cancel()                   # no thinking clip while Q waits for my yes
            tts.end_speech()               # a clip that already started muted the mic; this queues the marker that un-mutes it
            print(f"[confirm] asked: {summary!r} | mic muted: {mic._muted}")
            sfx.play("ask")

        gate.pending_started.connect(on_ask)
        island.confirm_clicked.connect(gate.respond)       # green tick / red cross blobs beside the island
        gate.resolved.connect(lambda name, outcome: sfx.play("approved") if outcome == "approved"
                              else (None if outcome == "cancelled" else sfx.play("no")))

        def on_tool_sound(name: str, result: str) -> None:
            if not tools.is_silent(name):
                return                                     # tools with a voice report in words
            head = result.lstrip().lower()
            if head.startswith("cancelled"):
                return                                     # the "no" sound already played
            if head.startswith(("refused", "failed", "error")):
                sfx.play("error")
            elif tools.is_terminal(name):
                sfx.play("done", delay=0.12)                   # the click sound itself plays at the cursor's landing (click_element.run)

        brain.tool_finished.connect(on_tool_sound)
        tts.speaking_changed.connect(gate.on_speaking_changed)

        from PySide6.QtCore import QObject, Signal

        dock_state = {"active": False, "speak": False, "chimed": False}

        def _dock_idle_status() -> str:
            if not island.listening:
                return "Paused"
            if island.hands_mode:
                return "Hands"
            return "Ready"

        class _ReplyRouter(QObject):
            """Bound QObject slots so brain signals always run on the main GUI thread."""
            def on_sentence(self, text: str) -> None:
                if dock_state["active"]:
                    if not dock_state["chimed"]:
                        dock_state["chimed"] = True
                        sfx.play("done")
                    dock.begin_q_reply(text)
                    if dock_state["speak"]:
                        tts.speak_more(text)
                elif island.hands_mode:                    # Eyes & Hands: silent card reply (no TTS, no credits)
                    island.append_reply(text)
                else:
                    tts.speak_more(text)

            def on_local_line(self, text: str) -> None:
                if dock_state["active"]:
                    if not dock_state["chimed"]:
                        dock_state["chimed"] = True
                        sfx.play("done")
                    dock.begin_q_reply(text)
                    if dock_state["speak"]:
                        tts.speak_local_more(text)
                elif island.hands_mode:
                    island.append_reply(text)
                elif text == FALLBACK_LINE and tts.play_fallback():
                    island.append_reply(text)
                else:
                    tts.speak_local_more(text)

            def on_reply_finished(self) -> None:
                if dock_state["active"]:
                    dock.finish_q_reply()
                    dock.set_status(_dock_idle_status())
                    cue.muted = island.hands_mode
                    if dock_state["speak"]:
                        tts.end_speech()
                    dock_state["active"] = False
                    dock_state["speak"] = False
                    dock_state["chimed"] = False
                    return
                if island.hands_mode:                      # Eyes & Hands: chime when the card answer is done
                    sfx.play("done")
                    island.hide_island()
                tts.end_speech()

            def on_no_reply(self) -> None:
                if dock_state["active"]:
                    dock.finish_q_reply()
                    dock.set_status(_dock_idle_status())
                    cue.muted = island.hands_mode
                    dock_state["active"] = False
                    dock_state["speak"] = False
                    dock_state["chimed"] = False

        router = _ReplyRouter(app)
        brain.turn_started.connect(ghost.begin_turn)
        brain.sentence_ready.connect(router.on_sentence)
        brain.local_line.connect(router.on_local_line)     # canned lines are always spoken by Kokoro (silent in Hands mode)
        brain.reply_finished.connect(ghost.end_turn)
        brain.no_reply.connect(ghost.end_turn)
        brain.reply_finished.connect(router.on_reply_finished)
        brain.no_reply.connect(router.on_no_reply)

        class _ActionNotifier(QObject):
            done = Signal(str, str)  # (kind, message)
        action_notifier = _ActionNotifier(app)

        def _on_action_done(kind: str, msg: str) -> None:
            sfx.play("done")
            dock.begin_q_reply(msg)
            dock.finish_q_reply()
            dock.set_status(_dock_idle_status())
            if kind == "gcal":
                dock._gcal_panel.refresh(interactive=False, force=True)

        action_notifier.done.connect(_on_action_done)

        def on_dock_message(text: str, jpeg) -> None:
            # Structured Google Calendar booking (creates real event)
            if text.startswith("Calendar booking request:"):
                raw_req = text.split(":", 1)[1].strip()
                dock.set_status("Booking...")
                def _book_worker() -> None:
                    try:
                        from gcal_actions import book_calendar_nl
                        res_msg = book_calendar_nl(raw_req)
                    except Exception as exc:
                        res_msg = f"Calendar booking failed: {exc}"
                    action_notifier.done.emit("gcal", res_msg)
                threading.Thread(target=_book_worker, daemon=True).start()
                return

            # Structured Gmail Draft creation (saves to Drafts, NEVER auto-sends)
            if text.startswith("Draft a NEW Gmail email") or text.startswith("Draft a Gmail reply"):
                dock.set_status("Drafting...")
                def _draft_worker() -> None:
                    try:
                        from gcal_actions import draft_gmail_nl
                        res_msg = draft_gmail_nl(text)
                    except Exception as exc:
                        res_msg = f"Draft failed: {exc}"
                    action_notifier.done.emit("gmail", res_msg)
                threading.Thread(target=_draft_worker, daemon=True).start()
                return

            if jpeg is not None:
                brain.attach_image(jpeg)
            dock_state["active"] = True
            dock_state["speak"] = dock.voice_replies
            dock_state["chimed"] = False
            cue.muted = True if not dock.voice_replies else island.hands_mode
            dock.set_status("Thinking")
            if dock.voice_replies:
                tts.warm_up()
            brain.ask(text)

        dock.message_submitted.connect(on_dock_message)
        dock.on_clear_history = brain.clear_history

        dock_hands_toggle = {"from_dock": False}

        def on_hands_mode_changed(on: bool) -> None:
            brain.hands_mode = on
            cue.muted = on
            cue.cancel()
            dock.set_hands_state(on)
            dock.set_status(_dock_idle_status())
            if not dock_hands_toggle["from_dock"]:
                overlay.spin_roundabout(1 if on else -1)   # island hold gets the aurora spin; dock pill uses gradient only

        def on_dock_hands_toggled(on: bool) -> None:
            dock_hands_toggle["from_dock"] = True
            try:
                island.set_hands_mode(on)
            finally:
                dock_hands_toggle["from_dock"] = False

        island.hands_mode_changed.connect(on_hands_mode_changed)
        dock.hands_toggled.connect(on_dock_hands_toggled)
    else:
        print("[brain] no LLM provider configured in .env, falling back to the echo bot")
        stt.transcript_ready.connect(tts.speak)   # echo bot: Q repeats what it heard
        dock.message_submitted.connect(lambda text, jpeg: dock.add_command("/brain", "No LLM provider configured in .env (echo bot mode)."))
        dock.hands_toggled.connect(island.set_hands_mode)

    # Q's voice: the glow follows what it says, and the mic is muted while
    # it talks so it doesn't hear itself (half-duplex).
    tts.level_changed.connect(overlay.set_level)
    tts.speaking_changed.connect(mic.set_muted)
    state = load_state()               # small JSON file that survives between runs

    def greet_once_a_day() -> None:
        """The first summon of each calendar day plays today's greeting: a clip in Q's voice (data/clips/<weekday>_1.wav,
        made by make_greetings.py), played from disk, so it is instant and free. Until those clips exist, the very first
        summon ever still gets the old Kokoro line."""
        today = datetime.date.today().isoformat()
        if state.get("greeted_on") == today:
            return                                         # already greeted today
        category = todays_greeting_category()
        if tts.play_greeting(category):
            state["greeted_on"] = today
            state["greeted"] = True
            welcome = _greeting_text(category)
            if welcome:
                QTimer.singleShot(0, lambda t=welcome: island.show_welcome(t))   # after island.on_active_changed(True)
        elif not state.get("greeted"):
            tts.speak_local(GREETING)                      # no clips yet: the old line, once ever (costs nothing)
            state["greeted"] = True
        else:
            return                                         # no clip for today yet: stay quiet, try again next summon
        save_state(state)

    def on_active_changed(active: bool) -> None:
        if not active:
            dictation.set_active(False)    # dismissed while dictating: stop typing
            if ptt is not None:
                ptt.set_enabled(False)     # ...and drop a recording in progress
            ghost.cancel()                 # ...and a cursor in flight (no click then)
            if turns is not None:
                turns.suspended = False
            if brain is not None:
                brain.hands_mode = False
                cue.muted = False
                turns.cancel()         # dismissed: forget a half-finished turn
                cue.cancel()           # dismissed: no thinking clip
                brain.cancel()         # dismissed: stop the reply being written, too
                gate.cancel("I dismissed Q")   # ...and any question still waiting for my yes
            tts.cancel()               # dismissed: stop talking immediately
        else:
            greet_once_a_day()

    overlay.active_changed.connect(lambda active: sfx.play("summon") if active else None)   # summoned: the wake sound (nothing on dismiss)
    overlay.active_changed.connect(on_active_changed)

    # Pause / Resume lives inside the island. Paused = Q stops hearing, the waves go quiet and anything in flight
    # stops, so I can take over mid-conversation. Every summon starts as "listening" again.
    overlay.active_changed.connect(toast.on_active_changed)

    overlay_active = [False]
    circle_muted = [False]                 # True while Circle-to-search is open so Q does not listen

    def _track_overlay_active(active: bool) -> None:
        overlay_active[0] = bool(active)

    overlay.active_changed.connect(_track_overlay_active)

    def _sync_audio_gates() -> None:
        if circle_muted[0]:
            mic.set_active(False)
            vad.set_active(False)
            return
        on = overlay_active[0]
        mic.set_active(on and (island.listening or island.dictating))
        vad.set_active(on and (island.listening or (island.dictating and not PUSH_TO_TALK)))

    def on_listening_changed(listening: bool) -> None:
        if not listening:
            ghost.cancel()                                     # paused mid-flight: the click is not pressed
        _sync_audio_gates()                                    # paused or circling = mic and VAD stop completely
        overlay.set_dimmed(not listening)  # ...and the glow goes quiet
        if not listening:
            if brain is not None:
                turns.cancel()             # forget a half-finished turn
                cue.cancel()
                brain.cancel()             # stop the reply being written
                gate.cancel("I paused Q")  # ...and any question still waiting for my yes
            tts.cancel()                   # stop talking immediately

    island.listening_changed.connect(on_listening_changed)

    # Dictation (the island's third button): Q is paused, but the mic, the VAD and Whisper stay on, and every finished
    # utterance is typed into whatever text box has focus. The brain never sees those transcripts.
    def on_dictation_changed(on: bool) -> None:
        if turns is not None:
            turns.suspended = on or circle_muted[0]
        _sync_audio_gates()

    island.dictation_changed.connect(dictation.set_active)
    island.dictation_changed.connect(on_dictation_changed)
    stt.transcript_ready.connect(dictation.on_transcript)
    if ptt is not None:
        island.dictation_changed.connect(ptt.set_enabled)
        ptt.held_changed.connect(island.set_dictation_held)
        ptt.held_changed.connect(lambda held: sfx.play("ptt_down") if held else None)   # the key was detected: a soft tap

    # Circle to search: the island's second button opens the drawing overlay. The island is raised above it (so it is
    # not dimmed), shows the hint in its card, and folds the hint away the moment I start drawing.
    class _CircleSaveBridge(QObject):
        saved = Signal(int, str)
        failed = Signal(int, str)

    circle_save_bridge = _CircleSaveBridge()
    circle_epoch = [0]
    circle_seq = [0]
    circle_has_box = [False]               # True once the first loop completes (switches Full Screen -> Save once)
    pending_crop = [None]                  # (seq, lossless PIL crop) held for the "Save" mitosis pill
    circle_full_shot = [None]              # pre-dim full-screen PIL copy while Circle-to-search is open
    circle_saving_full = [False]           # True while cancelling overlay because user clicked "Full Screen"

    def _drop_pending_crop(*_) -> None:
        pending_crop[0] = None

    def _circle_accent_hex() -> str:
        ar, ag, ab = theme.color("accent")
        return f"#{ar:02x}{ag:02x}{ab:02x}"

    def _save_image_async(seq: int, img, label: str) -> None:
        def _save_worker() -> None:
            try:
                out_path = vision.save_crop_png(img)
            except Exception as exc:
                circle_save_bridge.failed.emit(seq, repr(exc))
                return
            circle_save_bridge.saved.emit(seq, str(out_path))

        threading.Thread(target=_save_worker, name=f"circle-save-{label}", daemon=True).start()

    def _on_crop_saved(seq: int, path_str: str) -> None:
        print(f"[circle] saved screenshot: {path_str}")
        sfx.play("done")
        if seq == circle_seq[0]:
            circle_pill.set_status_pill("Saved", "#7EF2A6", duration_s=2.2)

    def _on_crop_save_failed(seq: int, err: str) -> None:
        print(f"[circle] could not save screenshot: {err}")
        sfx.play("error")
        if seq == circle_seq[0]:
            circle_pill.set_status_pill("Save failed", "#FF6161", duration_s=2.6)

    circle_save_bridge.saved.connect(_on_crop_saved)
    circle_save_bridge.failed.connect(_on_crop_save_failed)
    circle_pill.action_dismissed.connect(_drop_pending_crop)

    def _save_pending_crop() -> None:
        item = pending_crop[0]
        pending_crop[0] = None
        if item is None:
            return
        seq, img = item
        circle.dismiss(keep_crop=True)     # fade out live box; crop remains queued for Q
        _save_image_async(seq, img, "crop")

    def _save_full_screen() -> None:
        full_img = circle_full_shot[0]
        circle_full_shot[0] = None
        pending_crop[0] = None
        if full_img is None:
            circle_pill.dismiss()
            return
        circle_seq[0] += 1
        seq = circle_seq[0]
        circle_saving_full[0] = True
        circle.cancel()
        _save_image_async(seq, full_img, "full")

    def _mute_for_circle() -> None:
        circle_muted[0] = True
        if turns is not None:
            turns.suspended = True
            turns.cancel()
        _sync_audio_gates()

    def _resume_after_circle(*_) -> None:
        if not circle_muted[0]:
            return
        circle_muted[0] = False
        if turns is not None:
            turns.suspended = island.dictating
        _sync_audio_gates()

    def _on_circle_interaction(busy: bool) -> None:
        if busy:
            _mute_for_circle()
        else:
            _resume_after_circle()         # box settled -> Q wakes up immediately (zero Enter / double-click)

    def start_circle() -> None:
        if not island.listening or circle.active:
            return
        _drop_pending_crop()
        circle_full_shot[0] = None
        circle_saving_full[0] = False
        circle_has_box[0] = False
        circle_pill.dismiss()
        _mute_for_circle()                 # stop mic/VAD & drop partial speech before the overlay opens
        circle.begin()                     # screenshot first, then the dim layer...
        shot = getattr(circle, "_shot", None)
        circle_full_shot[0] = shot.copy() if shot is not None else None
        island.begin_circle()              # ...then the island (raised above the overlay) shows the hint
        circle_pill.start_action(          # mitosis split right away with "Full Screen" above the dim overlay
            "Full Screen",
            _save_full_screen,
            timeout_s=0.0,
            accent=_circle_accent_hex(),
            icon="fullscreen",
        )
        circle_pill.raise_()
        island.raise_()
        sfx.play("circle")                 # the sparkle when circle to search starts (not when the circle is sent)

    def _on_circle_closed(keep_crop: bool) -> None:
        circle_full_shot[0] = None
        circle_has_box[0] = False
        _resume_after_circle()
        if keep_crop:
            if circle_pill._mode == "action" and circle_pill._action_cb is not None:
                circle_pill.update_action("Save", _save_pending_crop, timeout_s=15.0, icon="save")
            return                         # voice / click outside / Save: keep crop queued & let pill show Saved/countdown
        if circle_saving_full[0]:
            circle_saving_full[0] = False  # keep pill open so "Saved" status displays
            return
        circle_epoch[0] += 1
        _drop_pending_crop()
        if brain is not None:
            brain.clear_image()
        circle_pill.dismiss()

    def _bump_circle_epoch(active: bool = False) -> None:
        if not active:
            circle_epoch[0] += 1
            _drop_pending_crop()
            circle_full_shot[0] = None
            circle_saving_full[0] = False
            circle_has_box[0] = False
            circle_pill.dismiss()
            if brain is not None:
                brain.clear_image()

    def _on_circle_box_updated(box, shot) -> None:
        # Fires on loop release AND on every resize/move release: immediately updates both Q's queued crop
        # and what "Save" writes (zero API calls until the user speaks).
        circle_full_shot[0] = None
        circle_saving_full[0] = False
        first_box = not circle_has_box[0]
        circle_has_box[0] = True
        circle_seq[0] += 1
        seq = circle_seq[0]
        epoch = circle_epoch[0]
        try:
            raw_crop = shot.crop(box)
        except Exception as exc:
            print(f"[circle] could not keep the crop: {exc!r}")
            circle_pill.dismiss()
            return
        pending_crop[0] = (seq, raw_crop)

        if brain is not None:
            def _crop_worker() -> None:
                try:
                    jpeg = vision._to_jpeg(raw_crop, vision.MAX_WIDTH)
                except Exception as exc:
                    print(f"[circle] could not encode the crop: {exc!r}")
                    return
                if island.listening and epoch == circle_epoch[0] and seq == circle_seq[0]:
                    brain.attach_image(jpeg)

            threading.Thread(target=_crop_worker, name="circle-crop", daemon=True).start()
            if first_box:
                island.show_notice("Circled. Ask away.")

        if first_box:
            circle_pill.update_action(
                "Save",
                _save_pending_crop,
                timeout_s=0.0,             # stays ready while live box is open (dismissed on cancel/save/speech-end)
                accent=_circle_accent_hex(),
                icon="save",
            )
            circle_pill.raise_()
            island.raise_()
        else:
            circle_pill.update_action(
                "Save",
                _save_pending_crop,
                timeout_s=0.0,
                accent=_circle_accent_hex(),
                icon="save",
            )

    def _on_speech_started_close_circle(*_) -> None:
        if circle.in_adjust:
            circle.dismiss(keep_crop=True)  # talking closes the live box automatically (zero Enter/double-click!)
            circle_pill.dismiss()

    island.circle_requested.connect(start_circle)
    circle.drawing_started.connect(island.collapse_hint)
    circle.interaction_changed.connect(_on_circle_interaction)
    circle.cancelled.connect(island.end_circle)
    circle.drawn.connect(island.end_circle)
    circle.box_updated.connect(_on_circle_box_updated)     # after island.end_circle (connected above)
    circle.closed.connect(_on_circle_closed)
    vad.speech_started.connect(_on_speech_started_close_circle)
    overlay.active_changed.connect(_bump_circle_epoch)     # dismissing Q drops it
    island.listening_changed.connect(_bump_circle_epoch)   # so does pausing it
    overlay.active_changed.connect(lambda active: None if active else (circle.cancel(), _resume_after_circle()))
    island.listening_changed.connect(lambda on: None if on else (circle.cancel(), _resume_after_circle()))
    if brain is not None:
        brain.sources_ready.connect(here.on_sources)       # the link Q found: held until the 'here' clip starts playing
        here.show_requested.connect(toast.show_sources)    # ...then the toast sweeps in, in sync with the voice
        tts.clip_started.connect(here.on_clip_started)
        turns.turn_ready.connect(here.discard)             # a new turn: old held links are stale
        overlay.active_changed.connect(lambda active: None if active else here.discard())
        island.listening_changed.connect(lambda on: None if on else here.discard())

    # Status island: shows what Q is doing (Listening / Thinking / Speaking).
    vad.speech_started.connect(island.show_listening)
    vad.speech_ended.connect(island.show_thinking)
    vad.speech_dropped.connect(island.hide_island)
    stt.no_transcript.connect(island.hide_island)
    if brain is not None:
        brain.no_reply.connect(island.hide_island)
        # The expanded card: my words, Q's reply and a chip per tool. The reply follows the VOICE (each sentence
        # fades in when its audio starts playing), not the brain, which writes the whole reply seconds before the
        # voice has said it.
        turns.turn_ready.connect(island.begin_exchange)
        tts.sentence_started.connect(island.append_reply)
        brain.tool_started.connect(island.on_tool_started)
        brain.tool_finished.connect(island.on_tool_finished)

        def _on_google_tool_finished(name: str, result: str) -> None:
            if name in ("add_task", "add_event", "delete_item") and not result.startswith(("Failed", "Refused", "Error", "Cancelled")):
                dock._gcal_panel.refresh(interactive=False, force=True)

        brain.tool_finished.connect(_on_google_tool_finished)
        brain.model_changed.connect(lambda lbl: setattr(island, "model_text", lbl))
        dock.llm_provider_changed.connect(lambda _lbl: brain.reload_backend())
        gate.pending_started.connect(island.on_confirm_started)   # the amber "Your call" chip
        gate.resolved.connect(island.on_confirm_resolved)
    tts.speaking_changed.connect(island.on_speaking_changed)
    tts.notice.connect(island.show_notice)
    overlay.active_changed.connect(island.on_active_changed)
    mic.level_changed.connect(island.set_level)
    tts.level_changed.connect(island.set_level)

    # Pipeline events for the island's [hitch] log lines (what was happening when a frame came late). The slot only
    # stores a label and a time, so a DirectConnection (runs on the emitting thread, stamped at the exact moment) is safe.
    for signal, label in ((vad.speech_started, "speech_started"), (vad.speech_ended, "speech_ended (Whisper starts)"),
                          (stt.transcript_ready, "transcript (Whisper done)"),
                          (tts.sentence_started, "voice sentence"), (tts.speaking_changed, "speaking_changed")):
        signal.connect(functools.partial(island.note, label), Qt.ConnectionType.DirectConnection)

    def on_dock_command(raw: str) -> None:
        parts = raw.strip().split(None, 1)
        cmd = parts[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""
        if cmd in ("/help", "/?"):
            dock.add_command("/help", (
                "/hands [on|off]   toggle Eyes & Hands\n"
                "/pause | /resume  pause or resume mic & VAD\n"
                "/voice [on|off]   speak dock replies aloud\n"
                "/say <text>       speak text verbatim (Kokoro)\n"
                "/timer 5m [label] start/pause/stop split-pill timer\n"
                "/notes            toggle floating Q-Notes card\n"
                "/mem [forget x]   list or forget saved facts\n"
                "/cost             OpenAI spend + ElevenLabs credits\n"
                "/season <name>    auto|winter|summer|monsoon|autumn\n"
                "/debug            open live console tab\n"
                "/clear [all]      clear feed (all = +brain history)\n"
                "/quit             exit Q cleanly"
            ))
        elif cmd == "/hands":
            want = (not island.hands_mode) if not arg else arg.lower() in ("on", "1", "true", "yes")
            island.set_hands_mode(want)
            dock.set_hands_state(island.hands_mode)
            dock.add_command(cmd, f"Eyes & Hands {'ON' if island.hands_mode else 'OFF'}.")
        elif cmd == "/pause":
            island._set_listening(False)
            dock.set_status("Paused")
            dock.add_command(cmd, "Mic & VAD paused.")
        elif cmd == "/resume":
            island._set_listening(True)
            dock.set_status("Hands" if island.hands_mode else "Ready")
            dock.add_command(cmd, "Mic & VAD resumed.")
        elif cmd == "/voice":
            want = (not dock.voice_replies) if not arg else arg.lower() in ("on", "1", "true", "yes")
            dock.set_voice_state(want)
            dock.add_command(cmd, f"Dock replies: {'spoken (TTS)' if want else 'silent + done SFX'}.")
        elif cmd == "/say":
            if not arg:
                dock.add_command(cmd, "Usage: /say <text>")
            else:
                tts.speak_local(arg)
                dock.add_command(cmd, f"Speaking: {arg}")
        elif cmd == "/mem":
            if brain is None:
                dock.add_command(cmd, "Memory unavailable (echo bot mode).")
            elif arg.lower().startswith("forget "):
                removed = brain.forget_fact(arg[7:].strip())
                dock.add_command(cmd, f"Forgot: {removed}" if removed else "No matching fact found.")
            else:
                facts = brain.list_facts()
                if not facts:
                    dock.add_command(cmd, "No saved facts yet.")
                else:
                    lines = [f"- {f.get('text', '')}" for f in facts]
                    dock.add_command(cmd, f"{len(facts)} fact(s):\n" + "\n".join(lines))
        elif cmd == "/cost":
            openai_costs.refresh_async()
            s = openai_costs.snapshot()
            oa_s = "—" if s["spent_month"] is None else f"${s['spent_month']:.2f}"
            oa_b = "n/a" if s["balance"] is None else f"~${s['balance']:.2f}"
            from text_feed import _read_eleven_credits
            el_used, el_cap = _read_eleven_credits()
            el_s = "n/a" if el_used is None else f"{int(el_cap - el_used):,} left ({int(el_used):,}/{int(el_cap):,})"
            dock.add_command(cmd, f"OpenAI: {oa_s} spent · {oa_b} left\nElevenLabs: {el_s}")
        elif cmd == "/season":
            val = arg.lower() or "auto"
            if val not in ("auto", "winter", "summer", "monsoon", "autumn"):
                dock.add_command(cmd, "Usage: /season auto|winter|summer|monsoon|autumn")
            else:
                dock.set_season_override(val, emit=True)
                dock.add_command(cmd, f"Pull-lip season set to {val}.")
        elif cmd == "/notes":
            _summon_notes_from_dock()
        elif cmd == "/debug":
            dock.show_debug_tab()
        elif cmd == "/timer":
            low = arg.lower()
            if not arg:
                dock.add_command(cmd, f"{split_pill.summary()}\nUsage: /timer 5m [label] | pause | resume | stop")
            elif low in ("stop", "cancel", "clear", "off"):
                split_pill.dismiss()
                dock.add_command(cmd, "Timer dismissed.")
            elif low in ("pause", "resume", "toggle"):
                p = split_pill.pause_toggle()
                dock.add_command(cmd, f"Timer {'paused' if p else 'resumed'}.")
            else:
                secs, lbl = parse_timer_spec(arg)
                if secs <= 0:
                    dock.add_command(cmd, "Couldn't read duration. Try: /timer 5m, /timer 25m Study, /timer 90s")
                else:
                    split_pill.start_timer(secs, lbl)
                    dock.add_command(cmd, f"Started timer: {split_pill.summary()}")
        elif cmd == "/clear":
            dock.clear_feed()
            if arg.lower() == "all" and brain is not None:
                brain.clear_history()
                dock.add_command("/clear all", "Feed and brain history cleared.")
        elif cmd == "/quit":
            dock.add_command(cmd, "Exiting Q...")
            QTimer.singleShot(120, app.quit)
        else:
            dock.add_command(cmd, f"Unknown command. Try /help")

    dock.command_submitted.connect(on_dock_command)
    island.listening_changed.connect(lambda on: dock.set_status("Paused" if not on else ("Hands" if island.hands_mode else "Ready")))

    # ---- Schedule reminder watcher (Google Calendar events & timed Tasks -> LinkToast) ----
    # Timers (/timer) stay on the pulsing split_pill — zero toast notifications for timers.
    _notified_schedule: set[str] = set()

    def _open_gcal_from_toast() -> None:
        dock.open_dock()
        if hasattr(dock, "_open_app"):
            dock._open_app("gcal")
        elif hasattr(dock, "_gcal_panel"):
            dock._gcal_panel.refresh(interactive=False, force=False)

    def _check_schedule_reminders() -> None:
        if not getattr(dock, "schedule_reminders", True):
            return
        panel = getattr(dock, "_gcal_panel", None)
        if panel is None:
            return
        import datetime as _dt
        from google_panels import parse_task_sort_time
        now = _dt.datetime.now().astimezone()
        today = now.date()

        # Calendar events (fire once when 0..120s past start)
        for ev in list(getattr(panel, "_events", [])):
            eid = f"ev:{ev.get('id', '')}"
            if not ev.get("id") or eid in _notified_schedule:
                continue
            start_raw = ev.get("start", {}).get("dateTime", "")
            if not start_raw or "T" not in start_raw:
                continue
            try:
                sdt = _dt.datetime.fromisoformat(start_raw.replace("Z", "+00:00")).astimezone()
            except ValueError:
                continue
            delta_s = (now - sdt).total_seconds()
            if 0.0 <= delta_s <= 120.0:
                _notified_schedule.add(eid)
                toast.show_reminder(
                    str(ev.get("summary") or "Calendar Event"),
                    f"EVENT  ·  {sdt.strftime('%I:%M %p').lstrip('0')}",
                    on_click=_open_gcal_from_toast,
                )

        # Timed Google Tasks due today (fire once when 0..120s past scheduled HH:MM)
        for tk in list(getattr(panel, "_tasks", [])):
            tid = f"tk:{tk.get('id', '')}"
            if not tk.get("id") or tid in _notified_schedule:
                continue
            due_raw = str(tk.get("due") or "")
            if due_raw:
                try:
                    due_date = _dt.date.fromisoformat(due_raw[:10])
                    if due_date != today:
                        continue
                except ValueError:
                    pass
            has_time, tm, tlabel = parse_task_sort_time(tk)
            if not has_time:
                continue
            tdt = _dt.datetime.combine(today, tm).astimezone()
            delta_s = (now - tdt).total_seconds()
            if 0.0 <= delta_s <= 120.0:
                _notified_schedule.add(tid)
                toast.show_reminder(
                    str(tk.get("title") or "Task"),
                    f"TASK  ·  {tlabel}",
                    on_click=_open_gcal_from_toast,
                )

    def _prime_schedule_cache() -> None:
        from google_panels import TOKEN_FILE
        panel = getattr(dock, "_gcal_panel", None)
        if panel is not None and TOKEN_FILE.exists():
            panel.refresh(interactive=False, force=False)

    reminder_timer = QTimer(app)
    reminder_timer.setInterval(30_000)
    reminder_timer.timeout.connect(_check_schedule_reminders)
    reminder_timer.start()
    QTimer.singleShot(8_000, _prime_schedule_cache)

    hotkeys = HotkeyListener(TOGGLE_HOTKEY, QUIT_HOTKEY)
    hotkeys.toggle_requested.connect(overlay.toggle)
    hotkeys.quit_requested.connect(app.quit)

    app.aboutToQuit.connect(lip_ctrl.stop)
    app.aboutToQuit.connect(split_pill.close)
    app.aboutToQuit.connect(circle_pill.close)
    app.aboutToQuit.connect(dock.close)
    app.aboutToQuit.connect(notes_win.save_now)
    app.aboutToQuit.connect(notes_win.close)
    app.aboutToQuit.connect(audio_watcher.stop)
    app.aboutToQuit.connect(mic.stop)
    app.aboutToQuit.connect(sfx.stop)
    app.aboutToQuit.connect(vad.stop)
    app.aboutToQuit.connect(stt.stop)
    app.aboutToQuit.connect(tts.stop)
    if brain is not None:
        app.aboutToQuit.connect(gate.cancel)   # release a brain thread that is waiting for my yes
        app.aboutToQuit.connect(brain.stop)
    app.aboutToQuit.connect(hotkeys.stop)
    if ptt is not None:
        app.aboutToQuit.connect(ptt.stop)

    island.enable_welcome(True)            # dismiss returns to the liquid-glass greeting pill; Ctrl+Alt+Q quits it all
    island.enter_welcome()                 # show immediately on startup so I know Q is running (no Aurora, no mic)

    # Stagger heavy CUDA model load until after the welcome pill finishes animating in (mic is off during welcome).
    # Prevents ORT CUDA init from freezing the intro animation or starving Kokoro's fast ~1.1s CPU load.
    _stt_started = [False]
    def _start_stt() -> None:
        if not _stt_started[0]:
            _stt_started[0] = True
            stt.start()
    QTimer.singleShot(1200, _start_stt)
    tts.start()                            # Kokoro (CPU, ~1.1s) loads cleanly first without contention
    if brain is not None:
        brain.start()                      # ...and the API client
    hotkeys.start()
    lip_ctrl.start()
    audio_watcher.start()
    if ptt is not None:
        ptt.start()

    sys.exit(app.exec())


if __name__ == "__main__":
    _setup_silent_log()
    main()
