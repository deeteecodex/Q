"""sfx.py - Modern, tactile iOS-style haptic sound effects (zero-dependency synth + optional WAV overrides)."""

import threading
import wave
from pathlib import Path

import numpy as np

SR = 48000
VOLUME = 0.40
KEEP_AWAKE = True
LEAD_IN_S = 0.0
DITHER_AMP = 2.0 / 32768.0
KEEP_AWAKE_MODE = "tone"     # "tone" = an inaudible 25 Hz hum, "noise" = a very quiet hiss; the headset must see a real signal, not near-silence
KEEP_AWAKE_HZ = 25.0         # below what headphones reproduce or ears pick up at this level
KEEP_AWAKE_DB = -52.0        # level of the tone (dBFS); the hiss uses KEEP_AWAKE_NOISE_DB
KEEP_AWAKE_NOISE_DB = -66.0
CUSTOM_DIR = Path(__file__).parent / "sfx_custom"  # Drop <name>.wav here to override any synth sound

# Warm, lower-register scale (D major / Dmaj9 feel - calm, modern, never shrill)
D4, E4, FS4, A4, B4 = 293.66, 329.63, 369.99, 440.00, 493.88
CS5, D5, E5, A5 = 554.37, 587.33, 659.26, 880.00

_rng = np.random.default_rng(7)


def _noise(dur: float) -> np.ndarray:
    return _rng.standard_normal(int(SR * dur))


def _lp(x: np.ndarray, fc: float, order: int = 4) -> np.ndarray:
    n = len(x)
    f = np.fft.rfftfreq(n, 1.0 / SR)
    return np.fft.irfft(np.fft.rfft(x) / (1.0 + (f / fc) ** order), n)


def _hp(x: np.ndarray, fc: float, order: int = 4) -> np.ndarray:
    n = len(x)
    f = np.fft.rfftfreq(n, 1.0 / SR)
    r = (f / fc) ** order
    return np.fft.irfft(np.fft.rfft(x) * (r / (1.0 + r)), n)


def _warm(x: np.ndarray, drive: float = 1.4) -> np.ndarray:
    """Subtle analog-style soft clipping so tones feel physical, not sterile."""
    return np.tanh(x * drive) / np.tanh(drive)


def _thump(f0: float, f1: float, dur: float, tau: float, attack: float = 0.0015) -> np.ndarray:
    """Core Taptic trick: fast downward pitch drop creates a physical tap/thud sensation."""
    n = int(SR * dur)
    t = np.arange(n) / SR
    f = f1 + (f0 - f1) * np.exp(-t / (tau * 0.45))
    phase = 2.0 * np.pi * np.cumsum(f) / SR
    env = np.exp(-t / tau) * np.minimum(1.0, t / attack)
    return _warm(np.sin(phase) * env, drive=1.6)


def _tick(fc: float = 2800.0, dur: float = 0.012, tau: float = 0.0018) -> np.ndarray:
    """Micro-transient click (like fingernail on frosted glass)."""
    n = int(SR * dur)
    t = np.arange(n) / SR
    x = _hp(_lp(_noise(dur), fc * 1.5, 2), fc * 0.6, 2)
    return x * np.exp(-t / tau)


def _tone(freq: float, dur: float, tau: float = 0.09, attack: float = 0.004,
          glide_to: float | None = None, glide_t: float | None = None, cutoff: float = 1800.0) -> np.ndarray:
    """Muted, heavily smoothed modern UI tone (no harsh upper harmonics)."""
    n = int(SR * dur)
    t = np.arange(n) / SR
    if glide_to:
        gt = glide_t or dur
        f = freq * (glide_to / freq) ** np.minimum(t / gt, 1.0)
    else:
        f = np.full(n, freq)
    phase = 2.0 * np.pi * np.cumsum(f) / SR
    # Fundamental + very gentle 2nd harmonic that dies immediately
    sig = np.sin(phase) * np.exp(-t / tau) + 0.14 * np.sin(2.0 * phase) * np.exp(-t / (tau * 0.35))
    sig *= np.minimum(1.0, t / attack)
    return _lp(_warm(sig, 1.25), cutoff, 2)


def _place(buf: np.ndarray, sig: np.ndarray, at: float = 0.0, gain: float = 1.0) -> None:
    i = int(at * SR)
    end = min(len(buf), i + len(sig))
    if end > i:
        buf[i:end] += sig[:end - i] * gain


# ---- modern haptic recipes ----------------------------------------------------------------------

def _build_summon() -> np.ndarray:
    buf = np.zeros(int(SR * 0.45))
    # Sub-bass power-on lock
    _place(buf, _thump(95, 48, 0.16, tau=0.05, attack=0.008), 0.0, 0.70)
    # Brushed-metal mechanical tick
    _place(buf, _tick(4200, 0.009, 0.0012), 0.012, 0.45)
    # Filtered stealth air swell (like a biometric scanner lighting up)
    t = np.arange(int(SR * 0.22)) / SR
    air = _hp(_lp(_noise(0.22), 2400, 2), 900, 2) * (np.sin(np.pi * t / 0.22) ** 2.2)
    _place(buf, air, 0.01, 0.14)
    # Sleek, tense minor/neutral hum (D4 + F4 + A4 soft low-pass)
    _place(buf, _tone(220.0, 0.34, tau=0.11, attack=0.015, cutoff=1100), 0.02, 0.65)
    _place(buf, _tone(329.63, 0.32, tau=0.09, attack=0.025, cutoff=1300), 0.04, 0.45)
    _place(buf, _tone(261.63, 0.30, tau=0.08, attack=0.030, cutoff=1000), 0.04, 0.25)
    return buf

def _build_mic_on() -> np.ndarray:           # Dictation on: tight upward pebble pop
    buf = np.zeros(int(SR * 0.11))
    _place(buf, _tick(2400, 0.01, 0.0015), 0.0, 0.35)
    _place(buf, _tone(260, 0.09, tau=0.028, attack=0.002, glide_to=520, glide_t=0.045, cutoff=1500), 0.0, 1.0)
    return buf


def _build_mic_off() -> np.ndarray:          # Dictation off: soft downward muted pop
    buf = np.zeros(int(SR * 0.11))
    _place(buf, _tone(440, 0.09, tau=0.028, attack=0.002, glide_to=210, glide_t=0.045, cutoff=1200), 0.0, 0.9)
    _place(buf, _thump(130, 55, 0.05, tau=0.015), 0.01, 0.45)
    return buf


def _build_ptt_down() -> np.ndarray:         # Hold-to-talk press: crisp Taptic tap
    buf = np.zeros(int(SR * 0.045))
    _place(buf, _tick(3000, 0.008, 0.0012), 0.0, 0.45)
    _place(buf, _thump(230, 72, 0.04, tau=0.009, attack=0.0008), 0.0, 1.0)
    return buf


def _build_circle() -> np.ndarray:           # Circle to search: silky air sweep + 3 muted glass drops
    buf = np.zeros(int(SR * 0.38))
    for i, fq in enumerate((A4, CS5, E5)):
        _place(buf, _tone(fq, 0.20, tau=0.055, attack=0.003, cutoff=1900), 0.042 * i, 0.6 + 0.15 * i)
    t = np.arange(int(SR * 0.26)) / SR
    sweep = _hp(_lp(_noise(0.26), 1900, 2), 500, 2) * (np.sin(np.pi * t / 0.26) ** 1.8)
    _place(buf, sweep, 0.0, 0.10)
    return buf


def _build_pause() -> np.ndarray:            # Paused: two soft damped wood-tocks stepping down
    buf = np.zeros(int(SR * 0.24))
    _place(buf, _tone(A4, 0.12, tau=0.032, attack=0.002, cutoff=1300), 0.0, 0.85)
    _place(buf, _tone(E4, 0.14, tau=0.042, attack=0.002, cutoff=1100), 0.068, 0.90)
    return buf


def _build_resume() -> np.ndarray:           # Resumed: two soft damped wood-tocks stepping up
    buf = np.zeros(int(SR * 0.24))
    _place(buf, _tone(E4, 0.12, tau=0.032, attack=0.002, cutoff=1200), 0.0, 0.80)
    _place(buf, _tone(A4, 0.15, tau=0.045, attack=0.002, cutoff=1500), 0.068, 0.95)
    return buf


def _build_toast() -> np.ndarray:
    buf = np.zeros(int(SR * 0.22))
    _place(buf, _tone(260, 0.12, tau=0.036, attack=0.004, cutoff=1100), 0.0, 0.70)
    _place(buf, _tone(392, 0.16, tau=0.055, attack=0.004, cutoff=1300), 0.045, 0.90)
    return buf


def _build_hover() -> np.ndarray:            # Island hover: feather-light micro-thump
    buf = np.zeros(int(SR * 0.045))
    _place(buf, _thump(145, 62, 0.04, tau=0.011, attack=0.0015), 0.0, 1.0)
    return _lp(buf, 700, 2)


def _build_ask() -> np.ndarray:              # Assistant asks: gentle rising double-tap
    buf = np.zeros(int(SR * 0.25))
    _place(buf, _tone(E4, 0.11, tau=0.035, attack=0.002, cutoff=1300), 0.0, 0.8)
    _place(buf, _tone(FS4, 0.15, tau=0.055, attack=0.002, glide_to=A4, glide_t=0.05, cutoff=1400), 0.075, 0.95)
    return buf

def _build_approved() -> np.ndarray:
    buf = np.zeros(int(SR * 0.22))
    _place(buf, _tick(4200, 0.007, 0.0010), 0.0, 0.45)
    _place(buf, _thump(115, 54, 0.075, tau=0.018, attack=0.0015), 0.0, 0.70)
    _place(buf, _tone(220.0, 0.16, tau=0.048, attack=0.006, cutoff=1100), 0.012, 0.65)
    _place(buf, _tone(329.63, 0.18, tau=0.055, attack=0.008, cutoff=1250), 0.032, 0.50)
    return buf

def _build_click() -> np.ndarray:            # Pure Taptic click: sharp transient + tiny low body
    buf = np.zeros(int(SR * 0.035))
    _place(buf, _tick(3600, 0.007, 0.0010), 0.0, 0.75)
    _place(buf, _thump(210, 65, 0.030, tau=0.006, attack=0.0005), 0.0, 0.9)
    return buf


def _build_done() -> np.ndarray:
    buf = np.zeros(int(SR * 0.36))
    # Gentle downward-settled air release
    t = np.arange(int(SR * 0.16)) / SR
    air = _hp(_lp(_noise(0.16), 1900, 2), 650, 2) * (np.exp(-t / 0.045) * np.minimum(1.0, t / 0.008))
    _place(buf, air, 0.0, 0.13)
    # Crisp mechanical detent
    _place(buf, _tick(3600, 0.008, 0.0012), 0.0, 0.42)
    # Sub-bass lock-out
    _place(buf, _thump(92, 42, 0.14, tau=0.042, attack=0.004), 0.005, 0.72)
    # Warm flat A-minor settle (329.63 -> slight downward drift)
    _place(buf, _tone(220.0, 0.28, tau=0.095, attack=0.008, cutoff=1050), 0.012, 0.65)
    _place(buf, _tone(329.63, 0.24, tau=0.075, attack=0.008, glide_to=311.13, glide_t=0.14, cutoff=1150), 0.018, 0.38)
    return buf

def _build_no() -> np.ndarray:               # Cancelled: single muffled low thud
    buf = np.zeros(int(SR * 0.12))
    _place(buf, _thump(155, 72, 0.10, tau=0.028, attack=0.003), 0.0, 1.0)
    return _lp(buf, 650, 2)


def _build_error() -> np.ndarray:            # Failed: classic iOS "denied" double-thud
    buf = np.zeros(int(SR * 0.22))
    _place(buf, _thump(145, 58, 0.08, tau=0.020, attack=0.002), 0.0, 0.95)
    _place(buf, _thump(130, 52, 0.09, tau=0.024, attack=0.002), 0.078, 1.0)
    return _lp(buf, 600, 2)


def _build_dropdown() -> np.ndarray:         # Modern card swipe: velocity-swept matte slide
    dur = 0.15
    n = int(SR * dur)
    t = np.arange(n) / SR
    # Dedicated seed so adding/reordering other recipes never alters this noise texture
    raw = np.random.default_rng(42).standard_normal(n)

    # 3-band velocity sweep: crisp initial catch -> silky mid glide -> soft low settle
    bright = _hp(_lp(raw, 2600, 3), 600, 2)
    warm   = _hp(_lp(raw, 1300, 3), 260, 2)
    deep   = _hp(_lp(raw, 550, 3), 150, 2)

    p = t / dur
    w_bright = np.exp(-((p - 0.18) / 0.22) ** 2)
    w_warm   = np.exp(-((p - 0.45) / 0.28) ** 2)
    w_deep   = np.exp(-((p - 0.78) / 0.30) ** 2)

    env = (np.minimum(1.0, t / 0.016) ** 1.3) * np.exp(-((t - 0.024).clip(min=0.0)) / 0.042)
    swipe = (bright * w_bright * 0.65 + warm * w_warm * 0.90 + deep * w_deep * 0.75) * env

    buf = np.zeros(n)
    _place(buf, swipe, 0.0, 1.0)
    # Subtle lip-catch at start + cushioned landing body
    _place(buf, _tick(3600, 0.006, 0.0009), 0.004, 0.16)
    _place(buf, _thump(115, 50, 0.065, tau=0.018, attack=0.006), 0.055, 0.28)
    return _lp(buf, 2400, 2)

def _build_timer_done() -> np.ndarray:       # Event/task alert: tactile 2-beat "rebound" pulse in Dmaj9
    buf = np.zeros(int(SR * 0.72))
    # Beat 1: grounded haptic tap + warm D4/A4 anchor
    _place(buf, _thump(130.0, 56.0, 0.085, tau=0.022, attack=0.002), 0.0, 0.65)
    _place(buf, _tick(3200.0, 0.008, 0.0012), 0.0, 0.32)
    _place(buf, _tone(D4, 0.22, tau=0.070, attack=0.004, cutoff=1350.0), 0.004, 0.78)
    _place(buf, _tone(A4, 0.20, tau=0.060, attack=0.005, cutoff=1500.0), 0.008, 0.52)
    # Beat 2: rising "rebound" lift (FS4 -> A4 glide) + airy D5/E5 bloom
    _place(buf, _thump(110.0, 52.0, 0.090, tau=0.025, attack=0.003), 0.145, 0.48)
    _place(buf, _tone(FS4, 0.42, tau=0.14, attack=0.006,
                      glide_to=A4, glide_t=0.055, cutoff=1650.0), 0.145, 0.72)
    _place(buf, _tone(D5, 0.48, tau=0.16, attack=0.010, cutoff=1850.0), 0.155, 0.68)
    _place(buf, _tone(E5, 0.36, tau=0.11, attack=0.014, cutoff=1950.0), 0.170, 0.30)
    return buf

RECIPES = {
    "summon":   (_build_summon, 0.60),
    "mic_on":   (_build_mic_on, 0.65),
    "mic_off":  (_build_mic_off, 0.55),
    "ptt_down": (_build_ptt_down, 0.60),
    "circle":   (_build_circle, 0.65),
    "pause":    (_build_pause, 0.55),
    "resume":   (_build_resume, 0.60),
    "toast":    (_build_toast, 0.50),
    "hover":    (_build_hover, 0.60),
    "ask":      (_build_ask, 0.60),
    "approved": (_build_approved, 0.70),
    "click":    (_build_click, 0.65),
    "done":     (_build_done, 0.75),
    "no":       (_build_no, 0.65),
    "error":    (_build_error, 0.75),
    "dropdown":   (_build_dropdown, 0.39),
    "timer_done": (_build_timer_done, 0.88),
}


def _load_wav(path: Path) -> np.ndarray | None:
    """Optional override: loads a 16-bit mono/stereo WAV from sfx_custom/."""
    if not path.exists():
        return None
    with wave.open(str(path), "rb") as w:
        raw = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float64) / 32768.0
        if w.getnchannels() > 1:
            raw = raw.reshape(-1, w.getnchannels()).mean(axis=1)
        if w.getframerate() != SR:
            old_t = np.linspace(0, 1, len(raw))
            new_t = np.linspace(0, 1, int(len(raw) * SR / w.getframerate()))
            raw = np.interp(new_t, old_t, raw)
        return raw


def build(name: str) -> np.ndarray:
    """Builds a finished sound (float32, SR), checking sfx_custom/<name>.wav first."""
    builder, loud = RECIPES[name]
    custom = _load_wav(CUSTOM_DIR / f"{name}.wav")
    x = custom if custom is not None else np.asarray(builder(), dtype=np.float64)
    fade = min(int(0.008 * SR), max(1, len(x) // 4))
    x[-fade:] *= np.linspace(1.0, 0.0, fade)
    peak = float(np.max(np.abs(x))) or 1.0
    return (x / peak * loud).astype(np.float32)


class _Voice:
    __slots__ = ("data", "pos")

    def __init__(self, data: np.ndarray) -> None:
        self.data = data
        self.pos = 0


class SfxPlayer:
    """Plays the sounds on its own output stream. play() is safe from any thread."""

    def __init__(self, volume: float = VOLUME, keep_awake: bool = KEEP_AWAKE, lead_in_s: float = LEAD_IN_S,
                 awake_mode: str = KEEP_AWAKE_MODE, awake_db: float | None = None) -> None:
        self.awake_mode = awake_mode
        if awake_db is None:
            awake_db = KEEP_AWAKE_DB if awake_mode == "tone" else KEEP_AWAKE_NOISE_DB
        self._awake_amp = 10.0 ** (awake_db / 20.0)
        self._ph = 0.0
        self.enabled = True
        self.volume = volume
        self.keep_awake = keep_awake
        self.lead_in_s = lead_in_s
        self.sounds = {name: build(name) for name in RECIPES}
        self._voices: list[_Voice] = []
        self._lock = threading.Lock()
        self._stream = None
        self._dither = np.random.default_rng(3)

    def start(self) -> None:
        if self._stream is not None:
            return
        import sounddevice as sd
        try:
            self._stream = sd.OutputStream(samplerate=SR, channels=1, dtype="float32", blocksize=512,
                                           latency="low", callback=self._callback)
            self._stream.start()
        except Exception as exc:
            self._stream = None
            print(f"[sfx] could not open the output stream: {exc!r}")

    def stop(self) -> None:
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

    def play(self, name: str, gain: float = 1.0, delay: float = 0.0) -> None:
        if not self.enabled or self._stream is None or name not in self.sounds:
            return
        data = self.sounds[name] * gain
        lead = self.lead_in_s + delay          # `delay`: start this sound that many seconds from now (for sound sequences)
        if lead > 0:
            data = np.concatenate([np.zeros(int(lead * SR), np.float32), data])
        with self._lock:
            self._voices.append(_Voice(data))

    def _callback(self, outdata, frames, time_info, status) -> None:
        out = np.zeros(frames, np.float32)
        if self.keep_awake:
            if self.awake_mode == "tone":
                step = 2.0 * np.pi * KEEP_AWAKE_HZ / SR
                out += (self._awake_amp * np.sin(self._ph + step * np.arange(frames))).astype(np.float32)
                self._ph = (self._ph + step * frames) % (2.0 * np.pi)
            else:
                out += (self._dither.uniform(-1.0, 1.0, frames) * self._awake_amp).astype(np.float32)
        with self._lock:
            voices = self._voices
            for v in voices:
                seg = v.data[v.pos:v.pos + frames]
                out[:len(seg)] += seg * self.volume
                v.pos += frames
            self._voices = [v for v in voices if v.pos < len(v.data)]
        np.clip(out, -1.0, 1.0, out=out)
        outdata[:, 0] = out