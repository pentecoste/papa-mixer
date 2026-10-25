"""Who feeds whom: the audio graph seen node by node.

Used by both the engine and the app. A node is identified by its key:
node.name for devices, plugins and module streams, "app:<name>" for all the
playback streams of an application, "rec:<name>" for its recording streams.

The graph is deliberately pessimistic: anything that enters a node is
assumed to be able to leave it (a sink passes to its monitor; the nodes of
one loopback, filter or combine module pass to each other). It may refuse a
harmless connection, never accept a feedback loop.
"""

from __future__ import annotations

from collections import defaultdict, deque

from ..config import Plugin
from ..pipewire.graph import Node, Port, View


def node_key(node: Node) -> str:
    if node.is_app_stream:
        return ("app:" if node.media_class.startswith("Stream/Output") else "rec:") + node.app
    return node.name


def live_edges(view: View) -> set[tuple[str, str]]:
    edges: set[tuple[str, str]] = set()
    for link in view.links:
        a, b = view.nodes.get(link.out_node), view.nodes.get(link.in_node)
        if a and b:
            edges.add((node_key(a), node_key(b)))
    has_in = {p.node_id for p in view.ports.values() if p.direction == "in"}
    has_out = {p.node_id for p in view.ports.values() if p.direction == "out"}
    groups: dict[str, list[Node]] = defaultdict(list)
    for node in view.nodes.values():
        if node.link_group:
            groups[node.link_group].append(node)
    for members in groups.values():
        for a in members:
            for b in members:
                if a.id != b.id and a.id in has_in and b.id in has_out:
                    edges.add((node_key(a), node_key(b)))
    return edges


def config_edges(plugins: list[Plugin]) -> set[tuple[str, str]]:
    edges = set()
    for p in plugins:
        edges.add((p.in_node, p.out_node))
        for ep in p.inputs:
            edges.add((ep.key, p.in_node))
        for ep in p.outputs:
            edges.add((p.out_node, ep.key))
    return edges


class Topology:
    def __init__(self, edges):
        self.edges = set(edges)
        self.forward: dict[str, set[str]] = defaultdict(set)
        self.backward: dict[str, set[str]] = defaultdict(set)
        for a, b in self.edges:
            self.forward[a].add(b)
            self.backward[b].add(a)

    def with_edge(self, a: str, b: str) -> Topology:
        return Topology(self.edges | {(a, b)})

    def _walk(self, start: str, adj: dict[str, set[str]], skip: tuple[str, str] | None = None):
        parent = {start: None}
        queue = deque([start])
        while queue:
            n = queue.popleft()
            for m in adj.get(n, ()):
                if (n, m) == skip or m in parent:
                    continue
                parent[m] = n
                queue.append(m)
        return parent

    def reaches(self, a: str, b: str) -> bool:
        return a == b or b in self._walk(a, self.forward)

    def path(self, a: str, b: str, skip: tuple[str, str] | None = None) -> list[str] | None:
        parent = self._walk(a, self.forward, skip)
        if b not in parent or a == b:
            return None
        path = [b]
        while path[0] != a:
            path.insert(0, parent[path[0]])
        return path

    def upstream(self, n: str) -> list[str]:
        return [k for k in self._walk(n, self.backward) if k != n]

    def downstream(self, n: str) -> list[str]:
        return [k for k in self._walk(n, self.forward) if k != n]

    def would_cycle(self, src: str, dst: str) -> bool:
        """Would a new connection src -> dst feed audio back into itself?"""
        return self.reaches(dst, src)

    def duplicate(self, src: str, dst: str) -> tuple[str, str, list[str]] | None:
        """After adding src -> dst: does something upstream already reach
        something downstream another way? Returns (from, to, existing path)."""
        topo = self if (src, dst) in self.edges else self.with_edge(src, dst)
        for a in [src, *topo.upstream(src)]:
            for d in [dst, *topo.downstream(dst)]:
                if a != d:
                    path = topo.path(a, d, skip=(src, dst))
                    if path:
                        return a, d, path
        return None

    def find_cycle(self, through: set[str]) -> list[str] | None:
        """A cycle passing through one of the given nodes, as [n0, n1, …, n0]."""
        for start in through:
            for nxt in self.forward.get(start, ()):
                path = self.path(nxt, start)
                if path:
                    return [start, *path]
                if nxt == start:
                    return [start, start]
        return None


def map_ports(outs: list[Port], ins: list[Port]) -> list[tuple[Port, Port]]:
    """Which output port goes to which input port, by channel."""
    if not outs or not ins:
        return []
    if len(outs) == 1:
        return [(outs[0], i) for i in ins]
    if len(ins) == 1:
        return [(o, ins[0]) for o in outs]
    by_channel = {p.channel: p for p in ins}
    return [(o, by_channel.get(o.channel) or ins[n % len(ins)]) for n, o in enumerate(outs)]
