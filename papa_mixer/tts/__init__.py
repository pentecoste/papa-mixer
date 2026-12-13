"""Text to speech: typed text said into a plugin, so that it goes through the
plugin's effects (voice conversion too) like a voice from a microphone.

It speaks with Piper (piper-tts: ONNX voices that run on the CPU, many
times faster than real time), in a small Python of its own (install), from
a worker the engine starts when something is first said (worker). Voices
come from Piper's collection (rhasspy/piper-voices on Hugging Face): two
Italian ones are downloaded at install, the others when first chosen. Any
Piper voice put in the voices folder (.onnx with its .onnx.json) is offered
too.

Only the standard library here: the engine and the app use it as well.
"""

from __future__ import annotations

import hashlib
import urllib.request
from pathlib import Path

from .. import paths

DOWNLOADS = "https://huggingface.co/rhasspy/piper-voices/resolve/main"
# id: (label, (size, md5) of the .onnx, (size, md5) of the .onnx.json), as Piper's voices.json gives them
VOICES = {
    "it_IT-paola-medium": ("Paola (Italian)", (63511038, "3a44e73b12ca5d0c21a72e388b5847c8"),
                           (7099, "cd471a3757c88a7a4baee6207248b5d5")),
    "it_IT-serena-medium": ("Serena (Italian)", (63516051, "f8c82f1139dfa382686bd7564a633400"),
                            (5254, "a0b3d407bc039d501219857e5aa0e34e")),
    "it_IT-riccardo-x_low": ("Riccardo (Italian)", (28130791, "2c564b67f6bfaf3ad02d28ab528929b8"),
                             (4161, "ed24cd550b79acbdc337e519849e9636")),
    "en_US-lessac-medium": ("Lessac (English, US)", (63201294, "2fc642b535197b6305c7c8f92dc8b24f"),
                            (4885, "c1f2b7bddefe113f3255ff9ef234cfd3")),
    "en_US-ryan-medium": ("Ryan (English, US)", (63201294, "8f06d3aff8ded5a7f13f907e6bec32ac"),
                          (4883, "f173a2b5202b3e4128ccc3ed8195306c")),
    "en_GB-alan-medium": ("Alan (English, UK)", (63201294, "8f6b35eeb8ef6269021c6cb6d2414c9b"),
                          (4888, "b11d9afd0a8f5372c42a52fbd6e021d4")),
}
DEFAULT = "it_IT-paola-medium"
WITH_INSTALL = ("it_IT-paola-medium", "it_IT-riccardo-x_low")
READY = paths.TTS_RUNTIME / "ready.json"  # written by install once Piper works


def python() -> Path:
    return paths.TTS_RUNTIME / "venv" / "bin" / "python"


def ready() -> bool:
    return READY.is_file() and python().exists()


def files(voice: str) -> tuple[Path, Path]:
    model = paths.TTS_VOICES / f"{voice}.onnx"
    return model, model.with_name(model.name + ".json")


def downloaded(voice: str) -> bool:
    return all(f.is_file() for f in files(voice))


def voices() -> list[tuple[str, str]]:
    """(id, label) of every voice that can be chosen: Piper's we know, then those put in the folder."""
    found = [(v, label) for v, (label, *_) in VOICES.items()]
    try:
        own = sorted(p.name[:-len(".onnx")] for p in paths.TTS_VOICES.glob("*.onnx"))
    except OSError:
        own = []
    return found + [(v, v) for v in own if v not in VOICES and downloaded(v)]


def label(voice: str) -> str:
    return VOICES[voice][0] if voice in VOICES else voice


def url(voice: str, suffix: str) -> str:
    """Where Piper keeps a voice's file: <language>/<locale>/<name>/<quality>/<id><suffix>."""
    locale, name, quality = voice.split("-", 2)
    return f"{DOWNLOADS}/{locale.split('_')[0]}/{locale}/{name}/{quality}/{voice}{suffix}"


def md5(path: Path) -> str:
    digest = hashlib.md5()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def download(voice: str) -> Path:
    """Download one of Piper's voices we know (checked), unless it is there already. Returns the .onnx."""
    if downloaded(voice):
        return files(voice)[0]
    if voice not in VOICES:
        raise ValueError(f"No voice called “{voice}” in {paths.TTS_VOICES}")
    paths.TTS_VOICES.mkdir(parents=True, exist_ok=True)
    _, *expected = VOICES[voice]
    for dest, suffix, (size, digest) in zip(files(voice), (".onnx", ".onnx.json"), expected):
        if dest.is_file() and dest.stat().st_size == size:
            continue
        part = dest.with_name(dest.name + ".part")
        with urllib.request.urlopen(url(voice, suffix), timeout=60) as response, part.open("wb") as out:
            while chunk := response.read(1 << 20):
                out.write(chunk)
        if part.stat().st_size != size or md5(part) != digest:
            part.unlink()
            raise ValueError(f"The voice {label(voice)} did not download right: try again")
        part.replace(dest)
    return files(voice)[0]
