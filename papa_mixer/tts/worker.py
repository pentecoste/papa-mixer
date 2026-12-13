"""The text-to-speech worker, in the TTS runtime. The engine starts it and
writes what to say as JSON lines on stdin:

    {"say": "Ciao!", "plugin": "voice", "target": "papa.voice", "voice": "it_IT-paola-medium", "speed": 1.0,
     "via": ""}
    {"stop": "voice"}      stop saying anything for that plugin (and drop what waits)

It says them one after the other, each into the plugin it is for (with
pw-cat, as a stream called papa-mixer.tts: the engine leaves it alone). With
"via", the socket of the plugin's voice conversion worker, the sentences go
there instead, whole, to be converted whole and mixed into what it plays
(see voice.worker); if it cannot take them, into the plugin as usual. It
tells how it goes as JSON lines on stdout:

    {"plugin": "voice", "state": "downloading" | "speaking" | "idle" | "error", "message": "…"}

It exits when stdin closes.
"""

import json
import queue
import socket
import struct
import subprocess
import sys
import threading

from piper import PiperVoice, SynthesisConfig

from .. import tts

PROPS = ('{ node.name = "papa-mixer.tts" node.description = "Papa Mixer · text to speech" '
         'media.name = "Text to speech" node.dont-reconnect = true node.dont-fallback = true }')
TAIL = 0.25  # seconds of silence after the last word, so that nothing down the chain cuts it
VOLUME = 0.5  # Piper brings each sentence's peak to this: -6 dBFS, a loud voice into a mic, not more

requests: queue.Queue = queue.Queue()
lock = threading.Lock()
generation: dict[str, int] = {}  # plugin -> how many times it was told to stop
waiting: dict[str, int] = {}     # plugin -> requests not done yet
playing: dict = {}               # plugin -> what it is being said into (Player or Converted)
loaded: dict[str, PiperVoice] = {}


class Player:
    """Into the plugin, with pw-cat: through all its effects, like a voice from a microphone."""

    def __init__(self, target: str, rate: int):
        self.rate = rate
        self.proc = subprocess.Popen(
            ["pw-cat", "--playback", "--raw", "--format", "s16", "--rate", str(rate), "--channels", "1",
             "--target", target, "-P", PROPS, "-"],
            stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def sentence(self, audio: bytes) -> None:
        self.proc.stdin.write(audio)
        self.proc.stdin.flush()

    def finish(self) -> None:
        self.proc.stdin.write(bytes(2 * int(self.rate * TAIL)))
        self.proc.stdin.close()
        self.proc.wait()

    def kill(self) -> None:
        self.proc.kill()

    def close(self) -> None:
        try:
            self.proc.stdin.close()
        except (BrokenPipeError, ValueError):
            pass
        self.proc.wait()


class Converted:
    """To the plugin's voice conversion worker, a whole sentence at a time (see voice.worker)."""

    def __init__(self, path: str, rate: int):
        self.rate = rate
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            self.sock.settimeout(2)
            self.sock.connect(path)
            self.reply = self.sock.makefile("rb")
            if self.reply.readline() != b"ok\n":
                raise ConnectionError("the voice is not loaded yet")
            self.sock.settimeout(None)
        except OSError:
            self.sock.close()
            raise

    def sentence(self, audio: bytes) -> None:
        self.sock.sendall(struct.pack("<II", self.rate, len(audio) // 2) + audio)

    def finish(self) -> None:
        self.sock.sendall(struct.pack("<II", self.rate, 0))
        if self.reply.readline() != b"done\n":
            raise BrokenPipeError  # stopped, or the worker went away

    def kill(self) -> None:
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def close(self) -> None:
        self.sock.close()


def tell(plugin: str, state: str, message: str = "") -> None:
    print(json.dumps({"plugin": plugin, "state": state, "message": message}), flush=True)


def read() -> None:
    for line in sys.stdin:
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        with lock:
            if "stop" in msg:
                plugin = msg["stop"]
                generation[plugin] = generation.get(plugin, 0) + 1
                if plugin in playing:
                    playing[plugin].kill()
            elif msg.get("say", "").strip():
                plugin = msg["plugin"]
                msg["generation"] = generation.get(plugin, 0)
                waiting[plugin] = waiting.get(plugin, 0) + 1
                requests.put(msg)
                continue
            else:
                continue
        tell(plugin, "idle")
    requests.put(None)


def voice(name: str, plugin: str) -> PiperVoice:
    if name not in loaded:
        if not tts.downloaded(name):
            tell(plugin, "downloading", f"Downloading the voice {tts.label(name)}…")
            tts.download(name)
        loaded[name] = PiperVoice.load(tts.files(name)[0])
    return loaded[name]


def output(msg: dict, rate: int):
    """Where to say it: to the voice conversion worker if there is one that can take it, else into the plugin."""
    if msg.get("via"):
        try:
            return Converted(msg["via"], rate)
        except (OSError, ConnectionError):
            pass  # not running, or still loading the voice: through the plugin, converted as it streams
    return Player(msg["target"], rate)


def say(msg: dict) -> None:
    plugin = msg["plugin"]
    speaker = voice(msg.get("voice") or tts.DEFAULT, plugin)
    rate = speaker.config.sample_rate
    with lock:
        if generation.get(plugin, 0) != msg["generation"]:
            return  # stopped while it waited
        out = playing[plugin] = output(msg, rate)
    tell(plugin, "speaking")
    config = SynthesisConfig(length_scale=1 / max(0.3, min(3.0, float(msg.get("speed", 1.0)))), volume=VOLUME)
    try:
        for chunk in speaker.synthesize(msg["say"], config):  # a sentence at a time
            if generation.get(plugin, 0) != msg["generation"]:
                break
            out.sentence(chunk.audio_int16_bytes)
        else:
            out.finish()
    except (OSError, ValueError):
        pass  # stopped: killed while it spoke
    out.close()
    with lock:
        playing.pop(plugin, None)


def main() -> None:
    threading.Thread(target=read, daemon=True).start()
    while (msg := requests.get()) is not None:
        plugin = msg["plugin"]
        try:
            say(msg)
        except Exception as error:  # a voice that will not download or load: tell, go on
            tell(plugin, "error", str(error) or type(error).__name__)
        with lock:
            waiting[plugin] -= 1
            done = waiting[plugin] == 0
        if done:
            tell(plugin, "idle")


if __name__ == "__main__":
    main()
