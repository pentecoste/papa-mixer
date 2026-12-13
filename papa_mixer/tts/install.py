"""python3 -m papa_mixer.tts.install [--force]: set up text to speech.

    tts-runtime/venv    a Python of its own with Piper (piper-tts, onnxruntime): about 170 MB
    tts-voices/         Piper's voices; Paola and Riccardo (Italian) come now, about 90 MB

(in Papa Mixer's data folder). Run again, it only checks (--force sets the
Python up anew). It ends with a test: a word said into nothing.

Uses uv when there is one (its own Python, which updates of the system's do
not break), else the system's Python and pip. Only the standard library here.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time

from .. import paths
from . import READY, WITH_INSTALL, download, files, label, python

REQUIREMENTS = ["piper-tts>=1.3,<2"]
PYTHON = "3.13"


def say(text: str) -> None:
    print(f"  {text}", flush=True)


def run(*command) -> None:
    subprocess.run([str(c) for c in command], check=True)


def env_works() -> bool:
    try:
        return subprocess.run([str(python()), "-c", "import piper"], capture_output=True, timeout=60).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def set_up_env(force: bool) -> None:
    venv = paths.TTS_RUNTIME / "venv"
    stamp = venv / "papa-mixer-requirements.json"
    wanted = json.dumps(REQUIREMENTS)
    if not force and env_works() and stamp.is_file() and stamp.read_text() == wanted:
        say("Python environment: ready")
        return
    if venv.exists():
        shutil.rmtree(venv)
    say("Python environment: installing Piper…")
    uv = shutil.which("uv")
    if uv:
        run(uv, "venv", "--quiet", "--managed-python", "--python", PYTHON, venv)
        run(uv, "pip", "install", "--quiet", "--python", python(), *REQUIREMENTS)
    else:
        run(sys.executable, "-m", "venv", venv)
        run(python(), "-m", "pip", "install", "--quiet", "--upgrade", *REQUIREMENTS)
    if not env_works():
        raise RuntimeError("the Python environment does not work (see above)")
    stamp.write_text(wanted)


def test() -> None:
    """Say a word with the first voice, into nothing."""
    code = ("import sys; from piper import PiperVoice; "
            "v = PiperVoice.load(sys.argv[1]); sum(len(c.audio_int16_bytes) for c in v.synthesize('prova'))")
    out = subprocess.run([str(python()), "-c", code, str(files(WITH_INSTALL[0])[0])], capture_output=True, text=True)
    if out.returncode != 0:
        sys.stderr.write(out.stderr[-2000:])
        raise RuntimeError("the test failed (see above)")


def main() -> None:
    print("Text to speech:", flush=True)
    paths.TTS_RUNTIME.mkdir(parents=True, exist_ok=True)
    try:
        set_up_env("--force" in sys.argv[1:])
        for voice in WITH_INSTALL:
            if not all(f.is_file() for f in files(voice)):
                say(f"voice {label(voice)}: downloading…")
            download(voice)
        say("voices: ready")
        test()
    except (OSError, RuntimeError, subprocess.CalledProcessError, ValueError) as error:
        READY.unlink(missing_ok=True)
        sys.exit(f"  Text to speech is not installed: {error}")
    READY.write_text(json.dumps({"installed": time.strftime("%Y-%m-%d %H:%M")}))
    say(f"ready. Other Piper voices (.onnx with their .onnx.json) can go in {paths.TTS_VOICES}")


if __name__ == "__main__":
    main()
