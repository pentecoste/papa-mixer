"""The "+" popover: choose what a plugin takes from or sends to.

Choices that would feed the audio back into itself are greyed out."""

from __future__ import annotations

from gi.repository import GLib, Gtk

from .icons import Icon
from .widgets import box, clear, label, vbox


def open_picker(win, plugin: dict, direction: str, anchor: Gtk.Widget) -> None:
    pop = Gtk.Popover(has_arrow=False, position=Gtk.PositionType.BOTTOM)
    pop.add_css_class("papa")
    pop.set_parent(anchor)
    content = vbox(6)
    content.set_size_request(380, -1)
    title = label(f"{'Take from' if direction == 'in' else 'Send to'} · {plugin['name']}", "dialog-title", ellipsize=True)
    title.set_margin_start(8)
    title.set_margin_top(4)
    content.append(title)
    search = Gtk.SearchEntry(placeholder_text="Search")
    search.set_margin_start(4)
    search.set_margin_end(4)
    content.append(search)
    scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_height=True,
                                  max_content_height=460)
    rows = vbox(0)
    scroller.set_child(rows)
    content.append(scroller)
    pop.set_child(content)

    groups = win.model.candidates(plugin, direction)

    def fill(*_):
        clear(rows)
        needle = search.get_text().strip().casefold()
        shown = 0
        for group, items in groups:
            items = [c for c in items if not needle or needle in c.label.casefold() or needle in c.key.casefold()]
            if not items:
                continue
            rows.append(label(group, "group"))
            for c in items:
                rows.append(_row(win, pop, plugin, direction, c))
                shown += 1
        if not shown:
            empty = label("Nothing matches." if needle else "Nothing to connect yet.", "hint")
            empty.set_margin_start(10)
            empty.set_margin_top(8)
            empty.set_margin_bottom(8)
            rows.append(empty)

    search.connect("search-changed", fill)
    search.connect("stop-search", lambda *_: pop.popdown())
    pop.connect("closed", lambda p: GLib.idle_add(p.unparent))
    fill()
    pop.popup()
    search.grab_focus()


def _row(win, pop, plugin, direction, c) -> Gtk.Widget:
    row = Gtk.Button()
    row.add_css_class("pick")
    inner = box(spacing=10)
    inner.append(Icon(c.icon if win.model.online(c.key) else "wait", 16))
    text = vbox(0, hexpand=True)
    text.append(label(c.label, ellipsize=True))
    sub = c.key.removeprefix("app:").removeprefix("rec:") if win.tech else c.sub
    if sub:
        text.append(label(sub, "pick-sub", "mono" if win.tech else "pick-sub", ellipsize=True))
    inner.append(text)
    if c.selected:
        check = Icon("check", 16)
        check.add_css_class("check")
        inner.append(check)
    row.set_child(inner)
    if c.selected or c.blocked:
        row.set_sensitive(False)
    if c.blocked:
        row.add_css_class("is-off")
    row.connect("clicked", lambda *_: (pop.popdown(), win.connect_endpoint(plugin, direction, c)))
    return row
