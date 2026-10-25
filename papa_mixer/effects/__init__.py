"""The effects a plugin chain can contain, and the built-in presets."""

from ..config import Fx
from .base import Biquad, Choice, Effect, Param, coefficients, format_value, magnitude_db
from .character import Bitcrusher, Chorus, Pitch, RingModulator
from .denoise import NoiseSuppression
from .dynamics import AutoVolume, Compressor, DeEsser, Limiter, NoiseGate, Saturation
from .filters import Equalizer, Gain, HighPass, LowPass
from .space import Echo, Reverb
from .voice import VoiceConversion

# In the order the "+ Effect" menu shows them.
EFFECTS: dict[str, Effect] = {e.type: e for e in (
    HighPass(), LowPass(), Equalizer(), Gain(),
    NoiseSuppression(), NoiseGate(), DeEsser(), Compressor(), AutoVolume(), Limiter(), Saturation(), Bitcrusher(),
    Echo(), Reverb(), Chorus(), Pitch(), RingModulator(), VoiceConversion(),
)}


def get(effect_type: str) -> Effect | None:
    return EFFECTS.get(effect_type)


def available() -> list[Effect]:
    return [e for e in EFFECTS.values() if e.available()]


def fx_summary(fx: Fx) -> str:
    effect = get(fx.type)
    if not effect:
        return f"Unknown effect “{fx.type}”"
    return effect.summary(effect.values(fx.params))


def chain_summary(chain: list[Fx]) -> str:
    return " → ".join(fx_summary(fx) for fx in chain) if chain else "No effects, passes through as is"


# Where the voice is, and through what.
SOUND_PRESETS: dict[str, list[Fx]] = {
    "Clean voice": [Fx("denoise", {"vad": 90}), Fx("highpass", {"freq": 90}),
                    Fx("compressor", {"threshold": -18, "ratio": 3, "makeup": 3})],
    "Streaming": [Fx("denoise", {"vad": 90}), Fx("highpass", {"freq": 80}), Fx("autovolume", {"target": -18}),
                  Fx("compressor", {"threshold": -20, "ratio": 3}), Fx("deesser"), Fx("limiter", {"ceiling": -1})],
    "Radio": [Fx("highpass", {"freq": 300}), Fx("lowpass", {"freq": 3400}), Fx("saturation", {"drive": 10})],
    "Telephone": [Fx("highpass", {"freq": 450}), Fx("lowpass", {"freq": 2800}), Fx("saturation", {"drive": 18}),
                  Fx("compressor", {"threshold": -24, "ratio": 6})],
    "Megaphone": [Fx("highpass", {"freq": 450}), Fx("lowpass", {"freq": 4500}),
                  Fx("eq", {"mid": 8, "mid_freq": 1800}), Fx("saturation", {"drive": 18})],
    "Walkie-talkie": [Fx("highpass", {"freq": 600}), Fx("lowpass", {"freq": 2500}), Fx("saturation", {"drive": 20}),
                      Fx("crusher", {"bits": 7, "rate": 11000})],
    "Big room": [Fx("reverb", {"size": 85, "mix": 35})],
    "Cave": [Fx("echo", {"time": 220, "feedback": 35, "level": 30}), Fx("reverb", {"size": 90, "mix": 35})],
    "Slapback": [Fx("echo", {"time": 120, "feedback": 10, "level": 40})],
    "Underwater": [Fx("lowpass", {"freq": 700}),
                   Fx("chorus", {"voices": 1, "detune": 35, "rate": 0.7, "delay": 15, "mix": 100}),
                   Fx("reverb", {"size": 40, "mix": 25})],
}

# Who seems to be speaking.
VOICE_PRESETS: dict[str, list[Fx]] = {
    "Male voice": [Fx("pitch", {"pitch": -5, "formant": -2.5})],
    "Female voice": [Fx("pitch", {"pitch": 7, "formant": 3})],
    "Baby": [Fx("pitch", {"pitch": 10, "formant": 5})],
    "Helium": [Fx("pitch", {"pitch": 8, "formant": 8})],
    "Demon": [Fx("pitch", {"pitch": -8, "formant": -4}), Fx("saturation", {"drive": 6}),
              Fx("reverb", {"size": 55, "mix": 20})],
    "Robot": [Fx("ringmod", {"freq": 45, "metal": 50})],
    "Alien": [Fx("pitch", {"pitch": 2, "wobble": 2, "wobble_rate": 5}), Fx("ringmod", {"freq": 420, "mix": 60})],
    "Atari": [Fx("crusher", {"bits": 5, "rate": 6000})],
    "Clone": [Fx("chorus", {"voices": 3, "detune": 14, "rate": 0.6, "delay": 25, "mix": 55})],
    "Mutation": [Fx("pitch", {"pitch": 0, "wobble": 5, "wobble_rate": 1.5})],
}

BUILTIN_PRESETS = {**SOUND_PRESETS, **VOICE_PRESETS}
PRESET_GROUPS = {"Sound": tuple(SOUND_PRESETS), "Voice": tuple(VOICE_PRESETS)}


def builtin_presets() -> dict[str, list[Fx]]:
    """Built-in presets whose effects are all installed."""
    return {name: chain for name, chain in BUILTIN_PRESETS.items()
            if all((e := get(fx.type)) and e.available() for fx in chain)}


__all__ = [
    "EFFECTS", "BUILTIN_PRESETS", "PRESET_GROUPS", "Biquad", "Choice", "Effect", "Param",
    "available", "builtin_presets", "chain_summary", "coefficients", "format_value", "fx_summary", "get",
    "magnitude_db",
]
