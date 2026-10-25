"""Effects that change what the voice sounds like: pitch, chorus, bitcrusher, ring modulator.

Pitch, chorus and bitcrusher are Papa Mixer's own LADSPA plugins (see
native/), built by install.sh; the ring modulator is made of PipeWire's
builtin filters.
"""

import math

from .base import Effect, NativeEffect, Param


class Pitch(NativeEffect):
    """Pitch and formants moved separately (Rubber Band's live shifter, about 60 ms of delay)."""

    type = "pitch"
    name = "Pitch"
    library, label = "pitch", "papa_pitch"
    params = (
        Param("pitch", "Pitch", -24, 24, 4, "st", step=0.5),
        Param("formant", "Formant", -12, 12, 0, "st", step=0.5),
        Param("wobble", "Wobble", 0, 12, 0, "st", step=0.5),
        Param("wobble_rate", "Wobble speed", 0.1, 10, 1, "Hz", log=True),
    )

    def controls(self, prefix, values):
        return {
            f"{prefix}:Pitch": values["pitch"],
            f"{prefix}:Formant": values["formant"],
            f"{prefix}:Wobble": values["wobble"],
            f"{prefix}:Wobble rate (Hz)": values["wobble_rate"],
        }

    def summary(self, values):
        text = f"{self.name} {self.params[0].format(values['pitch'])}"
        if values["formant"]:
            text += f", formant {self.params[1].format(values['formant'])}"
        if values["wobble"]:
            text += ", wobbling"
        return text


class Chorus(NativeEffect):
    """Copies of the voice, each slightly detuned and delayed: a chorus, a double, or with
    one copy and no dry voice, a vibrato."""

    type = "chorus"
    name = "Chorus"
    library, label = "fx", "papa_chorus"
    params = (
        Param("voices", "Copies", 1, 4, 2),
        Param("detune", "Detune", 0, 50, 12, "ct"),
        Param("rate", "Speed", 0.1, 8, 0.8, "Hz", log=True),
        Param("delay", "Delay", 5, 50, 20, "ms"),
        Param("mix", "Mix", 0, 100, 50, "%"),
    )

    def controls(self, prefix, values):
        return {
            f"{prefix}:Voices": values["voices"],
            f"{prefix}:Detune (cents)": values["detune"],
            f"{prefix}:Rate (Hz)": values["rate"],
            f"{prefix}:Delay (ms)": values["delay"],
            f"{prefix}:Mix": values["mix"] / 100,
        }

    def summary(self, values):
        copies = round(values["voices"])
        return f"{self.name}, {copies} {'copy' if copies == 1 else 'copies'}"


class Bitcrusher(NativeEffect):
    """Fewer bits and a lower sample rate: old consoles, toys, broken radios."""

    type = "crusher"
    name = "Bitcrusher"
    library, label = "fx", "papa_crusher"
    params = (
        Param("bits", "Bits", 1, 16, 6, "bit"),
        Param("rate", "Sample rate", 500, 48000, 8000, "Hz", log=True),
        Param("mix", "Mix", 0, 100, 100, "%"),
    )

    def controls(self, prefix, values):
        return {
            f"{prefix}:Bits": values["bits"],
            f"{prefix}:Rate (Hz)": values["rate"],
            f"{prefix}:Mix": values["mix"] / 100,
        }

    def summary(self, values):
        return f"{self.name} {self.params[0].format(values['bits'])}"


class RingModulator(Effect):
    """The voice multiplied by a sine: robots and aliens. "Metal" adds a short
    resonance (a comb filter) after it, for a voice coming out of a tin.

    in ──> ring (× sine) ──> comb (4 ms, feedback) ──┐
     │            └──────────────────────────────────┤ mix (dry, ring, comb)
     └───────────────────────────────────────────────┘
    """

    type = "ringmod"
    name = "Ring modulator"
    params = (
        Param("freq", "Frequency", 10, 2000, 60, "Hz", log=True),
        Param("metal", "Metal", 0, 100, 0, "%"),
        Param("mix", "Mix", 0, 100, 100, "%"),
    )
    COMB = 0.004  # seconds: resonances at 250 Hz and its multiples
    FEEDBACK = 0.8  # at full metal

    def build(self, g, prefix, values, ctx):
        p = prefix
        g.add(f"{p}_in", "copy")
        g.add(f"{p}_osc", "sine")
        g.add(f"{p}_ring", "mult")
        g.add(f"{p}_comb", "delay", config={"max-delay": 0.01})
        g.add(f"{p}_mix", "mixer")
        g.link(f"{p}_in:Out", f"{p}_ring:In 1")
        g.link(f"{p}_osc:Out", f"{p}_ring:In 2")
        g.link(f"{p}_ring:Out", f"{p}_comb:In")
        g.link(f"{p}_in:Out", f"{p}_mix:In 1")
        g.link(f"{p}_ring:Out", f"{p}_mix:In 2")
        g.link(f"{p}_comb:Out", f"{p}_mix:In 3")
        return f"{p}_in:In", f"{p}_mix:Out"

    def controls(self, prefix, values):
        p = prefix
        metal, mix = values["metal"] / 100, values["mix"] / 100
        feedback = self.FEEDBACK * metal
        # A sine takes half the power away (√2 back); the comb adds metal²/(1 - feedback²)
        # to it (for noise). Equal power between the voice and the effect: they are unrelated.
        wet = math.sin(mix * math.pi / 2) * math.sqrt(2) / math.sqrt(1 + metal ** 2 / (1 - feedback ** 2))
        return {
            f"{p}_osc:Freq": values["freq"], f"{p}_osc:Ampl": 1.0, f"{p}_osc:Offset": 0.0,
            f"{p}_comb:Delay (s)": self.COMB, f"{p}_comb:Feedback": feedback, f"{p}_comb:Feedforward": 0.0,
            f"{p}_mix:Gain 1": math.cos(mix * math.pi / 2), f"{p}_mix:Gain 2": wet, f"{p}_mix:Gain 3": wet * metal,
        }

    def summary(self, values):
        return f"Ring mod {self.params[0].format(values['freq'])}"
