"""A live copy of the PipeWire graph, kept up to date from `pw-dump --monitor`."""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass, field

NODE = "PipeWire:Interface:Node"
PORT = "PipeWire:Interface:Port"
LINK = "PipeWire:Interface:Link"
METADATA = "PipeWire:Interface:Metadata"


@dataclass
class Node:
    id: int
    props: dict
    params: dict

    @property
    def name(self) -> str:
        return self.props.get("node.name", "")

    @property
    def media_class(self) -> str:
        return self.props.get("media.class", "")

    @property
    def description(self) -> str:
        return (self.props.get("node.description") or self.props.get("node.nick")
                or self.props.get("application.name") or self.name)

    @property
    def app(self) -> str:
        return self.props.get("application.name", "")

    @property
    def link_group(self) -> str:
        return self.props.get("node.link-group", "")

    @property
    def plugin(self) -> tuple[str, str] | None:
        """(plugin id, "in" or "out") for the sockets of a Papa Mixer plugin."""
        pid = self.props.get("papa.plugin")
        if pid and self.props.get("papa.part") == "socket":
            return pid, self.props.get("papa.side", "")
        return None

    @property
    def effects(self) -> tuple[str, str] | None:
        """(plugin id, "in" or "out") for the hidden nodes running a plugin's effects."""
        pid = self.props.get("papa.plugin")
        if pid and self.props.get("papa.part") == "effects":
            return pid, self.props.get("papa.side", "")
        return None

    @property
    def part(self) -> tuple[str, str, str] | None:
        """(plugin id, part, side) for Papa Mixer's nodes: socket, effects, apps, voice."""
        pid = self.props.get("papa.plugin")
        part = self.props.get("papa.part")
        return (pid, part, self.props.get("papa.side", "")) if pid and part else None

    @property
    def apps(self) -> tuple[str, str] | None:
        """(plugin id, "in" or "out") for the hidden nodes apps are linked to."""
        pid = self.props.get("papa.plugin")
        if pid and self.props.get("papa.part") == "apps":
            return pid, self.props.get("papa.side", "")
        return None

    @property
    def is_internal(self) -> bool:
        """Papa Mixer's own nodes other than sockets: effects, apps nodes, level meters."""
        return self.is_papa and not self.plugin

    def muted(self) -> bool | None:
        for props in self.params.get("Props", []):
            if "mute" in props:
                return bool(props["mute"])
        return None

    @property
    def is_papa(self) -> bool:
        """Any node of Papa Mixer's: sockets, effects, level meters."""
        return "papa.plugin" in self.props or self.name.startswith("papa-mixer.")

    @property
    def is_stream(self) -> bool:
        return self.media_class.startswith("Stream/")

    @property
    def is_recording(self) -> bool:
        return self.media_class.startswith("Stream/Input/Audio")

    @property
    def is_peak_meter(self) -> bool:
        """The streams pavucontrol and the like open to draw level bars."""
        return str(self.props.get("stream.monitor", "")).lower() == "true"

    @property
    def is_app_stream(self) -> bool:
        """A stream that belongs to an application (not to a loopback, filter, …)."""
        return self.is_stream and bool(self.app) and not self.link_group and not self.is_papa

    def volume(self) -> float | None:
        """Volume as pavucontrol shows it (cubic), 1.0 = 100 %."""
        for props in self.params.get("Props", []):
            vols = props.get("channelVolumes")
            if vols:
                return (sum(vols) / len(vols)) ** (1 / 3)
        return None


@dataclass
class Port:
    id: int
    node_id: int
    direction: str  # "in" or "out"
    name: str
    channel: str
    monitor: bool


@dataclass
class Link:
    id: int
    out_node: int
    out_port: int
    in_node: int
    in_port: int
    # Made to outlive its maker (pw-link, qpwgraph): someone wanted this very
    # link. The session manager's own links do not linger.
    lingers: bool = False


@dataclass
class Graph:
    objects: dict[int, dict] = field(default_factory=dict)
    # The "default" metadata, (subject, key) -> value. pw-dump does not report
    # removed keys, so this comes from `pw-metadata --monitor` instead.
    meta: dict[tuple[int, str], object] = field(default_factory=dict)

    def apply(self, batch: list[dict]) -> None:
        for obj in batch:
            oid = obj["id"]
            if obj.get("type") == METADATA or "metadata" in obj:
                continue
            if obj.get("info") is None:
                self.objects.pop(oid, None)
                continue
            current = self.objects.get(oid)
            if current is None:
                self.objects[oid] = obj
                continue
            for key, value in obj.items():
                if key != "info":
                    current[key] = value
                    continue
                info = current.setdefault("info", {}) or {}
                current["info"] = info
                for ikey, ivalue in value.items():
                    if ikey == "params" and isinstance(ivalue, dict):
                        info.setdefault("params", {}).update(ivalue)
                    else:
                        info[ikey] = ivalue

    def _of(self, type_: str):
        return (o for o in self.objects.values() if o.get("type") == type_ and o.get("info"))

    def nodes(self) -> list[Node]:
        return [Node(o["id"], o["info"].get("props", {}), o["info"].get("params", {})) for o in self._of(NODE)]

    def node(self, node_id: int) -> Node | None:
        o = self.objects.get(node_id)
        if o and o.get("type") == NODE and o.get("info"):
            return Node(o["id"], o["info"].get("props", {}), o["info"].get("params", {}))
        return None

    def ports(self) -> list[Port]:
        ports = []
        for o in self._of(PORT):
            props = o["info"].get("props", {})
            if "node.id" not in props:
                continue
            ports.append(Port(
                id=o["id"],
                node_id=int(props["node.id"]),
                direction="in" if o["info"].get("direction") == "input" else "out",
                name=props.get("port.name", ""),
                channel=props.get("audio.channel", ""),
                monitor=bool(props.get("port.monitor", False)),
            ))
        return ports

    def links(self) -> list[Link]:
        return [Link(o["id"], i["output-node-id"], i["output-port-id"], i["input-node-id"], i["input-port-id"],
                     str(i.get("props", {}).get("object.linger", "")).lower() == "true")
                for o in self._of(LINK) for i in (o["info"],)]

    def apply_meta(self, event: tuple) -> None:
        action, subject, key, value = event
        if action == "update":
            self.meta[(subject, key)] = value
        elif key is None:
            for k in [k for k in self.meta if k[0] == subject]:
                del self.meta[k]
        else:
            self.meta.pop((subject, key), None)


@dataclass
class View:
    """An indexed snapshot of the graph, for one round of decisions."""

    nodes: dict[int, Node]
    ports: dict[int, Port]
    links: list[Link]
    targets: dict[int, object]  # stream id -> target.object from the "default" metadata
    default_sink: str
    default_source: str

    @classmethod
    def of(cls, graph: Graph) -> View:
        targets, default_sink, default_source = {}, "", ""
        for (subject, key), value in graph.meta.items():
            if key == "target.object":
                targets[subject] = value
            elif key == "default.audio.sink" and isinstance(value, dict):
                default_sink = value.get("name", "")
            elif key == "default.audio.source" and isinstance(value, dict):
                default_source = value.get("name", "")
        return cls(
            nodes={n.id: n for n in graph.nodes()},
            ports={p.id: p for p in graph.ports()},
            links=graph.links(),
            targets=targets,
            default_sink=default_sink,
            default_source=default_source,
        )

    def by_name(self, name: str) -> list[Node]:
        return [n for n in self.nodes.values() if n.name == name]

    def plugin_nodes(self, plugin_id: str) -> tuple[Node | None, Node | None]:
        """The plugin's sockets: (input, output)."""
        found = {"in": None, "out": None}
        for n in self.nodes.values():
            if n.plugin and n.plugin[0] == plugin_id:
                found[n.plugin[1]] = n
        return found["in"], found["out"]

    def fx_nodes(self, plugin_id: str) -> tuple[Node | None, Node | None]:
        """The nodes running the plugin's effects: (input, output)."""
        return self.part_node(plugin_id, "effects", "in"), self.part_node(plugin_id, "effects", "out")

    def part_node(self, plugin_id: str, part: str, side: str) -> Node | None:
        return next((n for n in self.nodes.values() if n.part == (plugin_id, part, side)), None)

    def apps_nodes(self, plugin_id: str) -> tuple[Node | None, Node | None]:
        """The hidden nodes apps are linked to: (playing, recording)."""
        found = {"in": None, "out": None}
        for n in self.nodes.values():
            if n.apps and n.apps[0] == plugin_id:
                found[n.apps[1]] = n
        return found["in"], found["out"]

    def linked(self, out_node: int, in_node: int) -> bool:
        return any(l.out_node == out_node and l.in_node == in_node for l in self.links)

    def app_streams(self, app: str, recording: bool) -> list[Node]:
        return [n for n in self.nodes.values()
                if n.is_app_stream and n.app == app and n.is_recording == recording
                and not n.is_peak_meter and n.media_class.endswith("/Audio")]

    def ports_of(self, node_id: int, direction: str) -> list[Port]:
        ports = [p for p in self.ports.values() if p.node_id == node_id and p.direction == direction]
        if direction == "out":
            # Sources and streams: their own outputs. Sinks only have monitor outputs.
            own = [p for p in ports if not p.monitor]
            ports = own or ports
        return sorted(ports, key=lambda p: p.id)

    def target_of(self, node: Node) -> str | None:
        """Where a stream asked to go: metadata first, then its own target.object, as a node name."""
        value = self.targets.get(node.id, node.props.get("target.object"))
        if value in (None, "", -1, "-1"):
            return None
        if isinstance(value, int) or (isinstance(value, str) and value.isdigit()):
            number = int(value)
            for n in self.nodes.values():
                if n.id == number or str(n.props.get("object.serial")) == str(number):
                    return n.name
            return None
        return str(value)


_META_LINE = re.compile(r"^(update|remove): id:(\d+)(?: key:'(.*?)')?(?: value:'(.*)' type:'(.*?)')?$")


def parse_meta_line(line: str) -> tuple | None:
    """("update"|"remove", subject, key or None, value) from a `pw-metadata -m` line."""
    m = _META_LINE.match(line.rstrip("\n"))
    if not m:
        return None
    action, subject, key, value, type_ = m.groups()
    if value is not None:
        if type_ == "Spa:String:JSON":
            try:
                value = json.loads(value)
            except json.JSONDecodeError:
                pass
        elif type_ == "Spa:Id" and value.lstrip("-").isdigit():
            value = int(value)
    return action, int(subject), key, value


async def metadata_monitor():
    """Yield parsed changes of the "default" metadata (the current entries first)."""
    proc = await asyncio.create_subprocess_exec(
        "pw-metadata", "--monitor", "--name", "default",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    try:
        while raw := await proc.stdout.readline():
            event = parse_meta_line(raw.decode(errors="replace"))
            if event:
                yield event
    finally:
        if proc.returncode is None:
            proc.kill()
        await proc.wait()


async def monitor():
    """Yield batches of objects from `pw-dump --monitor` (the first is the whole graph)."""
    proc = await asyncio.create_subprocess_exec(
        "pw-dump", "--monitor", "--no-colors",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, limit=1 << 22)
    try:
        lines: list[str] = []
        while True:
            raw = await proc.stdout.readline()
            if not raw:
                break
            line = raw.decode()
            lines.append(line)
            # Each batch is a pretty-printed array: it ends with "]" alone on a line.
            if line.rstrip("\n") == "]":
                text = "".join(lines)
                lines = []
                try:
                    yield json.loads(text)
                except json.JSONDecodeError:
                    continue
    finally:
        if proc.returncode is None:
            proc.kill()
        await proc.wait()
