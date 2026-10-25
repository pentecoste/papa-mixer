"""The speech features RVC voices are trained on: HuBERT base, as ContentVec
trained it (hubert_base, see voice.install). It is what transformers' HubertModel
computes with that checkpoint, written out: seven convolutions, then twelve
transformer layers. RVC v1 voices take layer 9 through final_proj (256 values a
frame), v2 voices the last layer (768).
"""

from __future__ import annotations

import torch
import torch.nn.functional as F
from torch import nn

WIDTH, HEADS, LAYERS = 768, 12, 12
CONVS = [(10, 5)] + [(3, 2)] * 4 + [(2, 2)] * 2  # kernel, stride: 320 samples (20 ms at 16 kHz) a frame


class ConvLayer(nn.Module):
    def __init__(self, cin: int, kernel: int, stride: int, norm: bool):
        super().__init__()
        self.conv = nn.Conv1d(cin, 512, kernel, stride, bias=False)
        if norm:
            self.layer_norm = nn.GroupNorm(512, 512)

    def forward(self, x):
        x = self.conv(x)
        if hasattr(self, "layer_norm"):
            x = self.layer_norm(x)
        return F.gelu(x)


class FeatureExtractor(nn.Module):
    def __init__(self):
        super().__init__()
        self.conv_layers = nn.ModuleList(ConvLayer(1 if i == 0 else 512, k, s, i == 0)
                                         for i, (k, s) in enumerate(CONVS))

    def forward(self, x):
        for layer in self.conv_layers:
            x = layer(x)
        return x


class FeatureProjection(nn.Module):
    def __init__(self):
        super().__init__()
        self.layer_norm = nn.LayerNorm(512)
        self.projection = nn.Linear(512, WIDTH)

    def forward(self, x):
        return self.projection(self.layer_norm(x))


class PositionalConv(nn.Module):
    def __init__(self):
        super().__init__()
        self.conv = nn.Conv1d(WIDTH, WIDTH, 128, padding=64, groups=16)

    def forward(self, x):  # [b, t, c]
        return F.gelu(self.conv(x.transpose(1, 2))[:, :, :-1]).transpose(1, 2)


class Attention(nn.Module):
    def __init__(self):
        super().__init__()
        self.q_proj, self.k_proj, self.v_proj, self.out_proj = (nn.Linear(WIDTH, WIDTH) for _ in range(4))

    def forward(self, x):
        b, t, _ = x.shape

        def heads(proj):
            return proj(x).view(b, t, HEADS, WIDTH // HEADS).transpose(1, 2)

        y = F.scaled_dot_product_attention(heads(self.q_proj), heads(self.k_proj), heads(self.v_proj))
        return self.out_proj(y.transpose(1, 2).reshape(b, t, WIDTH))


class FeedForward(nn.Module):
    def __init__(self):
        super().__init__()
        self.intermediate_dense = nn.Linear(WIDTH, 3072)
        self.output_dense = nn.Linear(3072, WIDTH)

    def forward(self, x):
        return self.output_dense(F.gelu(self.intermediate_dense(x)))


class Layer(nn.Module):
    def __init__(self):
        super().__init__()
        self.attention = Attention()
        self.layer_norm = nn.LayerNorm(WIDTH)
        self.feed_forward = FeedForward()
        self.final_layer_norm = nn.LayerNorm(WIDTH)

    def forward(self, x):
        x = self.layer_norm(x + self.attention(x))
        return self.final_layer_norm(x + self.feed_forward(x))


class Encoder(nn.Module):
    def __init__(self):
        super().__init__()
        self.pos_conv_embed = PositionalConv()
        self.layer_norm = nn.LayerNorm(WIDTH)
        self.layers = nn.ModuleList(Layer() for _ in range(LAYERS))


class HuBERT(nn.Module):
    def __init__(self):
        super().__init__()
        self.feature_extractor = FeatureExtractor()
        self.feature_projection = FeatureProjection()
        self.encoder = Encoder()
        self.final_proj = nn.Linear(WIDTH, 256)

    def forward(self, wav: torch.Tensor, version: str) -> torch.Tensor:
        """[1, samples] at 16 kHz -> [1, frames, 256 (v1) or 768 (v2)]."""
        x = self.feature_extractor(wav[:, None]).transpose(1, 2)
        x = self.feature_projection(x)
        x = self.encoder.layer_norm(x + self.encoder.pos_conv_embed(x))
        last = 9 if version == "v1" else LAYERS
        for layer in self.encoder.layers[:last]:
            x = layer(x)
        return self.final_proj(x) if version == "v1" else x


def fold_weight_norm(weights: dict) -> dict:
    """Weights saved with weight norm (as g and v, in either of torch's namings) as plain weights."""
    weights = dict(weights)
    for g_suffix, v_suffix in ((".weight_g", ".weight_v"),
                               (".parametrizations.weight.original0", ".parametrizations.weight.original1")):
        for key in [k for k in weights if k.endswith(g_suffix)]:
            base = key[: -len(g_suffix)]
            g, v = weights.pop(key).float(), weights.pop(base + v_suffix).float()
            dims = [d for d in range(v.dim()) if g.shape[d] == 1]  # the norm is over the dims g does not have
            weights[base + ".weight"] = v * (g / v.norm(dim=dims, keepdim=True))
    return weights


def load(path, device: torch.device, half: bool) -> HuBERT:
    weights = fold_weight_norm(torch.load(path, map_location="cpu", weights_only=True))
    weights.pop("masked_spec_embed", None)  # for training
    model = HuBERT()
    model.load_state_dict(weights)
    model = model.half() if half else model.float()
    return model.eval().to(device)
