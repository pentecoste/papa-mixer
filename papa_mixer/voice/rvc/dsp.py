"""Signal helpers, computing what RVC got from torchaudio and librosa.

Resampling is torchaudio's (BSD-2-Clause): a windowed sinc (Hann), 6 zero
crossings, rolloff 0.99. The mel filters are librosa's (ISC): Slaney-normalised
triangles, on the HTK mel scale here.
"""

from __future__ import annotations

import math

import numpy as np
import torch
import torch.nn.functional as F


class Resample(torch.nn.Module):
    """torchaudio.transforms.Resample(orig, new, dtype=torch.float32)."""

    def __init__(self, orig: int, new: int, width: int = 6, rolloff: float = 0.99):
        super().__init__()
        gcd = math.gcd(int(orig), int(new))
        self.orig, self.new = int(orig) // gcd, int(new) // gcd
        base = min(self.orig, self.new) * rolloff
        self.width = math.ceil(width * self.orig / base)
        idx = torch.arange(-self.width, self.width + self.orig, dtype=torch.float32)[None, None] / self.orig
        t = torch.arange(0, -self.new, -1, dtype=torch.float32)[:, None, None] / self.new + idx
        t = (t * base).clamp_(-width, width)
        window = torch.cos(t * math.pi / width / 2) ** 2
        t = t * math.pi
        kernel = torch.where(t == 0, torch.tensor(1.0), t.sin() / t) * window * (base / self.orig)
        self.register_buffer("kernel", kernel, persistent=False)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        if self.orig == self.new:
            return x
        shape = x.shape
        x = x.reshape(-1, shape[-1])
        length = x.shape[-1]
        x = F.pad(x, (self.width, self.width + self.orig))
        y = F.conv1d(x[:, None], self.kernel, stride=self.orig).transpose(1, 2).reshape(x.shape[0], -1)
        y = y[..., : math.ceil(self.new * length / self.orig)]
        return y.reshape(*shape[:-1], y.shape[-1])


def mel_filters(rate: int, n_fft: int, n_mels: int, fmin: float, fmax: float) -> np.ndarray:
    """librosa.filters.mel(sr=rate, n_fft=n_fft, n_mels=n_mels, fmin=fmin, fmax=fmax, htk=True)."""
    def to_mel(hz):
        return 2595.0 * np.log10(1.0 + np.asarray(hz, dtype=np.float64) / 700.0)

    mel_f = 700.0 * (10.0 ** (np.linspace(to_mel(fmin), to_mel(fmax), n_mels + 2) / 2595.0) - 1.0)
    fdiff = np.diff(mel_f)
    ramps = np.subtract.outer(mel_f, np.fft.rfftfreq(n_fft, 1.0 / rate))
    lower = -ramps[:-2] / fdiff[:-1, None]
    upper = ramps[2:] / fdiff[1:, None]
    weights = np.maximum(0, np.minimum(lower, upper))
    weights *= (2.0 / (mel_f[2:] - mel_f[:-2]))[:, None]
    return weights.astype(np.float32)


def rms(x: torch.Tensor, frame: int, hop: int) -> torch.Tensor:
    """The loudness of each frame (librosa.feature.rms, centred frames, zero padded)."""
    x = F.pad(x[None], (frame // 2, frame // 2))[0]
    return x.unfold(0, frame, hop).pow(2).mean(-1).sqrt()
