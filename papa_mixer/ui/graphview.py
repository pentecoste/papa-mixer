"""The Graph tab: the audio as boxes and lines on a canvas, like a node editor,
at the level you think of it (see graphmodel): a plugin is one box, an app is one
box whatever streams it has, and Papa Mixer's hidden nodes do not show.

- Boxes go where you drag them, and stay there (graph.json). A box no one has
  put anywhere goes next to what it is connected to. Arrange puts them all back
  in columns.
- The wheel zooms (the touchpad: pinch, or Ctrl and scroll), dragging the empty
  canvas, or with the middle button anywhere, moves it; Fit shows everything.
- Dragging from a box's dot to another box connects them, when one of the two
  is a plugin (as the + of Takes from / Sends to would). From the right dot
  (out) to what it should play into, from the left dot (in) to what it should
  take from.
- A click selects a box or a line; Delete removes it: a plugin (after asking),
  a connection chosen in Papa Mixer. The other lines (made by the session
  manager, pavucontrol, qpwgraph) are thinner and are left alone. The right
  button offers the same, and a plugin's effects.
- Pointing at a box lights up where its audio comes from and where it goes; a
  selected box stays lit. A double click on a plugin opens its panel.
"""

from __future__ import annotations

import json
import math

import gi

gi.require_version("PangoCairo", "1.0")

from gi.repository import Gdk, GLib, Gtk, Pango, PangoCairo  # noqa: E402

from .. import paths  # noqa: E402
from ..config import write_atomic  # noqa: E402
from . import theme  # noqa: E402
from .graphmodel import GEdge, GNode, Picture, auto_positions, picture, place  # noqa: E402
from .model import ep_key  # noqa: E402
from .icons import _draw as draw_icon, _rounded  # noqa: E402
from .widgets import box, button, label, vbox  # noqa: E402

NODE_W, NODE_H = 228, 54
COL_GAP, ROW_GAP = 104, 16
VIA_H = 14       # the room a line skipping a column takes there, when arranging
PORT_R = 4.5
PORT_HIT = 11    # how near a dot a press starts a connection (canvas units)
DRAG_START = 5   # pixels before a press becomes a drag
GRID = 32
ZOOM_MIN, ZOOM_MAX = 0.25, 2.5
FIT_MARGIN = 40  # pixels around everything, on Fit

ICONS = {"source": "mic", "sink": "speaker", "app": "app", "rec": "app", "plugin": "plugin",
         "stream-in": "plugin", "stream-out": "plugin"}
HAS_IN = {"sink", "rec", "stream-in", "plugin"}
HAS_OUT = {"source", "sink", "app", "stream-out", "plugin"}


class GraphView(Gtk.Box):
    def __init__(self, win):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.win = win
        self.model = None
        self.pic = Picture()
        self.show_all = False
        self.stale = True
        self.pos: dict[str, tuple[float, float]] = {}   # node key -> top left, on the canvas
        self.order: list[str] = []                      # bottom to top: the last one moved is on top
        self.hover: str | None = None
        self.pinned: str | None = None                  # the selected box
        self.picked: tuple[str, str] | None = None      # the selected line
        self.hover_edge: GEdge | None = None
        # The drag going on: ("node", key, (x0, y0)) | ("link", key, "out" | "in") | ("pan", pan at the start)
        self.drag = None
        self.press: tuple[float, float] | None = None    # in the widget
        self.drag_at: tuple[float, float] | None = None  # on the canvas, while connecting
        self.last_click: tuple[str, int] | None = None
        self.pointer: tuple[float, float] | None = None  # in the widget, for zooming where it is

        saved = self._load()
        self.saved: dict[str, tuple[float, float]] = {k: tuple(v) for k, v in saved.get("nodes", {}).items()}
        view = saved.get("view")
        self.zoom = _clamp(float(view["zoom"])) if view else 1.0
        self.pan = (float(view["x"]), float(view["y"])) if view else (0.0, 0.0)
        self.fit_pending = not view
        self.save_view_id = 0

        bar = box(8, "subbar")
        bar.append(label("Drag a box to move it, from its dot to another box to connect them. "
                         "Select a box or a line and press Delete to remove it.", "hint", hexpand=True, wrap=True))
        everything = Gtk.CheckButton(label="Show what is not connected")
        everything.connect("toggled", lambda b: self._set_show_all(b.get_active()))
        everything.set_margin_end(6)
        bar.append(everything)
        bar.append(button("Arrange", on_click=self.arrange))
        bar.append(button("Fit", on_click=self.fit))
        zoom = box(0, "tabs")
        out = button("−", "btn", "tab", on_click=lambda: self.zoom_by(1 / 1.25))
        self.zoom_label = button("100%", "btn", "tab", on_click=lambda: self.zoom_by(1 / self.zoom))
        self.zoom_label.set_tooltip_text("Actual size")
        inn = button("+", "btn", "tab", on_click=lambda: self.zoom_by(1.25))
        out.set_tooltip_text("Zoom out (Ctrl −)")
        inn.set_tooltip_text("Zoom in (Ctrl +)")
        for b in (out, self.zoom_label, inn):
            zoom.append(b)
        bar.append(zoom)
        self.append(bar)

        overlay = Gtk.Overlay(vexpand=True, hexpand=True)
        self.area = Gtk.DrawingArea(hexpand=True, vexpand=True, focusable=True)
        self.area.set_draw_func(self._paint)
        self.area.set_has_tooltip(True)
        self.area.connect("query-tooltip", self._tooltip)
        motion = Gtk.EventControllerMotion()
        motion.connect("motion", self._on_motion)
        motion.connect("leave", self._on_leave)
        self.area.add_controller(motion)
        drag = Gtk.GestureDrag(button=0)
        drag.connect("drag-begin", self._on_drag_begin)
        drag.connect("drag-update", self._on_drag_update)
        drag.connect("drag-end", self._on_drag_end)
        self.area.add_controller(drag)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._on_key)
        self.area.add_controller(keys)
        context = Gtk.GestureClick(button=Gdk.BUTTON_SECONDARY)
        context.connect("pressed", self._on_context)
        self.area.add_controller(context)
        scroll = Gtk.EventControllerScroll(flags=Gtk.EventControllerScrollFlags.BOTH_AXES)
        scroll.connect("scroll", self._on_scroll)
        self.area.add_controller(scroll)
        pinch = Gtk.GestureZoom()
        pinch.connect("begin", lambda g, _s: setattr(self, "pinch_from", self.zoom))
        pinch.connect("scale-changed", self._on_pinch)
        self.area.add_controller(pinch)
        self.pinch_from = 1.0
        overlay.set_child(self.area)
        self.empty = label("Nothing is playing or recording, and there are no plugins yet.", "empty",
                           xalign=0.5, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        self.empty.set_can_target(False)
        self.empty.set_visible(False)
        overlay.add_overlay(self.empty)
        self.append(overlay)
        self.connect("map", lambda *_: self.refresh())
        self._show_zoom()

    # ------------------------------------------------------------------ state

    def update(self, model) -> None:
        self.model = model
        self.stale = True
        if self.get_mapped():
            self.refresh()

    def refresh(self) -> None:
        if not self.stale or self.model is None:
            return
        self.stale = False
        self.pic = picture(self.model, self.show_all, self.win.tech)
        if self.pinned not in self.pic.nodes:
            self.pinned = None
        if self.hover not in self.pic.nodes:
            self.hover = None
        if self.picked and not self.pic.edge(*self.picked):
            self.picked = None
        self.hover_edge = None
        if self.drag and self.drag[0] in ("node", "link") and self.drag[1] not in self.pic.nodes:
            self.drag = None
        auto = auto_positions(self.pic, NODE_W, NODE_H, COL_GAP, ROW_GAP, VIA_H)
        moving = self.pos.get(self.drag[1]) if self.drag and self.drag[0] == "node" else None
        self.pos = place(self.pic, self.saved, auto, NODE_W, NODE_H, COL_GAP, ROW_GAP)
        if moving:
            self.pos[self.drag[1]] = moving
        # A box stays where it is shown first, whatever gets connected to it later.
        for k, p in self.pos.items():
            self.saved.setdefault(k, p)
        self.order = [k for k in self.order if k in self.pic.nodes] + \
                     [k for k in self.pic.nodes if k not in self.order]
        self.empty.set_visible(not self.pic.nodes)
        self.area.queue_draw()

    def _set_show_all(self, on: bool) -> None:
        self.show_all = on
        self.stale = True
        self.refresh()

    def arrange(self) -> None:
        """Every box back in columns, as at first."""
        before = dict(self.saved)
        self.saved = {}
        self.stale = True
        self.refresh()
        self.saved.update(self.pos)
        self._save()
        self.fit()

        def undo():
            self.saved = before
            self._save()
            self.stale = True
            self.refresh()
            self.fit()

        self.win.toast("Boxes arranged in columns.", [("Undo", undo)])

    # ------------------------------------------------------------- saving

    @staticmethod
    def _load() -> dict:
        try:
            data = json.loads(paths.GRAPH_FILE.read_text())
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self) -> None:
        self.save_view_id = 0
        data = {"nodes": {k: [round(x, 1), round(y, 1)] for k, (x, y) in sorted(self.saved.items())},
                "view": {"zoom": round(self.zoom, 4), "x": round(self.pan[0], 1), "y": round(self.pan[1], 1)}}
        try:
            write_atomic(paths.GRAPH_FILE, json.dumps(data, indent=1) + "\n")
        except OSError:
            pass
        return False

    def _save_view_later(self) -> None:
        if self.save_view_id:
            GLib.source_remove(self.save_view_id)
        self.save_view_id = GLib.timeout_add(600, self._save)

    # ---------------------------------------------------------------- view

    def to_canvas(self, x: float, y: float) -> tuple[float, float]:
        return (x - self.pan[0]) / self.zoom, (y - self.pan[1]) / self.zoom

    def to_widget(self, x: float, y: float) -> tuple[float, float]:
        return x * self.zoom + self.pan[0], y * self.zoom + self.pan[1]

    def zoom_by(self, factor: float, at: tuple[float, float] | None = None) -> None:
        """Zoom keeping the point at (in the widget; the middle if None) where it is."""
        if at is None:
            at = (self.area.get_width() / 2, self.area.get_height() / 2)
        cx, cy = self.to_canvas(*at)
        self.zoom = _clamp(self.zoom * factor)
        self.pan = (at[0] - cx * self.zoom, at[1] - cy * self.zoom)
        self._view_changed()

    def fit(self) -> None:
        """Zoom and move so that every box shows (not larger than actual size)."""
        width, height = self.area.get_width(), self.area.get_height()
        if not self.pos or width <= 1 or height <= 1:
            self.fit_pending = True
            return
        self.fit_pending = False
        x0 = min(x for x, _ in self.pos.values()) - PORT_R
        y0 = min(y for _, y in self.pos.values())
        x1 = max(x for x, _ in self.pos.values()) + NODE_W + PORT_R
        y1 = max(y for _, y in self.pos.values()) + NODE_H
        self.zoom = _clamp(min(1.0, (width - 2 * FIT_MARGIN) / (x1 - x0), (height - 2 * FIT_MARGIN) / (y1 - y0)))
        self.pan = (width / 2 - (x0 + x1) / 2 * self.zoom, height / 2 - (y0 + y1) / 2 * self.zoom)
        self._view_changed()

    def _view_changed(self) -> None:
        self._show_zoom()
        self._save_view_later()
        self.area.queue_draw()

    def _show_zoom(self) -> None:
        self.zoom_label.set_label(f"{round(self.zoom * 100)}%")

    def key(self, keyval: int) -> bool:
        """Ctrl and a key, while the tab shows."""
        if keyval in (Gdk.KEY_plus, Gdk.KEY_equal, Gdk.KEY_KP_Add):
            self.zoom_by(1.25)
        elif keyval in (Gdk.KEY_minus, Gdk.KEY_KP_Subtract):
            self.zoom_by(1 / 1.25)
        elif keyval in (Gdk.KEY_0, Gdk.KEY_KP_0):
            self.fit()
        else:
            return False
        return True

    # ------------------------------------------------------------- geometry (on the canvas)

    def _rect(self, key: str) -> tuple[float, float, float, float]:
        x, y = self.pos[key]
        return x, y, NODE_W, NODE_H

    def _node_at(self, x: float, y: float) -> GNode | None:
        for k in reversed(self.order):
            rx, ry, w, h = self._rect(k)
            if rx - PORT_R <= x <= rx + w + PORT_R and ry <= y <= ry + h:
                return self.pic.nodes[k]
        return None

    def _port_at(self, x: float, y: float) -> tuple[GNode, str] | None:
        reach = max(PORT_HIT, 8 / self.zoom)
        for k in reversed(self.order):
            n = self.pic.nodes[k]
            rx, ry, w, h = self._rect(k)
            for side, px in (("out", rx + w), ("in", rx)):
                if (n.kind in HAS_OUT if side == "out" else n.kind in HAS_IN) and \
                        math.hypot(x - px, y - (ry + h / 2)) <= reach:
                    return n, side
        return None

    @staticmethod
    def _curve(a: tuple[float, float], b: tuple[float, float]) -> tuple[tuple[float, float], ...]:
        """From an out dot to an in dot: leaving right, arriving from the left."""
        pull = max(60.0, abs(b[0] - a[0]) / 2, abs(b[1] - a[1]) / 3 if b[0] < a[0] else 0)
        return a, (a[0] + pull, a[1]), (b[0] - pull, b[1]), b

    def _edge_curve(self, e: GEdge):
        sx, sy, w, h = self._rect(e.src)
        dx, dy, _, _ = self._rect(e.dst)
        return self._curve((sx + w, sy + h / 2), (dx, dy + h / 2))

    def _edge_at(self, x: float, y: float) -> GEdge | None:
        best, best_d = None, max(6.0, 7 / self.zoom)
        for e in self.pic.edges:
            if e.src not in self.pos or e.dst not in self.pos:
                continue
            p0, p1, p2, p3 = self._edge_curve(e)
            for i in range(33):
                t = i / 32
                u = 1 - t
                px = u ** 3 * p0[0] + 3 * u * u * t * p1[0] + 3 * u * t * t * p2[0] + t ** 3 * p3[0]
                py = u ** 3 * p0[1] + 3 * u * u * t * p1[1] + 3 * u * t * t * p2[1] + t ** 3 * p3[1]
                d = math.hypot(px - x, py - y)
                if d < best_d:
                    best, best_d = e, d
        return best

    # ---------------------------------------------------------------- input

    def _on_motion(self, _ctl, x, y) -> None:
        self.pointer = (x, y)
        if self.drag:
            return
        cx, cy = self.to_canvas(x, y)
        port = self._port_at(cx, cy)
        node = port[0] if port else self._node_at(cx, cy)
        edge = None if node else self._edge_at(cx, cy)
        key = node.key if node else None
        cursor = "crosshair" if port else "grab" if node else "pointer" if edge and edge.owner else None
        self.area.set_cursor(Gdk.Cursor.new_from_name(cursor) if cursor else None)
        if key != self.hover or edge is not self.hover_edge:
            self.hover, self.hover_edge = key, edge
            self.area.queue_draw()

    def _on_leave(self, _ctl) -> None:
        self.pointer = None
        if self.hover or self.hover_edge:
            self.hover, self.hover_edge = None, None
            self.area.queue_draw()

    def _on_drag_begin(self, gesture, x, y) -> None:
        self.area.grab_focus()
        self.press = (x, y)
        self.drag_at = None
        cx, cy = self.to_canvas(x, y)
        if gesture.get_current_button() == Gdk.BUTTON_MIDDLE:
            self.drag = ("pan", self.pan)
            return
        if gesture.get_current_button() != Gdk.BUTTON_PRIMARY:
            self.drag, self.press = None, None
            return
        port = self._port_at(cx, cy)
        node = self._node_at(cx, cy)
        if port:
            self.drag = ("link", port[0].key, port[1])
        elif node:
            self.drag = ("node", node.key, self.pos[node.key])
            self.order.remove(node.key)
            self.order.append(node.key)
        elif self._edge_at(cx, cy):
            self.drag = None  # a click on a line
        else:
            self.drag = ("pan", self.pan)

    def _on_drag_update(self, _gesture, dx, dy) -> None:
        if not self.press or not self.drag:
            return
        moved = math.hypot(dx, dy) >= DRAG_START
        kind = self.drag[0]
        if kind == "pan":
            x0, y0 = self.drag[1]
            self.pan = (x0 + dx, y0 + dy)
            if moved:
                self.area.set_cursor(Gdk.Cursor.new_from_name("grabbing"))
            self.area.queue_draw()
        elif kind == "node" and (moved or self.drag_at):
            x0, y0 = self.drag[2]
            self.drag_at = (dx, dy)  # moving: no longer a click
            self.pos[self.drag[1]] = (x0 + dx / self.zoom, y0 + dy / self.zoom)
            self.area.set_cursor(Gdk.Cursor.new_from_name("grabbing"))
            self.area.queue_draw()
        elif kind == "link" and (moved or self.drag_at):
            self.drag_at = self.to_canvas(self.press[0] + dx, self.press[1] + dy)
            port = self._port_at(*self.drag_at)
            target = port[0] if port else self._node_at(*self.drag_at)
            self.hover = target.key if target else None
            self.area.queue_draw()

    def _on_drag_end(self, _gesture, dx, dy) -> None:
        start, drag, dragged = self.press, self.drag, self.drag_at is not None or math.hypot(dx, dy) >= DRAG_START
        self.press, self.drag, self.drag_at = None, None, None
        if not start:
            return
        self.area.set_cursor(None)
        if drag and drag[0] == "pan" and dragged:
            self._save_view_later()
            return
        if drag and drag[0] == "node" and dragged:
            self.saved[drag[1]] = self.pos[drag[1]]
            self._save()
            return
        if drag and drag[0] == "link" and dragged:
            end = self.to_canvas(start[0] + dx, start[1] + dy)
            port = self._port_at(*end)
            target = port[0] if port else self._node_at(*end)
            source = self.pic.nodes.get(drag[1])
            if target and source and target.key != source.key:
                if drag[2] == "out":
                    self._connect(source, target)
                else:
                    self._connect(target, source)
            self.area.queue_draw()
            return
        self._click(*start)

    def _click(self, x: float, y: float) -> None:
        cx, cy = self.to_canvas(x, y)
        node = self._node_at(cx, cy)
        if node:
            now = GLib.get_monotonic_time()
            double = Gtk.Settings.get_default().get_property("gtk-double-click-time") * 1000
            if self.last_click and self.last_click[0] == node.key and now - self.last_click[1] <= double:
                self.last_click = None
                if node.kind == "plugin":
                    self.win.open_panel(node.plugin["id"])
                self.pinned = node.key
            else:
                self.last_click = (node.key, now)
                self.pinned = None if self.pinned == node.key else node.key
            self.picked = None
            self.area.queue_draw()
            return
        self.last_click = None
        edge = self._edge_at(cx, cy)
        picked = (edge.src, edge.dst) if edge else None
        self.picked = None if picked == self.picked else picked
        self.pinned = None
        self.area.queue_draw()

    def _on_key(self, _ctl, keyval, _code, state) -> bool:
        if keyval in (Gdk.KEY_Delete, Gdk.KEY_KP_Delete, Gdk.KEY_BackSpace):
            self.remove_selected()
            return True
        if keyval == Gdk.KEY_Escape and (self.pinned or self.picked):
            self.pinned = self.picked = None
            self.area.queue_draw()
            return True
        return False

    def remove_selected(self) -> None:
        """Delete: the selected line disconnected, the selected plugin deleted (after asking)."""
        if self.picked:
            edge = self.pic.edge(*self.picked)
            if edge:
                self._disconnect(edge)
            return
        node = self.pic.nodes.get(self.pinned) if self.pinned else None
        if not node:
            self.win.toast("Select a plugin or a line first.")
        elif node.kind == "plugin":
            self._confirm_delete(node)
        elif node.waiting:
            # Only there because plugins wait for it: they stop waiting.
            for e in [e for e in self.pic.edges if e.owner and node.key in (e.src, e.dst)]:
                self.win.disconnect(e.owner[0], e.owner[1], e.owner[2])
            self.pinned = None
        else:
            self.win.toast(f"{node.label} is not Papa Mixer's to remove: select one of its lines to disconnect it.")

    def _disconnect(self, edge: GEdge) -> None:
        a, b = self.pic.nodes[edge.src], self.pic.nodes[edge.dst]
        if not edge.owner:
            self.win.toast(f"{a.label} → {b.label} was not made in Papa Mixer (the session manager, "
                           "pavucontrol or qpwgraph did): it is left as it is.")
            return
        self.picked = None
        pid, direction, ep = edge.owner
        self.win.disconnect(pid, direction, ep)

    def _on_scroll(self, ctl, dx, dy) -> bool:
        at = self.pointer
        ctrl = bool(ctl.get_current_event_state() & Gdk.ModifierType.CONTROL_MASK)
        if ctl.get_unit() == Gdk.ScrollUnit.WHEEL:
            if ctrl or dx == 0:
                self.zoom_by(1.15 ** -dy, at)
            else:
                self.pan = (self.pan[0] - dx * 40, self.pan[1])
                self._view_changed()
        elif ctrl:
            self.zoom_by(math.exp(-dy * 0.01), at)
        else:  # a touchpad: two fingers move the canvas
            self.pan = (self.pan[0] - dx, self.pan[1] - dy)
            self._view_changed()
        return True

    def _on_pinch(self, gesture, scale) -> None:
        ok, x, y = gesture.get_bounding_box_center()
        target = _clamp(self.pinch_from * scale)
        self.zoom_by(target / self.zoom, (x, y) if ok else None)

    def _connect(self, a: GNode, b: GNode) -> None:
        """a plays into b: a plugin connection, chosen as in the picker."""
        if b.kind == "plugin":
            plugin, direction = b.plugin, "in"
            key = paths.out_node(a.plugin["id"]) if a.kind == "plugin" else a.key
        elif a.kind == "plugin":
            plugin, direction = a.plugin, "out"
            key = b.key
        else:
            self.win.toast("Papa Mixer connects things to and from its plugins: drag to a plugin, or from one.")
            return
        groups = self.model.candidates(plugin, direction)
        cand = next((c for _, items in groups for c in items if c.key == key), None)
        if cand is None:
            self.win.toast(f"{a.label} can't play into {b.label}.")
        elif cand.selected:
            self.win.toast(f"{a.label} already plays into {b.label}.")
        elif cand.blocked:
            self.win.toast("That connection would feed the audio back into itself.")
        else:
            self.win.connect_endpoint(plugin, direction, cand)

    def _on_context(self, gesture, _n, x, y) -> None:
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        self.area.grab_focus()
        cx, cy = self.to_canvas(x, y)
        node = self._node_at(cx, cy)
        if node:
            self.pinned, self.picked = node.key, None
            self.area.queue_draw()
            if node.kind == "plugin":
                pid = node.plugin["id"]
                self._menu(x, y, [("Effects…", lambda: self.win.open_panel(pid), ()),
                                  ("Delete plugin…", lambda: self._confirm_delete(node), ("danger",))])
            elif node.waiting:
                self._menu(x, y, [(f"Stop waiting for {node.label}", self.remove_selected, ())])
            return
        edge = self._edge_at(cx, cy)
        if edge:
            self.picked, self.pinned = (edge.src, edge.dst), None
            self.area.queue_draw()
            if edge.owner:
                a, b = self.pic.nodes[edge.src], self.pic.nodes[edge.dst]
                self._menu(x, y, [(f"Disconnect {a.label} → {b.label}", lambda: self._disconnect(edge), ())])
            else:
                self._disconnect(edge)  # says why it is left alone

    def _popover(self, x: float, y: float) -> Gtk.Popover:
        pop = Gtk.Popover(has_arrow=True)
        pop.add_css_class("papa")
        pop.set_parent(self.area)
        rect = Gdk.Rectangle()
        rect.x, rect.y, rect.width, rect.height = int(x), int(y), 1, 1
        pop.set_pointing_to(rect)
        pop.connect("closed", lambda p: (p.unparent(), self.area.grab_focus()))
        return pop

    def _menu(self, x: float, y: float, items) -> None:
        pop = self._popover(x, y)
        column = vbox(0)
        for text, fn, classes in items:
            b = Gtk.Button(label=text)
            b.add_css_class("menu-item")
            for c in classes:
                b.add_css_class(c)

            def go(_b, fn=fn):
                pop.popdown()
                fn()

            b.connect("clicked", go)
            column.append(b)
        pop.set_child(column)
        pop.popup()

    def _confirm_delete(self, node: GNode) -> None:
        plugin = node.plugin
        pid = plugin["id"]
        x, y, w, h = self._rect(node.key)
        sx, sy = self.to_widget(x + w / 2, y + h)
        pop = self._popover(sx, sy)
        pop.set_position(Gtk.PositionType.BOTTOM)
        column = vbox(10)
        for side in ("top", "bottom", "start", "end"):
            getattr(column, f"set_margin_{side}")(6)
        column.append(label(f"Delete {plugin['name']}? Its effects go with it.", wrap=True))
        mine = {paths.in_node(pid), paths.out_node(pid)}
        deps = [p["name"] for p in self.model.state["plugins"]
                if p["id"] != pid and any(ep_key(ep) in mine for ep in p["inputs"] + p["outputs"])]
        if deps:
            verb = "loses" if len(deps) == 1 else "lose"
            column.append(label(f"{', '.join(deps)} {verb} the connection with this plugin.", "hint", wrap=True))
        row = box(8)

        def delete():
            pop.popdown()

            def done(ok, result):
                self.win.toast(f"{plugin['name']} deleted." if ok else str(result))

            self.pinned = None
            self.win.request("delete", done, plugin=pid)

        yes = button("Delete", "btn", "danger-solid", on_click=delete)
        row.append(yes)
        row.append(button("Cancel", on_click=pop.popdown))
        column.append(row)
        column.set_size_request(260, -1)
        pop.set_child(column)
        pop.popup()
        yes.grab_focus()  # Enter deletes, Escape does not

    def _tooltip(self, _area, x, y, _keyboard, tooltip) -> bool:
        if self.drag:
            return False
        cx, cy = self.to_canvas(x, y)
        port = self._port_at(cx, cy)
        if port:
            n, side = port
            tooltip.set_text(f"Drag to what {n.label} should play into" if side == "out"
                             else f"Drag to what {n.label} should take from")
            return True
        node = self._node_at(cx, cy)
        if node:
            if node.kind == "plugin":
                tooltip.set_text(f"{node.label}: double-click for its effects")
            elif node.waiting:
                tooltip.set_text(f"{node.label} is not running: it will be connected when it is")
            else:
                return False
            return True
        edge = self._edge_at(cx, cy)
        if not edge:
            return False
        a, b = self.pic.nodes[edge.src].label, self.pic.nodes[edge.dst].label
        if edge.owner and not edge.live:
            tooltip.set_text(f"{a} → {b}: waiting for both ends to be there")
        elif edge.owner:
            tooltip.set_text(f"{a} → {b}: select it and press Delete to disconnect")
        else:
            tooltip.set_text(f"{a} → {b}: made outside Papa Mixer")
        return True

    # ---------------------------------------------------------------- paint

    def _paint(self, _area, cr, width, height) -> None:
        if self.stale:
            return
        if self.fit_pending and self.pos:
            self.fit()
        pal = self.win.palette()
        self._paint_grid(cr, pal, width, height)
        cr.translate(*self.pan)
        cr.scale(self.zoom, self.zoom)

        linking = self.drag and self.drag[0] == "link" and self.drag_at
        focus = self.pinned or (None if self.picked else self.hover)
        lit_nodes, lit_edges = self.pic.related(focus) if focus and not linking else (None, None)
        if self.picked and not linking:
            lit_nodes, lit_edges = set(self.picked), {self.picked}
        # The selected line last, over the others.
        for e in sorted(self.pic.edges, key=lambda e: (e.src, e.dst) == self.picked):
            if e.src in self.pos and e.dst in self.pos:
                self._paint_edge(cr, pal, e, lit_edges is None or (e.src, e.dst) in lit_edges)
        for k in self.order:
            self._paint_node(cr, pal, self.pic.nodes[k], lit_nodes is None or k in lit_nodes, k == focus)

        if linking:
            key, side = self.drag[1], self.drag[2]
            x, y, w, h = self._rect(key)
            dot = (x + w, y + h / 2) if side == "out" else (x, y + h / 2)
            a, b = (dot, self.drag_at) if side == "out" else (self.drag_at, dot)
            cr.set_source_rgba(*theme.rgba(pal["accent"]))
            cr.set_line_width(2 / max(self.zoom, 0.6))
            cr.set_dash([5, 4])
            cr.move_to(*a)
            cr.curve_to(*self._curve(a, b)[1], *self._curve(a, b)[2], *b)
            cr.stroke()
            cr.set_dash([])

    def _paint_grid(self, cr, pal, width, height) -> None:
        step = GRID * self.zoom
        while step < 12:
            step *= 4
        cr.set_source_rgba(*theme.rgba(pal["line"], 0.55))
        cr.set_line_width(1)
        x = self.pan[0] % step
        while x < width:
            cr.move_to(round(x) + 0.5, 0)
            cr.line_to(round(x) + 0.5, height)
            x += step
        y = self.pan[1] % step
        while y < height:
            cr.move_to(0, round(y) + 0.5)
            cr.line_to(width, round(y) + 0.5)
            y += step
        cr.stroke()

    def _paint_edge(self, cr, pal, e: GEdge, lit: bool) -> None:
        ours = e.owner is not None
        color = pal["accent"] if ours else pal["line_strong"]
        alpha = 1.0 if lit else 0.15
        width = 2.2 if ours else 1.4
        if e is self.hover_edge:
            width += 1.5
        p0, p1, p2, p3 = self._edge_curve(e)
        if (e.src, e.dst) == self.picked:
            cr.set_source_rgba(*theme.rgba(color, 0.28))  # a halo: selected
            cr.set_line_width(width + 7)
            cr.move_to(*p0)
            cr.curve_to(*p1, *p2, *p3)
            cr.stroke()
        cr.set_source_rgba(*theme.rgba(color, alpha))
        cr.set_line_width(max(width, 1 / self.zoom))
        cr.set_dash([6, 5] if not e.live else [])
        cr.move_to(*p0)
        cr.curve_to(*p1, *p2, *p3)
        cr.stroke()
        cr.set_dash([])

    def _paint_node(self, cr, pal, n: GNode, lit: bool, focused: bool) -> None:
        x, y, w, h = self._rect(n.key)
        alpha = 1.0 if lit else 0.3
        plugin = n.kind == "plugin"
        linking = self.drag and self.drag[0] == "link"
        target = linking and self.hover == n.key and n.key != self.drag[1]

        _rounded(cr, x, y, w, h, 9)
        cr.set_source_rgba(*theme.rgba(pal["accent_soft"] if target else pal["chip"] if n.waiting else pal["card"],
                                       alpha))
        cr.fill_preserve()
        border = pal["accent"] if plugin or focused or target else pal["line_strong"] if self.hover == n.key \
            else pal["line"]
        cr.set_source_rgba(*theme.rgba(border, alpha))
        cr.set_line_width(1.8 if plugin or focused else 1.0)
        cr.set_dash([4, 3] if n.waiting else [])
        cr.stroke()
        cr.set_dash([])

        # Dots: where lines come in (left) and go out (right).
        for side, on in ((x, n.kind in HAS_IN), (x + w, n.kind in HAS_OUT)):
            if on:
                cr.arc(side, y + h / 2, PORT_R, 0, 2 * math.pi)
                cr.set_source_rgba(*theme.rgba(pal["card"], alpha))
                cr.fill_preserve()
                cr.set_source_rgba(*theme.rgba(pal["accent"] if plugin else pal["line_strong"], alpha))
                cr.set_line_width(1.4)
                cr.stroke()

        # Icon
        cr.save()
        cr.translate(x + 12, y + h / 2 - 9)
        cr.scale(18 / 16, 18 / 16)
        cr.set_source_rgba(*theme.rgba(pal["accent"] if plugin else pal["muted"], alpha))
        cr.set_line_width(1.5)
        cr.set_line_cap(1)
        cr.set_line_join(1)
        draw_icon(cr, "wait" if n.waiting else ICONS.get(n.kind, "plugin"))
        cr.stroke()
        cr.restore()

        # Status light of a plugin
        text_right = x + w - 12
        if plugin:
            status = n.plugin.get("status")
            led = (pal["danger"] if status == "failed" else pal["line_strong"] if status == "starting"
                   else pal["faint"] if n.plugin.get("bypass") else pal["accent"])
            cr.arc(x + w - 16, y + 15, 4, 0, 2 * math.pi)
            cr.set_source_rgba(*theme.rgba(led, alpha))
            cr.fill()
            text_right -= 14

        tx = x + 40
        self._text(cr, n.label, tx, y + 9, text_right - tx, 13.5, Pango.Weight.BOLD if plugin else Pango.Weight.SEMIBOLD,
                   theme.rgba(pal["fg"], alpha), theme.DISPLAY if plugin else theme.BODY)
        sub_color = pal["danger"] if plugin and n.plugin.get("status") == "failed" else pal["muted"]
        self._text(cr, n.sub, tx, y + 29, x + w - 12 - tx, 12, Pango.Weight.NORMAL, theme.rgba(sub_color, alpha),
                   theme.MONO if self.win.tech and not n.waiting and n.kind not in ("app", "rec") else theme.BODY)

    @staticmethod
    def _text(cr, text, x, y, width, size_px, weight, rgba, families) -> None:
        layout = PangoCairo.create_layout(cr)
        desc = Pango.FontDescription()
        desc.set_family(families.replace('"', "").replace(", ", ","))
        desc.set_weight(weight)
        desc.set_absolute_size(size_px * Pango.SCALE)
        layout.set_font_description(desc)
        layout.set_width(int(max(10, width) * Pango.SCALE))
        layout.set_ellipsize(Pango.EllipsizeMode.END)
        layout.set_text(text, -1)
        cr.move_to(x, y)
        cr.set_source_rgba(*rgba)
        PangoCairo.show_layout(cr, layout)


def _clamp(zoom: float) -> float:
    return min(ZOOM_MAX, max(ZOOM_MIN, zoom))
