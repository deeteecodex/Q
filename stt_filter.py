"""stt_filter.py - throws away what Whisper MAKES UP when nobody really spoke.

Whisper never says "I heard nothing". Given silence, a click, a cough or a TV in the next room it invents text:
"Thank you.", "Thanks for watching!", "[Music]", "you you you you", or it echoes the vocabulary hint I give it.
Each of those would otherwise go to the brain and then to ElevenLabs (credits). This module judges the text with
Whisper's own confidence numbers (no_speech_prob, avg_logprob, compression_ratio, per segment) and a few patterns
that are unmistakably not me talking to Q. Pure logic (no model, no audio), so stt_filter_check.py tests it offline.

Safety rules, in this order of importance:
  1. A short real answer is NEVER dropped for being short or quiet: "yes", "no", "okay", "sure", "stop" are not in
     the phantom list, because the spoken confirmation gate depends on them. Volume is never used (my soft voice is
     real speech).
  2. A phantom phrase ("thank you", ...) is only dropped when Whisper itself is in doubt about it. A clearly spoken
     "thanks" has good numbers and gets through.
  3. Everything it drops is logged by stt.py (console + data/stt_dropped.log) with the numbers, so I can tune it.

Tunables are at the top. Set FILTER_ENABLED = False to switch the whole thing off.
"""

import re
from dataclasses import dataclass, field

# ---- Tunables: play with these ------------------------------------------
FILTER_ENABLED = True
NO_SPEECH_MAX = 0.6          # Whisper's own default: a segment above this ...
LOGPROB_WITH_NO_SPEECH = -1.0    # ... AND below this average log-probability is "no speech" (Whisper's default pair)
LOGPROB_FLOOR = -1.6         # below this a segment is dropped whatever else: Whisper itself is only guessing
COMPRESSION_MAX = 2.4        # Whisper's default: text that compresses this well is a repetition loop
DOUBT_NO_SPEECH = 0.3        # a phantom phrase is dropped only if the worst no_speech_prob is above this ...
DOUBT_LOGPROB = -0.9         # ... or the mean avg_logprob is below this
MIN_ECHO_CHARS = 20          # the vocabulary-prompt echo check ignores shorter texts: a real "Red Dead" or "Brave browser" is fine
# --------------------------------------------------------------------------

# Phrases Whisper invents on silence. Checked only against the WHOLE utterance, and only when Whisper is in doubt.
# Deliberately NOT here: yes, no, okay, sure, yeah, stop, cancel (the confirmation gate needs them).
PHANTOMS = {
    "thank you", "thanks", "thank you very much", "thank you so much", "you", "bye", "bye bye", "goodbye",
    "see you next time", "see you later", "see you", "the end", "so", "uh", "um", "hmm", "mm", "mhm", "oh", "ah",
    "okay thank you", "thank you bye",
}
# Fragments nobody says to a voice assistant: dropped whatever the numbers (still logged).
ALWAYS_PHANTOM_PARTS = ("thanks for watching", "thank you for watching", "for watching", "subscribe", "amaraorg",
                        "see you in the next video", "subtitles by", "captions by", "transcribed by")

_ANNOTATION = re.compile(r"^\s*[\[\(\*<].*[\]\)\*>]\s*$|[\u266a\u266b\u2669]")        # [Music] (applause) *sigh* ♪
_REPEATED_WORD = re.compile(r"\b(\w+)(?:\W+\1\b){3,}", re.IGNORECASE)                  # you you you you
_HAS_WORD = re.compile(r"[A-Za-z0-9]")


def normalize(text: str) -> str:
    """Lowercase letters, digits and single spaces only: 'Thank you!' -> 'thank you'."""
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]+", "", text.lower().replace("-", " "))).strip()


@dataclass
class Result:
    text: str = ""                                      # what survives (may be empty)
    dropped: list = field(default_factory=list)         # [(dropped text, reason)]
    no_speech: float = 0.0                              # worst no_speech_prob over all segments
    logprob: float = 0.0                                # mean avg_logprob over all segments
    segments: int = 0


def _segment_reason(seg_text: str, no_speech: float, logprob: float, compression: float) -> str | None:
    if _ANNOTATION.search(seg_text):
        return "a sound annotation, not speech"
    if not _HAS_WORD.search(seg_text):
        return "no words"
    if no_speech > NO_SPEECH_MAX and logprob < LOGPROB_WITH_NO_SPEECH:
        return f"Whisper itself says no speech (no_speech {no_speech:.2f}, logprob {logprob:.2f})"
    if logprob < LOGPROB_FLOOR:
        return f"Whisper is only guessing (logprob {logprob:.2f})"
    if compression > COMPRESSION_MAX:
        return f"repetition loop (compression {compression:.1f})"
    if _REPEATED_WORD.search(seg_text):
        return "one word repeated again and again"
    return None


def clean(segments, prompt: str = "", enabled: bool | None = None) -> Result:
    """`segments`: faster-whisper segments (text, no_speech_prob, avg_logprob, compression_ratio).
    `prompt`: the initial_prompt given to Whisper, to catch it being echoed back."""
    segs = list(segments)
    res = Result(segments=len(segs))
    if segs:
        res.no_speech = max(getattr(s, "no_speech_prob", 0.0) for s in segs)
        res.logprob = sum(getattr(s, "avg_logprob", 0.0) for s in segs) / len(segs)
    if enabled is None:
        enabled = FILTER_ENABLED
    if not enabled:
        res.text = " ".join(s.text.strip() for s in segs).strip()
        return res

    kept = []
    for s in segs:
        text = s.text.strip()
        if not text:
            continue
        reason = _segment_reason(text, getattr(s, "no_speech_prob", 0.0), getattr(s, "avg_logprob", 0.0),
                                 getattr(s, "compression_ratio", 1.0))
        if reason:
            res.dropped.append((text, reason))
        else:
            kept.append(s)
    if not kept:
        return res

    joined = " ".join(s.text.strip() for s in kept).strip()
    norm = normalize(joined)
    k_no_speech = max(getattr(s, "no_speech_prob", 0.0) for s in kept)
    k_logprob = sum(getattr(s, "avg_logprob", 0.0) for s in kept) / len(kept)

    reason = None
    if any(part in norm for part in ALWAYS_PHANTOM_PARTS):
        reason = "a phrase Whisper invents on silence"
    elif prompt and len(norm) >= MIN_ECHO_CHARS and norm in normalize(prompt):
        reason = "Whisper echoed my vocabulary hint"
    elif norm in PHANTOMS and (k_no_speech > DOUBT_NO_SPEECH or k_logprob < DOUBT_LOGPROB):
        reason = (f"a phrase Whisper invents on silence, and it is in doubt "
                  f"(no_speech {k_no_speech:.2f}, logprob {k_logprob:.2f})")
    if reason:
        res.dropped.append((joined, reason))
        return res
    res.text = joined
    return res
