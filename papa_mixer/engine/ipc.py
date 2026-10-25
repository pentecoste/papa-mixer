"""The engine's local socket: newline-delimited JSON.

    request   {"id": 1, "cmd": "update", "plugin": "voice", "bypass": true}
    response  {"id": 1, "ok": true, "result": …}  or  {"id": 1, "ok": false, "error": "…"}
    event     {"event": "state", "state": {…}}  /  {"event": "notice", "text": "…", "undo": {…}}
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import socket
from pathlib import Path

from .. import paths

log = logging.getLogger(__name__)


class CommandError(Exception):
    """A request that cannot be done; the message is shown to the user."""


class Server:
    def __init__(self, handler, path: Path = paths.SOCKET):
        self.handler = handler  # async (cmd, args) -> result
        self.path = path
        self.clients: set[asyncio.StreamWriter] = set()
        self.on_connect = None  # called with the writer of each new client

    async def start(self) -> None:
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass
        self.server = await asyncio.start_unix_server(self._client, path=str(self.path), limit=1 << 22)
        os.chmod(self.path, 0o600)

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.clients.add(writer)
        if self.on_connect:
            self.on_connect(writer)
        try:
            while line := await reader.readline():
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    continue
                reply = {"id": msg.get("id")}
                try:
                    reply["result"] = await self.handler(msg.get("cmd", ""), msg)
                    reply["ok"] = True
                except CommandError as e:
                    reply.update(ok=False, error=str(e))
                except Exception as e:  # keep serving the other requests
                    log.exception("command %s failed", msg.get("cmd"))
                    reply.update(ok=False, error=f"Internal error: {e}")
                self.send(writer, reply)
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            self.clients.discard(writer)
            writer.close()

    def send(self, writer: asyncio.StreamWriter, msg: dict) -> None:
        try:
            writer.write((json.dumps(msg) + "\n").encode())
        except (ConnectionError, RuntimeError):
            self.clients.discard(writer)

    def broadcast(self, msg: dict) -> None:
        for writer in list(self.clients):
            self.send(writer, msg)


def request(cmd: str, timeout: float = 10.0, **args) -> object:
    """Send one command and wait for its answer (for the command-line tool)."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        s.connect(str(paths.SOCKET))
        s.sendall((json.dumps({"id": 1, "cmd": cmd, **args}) + "\n").encode())
        buf = b""
        while True:
            chunk = s.recv(1 << 16)
            if not chunk:
                raise ConnectionError("the engine closed the connection")
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                msg = json.loads(line)
                if msg.get("id") == 1:
                    if not msg.get("ok"):
                        raise CommandError(msg.get("error", "failed"))
                    return msg.get("result")
