"""papa-mixer-voice <plugin id>: start the plugin's voice worker with the voice runtime's Python.

The engine writes the worker's settings before starting the unit that runs this.
"""

import os
import sys

from .. import paths
from . import python, ready, worker_env


def main() -> None:
    conf = paths.voice_conf(sys.argv[1])
    if not ready():
        sys.exit("Voice conversion is not installed: run Papa Mixer's install.sh again")
    exe = str(python())
    os.execve(exe, [exe, "-m", "papa_mixer.voice.worker", str(conf)], worker_env())


if __name__ == "__main__":
    main()
