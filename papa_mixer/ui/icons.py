"""Small line icons drawn with cairo in the widget's text colour, so they
follow the theme and look the same whatever icon theme is installed."""

import math

from gi.repository import Gtk


def _rounded(cr, x, y, w, h, r):
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    cr.close_path()


def _lines(cr, *points):
    cr.move_to(*points[0])
    for p in points[1:]:
        cr.line_to(*p)


def _draw(cr, name):
    """Paths on a 16×16 grid."""
    if name == "mic":
        _rounded(cr, 5.5, 1.5, 5, 8, 2.5)
        cr.new_sub_path()
        cr.arc_negative(8, 7.5, 4.5, math.pi, 0)
        _lines(cr, (8, 12), (8, 14.5))
    elif name == "speaker":
        _lines(cr, (2.5, 6), (5, 6), (8.5, 3), (8.5, 13), (5, 10), (2.5, 10))
        cr.close_path()
        cr.new_sub_path()
        cr.arc(8.5, 8, 3, -0.9, 0.9)
        cr.new_sub_path()
        cr.arc(8.5, 8, 5.3, -0.9, 0.9)
    elif name == "mute":
        _lines(cr, (2.5, 6), (5, 6), (8.5, 3), (8.5, 13), (5, 10), (2.5, 10))
        cr.close_path()
        _lines(cr, (11, 6), (14.5, 10))
        _lines(cr, (14.5, 6), (11, 10))
    elif name == "app":
        _rounded(cr, 2.5, 2.5, 11, 11, 2.5)
        _lines(cr, (6.5, 5.5), (6.5, 10.5), (10.5, 8))
        cr.close_path()
    elif name == "plugin":
        _lines(cr, (1.5, 8), (5, 8))
        _lines(cr, (11, 8), (14.5, 8))
        _rounded(cr, 5, 4, 6, 8, 1.5)
    elif name == "wait":
        cr.new_sub_path()
        cr.arc(8, 8, 6, 0, 2 * math.pi)
        _lines(cr, (8, 4.8), (8, 8), (10.3, 9.4))
    elif name == "check":
        _lines(cr, (3, 8.5), (6, 11.5), (13, 4.5))
    elif name == "close":
        _lines(cr, (4, 4), (12, 12))
        _lines(cr, (12, 4), (4, 12))
    elif name == "up":
        _lines(cr, (8, 13), (8, 3))
        _lines(cr, (4, 7), (8, 3), (12, 7))
    elif name == "down":
        _lines(cr, (8, 3), (8, 13))
        _lines(cr, (4, 9), (8, 13), (12, 9))
    elif name == "plus":
        _lines(cr, (8, 3), (8, 13))
        _lines(cr, (3, 8), (13, 8))
    elif name == "more":
        for y in (3.5, 8, 12.5):
            cr.new_sub_path()
            cr.arc(8, y, 0.9, 0, 2 * math.pi)
        cr.fill()


class Icon(Gtk.DrawingArea):
    def __init__(self, name: str, size: int = 16):
        super().__init__()
        self.name = name
        self.set_content_width(size)
        self.set_content_height(size)
        self.set_valign(Gtk.Align.CENTER)
        self.set_draw_func(self._paint)

    def set_icon(self, name: str) -> None:
        self.name = name
        self.queue_draw()

    def _paint(self, area, cr, width, height):
        c = self.get_color()
        cr.set_source_rgba(c.red, c.green, c.blue, c.alpha)
        scale = min(width, height) / 16
        cr.translate((width - 16 * scale) / 2, (height - 16 * scale) / 2)
        cr.scale(scale, scale)
        cr.set_line_width(1.5)
        cr.set_line_cap(1)   # round
        cr.set_line_join(1)  # round
        _draw(cr, self.name)
        cr.stroke()


def icon_button(name: str, tooltip: str, *classes: str, size: int = 16) -> Gtk.Button:
    button = Gtk.Button()
    button.set_child(Icon(name, size))
    button.set_tooltip_text(tooltip)
    button.update_property([Gtk.AccessibleProperty.LABEL], [tooltip])
    for c in classes or ("icon-btn",):
        button.add_css_class(c)
    return button
