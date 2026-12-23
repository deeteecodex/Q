"""confirm_check.py - proves the spoken confirmation gate WITHOUT the mic, the voice or the API.

Nothing real runs. It checks, in order:
  A  parse_answer(): what counts as yes, no and unclear
  B  the gate, with a fake "brain thread" asking and a fake "me" answering:
       yes, no, unclear, silence, pause/dismiss, a second question while one waits, the hard cap,
       the voice never reporting, and the ONE-SHOT rule (a late yes approves nothing)
  C  the decision record: counts, streak, persistence on disk, the lines for the system prompt
  D  Q's questions: the plain, the "you refused this before" and the "you keep approving this" wording

Run:  python confirm_check.py        (a few seconds, free)
"""

import sys
import tempfile
import threading
import time
from pathlib import Path

from PySide6.QtCore import QCoreApplication

import confirm
from confirm import ConfirmGate, DecisionLog, parse_answer

app = QCoreApplication(sys.argv)
fails = 0


def check(label: str, ok: bool, extra: str = "") -> None:
    global fails
    fails += 0 if ok else 1
    print(f"  {'PASS' if ok else 'FAIL'}  {label}" + (f"   ({extra})" if extra else ""))


def pump(seconds: float) -> None:
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        time.sleep(0.005)


def wait_for(cond, timeout: float = 3.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.005)
    return False


def ask_in_thread(gate: ConfirmGate, name: str = "demo_risky", summary: str = "run the harmless demo"):
    """The brain's worker thread asking: returns (result box, thread)."""
    box: dict = {}
    t = threading.Thread(target=lambda: box.update(v=gate.request(name, {}, summary)), daemon=True)
    t.start()
    return box, t


def finished_question(gate: ConfirmGate, spoken: list) -> None:
    """Wait until the question was spoken, then pretend the voice started and finished it."""
    wait_for(lambda: len(spoken) > 0)
    gate.on_speaking_changed(True)
    gate.on_speaking_changed(False)


tmp = Path(tempfile.mkdtemp())

print("\nA. parse_answer")
cases = [
    ("Yes.", "yes"), ("yeah go ahead", "yes"), ("Yes, do it.", "yes"), ("go ahead", "yes"), ("Absolutely.", "yes"),
    ("okay", "yes"), ("sure thing", "yes"), ("please do", "yes"),
    ("No.", "no"), ("no, don't", "no"), ("yes but no wait", "no"), ("stop", "no"), ("cancel that", "no"),
    ("not really", "no"), ("I don't know", "no"), ("do not do it", "no"), ("Don\u2019t.", "no"),
    ("what time is it", "unclear"), ("hmm", "unclear"), ("", "unclear"),
    ("yes please go ahead and do it now thanks a lot", "unclear"),
]
for text, want in cases:
    got = parse_answer(text)
    check(f"{text!r} -> {want}", got == want, f"got {got}")

print("\nB. the gate")
log = DecisionLog(tmp / "decisions.json")
gate = ConfirmGate(log=log)
spoken: list = []
started: list = []
outcomes: list = []
gate.speak_requested.connect(spoken.append)
gate.pending_started.connect(lambda n, s: started.append((n, s)))
gate.resolved.connect(lambda n, o: outcomes.append(o))


def reset() -> None:
    spoken.clear(); started.clear(); outcomes.clear()


# B1 yes
reset()
box, t = ask_in_thread(gate)
finished_question(gate, spoken)
check("the question was spoken and shown", len(spoken) == 1 and started == [("demo_risky", "run the harmless demo")],
      spoken[0] if spoken else "nothing spoken")
check("waiting_for_answer is True while Q waits", gate.waiting_for_answer())
check("'Yes, go ahead.' is consumed", gate.try_answer("Yes, go ahead."))
t.join(2)
check("the worker thread got an approval", box.get("v") is not None and box["v"].approved and box["v"].outcome == "approved")
check("ONE-SHOT: a second yes is not consumed and approves nothing", gate.try_answer("yes") is False)
check("nothing is pending any more", not gate.waiting_for_answer())

# B2 no
reset()
box, t = ask_in_thread(gate)
finished_question(gate, spoken)
check("'No.' is consumed", gate.try_answer("No."))
t.join(2)
check("a no is a denial", not box["v"].approved and box["v"].outcome == "denied", box["v"].reason)

# B3 unclear
reset()
box, t = ask_in_thread(gate)
finished_question(gate, spoken)
check("an unrelated sentence is consumed too", gate.try_answer("What time is it?"))
t.join(2)
check("...and counts as not approved", not box["v"].approved and box["v"].outcome == "unclear", box["v"].reason)

# B4 silence
reset()
confirm.ANSWER_TIMEOUT_S = 0.3
box, t = ask_in_thread(gate)
finished_question(gate, spoken)
wait_for(lambda: "v" in box, 3)          # pump the event loop while waiting: the gate's timers run on it
check("silence after the question cancels it", box.get("v") is not None and box["v"].outcome == "no_answer")
check("a yes that arrives too late approves nothing", gate.try_answer("yes") is False)
confirm.ANSWER_TIMEOUT_S = 10.0

# B5 pause / dismiss
reset()
box, t = ask_in_thread(gate)
finished_question(gate, spoken)
gate.cancel("I paused Q")
t.join(2)
check("pausing cancels the pending question", box["v"].outcome == "cancelled" and box["v"].reason == "I paused Q")

# B6 busy
reset()
box1, t1 = ask_in_thread(gate)
wait_for(lambda: len(spoken) > 0)
box2, t2 = ask_in_thread(gate, "other", "do something else")
t2.join(2)
check("a second question while one waits is refused at once", box2["v"].outcome == "busy")
gate.cancel("test over")
t1.join(2)
check("the first one is released by cancel", box1["v"].outcome == "cancelled")

# B7 the voice never reports: the fallback opens the answer window
reset()
confirm.SPEAK_FALLBACK_S, confirm.ANSWER_TIMEOUT_S = 0.2, 0.2
box, t = ask_in_thread(gate)
wait_for(lambda: "v" in box, 3)
check("no voice events: fallback window then timeout", box.get("v") is not None and box["v"].outcome == "no_answer")
confirm.SPEAK_FALLBACK_S, confirm.ANSWER_TIMEOUT_S = 20.0, 10.0

# B8 hard cap (the main thread never answers and never arms)
reset()
confirm.HARD_CAP_S, confirm.SPEAK_FALLBACK_S = 0.4, 50.0
box, t = ask_in_thread(gate)
wait_for(lambda: "v" in box, 3)
check("the hard cap releases the worker thread", box.get("v") is not None and box["v"].outcome == "no_answer")
confirm.HARD_CAP_S, confirm.SPEAK_FALLBACK_S = 45.0, 20.0
gate.cancel("cleanup")
pump(0.05)

# B9 through tools.run_tool: risky tool, yes / no / no gate
import tools  # noqa: E402
from tools import demo_risky  # noqa: E402

check("demo_risky stays off by default (Q never hears about it)", demo_risky.ENABLED is False)
tools._BY_NAME["demo_risky"] = demo_risky       # register it just for this check
confirm.ANSWER_TIMEOUT_S = 5.0
reset()
box = {}
t = threading.Thread(target=lambda: box.update(r=tools.run_tool("demo_risky", "{}", confirm=gate.request)), daemon=True)
t.start()
finished_question(gate, spoken)
gate.try_answer("yes")
t.join(2)
check("run_tool: a yes runs the tool", box["r"].startswith("The demo action ran"), box["r"])
reset()
box = {}
t = threading.Thread(target=lambda: box.update(r=tools.run_tool("demo_risky", "{}", confirm=gate.request)), daemon=True)
t.start()
finished_question(gate, spoken)
gate.try_answer("no")
t.join(2)
check("run_tool: a no comes back as Cancelled and nothing ran",
      box["r"].startswith("Cancelled: I said no") and "demo action ran" not in box["r"], box["r"])
check("run_tool: without a gate a risky tool is refused",
      tools.run_tool("demo_risky", "{}").startswith("Refused"))
check("run_tool: a normal tool is unaffected (open_app refuses an unknown app)",
      tools.run_tool("open_app", '{"app": "photoshop"}', confirm=gate.request).startswith("Refused"))
del tools._BY_NAME["demo_risky"]
confirm.ANSWER_TIMEOUT_S = 10.0

print("\nC. the decision record")
check("approved 1 (B1) and 1 (run_tool yes)", log.counts("demo_risky")[0] == 2, str(log.counts("demo_risky")))
check("denied count includes the no answers", log.counts("demo_risky")[1] == 2, str(log.counts("demo_risky")))
reloaded = DecisionLog(tmp / "decisions.json")
check("it persists on disk", reloaded.counts("demo_risky") == log.counts("demo_risky"))
block = log.prompt_block()
check("the prompt block mentions the tool and is short", "demo_risky" in block and len(block) < 900, f"{len(block)} chars")
print("\n--- what Q's system prompt gets ---\n" + block + "\n-----------------------------------")
check("an empty log gives an empty block", DecisionLog(tmp / "other.json").prompt_block() == "")
(tmp / "broken.json").write_text("{not json", encoding="utf-8")
check("a damaged file starts fresh instead of crashing", DecisionLog(tmp / "broken.json").counts("x") == (0, 0))

print("\nD. Q's questions (these are the lines you can tweak in confirm.py)")
fresh = ConfirmGate(log=DecisionLog(tmp / "d.json"))
print("  plain:")
for _ in range(3):
    print("    " + fresh._question("delete_file", "delete report.docx"))
fresh.log.record("delete_file", "delete report.docx", "denied")
print("  after I refused it once:")
print("    " + fresh._question("delete_file", "delete report.docx"))
fresh.log.record("delete_file", "delete report.docx", "denied")
print("  after twice:")
print("    " + fresh._question("delete_file", "delete report.docx"))
for _ in range(4):
    fresh.log.record("open_vault", "open the vault", "approved")
fresh._rng.seed(1)
print("  after approving something 4 times (shows up about half the time):")
for _ in range(4):
    print("    " + fresh._question("open_vault", "open the vault"))
lines_ok = all("{" not in fresh._question("delete_file", "x") for _ in range(10))
check("no unfilled {placeholders} in any line", lines_ok)

print(f"\n{'ALL CHECKS PASSED' if fails == 0 else str(fails) + ' CHECK(S) FAILED'}")
sys.exit(1 if fails else 0)
