"""Filters and level: high-pass, low-pass, 3-band EQ, gain."""

from .base import Biquad, Context, Effect, GraphBuilder, Param, db_to_gain

Q = 0.7071


class HighPass(Effect):
    type = "highpass"
    name = "High-pass"
    params = (Param("freq", "Frequency", 20, 2000, 300, "Hz", log=True),)

    def build(self, g: GraphBuilder, prefix: str, values: dict, ctx: Context):
        g.add(prefix, "bq_highpass")
        return f"{prefix}:In", f"{prefix}:Out"

    def controls(self, prefix, values):
        return {f"{prefix}:Freq": values["freq"], f"{prefix}:Q": Q}

    def response(self, values):
        return [Biquad("highpass", values["freq"])]

    def summary(self, values):
        return f"{self.name} {self.params[0].format(values['freq'])}"


class LowPass(HighPass):
    type = "lowpass"
    name = "Low-pass"
    params = (Param("freq", "Frequency", 500, 20000, 3400, "Hz", log=True),)

    def build(self, g, prefix, values, ctx):
        g.add(prefix, "bq_lowpass")
        return f"{prefix}:In", f"{prefix}:Out"

    def response(self, values):
        return [Biquad("lowpass", values["freq"])]


class Equalizer(Effect):
    type = "eq"
    name = "EQ"
    params = (
        Param("low", "Low · 120 Hz", -12, 12, 0, "dB", step=0.5),
        Param("mid", "Mid", -12, 12, 0, "dB", step=0.5),
        Param("mid_freq", "Mid frequency", 200, 8000, 1000, "Hz", log=True),
        Param("high", "High · 10 kHz", -12, 12, 0, "dB", step=0.5),
    )
    LOW_FREQ, HIGH_FREQ, MID_Q = 120.0, 10000.0, 1.0

    def build(self, g, prefix, values, ctx):
        g.add(f"{prefix}_low", "bq_lowshelf")
        g.add(f"{prefix}_mid", "bq_peaking")
        g.add(f"{prefix}_high", "bq_highshelf")
        g.link(f"{prefix}_low:Out", f"{prefix}_mid:In")
        g.link(f"{prefix}_mid:Out", f"{prefix}_high:In")
        return f"{prefix}_low:In", f"{prefix}_high:Out"

    def controls(self, prefix, values):
        return {
            f"{prefix}_low:Freq": self.LOW_FREQ, f"{prefix}_low:Q": Q, f"{prefix}_low:Gain": values["low"],
            f"{prefix}_mid:Freq": values["mid_freq"], f"{prefix}_mid:Q": self.MID_Q, f"{prefix}_mid:Gain": values["mid"],
            f"{prefix}_high:Freq": self.HIGH_FREQ, f"{prefix}_high:Q": Q, f"{prefix}_high:Gain": values["high"],
        }

    def response(self, values):
        return [
            Biquad("lowshelf", self.LOW_FREQ, values["low"]),
            Biquad("peaking", values["mid_freq"], values["mid"], self.MID_Q),
            Biquad("highshelf", self.HIGH_FREQ, values["high"]),
        ]


class Gain(Effect):
    type = "gain"
    name = "Gain"
    params = (Param("gain", "Gain", -40, 20, 0, "dB", step=0.5),)  # PipeWire caps the multiplier at 10

    def build(self, g, prefix, values, ctx):
        g.add(prefix, "linear")
        return f"{prefix}:In", f"{prefix}:Out"

    def controls(self, prefix, values):
        return {f"{prefix}:Mult": db_to_gain(values["gain"]), f"{prefix}:Add": 0.0}

    def summary(self, values):
        return f"{self.name} {self.params[0].format(values['gain'])}"
