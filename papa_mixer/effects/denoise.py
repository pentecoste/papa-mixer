"""Noise suppression with RNNoise (the noise-suppression-for-voice LADSPA plugin)."""

import os
from pathlib import Path

from .base import Effect, Param


def find_ladspa(filename: str) -> Path | None:
    dirs = os.environ.get("LADSPA_PATH", "").split(":") + ["/usr/lib/ladspa", "/usr/lib64/ladspa", "/usr/local/lib/ladspa"]
    for d in dirs:
        if d and (Path(d) / filename).exists():
            return Path(d) / filename
    return None


class NoiseSuppression(Effect):
    type = "denoise"
    name = "Noise suppression"
    params = (
        Param("vad", "Voice threshold", 0, 99, 90, "%"),
        Param("grace", "Hold after voice", 0, 1000, 200, "ms"),
    )
    LIBRARY = "librnnoise_ladspa.so"

    def available(self):
        return find_ladspa(self.LIBRARY) is not None

    def build(self, g, prefix, values, ctx):
        g.add(prefix, "noise_suppressor_mono", type="ladspa", plugin=str(find_ladspa(self.LIBRARY)))
        return f"{prefix}:Input", f"{prefix}:Output"

    def controls(self, prefix, values):
        return {
            f"{prefix}:VAD Threshold (%)": round(values["vad"]),
            f"{prefix}:VAD Grace Period (ms)": round(values["grace"]),
            f"{prefix}:Retroactive VAD Grace (ms)": 50,
        }
