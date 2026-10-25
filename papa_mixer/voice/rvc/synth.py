"""The trained voice: RVC's synthesizer (VITS with an NSF HiFi-GAN decoder), only
the parts that speak. From RVC's infer/module (models, attentions, modules,
commons); the names of the modules are RVC's, so its checkpoints load as they are.
"""

from __future__ import annotations

import math

import torch
import torch.nn.functional as F
from torch import nn

from .hubert import fold_weight_norm

LRELU_SLOPE = 0.1
RATES = {"32k": 32000, "40k": 40000, "48k": 48000}


def padding(kernel: int, dilation: int = 1) -> int:
    return (kernel * dilation - dilation) // 2


def sequence_mask(lengths: torch.Tensor, size: int) -> torch.Tensor:
    return torch.arange(size, dtype=lengths.dtype, device=lengths.device)[None] < lengths[:, None]


class LayerNorm(nn.Module):
    def __init__(self, channels: int, eps: float = 1e-5):
        super().__init__()
        self.channels, self.eps = channels, eps
        self.gamma = nn.Parameter(torch.ones(channels))
        self.beta = nn.Parameter(torch.zeros(channels))

    def forward(self, x):
        x = F.layer_norm(x.transpose(1, -1), (self.channels,), self.gamma, self.beta, self.eps)
        return x.transpose(1, -1)


class MultiHeadAttention(nn.Module):
    """Self-attention with relative positions (window 10), as in VITS."""

    def __init__(self, channels: int, n_heads: int, window: int = 10):
        super().__init__()
        self.n_heads, self.window = n_heads, window
        self.k_channels = channels // n_heads
        self.conv_q, self.conv_k, self.conv_v, self.conv_o = (nn.Conv1d(channels, channels, 1) for _ in range(4))
        self.emb_rel_k = nn.Parameter(torch.zeros(1, window * 2 + 1, self.k_channels))
        self.emb_rel_v = nn.Parameter(torch.zeros(1, window * 2 + 1, self.k_channels))

    def forward(self, x, mask):
        b, d, t = x.shape
        q, k, v = (conv(x).view(b, self.n_heads, self.k_channels, t).transpose(2, 3)
                   for conv in (self.conv_q, self.conv_k, self.conv_v))
        q = q / math.sqrt(self.k_channels)
        scores = torch.matmul(q, k.transpose(-2, -1))
        rel_k = self._relative_embeddings(self.emb_rel_k, t)
        scores = scores + self._relative_to_absolute(torch.matmul(q, rel_k.unsqueeze(0).transpose(-2, -1)))
        scores = scores.masked_fill(mask == 0, -1e4)
        p = F.softmax(scores, dim=-1)
        out = torch.matmul(p, v)
        rel_v = self._relative_embeddings(self.emb_rel_v, t)
        out = out + torch.matmul(self._absolute_to_relative(p), rel_v.unsqueeze(0))
        return self.conv_o(out.transpose(2, 3).contiguous().view(b, d, t))

    def _relative_embeddings(self, emb, length):
        pad = max(length - (self.window + 1), 0)
        start = max((self.window + 1) - length, 0)
        if pad > 0:
            emb = F.pad(emb, [0, 0, pad, pad, 0, 0])
        return emb[:, start: start + 2 * length - 1]

    @staticmethod
    def _relative_to_absolute(x):  # [b, h, l, 2l-1] -> [b, h, l, l]
        b, h, length, _ = x.shape
        x = F.pad(x, [0, 1, 0, 0, 0, 0, 0, 0]).view(b, h, length * 2 * length)
        x = F.pad(x, [0, length - 1, 0, 0, 0, 0])
        return x.view(b, h, length + 1, 2 * length - 1)[:, :, :length, length - 1:]

    @staticmethod
    def _absolute_to_relative(x):  # [b, h, l, l] -> [b, h, l, 2l-1]
        b, h, length, _ = x.shape
        x = F.pad(x, [0, length - 1, 0, 0, 0, 0, 0, 0]).view(b, h, length ** 2 + length * (length - 1))
        x = F.pad(x, [length, 0, 0, 0, 0, 0])
        return x.view(b, h, length, 2 * length)[:, :, :, 1:]


class FFN(nn.Module):
    def __init__(self, channels: int, filter_channels: int, kernel: int):
        super().__init__()
        self.kernel = kernel
        self.conv_1 = nn.Conv1d(channels, filter_channels, kernel)
        self.conv_2 = nn.Conv1d(filter_channels, channels, kernel)

    def _pad(self, x, mask):
        x = x * mask
        return x if self.kernel == 1 else F.pad(x, [(self.kernel - 1) // 2, self.kernel // 2, 0, 0, 0, 0])

    def forward(self, x, mask):
        x = torch.relu(self.conv_1(self._pad(x, mask)))
        return self.conv_2(self._pad(x, mask)) * mask


class AttentionEncoder(nn.Module):
    def __init__(self, hidden, filter_channels, n_heads, n_layers, kernel):
        super().__init__()
        self.attn_layers = nn.ModuleList(MultiHeadAttention(hidden, n_heads) for _ in range(n_layers))
        self.norm_layers_1 = nn.ModuleList(LayerNorm(hidden) for _ in range(n_layers))
        self.ffn_layers = nn.ModuleList(FFN(hidden, filter_channels, kernel) for _ in range(n_layers))
        self.norm_layers_2 = nn.ModuleList(LayerNorm(hidden) for _ in range(n_layers))

    def forward(self, x, mask):
        attn_mask = mask.unsqueeze(2) * mask.unsqueeze(-1)
        x = x * mask
        for attn, norm1, ffn, norm2 in zip(self.attn_layers, self.norm_layers_1, self.ffn_layers,
                                           self.norm_layers_2):
            x = norm1(x + attn(x, attn_mask))
            x = norm2(x + ffn(x, mask))
        return x * mask


class TextEncoder(nn.Module):
    """From the speech features (and the pitch) to the voice's latent space."""

    def __init__(self, in_channels, out_channels, hidden, filter_channels, n_heads, n_layers, kernel, f0=True):
        super().__init__()
        self.out_channels, self.hidden = out_channels, hidden
        self.emb_phone = nn.Linear(in_channels, hidden)
        if f0:
            self.emb_pitch = nn.Embedding(256, hidden)
        self.encoder = AttentionEncoder(hidden, filter_channels, n_heads, n_layers, kernel)
        self.proj = nn.Conv1d(hidden, out_channels * 2, 1)

    def forward(self, phone, pitch, lengths, skip_head: int = 0):
        x = self.emb_phone(phone)
        if pitch is not None:
            x = x + self.emb_pitch(pitch)
        x = F.leaky_relu(x * math.sqrt(self.hidden), 0.1).transpose(1, -1)
        mask = sequence_mask(lengths, x.size(2)).unsqueeze(1).to(x.dtype)
        x = self.encoder(x * mask, mask)
        x, mask = x[:, :, skip_head:], mask[:, :, skip_head:]
        m, logs = torch.split(self.proj(x) * mask, self.out_channels, dim=1)
        return m, logs, mask


class WN(nn.Module):
    def __init__(self, hidden, kernel, dilation_rate, n_layers, gin_channels):
        super().__init__()
        self.hidden, self.n_layers = hidden, n_layers
        self.cond_layer = nn.Conv1d(gin_channels, 2 * hidden * n_layers, 1)
        self.in_layers = nn.ModuleList()
        self.res_skip_layers = nn.ModuleList()
        for i in range(n_layers):
            dilation = dilation_rate ** i
            self.in_layers.append(nn.Conv1d(hidden, 2 * hidden, kernel, dilation=dilation,
                                            padding=padding(kernel, dilation)))
            self.res_skip_layers.append(nn.Conv1d(hidden, 2 * hidden if i < n_layers - 1 else hidden, 1))

    def forward(self, x, mask, g):
        output = torch.zeros_like(x)
        g = self.cond_layer(g)
        h = self.hidden
        for i, (in_layer, res_skip) in enumerate(zip(self.in_layers, self.res_skip_layers)):
            a = in_layer(x) + g[:, i * 2 * h: (i + 1) * 2 * h]
            acts = res_skip(torch.tanh(a[:, :h]) * torch.sigmoid(a[:, h:]))
            if i < self.n_layers - 1:
                x = (x + acts[:, :h]) * mask
                output = output + acts[:, h:]
            else:
                output = output + acts
        return output * mask


class ResidualCouplingLayer(nn.Module):
    def __init__(self, channels, hidden, kernel, dilation_rate, n_layers, gin_channels):
        super().__init__()
        self.half = channels // 2
        self.pre = nn.Conv1d(self.half, hidden, 1)
        self.enc = WN(hidden, kernel, dilation_rate, n_layers, gin_channels)
        self.post = nn.Conv1d(hidden, self.half, 1)

    def reverse(self, x, mask, g):
        x0, x1 = torch.split(x, [self.half] * 2, 1)
        m = self.post(self.enc(self.pre(x0) * mask, mask, g)) * mask
        return torch.cat([x0, (x1 - m) * mask], 1)


class Flip(nn.Module):
    pass  # no weights; its place in the list keeps RVC's numbering


class ResidualCouplingBlock(nn.Module):
    def __init__(self, channels, hidden, kernel, dilation_rate, n_layers, gin_channels, n_flows=4):
        super().__init__()
        self.flows = nn.ModuleList()
        for _ in range(n_flows):
            self.flows.append(ResidualCouplingLayer(channels, hidden, kernel, dilation_rate, n_layers, gin_channels))
            self.flows.append(Flip())

    def reverse(self, x, mask, g):
        for flow in reversed(self.flows):
            x = torch.flip(x, [1]) if isinstance(flow, Flip) else flow.reverse(x, mask, g)
        return x


class ResBlock1(nn.Module):
    def __init__(self, channels, kernel=3, dilation=(1, 3, 5)):
        super().__init__()
        self.convs1 = nn.ModuleList(nn.Conv1d(channels, channels, kernel, 1, dilation=d, padding=padding(kernel, d))
                                    for d in dilation)
        self.convs2 = nn.ModuleList(nn.Conv1d(channels, channels, kernel, 1, padding=padding(kernel))
                                    for _ in dilation)

    def forward(self, x):
        for c1, c2 in zip(self.convs1, self.convs2):
            x = x + c2(F.leaky_relu(c1(F.leaky_relu(x, LRELU_SLOPE)), LRELU_SLOPE))
        return x


class ResBlock2(nn.Module):
    def __init__(self, channels, kernel=3, dilation=(1, 3)):
        super().__init__()
        self.convs = nn.ModuleList(nn.Conv1d(channels, channels, kernel, 1, dilation=d, padding=padding(kernel, d))
                                   for d in dilation)

    def forward(self, x):
        for c in self.convs:
            x = x + c(F.leaky_relu(x, LRELU_SLOPE))
        return x


class SineGen(nn.Module):
    """The voice's excitation: a sine at the pitch where it is voiced, noise elsewhere."""

    def __init__(self, rate, sine_amp=0.1, noise_std=0.003):
        super().__init__()
        self.rate, self.sine_amp, self.noise_std = rate, sine_amp, noise_std

    def forward(self, f0, upp):
        with torch.no_grad():
            f0 = f0[:, None].transpose(1, 2)  # [b, t, 1]
            rad = (f0.float() / self.rate) % 1
            over_one = torch.cumsum(rad, 1) * upp
            over_one = F.interpolate(over_one.transpose(2, 1), scale_factor=float(upp), mode="linear",
                                     align_corners=True).transpose(2, 1)
            rad = F.interpolate(rad.transpose(2, 1), scale_factor=float(upp), mode="nearest").transpose(2, 1)
            over_one %= 1
            wrapped = (over_one[:, 1:, :] - over_one[:, :-1, :]) < 0
            shift = torch.zeros_like(rad)
            shift[:, 1:, :] = wrapped * -1.0
            sine = torch.sin(torch.cumsum(rad + shift, dim=1) * 2 * torch.pi) * self.sine_amp
            uv = (f0 > 0).float()
            uv = F.interpolate(uv.transpose(2, 1), scale_factor=float(upp), mode="nearest").transpose(2, 1)
            noise = (uv * self.noise_std + (1 - uv) * self.sine_amp / 3) * torch.randn_like(sine)
            return sine * uv + noise


class SourceModuleHnNSF(nn.Module):
    def __init__(self, rate):
        super().__init__()
        self.l_sin_gen = SineGen(rate)
        self.l_linear = nn.Linear(1, 1)

    def forward(self, f0, upp):
        sine = self.l_sin_gen(f0, upp).to(dtype=self.l_linear.weight.dtype)
        return torch.tanh(self.l_linear(sine))


class Generator(nn.Module):
    """HiFi-GAN: from the latent frames to audio; with f0 (NSF), driven by the excitation too."""

    def __init__(self, initial_channel, resblock, resblock_kernel_sizes, resblock_dilation_sizes, upsample_rates,
                 upsample_initial_channel, upsample_kernel_sizes, gin_channels, rate=None):
        super().__init__()
        self.num_kernels = len(resblock_kernel_sizes)
        self.upp = math.prod(upsample_rates)
        self.nsf = rate is not None
        if self.nsf:
            self.m_source = SourceModuleHnNSF(rate)
            self.noise_convs = nn.ModuleList()
        self.conv_pre = nn.Conv1d(initial_channel, upsample_initial_channel, 7, 1, padding=3)
        block = ResBlock1 if resblock == "1" else ResBlock2
        self.ups = nn.ModuleList()
        self.resblocks = nn.ModuleList()
        for i, (u, k) in enumerate(zip(upsample_rates, upsample_kernel_sizes)):
            ch = upsample_initial_channel // (2 ** (i + 1))
            self.ups.append(nn.ConvTranspose1d(upsample_initial_channel // (2 ** i), ch, k, u, padding=(k - u) // 2))
            if self.nsf:
                if i + 1 < len(upsample_rates):
                    stride = math.prod(upsample_rates[i + 1:])
                    self.noise_convs.append(nn.Conv1d(1, ch, kernel_size=stride * 2, stride=stride,
                                                      padding=stride // 2))
                else:
                    self.noise_convs.append(nn.Conv1d(1, ch, kernel_size=1))
            for k2, d in zip(resblock_kernel_sizes, resblock_dilation_sizes):
                self.resblocks.append(block(ch, k2, d))
        self.conv_post = nn.Conv1d(ch, 1, 7, 1, padding=3, bias=False)
        self.cond = nn.Conv1d(gin_channels, upsample_initial_channel, 1)

    def forward(self, x, f0, g, n_res):
        if self.nsf:
            source = self.m_source(f0, self.upp).transpose(1, 2)
            if n_res * self.upp != source.shape[-1]:
                source = F.interpolate(source, size=n_res * self.upp, mode="linear")
        if n_res != x.shape[-1]:
            x = F.interpolate(x, size=n_res, mode="linear")
        x = self.conv_pre(x) + self.cond(g)
        for i, up in enumerate(self.ups):
            x = up(F.leaky_relu(x, LRELU_SLOPE))
            if self.nsf:
                x = x + self.noise_convs[i](source)
            blocks = self.resblocks[i * self.num_kernels: (i + 1) * self.num_kernels]
            x = sum(block(x) for block in blocks) / self.num_kernels
        return torch.tanh(self.conv_post(F.leaky_relu(x)))


class Synthesizer(nn.Module):
    """SynthesizerTrnMs{256,768}NSFsid{,_nono}: v1 voices take 256 features a frame, v2 768;
    with f0, the voice follows the pitch it is given."""

    def __init__(self, features, f0, spec_channels, segment_size, inter_channels, hidden_channels, filter_channels,
                 n_heads, n_layers, kernel_size, p_dropout, resblock, resblock_kernel_sizes, resblock_dilation_sizes,
                 upsample_rates, upsample_initial_channel, upsample_kernel_sizes, spk_embed_dim, gin_channels, sr):
        super().__init__()
        self.f0 = f0
        self.enc_p = TextEncoder(features, inter_channels, hidden_channels, filter_channels, n_heads, n_layers,
                                 kernel_size, f0=f0)
        self.dec = Generator(inter_channels, resblock, resblock_kernel_sizes, resblock_dilation_sizes,
                             upsample_rates, upsample_initial_channel, upsample_kernel_sizes, gin_channels,
                             rate=RATES.get(sr, sr) if f0 else None)
        self.flow = ResidualCouplingBlock(inter_channels, hidden_channels, 5, 1, 3, gin_channels)
        self.emb_g = nn.Embedding(spk_embed_dim, gin_channels)

    def infer(self, phone, lengths, pitch, nsff0, sid, skip_head: int, length: int, length2: int):
        """Audio for frames skip_head … skip_head+length, stretched to length2 frames (formant shift)."""
        g = self.emb_g(sid).unsqueeze(-1)
        flow_head = max(skip_head - 24, 0)
        dec_head = skip_head - flow_head
        m, logs, mask = self.enc_p(phone, pitch, lengths, flow_head)
        z = (m + torch.exp(logs) * torch.randn_like(m) * 0.66666) * mask
        z = self.flow.reverse(z, mask, g)
        z, mask = z[:, :, dec_head: dec_head + length], mask[:, :, dec_head: dec_head + length]
        if nsff0 is not None:
            nsff0 = nsff0[:, skip_head: skip_head + length]
        return self.dec(z * mask, nsff0, g, length2)


def load(path, device: torch.device, half: bool) -> tuple[Synthesizer, dict]:
    """A trained voice, and what its checkpoint says about it (rate, version, f0)."""
    checkpoint = torch.load(path, map_location="cpu", weights_only=True)
    weights = fold_weight_norm({k: v for k, v in checkpoint["weight"].items() if not k.startswith("enc_q.")})
    config = list(checkpoint["config"])
    config[-3] = weights["emb_g.weight"].shape[0]  # the number of speakers, as trained
    version = checkpoint.get("version", "v1")
    f0 = bool(checkpoint.get("f0", 1))
    model = Synthesizer(768 if version == "v2" else 256, f0, *config)
    missing = model.load_state_dict(weights, strict=False).missing_keys
    if missing:
        raise ValueError(f"not a voice model RVC trained ({missing[0]} is missing)")
    model = model.half() if half else model.float()
    rate = config[-1]
    info = {"rate": RATES.get(rate, rate), "version": version, "f0": f0}
    return model.eval().to(device), info
