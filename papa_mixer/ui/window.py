"""The main window: the plugin list, the side panel, dialogs and toasts."""

from __future__ import annotations

import json
import os
import subprocess

from gi.repository import Gdk, GLib, Gtk

from .. import paths
from ..config import write_atomic
from . import theme
from .card import PluginCard, empty_state
from .client import EngineClient
from .create import CreateDialog
from .graphview import GraphView
from .icons import Icon
from .model import Model, ep_key
from .panel import EffectsPanel
from .picker import open_picker
from .widgets import Toasts, box, button, label, vbox


class MainWindow(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Papa Mixer")
        self.add_css_class("papa")
        self.set_default_size(980, 780)
        self.model = Model()
        self.cards: dict[str, PluginCard] = {}
        prefs = self._load_prefs()
        self.tech = bool(prefs.get("tech", False))
        self.meters: set[str] = set(prefs.get("meters", []))
        self.tab = prefs.get("tab", "plugins") if prefs.get("tab") in ("plugins", "graph") else "plugins"
        self.connected = False

        self.css = Gtk.CssProvider()
        # Above the user's own gtk.css (which may, say, square every corner):
        # the app's look only applies to the app's own widgets anyway.
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), self.css,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_USER + 1)
        settings = Gtk.Settings.get_default()
        settings.connect("notify::gtk-application-prefer-dark-theme", lambda *_: self._apply_theme())
        settings.connect("notify::gtk-theme-name", lambda *_: self._apply_theme())
        self._apply_theme()

        root = Gtk.Overlay()
        self.set_child(root)
        main = vbox(0)
        root.set_child(main)

        header = box(10, "hb")
        header.append(label("Papa Mixer", "title", hexpand=True))
        tabs = box(0, "tabs", valign=Gtk.Align.CENTER)
        self.tab_buttons = {}
        for name, text, tip in (("plugins", "Plugins", "The plugins (Ctrl+1)"),
                                ("graph", "Graph", "What plays into what (Ctrl+2)")):
            b = Gtk.ToggleButton(label=text, active=name == self.tab)
            b.add_css_class("btn")
            b.add_css_class("tab")
            b.set_tooltip_text(tip)
            if self.tab_buttons:
                b.set_group(next(iter(self.tab_buttons.values())))
            b.connect("toggled", lambda btn, n=name: btn.get_active() and self.show_tab(n))
            self.tab_buttons[name] = b
            tabs.append(b)
        header.append(tabs)
        new = Gtk.Button()
        new_content = box(spacing=6)
        new_content.append(label("+"))
        new_content.append(label("Plugin"))
        new.set_child(new_content)
        new.add_css_class("btn")
        new.add_css_class("primary")
        new.set_tooltip_text("New plugin (Ctrl+N)")
        new.connect("clicked", lambda *_: self.create.open())
        header.append(new)
        self.menu_button = Gtk.MenuButton()
        self.menu_button.set_child(Icon("more", 16))
        self.menu_button.add_css_class("icon-btn")
        self.menu_button.set_tooltip_text("More")
        self.menu_button.set_popover(self._menu())
        header.append(self.menu_button)
        main.append(header)

        sub = box(16, "subbar")
        self.summary = label("", "summary", hexpand=True, wrap=True)
        sub.append(self.summary)
        self.start_engine = button("Start the engine", on_click=self._start_engine)
        self.start_engine.set_visible(False)
        sub.append(self.start_engine)
        main.append(sub)

        scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)
        self.list = vbox(12, "list")
        scroller.set_child(self.list)
        self.scroller = scroller
        self.graph = GraphView(self)
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, transition_duration=120,
                               vexpand=True)
        self.stack.add_named(scroller, "plugins")
        self.stack.add_named(self.graph, "graph")
        self.stack.set_visible_child_name(self.tab)
        main.append(self.stack)

        self.scrim = Gtk.Box(hexpand=True, vexpand=True)
        self.scrim.add_css_class("scrim")
        self.scrim.set_visible(False)
        click = Gtk.GestureClick()
        click.connect("released", lambda *_: self.close_panel())
        self.scrim.add_controller(click)
        root.add_overlay(self.scrim)

        self.panel = EffectsPanel(self)
        self.revealer = Gtk.Revealer(transition_type=Gtk.RevealerTransitionType.SLIDE_LEFT, transition_duration=180,
                                     halign=Gtk.Align.END, valign=Gtk.Align.FILL)
        self.revealer.set_child(self.panel)
        self.revealer.connect("notify::child-revealed", self._panel_hidden)
        root.add_overlay(self.revealer)

        self.create = CreateDialog(self)
        root.add_overlay(self.create)
        self.toasts = Toasts()
        root.add_overlay(self.toasts)

        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._on_key)
        self.add_controller(keys)

        self._render()
        self.client = EngineClient(self.on_state, self.on_notice, self.on_connection)
        self.connect("close-request", self._on_close)

    # ---------------------------------------------------------------- theming

    def palette(self) -> dict:
        return self._palette

    def _apply_theme(self) -> None:
        forced = os.environ.get("PAPA_MIXER_THEME")
        settings = Gtk.Settings.get_default()
        dark = settings.props.gtk_application_prefer_dark_theme or "dark" in (settings.props.gtk_theme_name or "").lower()
        if forced in ("light", "dark"):
            dark = forced == "dark"
        self._palette = theme.DARK if dark else theme.LIGHT
        self.css.load_from_string(theme.stylesheet(self._palette))
        self.queue_draw()
        if getattr(self, "graph", None):
            self.graph.area.queue_draw()

    # ------------------------------------------------------------------ menus

    def _menu(self) -> Gtk.Popover:
        pop = Gtk.Popover(has_arrow=False)
        pop.add_css_class("papa")
        items = vbox(0)
        self.tech_item = Gtk.CheckButton(label="Show technical names", active=self.tech)
        self.tech_item.connect("toggled", lambda b: self._set_tech(b.get_active()))
        self.tech_item.set_margin_start(8)
        self.tech_item.set_margin_end(8)
        self.tech_item.set_margin_top(4)
        self.tech_item.set_margin_bottom(4)
        items.append(self.tech_item)
        pop.set_child(items)
        return pop

    def _set_tech(self, on: bool) -> None:
        self.tech = on
        self._save_prefs()
        self._render()

    def toggle_meter(self, pid: str) -> None:
        self.meters.symmetric_difference_update({pid})
        self._save_prefs()
        card = self.cards.get(pid)
        if card and self.model.plugin(pid):
            card.update(self.model.plugin(pid), self.model)

    def _load_prefs(self) -> dict:
        try:
            return json.loads(paths.UI_FILE.read_text())
        except (OSError, ValueError):
            return {}

    def _save_prefs(self) -> None:
        try:
            write_atomic(paths.UI_FILE, json.dumps({"tech": self.tech, "meters": sorted(self.meters),
                                                    "tab": self.tab}) + "\n")
        except OSError:
            pass

    # ----------------------------------------------------------------- engine

    def request(self, cmd: str, callback=None, **args) -> None:
        def done(ok, result):
            if callback:
                callback(ok, result)
            elif not ok:
                self.toast(str(result))
        self.client.request(cmd, done, **args)

    def on_connection(self, connected: bool) -> bool:
        self.connected = connected
        if not connected:
            self.model = Model()
        self._render()
        return False

    def on_state(self, state: dict) -> None:
        self.model = Model(state)
        self._render()

    def on_notice(self, text: str, undo: dict | None) -> None:
        if undo:
            args = {k: v for k, v in undo.items() if k != "cmd"}
            self.toast(text, [("Undo", lambda: self.request(undo["cmd"], **args))])
        else:
            self.toast(text)

    def _start_engine(self) -> None:
        subprocess.Popen(["systemctl", "--user", "start", paths.ENGINE_UNIT])
        self.summary.set_label("Starting the engine…")

    # ----------------------------------------------------------------- render

    def _render(self) -> None:
        self.start_engine.set_visible(not self.connected)
        if not self.connected:
            self.summary.set_label("The Papa Mixer engine is not running, so the plugins can't be changed.")
            self.summary.add_css_class("offline")
        else:
            self.summary.set_label(self.model.summary())
            self.summary.remove_css_class("offline")

        plugins = self.model.state["plugins"]
        ids = [p["id"] for p in plugins]
        for pid in [pid for pid in self.cards if pid not in ids]:
            card = self.cards.pop(pid)
            card.shutdown()
            self.list.remove(card)
        child = self.list.get_first_child()
        while child:
            nxt = child.get_next_sibling()
            if not isinstance(child, PluginCard):
                self.list.remove(child)
            child = nxt
        previous = None
        for p in plugins:
            card = self.cards.get(p["id"])
            if card:
                card.update(p, self.model)
            else:
                card = self.cards[p["id"]] = PluginCard(self, p)
                self.list.insert_child_after(card, previous)
            if card.get_prev_sibling() is not previous:
                self.list.reorder_child_after(card, previous)
            previous = card
        if not plugins and self.connected:
            self.list.append(empty_state())
        if self.revealer.get_reveal_child():
            self.panel.update(self.model)
        self.graph.update(self.model)

    def show_tab(self, name: str) -> None:
        self.tab = name
        self.stack.set_visible_child_name(name)
        if not self.tab_buttons[name].get_active():
            self.tab_buttons[name].set_active(True)
        self._save_prefs()

    # ---------------------------------------------------------------- actions

    def open_panel(self, pid: str) -> None:
        self.panel.show_plugin(pid)
        self.scrim.set_visible(True)
        self.revealer.set_reveal_child(True)

    def close_panel(self) -> None:
        self.revealer.set_reveal_child(False)
        self.scrim.set_visible(False)

    def _panel_hidden(self, revealer, _param) -> None:
        if not revealer.get_child_revealed():
            self.panel.pid = None

    def open_picker(self, pid: str, direction: str, anchor) -> None:
        plugin = self.model.plugin(pid)
        if plugin:
            open_picker(self, plugin, direction, anchor)

    def connect_endpoint(self, plugin: dict, direction: str, cand) -> None:
        pid = plugin["id"]
        src, dst = (cand.key, paths.in_node(pid)) if direction == "in" else (paths.out_node(pid), cand.key)
        duplicate = self.model.topology().with_edge(src, dst).duplicate(src, dst)
        endpoint = cand.endpoint

        def done(ok, result):
            if not ok:
                self.toast(str(result))
                return
            key = cand.key
            if duplicate:
                a, d, path = duplicate
                route = " → ".join(self.model.label(k) for k in path)
                self.toast(f"{self.model.label(d)} will receive {self.model.label(a)} twice: there is already "
                           f"the path {route}.",
                           [("Remove this connection",
                             lambda: self.request("disconnect", plugin=pid, direction=direction, key=key)),
                            ("Keep", None)], sticky=True)
            elif "app" in endpoint:
                self.toast(f"{endpoint['app']} now plays into {plugin['name']} too, wherever else it plays, "
                           "and will next time it starts.")
            elif "rec" in endpoint:
                self.toast(f"{endpoint['rec']} now records {plugin['name']} too, together with what it "
                           "already records, and will next time it starts.")

        self.request("connect", done, plugin=pid, direction=direction, endpoint=cand.endpoint)

    def isolate(self, pid: str, direction: str, ep: dict, keys: list[str] | None = None) -> None:
        """Disconnect an endpoint from everything but the plugins, or only from keys."""
        plugin = self.model.plugin(pid)
        name = self.model.label(ep_key(ep), ep.get("label", ""))

        def done(ok, result):
            if not ok:
                self.toast(str(result))
                return
            away = result["from"]
            if not away:
                self.toast(f"{name} was not connected to anything else.")
                return
            undo = [("Undo", lambda: self.request("reconnect", direction=direction, **result))]
            if keys is not None:
                self.toast(f"{name} disconnected from {', '.join(away)}, and kept so.", undo)
                return
            side = "inputs" if direction == "in" else "outputs"
            plugins = [plugin["name"]] + [p["name"] for p in self.model.state["plugins"] if p["id"] != pid
                                          and any(ep_key(e) == ep_key(ep) for e in p[side])]
            names = ", ".join(plugins)
            text = f"{name} disconnected from {', '.join(away)}: "
            text += (f"it now plays only into {names}." if direction == "in"
                     else f"only {names} {'plays' if len(plugins) == 1 else 'play'} into it now.")
            self.toast(text, undo)

        self.request("isolate", done, plugin=pid, direction=direction, key=ep_key(ep),
                     **({"keys": keys} if keys is not None else {}))

    def disconnect(self, pid: str, direction: str, ep: dict) -> None:
        plugin = self.model.plugin(pid)
        key = ep_key(ep)
        name = self.model.label(key, ep.get("label", ""))

        def done(ok, result):
            if not ok:
                self.toast(str(result))
                return
            undo = [("Undo", lambda: self.request("connect", plugin=pid, direction=direction, endpoint=ep))]
            if "rec" in ep:
                self.toast(f"{name} no longer records {plugin['name']}.", undo)
            elif direction == "in":
                self.toast(f"{plugin['name']} no longer takes from {name}.", undo)
            else:
                self.toast(f"{plugin['name']} no longer sends to {name}.", undo)

        self.request("disconnect", done, plugin=pid, direction=direction, key=key)

    def created(self, pid: str, name: str) -> None:
        self.toast(f"{name} created. Now choose where it takes audio from and where it sends it.")

        def highlight():
            card = self.cards.get(pid)
            if not card:
                return True  # wait for the state that contains it
            card.add_css_class("is-new")
            GLib.timeout_add(2500, lambda: card.remove_css_class("is-new") or False)
            ok, _x, y = card.translate_coordinates(self.list, 0, 0)
            if ok:
                self.scroller.get_vadjustment().set_value(max(0, y - 40))
            return False

        GLib.timeout_add(100, highlight)

    def toast(self, text: str, actions=None, sticky: bool = False) -> None:
        self.toasts.show(text, actions, sticky)

    def _on_key(self, controller, keyval, keycode, state) -> bool:
        if keyval == Gdk.KEY_Escape:
            if self.create.get_visible():
                self.create.close()
                return True
            if self.revealer.get_reveal_child():
                self.close_panel()
                return True
        if keyval in (Gdk.KEY_n, Gdk.KEY_N) and state & Gdk.ModifierType.CONTROL_MASK:
            self.create.open()
            return True
        if keyval in (Gdk.KEY_1, Gdk.KEY_2) and state & Gdk.ModifierType.CONTROL_MASK:
            self.show_tab("plugins" if keyval == Gdk.KEY_1 else "graph")
            return True
        if self.tab == "graph" and state & Gdk.ModifierType.CONTROL_MASK and self.graph.key(keyval):
            return True
        return False

    def _on_close(self, *_):
        for card in self.cards.values():
            card.shutdown()
        return False
