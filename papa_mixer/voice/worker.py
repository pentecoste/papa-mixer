"""The voice conversion worker: RVC between two nodes of the audio graph.

Started by papa-mixer-voice@<id> (see launch) with the Python of the voice
runtime (see install). It reads its settings from the plugin's .voice.json,
again whenever the file changes, and says how it is doing in the
.voice.status file the engine reads.

Its two nodes are pw-cat processes: one records the audio coming in (stereo,
from the effects before the voice), the other plays the converted voice
(mono, to the effects after it). pw-cat moves the audio through pipes
outside PipeWire's realtime thread, so a late worker means silence, never a
held-up graph. pw-cat only takes from its pipe what each cycle plays, so
what waits in that pipe is how far ahead of the player the worker is. It
keeps that a little above zero, like the jitter buffer of a voice call: when
the pipe ran dry the lead grows; it shrinks back slowly, by dropping a few
milliseconds of silence, where it cannot be heard.

In bypass it stays linked and plays silence (the engine links the dry audio
around it), so the audio keeps flowing and nothing stale is left queued.
The conversion itself is in rvc.convert.

Text to speech comes another way (Speech): its sentences are there whole
before they are said, so instead of going through the stream block by block
they come on a local socket, are converted whole and are mixed into what
the worker plays. Over the socket (tts.worker is the other end):

    worker: "ok\n" (or "busy\n": no voice loaded yet; then nothing more)
    client: for each sentence, <rate> <samples> (two little-endian uint32) and the samples
            (mono int16); then 0 0: that was all
    worker: "done\n" once all of it was played

Closing the connection drops whatever of it was not played yet (Stop).
"""

from __future__ import annotations

import array
import collections
import ctypes
import fcntl
import json
import os
import select
import signal
import socket
import struct
import subprocess
import sys
import termios
import threading
import time
import traceback
from pathlib import Path

import numpy as np

from .. import paths
from .rvc.convert import Converter, UserError

F_SETPIPE_SZ = 1031
PIPE_SIZE = 1 << 20
LATENCY = "1024"   # samples per graph cycle the nodes ask for (PipeWire's default)
LEAD_START = 0.10  # seconds of output kept ahead of the player to begin with (where it usually settles)
LEAD_MIN = 0.03    # …at least…
LEAD_MAX = 0.30    # …and at most
LEAD_STEP = 0.02   # more lead each time the player ran out
CALM = 100         # blocks without running out before trying a little less lead
QUIET = 10 ** (-50 / 20)  # output this quiet can lose a few milliseconds unheard
IDLE = 0.3         # seconds without input after which the next audio starts afresh
SILENT = 10 ** (-80 / 20)  # input this quiet is not converted (no GPU work for silence)
SLOW_START = 10.0  # seconds: loading took this long because GPU code had to be built (see selftest)


def log(*args) -> None:
    print(*args, flush=True)


class Status:
    def __init__(self, path: str):
        self.path = Path(path)
        self.current = None

    def set(self, state: str, message: str = "") -> None:
        if (state, message) == self.current:
            return
        self.current = (state, message)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"state": state, "message": message}))
        os.replace(tmp, self.path)
        log(f"[{state}] {message}")


def _die_with_parent() -> None:
    ctypes.CDLL(None).prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG


class Bridge:
    """The worker's two nodes: pw-cat recording what comes in, pw-cat playing what goes out."""

    def __init__(self, settings: dict):
        self.settings = settings
        self.buf = bytearray()
        self.cond = threading.Condition()
        self.player: subprocess.Popen | None = None
        self.recorder: subprocess.Popen | None = None
        self.start_player()
        threading.Thread(target=self._record, daemon=True).start()

    def _command(self, side: str, mode: str, channels: int) -> list[str]:
        return ["pw-cat", f"--{mode}", "--raw", "--format", "f32", "--rate", str(self.settings["rate"]),
                "--channels", str(channels), "--latency", LATENCY,
                "-P", json.dumps(self.settings["nodes"][side]), "-"]

    def _record(self) -> None:
        """Keep a recorder running and collect what it hears."""
        while True:
            self.recorder = subprocess.Popen(self._command("in", "record", 2), stdout=subprocess.PIPE,
                                             stdin=subprocess.DEVNULL, preexec_fn=_die_with_parent)
            fd = self.recorder.stdout.fileno()
            try:
                fcntl.fcntl(fd, F_SETPIPE_SZ, PIPE_SIZE)
            except OSError:
                pass
            while chunk := os.read(fd, 65536):
                with self.cond:
                    self.buf.extend(chunk)
                    self.cond.notify()
            self.recorder.wait()
            log(f"recorder ended ({self.recorder.returncode}), starting it again")
            time.sleep(1)

    def start_player(self) -> None:
        """A new player, with nothing queued in it."""
        if self.player:
            # pw-cat handles signals in its main loop, which may be waiting for input:
            # the end of its input lets it go, and a kill if it still does not.
            self.player.stdin.close()
            self.player.terminate()
            try:
                self.player.wait(timeout=1)
            except subprocess.TimeoutExpired:
                self.player.kill()
                self.player.wait()
        self.player = subprocess.Popen(self._command("out", "playback", 1), stdin=subprocess.PIPE,
                                       stdout=subprocess.DEVNULL, preexec_fn=_die_with_parent)
        fd = self.player.stdin.fileno()
        try:
            fcntl.fcntl(fd, F_SETPIPE_SZ, PIPE_SIZE)
        except OSError:
            pass
        os.set_blocking(fd, False)

    def take(self, frames: int, timeout: float) -> np.ndarray | None:
        """`frames` mono samples, or None if they do not come in time. Never more than
        two blocks behind: older audio is dropped."""
        need = frames * 8  # stereo float32
        with self.cond:
            if not self.cond.wait_for(lambda: len(self.buf) >= need, timeout):
                return None
            late = len(self.buf) - 2 * need
            if late > 0:
                del self.buf[: late - late % 8]
            data = bytes(self.buf[:need])
            del self.buf[:need]
        return np.frombuffer(data, np.float32).reshape(-1, 2).mean(axis=1)

    def drop_input(self) -> None:
        with self.cond:
            self.buf.clear()

    def queued(self) -> int:
        """Samples written to the player that it has not taken yet."""
        size = array.array("i", [0])
        fcntl.ioctl(self.player.stdin.fileno(), termios.FIONREAD, size, True)
        return size[0] // 4

    def put(self, samples: np.ndarray) -> None:
        try:
            os.write(self.player.stdin.fileno(), samples.astype(np.float32).tobytes())
        except BlockingIOError:
            pass  # the player is not playing (not linked): nothing waits for this
        except BrokenPipeError:
            log("player ended, starting it again")
            self.start_player()


class Speech:
    """Text to speech, converted a whole sentence at a time and mixed into the output (see the top)."""

    def __init__(self, path: str, gpu: threading.Lock):
        self.path = Path(path)
        self.gpu = gpu  # the stream's blocks and the sentences take turns on the GPU
        self.converter: Converter | None = None  # kept up to date by main
        self.rate = 48000
        self.lock = threading.Lock()
        self.pending: collections.deque[np.ndarray] = collections.deque()
        self.speaker = 0  # the connection whose sentences are pending: a new one replaces it
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        self.path.unlink(missing_ok=True)
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(str(self.path))
        os.chmod(self.path, 0o600)
        server.listen()
        while True:
            conn, _ = server.accept()
            threading.Thread(target=self._client, args=(conn,), daemon=True).start()

    def _client(self, conn: socket.socket) -> None:
        with self.lock:
            self.speaker += 1
            me = self.speaker
            self.pending.clear()
        try:
            converter = self.converter
            if converter is None:
                conn.sendall(b"busy\n")
                return
            conn.sendall(b"ok\n")
            stream = conn.makefile("rb")
            while len(header := stream.read(8)) == 8:
                rate, count = struct.unpack("<II", header)
                if count == 0:
                    while True:  # until all of it is said, someone else speaks, or Stop (the client went away)
                        with self.lock:
                            if self.speaker != me or not self.pending:
                                break
                        if select.select([conn], [], [], 0.02)[0] and not conn.recv(1, socket.MSG_PEEK):
                            return
                    if self.speaker == me:
                        conn.sendall(b"done\n")
                    return
                data = stream.read(2 * count)
                if len(data) < 2 * count:
                    return
                samples = np.frombuffer(data, np.int16).astype(np.float32) / 32768
                started = time.perf_counter()
                with self.gpu:
                    converter = self.converter or converter
                    y = converter.convert_whole(samples, rate)
                log(f"text to speech: {count / rate:.1f} s converted in {time.perf_counter() - started:.2f} s")
                with self.lock:
                    if self.speaker != me:
                        return
                    self.pending.append(y)
        except OSError:
            pass  # the client went away (Stop)
        except Exception as error:
            log(f"text to speech: {describe(error)}")
            traceback.print_exc()
        finally:
            with self.lock:
                if self.speaker == me:
                    self.pending.clear()
            conn.close()

    def waiting(self) -> bool:
        with self.lock:
            return bool(self.pending)

    def mix(self, y: np.ndarray) -> np.ndarray:
        """y with the next len(y) samples of what is to be said added in."""
        with self.lock:
            if not self.pending:
                return y
            y, at = y.copy(), 0
            while at < len(y) and self.pending:
                head = self.pending[0]
                n = min(len(head), len(y) - at)
                y[at:at + n] += head[:n]
                at += n
                if n == len(head):
                    self.pending.popleft()
                else:
                    self.pending[0] = head[n:]
            return y


def warm_up_in_background() -> bool:
    """After a slow start (the cached GPU code was gone: a driver update), build the rest of it now,
    quietly, so that the next start is quick again."""
    log("slow start: preparing the GPU code for next time, in the background")
    subprocess.Popen([sys.executable, "-m", "papa_mixer.voice.install", "--warm-up"], start_new_session=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     preexec_fn=lambda: os.nice(19))
    return True


def describe(error: BaseException) -> str:
    if isinstance(error, UserError):
        return str(error)
    text = str(error)
    if "out of memory" in text.lower():
        return "Not enough GPU memory for voice conversion: another program is using it. Retrying…"
    return f"Voice conversion stopped: {text.splitlines()[0] if text else type(error).__name__}"


def read_settings(path: Path) -> tuple[dict, int]:
    return json.loads(path.read_text()), path.stat().st_mtime_ns


def main() -> None:
    conf_path = Path(sys.argv[1])
    settings, stamp = read_settings(conf_path)
    status = Status(settings["status"])
    status.set("loading", "Loading the voice model…")
    pipes = Bridge(settings)
    gpu = threading.Lock()
    speech = Speech(settings["speech"], gpu) if settings.get("speech") else None
    converter: Converter | None = None
    failed_at, idle_since, count, slow = 0.0, time.monotonic(), 0, 0
    fresh_player, warming = True, False
    lead, calm = LEAD_START, 0

    while True:
        try:
            if conf_path.stat().st_mtime_ns != stamp:
                settings, stamp = read_settings(conf_path)
                if converter and any(settings[k] != converter.settings[k] for k in ("model", "index")):
                    status.set("loading", f"Loading {Path(settings['model']).stem}…")
                    converter = Converter(settings, paths.VOICE_ASSETS, converter)
                elif converter and converter.configure(settings):
                    idle_since = time.monotonic()  # new block sizes: start afresh
                failed_at = 0.0
            if converter is None:
                if failed_at and time.monotonic() - failed_at < 15:
                    pipes.drop_input()
                    time.sleep(0.5)
                    continue
                status.set("loading", "Loading the voice model…")
                started = time.monotonic()
                converter = Converter(settings, paths.VOICE_ASSETS)
                took = time.monotonic() - started
                log(f"model {Path(settings['model']).name}, index {settings['index'] or 'none'}, "
                    f"{converter.device}, block {converter.block} samples, loaded in {took:.1f} s")
                if took > SLOW_START and not warming:
                    warming = warm_up_in_background()
                status.set("running")

            if speech:
                speech.converter = converter
            x = pipes.take(converter.block, timeout=IDLE)
            if x is None:
                if not (speech and speech.waiting()):
                    idle_since = idle_since or time.monotonic()
                    continue
                x = np.zeros(converter.block, np.float32)  # nothing comes in, but there is something to say
            rate = settings["rate"]
            if idle_since:
                # Starting, or back after a pause (nothing was playing) or new block sizes:
                # a player with nothing stale queued, and a fresh lead. (What came before
                # stays as context: RVC starts better with it.)
                if not fresh_player:
                    pipes.start_player()
                fresh_player = False
                pipes.put(np.zeros(int(lead * rate), np.float32))
                idle_since = 0.0
            started = time.perf_counter()
            if settings.get("bypass"):
                y = np.zeros(len(x), np.float32)  # the dry audio goes around: nothing from here
            elif np.abs(x).max() < SILENT:
                y = converter.skip(x)
            else:
                with gpu:
                    y = converter.process(x)
            took = time.perf_counter() - started
            if speech:
                y = speech.mix(y)
            queued = pipes.queued()
            if queued == 0:
                lead, calm = min(LEAD_MAX, lead + LEAD_STEP), 0
                log(f"the player ran dry: keeping {lead * 1000:.0f} ms ahead now")
                y = np.concatenate([np.zeros(int(lead * rate), np.float32), y])
            else:
                calm += 1
                if calm >= CALM:
                    lead, calm = max(LEAD_MIN, lead - LEAD_STEP / 4), 0
                extra = queued - int(lead * rate)
                if extra > 0 and (np.abs(y).max() < QUIET or extra > 2 * len(y)):
                    y = y[min(extra, len(y)):]  # too far ahead: lose some silence (or some voice, if way too far)
            pipes.put(y)
            count += 1
            slow = slow + 1 if took > settings["block_time"] else 0
            if slow == 20:
                log(f"too slow: {took * 1000:.0f} ms for {settings['block_time'] * 1000:.0f} ms blocks")
            if count % 500 == 0:
                log(f"{count} blocks, last took {took * 1000:.0f} ms")
            status.set("running")
        except Exception as error:  # keep the worker alive: tell, wait, retry
            traceback.print_exc()
            status.set("error", describe(error))
            converter, failed_at = None, time.monotonic()
            try:
                import torch
                torch.cuda.empty_cache()
            except Exception:
                pass


if __name__ == "__main__":
    main()
