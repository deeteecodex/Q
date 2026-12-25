#version 440
// The aurora's glowing wavy border, drawn entirely on the GPU (the CPU version is overlay.py).
// Compiled once to aurora.frag.qsb by overlay_gpu.py (pyside6-qsb); edit this file and it recompiles on the next start.
layout(location = 0) in vec2 qt_TexCoord0;
layout(location = 0) out vec4 fragColor;
layout(std140, binding = 0) uniform buf {
    mat4 qt_Matrix;
    float qt_Opacity;
    float time;          // seconds, driven by the display's vsync
    float level;         // loudness 0..1 (mic while listening, Q's voice while speaking)
    float presence;      // 0 = hidden, 1 = fully shown (fades in and out), times the "paused" dimming
    float phase;         // wave phase
    float thick;         // base border depth in px (THICKNESS in overlay.py)
    float wavelen;       // distance between wave crests in px (WAVELENGTH_PX)
    float gradspeed;     // degrees per second the colors travel around the screen (GRADIENT_SPEED)
    float spinOffset;    // extra rotation in degrees for the Eyes & Hands roundabout spin
    vec2 resolution;
    vec4 cRed;
    vec4 cWhite;
    vec4 cBlack;
};

const float PI = 3.14159265;

vec3 ramp(float t) {            // red -> black -> white -> black -> red, like the conical gradient of the CPU aurora
    t = fract(t);
    if (t < 0.25) return mix(cRed.rgb, cBlack.rgb, t / 0.25);
    if (t < 0.50) return mix(cBlack.rgb, cWhite.rgb, (t - 0.25) / 0.25);
    if (t < 0.75) return mix(cWhite.rgb, cBlack.rgb, (t - 0.50) / 0.25);
    return mix(cBlack.rgb, cRed.rgb, (t - 0.75) / 0.25);
}

void main() {
    vec2 uv = qt_TexCoord0;
    vec2 p = uv * resolution;
    float d = p.y;                              // top-edge skylight only (y = 0)
    float s = p.x;                              // distance along the top edge

    // horizontal bell curve: tapers smoothly to 0 well before the left and right bezels
    float horiz = smoothstep(0.02, 0.28, uv.x) * (1.0 - smoothstep(0.72, 0.98, uv.x));
    float effThick = thick * (0.15 + 0.85 * horiz);

    float k = 2.0 * PI / wavelen;
    float wave = 0.65 * sin(k * s + phase * 2.0) + 0.35 * sin(2.3 * k * s - phase * 2.9);
    float shake = level * 2.0 * sin(0.11 * s + time * 20.0);
    float base = effThick * (0.6 + 0.9 * level);   // louder -> thicker
    float amp = effThick * (0.25 + 0.9 * level);   // louder -> taller waves
    float depth = max(0.0, (base + amp * wave + shake) * presence);

    // three layers: two wide faint glows under a solid core, each with a 1 px soft edge
    float a1 = clamp(depth * 2.4 - d + 0.5, 0.0, 1.0) * 0.10;
    float a2 = clamp(depth * 1.7 - d + 0.5, 0.0, 1.0) * 0.18;
    float a3 = clamp(depth * 1.0 - d + 0.5, 0.0, 1.0) * 0.95;
    float a = (1.0 - (1.0 - a1) * (1.0 - a2) * (1.0 - a3)) * presence * horiz;

    vec2 c = p - 0.5 * resolution;
    float ang = atan(-c.y, c.x);                // counter-clockwise from 3 o'clock, like QConicalGradient
    vec3 col = ramp(ang / (2.0 * PI) - (time * gradspeed + spinOffset) / 360.0);
    fragColor = vec4(col * a, a) * qt_Opacity;  // premultiplied alpha
}
