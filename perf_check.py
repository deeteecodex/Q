"""perf_check.py - how hard do the island and the aurora hit my machine, and why does the island sometimes jitter?

It runs five scenarios, 8 seconds each (about 1 minute in total), and for each one measures:
  fps       how often the animation timer really fired (60 = perfect)
  stalls    how many frames came later than 25 ms (that is the "jitter" the eye catches)
  worst     the longest gap between two frames
  paint     how long one repaint takes on the GUI thread (average / 95th percentile / worst)
  cpu       CPU time used by this process (100% = one full core)
  ram       working set of this process

Scenarios:
  A  island resting (idle pill)               what the island costs when nothing happens
  B  island busy (bars, card, text)           the heavy case for the island alone
  C  aurora alone                             what the full-screen glow costs
  D  island + aurora together                 what I actually run. If its fps is much lower than B's, the aurora
                                              is stealing frames from the island (both draw on the same GUI thread)
  E  same as D, with Windows' timer set to 1 ms (Windows only). If E is smooth and D is not, the jitter is Windows'
                                              default 15.6 ms timer tick, and the fix is one line at startup

If I wear wired headphones I note which scenario has static (the aurora is the only thing that stresses the GPU here).
The GPU: Q draws with Qt's CPU painter; the graphics card only composites the windows. To see it: Task Manager >
Details > right-click a column header > Select columns > GPU, GPU engine.

Run:  python perf_check.py              (close other heavy apps first for clean numbers)
"""

import ctypes
import math
import os
import statistics
import sys
import time

from PySide6.QtCore import QEventLoop, Qt, QTimer
from PySide6.QtWidgets import QApplication

import theme
from island import StatusIsland
from overlay import AuroraOverlay

SECONDS = 8.0
STALL_MS = 25.0


def timer_resolution_ms():
    """Windows' current timer tick in ms (15.6 by default, 1.0 when some program asked for finer)."""
    try:
        lo, hi, cur = ctypes.c_ulong(), ctypes.c_ulong(), ctypes.c_ulong()
        ctypes.windll.ntdll.NtQueryTimerResolution(ctypes.byref(lo), ctypes.byref(hi), ctypes.byref(cur))
        return cur.value / 10000.0
    except Exception:
        return None


def ram_mb() -> float:
    try:
        class Counters(ctypes.Structure):
            _fields_ = [("cb", ctypes.c_ulong), ("PageFaultCount", ctypes.c_ulong),
                        ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                        ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]
        c = Counters()
        c.cb = ctypes.sizeof(c)
        kernel32, psapi = ctypes.windll.kernel32, ctypes.windll.psapi
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p            # a handle is 64 bits wide: say so, or it is cut
        psapi.GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.POINTER(Counters), ctypes.c_ulong]
        psapi.GetProcessMemoryInfo.restype = ctypes.c_int
        if not psapi.GetProcessMemoryInfo(kernel32.GetCurrentProcess(), ctypes.byref(c), c.cb):
            return float("nan")
        return c.WorkingSetSize / 1e6
    except Exception:
        try:
            import resource
            return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0
        except Exception:
            return float("nan")


class TimedIsland(StatusIsland):
    def __init__(self):
        self.ticks, self.paints = [], []
        super().__init__()

    def _tick(self):
        self.ticks.append(time.perf_counter())
        super()._tick()

    def paintEvent(self, event):
        t = time.perf_counter()
        super().paintEvent(event)
        self.paints.append(time.perf_counter() - t)


class TimedAurora(AuroraOverlay):
    def __init__(self):
        self.ticks, self.paints = [], []
        super().__init__()

    def _tick(self):
        self.ticks.append(time.perf_counter())
        super()._tick()

    def paintEvent(self, event):
        t = time.perf_counter()
        super().paintEvent(event)
        self.paints.append(time.perf_counter() - t)


def pause(ms: int) -> None:
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def stats(name: str, widget) -> dict:
    ticks = widget.ticks
    gaps = [(b - a) * 1000 for a, b in zip(ticks, ticks[1:])]
    paints = sorted(p * 1000 for p in widget.paints)
    if not gaps or not paints:
        return {"name": name, "fps": 0.0, "stalls": 0, "frames": 0, "worst": 0.0, "pavg": 0.0, "p95": 0.0, "pmax": 0.0}
    return {
        "name": name,
        "fps": 1000.0 / statistics.mean(gaps),
        "stalls": sum(1 for g in gaps if g > STALL_MS),
        "frames": len(gaps),
        "worst": max(gaps),
        "pavg": statistics.mean(paints),
        "p95": paints[max(0, int(len(paints) * 0.95) - 1)],
        "pmax": paints[-1],
    }


def drive_island(island: StatusIsland) -> list:
    """A fake busy exchange: levels, thinking, a tool chip, the card with streaming text, then it lingers."""
    fake = QTimer()
    fake.timeout.connect(lambda: island.set_level(abs(math.sin(time.perf_counter() * 3)) ** 1.5))
    fake.start(32)
    steps = [
        (200, island.show_listening),
        (1500, island.show_thinking),
        (1600, lambda: island.begin_exchange("Talk to me about something you would like")),
        (2000, lambda: island.on_tool_started("open_app")),
        (2600, lambda: island.on_tool_finished("open_app", "Opened brave.")),
        (3000, lambda: island.on_speaking_changed(True)),
        (3100, lambda: island.append_reply("I would ask whether Flash has ever learned to bring back the ball.")),
        (4600, lambda: island.append_reply("Or merely perfected the art of looking pleased with himself while you retrieve it.")),
        (6200, lambda: island.append_reply("It is a mystery, and I am paid to solve far smaller ones.")),
        (7400, lambda: island.on_speaking_changed(False)),
    ]
    timers = [fake]
    for ms, fn in steps:
        t = QTimer()
        t.setSingleShot(True)
        t.setTimerType(Qt.TimerType.PreciseTimer)
        t.timeout.connect(fn)
        t.start(ms)
        timers.append(t)
    return timers


def scenario(label: str, use_island: bool, use_aurora: bool, busy: bool, size) -> list:
    print(f"\n--- {label} ---  (listen for static in wired headphones)")
    island = TimedIsland() if use_island else None
    aurora = TimedAurora() if use_aurora else None
    if aurora is not None and size is not None:
        aurora.setGeometry(0, 0, size[0], size[1])
    keep = []
    if aurora is not None:
        aurora.fade_in()
        pause(1200)                       # let the fade-in finish: measure the steady state
        aurora.ticks.clear(); aurora.paints.clear()
    if island is not None:
        island.on_active_changed(True)
        pause(500)
        island.ticks.clear(); island.paints.clear()
        if busy:
            keep = drive_island(island)
    cpu0, wall0 = time.process_time(), time.perf_counter()
    pause(int(SECONDS * 1000))
    cpu = (time.process_time() - cpu0) / (time.perf_counter() - wall0) * 100
    ram = ram_mb()
    rows = []
    if island is not None:
        rows.append(stats("island", island))
    if aurora is not None:
        rows.append(stats("aurora", aurora))
    for r in rows:
        r["cpu"], r["ram"] = cpu, ram
    for t in keep:
        t.stop()
    if island is not None:
        island.on_active_changed(False)
    if aurora is not None:
        aurora.fade_out()
    pause(1600)
    for w in (island, aurora):
        if w is not None:
            w.hide()
            w.deleteLater()
    return rows


def main() -> None:
    app = QApplication(sys.argv)
    theme.apply(app)
    size = None
    if len(sys.argv) > 1 and "x" in sys.argv[1]:       # optional: python perf_check.py 1920x1080 (force the aurora size)
        w, h = sys.argv[1].lower().split("x")
        size = (int(w), int(h))
    screen = app.primaryScreen()
    sg = screen.geometry()
    print(f"screen {sg.width()}x{sg.height()} @ {screen.refreshRate():.0f} Hz | cores {os.cpu_count()} | "
          f"Windows timer tick {timer_resolution_ms()} ms")

    results = []
    results += [("A  island resting", r) for r in scenario("A: island resting", True, False, False, size)]
    results += [("B  island busy", r) for r in scenario("B: island busy", True, False, True, size)]
    results += [("C  aurora alone", r) for r in scenario("C: aurora alone", False, True, False, size)]
    results += [("D  both together", r) for r in scenario("D: island + aurora together", True, True, True, size)]
    if sys.platform == "win32":
        try:
            ctypes.windll.winmm.timeBeginPeriod(1)
            print(f"\n(timeBeginPeriod(1) called: Windows timer tick is now {timer_resolution_ms()} ms)")
            results += [("E  both + 1 ms timer", r)
                        for r in scenario("E: both together, 1 ms Windows timer", True, True, True, size)]
        finally:
            ctypes.windll.winmm.timeBeginPeriod(0)

    print("\n" + "=" * 100)
    print(f"{'scenario':22s}{'part':8s}{'fps':>6s}{'stalls':>10s}{'worst ms':>10s}{'paint avg':>11s}{'p95':>7s}{'max':>7s}"
          f"{'cpu %':>8s}{'RAM MB':>8s}")
    for label, r in results:
        print(f"{label:22s}{r['name']:8s}{r['fps']:6.1f}{r['stalls']:5d}/{r['frames']:<4d}{r['worst']:8.1f}"
              f"{r['pavg']:11.2f}{r['p95']:7.2f}{r['pmax']:7.2f}{r['cpu']:8.1f}{r['ram']:8.0f}")
    print("=" * 100)
    cores = os.cpu_count() or 1
    print(f"(cpu % is of ONE core; divide by {cores} for the share of the whole CPU. paint = GUI-thread time per frame; "
          f"a 60 fps frame has 16.7 ms in total.)")

    def find(label, part):
        return next((r for l, r in results if l.startswith(label) and r["name"] == part), None)

    b, d, c, e = find("B", "island"), find("D", "island"), find("C", "aurora"), find("E", "island")
    print("\nWHAT THIS MEANS")
    if c:
        print(f"- The aurora costs {c['pavg']:.1f} ms of GUI-thread time per frame ({c['pavg'] / 16.7 * 100:.0f}% of a 60 fps "
              f"frame) at {c['fps']:.0f} fps.")
    if b and d:
        if b["fps"] - d["fps"] > 3 or d["stalls"] > b["stalls"] + 5 or d["pavg"] > b["pavg"] * 1.2:
            print(f"- Next to the aurora the island goes from {b['fps']:.0f} fps (paint {b['pavg']:.1f} ms) to {d['fps']:.0f} fps "
                  f"(paint {d['pavg']:.1f} ms): they fight for the same GUI thread. That is the jitter (cause 1: the aurora).")
        else:
            print(f"- The island stays at {d['fps']:.0f} fps next to the aurora: the aurora is not what steals its frames.")
    if d and e:
        if e["fps"] - d["fps"] > 8 or d["stalls"] - e["stalls"] > 20:
            print(f"- With a 1 ms Windows timer the island goes {d['fps']:.0f} -> {e['fps']:.0f} fps: Windows' default timer "
                  f"tick is part of the jitter (cause 2: one line at startup fixes it).")
        else:
            print("- The 1 ms Windows timer changes little: the timer tick is not the problem.")
    da = find("D", "aurora")
    if d and da:
        print(f"- Together they keep the GUI thread busy {(d['pavg'] + da['pavg']) / 16.7 * 100:.0f}% of every 60 fps frame. "
              f"Above about 70% there is no slack, and any extra work (a signal, the garbage collector, a worker thread) "
              f"misses a frame.")
    print("- Q's own drawing is all CPU (Qt's raster painter, one thread). The graphics card only composites the windows "
          "(Windows' DWM), so GPU use here is small; Task Manager > Details > GPU columns shows it for python.exe.")
    print("\nSend me this table (and whether you heard static in any scenario) and I will fix the real cause.")


if __name__ == "__main__":
    main()
