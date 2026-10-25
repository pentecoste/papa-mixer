"""Building blocks shared by every effect.

An effect turns its parameter values into a piece of PipeWire filter-chain
graph: some nodes, the links between them, one input port and one output
port. The graph is mono; filter-chain runs a copy of it for each channel.

An external effect (voice conversion) runs in a process of its own instead:
the chain is split around it.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path

from .. import native

INSTALL_HINT = "Not installed: run Papa Mixer's install.sh again to set it up"


@dataclass(frozen=True)
class Param:
    """A number, set with a slider."""

    kind = "number"
    key: str
    label: str
    min: float
    max: float
    default: float
    unit: str = ""
    step: float = 1.0
    log: bool = False
    restart: bool = False  # changing it rebuilds the plugin (a short gap)

    def clamp(self, value: float) -> float:
        return min(self.max, max(self.min, float(value)))

    def format(self, value: float) -> str:
        return format_value(self.unit, value, self.step)


@dataclass(frozen=True)
class Choice:
    """A value picked from a list; with kind "file", any file (the list only suggests)."""

    key: str
    label: str
    default: str
    options: tuple[tuple[str, str], ...] = ()  # (value, label)
    kind: str = "choice"
    restart: bool = False

    def clamp(self, value) -> str:
        value = str(value)
        if self.kind == "file" or any(v == value for v, _ in self.options):
            return value
        return self.default

    def format(self, value: str) -> str:
        label = next((l for v, l in self.options if v == value), None)
        if label:
            return label
        return Path(value).stem if value else "none"


def format_value(unit: str, value: float, step: float = 1.0) -> str:
    if unit == "Hz":
        if value >= 1000:
            return f"{value / 1000:.{0 if value >= 10000 else 1}f} kHz"
        if value < 10:
            return f"{value:.{2 if value < 1 else 1}f} Hz"
        return f"{round(value)} Hz"
    if unit == "dB":
        digits = 1 if step < 1 else 0
        return f"{value:+.{digits}f} dB".replace("+0 ", "0 ").replace("+0.0 ", "0.0 ")
    if unit == "%":
        return f"{round(value)} %"
    if unit == "ms":
        return f"{round(value)} ms"
    if unit == ":1":
        return f"{value:.1f}:1"
    if unit == "st":
        digits = 1 if step < 1 and value != round(value) else 0
        return f"{value:+.{digits}f} st".replace("+0 ", "0 ").replace("+0.0 ", "0.0 ")
    if unit == "ct":
        return f"{round(value)} cents"
    if unit == "LUFS":
        return f"{round(value)} LUFS"
    if unit == "s":
        return f"{value:.1f} s"
    if unit == "bit":
        return f"{round(value)} bit"
    if step >= 1:
        return f"{round(value)}"
    return f"{value:.2f}"


def db_to_gain(db: float) -> float:
    return 10 ** (db / 20)


@dataclass
class Context:
    """What an effect may need to know about where it is being built."""

    plugin_id: str
    index: int
    ir_dir: Path
    files: list[Path] = field(default_factory=list)  # files the plugin uses


class GraphBuilder:
    """Collects the filter-chain nodes and links of one plugin."""

    def __init__(self) -> None:
        self.nodes: list[dict] = []
        self.links: list[tuple[str, str]] = []

    def add(self, name: str, label: str, *, type: str = "builtin", plugin: str | None = None,
            config: dict | None = None) -> str:
        node = {"type": type, "name": name, "label": label}
        if plugin:
            node["plugin"] = plugin
        if config:
            node["config"] = config
        self.nodes.append(node)
        return name

    def link(self, output: str, input: str) -> None:
        self.links.append((output, input))


@dataclass(frozen=True)
class Biquad:
    """A filter stage, as drawn in the frequency response."""

    kind: str  # lowpass, highpass, lowshelf, highshelf, peaking
    freq: float
    gain: float = 0.0
    q: float = 0.7071


class Effect:
    type = ""
    name = ""
    params: tuple[Param | Choice, ...] = ()
    external = False  # runs in a process of its own, outside the filter graph
    install_hint = ""  # when not available: offered anyway (greyed out), with this as the reason

    def available(self) -> bool:
        return True

    def param(self, key: str) -> Param | Choice:
        return next(p for p in self.params if p.key == key)

    def defaults(self) -> dict:
        return {p.key: p.default for p in self.params}

    def values(self, given: dict) -> dict:
        values = self.defaults()
        for p in self.params:
            if p.key in given:
                values[p.key] = p.clamp(given[p.key])
        return values

    def build(self, g: GraphBuilder, prefix: str, values: dict, ctx: Context) -> tuple[str, str]:
        """Add the nodes to g and return (input port, output port)."""
        raise NotImplementedError

    def controls(self, prefix: str, values: dict) -> dict[str, float]:
        """Control port values, as "<node>:<port>". They can change at runtime."""
        return {}

    def response(self, values: dict) -> list[Biquad]:
        return []

    def summary(self, values: dict) -> str:
        return self.name


class NativeEffect(Effect):
    """One of Papa Mixer's own LADSPA plugins (see native/): a single node, with ports In and Out."""

    library = ""
    label = ""
    install_hint = INSTALL_HINT

    def available(self) -> bool:
        return native.has(self.library, self.label)

    def build(self, g, prefix, values, ctx):
        g.add(prefix, self.label, type="ladspa", plugin=str(native.path(self.library)))
        return f"{prefix}:In", f"{prefix}:Out"


# Frequency response, for drawing. PipeWire's biquads follow the Audio EQ
# Cookbook formulas; the shelves use a fixed slope of 1.

RATE = 48000


def coefficients(b: Biquad, rate: int = RATE) -> tuple[float, ...]:
    a = 10 ** (b.gain / 40)
    w = 2 * math.pi * min(b.freq, rate / 2 * 0.999) / rate
    c, s = math.cos(w), math.sin(w)
    alpha = s / (2 * b.q)
    if b.kind == "lowpass":
        return ((1 - c) / 2, 1 - c, (1 - c) / 2, 1 + alpha, -2 * c, 1 - alpha)
    if b.kind == "highpass":
        return ((1 + c) / 2, -(1 + c), (1 + c) / 2, 1 + alpha, -2 * c, 1 - alpha)
    if b.kind == "peaking":
        return (1 + alpha * a, -2 * c, 1 - alpha * a, 1 + alpha / a, -2 * c, 1 - alpha / a)
    alpha = s / 2 * math.sqrt(2)
    sa = 2 * math.sqrt(a) * alpha
    if b.kind == "lowshelf":
        return (a * ((a + 1) - (a - 1) * c + sa), 2 * a * ((a - 1) - (a + 1) * c), a * ((a + 1) - (a - 1) * c - sa),
                (a + 1) + (a - 1) * c + sa, -2 * ((a - 1) + (a + 1) * c), (a + 1) + (a - 1) * c - sa)
    if b.kind == "highshelf":
        return (a * ((a + 1) + (a - 1) * c + sa), -2 * a * ((a - 1) + (a + 1) * c), a * ((a + 1) + (a - 1) * c - sa),
                (a + 1) - (a - 1) * c + sa, 2 * ((a - 1) - (a + 1) * c), (a + 1) - (a - 1) * c - sa)
    return (1, 0, 0, 1, 0, 0)


def magnitude_db(stages: list[tuple[float, ...]], freq: float, rate: int = RATE) -> float:
    w = 2 * math.pi * freq / rate
    c1, s1, c2, s2 = math.cos(w), math.sin(w), math.cos(2 * w), math.sin(2 * w)
    total = 0.0
    for b0, b1, b2, a0, a1, a2 in stages:
        nr, ni = b0 + b1 * c1 + b2 * c2, -(b1 * s1 + b2 * s2)
        dr, di = a0 + a1 * c1 + a2 * c2, -(a1 * s1 + a2 * s2)
        total += 10 * math.log10(max(1e-30, (nr * nr + ni * ni) / (dr * dr + di * di)))
    return total
