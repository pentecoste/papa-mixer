"""The Graph tab's picture of the audio: what plays into what, laid out in columns.

The engine's graph (Model.state["graph"]) is already at the level of
devices and apps (all the streams of an app are one node). Here, on top of
that:

- a plugin is one box: its two sockets, its apps nodes, its effects and its
  voice worker, all the hidden nodes qpwgraph shows, are folded into it;
- Papa Mixer's level meters, pavucontrol's peak meters and the like are left out;
- a connection chosen in a plugin that is not linked now (the app is not
  running, the device is unplugged, the plugin is starting) is drawn all the
  same, as waiting;
- what is connected to nothing is left out, unless asked for (plugins always show).

Columns follow the audio, left to right: what only plays on the left, what only
records or plays out on the right, plugins and what is both in between.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .. import effects, paths
from .model import Model, ep_key

PLUGIN = "plugin:"

# Left to right and top to bottom, before the order is refined by the connections.
KIND_ORDER = {"source": 0, "app": 1, "stream-out": 2, "plugin": 3, "stream-in": 4, "rec": 5, "sink": 6}
PLAYS_ONLY = {"source", "app", "stream-out"}
RECORDS_ONLY = {"rec", "stream-in"}

KIND_TEXT = {
    "source": "Microphone", "sink": "Output", "app": "App", "rec": "App, records",
    "stream-out": "Plays", "stream-in": "Records",
}


@dataclass
class GNode:
    key: str           # "plugin:<id>" for a plugin, else the engine's node key
    label: str
    sub: str
    kind: str          # plugin | source | sink | app | rec | stream-in | stream-out
    plugin: dict | None = None
    waiting: bool = False  # chosen in a plugin, not there now
    col: int = 0
    row: int = 0


@dataclass
class GEdge:
    src: str
    dst: str
    # The plugin connection this edge stands for: (plugin id, "in" | "out", endpoint).
    # None for links made by others (the session manager, pavucontrol, qpwgraph…).
    owner: tuple[str, str, dict] | None = None
    live: bool = True  # linked now (else: chosen in a plugin, waiting)


@dataclass
class Picture:
    nodes: dict[str, GNode] = field(default_factory=dict)
    edges: list[GEdge] = field(default_factory=list)
    columns: int = 0
    # A line that skips columns passes each of them at a place of its own, between
    # the boxes, instead of through them: (src, dst) -> those places, left to right.
    # A place is a GNode of kind "via", in waypoints.
    routes: dict[tuple[str, str], list[str]] = field(default_factory=dict)
    waypoints: dict[str, GNode] = field(default_factory=dict)

    def edge(self, src: str, dst: str) -> GEdge | None:
        return next((e for e in self.edges if e.src == src and e.dst == dst), None)

    def related(self, key: str) -> tuple[set[str], set[tuple[str, str]]]:
        """Everything key's audio comes from and goes to, and the edges on the way."""
        nodes, edges = {key}, set()
        for forward in (True, False):
            todo = [key]
            seen = {key}
            while todo:
                n = todo.pop()
                for e in self.edges:
                    a, b = (e.src, e.dst) if forward else (e.dst, e.src)
                    if a == n:
                        edges.add((e.src, e.dst))
                        if b not in seen:
                            seen.add(b)
                            todo.append(b)
            nodes |= seen
        return nodes, edges


def plugin_part(key: str, plugin_ids: set[str]) -> tuple[str, str] | None:
    """(plugin id, "in" | "out" | "") for any node of a plugin's: sockets and apps
    nodes by the side they are on, "" for those inside it (effects, voice)."""
    if not key.startswith(paths.NODE_PREFIX):
        return None
    pid, _, tail = key[len(paths.NODE_PREFIX):].partition(".")
    if pid not in plugin_ids:
        return None
    return pid, {"": "in", "out": "out", "apps.in": "in", "apps.out": "out"}.get(tail, "")


def picture(model: Model, show_all: bool = False, tech: bool = False) -> Picture:
    pic = Picture()
    plugins = {p["id"]: p for p in model.state["plugins"]}
    ids = set(plugins)

    def fold(key: str) -> str | None:
        part = plugin_part(key, ids)
        if part:
            return PLUGIN + part[0]
        return key if key in model.nodes and not model.nodes[key]["kind"].startswith("plugin") else None

    for pid, p in plugins.items():
        pic.nodes[PLUGIN + pid] = GNode(PLUGIN + pid, p["name"], _plugin_sub(p, tech), "plugin", plugin=p)
    for key, n in model.nodes.items():
        if n["kind"].startswith("plugin") or key.endswith("#source"):
            continue
        sub = n["name"] if tech and not key.startswith(("app:", "rec:")) else KIND_TEXT.get(n["kind"], "")
        pic.nodes[key] = GNode(key, n["label"], sub, n["kind"])

    # Who owns each connection: the plugin it was chosen in.
    owners: dict[tuple[str, str], tuple[str, str, dict]] = {}
    for pid, p in plugins.items():
        for ep in p["inputs"]:
            src = fold(ep_key(ep)) or _waiting(pic, ep, "in")
            owners[(src, PLUGIN + pid)] = (pid, "in", ep)
        for ep in p["outputs"]:
            dst = fold(ep_key(ep)) or _waiting(pic, ep, "out")
            owners.setdefault((PLUGIN + pid, dst), (pid, "out", ep))

    seen: set[tuple[str, str]] = set()
    for a, b in model.state["graph"]["edges"]:
        src, dst = fold(a), fold(b)
        if not src or not dst or src == dst or (src, dst) in seen:
            continue
        seen.add((src, dst))
        pic.edges.append(GEdge(src, dst, owners.get((src, dst))))
    for (src, dst), owner in owners.items():
        if (src, dst) not in seen and src != dst:
            pic.edges.append(GEdge(src, dst, owner, live=False))

    if not show_all:
        linked = {k for e in pic.edges for k in (e.src, e.dst)}
        pic.nodes = {k: n for k, n in pic.nodes.items() if k in linked or n.kind == "plugin"}
    layout(pic)
    return pic


def _waiting(pic: Picture, ep: dict, direction: str) -> str:
    """A node for an endpoint that is not there now."""
    key = ep_key(ep)
    if key not in pic.nodes:
        kind = "app" if "app" in ep else "rec" if "rec" in ep else ("source" if direction == "in" else "sink")
        label = ep.get("label") or ep.get("app") or ep.get("rec") or ep.get("node") or key
        pic.nodes[key] = GNode(key, label, "not running", kind, waiting=True)
    return key


def _plugin_sub(p: dict, tech: bool) -> str:
    if tech:
        return f"{paths.in_node(p['id'])} → {paths.out_node(p['id'])}"
    if p.get("status") == "failed":
        return "Failed to start"
    if p.get("bypass"):
        return "Bypassed"
    if p.get("mute"):
        return "Muted"
    return p.get("summary") or effects.chain_summary([])


def layout(pic: Picture) -> None:
    """Columns by how far along the audio each node is; rows ordered to keep lines short."""
    keys = sorted(pic.nodes, key=lambda k: (KIND_ORDER.get(pic.nodes[k].kind, 9), pic.nodes[k].label.casefold()))
    succ: dict[str, list[str]] = {k: [] for k in keys}
    pred: dict[str, list[str]] = {k: [] for k in keys}
    for e in pic.edges:
        if e.src in succ and e.dst in succ:
            succ[e.src].append(e.dst)
            pred[e.dst].append(e.src)

    # Longest path from what nothing plays into, ignoring the edges that close a loop
    # (outside the plugins, loops are possible: a sink's monitor back into a loopback).
    forward = _acyclic(keys, succ)
    col = {k: 0 for k in keys}
    for k in _topo_order(keys, forward):
        for m in forward[k]:
            col[m] = max(col[m], col[k] + 1)

    alone = [k for k in keys if not succ[k] and not pred[k]]
    has_plugin = any(pic.nodes[k].kind == "plugin" for k in keys)
    last = max([*col.values(), 2 if has_plugin and alone else 0])
    for k in keys:
        n = pic.nodes[k]
        if k in alone:
            col[k] = 0 if n.kind in PLAYS_ONLY else (1 if n.kind == "plugin" and last >= 2 else last)
        elif not succ[k] and n.kind != "plugin":
            col[k] = last  # outputs and recording apps: all on the right
    pic.columns = last + 1 if keys else 0

    columns: list[list[str]] = [[] for _ in range(pic.columns)]
    for k in keys:
        columns[col[k]].append(k)
    pic.routes, pic.waypoints = {}, {}
    for e in pic.edges:
        if e.src not in col or e.dst not in col or col[e.dst] - col[e.src] < 2:
            continue
        succ[e.src].remove(e.dst)
        pred[e.dst].remove(e.src)
        route, prev = [], e.src
        for c in range(col[e.src] + 1, col[e.dst]):
            via = f"~{e.src}>{e.dst}@{c}"
            pic.waypoints[via] = GNode(via, "", "", "via")
            col[via] = c
            columns[c].append(via)
            succ[via], pred[via] = [], [prev]
            succ[prev].append(via)
            route.append(via)
            prev = via
        succ[prev].append(e.dst)
        pred[e.dst].append(prev)
        pic.routes[(e.src, e.dst)] = route
    # Barycentre sweeps: each node near the middle of what it is connected to.
    for _ in range(6):
        for order, near in ((range(1, len(columns)), pred), (range(len(columns) - 2, -1, -1), succ)):
            for c in order:
                pos = {k: i for column in columns for i, k in enumerate(column)}
                column = columns[c]

                def weight(k, i):
                    linked = [pos[m] for m in near[k] if m in pos and col[m] != c]
                    return sum(linked) / len(linked) if linked else i

                columns[c] = [k for _, _, k in sorted((weight(k, i), i, k) for i, k in enumerate(column))]
    for c, column in enumerate(columns):
        for r, k in enumerate(column):
            node = pic.nodes.get(k) or pic.waypoints[k]
            node.col, node.row = c, r


def _acyclic(keys: list[str], succ: dict[str, list[str]]) -> dict[str, list[str]]:
    """succ without the edges that go back to a node still being walked (depth first)."""
    state: dict[str, int] = {}
    out: dict[str, list[str]] = {k: [] for k in keys}
    for start in keys:
        if start in state:
            continue
        stack = [(start, iter(succ[start]))]
        state[start] = 1
        while stack:
            k, it = stack[-1]
            m = next(it, None)
            if m is None:
                state[k] = 2
                stack.pop()
            elif state.get(m) == 1:
                continue  # back edge: closes a loop
            else:
                out[k].append(m)
                if m not in state:
                    state[m] = 1
                    stack.append((m, iter(succ[m])))
    return out


def _topo_order(keys: list[str], succ: dict[str, list[str]]) -> list[str]:
    indeg = {k: 0 for k in keys}
    for k in keys:
        for m in succ[k]:
            indeg[m] += 1
    ready = [k for k in keys if indeg[k] == 0]
    order = []
    while ready:
        k = ready.pop(0)
        order.append(k)
        for m in succ[k]:
            indeg[m] -= 1
            if indeg[m] == 0:
                ready.append(m)
    return order


# ------------------------------------------------------------------ positions
# On the canvas of the Graph tab each box is where it was put; layout() only
# says where to put the boxes no one has put anywhere yet.

def auto_positions(pic: Picture, node_w: float, node_h: float, col_gap: float, row_gap: float,
                   via_h: float) -> dict[str, tuple[float, float]]:
    """Top left corner of each box as layout() arranged them: columns side by side,
    each centred on the tallest, with room for the lines passing through."""
    columns: list[list[GNode]] = [[] for _ in range(pic.columns)]
    for n in (*pic.nodes.values(), *pic.waypoints.values()):
        columns[n.col].append(n)
    heights = []
    for column in columns:
        column.sort(key=lambda n: n.row)
        heights.append(sum(via_h if n.kind == "via" else node_h + row_gap for n in column))
    tallest = max(heights, default=0)
    pos = {}
    for c, column in enumerate(columns):
        x = c * (node_w + col_gap)
        y = (tallest - heights[c]) / 2
        for n in column:
            if n.kind == "via":
                y += via_h
            else:
                pos[n.key] = (x, y)
                y += node_h + row_gap
    return pos


def place(pic: Picture, saved: dict[str, tuple[float, float]], auto: dict[str, tuple[float, float]],
          node_w: float, node_h: float, col_gap: float, row_gap: float) -> dict[str, tuple[float, float]]:
    """Where each box goes: where it was put if it was; else next to a box it is
    connected to (right of what plays into it, left of what it plays into), else
    where layout() would put it; moved down until it covers no other box."""
    pos = {k: tuple(saved[k]) for k in pic.nodes if k in saved}
    if not pos:
        return {k: auto[k] for k in pic.nodes}
    step = node_h + row_gap

    def free(x: float, y: float) -> bool:
        return all(abs(x - px) >= node_w + 8 or abs(y - py) >= step - 1 for px, py in pos.values())

    todo = [k for k in sorted(pic.nodes, key=lambda k: pic.nodes[k].col) if k not in pos]
    while todo:
        # First the boxes next to one already placed, so a chain grows from where it starts.
        k = next((k for k in todo if any(e.src in pos and e.dst == k or e.dst in pos and e.src == k
                                         for e in pic.edges)), todo[0])
        todo.remove(k)
        src = next((e.src for e in pic.edges if e.dst == k and e.src in pos), None)
        dst = next((e.dst for e in pic.edges if e.src == k and e.dst in pos), None)
        if src:
            x, y = pos[src][0] + node_w + col_gap, pos[src][1]
        elif dst:
            x, y = pos[dst][0] - node_w - col_gap, pos[dst][1]
        else:
            x, y = auto[k]
        while not free(x, y):
            y += step
        pos[k] = (x, y)
    return pos
