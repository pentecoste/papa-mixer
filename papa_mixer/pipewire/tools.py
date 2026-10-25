"""Async wrappers around the PipeWire and systemd command-line tools."""

from __future__ import annotations

import asyncio
import json
import logging

from . import spa

log = logging.getLogger(__name__)


async def run(*args: str, quiet: bool = False) -> tuple[bool, str]:
    proc = await asyncio.create_subprocess_exec(
        *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    out, err = await proc.communicate()
    ok = proc.returncode == 0
    if not ok and not quiet:
        log.warning("%s failed: %s", " ".join(args), err.decode(errors="replace").strip())
    return ok, out.decode(errors="replace")


async def link(out_port: int, in_port: int) -> bool:
    ok, _ = await run("pw-link", str(out_port), str(in_port), quiet=True)
    return ok


async def unlink(link_id: int) -> bool:
    ok, _ = await run("pw-link", "--disconnect", str(link_id), quiet=True)
    return ok


async def set_controls(node_id: int, controls: dict[str, float]) -> bool:
    if not controls:
        return True
    items = " ".join(f"{json.dumps(k)} {float(v)!r}" for k, v in controls.items())
    ok, _ = await run("pw-cli", "set-param", str(node_id), "Props", f"{{ params = [ {items} ] }}")
    return ok


async def set_volume(node_id: int, volume: float) -> bool:
    """volume as pavucontrol shows it: 1.0 = 100 %."""
    ok, _ = await run("wpctl", "set-volume", str(node_id), f"{max(0.0, volume):.4f}")
    return ok


async def set_mute(node_id: int, mute: bool) -> bool:
    ok, _ = await run("wpctl", "set-mute", str(node_id), "1" if mute else "0")
    return ok


async def set_target(stream_id: int, node_name: str) -> bool:
    ok, _ = await run("pw-metadata", str(stream_id), "target.object", node_name, "Spa:String")
    return ok


async def create_node(props: dict) -> bool:
    """A node made by the PipeWire server itself: it lives until PipeWire stops or it is destroyed."""
    ok, _ = await run("pw-cli", "create-node", "adapter", spa.dumps({**props, "object.linger": True}))
    return ok


async def destroy(object_id: int) -> bool:
    ok, _ = await run("pw-cli", "destroy", str(object_id), quiet=True)
    return ok


async def systemctl(*args: str) -> tuple[bool, str]:
    return await run("systemctl", "--user", *args, quiet=True)
