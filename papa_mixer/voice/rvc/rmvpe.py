"""The pitch of the voice coming in: RMVPE (a U-Net on the mel spectrogram, then a
bidirectional GRU), from RVC's infer/rmvpe.py. Names as in RVC's rmvpe.pt.
"""

from __future__ import annotations

import numpy as np
import torch
import torch.nn.functional as F
from torch import nn

from .dsp import mel_filters


class ConvBlockRes(nn.Module):
    def __init__(self, cin, cout, momentum=0.01):
        super().__init__()
        self.conv = nn.Sequential(
            nn.Conv2d(cin, cout, (3, 3), (1, 1), (1, 1), bias=False), nn.BatchNorm2d(cout, momentum=momentum),
            nn.ReLU(),
            nn.Conv2d(cout, cout, (3, 3), (1, 1), (1, 1), bias=False), nn.BatchNorm2d(cout, momentum=momentum),
            nn.ReLU(),
        )
        if cin != cout:
            self.shortcut = nn.Conv2d(cin, cout, (1, 1))

    def forward(self, x):
        return self.conv(x) + (self.shortcut(x) if hasattr(self, "shortcut") else x)


class ResEncoderBlock(nn.Module):
    def __init__(self, cin, cout, kernel, n_blocks=1):
        super().__init__()
        self.conv = nn.ModuleList([ConvBlockRes(cin, cout)] + [ConvBlockRes(cout, cout) for _ in range(n_blocks - 1)])
        self.kernel = kernel
        if kernel is not None:
            self.pool = nn.AvgPool2d(kernel_size=kernel)

    def forward(self, x):
        for conv in self.conv:
            x = conv(x)
        return (x, self.pool(x)) if self.kernel is not None else x


class Encoder(nn.Module):
    def __init__(self, cin, n_encoders, kernel, n_blocks, cout=16):
        super().__init__()
        self.bn = nn.BatchNorm2d(cin, momentum=0.01)
        self.layers = nn.ModuleList()
        for _ in range(n_encoders):
            self.layers.append(ResEncoderBlock(cin, cout, kernel, n_blocks))
            cin, cout = cout, cout * 2
        self.out_channel = cout

    def forward(self, x):
        skips = []
        x = self.bn(x)
        for layer in self.layers:
            skip, x = layer(x)
            skips.append(skip)
        return x, skips


class Intermediate(nn.Module):
    def __init__(self, cin, cout, n_inters, n_blocks):
        super().__init__()
        self.layers = nn.ModuleList([ResEncoderBlock(cin, cout, None, n_blocks)] +
                                    [ResEncoderBlock(cout, cout, None, n_blocks) for _ in range(n_inters - 1)])

    def forward(self, x):
        for layer in self.layers:
            x = layer(x)
        return x


class ResDecoderBlock(nn.Module):
    def __init__(self, cin, cout, stride, n_blocks=1):
        super().__init__()
        out_padding = (0, 1) if stride == (1, 2) else (1, 1)
        self.conv1 = nn.Sequential(
            nn.ConvTranspose2d(cin, cout, (3, 3), stride, (1, 1), output_padding=out_padding, bias=False),
            nn.BatchNorm2d(cout, momentum=0.01), nn.ReLU(),
        )
        self.conv2 = nn.ModuleList([ConvBlockRes(cout * 2, cout)] +
                                   [ConvBlockRes(cout, cout) for _ in range(n_blocks - 1)])

    def forward(self, x, skip):
        x = torch.cat((self.conv1(x), skip), dim=1)
        for conv in self.conv2:
            x = conv(x)
        return x


class Decoder(nn.Module):
    def __init__(self, cin, n_decoders, stride, n_blocks):
        super().__init__()
        self.layers = nn.ModuleList()
        for _ in range(n_decoders):
            self.layers.append(ResDecoderBlock(cin, cin // 2, stride, n_blocks))
            cin //= 2

    def forward(self, x, skips):
        for i, layer in enumerate(self.layers):
            x = layer(x, skips[-1 - i])
        return x


class DeepUnet(nn.Module):
    def __init__(self, kernel, n_blocks, layers=5, inter_layers=4):
        super().__init__()
        self.encoder = Encoder(1, layers, kernel, n_blocks)
        self.intermediate = Intermediate(self.encoder.out_channel // 2, self.encoder.out_channel, inter_layers,
                                         n_blocks)
        self.decoder = Decoder(self.encoder.out_channel, layers, kernel, n_blocks)

    def forward(self, x):
        x, skips = self.encoder(x)
        return self.decoder(self.intermediate(x), skips)


class BiGRU(nn.Module):
    def __init__(self, features, hidden, layers):
        super().__init__()
        self.gru = nn.GRU(features, hidden, num_layers=layers, batch_first=True, bidirectional=True)

    def forward(self, x):
        return self.gru(x)[0]


class E2E(nn.Module):
    def __init__(self, n_blocks=4, n_gru=1, kernel=(2, 2)):
        super().__init__()
        self.unet = DeepUnet(kernel, n_blocks)
        self.cnn = nn.Conv2d(16, 3, (3, 3), padding=(1, 1))
        self.fc = nn.Sequential(BiGRU(3 * 128, 256, n_gru), nn.Linear(512, 360), nn.Dropout(0.25), nn.Sigmoid())

    def forward(self, mel):  # [b, mels, frames] -> [b, frames, 360 pitch bins]
        x = self.cnn(self.unet(mel.transpose(-1, -2).unsqueeze(1))).transpose(1, 2).flatten(-2)
        return self.fc(x)


class RMVPE:
    """f0 in Hz for every 10 ms of 16 kHz audio, 0 where it is not voiced."""

    def __init__(self, path, device: torch.device, half: bool):
        self.device, self.half = device, half
        model = E2E()
        model.load_state_dict(torch.load(path, map_location="cpu", weights_only=True))
        self.model = (model.half() if half else model.float()).eval().to(device)
        self.mel_basis = torch.from_numpy(mel_filters(16000, 1024, 128, 30, 8000)).to(device)
        self.window = torch.hann_window(1024, device=device)
        self.cents = np.pad(20 * np.arange(360) + 1997.3794084376191, (4, 4))

    def mel(self, audio: torch.Tensor) -> torch.Tensor:
        spec = torch.stft(audio.float()[None], n_fft=1024, hop_length=160, win_length=1024, window=self.window,
                          center=True, return_complex=True).abs()
        mel = torch.matmul(self.mel_basis, spec)
        return torch.log(torch.clamp(mel.half() if self.half else mel, min=1e-5))

    def __call__(self, audio: torch.Tensor, threshold: float = 0.03) -> np.ndarray:
        with torch.no_grad():
            mel = self.mel(audio)
            frames = mel.shape[-1]
            mel = F.pad(mel, (0, 32 * ((frames - 1) // 32 + 1) - frames))  # the U-Net halves it five times
            hidden = self.model(mel)[0, :frames].float().cpu().numpy()
        return self.decode(hidden, threshold)

    def decode(self, salience: np.ndarray, threshold: float) -> np.ndarray:
        """The weighted average of the bins around the strongest one, in cents, as Hz."""
        center = np.argmax(salience, axis=1)
        padded = np.pad(salience, ((0, 0), (4, 4)))
        around = center[:, None] + np.arange(9)
        weights = np.take_along_axis(padded, around, axis=1)
        cents = (weights * self.cents[around]).sum(1) / weights.sum(1)
        cents[salience.max(axis=1) <= threshold] = 0
        f0 = 10 * 2 ** (cents / 1200)
        f0[f0 == 10] = 0
        return f0
