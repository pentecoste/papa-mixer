"""The persistent configuration: plugins, their effect chains and connections."""

from __future__ import annotations

import json
import os
import re
import tempfile
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from . import paths


@dataclass
class Endpoint:
    """Something a plugin takes audio from or sends audio to.

    kind "node": a PipeWire node, by node.name (a device, the monitor of an
    output, another plugin, the stream of a loopback or filter). The engine
    links it port by port.
    kind "app": every playback stream of an application, by application.name.
    kind "rec": every recording stream of an application.

    Every connection is one more link, like one drawn in qpwgraph: an app
    keeps playing (or recording) wherever it already does, and nothing else
    is unlinked or moved (unless the user asks: see Engine.cmd_isolate).

    away: for an app, the nodes (node keys) it was disconnected from with
    "Disconnect from everything else". Apps make new streams (Soundrio one
    for every sound) that the session manager links where they ask to go:
    those links, to these nodes, are removed as they appear.
    """

    kind: str
    name: str
    label: str = ""
    away: list[str] = field(default_factory=list, compare=False)

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.name}" if self.kind in ("app", "rec") else self.name

    def to_dict(self) -> dict:
        data = {self.kind: self.name, "label": self.label}
        if self.away:
            data["away"] = list(self.away)
        return data

    @classmethod
    def from_dict(cls, data: dict) -> Endpoint:
        kind = next((k for k in ("app", "rec") if k in data), "node")
        return cls(kind, data[kind], data.get("label", ""), list(data.get("away", [])))


@dataclass
class Fx:
    """One effect in a plugin's chain."""

    type: str
    params: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"type": self.type, "params": dict(self.params)}

    @classmethod
    def from_dict(cls, data: dict) -> Fx:
        return cls(data["type"], dict(data.get("params", {})))


@dataclass
class Plugin:
    id: str
    name: str
    chain: list[Fx] = field(default_factory=list)
    inputs: list[Endpoint] = field(default_factory=list)
    outputs: list[Endpoint] = field(default_factory=list)
    bypass: bool = False
    mute: bool = False
    volume_in: int = 100
    volume_out: int = 100
    tts_voice: str = ""  # text to speech said into it: the voice ("" for the default), and how fast
    tts_speed: float = 1.0

    @property
    def in_node(self) -> str:
        return paths.in_node(self.id)

    @property
    def out_node(self) -> str:
        return paths.out_node(self.id)

    def endpoints(self, direction: str) -> list[Endpoint]:
        return self.inputs if direction == "in" else self.outputs

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "bypass": self.bypass,
            "mute": self.mute,
            "volume_in": self.volume_in,
            "volume_out": self.volume_out,
            "tts_voice": self.tts_voice,
            "tts_speed": self.tts_speed,
            "chain": [fx.to_dict() for fx in self.chain],
            "inputs": [ep.to_dict() for ep in self.inputs],
            "outputs": [ep.to_dict() for ep in self.outputs],
        }

    @classmethod
    def from_dict(cls, data: dict) -> Plugin:
        return cls(
            id=data["id"],
            name=data.get("name", data["id"]),
            chain=[Fx.from_dict(fx) for fx in data.get("chain", [])],
            inputs=[Endpoint.from_dict(ep) for ep in data.get("inputs", [])],
            outputs=[Endpoint.from_dict(ep) for ep in data.get("outputs", [])],
            bypass=bool(data.get("bypass", False)),
            mute=bool(data.get("mute", False)),
            volume_in=int(data.get("volume_in", 100)),
            volume_out=int(data.get("volume_out", 100)),
            tts_voice=str(data.get("tts_voice", "")),
            tts_speed=float(data.get("tts_speed", 1.0)),
        )


@dataclass
class VoiceKeys:
    """The keys that switch voice (papa-ctl voice, bound in the window manager):
    on which plugin, which presets they go through, and the one they are at."""

    plugin: str = ""
    voices: list[str] = field(default_factory=list)
    at: str = ""

    def to_dict(self) -> dict:
        return {"plugin": self.plugin, "voices": list(self.voices), "at": self.at}

    @classmethod
    def from_dict(cls, data: dict) -> VoiceKeys:
        return cls(str(data.get("plugin", "")), [str(v) for v in data.get("voices", [])], str(data.get("at", "")))


@dataclass
class Config:
    plugins: list[Plugin] = field(default_factory=list)
    presets: dict[str, list[Fx]] = field(default_factory=dict)
    voice_keys: VoiceKeys = field(default_factory=VoiceKeys)
    path: Path = paths.CONFIG_FILE

    def plugin(self, plugin_id: str) -> Plugin | None:
        return next((p for p in self.plugins if p.id == plugin_id), None)

    def new_id(self, name: str) -> str:
        base = slug(name)
        candidate, n = base, 2
        while self.plugin(candidate):
            candidate = f"{base}-{n}"
            n += 1
        return candidate

    def to_dict(self) -> dict:
        return {
            "version": 1,
            "plugins": [p.to_dict() for p in self.plugins],
            "presets": {name: [fx.to_dict() for fx in chain] for name, chain in self.presets.items()},
            "voice_keys": self.voice_keys.to_dict(),
        }

    @classmethod
    def load(cls, path: Path = paths.CONFIG_FILE) -> Config:
        try:
            data = json.loads(path.read_text())
        except FileNotFoundError:
            return cls(path=path)
        return cls(
            plugins=[Plugin.from_dict(p) for p in data.get("plugins", [])],
            presets={name: [Fx.from_dict(fx) for fx in chain] for name, chain in data.get("presets", {}).items()},
            voice_keys=VoiceKeys.from_dict(data.get("voice_keys", {})),
            path=path,
        )

    def save(self) -> None:
        write_atomic(self.path, json.dumps(self.to_dict(), indent=2, ensure_ascii=False) + "\n")


def slug(name: str) -> str:
    text = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    text = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    return text or "plugin"


def write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.replace(tmp, path)
