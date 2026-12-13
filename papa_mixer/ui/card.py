"""One plugin in the main list: name, switch, connections, volumes, level."""

from __future__ import annotations

import json
import time

from gi.repository import Gdk, GLib, GObject, Gtk

from .. import paths
from .icons import Icon, icon_button
from .model import Candidate, ep_app, ep_key
from .widgets import Meter, box, button, chip_icon, clear, label, vbox, volume_text


class PluginCard(Gtk.Box):
    def __init__(self, win, plugin: dict):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.add_css_class("card")
        self.win = win
        self.pid = plugin["id"]
        self.plugin = plugin
        self.signature = None
        self.touched: dict[str, float] = {}
        self.pending: dict[str, int] = {}
        self.updating = False

        head = box(spacing=10)
        self.led = Gtk.Box(valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER)
        self.led.add_css_class("led")
        self.name_button = button("", "name", on_click=lambda: win.open_panel(self.pid))
        self.summary = label(ellipsize=True)
        self.summary_button = Gtk.Button(child=self.summary, hexpand=True)
        self.summary_button.add_css_class("chain-sum")
        self.summary_button.connect("clicked", lambda *_: win.open_panel(self.pid))
        self.mute_icon = Icon("speaker", 16)
        self.mute = Gtk.ToggleButton(child=self.mute_icon, valign=Gtk.Align.CENTER)
        self.mute.add_css_class("icon-btn")
        self.mute.add_css_class("mute")
        self.mute.connect("toggled", self._on_mute)
        self.switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        self.switch.connect("notify::active", self._on_switch)
        self.switch_label = label("", "sw-label")
        self.switch_label.set_width_chars(6)
        for w in (self.led, self.name_button, self.summary_button, self.mute, self.switch, self.switch_label):
            head.append(w)
        self.append(head)

        self.flows = {}
        self.adds = {}
        for direction, title in (("in", "TAKES FROM"), ("out", "SENDS TO")):
            row = box(spacing=8)
            lab = label(title, "row-label")
            lab.set_size_request(84, -1)
            lab.set_valign(Gtk.Align.START)
            lab.set_margin_top(5)
            flow = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, max_children_per_line=40, min_children_per_line=1,
                               column_spacing=6, row_spacing=6, homogeneous=False, hexpand=True,
                               valign=Gtk.Align.START, activate_on_single_click=False)
            flow.add_css_class("chips")
            add = Gtk.Button(label="+", valign=Gtk.Align.START, halign=Gtk.Align.START)
            add.add_css_class("add")
            add.set_tooltip_text("Take audio from…" if direction == "in" else "Send audio to…")
            add.connect("clicked", lambda b, d=direction: win.open_picker(self.pid, d, b))
            row.append(lab)
            row.append(flow)
            # A chip dragged here from another plugin is added to this one too.
            drop = Gtk.DropTarget.new(GObject.TYPE_STRING, Gdk.DragAction.COPY)
            drop.set_preload(True)
            drop.connect("enter", self._on_drag_over, direction, row)
            drop.connect("motion", self._on_drag_over, direction, row)
            drop.connect("leave", lambda _d, r=row: r.remove_css_class("drop-ok"))
            drop.connect("drop", self._on_drop, direction, row)
            row.add_controller(drop)
            self.append(row)
            self.flows[direction] = flow
            self.adds[direction] = add

        faders = box(20, "faders")
        self.scales = {}
        self.values = {}
        for key, title in (("volume_in", "Input"), ("volume_out", "Output")):
            f = box(spacing=10, hexpand=True)
            lab = label(title, "f-label")
            lab.set_size_request(48, -1)
            scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 150, 1)
            scale.set_draw_value(False)
            scale.set_hexpand(True)
            scale.update_property([Gtk.AccessibleProperty.LABEL], [f"{title} volume"])
            scale.connect("value-changed", self._on_volume, key)
            value = label("", "f-val", key, xalign=1)
            value.set_width_chars(15)
            f.append(lab)
            f.append(scale)
            f.append(value)
            faders.append(f)
            self.scales[key] = scale
            self.values[key] = value
        self.meter = Meter(win.palette)
        self.meter_text = label("Level")
        self.meter_button = Gtk.Button(valign=Gtk.Align.CENTER)
        self.meter_button.add_css_class("meter-btn")
        self.meter_button.connect("clicked", lambda *_: win.toggle_meter(self.pid))
        faders.append(self.meter_button)
        self.append(faders)

        self.update(plugin, win.model)

    # ------------------------------------------------------------------ state

    def update(self, plugin: dict, model) -> None:
        self.plugin = plugin
        status = plugin.get("status", "starting")
        for cls, on in (("is-bypass", plugin["bypass"]), ("is-starting", status == "starting"),
                        ("is-failed", status == "failed"), ("is-muted", plugin.get("mute", False))):
            (self.add_css_class if on else self.remove_css_class)(cls)
        self.name_button.set_label(plugin["name"])
        text = plugin.get("status_text", "")
        if status == "failed":
            self.summary.set_label(text or f"Couldn't start. Details: journalctl --user -u papa-mixer-plugin@{self.pid}")
            self.summary.add_css_class("failed-text")
        elif text:
            self.summary.set_label(f"{text} ›")
            self.summary.remove_css_class("failed-text")
        else:
            self.summary.set_label(f"{plugin['summary']} ›")
            self.summary.remove_css_class("failed-text")
        self.summary_button.set_tooltip_text(plugin["summary"])

        self.updating = True
        muted = plugin.get("mute", False)
        self.mute.set_active(muted)
        self.mute_icon.set_icon("mute" if muted else "speaker")
        self.mute.set_tooltip_text("Unmute: let the audio out again" if muted else "Mute: nothing comes out of this plugin")
        self.switch.set_active(not plugin["bypass"])
        self.switch_label.set_label("Bypass" if plugin["bypass"] else "Active")
        now = time.monotonic()
        for key, scale in self.scales.items():
            if self.touched.get(key, 0) < now:
                scale.set_value(plugin[key])
                self.values[key].set_label(volume_text(plugin[key]))
        if muted:
            self.values["volume_out"].set_label("muted")
        self.updating = False

        signature = (self.win.tech, tuple(
            (d, ep_key(ep), model.online(ep_key(ep)), model.label(ep_key(ep), ep.get("label", "")), model.kind(ep_key(ep)))
            for d in ("in", "out") for ep in plugin["inputs" if d == "in" else "outputs"]))
        if signature != self.signature:
            self.signature = signature
            for direction in ("in", "out"):
                self._fill(direction, plugin["inputs" if direction == "in" else "outputs"], model)

        metering = self.pid in self.win.meters
        if metering and status == "running":
            self.meter_button.set_child(self.meter)
            self.meter_button.set_tooltip_text("Hide the level")
            self.meter.start(self.pid, plugin["name"])
        else:
            self.meter.stop()
            self.meter_button.set_child(self.meter_text)
            self.meter_button.set_tooltip_text("Show the output level")

    def _fill(self, direction: str, endpoints: list[dict], model) -> None:
        flow = self.flows[direction]
        add = self.adds[direction]
        holder = add.get_parent()  # the FlowBoxChild wrapping the "+" button
        if isinstance(holder, Gtk.FlowBoxChild):
            holder.set_child(None)
        clear(flow)
        for ep in endpoints:
            flow.append(self._chip(ep, direction, model))
        if not endpoints:
            flow.append(label("nothing", "none"))
        flow.append(add)
        child = flow.get_first_child()
        while child:
            child.set_focusable(False)
            child = child.get_next_sibling()

    def _chip(self, ep: dict, direction: str, model) -> Gtk.Widget:
        key = ep_key(ep)
        kind = model.kind(key) or ("app" if ep_app(ep) else "")
        online = model.online(key)
        chip = box(6, "chip", halign=Gtk.Align.START)
        if not online:
            chip.add_css_class("wait")
        chip.append(chip_icon(kind, online))
        name = model.label(key, ep.get("label", ""))
        if self.win.tech:
            text = label(ep_app(ep) or key, "mono", ellipsize=True)
        else:
            text = label(f"Audio of {name}" if direction == "in" and kind == "sink" else name, ellipsize=True)
        text.set_max_width_chars(42)
        chip.append(text)
        if not online:
            chip.append(label("· not running" if ep_app(ep) else "· waiting", "note"))
        remove = icon_button("close", f"Remove {name}", "chip-x", size=11)
        remove.connect("clicked", lambda *_: self.win.disconnect(self.pid, direction, ep))
        chip.append(remove)
        chip.set_tooltip_text("Click for options. Drag onto another plugin to add it there too")
        click = Gtk.GestureClick()
        click.connect("released", lambda *_: self._chip_menu(chip, ep, direction, name))
        chip.add_controller(click)
        drag = Gtk.DragSource(actions=Gdk.DragAction.COPY)
        payload = json.dumps({"from": self.pid, "direction": direction, "endpoint": ep})
        drag.connect("prepare", lambda *_: Gdk.ContentProvider.new_for_value(payload))
        drag.connect("drag-begin", lambda source, _drag: source.set_icon(Gtk.WidgetPaintable.new(chip), 16, 12))
        chip.add_controller(drag)
        return chip

    def _chip_menu(self, chip: Gtk.Widget, ep: dict, direction: str, name: str) -> None:
        plugin = self.win.model.plugin(self.pid)
        if not plugin:
            return
        pop = Gtk.Popover(has_arrow=False)
        pop.add_css_class("papa")
        pop.set_parent(chip)
        pop.connect("closed", lambda p: GLib.idle_add(p.unparent))
        content = vbox(4)
        content.set_margin_start(6)
        content.set_margin_end(6)
        content.set_margin_top(4)
        content.set_margin_bottom(4)
        key = ep_key(ep)
        model = self.win.model

        def isolate(keys=None):
            pop.popdown()
            self.win.isolate(self.pid, direction, ep, keys)

        def allow(keys=None):
            pop.popdown()
            self.win.request("allow", plugin=self.pid, direction=direction, key=key,
                             **({"keys": keys} if keys is not None else {}))

        def item(text: str, on_click, hint_text: str = "") -> None:
            entry = button(text, "menu-item", on_click=on_click)
            entry.get_child().set_xalign(0)
            content.append(entry)
            if hint_text:
                hint = label(hint_text, "hint", wrap=True)
                hint.set_max_width_chars(34)
                hint.set_margin_start(10)
                content.append(hint)

        def row(far: str, icon: str, tooltip: str, on_click) -> None:
            line = box(10)
            line.append(label(model.label(far), hexpand=True, ellipsize=True))
            line.append(Icon(icon, 11))
            entry = Gtk.Button(child=line, tooltip_text=tooltip)
            entry.add_css_class("menu-item")
            entry.connect("clicked", lambda *_: on_click())
            content.append(entry)

        connected = model.elsewhere(key, direction)
        now = next((e for e in plugin["inputs" if direction == "in" else "outputs"] if ep_key(e) == key), ep)
        away = now.get("away", [])
        if connected:
            content.append(label("ALSO PLAYS INTO" if direction == "in" else "ALSO PLAYING INTO IT", "group"))
            for far in connected:
                row(far, "close", f"Disconnect from {model.label(far)}, and keep it so. What you connect by hand stays.",
                    lambda far=far: isolate([far]))
            if len(connected) > 1:
                item("Disconnect from all of these", isolate, "The plugins stay. What you connect by hand stays.")
        elif not away:
            content.append(label(f"{name} is connected only to plugins.", "hint", wrap=True,
                                 max_width_chars=34, margin_top=4, margin_bottom=4, margin_start=10))
        if away:
            content.append(label("KEPT AWAY FROM", "group"))
            for far in away:
                row(far, "plus", f"Let it connect to {model.label(far)} again", lambda far=far: allow([far]))
            if len(away) > 1:
                item("Let it connect to all again", allow)
        pop.set_child(content)
        pop.popup()

    # ------------------------------------------------------------ drag & drop

    def _dropped(self, target: Gtk.DropTarget, direction: str):
        """The candidate a dragged chip stands for, if this row can take it."""
        value = target.get_value()
        try:
            data = json.loads(value) if isinstance(value, str) else None
        except ValueError:
            data = None
        if not data or data.get("direction") != direction or data.get("from") == self.pid:
            return None
        model = self.win.model
        plugin = model.plugin(self.pid)
        if not plugin:
            return None
        ep = data["endpoint"]
        key = ep_key(ep)
        if key in {ep_key(e) for e in plugin["inputs" if direction == "in" else "outputs"]}:
            return None
        topo = model.topology()
        if direction == "in":
            blocked = not key.startswith("app:") and topo.would_cycle(key, paths.in_node(self.pid))
        else:
            blocked = topo.would_cycle(paths.out_node(self.pid), key)
        if blocked:
            return None
        return Candidate(key, ep, model.label(key, ep.get("label", "")), "", "")

    def _on_drag_over(self, target, _x, _y, direction, row):
        ok = self._dropped(target, direction) is not None
        (row.add_css_class if ok else row.remove_css_class)("drop-ok")
        return Gdk.DragAction.COPY if ok else 0

    def _on_drop(self, target, value, _x, _y, direction, row) -> bool:
        row.remove_css_class("drop-ok")
        cand = self._dropped(target, direction)
        if not cand:
            return False
        self.win.connect_endpoint(self.win.model.plugin(self.pid), direction, cand)
        return True

    # ---------------------------------------------------------------- actions

    def _on_mute(self, button) -> None:
        if self.updating:
            return
        muted = button.get_active()
        self.mute_icon.set_icon("mute" if muted else "speaker")
        (self.add_css_class if muted else self.remove_css_class)("is-muted")
        self.win.request("update", plugin=self.pid, mute=muted)

    def _on_switch(self, switch, _param) -> None:
        if self.updating:
            return
        bypass = not switch.get_active()
        self.switch_label.set_label("Bypass" if bypass else "Active")
        (self.add_css_class if bypass else self.remove_css_class)("is-bypass")
        self.win.request("update", plugin=self.pid, bypass=bypass)

    def _on_volume(self, scale, key: str) -> None:
        if self.updating:
            return
        value = round(scale.get_value())
        self.values[key].set_label(volume_text(value))
        self.touched[key] = time.monotonic() + 1.5
        if key in self.pending:
            GLib.source_remove(self.pending[key])

        def send():
            self.pending.pop(key, None)
            self.win.request("update", plugin=self.pid, **{key: value})
            return False

        self.pending[key] = GLib.timeout_add(50, send)

    def shutdown(self) -> None:
        self.meter.stop()


def empty_state() -> Gtk.Widget:
    w = vbox(6, "empty", halign=Gtk.Align.CENTER)
    w.append(label("No plugins yet.", xalign=0.5))
    w.append(label("Create one with “+ Plugin”, then choose where it takes audio from and where it sends it.",
                   xalign=0.5, wrap=True))
    return w
