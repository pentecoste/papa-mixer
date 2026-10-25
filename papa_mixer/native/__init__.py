"""Papa Mixer's own LADSPA plugins, in C, for what PipeWire's builtin filters cannot do.

    papa-fx.so      papa_chorus, papa_crusher             needs a C compiler
    papa-pitch.so   papa_pitch (with Rubber Band's live   needs Rubber Band 4 too
                    shifter)

install.sh builds them next to this file: python3 -m papa_mixer.native. An
effect is offered when its library is there and loads.
"""

from __future__ import annotations

import ctypes
import functools
import os
import shutil
import subprocess
from pathlib import Path

HERE = Path(__file__).parent
LIBRARIES = {  # name: (source, what it needs to build and run)
    "fx": ("fx.c", None),
    "pitch": ("pitch.c", "rubberband >= 4.0"),
}


def path(name: str) -> Path:
    return HERE / f"papa-{name}.so"


class _Descriptor(ctypes.Structure):
    _fields_ = [("UniqueID", ctypes.c_ulong), ("Label", ctypes.c_char_p)]  # the start of LADSPA_Descriptor


@functools.cache
def labels(name: str) -> frozenset[str]:
    """The plugins a library has, or none if it is not built or does not load."""
    return read_labels(path(name))


def read_labels(library: Path) -> frozenset[str]:
    try:
        lib = ctypes.CDLL(str(library))
    except OSError:
        return frozenset()
    lib.ladspa_descriptor.restype = ctypes.POINTER(_Descriptor)
    lib.ladspa_descriptor.argtypes = [ctypes.c_ulong]
    found, i = set(), 0
    while descriptor := lib.ladspa_descriptor(i):
        found.add(descriptor.contents.Label.decode())
        i += 1
    return frozenset(found)


def has(name: str, label: str) -> bool:
    return label in labels(name)


def build(dest: Path = HERE) -> list[str]:
    """Build every library that can be built here; what could not be, in words."""
    cc = os.environ.get("CC") or shutil.which("cc") or shutil.which("gcc") or shutil.which("clang")
    if not cc:
        return ["no C compiler (cc): on Arch, sudo pacman -S gcc"]
    problems = []
    for name, (source, needs) in LIBRARIES.items():
        flags = []
        if needs:
            package, _, version = needs.partition(" >= ")
            try:
                ok = subprocess.run(["pkg-config", f"--atleast-version={version}", package]).returncode == 0
                if ok:
                    flags = subprocess.run(["pkg-config", "--cflags", "--libs", package], capture_output=True,
                                           text=True, check=True).stdout.split()
            except (OSError, subprocess.CalledProcessError):
                ok = False
            if not ok:
                problems.append(f"{name}: needs {needs} (on Arch: sudo pacman -S {package})")
                continue
        out = dest / path(name).name
        part = out.with_name(out.name + ".part")
        command = [cc, "-O2", "-shared", "-fPIC", "-Wall", "-o", str(part), str(HERE / source), *flags, "-lm"]
        result = subprocess.run(command, capture_output=True, text=True)
        if result.returncode != 0:
            part.unlink(missing_ok=True)
            problems.append(f"{name}: the build failed:\n{result.stderr.strip()}")
            continue
        # A new file, not the old one rewritten: plugins running keep the one they loaded.
        part.replace(out)
    return problems
