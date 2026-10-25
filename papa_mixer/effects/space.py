"""Time-based effects: echo and reverb."""

import array
import math
import random
import wave
from pathlib import Path

from .base import Effect, Param

IR_RATE = 48000


class Echo(Effect):
    type = "echo"
    name = "Echo"
    params = (
        Param("time", "Time", 20, 1500, 300, "ms", log=True),
        Param("feedback", "Repeats", 0, 90, 35, "%"),
        Param("level", "Echo level", 0, 100, 35, "%"),
    )
    MAX_DELAY = 1.6

    def build(self, g, prefix, values, ctx):
        p = prefix
        g.add(f"{p}_in", "copy")
        g.add(f"{p}_delay", "delay", config={"max-delay": self.MAX_DELAY})
        g.add(f"{p}_mix", "mixer")
        g.link(f"{p}_in:Out", f"{p}_mix:In 1")
        g.link(f"{p}_in:Out", f"{p}_delay:In")
        g.link(f"{p}_delay:Out", f"{p}_mix:In 2")
        return f"{p}_in:In", f"{p}_mix:Out"

    def controls(self, prefix, values):
        p = prefix
        return {
            f"{p}_delay:Delay (s)": values["time"] / 1000,
            f"{p}_delay:Feedback": values["feedback"] / 100,
            f"{p}_mix:Gain 1": 1.0,
            f"{p}_mix:Gain 2": values["level"] / 100,
        }

    def summary(self, values):
        return f"{self.name} {round(values['time'])} ms"


class Reverb(Effect):
    """Convolution with a synthetic room: decaying noise that gets darker."""

    type = "reverb"
    name = "Reverb"
    params = (
        Param("size", "Room size", 0, 100, 50, "%", restart=True),
        Param("mix", "Mix", 0, 100, 25, "%"),
    )

    def build(self, g, prefix, values, ctx):
        p = prefix
        ir = room_impulse(ctx.ir_dir, values["size"])
        ctx.files.append(ir)
        g.add(f"{p}_in", "copy")
        g.add(f"{p}_room", "convolver", config={"filename": str(ir), "gain": impulse_gain(ir)})
        g.add(f"{p}_mix", "mixer")
        g.link(f"{p}_in:Out", f"{p}_mix:In 1")
        g.link(f"{p}_in:Out", f"{p}_room:In")
        g.link(f"{p}_room:Out", f"{p}_mix:In 2")
        return f"{p}_in:In", f"{p}_mix:Out"

    def controls(self, prefix, values):
        mix = values["mix"] / 100
        return {f"{prefix}_mix:Gain 1": 1 - mix, f"{prefix}_mix:Gain 2": mix}

    def summary(self, values):
        return f"{self.name} {round(values['size'])} %"


def decay_time(size: float) -> float:
    """Room size 0-100 % to RT60 in seconds (0.3 s to 3.5 s)."""
    return 0.3 + 3.2 * (size / 100) ** 1.5


def room_impulse(directory: Path, size: float) -> Path:
    size = round(size)
    path = directory / f"room-{size:03d}.wav"
    if path.exists():
        return path
    directory.mkdir(parents=True, exist_ok=True)

    rt60 = decay_time(size)
    n = int(min(rt60 * 1.2, 4.0) * IR_RATE)
    rng = random.Random(size)
    predelay = int(0.012 * IR_RATE)
    samples = [0.0] * n
    # A few early reflections, then a diffuse tail.
    for _ in range(8):
        t = rng.randint(predelay, int(0.07 * IR_RATE))
        samples[t] += rng.uniform(-0.6, 0.6)
    bright, dark = math.exp(-2 * math.pi * 9000 / IR_RATE), math.exp(-2 * math.pi * 1500 / IR_RATE)
    y = 0.0
    for i in range(predelay, n):
        t = i / IR_RATE
        k = bright + (dark - bright) * min(1.0, t / rt60)
        y = (1 - k) * rng.gauss(0, 1) + k * y
        samples[i] += y * math.exp(-6.91 * t / rt60)
    energy = math.sqrt(sum(s * s for s in samples)) or 1.0
    peak = max(abs(s) for s in samples) / energy
    scale = 32767 / max(peak, 1e-9)
    pcm = array.array("h", (int(max(-32767, min(32767, s / energy * scale))) for s in samples))

    tmp = path.with_suffix(".tmp")
    with wave.open(str(tmp), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(IR_RATE)
        w.writeframes(pcm.tobytes())
    tmp.replace(path)
    # The file is stored at full scale; the convolver gain puts the energy back to 1.
    (directory / f"room-{size:03d}.gain").write_text(f"{1 / scale * 32767:.9g}\n")
    return path


def impulse_gain(path: Path) -> float:
    try:
        return float(path.with_suffix(".gain").read_text())
    except (OSError, ValueError):
        return 1.0
