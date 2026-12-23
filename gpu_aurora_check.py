"""gpu_aurora_check.py - can the aurora run on the GPU, and on WHICH GPU, on this machine?

An isolated check, like gpu_check.py: it does not touch Q. It opens ONE transparent, click-through, always-on-top
full-screen window (like the aurora) whose picture is drawn entirely by a small shader on the graphics card: the wavy
glowing border, the colors travelling around the screen, the loudness swell (faked). Nothing is painted by the CPU.
(Bubbles are left out here; they come later if this works.)

It prints: the Qt version, the graphics API Qt picked (it should say Direct3D11), Qt's own log lines about the
adapter, and after the run: frames per second (a GPU window is paced by the monitor, so it should be close to the
refresh rate: 144 here), stalls, and the CPU it used (the CPU aurora uses about 160% of a core; this should be a few %).

Which GPU: Qt takes the default adapter. To force another one:
    python gpu_aurora_check.py --adapter 0       (often the integrated GPU)
    python gpu_aurora_check.py --adapter 1       (often the NVIDIA card)
Watch Task Manager > Performance while it runs: the GPU that shows activity (the "3D" graph) is the one that drew it.
The iGPU is the one I want for the aurora: Whisper (CUDA) already works the NVIDIA card.

The shader has to be compiled once with Qt's own tool (pyside6-qsb, part of the full PySide6 install). The result goes
into gpu_check_out/ next to this script. If that step fails, the message says what to install.

Run:  python gpu_aurora_check.py            (15 seconds; Ctrl+C stops it earlier)
"""

import argparse
import os
import signal
import statistics
import subprocess
import sys
import time
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--adapter", type=int, default=None, help="force a Direct3D adapter index (0, 1, ...)")
parser.add_argument("--seconds", type=float, default=15.0)
args = parser.parse_args()

# These must be set before Qt starts.
if args.adapter is not None:
    os.environ["QT_D3D_ADAPTER_INDEX"] = str(args.adapter)
os.environ.setdefault("QSG_INFO", "1")                      # Qt prints the graphics API and the adapter it chose
os.environ.setdefault("QT_LOGGING_RULES", "qt.rhi.general=true;qt.scenegraph.general=true")   # adapter lines only: no per-frame spam

HERE = Path(__file__).parent
OUT = HERE / "gpu_check_out"
OUT.mkdir(exist_ok=True)

try:
    import theme
    BLACK, WHITE, RED = theme.aurora_colors()
except Exception:
    BLACK, WHITE, RED = (0, 0, 0), (255, 255, 255), (255, 25, 25)


def hexcolor(c) -> str:
    return "#%02x%02x%02x" % tuple(int(v) for v in c[:3])


FRAG = """#version 440
layout(location = 0) in vec2 qt_TexCoord0;
layout(location = 0) out vec4 fragColor;
layout(std140, binding = 0) uniform buf {
    mat4 qt_Matrix;
    float qt_Opacity;
    float time;
    float level;
    float presence;
    float phase;
    vec2 resolution;
    vec4 cRed;
    vec4 cWhite;
    vec4 cBlack;
};

const float PI = 3.14159265;
const float THICK = 18.0;       // the same numbers as the CPU aurora (overlay.py)
const float WAVELEN = 420.0;

vec3 ramp(float t) {            // red -> black -> white -> black -> red, like the conical gradient
    t = fract(t);
    if (t < 0.25) return mix(cRed.rgb, cBlack.rgb, t / 0.25);
    if (t < 0.50) return mix(cBlack.rgb, cWhite.rgb, (t - 0.25) / 0.25);
    if (t < 0.75) return mix(cWhite.rgb, cBlack.rgb, (t - 0.50) / 0.25);
    return mix(cBlack.rgb, cRed.rgb, (t - 0.75) / 0.25);
}

void main() {
    vec2 p = qt_TexCoord0 * resolution;
    float w = resolution.x;
    float h = resolution.y;
    float dx = min(p.x, w - p.x);
    float dy = min(p.y, h - p.y);
    float d = min(dx, dy);                      // distance to the nearest screen edge
    float s;                                    // distance along the screen edge (top -> right -> bottom -> left)
    if (dx < dy) s = (p.x < w * 0.5) ? (2.0 * w + h + (h - p.y)) : (w + p.y);
    else         s = (p.y < h * 0.5) ? p.x : (w + h + (w - p.x));

    float k = 2.0 * PI / WAVELEN;
    float wave = 0.65 * sin(k * s + phase * 2.0) + 0.35 * sin(2.3 * k * s - phase * 2.9);
    float shake = level * 2.0 * sin(0.11 * s + time * 20.0);
    float base = THICK * (0.6 + 0.9 * level);   // louder -> thicker
    float amp = THICK * (0.25 + 0.9 * level);   // louder -> taller waves
    float depth = max(0.0, (base + amp * wave + shake) * presence);

    // three layers: two wide faint glows under a solid core, each with a 1 px soft edge
    float a1 = clamp(depth * 2.4 - d + 0.5, 0.0, 1.0) * 0.10;
    float a2 = clamp(depth * 1.7 - d + 0.5, 0.0, 1.0) * 0.18;
    float a3 = clamp(depth * 1.0 - d + 0.5, 0.0, 1.0) * 0.95;
    float a = (1.0 - (1.0 - a1) * (1.0 - a2) * (1.0 - a3)) * presence;

    vec2 c = p - 0.5 * resolution;
    float ang = atan(-c.y, c.x);                // counter-clockwise from 3 o'clock, like QConicalGradient
    vec3 col = ramp(ang / (2.0 * PI) - time * 30.0 / 360.0);   // the colors travel 30 degrees per second
    fragColor = vec4(col * a, a) * qt_Opacity;  // premultiplied alpha
}
"""

QML = """import QtQuick

Item {
    ShaderEffect {
        id: fx
        anchors.fill: parent
        property real time: 0
        property real level: Math.max(0, Math.min(1, 0.5 + 0.35 * Math.sin(time * 1.1) + 0.15 * Math.sin(time * 5.3)))
        property real presence: 1
        property real phase: time * 0.4
        property vector2d resolution: Qt.vector2d(width, height)
        property color cRed: "%s"
        property color cWhite: "%s"
        property color cBlack: "%s"
        fragmentShader: Qt.resolvedUrl("aurora_check.frag.qsb")
        NumberAnimation on time { from: 0; to: 100000; duration: 100000000; loops: Animation.Infinite }
    }
}
""" % (hexcolor(RED), hexcolor(WHITE), hexcolor(BLACK))


def compile_shader() -> Path:
    src, dst = OUT / "aurora_check.frag", OUT / "aurora_check.frag.qsb"
    src.write_text(FRAG, encoding="utf-8")
    (OUT / "aurora_check.qml").write_text(QML, encoding="utf-8")
    code = ("import sys; from PySide6.scripts.pyside_tool import qsb; "
            "sys.argv = ['pyside6-qsb'] + sys.argv[1:]; qsb()")
    cmd = [sys.executable, "-c", code, "--glsl", "100 es,120,150", "--hlsl", "50", "--msl", "12",
           "-o", str(dst), str(src)]
    print("compiling the shader with pyside6-qsb ...")
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0 or not dst.exists():
        print("\nCOULD NOT COMPILE THE SHADER.")
        print((r.stdout + r.stderr).strip()[-1500:])
        print("\nThe shader compiler (qsb) ships with the full PySide6 package. Try:  uv pip install --no-cache "
              "PySide6  (not only PySide6-Essentials), then run this again. If it still fails, tell me this output.")
        sys.exit(1)
    print(f"  ok: {dst.name} ({dst.stat().st_size} bytes)")
    return OUT / "aurora_check.qml"


def list_gpus() -> None:
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command",
                            "Get-CimInstance Win32_VideoController | ForEach-Object { $_.Name }"],
                           capture_output=True, text=True, timeout=15)
        names = [n.strip() for n in r.stdout.splitlines() if n.strip()]
        print("GPUs Windows knows:", " | ".join(names) if names else "(could not list them)")
    except Exception as exc:
        print(f"GPUs Windows knows: (could not list them: {exc})")


def main() -> None:
    qml_path = compile_shader()

    from PySide6 import __version__ as pyside_version
    from PySide6.QtCore import QLibraryInfo, Qt, QTimer, QUrl
    from PySide6.QtGui import QColor, QGuiApplication
    from PySide6.QtQuick import QQuickView, QQuickWindow

    app = QGuiApplication(sys.argv)
    QQuickWindow.setDefaultAlphaBuffer(True)        # the window needs per-pixel transparency
    signal.signal(signal.SIGINT, signal.SIG_DFL)

    screen = app.primaryScreen()
    refresh = screen.refreshRate()
    print(f"PySide6 {pyside_version} | Qt {QLibraryInfo.version().toString()} | screen "
          f"{screen.geometry().width()}x{screen.geometry().height()} @ {refresh:.0f} Hz")
    list_gpus()
    if args.adapter is not None:
        print(f"forcing Direct3D adapter index {args.adapter} (QT_D3D_ADAPTER_INDEX)")

    view = QQuickView()
    view.setFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool
                  | Qt.WindowType.WindowTransparentForInput | Qt.WindowType.WindowDoesNotAcceptFocus)
    view.setColor(QColor(0, 0, 0, 0))
    view.setResizeMode(QQuickView.ResizeMode.SizeRootObjectToView)
    geo = screen.geometry()
    geo.setHeight(geo.height() - 1)                 # the same 1 px taskbar gap as the CPU aurora
    view.setGeometry(geo)
    view.setSource(QUrl.fromLocalFile(str(qml_path)))
    if view.status() == QQuickView.Status.Error:
        print("QML error:", [e.toString() for e in view.errors()])
        sys.exit(1)

    swaps: list[float] = []
    view.frameSwapped.connect(lambda: swaps.append(time.perf_counter()))
    view.show()

    def report_api() -> None:
        ri = view.rendererInterface()
        print(f"\ngraphics API in use: {ri.graphicsApi().name if ri is not None else 'unknown (not initialised?)'}")
        print("(Look above for Qt's own lines about the adapter / device it chose.)\n")

    QTimer.singleShot(1500, report_api)

    state = {}

    def start_measure() -> None:
        swaps.clear()
        state["cpu0"], state["wall0"] = time.process_time(), time.perf_counter()
        print(f"measuring for {args.seconds:.0f} s ... (watch Task Manager > Performance for which GPU is busy)")

    def finish() -> None:
        wall = time.perf_counter() - state["wall0"]
        cpu = (time.process_time() - state["cpu0"]) / wall * 100
        gaps = [(b - a) * 1000 for a, b in zip(swaps, swaps[1:])]
        view.hide()
        print("\n" + "=" * 70)
        if len(gaps) < 10:
            print("Hardly any frames were drawn: the GPU window did not render. Tell me the lines printed above.")
        else:
            fps = 1000.0 / statistics.mean(gaps)
            budget = 1000.0 / refresh if refresh else 16.7
            stalls = sum(1 for g in gaps if g > max(25.0, budget * 2.5))
            print(f"frames {len(gaps) + 1} in {wall:.1f} s -> {fps:.0f} fps (monitor {refresh:.0f} Hz) | "
                  f"stalls {stalls} | worst gap {max(gaps):.0f} ms | CPU {cpu:.1f}% of one core")
        print("=" * 70)
        print("WHAT THIS MEANS")
        print("- fps near the monitor's refresh rate and a few % CPU: the GPU path works, paced by the display "
              "(no uneven 60-on-144 judder). The CPU aurora used about 160% of a core.")
        print("- Which GPU drew it: the line 'graphics API' and Qt's adapter lines above, and the Task Manager graph. "
              "Try the other one with  --adapter 0  /  --adapter 1.")
        print("- Did the glow look like the aurora (wavy border, colors travelling, swelling)? Bubbles come later.")
        print("\nSend me this output and what you saw.")
        app.quit()

    QTimer.singleShot(2500, start_measure)
    QTimer.singleShot(int(2500 + args.seconds * 1000), finish)
    ticker = QTimer()                                # lets Ctrl+C reach Python while Qt is running
    ticker.start(200)
    ticker.timeout.connect(lambda: None)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
