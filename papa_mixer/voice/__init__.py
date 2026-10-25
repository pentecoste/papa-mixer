"""Voice conversion with RVC models.

Papa Mixer brings its own copy of what RVC needs to convert a voice in real
time (rvc/), and installs what that needs to run (install): a Python of its
own with torch, and the two base models every RVC voice uses. No RVC
installation is needed; if there is one (an RVC WebUI, where the voices were
trained), its trained voices are offered too.

The conversion runs in `worker`, started by `launch` with that Python.
"""

from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path

from .. import paths

ASSETS = {  # file: (sha256, size, where to download it)
    "hubert_base.bin": ("cc8c20f4b90a520757260197a3ff2505705a7adbd20ad9eeaa4e1a9b38442ef5", 189206711,
                        "https://huggingface.co/lj1995/VoiceConversionWebUI/resolve/main/hubert_base/pytorch_model.bin"),
    "rmvpe.pt": ("6d62215f4306e3ca278246188607209f09af3dc77ed4232efdd069798c4ec193", 181184272,
                 "https://huggingface.co/lj1995/VoiceConversionWebUI/resolve/main/rmvpe.pt"),
}
READY = paths.VOICE_RUNTIME / "ready.json"  # written by install once everything works


def python() -> Path:
    return paths.VOICE_RUNTIME / "venv" / "bin" / "python"


def ready() -> dict | None:
    """What install found when it finished (the device, torch), or None if voice conversion is not installed."""
    try:
        info = json.loads(READY.read_text())
    except (OSError, ValueError):
        return None
    if not python().exists() or any(not (paths.VOICE_ASSETS / name).is_file() for name in ASSETS):
        return None
    return info


def worker_env() -> dict[str, str]:
    """The environment of the voice runtime's Python."""
    return dict(
        os.environ,
        PYTHONPATH=str(Path(__file__).resolve().parents[2]),  # where papa_mixer is
        PYTHONUNBUFFERED="1",
        OMP_NUM_THREADS="4",
        # The GPU code torch does not ship ready for every card is compiled on first use, and kept: in a
        # cache of our own (the shared one is small, and other programs push ours out of it), big enough.
        CUDA_CACHE_PATH=str(paths.CACHE_DIR / "cuda"),
        CUDA_CACHE_MAXSIZE=str(4 << 30),
    )


NAMES = ("Retrieval-based-Voice-Conversion-WebUI", "RVC-WebUI", "RVC")
PLACES = ("", "Documenti", "Documents", "Codice", "Documenti/Codice", "Programs", "src", "git")


def is_webui(path: Path) -> bool:
    return (path / "assets" / "weights").is_dir() and (path / "infer").is_dir()


@lru_cache(maxsize=1)
def find_webui() -> Path | None:
    """An RVC WebUI: $PAPA_MIXER_RVC_HOME, or one in a usual place under the home folder."""
    given = os.environ.get("PAPA_MIXER_RVC_HOME")
    if given:
        return Path(given) if is_webui(Path(given)) else None
    home = Path.home()
    for place in PLACES:
        for name in NAMES:
            if is_webui(home / place / name):
                return home / place / name
    for place in PLACES:
        folder = home / place
        try:
            entries = list(folder.iterdir()) if folder.is_dir() else []
        except OSError:
            continue
        for entry in entries:
            if entry.is_dir() and is_webui(entry):
                return entry
    return None


def model_dirs() -> list[Path]:
    """Where voice models are looked for: Papa Mixer's voices folder, and an RVC WebUI's."""
    webui = find_webui()
    return [paths.VOICES_DIR] + ([webui / "assets" / "weights"] if webui else [])


def models() -> list[Path]:
    """The voice models found, newest first."""
    found = []
    for folder in model_dirs():
        try:
            found += [p for pattern in ("*.pth", "*/*.pth") for p in folder.glob(pattern) if p.is_file()]
        except OSError:
            pass
    return sorted(found, key=lambda p: p.stat().st_mtime, reverse=True)


def index_for(model: str | Path) -> Path | None:
    """The retrieval index trained with a model, if there is one ("added_", never "trained_"):
    next to it, or where RVC WebUI keeps them."""
    model = Path(model)
    name = model.stem
    places = [model.parent, model.parent / name]
    webui = find_webui()
    if webui:
        places += [webui / "logs" / name, webui / "assets" / "indices"]
    for folder in places:
        try:
            candidates = [p for p in sorted(folder.glob("*.index")) if "trained_" not in p.name]
            alone = folder.name == name or len(list(folder.glob("*.pth"))) == 1  # a folder of its own
        except OSError:
            continue
        named = [p for p in candidates if name.lower() in p.name.lower()]
        if named or (candidates and alone):
            return (named or candidates)[0]
    return None
