"""The side panel of one plugin: its name, text to say, effect chain, response, presets, voice keys."""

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
        self.say_entry: Gtk.Entry | None = None
        self.say_button: Gtk.Button | None = None
        self.say_note: Gtk.Label | None = None
        self.said: list[str] = []  # what was said, for Up and Down
        self.said_at: int | None = None
        self.speed_timer = None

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
        tts = model.state.get("tts", {})
        structure = (self.pid, tuple(fx["type"] for fx in chain), self.adding, self.saving, self.confirming,
                     tuple(model.state["presets"]), self.win.tech, tts.get("ready"),
                     tuple(v for v, _ in tts.get("voices", [])), repr(model.state.get("voice_keys")))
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
        if self.say_button:
            state = plugin.get("speech", "idle")
            self.say_button.set_label("Say" if state == "idle" else "Stop")
            self.say_note.set_visible(state == "downloading")
        self.updating = False
        if self.curve:
            self.curve.set_chain(self.chain)

    # ------------------------------------------------------------------ build

    def _build(self, plugin: dict, model) -> None:
        scroll = self.get_vadjustment().get_value()
        had_name_focus = getattr(self, "name_entry", None) is not None and self.name_entry.has_focus()
        said = self.say_entry.get_text() if self.say_entry else ""
        # (An entry's focus is on the text inside it: has_focus() is false while typing.)
        had_say_focus = self.say_entry is not None and bool(self.say_entry.get_state_flags()
                                                              & Gtk.StateFlags.FOCUS_WITHIN)
        say_cursor = self.say_entry.get_position() if self.say_entry else -1
        clear(self.inner)
        self.params.clear()
        self.choices.clear()
        self.curve = None
        self.say_entry = self.say_button = self.say_note = None
        GLib.idle_add(self._after_build, scroll, had_name_focus, had_say_focus and say_cursor)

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
        tts = model.state.get("tts", {})
        if tts.get("ready"):
            self.inner.append(self._say_section(plugin, tts, said))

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
        row.append(self._preset_menu("Apply a preset…", model, self._apply_preset, hexpand=True))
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

        self.inner.append(self._keys_section(model))
        self.inner.append(self._delete_section(plugin, model))

    def _preset_menu(self, text: str, model, on_pick, leave_out=(), **props) -> Gtk.MenuButton:
        """A button with the presets in columns: Sound, Voice, Yours."""
        menu = Gtk.MenuButton(label=text or None, **props)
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
            names = [n for n in names if n not in leave_out]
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
                item = button(name, "menu-item", on_click=lambda n=name, p=pop: (p.popdown(), on_pick(n)))
                item.get_child().set_xalign(0)
                column.append(item)
            columns.append(column)
        pop.set_child(columns)
        menu.set_popover(pop)
        return menu

    def _keys_section(self, model) -> Gtk.Widget:
        """The voice keys: which plugin they switch, and the voices they go through."""
        keys = model.state.get("voice_keys") or {}
        sec = vbox(10)
        sec.append(label("VOICE KEYS", "sec-title"))
        if keys.get("plugin") != self.pid:
            row = box(spacing=10)
            row.append(button("Use the voice keys here", on_click=lambda: self.win.request("voice_keys", plugin=self.pid)))
            other = model.plugin(keys.get("plugin") or "")
            if other:
                row.append(label(f"Now on {other['name']}", "hint"))
            sec.append(row)
            return sec
        voices = keys.get("voices", [])
        flow = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, max_children_per_line=40, min_children_per_line=1,
                           column_spacing=6, row_spacing=6, homogeneous=False, activate_on_single_click=False)
        flow.add_css_class("chips")
        for name in voices:
            chip = box(6, "chip", halign=Gtk.Align.START)
            if name == keys.get("at"):
                chip.add_css_class("current")
            if name not in model.state["presets"]:
                chip.add_css_class("wait")
            chip.append(label(name))
            remove = icon_button("close", f"Remove {name}", "chip-x", size=11)
            remove.connect("clicked", lambda *_, n=name: self.win.request(
                "voice_keys", voices=[v for v in voices if v != n]))
            chip.append(remove)
            flow.append(chip)
        add = self._preset_menu("", model, lambda n: self.win.request("voice_keys", voices=voices + [n]),
                                leave_out=voices, valign=Gtk.Align.CENTER)
        add.set_child(Gtk.Label(label="+ Voice"))  # (a label of its own: no arrow)
        add.remove_css_class("btn")
        add.get_first_child().add_css_class("add")
        add.set_tooltip_text("Add a voice to go through")
        flow.append(add)
        sec.append(flow)
        row = box(spacing=10)
        hint = label("Super+F1 next · Super+Shift+F1 back · Super+F12 off/on", "hint", wrap=True,
                     hexpand=True)
        row.append(hint)
        row.append(button("Not here", on_click=lambda: self.win.request("voice_keys", plugin="")))
        sec.append(row)
        return sec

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

    def _after_build(self, scroll: float, had_name_focus: bool, say_cursor: int | bool) -> bool:
        """Rebuilding must not move the view or put the cursor in the name (nor take it from the text to say)."""
        adj = self.get_vadjustment()
        if self.confirming:
            adj.set_value(adj.get_upper())
        else:
            adj.set_value(min(scroll, adj.get_upper() - adj.get_page_size()))
        if say_cursor is not False and self.say_entry:  # it was being typed in: go on where it was
            self.say_entry.grab_focus_without_selecting()
            self.say_entry.set_position(say_cursor)
        elif not had_name_focus and self.name_entry.has_focus():
            self.win.set_focus(None)
        return False

    # --------------------------------------------------------- text to speech

    def _say_section(self, plugin: dict, tts: dict, text: str) -> Gtk.Widget:
        """Typed text said into the plugin, so that it goes through its effects like a voice."""
        sec = vbox(8)
        sec.append(label("SAY", "sec-title"))
        row = box(spacing=8)
        entry = self.say_entry = Gtk.Entry(text=text, placeholder_text="Type, then Enter", hexpand=True)
        entry.add_css_class("field")
        entry.update_property([Gtk.AccessibleProperty.LABEL], ["Text to say"])
        entry.connect("activate", lambda *_: self._say())
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._on_say_key)
        entry.add_controller(keys)
        row.append(entry)
        state = plugin.get("speech", "idle")
        self.say_button = button("Say" if state == "idle" else "Stop", "btn", on_click=self._say_or_stop)
        row.append(self.say_button)
        sec.append(row)

        row = box(spacing=10)
        voices = tts.get("voices", [])
        ids = [v for v, _ in voices]
        drop = Gtk.DropDown.new_from_strings([name for _, name in voices])
        drop.set_hexpand(True)
        drop.update_property([Gtk.AccessibleProperty.LABEL], ["Voice"])
        current = plugin.get("tts_voice") or tts.get("default", "")
        if current in ids:
            drop.set_selected(ids.index(current))
        drop.connect("notify::selected",
                     lambda d, _p: self.win.request("update", plugin=self.pid, tts_voice=ids[d.get_selected()]))
        row.append(drop)
        row.append(label("Speed", "param-label"))
        speed = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0.5, 2.0, 0.05)
        speed.set_draw_value(False)
        speed.set_size_request(110, -1)
        speed.set_value(plugin.get("tts_speed", 1.0))
        speed.update_property([Gtk.AccessibleProperty.LABEL], ["Speed"])
        value = label(f"{speed.get_value():.2f}×", "param-val", xalign=1)
        value.set_width_chars(5)
        speed.connect("value-changed", self._on_speed, value)
        row.append(speed)
        row.append(value)
        sec.append(row)
        self.say_note = label("Downloading the voice, once…", "hint", xalign=0)
        self.say_note.set_visible(state == "downloading")
        sec.append(self.say_note)
        return sec

    def _say(self) -> None:
        text = self.say_entry.get_text().strip()
        if not text:
            return
        self.win.request("say", plugin=self.pid, text=text)
        if not self.said or self.said[-1] != text:
            self.said.append(text)
        self.said_at = None
        self.say_entry.set_text("")

    def _say_or_stop(self) -> None:
        if self.say_button.get_label() == "Stop":
            self.win.request("say_stop", plugin=self.pid)
        else:
            self._say()

    def _on_say_key(self, _controller, keyval, _keycode, _state) -> bool:
        """Up and Down: what was said before."""
        if keyval not in (Gdk.KEY_Up, Gdk.KEY_Down) or not self.said:
            return False
        i = len(self.said) if self.said_at is None else self.said_at
        i = max(0, i - 1) if keyval == Gdk.KEY_Up else i + 1
        self.said_at = i if i < len(self.said) else None
        self.say_entry.set_text(self.said[i] if self.said_at is not None else "")
        self.say_entry.set_position(-1)
        return True

    def _on_speed(self, scale: Gtk.Scale, value_label: Gtk.Label) -> None:
        speed = round(scale.get_value() * 20) / 20
        value_label.set_label(f"{speed:.2f}×")
        if self.speed_timer:
            GLib.source_remove(self.speed_timer)

        def send():
            self.speed_timer = None
            self.win.request("update", plugin=self.pid, tts_speed=speed)
            return False

        self.speed_timer = GLib.timeout_add(150, send)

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
