"""python3 -m papa_mixer.voice.install [--force]: set up what voice conversion runs with.

    voice-runtime/venv     a Python of its own, with torch (for the GPU there is), numpy and faiss
    voice-runtime/assets   HuBERT (ContentVec) and RMVPE, the two base models every RVC voice uses
    voices/                where voice models can go, to be offered in the list

(in Papa Mixer's data folder). About 5 GB, downloaded once; run again, it only
checks (--force sets the Python up anew). It ends with a test run on the GPU,
which also prepares the GPU code, so that the first voice starts quickly.

Uses uv when there is one (it brings its own Python, which updates of the
system's do not break), else the system's Python and pip. Only the standard
library here: this runs before torch is there.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from .. import paths
from . import ASSETS, READY, find_webui, python, worker_env

REQUIREMENTS = ["torch>=2.7", "numpy>=1.26", "faiss-cpu>=1.8"]
PYTHON = "3.13"  # for uv: one that torch and faiss have been built for, for a while
QUICK = 8          # seconds: a test run this quick found its GPU code ready
WARM_UP_RUNS = 8
WEBUI_ASSETS = {"hubert_base.bin": "assets/hubert_base/pytorch_model.bin", "rmvpe.pt": "assets/rmvpe/rmvpe.pt"}


def say(text: str) -> None:
    print(f"  {text}", flush=True)


def run(*command) -> None:
    subprocess.run([str(c) for c in command], check=True)


def env_works() -> bool:
    try:
        return subprocess.run([str(python()), "-c", "import torch, numpy, faiss"], capture_output=True,
                              timeout=120).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def torch_index() -> tuple[str, str]:
    """For pip: where to get torch from, and for which device."""
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=name,compute_cap,driver_version", "--format=csv,noheader"],
                             capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.TimeoutExpired):
        out = ""
    if not out.strip():
        return "cpu", "no NVIDIA card found: the CPU (too slow for real time, on most computers)"
    name, cap, driver = (part.strip() for part in out.splitlines()[0].split(","))
    cap, driver = float(cap), int(driver.split(".")[0])
    if cap >= 7.5 and driver >= 580:
        build = "cu130"
    elif cap >= 7.5 and driver >= 570:
        build = "cu128"
    else:
        build = "cu126"
    return build, name


def set_up_env(force: bool) -> None:
    venv = paths.VOICE_RUNTIME / "venv"
    stamp = venv / "papa-mixer-requirements.json"
    wanted = json.dumps(REQUIREMENTS)
    if not force and env_works() and stamp.is_file() and stamp.read_text() == wanted:
        say("Python environment: ready")
        return
    if venv.exists() and (force or not env_works()):
        shutil.rmtree(venv)
    uv = shutil.which("uv")
    say("Python environment: installing torch, numpy and faiss (about 3 GB to download, once)…")
    if uv:
        if not python().exists():
            run(uv, "venv", "--quiet", "--managed-python", "--python", PYTHON, venv)
        run(uv, "pip", "install", "--python", python(), "--torch-backend", "auto", *REQUIREMENTS)
    else:
        build, device = torch_index()
        say(f"for: {device}")
        if not python().exists():
            run(sys.executable, "-m", "venv", venv)
        run(python(), "-m", "pip", "install", "--upgrade", "--index-url", f"https://download.pytorch.org/whl/{build}",
            REQUIREMENTS[0])
        run(python(), "-m", "pip", "install", "--upgrade", *REQUIREMENTS[1:])
    if not env_works():
        raise RuntimeError("the Python environment does not work (see above)")
    stamp.write_text(wanted)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def download(url: str, dest: Path, size: int) -> None:
    part = dest.with_suffix(dest.suffix + ".part")
    shown = 0.0
    with urllib.request.urlopen(url, timeout=60) as response, part.open("wb") as out:
        done = 0
        while chunk := response.read(1 << 20):
            out.write(chunk)
            done += len(chunk)
            if time.monotonic() - shown > 2 or done == size:
                shown = time.monotonic()
                print(f"\r    {dest.name}: {done * 100 // size} % of {size >> 20} MB", end="", flush=True)
    print(flush=True)
    part.replace(dest)


def fetch_assets() -> None:
    paths.VOICE_ASSETS.mkdir(parents=True, exist_ok=True)
    webui = find_webui()
    for name, (digest, size, url) in ASSETS.items():
        dest = paths.VOICE_ASSETS / name
        if dest.is_file() and dest.stat().st_size == size and sha256(dest) == digest:
            continue
        local = webui / WEBUI_ASSETS[name] if webui else None
        if local and local.is_file() and local.stat().st_size == size and sha256(local) == digest:
            say(f"{name}: taken from {webui}")
            tmp = dest.with_suffix(".part")
            tmp.unlink(missing_ok=True)
            try:
                os.link(local, tmp)
            except OSError:
                shutil.copyfile(local, tmp)
            tmp.replace(dest)
        else:
            say(f"{name}: downloading from Hugging Face (lj1995/VoiceConversionWebUI)…")
            download(url, dest, size)
        if sha256(dest) != digest:
            dest.unlink()
            raise RuntimeError(f"{name} did not download right (its checksum is wrong): try again")
    say("base models: ready")


def test_run() -> dict:
    out = subprocess.run([str(python()), "-m", "papa_mixer.voice.selftest"], env=worker_env(), cwd=paths.VOICE_RUNTIME,
                         capture_output=True, text=True)
    if out.returncode != 0:
        if "OutOfMemoryError" in out.stderr:
            raise RuntimeError("the GPU's memory is full: another program is using it")
        sys.stderr.write(out.stderr[-3000:])
        raise RuntimeError("it stopped with an error (see above)")
    return json.loads(out.stdout.strip().splitlines()[-1])


def warm_up(report=say) -> dict:
    """Test runs until one is quick: the GPU code they build is then all in the cache (see selftest)."""
    for attempt in range(1, WARM_UP_RUNS + 1):
        info = test_run()
        if info["seconds"] < QUICK:
            break
        report(f"preparing the GPU code, run {attempt}: {info['seconds']:.0f} s")
    return info


def main() -> None:
    if "--warm-up" in sys.argv[1:]:  # started by the worker when it found the GPU code gone (a driver update)
        warm_up(report=lambda text: print(text, flush=True))
        return
    force = "--force" in sys.argv[1:]
    print("Voice conversion:", flush=True)
    paths.VOICE_RUNTIME.mkdir(parents=True, exist_ok=True)
    paths.VOICES_DIR.mkdir(parents=True, exist_ok=True)
    try:
        set_up_env(force)
        fetch_assets()
    except (OSError, RuntimeError, subprocess.CalledProcessError, ValueError) as error:
        READY.unlink(missing_ok=True)
        sys.exit(f"  Voice conversion is not installed: {error}")
    # What it needs is there: a test run that fails now (the GPU busy with something
    # else) does not take it away. A voice that cannot start says why, in the app.
    say("test run (the first ones prepare the GPU code: a minute or two, once)…")
    try:
        info = warm_up()
        say(f"runs on: {info['device']} (torch {info['torch']}): starts in {info['seconds']} s, "
            f"{info['block_ms']} ms for a 100 ms block")
    except (OSError, RuntimeError, ValueError) as error:
        info = {"test run": f"failed: {error}"}
        say(f"the test run failed: {error}. Installed anyway; to test again: ./install.sh")
    READY.write_text(json.dumps({**info, "installed": time.strftime("%Y-%m-%d %H:%M")}, indent=2))
    say(f"ready. Voice models (.pth, with their .index) can go in {paths.VOICES_DIR}")


if __name__ == "__main__":
    main()
