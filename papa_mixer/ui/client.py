"""The app's connection to the engine. A background thread reads the socket;
everything it receives is handed to the GTK main loop."""

from __future__ import annotations

import json
import socket
import threading
import time

from gi.repository import GLib

from .. import paths


class EngineClient:
    def __init__(self, on_state, on_notice, on_connection):
        self.on_state = on_state
        self.on_notice = on_notice
        self.on_connection = on_connection
        self.sock: socket.socket | None = None
        self.lock = threading.Lock()
        self.next_id = 1
        self.callbacks: dict[int, object] = {}
        threading.Thread(target=self._run, daemon=True).start()

    @property
    def connected(self) -> bool:
        return self.sock is not None

    def _run(self) -> None:
        while True:
            try:
                sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                sock.connect(str(paths.SOCKET))
            except OSError:
                time.sleep(1.5)
                continue
            self.sock = sock
            GLib.idle_add(self.on_connection, True)
            buf = b""
            try:
                while chunk := sock.recv(1 << 16):
                    buf += chunk
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        GLib.idle_add(self._dispatch, json.loads(line))
            except OSError:
                pass
            self.sock = None
            GLib.idle_add(self.on_connection, False)
            for cb in self.callbacks.values():
                if cb:
                    GLib.idle_add(cb, False, "The engine stopped.")
            self.callbacks.clear()
            time.sleep(1.0)

    def _dispatch(self, msg: dict) -> bool:
        event = msg.get("event")
        if event == "state":
            self.on_state(msg["state"])
        elif event == "notice":
            self.on_notice(msg.get("text", ""), msg.get("undo"))
        elif "id" in msg:
            cb = self.callbacks.pop(msg["id"], None)
            if cb:
                cb(bool(msg.get("ok")), msg.get("result") if msg.get("ok") else msg.get("error", ""))
        return False

    def request(self, cmd: str, callback=None, **args) -> None:
        """callback(ok, result_or_error) runs in the main loop."""
        sock = self.sock
        if sock is None:
            if callback:
                GLib.idle_add(callback, False, "The engine is not running.")
            return
        with self.lock:
            rid = self.next_id
            self.next_id += 1
            self.callbacks[rid] = callback
            try:
                sock.sendall((json.dumps({"id": rid, "cmd": cmd, **args}) + "\n").encode())
            except OSError:
                self.callbacks.pop(rid, None)
                if callback:
                    GLib.idle_add(callback, False, "The engine is not running.")
