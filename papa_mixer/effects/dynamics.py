"""Level-dependent effects: noise gate, compressor, de-esser, auto volume, limiter, saturation."""

import math

from .base import Effect, NativeEffect, Param, db_to_gain


def _gain_stage(g, p, envelope_port):
    """envelope (linear) -> level -> gain curve -> linear gain, into p_apply:In 2."""
    g.add(f"{p}_level", "log")
    g.add(f"{p}_offset", "linear")
    g.add(f"{p}_curve", "linear")
    g.add(f"{p}_limit", "clamp")
    g.add(f"{p}_makeup", "linear")
    g.add(f"{p}_gain", "exp")
    g.add(f"{p}_apply", "mult")
    g.link(envelope_port, f"{p}_level:In")
    for a, b in (("level", "offset"), ("offset", "curve"), ("curve", "limit"), ("limit", "makeup"), ("makeup", "gain")):
        g.link(f"{p}_{a}:Out", f"{p}_{b}:In")
    g.link(f"{p}_gain:Out", f"{p}_apply:In 2")


def _gain_controls(p, threshold, slope, floor, makeup=0.0):
    """gain dB = clamp(slope·(level - threshold), floor, 0) + makeup.

    Everything is computed in bels (dB / 20) because PipeWire clamps these
    controls to ±10. The level is scaled by π/2 so that a sine reads as its
    peak: the average of a rectified sine is 2/π of its peak.
    """
    return {
        f"{p}_level:Base": 10.0, f"{p}_level:M1": math.pi / 2, f"{p}_level:M2": 1.0,
        f"{p}_offset:Mult": 1.0, f"{p}_offset:Add": -threshold / 20,
        f"{p}_curve:Mult": slope, f"{p}_curve:Add": 0.0,
        f"{p}_limit:Min": floor / 20, f"{p}_limit:Max": 0.0,
        f"{p}_makeup:Mult": 1.0, f"{p}_makeup:Add": makeup / 20,
        f"{p}_gain:Base": 10.0,
    }


def _lowpass_freq(ms: float) -> float:
    return 1 / (2 * math.pi * ms / 1000)


class NoiseGate(Effect):
    """Closes below the threshold (a steep downward expander).

    PipeWire's own noisegate filter cannot be used: in 1.6 its level input
    defaults to 0 instead of "measure it yourself", so it never opens.
    Envelope: the louder of a fast follower (quick opening) and a slow one
    (the release).
    """

    type = "gate"
    name = "Noise gate"
    params = (
        Param("threshold", "Threshold", -80, -10, -50, "dB"),
        Param("release", "Release", 20, 1000, 150, "ms", log=True),
    )
    SLOPE = 6.0  # dB of attenuation per dB below the threshold

    def build(self, g, prefix, values, ctx):
        p = prefix
        g.add(f"{p}_in", "copy")
        g.add(f"{p}_abs", "abs")
        g.add(f"{p}_fast", "bq_lowpass")
        g.add(f"{p}_slow", "bq_lowpass")
        g.add(f"{p}_env", "max")
        g.link(f"{p}_in:Out", f"{p}_abs:In")
        g.link(f"{p}_abs:Out", f"{p}_fast:In")
        g.link(f"{p}_abs:Out", f"{p}_slow:In")
        g.link(f"{p}_fast:Out", f"{p}_env:In 1")
        g.link(f"{p}_slow:Out", f"{p}_env:In 2")
        _gain_stage(g, p, f"{p}_env:Out")
        g.link(f"{p}_in:Out", f"{p}_apply:In 1")
        return f"{p}_in:In", f"{p}_apply:Out"

    def controls(self, prefix, values):
        p = prefix
        return {
            f"{p}_fast:Freq": 60.0, f"{p}_fast:Q": 0.7071,
            f"{p}_slow:Freq": _lowpass_freq(values["release"]), f"{p}_slow:Q": 0.7071,
            **_gain_controls(p, values["threshold"], self.SLOPE, -90.0),
        }


class Compressor(Effect):
    """A feed-forward compressor made of PipeWire's builtin math filters.

    level  = 20·log10(lowpass(|x|))                 envelope in dBFS
    gain   = clamp((1 - 1/ratio)·(threshold - level), -80, 0) + makeup
    output = x · 10^(gain / 20)
    """

    type = "compressor"
    name = "Compressor"
    params = (
        Param("threshold", "Threshold", -60, 0, -20, "dB"),
        Param("ratio", "Ratio", 1.2, 20, 4, ":1", step=0.1),
        Param("response", "Response", 2, 200, 20, "ms", log=True),
        Param("makeup", "Makeup", 0, 24, 0, "dB", step=0.5),
    )

    def build(self, g, prefix, values, ctx):
        p = prefix
        g.add(f"{p}_in", "copy")
        g.add(f"{p}_abs", "abs")
        g.add(f"{p}_env", "bq_lowpass")
        g.link(f"{p}_in:Out", f"{p}_abs:In")
        g.link(f"{p}_abs:Out", f"{p}_env:In")
        _gain_stage(g, p, f"{p}_env:Out")
        g.link(f"{p}_in:Out", f"{p}_apply:In 1")
        return f"{p}_in:In", f"{p}_apply:Out"

    def controls(self, prefix, values):
        p = prefix
        return {
            f"{p}_env:Freq": _lowpass_freq(values["response"]), f"{p}_env:Q": 0.7071,
            **_gain_controls(p, values["threshold"], 1 / values["ratio"] - 1, -80.0, values["makeup"]),
        }

    def summary(self, values):
        return f"{self.name} {values['ratio']:.1f}:1"


class DeEsser(Effect):
    """Turns the hiss of s and sh down: the band above the frequency, when it gets loud.

    in ─┬─> low-pass ───────────────────────────────────┐
        ├─> in - low-pass (the hiss) ─> × gain ─────────┴─> out
        └─> high-pass ×2 ─> |x| ─> envelope ─> gain curve ─┘

    Untouched, low-pass + (in - low-pass) is the input exactly. What is turned
    down falls off slowly below the frequency (6 dB an octave), so the hiss is
    listened for through a steeper high-pass (24 dB an octave): loud vowels do
    not set it off.
    """

    type = "deesser"
    name = "De-esser"
    params = (
        Param("freq", "Frequency", 3000, 10000, 6000, "Hz", log=True),
        Param("threshold", "Threshold", -60, 0, -30, "dB"),
        Param("range", "Max reduction", 0, 24, 12, "dB"),
    )
    RATIO = 4.0
    RESPONSE = 3.0  # ms

    def build(self, g, prefix, values, ctx):
        p = prefix
        g.add(f"{p}_in", "copy")
        g.add(f"{p}_low", "bq_lowpass")
        g.add(f"{p}_hiss", "mixer")
        g.add(f"{p}_side1", "bq_highpass")
        g.add(f"{p}_side2", "bq_highpass")
        g.add(f"{p}_abs", "abs")
        g.add(f"{p}_env", "bq_lowpass")
        g.add(f"{p}_out", "mixer")
        g.link(f"{p}_in:Out", f"{p}_low:In")
        g.link(f"{p}_in:Out", f"{p}_hiss:In 1")
        g.link(f"{p}_low:Out", f"{p}_hiss:In 2")
        g.link(f"{p}_in:Out", f"{p}_side1:In")
        g.link(f"{p}_side1:Out", f"{p}_side2:In")
        g.link(f"{p}_side2:Out", f"{p}_abs:In")
        g.link(f"{p}_abs:Out", f"{p}_env:In")
        _gain_stage(g, p, f"{p}_env:Out")
        g.link(f"{p}_hiss:Out", f"{p}_apply:In 1")
        g.link(f"{p}_low:Out", f"{p}_out:In 1")
        g.link(f"{p}_apply:Out", f"{p}_out:In 2")
        return f"{p}_in:In", f"{p}_out:Out"

    def controls(self, prefix, values):
        p = prefix
        return {
            f"{p}_low:Freq": values["freq"], f"{p}_low:Q": 0.7071,
            f"{p}_hiss:Gain 1": 1.0, f"{p}_hiss:Gain 2": -1.0,
            f"{p}_side1:Freq": values["freq"], f"{p}_side1:Q": 0.7071,
            f"{p}_side2:Freq": values["freq"], f"{p}_side2:Q": 0.7071,
            f"{p}_env:Freq": _lowpass_freq(self.RESPONSE), f"{p}_env:Q": 0.7071,
            **_gain_controls(p, values["threshold"], 1 / self.RATIO - 1, -values["range"]),
            f"{p}_out:Gain 1": 1.0, f"{p}_out:Gain 2": 1.0,
        }

    def summary(self, values):
        return f"{self.name} {self.params[0].format(values['freq'])}"


class AutoVolume(NativeEffect):
    """Brings the voice to the same loudness, whether it is near the mic or far, quiet or loud.

    The loudness is measured as EBU R128 does (K-weighted, over 400 ms): the
    target is in LUFS. It goes up slowly (Response) and down five times faster;
    below the gate (a pause, noise) it holds the volume where it was.
    """

    type = "autovolume"
    name = "Auto volume"
    library, label = "fx", "papa_level"
    params = (
        Param("target", "Target", -30, -10, -18, "LUFS"),
        Param("boost", "Max boost", 0, 30, 15, "dB"),
        Param("gate", "Hold below", -70, -30, -50, "LUFS"),
        Param("response", "Response", 0.5, 10, 2, "s", log=True),
    )

    def controls(self, prefix, values):
        return {
            f"{prefix}:Target (LUFS)": values["target"],
            f"{prefix}:Max boost (dB)": values["boost"],
            f"{prefix}:Gate (LUFS)": values["gate"],
            f"{prefix}:Response (s)": values["response"],
        }

    def summary(self, values):
        return f"{self.name} {self.params[0].format(values['target'])}"


class Limiter(NativeEffect):
    """Nothing gets louder than the ceiling: best last in the chain. It looks 1.5 ms
    ahead (that much delay) and turns down before a peak, instead of clipping it."""

    type = "limiter"
    name = "Limiter"
    library, label = "fx", "papa_limiter"
    params = (
        Param("gain", "Gain", 0, 24, 0, "dB", step=0.5),
        Param("ceiling", "Ceiling", -12, 0, -1, "dB", step=0.5),
        Param("release", "Release", 10, 1000, 150, "ms", log=True),
    )

    def controls(self, prefix, values):
        return {
            f"{prefix}:Gain (dB)": values["gain"],
            f"{prefix}:Ceiling (dB)": values["ceiling"],
            f"{prefix}:Release (ms)": values["release"],
        }

    def summary(self, values):
        return f"{self.name} {self.params[1].format(values['ceiling'])}"


class Saturation(Effect):
    """Soft clipping: y = d·x / (1 + |d·x|), then a level trim."""

    type = "saturation"
    name = "Saturation"
    params = (
        Param("drive", "Drive", 0, 20, 12, "dB"),  # PipeWire caps the multiplier at 10
        Param("level", "Level", -24, 12, 0, "dB", step=0.5),
    )

    def build(self, g, prefix, values, ctx):
        p = prefix
        g.add(f"{p}_drive", "linear")
        g.add(f"{p}_abs", "abs")
        g.add(f"{p}_one", "linear")
        g.add(f"{p}_recip", "recip")
        g.add(f"{p}_apply", "mult")
        g.add(f"{p}_level", "linear")
        g.link(f"{p}_drive:Out", f"{p}_abs:In")
        g.link(f"{p}_drive:Out", f"{p}_apply:In 1")
        g.link(f"{p}_abs:Out", f"{p}_one:In")
        g.link(f"{p}_one:Out", f"{p}_recip:In")
        g.link(f"{p}_recip:Out", f"{p}_apply:In 2")
        g.link(f"{p}_apply:Out", f"{p}_level:In")
        return f"{p}_drive:In", f"{p}_level:Out"

    def controls(self, prefix, values):
        p = prefix
        # Half of the drive comes back as a level cut, so turning it up
        # changes the colour more than the loudness.
        return {
            f"{p}_drive:Mult": db_to_gain(values["drive"]), f"{p}_drive:Add": 0.0,
            f"{p}_one:Mult": 1.0, f"{p}_one:Add": 1.0,
            f"{p}_level:Mult": db_to_gain(values["level"] - values["drive"] / 2), f"{p}_level:Add": 0.0,
        }

    def summary(self, values):
        return f"{self.name} {self.params[0].format(values['drive'])}"
