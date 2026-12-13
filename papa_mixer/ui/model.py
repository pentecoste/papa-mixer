"""A read-only view of the engine's state, with the questions the app asks it."""

from __future__ import annotations

from dataclasses import dataclass

from .. import paths
from ..engine.routing import Topology


def ep_key(ep: dict) -> str:
    for kind in ("app", "rec"):
        if kind in ep:
            return f"{kind}:{ep[kind]}"
    return ep["node"]


def ep_app(ep: dict) -> str | None:
    """The application of an "app" or "rec" endpoint."""
    return ep.get("app") or ep.get("rec")


@dataclass
class Candidate:
    key: str
    endpoint: dict
    label: str
    sub: str
    icon: str
    selected: bool = False
    blocked: bool = False  # would feed audio back into itself


class Model:
    def __init__(self, state: dict | None = None):
        self.state = state or {"plugins": [], "presets": {}, "user_presets": [], "graph": {"nodes": [], "edges": []}}
        self.plugins = {p["id"]: p for p in self.state["plugins"]}
        self.nodes: dict[str, dict] = {}
        for n in self.state["graph"]["nodes"]:
            self.nodes.setdefault(n["key"], n)
        self.plugin_of_node = {}
        for p in self.state["plugins"]:
            self.plugin_of_node[paths.in_node(p["id"])] = p
            self.plugin_of_node[paths.out_node(p["id"])] = p
        self._topology = None

    def plugin(self, plugin_id: str) -> dict | None:
        return self.plugins.get(plugin_id)

    def online(self, key: str) -> bool:
        if key in self.plugin_of_node:
            p = self.plugin_of_node[key]
            return p.get("status") == "running"
        return key in self.nodes

    def kind(self, key: str) -> str:
        if key in self.plugin_of_node:
            return "plugin"
        if key.startswith(("app:", "rec:")):
            return key[:3]
        return self.nodes.get(key, {}).get("kind", "")

    def elsewhere(self, key: str, direction: str) -> list[str]:
        """What an endpoint is connected to besides the plugins: what it plays into
        (direction "in") or what plays into it ("out")."""
        edges = self.state["graph"]["edges"]
        far = [b for a, b in edges if a == key] if direction == "in" else [a for a, b in edges if b == key]
        return sorted({k for k in far if k in self.nodes and not self.nodes[k]["kind"].startswith("plugin")},
                      key=lambda k: self.label(k).lower())

    def label(self, key: str, fallback: str = "") -> str:
        if key in self.plugin_of_node:
            return self.plugin_of_node[key]["name"]
        if key.startswith(("app:", "rec:")):
            return key[4:]
        node = self.nodes.get(key)
        return node["label"] if node else (fallback or key)

    def topology(self) -> Topology:
        if self._topology is None:
            edges = {tuple(e) for e in self.state["graph"]["edges"]}
            for p in self.state["plugins"]:
                pin, pout = paths.in_node(p["id"]), paths.out_node(p["id"])
                edges.add((pin, pout))
                edges |= {(ep_key(ep), pin) for ep in p["inputs"]}
                edges |= {(pout, ep_key(ep)) for ep in p["outputs"]}
            self._topology = Topology(edges)
        return self._topology

    def summary(self) -> str:
        plugins = self.state["plugins"]
        parts = ["1 plugin" if len(plugins) == 1 else f"{len(plugins)} plugins"]
        bypassed = sum(1 for p in plugins if p["bypass"])
        if bypassed:
            parts.append(f"{bypassed} bypassed")
        muted = sum(1 for p in plugins if p.get("mute"))
        if muted:
            parts.append(f"{muted} muted")
        waiting = []
        for p in plugins:
            for ep in p["inputs"] + p["outputs"]:
                key = ep_key(ep)
                if "node" in ep and not self.online(key):
                    name = self.label(key, ep.get("label", ""))
                    if name not in waiting:
                        waiting.append(name)
        if waiting:
            parts.append("waiting for " + ", ".join(waiting))
        failed = [p["name"] for p in plugins if p.get("status") == "failed"]
        if failed:
            parts.append(", ".join(failed) + (" failed to start" if len(failed) == 1 else " failed to start"))
        return " · ".join(parts)

    def candidates(self, plugin: dict, direction: str) -> list[tuple[str, list[Candidate]]]:
        """What the "+" of Takes from / Sends to offers, by group: everything that
        plays (Takes from) or everything that records (Sends to)."""
        pid = plugin["id"]
        pin, pout = paths.in_node(pid), paths.out_node(pid)
        endpoints = plugin["inputs"] if direction == "in" else plugin["outputs"]
        chosen = {ep_key(ep) for ep in endpoints}
        topo = self.topology()
        others = [p for p in self.state["plugins"] if p["id"] != pid]

        def cand(key, endpoint, label, sub, icon):
            if direction == "in":
                blocked = not key.startswith("app:") and topo.would_cycle(key, pin)
            else:
                blocked = topo.would_cycle(pout, key)
            return Candidate(key, endpoint, label, sub, icon, key in chosen, blocked and key not in chosen)

        def node(n, sub="", icon="plugin"):
            return cand(n["key"], {"node": n["name"], "label": n["label"]}, n["label"], sub, icon)

        def apps(kind):
            found = [n for n in nodes if n["kind"] == kind]
            for ep in endpoints:  # chosen apps that are not running now
                if kind in ep and f"{kind}:{ep[kind]}" not in self.nodes:
                    found.append({"key": f"{kind}:{ep[kind]}", "name": ep[kind], "label": ep[kind]})
            return [cand(n["key"], {kind: n["name"], "label": n["label"]}, n["label"], self._now_on(n, kind), "app")
                    for n in found]

        nodes = sorted(self.state["graph"]["nodes"], key=lambda n: n["label"].casefold())
        sinks = [n for n in nodes if n["kind"] == "sink"]
        if direction == "in":
            groups = [
                ("MICROPHONES", [node(n, icon="mic") for n in nodes if n["kind"] == "source"]),
                ("AUDIO OF AN OUTPUT", [node(n, "everything playing here", "speaker") for n in sinks]),
                ("APPS", apps("app")),
                ("OTHER PLUGINS", [cand(paths.out_node(p["id"]), {"node": paths.out_node(p["id"]), "label": p["name"]},
                                        p["name"], "output", "plugin") for p in others]),
                ("OTHER OUTPUTS", [node(n, self._now_on(n, "stream-out")) for n in nodes if n["kind"] == "stream-out"]),
            ]
        else:
            groups = [
                ("OUTPUTS", [node(n, icon="speaker") for n in sinks]),
                ("APPS", apps("rec")),
                ("OTHER PLUGINS", [cand(paths.in_node(p["id"]), {"node": paths.in_node(p["id"]), "label": p["name"]},
                                        p["name"], "input", "plugin") for p in others]),
                ("OTHER INPUTS",
                 [node(n, self._now_on(n, "stream-in")) for n in nodes if n["kind"] == "stream-in"]
                 + [node(n, "virtual microphone", "mic") for n in nodes if n["kind"] == "source" and n.get("inputs")]),
            ]
        return [(title, items) for title, items in groups if items]

    def _now_on(self, node: dict, kind: str) -> str:
        where = node.get("now_on")
        if where:
            verb = {"app": "now on", "rec": "records from", "stream-in": "records from"}.get(kind, "plays to")
            return f"{verb} {self.label(where)}"
        if node["key"] in self.nodes:
            return ""
        return "not running"
