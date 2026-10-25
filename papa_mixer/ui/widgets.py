"""Small widgets: labels, the level meter, the frequency response, toasts."""

from __future__ import annotations

import array
import math
import os
import signal
import subprocess

from gi.repository import GLib, Gtk, Pango

from .. import effects, paths
from . import theme
from .icons import Icon


def label(text: str = "", *classes: str, xalign: float = 0.0, wrap: bool = False, ellipsize: bool = False,
          **props) -> Gtk.Label:
    lab = Gtk.Label(label=text, xalign=xalign, **props)
    for c in classes:
        lab.add_css_class(c)
    if wrap:
        lab.set_wrap(True)
        lab.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
    if ellipsize:
        lab.set_ellipsize(Pango.EllipsizeMode.END)
    return lab


def button(text: str, *classes: str, on_click=None) -> Gtk.Button:
    b = Gtk.Button(label=text)
    for c in classes or ("btn",):
        b.add_css_class(c)
    if on_click:
        b.connect("clicked", lambda *_: on_click())
    return b


def box(spacing: int = 0, *classes: str, orientation=Gtk.Orientation.HORIZONTAL, **props) -> Gtk.Box:
    b = Gtk.Box(orientation=orientation, spacing=spacing, **props)
    for c in classes:
        b.add_css_class(c)
    return b


def vbox(spacing: int = 0, *classes: str, **props) -> Gtk.Box:
    return box(spacing, *classes, orientation=Gtk.Orientation.VERTICAL, **props)


def clear(container) -> None:
    child = container.get_first_child()
    while child:
        nxt = child.get_next_sibling()
        container.remove(child)
        child = nxt


def volume_text(percent: int) -> str:
    if percent <= 0:
        return f"{percent} % · −∞ dB"
    db = 60 * math.log10(percent / 100)
    sign = "+" if db > 0.05 else ("−" if db < -0.05 else "")
    return f"{percent} % · {sign}{abs(db):.1f} dB"


class Meter(Gtk.DrawingArea):
    """Peak meter for a plugin's output. It records only while it is shown,
    as a capture stream named "papa-mixer.meter.<plugin>"."""

    def __init__(self, palette_ref):
        super().__init__()
        self.palette_ref = palette_ref
        self.set_content_width(96)
        self.set_content_height(13)
        self.set_draw_func(self._paint)
        self.levels = [0.0, 0.0]
        self.proc = None
        self.watch = None
        self.timer = None
        self.target = None
        self.connect("unrealize", lambda *_: self.stop())

    def start(self, plugin_id: str, name: str) -> None:
        target = paths.out_node(plugin_id)
        if self.proc and self.target == target:
            return
        self.stop()
        self.target = target
        props = (f'{{ node.name = "{paths.METER_PREFIX}{plugin_id}" node.description = "Papa Mixer meter: {name}" '
                 'media.name = "Level meter" node.dont-reconnect = true node.dont-fallback = true }')
        try:
            self.proc = subprocess.Popen(
                ["pw-record", "--target", target, "--raw", "--format", "f32", "--channels", "2", "--rate", "48000",
                 "--latency", "20ms", "-P", props, "-"],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except OSError:
            self.proc = None
            return
        fd = self.proc.stdout.fileno()
        os.set_blocking(fd, False)
        self.watch = GLib.io_add_watch(fd, GLib.PRIORITY_DEFAULT, GLib.IOCondition.IN | GLib.IOCondition.HUP, self._read)
        self.timer = GLib.timeout_add(33, self._decay)

    def stop(self) -> None:
        if self.watch:
            GLib.source_remove(self.watch)
            self.watch = None
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = None
        if self.proc:
            try:
                self.proc.send_signal(signal.SIGTERM)
                self.proc.wait(timeout=1)
            except (OSError, subprocess.TimeoutExpired):
                self.proc.kill()
            self.proc = None
        self.target = None
        self.levels = [0.0, 0.0]

    def _read(self, fd, condition):
        try:
            data = os.read(fd, 1 << 16)
        except BlockingIOError:
            return True
        except OSError:
            data = b""
        if not data:
            self.watch = None
            return False
        data = data[: len(data) - len(data) % 8]
        samples = array.array("f", data)
        for ch in (0, 1):
            peak = max((abs(s) for s in samples[ch::2]), default=0.0)
            self.levels[ch] = max(self.levels[ch], peak)
        return True

    def _decay(self):
        self.queue_draw()
        self.levels = [v * 0.82 for v in self.levels]
        return True

    def _paint(self, area, cr, width, height):
        pal = self.palette_ref()
        bar_h = (height - 3) / 2
        for ch, level in enumerate(self.levels):
            y = ch * (bar_h + 3)
            cr.set_source_rgba(*theme.rgba(pal["chip"]))
            cr.rectangle(0, y, width, bar_h)
            cr.fill()
            # -60 dB .. 0 dB across the bar
            db = 20 * math.log10(level) if level > 1e-6 else -120
            frac = max(0.0, min(1.0, (db + 60) / 60))
            for start, end, color in ((0, 0.68, "meter_lo"), (0.68, 0.88, "meter_hi"), (0.88, 1.0, "meter_clip")):
                if frac > start:
                    cr.set_source_rgba(*theme.rgba(pal[color]))
                    cr.rectangle(start * width, y, (min(frac, end) - start) * width, bar_h)
                    cr.fill()


class Curve(Gtk.DrawingArea):
    """The frequency response of a chain's filters, drawn to the same scale
    as PipeWire computes them."""

    TOP, BOTTOM = 12.0, -30.0

    def __init__(self, palette_ref):
        super().__init__()
        self.palette_ref = palette_ref
        self.stages = []
        self.set_content_height(150)
        self.set_hexpand(True)
        self.set_draw_func(self._paint)

    def set_chain(self, chain: list[dict]) -> None:
        stages = []
        for fx in chain:
            effect = effects.get(fx["type"])
            if effect:
                stages += [effects.coefficients(b) for b in effect.response(effect.values(fx.get("params", {})))]
        self.stages = stages
        self.queue_draw()

    def _paint(self, area, cr, width, height):
        pal = self.palette_ref()
        left, right, top, bottom = 34, width - 10, 10, height - 20

        def fx(f):
            return left + (right - left) * math.log10(f / 20) / 3

        def fy(db):
            db = max(self.BOTTOM, min(self.TOP, db))
            return top + (bottom - top) * (self.TOP - db) / (self.TOP - self.BOTTOM)

        cr.set_line_width(1)
        cr.set_source_rgba(*theme.rgba(pal["line"]))
        for f in (50, 100, 200, 500, 1000, 2000, 5000, 10000):
            cr.move_to(round(fx(f)) + 0.5, top)
            cr.line_to(round(fx(f)) + 0.5, bottom)
        for db in (12, -12, -24):
            cr.move_to(left, round(fy(db)) + 0.5)
            cr.line_to(right, round(fy(db)) + 0.5)
        cr.stroke()
        cr.set_source_rgba(*theme.rgba(pal["line_strong"]))
        cr.move_to(left, round(fy(0)) + 0.5)
        cr.line_to(right, round(fy(0)) + 0.5)
        cr.stroke()

        cr.select_font_face(theme.MONO.split(",")[0].strip('"'))
        cr.set_font_size(9)
        cr.set_source_rgba(*theme.rgba(pal["faint"]))
        for db in (12, 0, -12, -24):
            text = f"+{db}" if db > 0 else ("0" if db == 0 else f"−{-db}")
            ext = cr.text_extents(text)
            cr.move_to(left - 5 - ext.width, fy(db) + 3)
            cr.show_text(text)
        for f, text in ((100, "100 Hz"), (1000, "1 kHz"), (10000, "10 kHz")):
            ext = cr.text_extents(text)
            cr.move_to(fx(f) - ext.width / 2, bottom + 13)
            cr.show_text(text)

        points = []
        steps = max(60, int(right - left) // 2)
        for i in range(steps + 1):
            f = 20 * 10 ** (3 * i / steps)
            points.append((fx(f), fy(effects.magnitude_db(self.stages, f))))
        cr.move_to(left, bottom)
        for x, y in points:
            cr.line_to(x, y)
        cr.line_to(right, bottom)
        cr.close_path()
        cr.set_source_rgba(*theme.rgba(pal["accent_soft"]))
        cr.fill()
        cr.move_to(*points[0])
        for x, y in points[1:]:
            cr.line_to(x, y)
        cr.set_source_rgba(*theme.rgba(pal["accent"]))
        cr.set_line_width(2)
        cr.stroke()


class Toasts(Gtk.Box):
    """Messages at the bottom of the window, with optional actions."""

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.set_halign(Gtk.Align.CENTER)
        self.set_valign(Gtk.Align.END)
        self.set_margin_bottom(16)
        self.set_size_request(min(520, 520), -1)

    def show(self, text: str, actions: list[tuple[str, object]] | None = None, sticky: bool = False) -> None:
        actions = actions or []
        while self._count() >= 3:
            self.remove(self.get_first_child())
        toast = vbox(8, "toast")
        toast.append(label(text, wrap=True))
        if actions:
            row = box(spacing=8)
            for n, (text_, fn) in enumerate(actions):
                b = button(text_, "btn", *(["primary"] if n == 0 else []))
                b.connect("clicked", lambda _b, fn=fn: (fn and fn(), self._remove(toast)))
                row.append(b)
            toast.append(row)
        self.append(toast)
        if not sticky:
            GLib.timeout_add(7000 if actions else 4500, lambda: self._remove(toast) or False)

    def _count(self) -> int:
        n, child = 0, self.get_first_child()
        while child:
            n += 1
            child = child.get_next_sibling()
        return n

    def _remove(self, toast) -> None:
        if toast.get_parent() is self:
            self.remove(toast)


def chip_icon(kind: str, online: bool) -> Icon:
    name = "wait" if not online else {"source": "mic", "sink": "speaker", "app": "app", "rec": "app", "plugin": "plugin"}.get(kind, "plugin")
    icon = Icon(name, 15)
    icon.add_css_class("chip-icon")
    return icon
