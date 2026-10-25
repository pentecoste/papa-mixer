"""The engine: keeps every plugin running and wired as the configuration says.

It watches the live PipeWire graph and, whenever something changes:

- makes each plugin's two sockets, which stay put for as long as the plugin
  exists (a rename is the only thing that re-creates them, and the engine
  puts back everything that was connected to them);
- starts or rebuilds each plugin's effects (one systemd unit each, so a
  rebuild only touches that plugin, and never its connections) and links
  them between the sockets;
- links each plugin, port by port, to what it takes from and sends to, as
  soon as both ends exist (and keeps waiting while one is missing). It only
  ever adds links: whatever else is connected stays as it is (unless the
  user asks, once, to disconnect something from everything else:
  cmd_isolate);
- adopts connections made elsewhere (qpwgraph, pavucontrol) so they survive
  a reboot, and forgets the ones removed elsewhere;
- breaks any feedback loop that goes through a plugin;
- remembers volumes changed from other apps.
"""

from __future__ import annotations

import asyncio
import json
import logging
import signal
import time

from .. import effects, paths
from ..config import Config, Endpoint, Fx, Plugin, write_atomic
from ..pipewire import tools
from ..pipewire.graph import Graph, Link, Node, View, metadata_monitor, monitor
from . import confgen
from .ipc import CommandError, Server
from .routing import Topology, config_edges, live_edges, map_ports, node_key

log = logging.getLogger("papa-mixer")

SETTLE = 0.5          # seconds before judging a link made by someone else
START_TIMEOUT = 6.0   # seconds for a plugin to show up after (re)starting
VOICE_TIMEOUT = 30.0  # seconds for the voice worker to say anything
RESTART_GAP = 1.5     # seconds between two rebuilds of the same plugin's effects


def now() -> float:
    return time.monotonic()


def endpoint_nodes(view: View, ep: Endpoint) -> list[Node]:
    """The nodes the engine links for an endpoint."""
    if ep.kind == "app":
        return view.app_streams(ep.name, recording=False)
    if ep.kind == "rec":
        return view.app_streams(ep.name, recording=True)
    return [n for n in view.by_name(ep.name) if not n.effects]


class Engine:
    def __init__(self, config: Config | None = None):
        self.config = config or Config.load()
        self.graph = Graph()
        self.view: View | None = None
        self.ready = False
        self.server = Server(self.handle)
        self.server.on_connect = lambda w: self.server.send(w, {"event": "state", "state": self.state()})

        self.dirty = asyncio.Event()
        self.status: dict[str, str] = {}            # plugin id -> starting | running | failed
        self.status_text: dict[str, str] = {}       # plugin id -> why it is not running, in words
        self.started_at: dict[str, float] = {}
        self.node_ids: dict[str, tuple] = {}         # plugin id -> ids of its 4 nodes last seen
        self.last_start: dict[str, float] = {}       # plugin id -> when its effects were last (re)started
        self.restart_due: set[str] = set()           # plugins whose effects wait for a rebuild
        self.creating: dict[str, float] = {}         # socket name -> when we asked for it
        # plugin id -> (connections to put back on its new sockets, until when)
        self.restore: dict[str, tuple[list[tuple], float]] = {}
        # PipeWire reuses ids, so links are told apart by id and ports together.
        # link id -> (port pair, first seen, lingers): the links standing for a connection
        self.owned: dict[int, tuple[tuple[int, int], float, bool]] = {}
        self.pending: dict[tuple[int, int], float] = {}  # port pairs being linked
        self.failures: dict[tuple[int, int], int] = {}
        self.vanished: dict[tuple[int, int], float] = {}  # our links that disappeared
        self.foreign: dict[tuple[int, int, int], float] = {}  # links by others -> first seen
        self.judged: set[tuple[int, int, int]] = set()      # foreign links already decided
        self.volume_hold: dict[int, float] = {}      # node id -> ignore volume echoes until
        self.timers: dict[str, asyncio.TimerHandle] = {}

    # ----------------------------------------------------------------- running

    async def run(self) -> None:
        await self.server.start()
        loop = asyncio.get_running_loop()
        stop = asyncio.Event()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
        for plugin in self.config.plugins:
            await self.apply_plugin(plugin)
        tasks = [asyncio.create_task(c) for c in (self.watch_graph(), self.watch_metadata(),
                                                  self.reconcile_loop(), self.tick())]
        await stop.wait()
        for t in tasks:
            t.cancel()
        self.config.save()
        log.info("stopped; plugins keep running")

    async def watch_graph(self) -> None:
        while True:
            self.graph.objects.clear()
            async for batch in monitor():
                self.graph.apply(batch)
                self.ready = True
                self.dirty.set()
            log.warning("lost the PipeWire graph, reconnecting")
            self.ready = False
            await asyncio.sleep(1)

    async def watch_metadata(self) -> None:
        while True:
            self.graph.meta.clear()
            async for event in metadata_monitor():
                self.graph.apply_meta(event)
                self.dirty.set()
            await asyncio.sleep(1)

    async def tick(self) -> None:
        while True:
            await asyncio.sleep(1)
            self.dirty.set()

    async def reconcile_loop(self) -> None:
        while True:
            await self.dirty.wait()
            await asyncio.sleep(0.05)  # let a burst of changes settle
            self.dirty.clear()
            if not self.ready:
                continue
            try:
                await self.reconcile()
            except Exception:
                log.exception("reconcile failed")

    def later(self, name: str, delay: float, fn) -> None:
        """Run fn once, delay seconds after the last request with this name."""
        if name in self.timers:
            self.timers[name].cancel()

        def fire():
            self.timers.pop(name, None)
            result = fn()
            if asyncio.iscoroutine(result):
                asyncio.ensure_future(result)

        self.timers[name] = asyncio.get_running_loop().call_later(delay, fire)

    def save(self) -> None:
        self.later("save", 0.5, self.config.save)
        self.changed()

    def changed(self) -> None:
        self.later("state", 0.08, lambda: self.server.broadcast({"event": "state", "state": self.state()}))

    def notice(self, text: str, undo: dict | None = None) -> None:
        log.info("%s", text)
        self.server.broadcast({"event": "notice", "text": text, "undo": undo})

    # ----------------------------------------------------------------- plugins

    async def apply_plugin(self, plugin: Plugin, force: bool = False) -> None:
        """Write the config of the plugin's effects and rebuild them if their structure changed."""
        gen = confgen.build(plugin)
        path = paths.plugin_conf(plugin.id)
        previous = confgen.structure_of(path)
        await self.apply_voice(plugin, gen)
        write_atomic(path, gen.text)
        _, state = await tools.systemctl("is-active", paths.PLUGIN_UNIT.format(plugin.id))
        if previous != gen.structure or state.strip() != "active" or force:
            self.restart_due.add(plugin.id)
        if plugin.id not in self.restart_due:
            await self.send_controls(plugin.id, gen.controls)
            return
        wait = self.last_start.get(plugin.id, -RESTART_GAP) + RESTART_GAP - now()
        if wait > 0:
            # Several changes in a row: rebuild once, a moment later, with the latest.
            self.later(f"restart:{plugin.id}", wait, lambda: self.restart_effects(plugin.id))
        else:
            await self.restart_effects(plugin.id)

    async def restart_effects(self, plugin_id: str) -> None:
        if not self.config.plugin(plugin_id) or plugin_id not in self.restart_due:
            return
        self.restart_due.discard(plugin_id)
        self.last_start[plugin_id] = self.started_at[plugin_id] = now()
        self.status[plugin_id] = "starting"
        self.changed()
        unit = paths.PLUGIN_UNIT.format(plugin_id)
        # systemd's start limit is there to stop crash loops, not rebuilds asked by the user.
        await tools.systemctl("reset-failed", unit)
        await tools.systemctl("restart", unit)

    async def apply_voice(self, plugin: Plugin, gen: confgen.Generated) -> None:
        """Start, update or stop the plugin's voice conversion worker."""
        unit = paths.VOICE_UNIT.format(plugin.id)
        if not gen.voice:
            _, state = await tools.systemctl("is-active", unit)
            if state.strip() not in ("inactive", "unknown", ""):
                await tools.systemctl("stop", unit)
            for path in (paths.voice_conf(plugin.id), paths.voice_status(plugin.id)):
                path.unlink(missing_ok=True)
            return
        paths.RUN_DIR.mkdir(parents=True, exist_ok=True)
        # The worker reads this file again whenever it changes: no restart needed.
        write_atomic(paths.voice_conf(plugin.id), json.dumps(gen.voice, indent=2))
        _, state = await tools.systemctl("is-active", unit)
        if state.strip() != "active":
            paths.voice_status(plugin.id).unlink(missing_ok=True)
            self.started_at[f"voice:{plugin.id}"] = now()
            await tools.systemctl("reset-failed", unit)
            await tools.systemctl("start", unit)

    async def stop_plugin(self, plugin_id: str) -> None:
        self.restart_due.discard(plugin_id)
        await tools.systemctl("stop", paths.PLUGIN_UNIT.format(plugin_id))
        await tools.systemctl("stop", paths.VOICE_UNIT.format(plugin_id))
        for path in (paths.plugin_conf(plugin_id), paths.voice_conf(plugin_id), paths.voice_status(plugin_id)):
            path.unlink(missing_ok=True)
        for node in self.lasting_nodes(plugin_id):
            await tools.destroy(node.id)
        self.status.pop(plugin_id, None)
        self.node_ids.pop(plugin_id, None)

    async def send_controls(self, plugin_id: str, controls: dict[str, dict[str, float]]) -> None:
        """Control values to each graph of the plugin's effects, on the node it captures with."""
        for side, values in controls.items():
            node = self.view.part_node(plugin_id, "effects", side) if self.view else None
            if node:
                await tools.set_controls(node.id, values)

    async def push_controls(self, plugin: Plugin) -> None:
        gen = confgen.build(plugin)
        await self.send_controls(plugin.id, gen.controls)
        if gen.voice:
            await self.apply_voice(plugin, gen)
        # Keep the file in step so that a restart starts from the same values.
        self.later(f"write:{plugin.id}", 1.0, lambda: write_atomic(paths.plugin_conf(plugin.id),
                                                                  confgen.build(plugin).text))

    # --------------------------------------------------------------- reconcile

    async def reconcile(self) -> None:
        view = self.view = View.of(self.graph)
        t = now()
        await self.make_sockets(view, t)
        await self.track_plugins(view, t)
        self.track_volumes(view, t)
        existing = {(l.out_port, l.in_port): l for l in view.links}
        self.track_removals(view, self.desired(view), existing, t)
        desired = self.desired(view)  # again: removals may have changed the configuration
        await self.make_links(desired, existing, t)
        await self.restore_links(view, existing, t)
        await self.drop_unwanted(desired, existing)
        await self.adopt(view, desired, t)
        await self.break_cycles(view, desired)

    async def make_sockets(self, view: View, t: float) -> None:
        """Make the sockets and the apps nodes of each plugin, if missing."""
        for p in self.config.plugins:
            for side in ("in", "out"):
                for props in (confgen.socket_props(p, side), confgen.apps_props(p, side)):
                    name = props["node.name"]
                    nodes = view.by_name(name)
                    if any(n.props.get("papa.part") == props["papa.part"] for n in nodes):
                        self.creating.pop(name, None)
                    elif not nodes and t - self.creating.get(name, -10.0) > 3:
                        # (A node of the same name that is not ours is an older version's, on its way out.)
                        self.creating[name] = t
                        await tools.create_node(props)
        # Sockets of plugins it does not know are left alone: only deleting a
        # plugin (or uninstalling) removes sockets.

    def lasting_nodes(self, plugin_id: str) -> list[Node]:
        """The nodes the engine made for a plugin: sockets and apps nodes."""
        if not self.view:
            return []
        return [n for n in (*self.view.plugin_nodes(plugin_id), *self.view.apps_nodes(plugin_id)) if n]

    async def track_plugins(self, view: View, t: float) -> None:
        for p in self.config.plugins:
            graphs = ("in", "out", "pre", "post") if confgen.has_voice(p) else ("in", "out")
            fx = {side: view.part_node(p.id, "effects", side) for side in graphs}
            nodes = (*view.plugin_nodes(p.id), *fx.values())
            if len(graphs) == 4:
                nodes += (view.part_node(p.id, "voice", "in"), view.part_node(p.id, "voice", "out"))
            ids = tuple(n.id if n else None for n in nodes)
            old = self.node_ids.get(p.id, ())
            old = old + (None,) * (len(ids) - len(old))
            if ids != old:
                self.node_ids[p.id] = ids
                self.changed()
                socket_in, socket_out = nodes[:2]
                for node, was, attr in ((socket_in, old[0], "volume_in"), (socket_out, old[1], "volume_out")):
                    if node and node.id != was:
                        self.volume_hold[node.id] = t + 2
                        await tools.set_volume(node.id, getattr(p, attr) / 100)
                if socket_out and socket_out.id != old[1]:
                    await tools.set_mute(socket_out.id, p.mute)
                if any(n and n.id != was for n, was in zip(nodes[2:], old[2:])):
                    await self.send_controls(p.id, confgen.build(p).controls)
            status, text = self.judge(p, all(nodes), t)
            if (status, text) != (self.status.get(p.id), self.status_text.get(p.id, "")):
                self.status[p.id], self.status_text[p.id] = status, text
                self.changed()

    def judge(self, plugin: Plugin, present: bool, t: float) -> tuple[str, str]:
        """starting | running | failed, and in words why it is not running."""
        status = self.status.get(plugin.id)
        if not present:
            if status in (None, "running"):
                self.started_at[plugin.id] = t
                return "starting", ""
            if status == "starting" and t - self.started_at.get(plugin.id, t) > START_TIMEOUT:
                return "failed", ""
            return status, self.status_text.get(plugin.id, "")
        if not confgen.has_voice(plugin):
            return "running", ""
        try:
            worker = json.loads(paths.voice_status(plugin.id).read_text())
        except (OSError, ValueError):
            if t - self.started_at.get(f"voice:{plugin.id}", t) > VOICE_TIMEOUT:
                return "failed", ("Voice conversion did not start. Details: "
                                  f"journalctl --user -u {paths.VOICE_UNIT.format(plugin.id)}")
            return "starting", "Starting voice conversion…"
        state, message = worker.get("state"), worker.get("message", "")
        if state == "running":
            return "running", ""
        return ("failed" if state == "error" else "starting"), message

    def track_volumes(self, view: View, t: float) -> None:
        for p in self.config.plugins:
            i, o = view.plugin_nodes(p.id)
            for node, attr in ((i, "volume_in"), (o, "volume_out")):
                if not node or self.volume_hold.get(node.id, 0) > t:
                    continue
                volume = node.volume()
                if volume is not None and abs(round(volume * 100) - getattr(p, attr)) >= 1:
                    setattr(p, attr, round(volume * 100))
                    self.save()
            if o and self.volume_hold.get(o.id, 0) <= t and o.muted() not in (None, p.mute):
                p.mute = o.muted()
                self.save()

    def desired(self, view: View) -> dict[tuple[int, int], tuple[str, str, str]]:
        """Port pairs that should be linked -> (plugin id, "in" | "out" | "internal", endpoint key)."""
        pairs: dict[tuple[int, int], tuple[str, str, str]] = {}

        def link(outs, ins, value):
            for o, i in map_ports(outs, ins):
                pairs[(o.id, i.id)] = value

        for p in self.config.plugins:
            pin, pout = view.plugin_nodes(p.id)
            fx_in, fx_out = view.fx_nodes(p.id)
            apps_in, apps_out = view.apps_nodes(p.id)
            internal = (p.id, "internal", "")
            steps = [(pin, fx_in), (fx_out, pout), (apps_in, pin), (pout, apps_out)]
            if confgen.has_voice(p):
                pre, post = view.part_node(p.id, "effects", "pre"), view.part_node(p.id, "effects", "post")
                steps += [(pre, view.part_node(p.id, "voice", "in")), (view.part_node(p.id, "voice", "out"), post)]
                if p.bypass:
                    steps.append((pre, post))  # the dry audio, around the voice conversion (silent then)
            for a, b in steps:
                if a and b:
                    link(view.ports_of(a.id, "out"), view.ports_of(b.id, "in"), internal)
            for ep in p.inputs:
                # Apps through their hidden node, unless linked to the socket by hand already.
                dst = apps_in if ep.kind == "app" else pin
                for src in endpoint_nodes(view, ep) if dst else ():
                    if not (ep.kind == "app" and pin and view.linked(src.id, pin.id)):
                        link(view.ports_of(src.id, "out"), view.ports_of(dst.id, "in"), (p.id, "in", ep.key))
            for ep in p.outputs:
                src = apps_out if ep.kind == "rec" else pout
                for dst in endpoint_nodes(view, ep) if src else ():
                    if not (ep.kind == "rec" and pout and view.linked(pout.id, dst.id)):
                        link(view.ports_of(src.id, "out"), view.ports_of(dst.id, "in"), (p.id, "out", ep.key))
        return pairs

    def topology(self, view: View) -> Topology:
        """Who feeds whom now, counting every plugin as passing its input to its output
        (even while its effects are being rebuilt)."""
        return Topology(live_edges(view) | {(p.in_node, p.out_node) for p in self.config.plugins})

    def track_removals(self, view, desired, existing, t) -> None:
        """Notice our links that someone else removed (both ends still there),
        and forget those connections."""
        current = {l.id: (l.out_port, l.in_port) for l in view.links}
        for lid, (pair, since, lingers) in list(self.owned.items()):
            if current.get(lid) != pair:
                del self.owned[lid]
                internal = pair in desired and desired[pair][1] == "internal"
                # A link of the session manager's that goes away (a stream it moved) is just made again.
                if pair in desired and lingers and not internal and pair[0] in view.ports and pair[1] in view.ports:
                    if t - since < 1.5:
                        # Gone right after it was made: it failed, it was not removed.
                        self.failures[pair] = self.failures.get(pair, 0) + 1
                    else:
                        self.vanished[pair] = t
        for pair, l in existing.items():
            if pair in desired:
                if l.id not in self.owned:
                    self.owned[l.id] = (pair, t, l.lingers)
                elif t - self.owned[l.id][1] > 1.5:
                    self.failures.pop(pair, None)  # stable: forget earlier failures
                self.pending.pop(pair, None)
                self.vanished.pop(pair, None)
        for pair, since in list(self.vanished.items()):
            if pair in existing or pair not in desired:
                self.vanished.pop(pair)
            elif t - since > 0.3:
                self.vanished.pop(pair)
                plugin_id, direction, key = desired[pair]
                self.forget(plugin_id, direction, key, reason="removed")

    async def make_links(self, desired, existing, t) -> None:
        for pair in desired:
            if pair in existing or pair in self.vanished:
                continue
            failures = self.failures.get(pair, 0)
            if self.pending.get(pair, 0) > t:
                continue
            # A node that has just appeared may refuse links for a moment: retry soon, then less often.
            self.pending[pair] = t + (0.4 if failures < 4 else 3.0)
            if not await tools.link(*pair):
                self.failures[pair] = failures + 1
                self.dirty.set()

    async def restore_links(self, view: View, existing, t: float) -> None:
        """After a rename: connect to the new sockets what was connected to the old ones."""
        for pid, (saved, until) in list(self.restore.items()):
            sockets = dict(zip(("in", "out"), view.plugin_nodes(pid)))
            left = []
            for side, direction, port_name, peer in saved:
                node = sockets[side]
                mine = next((p for p in view.ports.values() if node and p.node_id == node.id and p.name == port_name), None)
                if peer not in view.ports:
                    continue
                if not mine:
                    left.append((side, direction, port_name, peer))
                    continue
                pair = (peer, mine.id) if direction == "in" else (mine.id, peer)
                if pair not in existing:
                    await tools.link(*pair)
            if left and t < until:
                self.restore[pid] = (left, until)
            else:
                del self.restore[pid]

    async def drop_unwanted(self, desired, existing) -> None:
        """Remove the links of connections that no longer exist (never the session manager's)."""
        for pair, l in existing.items():
            if l.id in self.owned and pair not in desired:
                del self.owned[l.id]
                if l.lingers:
                    await tools.unlink(l.id)

    # ---------------------------------------------------------------- adoption

    async def adopt(self, view: View, desired, t: float) -> None:
        for l in view.links:
            tag = (l.id, l.out_port, l.in_port)
            if l.id in self.owned or tag in self.judged or (l.out_port, l.in_port) in desired:
                continue
            a, b = view.nodes.get(l.out_node), view.nodes.get(l.in_node)
            if not a or not b or not (a.plugin or b.plugin):
                continue
            if (a.is_papa and not a.plugin) or (b.is_papa and not b.plugin):
                self.judged.add(tag)  # level meters, effects: ours, not connections
                continue
            first = self.foreign.setdefault(tag, t)
            if t - first < SETTLE:
                self.dirty.set()
                continue
            self.judged.add(tag)
            decision = self.classify(view, a, b)
            if not decision:
                continue
            plugin_id, direction, endpoint = decision
            if self.topology(view).path(node_key(b), node_key(a)):
                await tools.unlink(l.id)
                self.notice(f"Removed {self.describe(a)} → {self.describe(b)}, made in another app: "
                            "the audio would have fed back into itself.")
                continue
            plugin = self.config.plugin(plugin_id)
            if any(ep.key == endpoint.key for ep in plugin.endpoints(direction)):
                continue
            plugin.endpoints(direction).append(endpoint)
            self.save()
            self.dirty.set()
            arrow = f"{endpoint.label} → {plugin.name}" if direction == "in" else f"{plugin.name} → {endpoint.label}"
            self.notice(f"Connected {arrow} in another app. Saved: it will be there after a reboot.",
                        undo={"cmd": "disconnect", "plugin": plugin_id, "direction": direction, "key": endpoint.key})
        live = {(l.id, l.out_port, l.in_port) for l in view.links}
        for tag in [tag for tag in self.foreign if tag not in live]:
            del self.foreign[tag]
        self.judged &= live

    def classify(self, view: View, a: Node, b: Node) -> tuple[str, str, Endpoint] | None:
        """Decide what a link a -> b touching a plugin means, or None to leave it alone."""
        if b.plugin and b.plugin[1] == "in" and self.config.plugin(b.plugin[0]):
            plugin_id = b.plugin[0]
            if a.plugin and a.plugin[1] == "out":
                return plugin_id, "in", Endpoint("node", a.name, self.plugin_name(a.plugin[0]))
            if a.plugin:
                return None  # a plugin's own input monitor: not something we keep
            if a.is_stream:
                target = view.target_of(a)
                if target is None and view.default_sink == b.name:
                    return None  # the plugin is the default output: WirePlumber's business
                if target == b.name:
                    return None  # moved here (pavucontrol): WirePlumber remembers it, pavucontrol can undo it
                if a.is_app_stream:
                    return plugin_id, "in", Endpoint("app", a.app, a.app)
            return plugin_id, "in", Endpoint("node", a.name, a.description)
        if a.plugin and a.plugin[1] == "out" and self.config.plugin(a.plugin[0]):
            plugin_id = a.plugin[0]
            if b.plugin and b.plugin[1] == "in":
                downstream = b.plugin[0]
                if self.config.plugin(downstream):
                    return downstream, "in", Endpoint("node", a.name, self.plugin_name(plugin_id))
                return None
            if b.is_peak_meter:
                return None
            if b.is_stream:
                target = view.target_of(b)
                if target == a.name or (target is None and view.default_source == a.name):
                    return None  # an app recording from the plugin, like from a microphone
                if b.is_app_stream:
                    return plugin_id, "out", Endpoint("rec", b.app, b.app)
            return plugin_id, "out", Endpoint("node", b.name, b.description)
        return None

    async def break_cycles(self, view: View, desired) -> None:
        plugin_keys = {k for p in self.config.plugins for k in (p.in_node, p.out_node)}
        cycle = self.topology(view).find_cycle(plugin_keys)
        if not cycle:
            return
        steps = list(zip(cycle, cycle[1:]))
        for prefer_foreign in (True, False):
            for ka, kb in steps:
                links = [l for l in view.links
                         if (n1 := view.nodes.get(l.out_node)) and (n2 := view.nodes.get(l.in_node))
                         and node_key(n1) == ka and node_key(n2) == kb
                         and desired.get((l.out_port, l.in_port), ("", ""))[1] != "internal"]
                if not links or (prefer_foreign and any(l.id in self.owned for l in links)):
                    continue
                for l in links:
                    await tools.unlink(l.id)
                    if (l.out_port, l.in_port) in desired:
                        plugin_id, direction, key = desired[(l.out_port, l.in_port)]
                        self.forget(plugin_id, direction, key, reason=None)
                self.notice(f"Removed {self.label_of(ka)} → {self.label_of(kb)}: "
                            "the audio would have fed back into itself.")
                return

    # ----------------------------------------------------------------- helpers

    def plugin_name(self, plugin_id: str) -> str:
        p = self.config.plugin(plugin_id)
        return p.name if p else plugin_id

    def describe(self, node: Node) -> str:
        return self.plugin_name(node.plugin[0]) if node.plugin else (node.app if node.is_app_stream else node.description)

    def label_of(self, key: str) -> str:
        if self.view:
            for n in self.view.nodes.values():
                if node_key(n) == key:
                    return self.describe(n)
        return key.removeprefix("app:")

    def forget(self, plugin_id: str, direction: str, key: str, reason: str | None) -> None:
        plugin = self.config.plugin(plugin_id)
        if not plugin:
            return
        eps = plugin.endpoints(direction)
        ep = next((e for e in eps if e.key == key), None)
        if not ep:
            return
        eps.remove(ep)
        self.save()
        self.dirty.set()
        undo = {"cmd": "connect", "plugin": plugin_id, "direction": direction, "endpoint": ep.to_dict()}
        if reason == "removed":
            arrow = f"{ep.label} → {plugin.name}" if direction == "in" else f"{plugin.name} → {ep.label}"
            self.notice(f"{arrow} was removed in another app. Removed here too.", undo=undo)

    def state(self) -> dict:
        view = self.view
        plugins = []
        for p in self.config.plugins:
            d = p.to_dict()
            d["status"] = self.status.get(p.id, "starting")
            d["status_text"] = self.status_text.get(p.id, "")
            d["summary"] = effects.chain_summary(p.chain)
            d["node_ids"] = list(self.node_ids.get(p.id, (None, None)))
            plugins.append(d)
        presets = {name: [fx.to_dict() for fx in chain] for name, chain in effects.builtin_presets().items()}
        presets.update({name: [fx.to_dict() for fx in chain] for name, chain in self.config.presets.items()})
        return {
            "ready": self.ready,
            "plugins": plugins,
            "presets": presets,
            "user_presets": list(self.config.presets),
            "graph": self.graph_state(view) if view else {"nodes": [], "edges": []},
        }

    def graph_state(self, view: View) -> dict:
        """Everything a plugin could take from or send to, for the app.

        kinds: "source", "sink", "app" (plays), "rec" (records), "stream-out" and
        "stream-in" (the streams of loopbacks and filters), "plugin-in", "plugin-out"."""
        audio_in = {p.node_id for p in view.ports.values() if p.direction == "in"}
        audio_out = {p.node_id for p in view.ports.values() if p.direction == "out"}
        plays_to: dict[int, str] = {}
        records_from: dict[int, str] = {}
        for l in view.links:
            a, b = view.nodes.get(l.out_node), view.nodes.get(l.in_node)
            if a and b and not a.is_internal and not b.is_internal:
                plays_to.setdefault(a.id, node_key(b))
                records_from.setdefault(b.id, node_key(a))
        nodes: dict[str, dict] = {}
        for n in view.nodes.values():
            mc = n.media_class
            if (n.is_papa and not n.plugin) or n.is_peak_meter or "Audio" not in mc:
                continue  # effects, level meters, a plugin of an older version
            if n.plugin:
                kind = "plugin-" + n.plugin[1]
            elif n.is_app_stream:
                key = node_key(n)
                entry = nodes.setdefault(key, {"key": key, "name": n.app, "label": n.app,
                                               "kind": "rec" if n.is_recording else "app"})
                where = (records_from if n.is_recording else plays_to).get(n.id)
                if where:
                    entry["now_on"] = where
                continue
            elif mc in ("Audio/Sink", "Audio/Duplex"):
                kind = "sink"
            elif mc.startswith("Audio/Source"):
                kind = "source"
            elif mc.startswith("Stream/Input/Audio"):
                kind = "stream-in"
            elif mc.startswith("Stream/Output/Audio"):
                kind = "stream-out"
            else:
                continue
            entry = {"key": n.name, "name": n.name, "label": n.description, "kind": kind,
                     "inputs": n.id in audio_in, "outputs": n.id in audio_out}
            where = records_from.get(n.id) if kind == "stream-in" else plays_to.get(n.id)
            if where and kind.startswith("stream"):
                entry["now_on"] = where
            nodes.setdefault(n.name, entry)
            if mc == "Audio/Duplex":
                nodes.setdefault(n.name + "#source", {**entry, "kind": "source", "inputs": False})
        return {
            "nodes": list(nodes.values()),
            "edges": sorted(live_edges(view)),
            "default_sink": view.default_sink,
            "default_source": view.default_source,
        }

    # ---------------------------------------------------------------- commands

    def need(self, args: dict) -> Plugin:
        plugin = self.config.plugin(args.get("plugin", ""))
        if not plugin:
            raise CommandError("That plugin no longer exists.")
        return plugin

    async def handle(self, cmd: str, args: dict):
        fn = getattr(self, f"cmd_{cmd}", None)
        if not fn:
            raise CommandError(f"Unknown command: {cmd}")
        return await fn(args)

    async def cmd_state(self, args):
        return self.state()

    async def cmd_create(self, args):
        name = (args.get("name") or "").strip() or "New plugin"
        chain = [Fx.from_dict(fx) for fx in args.get("chain", [])]
        plugin = Plugin(self.config.new_id(name), name, chain=chain)
        self.config.plugins.append(plugin)
        self.config.save()
        await self.apply_plugin(plugin)
        self.changed()
        return {"id": plugin.id}

    async def cmd_update(self, args):
        plugin = self.need(args)
        in_node, out_node = self.view.plugin_nodes(plugin.id) if self.view else (None, None)
        if "bypass" in args:
            plugin.bypass = bool(args["bypass"])
            await self.send_controls(plugin.id, {side: confgen.bypass_controls(plugin.bypass) for side in ("in", "post")})
            if confgen.has_voice(plugin):
                await self.apply_voice(plugin, confgen.build(plugin))
                self.dirty.set()  # and the dry audio goes around it
            self.later(f"write:{plugin.id}", 1.0, lambda: write_atomic(paths.plugin_conf(plugin.id),
                                                                      confgen.build(plugin).text))
        for attr, node in (("volume_in", in_node), ("volume_out", out_node)):
            if attr in args:
                setattr(plugin, attr, max(0, min(150, int(args[attr]))))
                if node:
                    self.volume_hold[node.id] = now() + 1.5
                    await tools.set_volume(node.id, getattr(plugin, attr) / 100)
        if "mute" in args:
            # Muting the output socket: nothing leaves the plugin, the effects keep running.
            plugin.mute = bool(args["mute"])
            if out_node:
                self.volume_hold[out_node.id] = now() + 1.5
                await tools.set_mute(out_node.id, plugin.mute)
        if "name" in args and args["name"].strip() and args["name"].strip() != plugin.name:
            plugin.name = args["name"].strip()
            # The device names change: re-make the sockets, but only once typing has stopped.
            self.later(f"rename:{plugin.id}", 1.2, lambda: self.rename(plugin.id))
        self.save()
        return None

    async def cmd_set_param(self, args):
        plugin = self.need(args)
        index = int(args["index"])
        if not 0 <= index < len(plugin.chain):
            raise CommandError("That effect is no longer there.")
        fx = plugin.chain[index]
        effect = effects.get(fx.type)
        param = effect.param(args["key"])
        fx.params[param.key] = param.clamp(args["value"])
        if param.restart:
            self.later(f"rebuild:{plugin.id}", 0.25, lambda: self.apply_plugin(plugin))
        else:
            await self.push_controls(plugin)
        self.save()
        return None

    async def cmd_set_chain(self, args):
        plugin = self.need(args)
        plugin.chain = [Fx.from_dict(fx) for fx in args.get("chain", [])]
        self.save()
        await self.apply_plugin(plugin)
        return None

    async def cmd_connect(self, args):
        plugin = self.need(args)
        direction = args.get("direction")
        if direction not in ("in", "out"):
            raise CommandError("Direction must be in or out.")
        endpoint = Endpoint.from_dict(args["endpoint"])
        eps = plugin.endpoints(direction)
        if any(ep.key == endpoint.key for ep in eps):
            return None
        edges = set(config_edges(self.config.plugins))
        if self.view:
            edges |= live_edges(self.view)
        src, dst = (endpoint.key, plugin.in_node) if direction == "in" else (plugin.out_node, endpoint.key)
        if Topology(edges).would_cycle(src, dst):
            raise CommandError("That connection would feed the audio back into itself.")
        eps.append(endpoint)
        self.save()
        self.dirty.set()
        return None

    async def cmd_isolate(self, args):
        """Disconnect an endpoint from everything but this plugin, now, once.

        What the plugin takes from is unlinked from everything else it plays
        into; what it sends to, from everything else that plays into it. It
        also leaves the other plugins (in the same direction: the engine then
        drops those links itself). Level meters stay. Nothing is watched
        afterwards: whatever gets connected later, by hand or by an app
        starting again, stays. Returns what to put back for an undo."""
        plugin = self.need(args)
        direction, key = args.get("direction"), args.get("key")
        ep = next((e for e in plugin.endpoints(direction) if e.key == key), None)
        if not ep:
            raise CommandError("That connection no longer exists.")
        left = []
        for other in self.config.plugins:
            eps = other.endpoints(direction)
            if other is not plugin and any(e.key == key for e in eps):
                eps[:] = [e for e in eps if e.key != key]
                left.append(other.id)
        if left:
            self.save()
            self.dirty.set()
        pairs, away = [], []
        view = self.view
        for node in endpoint_nodes(view, ep) if view else ():
            for l in view.links:
                if (l.out_node if direction == "in" else l.in_node) != node.id:
                    continue
                far = view.nodes.get(l.in_node if direction == "in" else l.out_node)
                if not far or far.is_papa or far.is_peak_meter:
                    continue  # this plugin (or another: see above), level meters
                log.info("disconnecting %s -> %s", *((ep.label or ep.name, self.describe(far)) if direction == "in"
                                                     else (self.describe(far), ep.label or ep.name)))
                if await tools.unlink(l.id):
                    pairs.append([l.out_port, l.in_port])
                    if self.describe(far) not in away:
                        away.append(self.describe(far))
        return {"pairs": pairs, "plugins": left, "endpoint": ep.to_dict(), "from": away}

    async def cmd_reconnect(self, args):
        """Undo cmd_isolate: the links it removed (while their ports are there) and the plugins it left."""
        direction = args.get("direction")
        endpoint = Endpoint.from_dict(args["endpoint"])
        for pid in args.get("plugins", []):
            other = self.config.plugin(pid)
            if other and not any(e.key == endpoint.key for e in other.endpoints(direction)):
                other.endpoints(direction).append(endpoint)
                self.save()
                self.dirty.set()
        linked = {(l.out_port, l.in_port) for l in self.view.links} if self.view else set()
        for out_port, in_port in args.get("pairs", []):
            if (out_port, in_port) not in linked:
                await tools.link(out_port, in_port)
        return None

    async def cmd_disconnect(self, args):
        plugin = self.need(args)
        direction, key = args.get("direction"), args.get("key")
        eps = plugin.endpoints(direction)
        ep = next((e for e in eps if e.key == key), None)
        if not ep:
            return None
        eps.remove(ep)
        self.save()
        self.dirty.set()
        return {"endpoint": ep.to_dict()}

    async def cmd_delete(self, args):
        plugin = self.need(args)
        for other in self.config.plugins:
            other.inputs = [ep for ep in other.inputs if ep.name not in (plugin.in_node, plugin.out_node)]
            other.outputs = [ep for ep in other.outputs if ep.name not in (plugin.in_node, plugin.out_node)]
        self.config.plugins.remove(plugin)
        self.config.save()
        await self.stop_plugin(plugin.id)
        self.changed()
        return None

    async def rename(self, plugin_id: str) -> None:
        """Re-make the sockets (and apps nodes) with the new name, then connect to them what
        was connected before."""
        plugin = self.config.plugin(plugin_id)
        view = self.view
        if not plugin or not view:
            return
        sockets = [n for n in view.plugin_nodes(plugin.id) if n]
        if all(n.description == confgen.socket_props(plugin, n.plugin[1])["node.description"] for n in sockets):
            return
        saved = []
        for node in sockets:
            for l in view.links:
                if node.id not in (l.in_node, l.out_node):
                    continue
                direction = "in" if l.in_node == node.id else "out"
                peer = view.nodes.get(l.out_node if direction == "in" else l.in_node)
                mine = view.ports.get(l.in_port if direction == "in" else l.out_port)
                if not peer or not mine or peer.is_internal:
                    continue  # the engine's own links: made again anyway
                if peer.is_stream and view.target_of(peer) == node.name:
                    # The session manager put it there: it follows the name to the new socket.
                    await tools.set_target(peer.id, node.name)
                    continue
                saved.append((node.plugin[1], direction, mine.name, l.out_port if direction == "in" else l.in_port))
        self.restore[plugin.id] = (saved, now() + 10)
        for node in self.lasting_nodes(plugin.id):
            await tools.destroy(node.id)
            self.creating.pop(node.name, None)
        await self.apply_plugin(plugin)
        self.dirty.set()

    async def cmd_restart(self, args):
        await self.apply_plugin(self.need(args), force=True)
        return None

    async def cmd_preset_save(self, args):
        name = (args.get("name") or "").strip()
        if not name:
            raise CommandError("A preset needs a name.")
        self.config.presets[name] = [Fx.from_dict(fx) for fx in args.get("chain", [])]
        self.save()
        return None

    async def cmd_preset_delete(self, args):
        self.config.presets.pop(args.get("name", ""), None)
        self.save()
        return None


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    paths.PLUGIN_CONF_DIR.mkdir(parents=True, exist_ok=True)
    asyncio.run(Engine().run())


if __name__ == "__main__":
    main()
