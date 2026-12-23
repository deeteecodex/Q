"""stt_filter_check.py - proves the Whisper hallucination filter with FAKE segments (no model, no mic, free).

Two lists: things that MUST be kept (real speech, including the short answers the confirmation gate needs) and
things that MUST be dropped (what Whisper invents on silence). Plus a few invariants. Prints PASS/FAIL per case.

Run:  python stt_filter_check.py
"""

import sys
from types import SimpleNamespace as Seg

import stt_filter
from stt_filter import clean

PROMPT = ("CaseOh, Twitch, Minecraft, Alex, Dex, GTA 6, GTA, Grand Theft Auto 6, Ghost Of Tsushima, RDR2, Red Dead, "
          "Jynxzi, Ballright, Gargantua, brave, Brave, browser.")

fails = 0


def seg(text, ns=0.02, lp=-0.25, cr=1.3):
    return Seg(text=f" {text}", no_speech_prob=ns, avg_logprob=lp, compression_ratio=cr)


def check(label, ok, extra=""):
    global fails
    fails += 0 if ok else 1
    print(f"  {'PASS' if ok else 'FAIL'}  {label}" + (f"   ({extra})" if extra else ""))


def kept(label, segments, expect=None):
    r = clean(segments, prompt=PROMPT)
    want = expect if expect is not None else " ".join(s.text.strip() for s in segments)
    check(f"KEEP  {label}", r.text == want, f"got {r.text!r}, dropped {r.dropped}")


def dropped(label, segments):
    r = clean(segments, prompt=PROMPT)
    check(f"DROP  {label}", r.text == "" and len(r.dropped) >= 1, f"got {r.text!r}" if r.text else r.dropped[0][1])


print("\nReal speech that must survive")
kept("a normal command", [seg("Open Brave and tell me the weather.")])
kept("soft, a little uncertain speech (my voice)", [seg("What is the capital of Japan?", ns=0.15, lp=-0.95)])
kept("a long sentence that repeats a word twice", [seg("It was very very good, and I mean it, really.")])
kept("'Open Brave browser' (vocabulary words in a real command)", [seg("Open Brave browser.")])
kept("a bare 'Red Dead.' (a real answer)", [seg("Red Dead.", ns=0.05)])
kept("'Brave browser.'", [seg("Brave browser.", ns=0.05)])
kept("'See you tomorrow, we will talk then.'", [seg("I will see you tomorrow and we will talk then.")])
kept("a clearly spoken 'Thank you.'", [seg("Thank you.", ns=0.02, lp=-0.2)])
kept("'Thanks, Q.'", [seg("Thanks, Q.", ns=0.1, lp=-0.5)])
kept("two good segments", [seg("Open Notepad."), seg("And then the calculator.")])
for word in ["Yes.", "No.", "Okay.", "Sure.", "Yeah.", "Stop.", "Cancel.", "Go ahead.", "Yes, do it.", "Nope."]:
    kept(f"confirmation answer {word!r} even with weak numbers", [seg(word, ns=0.55, lp=-1.5)])

print("\nWhat Whisper makes up that must go")
dropped("'Thank you.' when Whisper says no speech", [seg("Thank you.", ns=0.7, lp=-1.2)])
dropped("'Thank you.' with a high no_speech_prob", [seg("Thank you.", ns=0.35, lp=-0.4)])
dropped("'Thank you.' with a poor logprob", [seg("Thank you.", ns=0.05, lp=-1.0)])
dropped("'you' alone, in doubt", [seg("you", ns=0.4, lp=-0.8)])
dropped("'Bye.' in doubt", [seg("Bye.", ns=0.31, lp=-0.5)])
dropped("[Music]", [seg("[Music]")])
dropped("(upbeat music)", [seg("(upbeat music)")])
dropped("music notes", [seg("\u266a\u266a")])
dropped("*sighs*", [seg("*sighs*")])
dropped("'you you you you you'", [seg("you you you you you")])
dropped("a repetition loop by compression ratio", [seg("blah blah blah blah blah blah", cr=3.2)])
dropped("'Thanks for watching!' with GOOD numbers", [seg("Thanks for watching!")])
dropped("'Please subscribe to my channel.'", [seg("Please subscribe to my channel.")])
dropped("'Subtitles by the Amara.org community'", [seg("Subtitles by the Amara.org community")])
dropped("punctuation only", [seg("...")])
dropped("a very low logprob guess", [seg("Pass the salt to the horse.", ns=0.1, lp=-2.0)])
dropped("the vocabulary hint echoed back", [seg("CaseOh, Twitch, Minecraft, Alex, Dex.", ns=0.3, lp=-0.6)])
dropped("the vocabulary hint echoed back (longer)", [seg("Minecraft, Alex, Dex, GTA 6, GTA, Grand Theft Auto 6.")])

print("\nMixed and edge cases")
r = clean([seg("Open Notepad."), seg("Thank you.", ns=0.8, lp=-1.3)], prompt=PROMPT)
check("a good segment next to a made-up one: only the good one survives", r.text == "Open Notepad." and len(r.dropped) == 1,
      f"got {r.text!r}")
r = clean([], prompt=PROMPT)
check("no segments at all: empty text, nothing dropped, no crash", r.text == "" and r.dropped == [] and r.segments == 0)
r = clean([seg("")], prompt=PROMPT)
check("an empty segment is ignored", r.text == "")
r = clean([seg("Thank you.", ns=0.8, lp=-1.3)], prompt=PROMPT, enabled=False)
check("FILTER disabled: everything passes through", r.text == "Thank you.")
r = clean([seg("Open Notepad.", ns=0.1, lp=-0.4), seg("And math.", ns=0.3, lp=-0.8)], prompt=PROMPT)
check("stats: worst no_speech and mean logprob", abs(r.no_speech - 0.3) < 1e-9 and abs(r.logprob - (-0.6)) < 1e-9,
      f"{r.no_speech}, {r.logprob}")
r = clean([Seg(text="Hello there.")], prompt=PROMPT)
check("a segment object without the confidence fields still works", r.text == "Hello there.")

print("\nInvariants")
phantoms_with_gate_words = [w for w in stt_filter.PHANTOMS if w in ("yes", "no", "okay", "sure", "yeah", "stop", "cancel",
                                                                   "nope", "go ahead", "yep")]
check("no confirmation word is in the phantom list", phantoms_with_gate_words == [], str(phantoms_with_gate_words))
check("the filter is ON by default", stt_filter.FILTER_ENABLED is True)

print(f"\n{'ALL CHECKS PASSED' if fails == 0 else str(fails) + ' CHECK(S) FAILED'}")
sys.exit(1 if fails else 0)
