"""One test run of voice conversion, in the voice runtime: the conversion of a few
blocks, as the worker does it, with random voices of every usual shape (RVC v1
and v2, at 32, 40 and 48 kHz), so it needs none. Prints what it found, as JSON.

The first runs are slow: cuBLAS, cuFFT and torch build some of their GPU code
for the card when it is first used, and the CUDA cache keeps it (see
worker_env), but only so much of it per process. install.warm_up repeats
this until a run is quick, so that the worker starts quickly.
"""

import json
import tempfile
import time
from pathlib import Path

import numpy as np
import torch

from .. import paths
from .rvc import synth
from .rvc.convert import Converter

SHAPES = {  # rate: upsample rates, upsample kernel sizes
    32000: ([10, 8, 2, 2], [20, 16, 4, 4]),
    40000: ([10, 10, 2, 2], [16, 16, 4, 4]),
    48000: ([12, 10, 2, 2], [24, 20, 4, 4]),
}
VOICES = [("v2", 40000), ("v2", 48000), ("v2", 32000), ("v1", 40000)]


def random_voice(version: str, rate: int, path: Path) -> None:
    ups, kernels = SHAPES[rate]
    config = [1025, 32, 192, 192, 768, 2, 6, 3, 0, "1", [3, 7, 11], [[1, 3, 5]] * 3, ups, 512, kernels, 1, 256, rate]
    net = synth.Synthesizer(768 if version == "v2" else 256, True, *config)
    torch.save({"weight": {k: v.half() for k, v in net.state_dict().items()}, "config": config, "f0": 1,
                "version": version}, path)


def voiced(block: int, i: int) -> np.ndarray:
    t = (np.arange(block) + i * block) / 48000
    return (0.3 * np.sin(2 * np.pi * (140 + 20 * np.sin(t)) * t) * (0.6 + 0.4 * np.sin(2 * np.pi * 3 * t))
            ).astype(np.float32)


def main() -> None:
    started = time.perf_counter()
    converter = None
    with tempfile.TemporaryDirectory() as tmp:
        for version, rate in VOICES:
            path = Path(tmp) / f"{version}-{rate}.pth"
            random_voice(version, rate, path)
            settings = dict(model=str(path), index="", pitch=0, formant=0, index_rate=0, rms_mix_rate=0.5,
                            threshold=-50, block_time=0.1, extra_time=2.0, crossfade_time=0.05, rate=48000)
            converter = Converter(settings, paths.VOICE_ASSETS, converter)
            for i in range(3):
                converter.process(voiced(converter.block, i))
        converter.settings["formant"] = 1.0
        converter.process(voiced(converter.block, 3))
        converter.settings["formant"] = 0
        seconds = time.perf_counter() - started
        times = []
        for i in range(10):
            block_started = time.perf_counter()
            converter.process(voiced(converter.block, i))
            times.append(time.perf_counter() - block_started)
    cuda = converter.device.type == "cuda"
    print(json.dumps({
        "device": torch.cuda.get_device_name(0) if cuda else "CPU",
        "torch": torch.__version__,
        "seconds": round(seconds, 1),
        "block_ms": round(float(np.median(times)) * 1000),
    }))


if __name__ == "__main__":
    main()
