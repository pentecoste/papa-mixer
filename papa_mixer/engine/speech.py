"""The engine's side of text to speech: the worker (tts.worker), started
when something is first said and stopped after a while of silence (it holds
the voices in memory), and what it says it is doing."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
from typing import Callable

from .. import tts

log = logging.getLogger("papa-mixer")

IDLE = 600.0  # seconds without anything said before the worker is stopped
PACKAGE_ROOT = Path(__file__).resolve().parent.parent.parent


class Speech:
    def __init__(self, on_state: Callable[[str, str, str], None]):
        self.on_state = on_state  # (plugin id, downloading | speaking | idle | error, message)
        self.proc: asyncio.subprocess.Process | None = None
        self.idle_timer: asyncio.TimerHandle | None = None
        self.busy: set[str] = set()

    async def say(self, plugin_id: str, target: str, text: str, voice: str, speed: float, via: str = "") -> None:
        """via: the voice conversion worker's socket, to send the sentences there whole (see tts.worker)."""
        await self._send({"say": text, "plugin": plugin_id, "target": target, "voice": voice, "speed": speed,
                          "via": via})

    async def stop(self, plugin_id: str) -> None:
        if self._running():
            await self._send({"stop": plugin_id})

    async def close(self) -> None:
        proc = self.proc
        if not proc or proc.returncode is not None:
            return
        proc.stdin.close()
        try:
            await asyncio.wait_for(proc.wait(), 3)
        except asyncio.TimeoutError:
            proc.kill()

    def _running(self) -> bool:
        return self.proc is not None and self.proc.returncode is None

    async def _send(self, msg: dict) -> None:
        if not self._running():
            env = {**os.environ, "PYTHONPATH": str(PACKAGE_ROOT), "PYTHONUNBUFFERED": "1"}
            self.proc = await asyncio.create_subprocess_exec(
                str(tts.python()), "-m", "papa_mixer.tts.worker", cwd=str(PACKAGE_ROOT), env=env,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
            asyncio.create_task(self._read(self.proc))
        self.proc.stdin.write((json.dumps(msg) + "\n").encode())
        await self.proc.stdin.drain()
        if self.idle_timer:
            self.idle_timer.cancel()
        self.idle_timer = asyncio.get_running_loop().call_later(IDLE, self._idle)

    def _idle(self) -> None:
        if self.busy:  # still talking: look again later
            self.idle_timer = asyncio.get_running_loop().call_later(IDLE, self._idle)
        elif self._running():
            asyncio.create_task(self.close())

    async def _read(self, proc: asyncio.subprocess.Process) -> None:
        async for line in proc.stdout:
            try:
                event = json.loads(line)
                plugin, state, message = event["plugin"], event["state"], event.get("message", "")
            except (ValueError, KeyError):
                continue
            (self.busy.discard if state in ("idle", "error") else self.busy.add)(plugin)
            self.on_state(plugin, state, message)
        code = await proc.wait()
        if code != 0:
            log.warning("text to speech stopped (exit code %s)", code)
        for plugin in self.busy:
            self.on_state(plugin, "error" if code else "idle", "Text to speech stopped" if code else "")
        self.busy.clear()
