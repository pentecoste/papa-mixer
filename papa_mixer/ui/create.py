"""The "New plugin" dialog, drawn over the window."""

from __future__ import annotations

from gi.repository import Gtk

from .. import effects
from .icons import icon_button
from .widgets import box, button, label, vbox


class CreateDialog(Gtk.Box):
    def __init__(self, win):
        super().__init__(hexpand=True, vexpand=True)
        self.add_css_class("modal-scrim")
        self.win = win
        self.set_visible(False)
        self.effect_type = "lowpass"
        self.edited = False

        click = Gtk.GestureClick()
        click.connect("released", self._outside)
        self.add_controller(click)

        self.dialog = vbox(14, "dialog", halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER, hexpand=True)
        self.dialog.set_size_request(480, -1)
        for side in ("start", "end", "top", "bottom"):
            getattr(self.dialog, f"set_margin_{side}")(0)
        inner = vbox(14)
        inner.set_margin_start(18)
        inner.set_margin_end(18)
        inner.set_margin_top(14)
        inner.set_margin_bottom(16)
        self.dialog.append(inner)

        head = box(spacing=8)
        head.append(label("New plugin", "dialog-title", hexpand=True))
        close = icon_button("close", "Close")
        close.connect("clicked", lambda *_: self.close())
        head.append(close)
        inner.append(head)

        inner.append(label("FIRST EFFECT", "sec-title"))
        grid = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, min_children_per_line=3, max_children_per_line=3,
                           column_spacing=6, row_spacing=6, homogeneous=True)
        self.toggles = {}
        first = None
        for effect in [*effects.available(), None]:
            t = Gtk.ToggleButton(label=effect.name if effect else "None")
            t.add_css_class("btn")
            if first:
                t.set_group(first)
            else:
                first = t
            key = effect.type if effect else ""
            t.connect("toggled", lambda b, k=key: b.get_active() and self._choose(k))
            self.toggles[key] = t
            grid.append(t)
        inner.append(grid)

        name_box = vbox(4)
        name_box.append(label("Name", "param-label"))
        self.entry = Gtk.Entry(hexpand=True)
        self.entry.add_css_class("field")
        self.entry.connect("changed", lambda *_: setattr(self, "edited", True))
        self.entry.connect("activate", lambda *_: self.create())
        name_box.append(self.entry)
        inner.append(name_box)
        hint = label("The plugin appears right away as an audio output and a microphone with this name. "
                     "Then choose where it takes audio from and where it sends it.", "hint", wrap=True)
        hint.set_max_width_chars(56)
        inner.append(hint)

        foot = box(8, "dialog-foot", halign=Gtk.Align.END)
        foot.append(button("Cancel", on_click=self.close))
        foot.append(button("Create", "btn", "primary", on_click=self.create))
        inner.append(foot)
        self.append(self.dialog)

    def _outside(self, gesture, n, x, y) -> None:
        picked = self.pick(x, y, Gtk.PickFlags.DEFAULT)
        if picked is self:
            self.close()

    def _suggest(self) -> str:
        effect = effects.get(self.effect_type)
        base = effect.name if effect else "New plugin"
        names = {p["name"] for p in self.win.model.state["plugins"]}
        name, n = base, 2
        while name in names:
            name, n = f"{base} {n}", n + 1
        return name

    def _choose(self, effect_type: str) -> None:
        self.effect_type = effect_type
        if not self.edited:
            self.entry.set_text(self._suggest())
            self.edited = False

    def open(self) -> None:
        self.effect_type = "lowpass" if "lowpass" in self.toggles else ""
        self.toggles[self.effect_type].set_active(True)
        self.edited = False
        self.entry.set_text(self._suggest())
        self.edited = False
        self.set_visible(True)
        self.entry.grab_focus()

    def close(self) -> None:
        self.set_visible(False)

    def create(self) -> None:
        name = self.entry.get_text().strip() or self._suggest()
        effect = effects.get(self.effect_type)
        chain = [{"type": effect.type, "params": effect.defaults()}] if effect else []

        def done(ok, result):
            if ok:
                self.win.created(result["id"], name)
            else:
                self.win.toast(result)

        self.win.request("create", done, name=name, chain=chain)
        self.close()
