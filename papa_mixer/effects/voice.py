"""Voice conversion with a trained RVC model.

It does not run in the filter graph: the effects before it and after it do,
and the audio goes through a worker process in between (see voice/). The
pitch of the voice coming in is found with RMVPE, as RVC does by default.
"""

from pathlib import Path

from .. import voice
from .base import INSTALL_HINT, Choice, Effect, Param


class VoiceConversion(Effect):
    type = "rvc"
    name = "Voice (RVC)"
    external = True
    install_hint = INSTALL_HINT
    params = (
        Choice("model", "Model", "", kind="file"),
        Param("pitch", "Pitch", -24, 24, 0, "st"),
        Param("formant", "Formant", -6, 6, 0, "st", step=0.5),
        Param("index", "Index", 0, 100, 50, "%"),
        Param("follow", "Loudness follow", 0, 100, 50, "%"),
        Param("silence", "Silence below", -60, -20, -60, "dB"),
        Param("block", "Block", 50, 500, 100, "ms", step=10, restart=True),
    )

    def available(self) -> bool:
        return voice.ready() is not None

    def defaults(self) -> dict:
        values = super().defaults()
        found = voice.models()
        if found:
            values["model"] = str(found[0])
        return values

    def summary(self, values: dict) -> str:
        model = Path(values["model"]).stem if values["model"] else "no model"
        pitch = f" {values['pitch']:+.0f} st" if values["pitch"] else ""
        return f"Voice {model}{pitch}"

    def worker_settings(self, values: dict) -> dict:
        """What the worker needs, in RVC's own terms."""
        model = values["model"]
        index = voice.index_for(model) if model else None
        return {
            "model": model,
            "index": str(index) if index else "",
            "pitch": values["pitch"],
            "formant": values["formant"],
            "index_rate": values["index"] / 100 if index else 0.0,
            "rms_mix_rate": 1 - values["follow"] / 100,
            "threshold": values["silence"],
            "block_time": values["block"] / 1000,
            "extra_time": 2.0,
            "crossfade_time": 0.05,
        }
