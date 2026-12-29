"""Text-to-speech: ElevenLabs (cloud, expressive) first, Kokoro (local, free) as the fallback.

speak(text) queues text. The worker splits it into sentences and speaks each one with
ElevenLabs, streaming the audio in while it is still being generated. If ElevenLabs is not
available (out of credits, over the monthly cap, offline, bad key) the sentence is spoken by
Kokoro instead, with every [audio tag] removed so it never reads them aloud. Either way the
audio is cut into small blocks; the sound card callback plays them and measures the loudness
of the exact block it is playing, so the aurora moves in sync with the voice.
"""

import math
import os
import queue
import re
import threading
import time
import urllib.request
from pathlib import Path

import numpy as np
import sounddevice as sd
from kokoro_onnx import Kokoro
from PySide6.QtCore import QObject, Signal

from tts_eleven import MONTHLY_CREDIT_CAP, WARM_AFTER_IDLE_S, ElevenVoice, VoiceError
from clips import ClipLibrary

# Model files live inside the project (D:), never on C:.
MODEL_DIR = Path(__file__).parent / "models" / "kokoro"
RELEASE_URL = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
MODEL_FILE = "kokoro-v1.0.onnx"     # ~310 MB
VOICES_FILE = "voices-v1.0.bin"     # ~27 MB

# ---- Tunables: play with these ------------------------------------------
# A single voice name ("am_michael") or a blend {voice: weight}. Weights are normalized to add up to 1.
VOICE = {"am_michael": 0.7, "am_onyx": 0.3}
LANG = "en-us"
SPEED = 1.0              # 1.0 = normal; try 0.9 to 1.1
OUT_DEVICE = None        # None = default speakers
OUT_RATE = 24_000        # Kokoro and ElevenLabs (pcm_24000) both produce 24 kHz audio
OUT_BLOCK = 1024         # samples per playback block: 1024 / 24000 = ~43 ms
OUT_DB_FLOOR = -50.0     # TTS audio is much "hotter" than a mic signal,
OUT_DB_CEIL = -14.0      # so it needs its own loudness range for the glow
MAX_SENTENCE_CHARS = 50  # (Kokoro only) sentences longer than this get split into clauses
MIN_CHUNK_CHARS = 25     # (Kokoro only) never make a chunk shorter than this
END_PAD_S = 0.3          # silence queued after a reply: its tail finishes playing before the mic un-mutes
GREETING_LEAD_IN_S = 0.4  # silence before a greeting clip: the headset's output wakes up late and ate the first syllable
CLIP_LEAD_IN_S = 0.45    # silence queued before every reaction clip (thinking / here / fallback): same trick as the greeting, so the headset never eats the first syllable
BACKOFF_S = 300          # after 3 ElevenLabs failures in a row, leave it alone this long (Kokoro meanwhile)
# --------------------------------------------------------------------------

TAG_RE = re.compile(r"\[[^\]]*\]")


def ensure_model_files() -> None:
    """Download the model files once. Writes to a .part file first, so an
    interrupted download never leaves a half-broken model behind."""
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    for name in (MODEL_FILE, VOICES_FILE):
        path = MODEL_DIR / name
        if path.exists():
            continue
        print(f"[tts] downloading {name} (one-time, can take a few minutes)...")
        part = path.with_name(name + ".part")
        urllib.request.urlretrieve(RELEASE_URL + name, part)
        part.replace(path)


def strip_tags(text: str) -> str:
    """Remove [audio tags] so Kokoro never says 'bracket laughing bracket'."""
    return re.sub(r"\s{2,}", " ", TAG_RE.sub("", text)).strip()


def split_sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+", text.strip())
    return [p for p in parts if p]


def split_clauses(sentence: str) -> list[str]:
    """Break one long sentence into speakable chunks, so the first audio can start sooner.
    Cuts at commas/semicolons/colons, or just before and/but/because/so/which.
    Pieces are glued back together until each chunk is at least MIN_CHUNK_CHARS long."""
    if len(sentence) <= MAX_SENTENCE_CHARS:
        return [sentence]               # short enough: speak it whole
    pieces = re.split(r"(?<=[,;:])\s+|\s+(?=(?:and|but|because|so|which)\b)", sentence)
    chunks: list[str] = []
    current = ""
    for piece in pieces:
        current = f"{current} {piece}".strip()
        if len(current) >= MIN_CHUNK_CHARS:
            chunks.append(current)
            current = ""
    if current:                         # a short leftover at the end
        if chunks:
            chunks[-1] += " " + current  # glue it onto the last chunk
        else:
            chunks.append(current)
    return chunks


def split_for_speech(text: str) -> list[str]:
    """Sentences first, then long sentences into clauses (the Kokoro way)."""
    chunks: list[str] = []
    for s in split_sentences(text):
        chunks.extend(split_clauses(s))
    return chunks


class _Mark:
    """A marker in the playback queue (no audio): 'the first audio of this sentence comes next'. The sound-card
    callback reports it when it reaches it, so the island's text follows what is HEARD, not what the brain has
    written (the brain finishes a whole reply seconds before the voice has said it)."""

    __slots__ = ("text", "clip", "t")

    def __init__(self, text: str, clip: bool = False) -> None:
        self.t = time.perf_counter()   # when it was queued (the [card] log compares it with when it was heard)
        self.text = text               # the sentence, or (clip=True) the clip's category
        self.clip = clip               # True: a pre-recorded clip starts here (reported as clip_started)


class _ClipJob:
    """A pre-recorded clip whose START is reported to the main thread (used for the 'here' clip after a search)."""

    __slots__ = ("samples", "category")

    def __init__(self, samples, category: str) -> None:
        self.samples = samples
        self.category = category


def _out_level(rms: float) -> float:
    db = 20 * math.log10(rms + 1e-9)
    return max(0.0, min(1.0, (db - OUT_DB_FLOOR) / (OUT_DB_CEIL - OUT_DB_FLOOR)))


def _drain(q: queue.Queue) -> None:
    try:
        while True:
            q.get_nowait()
    except queue.Empty:
        pass


def _build_voice(kokoro: Kokoro):
    """Turn VOICE into what kokoro.create() wants: a name, or a blended style array.
    Blending is plain math done once at startup, so it adds no delay per sentence."""
    if isinstance(VOICE, str):
        return VOICE
    total = sum(VOICE.values())
    blended = sum(kokoro.get_voice_style(name) * (w / total) for name, w in VOICE.items())
    return blended.astype(np.float32)


class TtsWorker(QObject):
    level_changed = Signal(float)      # loudness of the audio being played, 0..1
    speaking_changed = Signal(bool)    # True when speech starts, False when it ends
    notice = Signal(str)               # a short message for the status island ("Backup voice", ...)
    sentence_started = Signal(str, float, float)   # (sentence, seconds until it is heard, when it was queued): its first audio is playing next
    clip_started = Signal(str)              # the category of a reported clip ('here') whose audio is playing next

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        # (generation, text, final, local) waiting to be spoken. local=True means "Kokoro only".
        self._jobs: queue.Queue = queue.Queue()
        self._audio: queue.Queue = queue.Queue()   # playback blocks; None = end-of-speech marker
        self._gen = 0                              # bumped by cancel(); older jobs become stale
        self._stream: sd.OutputStream | None = None
        self._kokoro: Kokoro | None = None
        self._kvoice = None
        # --- ElevenLabs state (only the worker thread changes these, except the warm-up thread) ---
        self._eleven: ElevenVoice | None = None
        self._eleven_off: str | None = None        # why ElevenLabs is switched off until restart
        self._fail_streak = 0                      # transient failures in a row
        self._backoff_until = 0.0                  # time.monotonic() value; before it, use Kokoro
        self._reply_local = False                  # one failure: finish THIS reply with Kokoro
        self._previous: str | None = None          # previous sentence of this reply (for continuity)
        self._cap_noted = False
        self._last_eleven_use = 0.0
        self._clips: ClipLibrary | None = None       # pre-recorded reaction clips (loaded in the worker)
        self._cur_marked = False                     # the sentence being spoken already has its marker in the queue
        self._warming = False
        self._thread = threading.Thread(target=self._run, name="tts-worker", daemon=True)

    # ---- public API (call from the main thread) ----------------------------
    def start(self) -> None:
        self._thread.start()               # loads Kokoro (and connects ElevenLabs) in the background

    def speak(self, text: str, final: bool = True, local: bool = False) -> None:
        """Queue text. Returns immediately; audio starts when it's ready.
        final=True means 'this is the last of the speech': the end marker follows it.
        local=True means 'use Kokoro only' (free): for canned lines like the greeting."""
        self._jobs.put((self._gen, text, final, local))

    def speak_more(self, text: str) -> None:
        """Queue one sentence of a longer reply that is still being written."""
        self.speak(text, final=False)

    def speak_local(self, text: str) -> None:
        """A complete canned line, spoken by Kokoro (costs nothing)."""
        self.speak(text, final=True, local=True)

    def speak_local_more(self, text: str) -> None:
        """A canned line that is part of a reply; end_speech() follows it."""
        self.speak(text, final=False, local=True)

    def end_speech(self) -> None:
        """The reply is complete: queue the end marker (un-mutes the mic once it has played)."""
        self.speak("", final=True)

    def play_clip(self, category: str) -> None:
        """Queue a pre-recorded reaction clip (e.g. 'thinking'). Free: it plays from disk."""
        clips = self._clips
        samples = clips.pick(category) if clips is not None else None
        if samples is not None:
            self._jobs.put((self._gen, self._with_lead_in(samples), False, True))   # not final: a reply may follow it

    @staticmethod
    def _with_lead_in(samples) -> np.ndarray:
        """A clip with CLIP_LEAD_IN_S of digital silence in front."""
        lead = np.zeros(int(CLIP_LEAD_IN_S * OUT_RATE), dtype=np.float32)
        return np.concatenate([lead, np.asarray(samples, dtype=np.float32)])

    def play_greeting(self, category: str) -> bool:
        """A pre-recorded greeting (e.g. 'monday'): plays from disk, instant and free, then the end marker follows so the
        mic is un-muted afterwards. False = there is no such clip (not recorded yet, or the clips are not loaded)."""
        clips = self._clips
        samples = clips.pick(category) if clips is not None else None
        if samples is None:
            return False
        lead_in = np.zeros(int(GREETING_LEAD_IN_S * OUT_RATE), dtype=np.float32)
        samples = np.concatenate([lead_in, np.asarray(samples, dtype=np.float32)])
        self._jobs.put((self._gen, samples, False, True))
        self.end_speech()                  # a greeting is a complete speech: release the mic when it has played
        return True

    def play_here(self) -> bool:
        """Queue a random 'here' clip after the reply's sentences (call it BEFORE end_speech). The start of the clip is
        reported through clip_started, so the link toast can sweep in exactly when the voice says it.
        False = no 'here' clips recorded yet (run make_clips.py)."""
        clips = self._clips
        samples = clips.pick("here") if clips is not None else None
        if samples is None:
            return False
        self._jobs.put((self._gen, _ClipJob(samples, "here"), False, True))
        return True

    def play_fallback(self) -> bool:
        """Queue the pre-recorded connection-error clip (data/clips/fallback_1.wav) in Q's voice.
        Not final: end_speech() follows it just like speak_local_more(). False = not recorded yet (fall back to Kokoro)."""
        clips = self._clips
        samples = clips.pick("fallback") if clips is not None else None
        if samples is None:
            return False
        self._jobs.put((self._gen, self._with_lead_in(samples), False, True))
        return True

    def warm_up(self, *_) -> None:
        """Called when a real turn starts: wake the ElevenLabs voice while the brain is thinking.
        Only when the voice has been idle a while, so it costs about 1 credit now and then."""
        eleven = self._eleven
        if eleven is None or self._eleven_off or self._warming:
            return
        if time.monotonic() - self._last_eleven_use < WARM_AFTER_IDLE_S:
            return
        if eleven.over_cap("Hm."):
            return
        self._warming = True
        threading.Thread(target=self._warm_worker, name="tts-warm", daemon=True).start()

    def cancel(self) -> None:
        """Stop talking right now and forget everything queued (hook for interrupting later)."""
        self._gen += 1                     # anything queued or in flight is now stale
        self._reply_local = False
        self._previous = None
        _drain(self._jobs)
        _drain(self._audio)
        self.level_changed.emit(0.0)
        self.speaking_changed.emit(False)

    def close_stream(self) -> None:
        """Close the PortAudio output stream safely and clear any stalled Speaking state (for device hot-swap)."""
        self.cancel()
        st, self._stream = self._stream, None
        if st is not None:
            try:
                st.stop()
            except Exception:
                pass
            try:
                st.close()
            except Exception:
                pass

    def open_stream(self) -> None:
        """Re-open the PortAudio output stream onto the current Windows default playback device."""
        if self._stream is not None:
            return
        try:
            st = sd.OutputStream(
                samplerate=OUT_RATE,
                channels=1,
                dtype="float32",
                blocksize=OUT_BLOCK,
                device=OUT_DEVICE,
                callback=self._on_output,
            )
            st.start()
            self._stream = st
            print(f"[tts] output stream reopened (latency {st.latency * 1000:.0f} ms)")
        except Exception as exc:
            self._stream = None
            print(f"[tts] could not reopen output stream: {exc}")

    def stop(self) -> None:
        self._jobs.put(None)               # sentinel: tells the worker loop to exit
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None
        if self._eleven is not None:
            self._eleven.close()

    # ---- worker thread -----------------------------------------------------
    def _run(self) -> None:
        try:
            ensure_model_files()
            print("[tts] loading Kokoro...")
            t0 = time.perf_counter()
            # Keep Kokoro on CPU: avoids competing with Parakeet STT / D3D11 aurora on CUDA during startup,
            # eliminates the TensorRT fallback banner, saves ~600 MiB VRAM, and loads ~3x faster (~1.3s vs ~3.9s).
            os.environ.setdefault("ONNX_PROVIDER", "CPUExecutionProvider")
            self._kokoro = Kokoro(str(MODEL_DIR / MODEL_FILE), str(MODEL_DIR / VOICES_FILE))
            self._kvoice = _build_voice(self._kokoro)
            # Warm-up: the first synthesis is slower, so pay that cost now, not on the first reply.
            self._kokoro.create("Warming up.", voice=self._kvoice, speed=SPEED, lang=LANG)
            print(f"[tts] ready in {time.perf_counter() - t0:.1f}s")

            self._stream = sd.OutputStream(
                samplerate=OUT_RATE,
                channels=1,
                dtype="float32",
                blocksize=OUT_BLOCK,
                device=OUT_DEVICE,
                callback=self._on_output,
            )
            self._stream.start()
            print(f"[tts] output device latency {self._stream.latency * 1000:.0f} ms")
        except Exception as exc:
            print(f"[tts] could not start: {exc!r}")
            return

        # ElevenLabs is optional: if anything is missing or broken, Kokoro simply does everything.
        try:
            eleven = ElevenVoice()
            if eleven.configured:
                eleven.open()
                own = eleven.meter.credits                        # what Q counted by itself
                account = eleven.sync_from_account(exact=True)    # what ElevenLabs says the whole account used
                self._eleven = eleven
                if account is not None:
                    print(f"[voice] ElevenLabs ready | cap {MONTHLY_CREDIT_CAP:,} credits a month | "
                          f"account used {account[0]:,.0f} of {account[1]:,.0f} "
                          f"(Q's own count said {own:,.0f}, now synced)")
                else:
                    print(f"[voice] ElevenLabs ready | cap {MONTHLY_CREDIT_CAP:,} credits a month | "
                          f"used so far {eleven.meter.credits:,.0f}")
            else:
                print("[voice] no ELEVENLABS_API_KEY / ELEVENLABS_VOICE_ID in .env, using Kokoro only")
        except Exception as exc:
            print(f"[voice] ElevenLabs could not start ({exc!r}), using Kokoro only")

        try:
            self._clips = ClipLibrary()
            print(f"[clips] {self._clips.summary()}")
        except Exception as exc:
            print(f"[clips] could not load ({exc!r})")

        while True:
            job = self._jobs.get()
            if job is None:
                break
            gen, text, final, local = job
            if isinstance(text, _ClipJob):             # a clip whose start is reported: marker first, then the audio
                if gen == self._gen:
                    self.speaking_changed.emit(True)
                    for _ in range(int(CLIP_LEAD_IN_S * OUT_RATE / OUT_BLOCK) + 1):   # silence BEFORE the marker, so the toast still follows the voice
                        self._audio.put(np.zeros(OUT_BLOCK, dtype=np.float32))
                    self._audio.put(_Mark(text.category, clip=True))
                    for i in range(0, len(text.samples), OUT_BLOCK):
                        self._audio.put(text.samples[i:i + OUT_BLOCK])
                continue
            if isinstance(text, np.ndarray):           # a pre-recorded clip: queue it as it is
                if gen == self._gen:
                    self.speaking_changed.emit(True)
                    for i in range(0, len(text), OUT_BLOCK):
                        self._audio.put(text[i:i + OUT_BLOCK])
                continue
            if gen != self._gen:
                continue                   # cancelled while waiting in the queue

            if text.strip():
                self.speaking_changed.emit(True)
            finished = True
            for sentence in split_sentences(text):
                if gen != self._gen or not self._speak_sentence(gen, sentence, local):
                    finished = False       # cancelled mid-speech
                    break
            if finished and final:
                self._queue_end_marker()   # the callback emits speaking_changed(False) once it plays this
                self._reply_local = False  # the next reply starts fresh
                self._previous = None

    def _speak_sentence(self, gen: int, sentence: str, local: bool) -> bool:
        """Speak one sentence; its audio is preceded by a marker (see _put_audio). False = cancelled."""
        self._cur_marked = False
        return self._speak_sentence_audio(gen, sentence, local)

    def _put_audio(self, sentence: str, block) -> None:
        """Queue one block of a sentence's audio; the very first one is preceded by the sentence's marker."""
        if not self._cur_marked:
            self._cur_marked = True
            self._audio.put(_Mark(sentence))
        self._audio.put(block)

    def _speak_sentence_audio(self, gen: int, sentence: str, local: bool) -> bool:
        """Speak one sentence: ElevenLabs if possible, Kokoro otherwise. False = cancelled."""
        if not local and self._eleven_ready(sentence):
            outcome = self._say_with_eleven(gen, sentence)
            if outcome == "cancelled":
                return False
            if outcome == "ok":
                return True
            # outcome == "failed": nothing was played, so Kokoro takes this sentence
        return self._say_with_kokoro(gen, sentence)

    def _eleven_ready(self, sentence: str) -> bool:
        eleven = self._eleven
        if eleven is None or self._eleven_off or self._reply_local:
            return False
        if time.monotonic() < self._backoff_until:
            return False
        if eleven.over_cap(sentence):
            if not self._cap_noted:
                self._cap_noted = True
                print(f"[voice] monthly credit cap ({MONTHLY_CREDIT_CAP:,}) reached: Kokoro takes over "
                      "(raise MONTHLY_CREDIT_CAP in tts_eleven.py to continue)")
                self.notice.emit("Voice cap hit")
            return False
        self._cap_noted = False
        return True

    def _say_with_eleven(self, gen: int, sentence: str) -> str:
        """Stream one sentence from ElevenLabs into the playback queue.
        Returns 'ok', 'failed' (nothing was played) or 'cancelled'."""
        eleven = self._eleven
        t0 = time.perf_counter()
        first_audio = None
        queued_any = False
        carry = bytearray()                # PCM bytes that do not fill a whole playback block yet
        block_bytes = OUT_BLOCK * 2        # 16-bit samples: 2 bytes each
        chunks = eleven.stream(sentence, self._previous)
        try:
            for chunk in chunks:
                if gen != self._gen:
                    return "cancelled"
                if first_audio is None:
                    first_audio = time.perf_counter() - t0
                carry += chunk
                while len(carry) >= block_bytes:
                    block = np.frombuffer(bytes(carry[:block_bytes]), dtype="<i2")
                    del carry[:block_bytes]
                    self._put_audio(sentence, block.astype(np.float32) / 32768.0)
                    queued_any = True
            usable = len(carry) - len(carry) % 2          # never split a 2-byte sample
            if usable:
                tail = np.frombuffer(bytes(carry[:usable]), dtype="<i2")
                self._put_audio(sentence, tail.astype(np.float32) / 32768.0)
                queued_any = True
        except VoiceError as exc:
            self._on_voice_error(exc)
            return "ok" if queued_any else "failed"
        finally:
            chunks.close()                 # stop the download if we returned early

        self._fail_streak = 0
        self._last_eleven_use = time.monotonic()
        self._previous = sentence
        first = f"{first_audio:.2f}s" if first_audio is not None else "n/a"
        print(f"[voice] first audio {first} | {eleven.last_cost:.0f} credits | "
              f"month {eleven.meter.credits:,.0f} / {MONTHLY_CREDIT_CAP:,}: {sentence!r}")
        return "ok"

    def _on_voice_error(self, exc: VoiceError) -> None:
        print(f"[voice] ElevenLabs {exc.kind}: {exc}")
        if exc.kind == "quota":
            self._eleven_off = "out of credits"        # Kokoro until restart
            self.notice.emit("Out of credits")
        elif exc.kind == "fatal":
            self._eleven_off = "request rejected"      # bad key or voice id: Kokoro until restart
            self.notice.emit("Voice offline")
        else:                                          # transient: no automatic retry (it could bill twice)
            self._fail_streak += 1
            self._reply_local = True                   # finish THIS reply in Kokoro, so voices don't alternate
            self.notice.emit("Backup voice")
            if self._fail_streak >= 3:
                self._backoff_until = time.monotonic() + BACKOFF_S
                print(f"[voice] 3 failures in a row: Kokoro for the next {BACKOFF_S // 60} minutes")

    def _say_with_kokoro(self, gen: int, sentence: str) -> bool:
        """Speak one sentence locally. Tags are removed first. False = cancelled."""
        text = strip_tags(sentence)
        if not text:
            return True                    # the sentence was only a tag
        for piece in split_clauses(text):
            if gen != self._gen:
                return False
            t0 = time.perf_counter()
            samples, sr = self._kokoro.create(piece, voice=self._kvoice, speed=SPEED, lang=LANG)
            took = time.perf_counter() - t0
            print(f"[tts] {took:.2f}s to make {len(samples) / sr:.1f}s of audio: {piece!r}")
            if gen != self._gen:
                return False
            samples = np.asarray(samples, dtype=np.float32)
            for i in range(0, len(samples), OUT_BLOCK):
                self._put_audio(sentence, samples[i:i + OUT_BLOCK])
        return True

    def _queue_end_marker(self) -> None:
        """A little silence, then the marker. The silence lets the last words finish in the
        speakers before the mic is un-muted (and protects the very last syllable)."""
        silence = np.zeros(OUT_BLOCK, dtype=np.float32)
        for _ in range(int(END_PAD_S * OUT_RATE / OUT_BLOCK) + 1):
            self._audio.put(silence)
        self._audio.put(None)

    def _warm_worker(self) -> None:
        try:
            t0 = time.perf_counter()
            self._eleven.warm()
            self._last_eleven_use = time.monotonic()
            self._eleven.sync_from_account()       # also picks up use from outside Q (website, scripts)
            print(f"[voice] warmed up in {time.perf_counter() - t0:.2f}s "
                  f"(month {self._eleven.meter.credits:,.0f} / {MONTHLY_CREDIT_CAP:,})")
        except VoiceError as exc:
            print(f"[voice] warm-up failed ({exc.kind}): {exc}")
        finally:
            self._warming = False

    # ---- audio thread (keep it tiny, never touch widgets) ------------------
    def _on_output(self, outdata, frames, time_info, status) -> None:
        while True:
            try:
                chunk = self._audio.get_nowait()
            except queue.Empty:
                outdata.fill(0)                # nothing to play: silence
                return
            if not isinstance(chunk, _Mark):
                break
            try:                               # the sentence's first audio is next: tell the island (it follows the voice)
                latency = max(0.0, time_info.outputBufferDacTime - time_info.currentTime)   # raw: the island clamps it itself
            except Exception:
                latency = 0.0
            if chunk.clip:
                self.clip_started.emit(chunk.text)
            else:
                self.sentence_started.emit(chunk.text, latency, chunk.t)

        if chunk is None:                  # end-of-speech marker
            outdata.fill(0)
            self.level_changed.emit(0.0)
            self.speaking_changed.emit(False)
            return

        n = len(chunk)
        outdata[:n, 0] = chunk
        if n < frames:
            outdata[n:, 0] = 0             # pad the last short block with silence
        rms = float(np.sqrt(np.mean(chunk ** 2)))
        self.level_changed.emit(_out_level(rms))
