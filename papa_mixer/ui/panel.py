"""The side panel of one plugin: its name, effect chain, response, presets."""

from __future__ import annotations

import copy
import math
import time
from pathlib import Path

from gi.repository import Gdk, Gio, GLib, Gtk

from .. import effects, paths, voice
from .icons import icon_button
from .model import ep_key
from .widgets import Curve, box, button, clear, label, vbox

FILTERS = {"highpass", "lowpass", "eq"}


def to_slider(param, value: float) -> float:
    if param.log:
        return 1000 * math.log(value / param.min) / math.log(param.max / param.min)
    return value


def from_slider(param, x: float) -> float:
    if not param.log:
        return round(round(x / param.step) * param.step, 4)
    v = param.min * (param.max / param.min) ** (x / 1000)
    step = 0.01 if v < 1 else 0.1 if v < 10 else 1 if v < 100 else 5 if v < 1000 else 50 if v < 10000 else 100
    return round(round(v / step) * step, 4)


class EffectsPanel(Gtk.ScrolledWindow):
    def __init__(self, win):
        super().__init__(hscrollbar_policy=Gtk.PolicyType.NEVER, vscrollbar_policy=Gtk.PolicyType.AUTOMATIC)
        self.win = win
        self.add_css_class("sheet")
        self.set_size_request(460, -1)
        self.inner = vbox(18, "sheet-inner")
        self.set_child(self.inner)
        self.pid = None
        self.chain: list[dict] = []
        self.structure = None
        self.adding = self.saving = self.confirming = False
        self.params: dict[tuple[int, str], tuple[Gtk.Scale, Gtk.Label]] = {}
        self.choices: dict[tuple[int, str], tuple[Gtk.DropDown, list[str]]] = {}
        self.touched: dict[tuple[int, str], float] = {}
        self.pending: dict[tuple[int, str], tuple[int, object]] = {}  # (timer, send now)
        self.rename_timer = None
        self.curve = None
        self.flash = None
        self.updating = False

    def show_plugin(self, pid: str) -> None:
        self.pid = pid
        self.adding = self.saving = self.confirming = False
        self.structure = None
        self.get_vadjustment().set_value(0)
        self.update(self.win.model)

    def update(self, model) -> None:
        plugin = model.plugin(self.pid) if self.pid else None
        if not plugin:
            if self.pid:
                self.win.close_panel()
            return
        chain = plugin["chain"]
        structure = (self.pid, tuple(fx["type"] for fx in chain), self.adding, self.saving, self.confirming,
                     tuple(model.state["presets"]), self.win.tech)
        if structure != self.structure:
            self.structure = structure
            self.chain = copy.deepcopy(chain)
            self._build(plugin, model)
            return
        # Same structure: refresh values the user is not touching right now.
        now = time.monotonic()
        self.updating = True
        for i, fx in enumerate(chain):
            effect = effects.get(fx["type"])
            if not effect:
                continue
            values = effect.values(fx.get("params", {}))
            for p in effect.params:
                key = (i, p.key)
                if key in self.choices and self.touched.get(key, 0) < now:
                    drop, options = self.choices[key]
                    if values[p.key] in options:
                        drop.set_selected(options.index(values[p.key]))
                if key in self.params and self.touched.get(key, 0) < now:
                    self.chain[i].setdefault("params", {})[p.key] = values[p.key]
                    scale, value = self.params[key]
                    scale.set_value(to_slider(p, values[p.key]))
                    value.set_label(p.format(values[p.key]))
        if not self.name_entry.has_focus() and self.rename_timer is None:
            self.name_entry.set_text(plugin["name"])
        self.updating = False
        if self.curve:
            self.curve.set_chain(self.chain)

    # ------------------------------------------------------------------ build

    def _build(self, plugin: dict, model) -> None:
        scroll = self.get_vadjustment().get_value()
        had_name_focus = getattr(self, "name_entry", None) is not None and self.name_entry.has_focus()
        clear(self.inner)
        self.params.clear()
        self.choices.clear()
        self.curve = None
        GLib.idle_add(self._after_build, scroll, had_name_focus)

        head = box(spacing=8)
        self.name_entry = Gtk.Entry(text=plugin["name"], hexpand=True)
        self.name_entry.add_css_class("name-input")
        self.name_entry.update_property([Gtk.AccessibleProperty.LABEL], ["Plugin name"])
        self.name_entry.connect("changed", self._on_rename)
        close = icon_button("close", "Close")
        close.connect("clicked", lambda *_: self.win.close_panel())
        head.append(self.name_entry)
        head.append(close)
        top = vbox(4)
        top.append(head)
        tech = label(f"{paths.in_node(self.pid)} → {paths.out_node(self.pid)}", "tech-line", wrap=True)
        tech.set_tooltip_text("In other apps this plugin is an audio output (its input) and a microphone (its output).")
        top.append(tech)
        self.inner.append(top)

        sec = vbox(10)
        title = box(spacing=8)
        title.append(label("CHAIN", "sec-title"))
        self.flash = label("rebuilt", "flash")
        self.flash.set_visible(False)
        title.append(self.flash)
        sec.append(title)
        if not self.chain:
            sec.append(label("No effects", "hint", xalign=0))
        for i, fx in enumerate(self.chain):
            sec.append(self._effect_block(i, fx))
        if self.adding:
            grid = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, min_children_per_line=3, max_children_per_line=3,
                               column_spacing=6, row_spacing=6, homogeneous=True)
            for effect in effects.EFFECTS.values():
                b = button(effect.name, on_click=lambda e=effect: self._add_effect(e.type))
                if not effect.available():
                    if not effect.install_hint:
                        continue
                    b.set_sensitive(False)
                    b.set_tooltip_text(effect.install_hint)
                grid.append(b)
            grid.append(button("Cancel", on_click=lambda: self._set(adding=False)))
            sec.append(grid)
        else:
            row = box(spacing=8)
            row.append(button("+ Effect", on_click=lambda: self._set(adding=True)))
            if self.chain:
                row.append(button("Remove all", on_click=self._remove_all))
            sec.append(row)
        self.inner.append(sec)

        if any(fx["type"] in FILTERS for fx in self.chain):
            curve_sec = vbox(10)
            curve_sec.append(label("FREQUENCY RESPONSE", "sec-title"))
            frame = vbox(0, "curve-frame")
            self.curve = Curve(self.win.palette)
            self.curve.set_chain(self.chain)
            frame.append(self.curve)
            curve_sec.append(frame)
            self.inner.append(curve_sec)

        preset_sec = vbox(10)
        preset_sec.append(label("PRESET", "sec-title"))
        row = box(spacing=8)
        menu = Gtk.MenuButton(label="Apply a preset…", hexpand=True)
        menu.add_css_class("btn")
        pop = Gtk.Popover(has_arrow=False)
        pop.add_css_class("papa")
        presets, yours = model.state["presets"], model.state["user_presets"]
        groups = [(title, [n for n in names if n in presets and n not in yours])
                  for title, names in effects.PRESET_GROUPS.items()]
        groups.append(("Yours", list(yours)))
        groups.append(("", [n for n in presets if all(n not in names for _, names in groups)]))  # (an older engine's)
        columns = box(spacing=4)
        for title, names in groups:
            if not names:
                continue
            column = vbox(0)
            if title:
                heading = label(title.upper(), "sec-title", xalign=0)
                heading.set_margin_start(10)
                heading.set_margin_top(4)
                heading.set_margin_bottom(4)
                column.append(heading)
            for name in names:
                item = button(name, "menu-item", on_click=lambda n=name, p=pop: (p.popdown(), self._apply_preset(n)))
                item.get_child().set_xalign(0)
                column.append(item)
            columns.append(column)
        pop.set_child(columns)
        menu.set_popover(pop)
        row.append(menu)
        if not self.saving:
            row.append(button("Save as preset…", on_click=lambda: self._set(saving=True)))
        preset_sec.append(row)
        if self.saving:
            save_row = box(spacing=8)
            entry = Gtk.Entry(placeholder_text="Preset name", hexpand=True)
            entry.add_css_class("field")
            save = button("Save", "btn", "primary", on_click=lambda: self._save_preset(entry.get_text()))
            entry.connect("activate", lambda *_: self._save_preset(entry.get_text()))
            save_row.append(entry)
            save_row.append(save)
            save_row.append(button("Cancel", on_click=lambda: self._set(saving=False)))
            preset_sec.append(save_row)
            GLib.idle_add(entry.grab_focus)
        self.inner.append(preset_sec)

        self.inner.append(self._delete_section(plugin, model))

    def _effect_block(self, i: int, fx: dict) -> Gtk.Widget:
        effect = effects.get(fx["type"])
        block = vbox(6, "fx")
        head = box(spacing=8)
        n = label(str(i + 1), "fx-n", xalign=0.5)
        n.set_valign(Gtk.Align.CENTER)
        head.append(n)
        name = label(effect.name if effect else f"Unknown effect “{fx['type']}”", "fx-name", hexpand=True)
        if effect and not effect.available():
            name.set_label(f"{effect.name} (not installed, skipped)")
        head.append(name)
        up = icon_button("up", "Move earlier", "icon-btn", "small")
        down = icon_button("down", "Move later", "icon-btn", "small")
        remove = icon_button("close", f"Remove {effect.name if effect else 'effect'}", "icon-btn", "small")
        up.set_sensitive(i > 0)
        down.set_sensitive(i < len(self.chain) - 1)
        up.connect("clicked", lambda *_: self._move(i, -1))
        down.connect("clicked", lambda *_: self._move(i, 1))
        remove.connect("clicked", lambda *_: self._remove(i))
        for w in (up, down, remove):
            head.append(w)
        block.append(head)
        if not effect:
            return block
        values = effect.values(fx.get("params", {}))
        grid = Gtk.Grid(column_spacing=10, row_spacing=2)
        for row, p in enumerate(effect.params):
            name = label(p.label, "param-label")
            name.set_size_request(112, -1)
            if p.kind != "number":
                grid.attach(name, 0, row, 1, 1)
                grid.attach(self._choice(i, p, values[p.key]), 1, row, 2, 1)
                continue
            if p.log:
                scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 1000, 1)
            else:
                scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, p.min, p.max, p.step)
            scale.set_draw_value(False)
            scale.set_hexpand(True)
            scale.set_value(to_slider(p, values[p.key]))
            scale.update_property([Gtk.AccessibleProperty.LABEL], [p.label])
            value = label(p.format(values[p.key]), "param-val", xalign=1)
            value.set_width_chars(9)
            scale.connect("value-changed", self._on_param, i, p, value)
            if p.restart:
                release = Gtk.EventControllerLegacy(propagation_phase=Gtk.PropagationPhase.CAPTURE)
                release.connect("event", self._on_release, (i, p.key))
                scale.add_controller(release)
            grid.attach(name, 0, row, 1, 1)
            grid.attach(scale, 1, row, 1, 1)
            grid.attach(value, 2, row, 1, 1)
            self.params[(i, p.key)] = (scale, value)
        block.append(grid)
        return block

    def _choice(self, i: int, p, current: str) -> Gtk.Widget:
        """A list to pick from; for a file (a voice model), the ones found, and any other file."""
        if p.kind == "file":
            options = [(str(path), path.stem) for path in voice.models()]
            if current and all(v != current for v, _ in options):
                options.insert(0, (current, Path(current).stem))
            options.append(("", "Other file…"))
        else:
            options = list(p.options)
        values = [v for v, _ in options]
        drop = Gtk.DropDown.new_from_strings([text for _, text in options])
        drop.set_hexpand(True)
        drop.update_property([Gtk.AccessibleProperty.LABEL], [p.label])
        if current in values:
            drop.set_selected(values.index(current))
        if p.kind == "file" and current:
            drop.set_tooltip_text(current)
        drop.connect("notify::selected", self._on_choice, i, p, values)
        self.choices[(i, p.key)] = (drop, values)
        return drop

    def _on_choice(self, drop, _pspec, i: int, p, values: list[str]) -> None:
        if self.updating:
            return
        value = values[drop.get_selected()]
        if p.kind == "file" and not value:
            self._pick_file(i, p)
            return
        self._send_choice(i, p, value)

    def _send_choice(self, i: int, p, value: str) -> None:
        self.chain[i].setdefault("params", {})[p.key] = value
        self.touched[(i, p.key)] = time.monotonic() + 1.5
        self.win.request("set_param", plugin=self.pid, index=i, key=p.key, value=value)
        if p.restart:
            self.show_restart()

    def _pick_file(self, i: int, p) -> None:
        dialog = Gtk.FileDialog(title="Choose a voice model", modal=True)
        models = Gtk.FileFilter()
        models.set_name("RVC voice models (.pth)")
        models.add_pattern("*.pth")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(models)
        dialog.set_filters(filters)
        folder = next((f for f in voice.model_dirs()[::-1] if f.is_dir()), None)  # where the voices were trained, first
        if folder:
            dialog.set_initial_folder(Gio.File.new_for_path(str(folder)))

        def done(dialog, result):
            try:
                chosen = dialog.open_finish(result)
            except GLib.Error:
                chosen = None  # cancelled
            if chosen and chosen.get_path():
                self._send_choice(i, p, chosen.get_path())
                self.structure = None  # rebuild, with the new file in the list
            else:
                drop, values = self.choices.get((i, p.key), (None, []))
                current = self.chain[i].get("params", {}).get(p.key, "")
                if drop and current in values:
                    self.updating = True
                    drop.set_selected(values.index(current))
                    self.updating = False

        dialog.open(self.win, None, done)

    def _delete_section(self, plugin: dict, model) -> Gtk.Widget:
        sec = vbox(10)
        if not self.confirming:
            b = button("Delete plugin", "btn", "danger", on_click=lambda: self._set(confirming=True))
            b.set_halign(Gtk.Align.START)
            sec.append(b)
            return sec
        confirm = vbox(10, "confirm")
        confirm.append(label(f"Delete {plugin['name']}?", wrap=True))
        mine = {paths.in_node(self.pid), paths.out_node(self.pid)}
        deps = [p["name"] for p in model.state["plugins"]
                if p["id"] != self.pid and any(ep_key(ep) in mine for ep in p["inputs"] + p["outputs"])]
        if deps:
            verb = "loses" if len(deps) == 1 else "lose"
            confirm.append(label(f"{', '.join(deps)} {verb} the connection with this plugin.", "hint", wrap=True))
        row = box(spacing=8)
        row.append(button("Delete", "btn", "danger-solid", on_click=lambda: self._delete(plugin)))
        row.append(button("Cancel", on_click=lambda: self._set(confirming=False)))
        confirm.append(row)
        sec.append(confirm)
        return sec

    def _after_build(self, scroll: float, had_name_focus: bool) -> bool:
        """Rebuilding must not move the view or put the cursor in the name."""
        adj = self.get_vadjustment()
        if self.confirming:
            adj.set_value(adj.get_upper())
        else:
            adj.set_value(min(scroll, adj.get_upper() - adj.get_page_size()))
        if not had_name_focus and self.name_entry.has_focus():
            self.win.set_focus(None)
        return False

    # ---------------------------------------------------------------- actions

    def _set(self, **flags) -> None:
        for k, v in flags.items():
            setattr(self, k, v)
        self.structure = None
        self.update(self.win.model)

    def _on_rename(self, entry) -> None:
        if self.updating:
            return
        if self.rename_timer:
            GLib.source_remove(self.rename_timer)

        def send():
            self.rename_timer = None
            name = entry.get_text().strip()
            if name:
                self.win.request("update", plugin=self.pid, name=name)
            return False

        self.rename_timer = GLib.timeout_add(500, send)

    def _on_param(self, scale, i: int, param, value_label) -> None:
        if self.updating:
            return
        value = from_slider(param, scale.get_value())
        value_label.set_label(param.format(value))
        self.chain[i].setdefault("params", {})[param.key] = value
        if self.curve:
            self.curve.set_chain(self.chain)
        key = (i, param.key)
        self.touched[key] = time.monotonic() + 1.5
        if key in self.pending:
            GLib.source_remove(self.pending[key][0])

        def send():
            self.pending.pop(key, None)
            self.win.request("set_param", plugin=self.pid, index=i, key=param.key, value=value)
            if param.restart:
                self.show_restart()
            return False

        # A slider that rebuilds the effects sends when it is let go (_on_release),
        # or when it stops moving under the keyboard or the wheel.
        self.pending[key] = (GLib.timeout_add(700 if param.restart else 40, send), send)

    def _on_release(self, _controller, event, key) -> bool:
        if event.get_event_type() in (Gdk.EventType.BUTTON_RELEASE, Gdk.EventType.TOUCH_END):
            GLib.idle_add(self._send_now, key)
        return False

    def _send_now(self, key) -> bool:
        if key in self.pending:
            timer, send = self.pending[key]
            GLib.source_remove(timer)
            send()
        return False

    def _send_chain(self, chain: list[dict], undo_text: str | None = None, previous: list[dict] | None = None) -> None:
        self.win.request("set_chain", plugin=self.pid, chain=chain)
        self.show_restart()
        if undo_text:
            pid = self.pid
            self.win.toast(undo_text, [("Undo", lambda: self.win.request("set_chain", plugin=pid, chain=previous))])

    def _add_effect(self, effect_type: str) -> None:
        self.adding = False
        self._send_chain(self.chain + [{"type": effect_type, "params": effects.get(effect_type).defaults()}])

    def _move(self, i: int, delta: int) -> None:
        chain = copy.deepcopy(self.chain)
        chain[i], chain[i + delta] = chain[i + delta], chain[i]
        self._send_chain(chain)

    def _remove(self, i: int) -> None:
        previous = copy.deepcopy(self.chain)
        chain = previous[:i] + previous[i + 1:]
        effect = effects.get(previous[i]["type"])
        plugin = self.win.model.plugin(self.pid)
        self._send_chain(chain, f"{effect.name if effect else 'Effect'} removed from {plugin['name']}.", previous)

    def _remove_all(self) -> None:
        plugin = self.win.model.plugin(self.pid)
        self._send_chain([], f"All the effects removed from {plugin['name']}.", copy.deepcopy(self.chain))

    def _apply_preset(self, name: str) -> None:
        plugin = self.win.model.plugin(self.pid)
        chain = copy.deepcopy(self.win.model.state["presets"][name])
        self._send_chain(chain, f"Preset {name} applied to {plugin['name']}.", copy.deepcopy(self.chain))

    def _save_preset(self, name: str) -> None:
        name = name.strip()
        if not name:
            return

        def done(ok, result):
            if ok:
                self.win.toast(f"Preset {name} saved.")
                self._set(saving=False)
            else:
                self.win.toast(result)

        self.win.request("preset_save", done, name=name, chain=self.chain)

    def _delete(self, plugin: dict) -> None:
        def done(ok, result):
            if ok:
                self.win.close_panel()
                self.win.toast(f"{plugin['name']} deleted.")
            else:
                self.win.toast(result)

        self.win.request("delete", done, plugin=self.pid)

    def show_restart(self) -> None:
        if not self.flash:
            return
        self.flash.set_visible(True)
        flash = self.flash
        GLib.timeout_add(1600, lambda: flash.set_visible(False) or False)
