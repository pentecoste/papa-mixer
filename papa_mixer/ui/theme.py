"""Colours and the stylesheet. The palette lives here so that the CSS and
the hand-drawn widgets (meters, curves, icons) agree."""

from string import Template

LIGHT = {
    "bg": "#e4e7ec", "win": "#f6f7f9", "hb": "#eceef2", "card": "#ffffff", "chip": "#f0f2f5",
    "line": "#d3d8e0", "line_strong": "#b4bcc8", "fg": "#1a1e26", "muted": "#5b6474", "faint": "#8d95a3",
    "accent": "#b45309", "accent_soft": "#fcebd8", "on_accent": "#ffffff", "danger": "#b42318",
    "meter_lo": "#3f9a62", "meter_hi": "#d08a1a", "meter_clip": "#c2410c",
    "scrim": "rgba(20,24,32,0.35)", "shadow": "rgba(20,24,32,0.14)",
}
DARK = {
    "bg": "#0e1014", "win": "#171a20", "hb": "#1c2027", "card": "#20242c", "chip": "#282d36",
    "line": "#2f3540", "line_strong": "#4a5260", "fg": "#e7eaef", "muted": "#a0a8b6", "faint": "#6f7886",
    "accent": "#f0a04b", "accent_soft": "#3a2915", "on_accent": "#1a1206", "danger": "#f07a6c",
    "meter_lo": "#4fbf7e", "meter_hi": "#e7a93a", "meter_clip": "#f0743e",
    "scrim": "rgba(0,0,0,0.55)", "shadow": "rgba(0,0,0,0.45)",
}

DISPLAY = '"Bricolage Grotesque", "Instrument Sans", "Noto Sans", sans-serif'
BODY = '"Instrument Sans", "Noto Sans", sans-serif'
MONO = '"JetBrains Mono", "JetBrainsMono Nerd Font", "DejaVu Sans Mono", monospace'

CSS = Template("""
window.papa { background: $win; color: $fg; font-family: $body; font-size: 14px; }
window.papa * { -gtk-icon-shadow: none; }
.mono { font-family: $mono; }

.hb { background: $hb; border-bottom: 1px solid $line; padding: 10px 12px 10px 18px; }
.title { font-family: $display; font-weight: 700; font-size: 19px; letter-spacing: -0.2px; }
.subbar { border-bottom: 1px solid $line; padding: 9px 18px; font-size: 13px; }
.summary { font-weight: 500; }
.offline { color: $danger; font-weight: 500; }
.empty { color: $muted; padding: 48px 16px; }

button.btn { background: $card; border: 1px solid $line; border-radius: 8px; padding: 6px 12px;
  color: $fg; box-shadow: none; min-height: 0; font-weight: 500; }
button.btn:hover { border-color: $line_strong; background: $card; }
button.btn.primary { background: $accent; border-color: $accent; color: $on_accent; font-weight: 600; }
button.btn.primary:hover { background: shade($accent, 1.05); }
button.btn.danger { color: $danger; }
button.btn.danger-solid { background: $danger; border-color: $danger; color: $card; font-weight: 600; }
button.btn:checked { border-color: $accent; background: $accent_soft; font-weight: 600; }
.tabs { margin-right: 8px; }
.tabs button.tab { border-radius: 0; padding: 5px 14px; }
.tabs button.tab:first-child { border-radius: 8px 0 0 8px; border-right-width: 0; }
.tabs button.tab:last-child { border-radius: 0 8px 8px 0; }
.tabs button.tab:checked { border-right-width: 1px; }
.tabs button.tab:first-child:checked + button.tab { border-left-width: 0; }
button.icon-btn { min-width: 32px; min-height: 32px; padding: 0; border-radius: 8px; background: none;
  border: none; box-shadow: none; color: $muted; }
button.icon-btn:hover { background: $chip; color: $fg; }
button.icon-btn:disabled { opacity: 0.35; background: none; }
button.icon-btn.small { min-width: 28px; min-height: 28px; }
button.icon-btn.mute:checked { background: $accent_soft; color: $danger; }
menubutton.icon-btn > button { min-width: 32px; min-height: 32px; padding: 0; border-radius: 8px; background: none;
  border: none; box-shadow: none; color: $muted; }
menubutton.icon-btn > button:hover, menubutton.icon-btn > button:checked { background: $chip; color: $fg; }
menubutton.btn > button { background: $card; border: 1px solid $line; border-radius: 8px; padding: 6px 12px;
  color: $fg; box-shadow: none; min-height: 0; font-weight: 500; }
menubutton.btn > button:hover { border-color: $line_strong; }
popover.papa checkbutton { color: $fg; }
popover.papa checkbutton check { border-radius: 4px; border: 1px solid $line_strong; background: $card; }
popover.papa checkbutton check:checked { background: $accent; border-color: $accent; color: $on_accent; }
scrollbar slider { border-radius: 99px; }

.list { padding: 16px; }
.card { background: $card; border: 1px solid $line; border-radius: 10px; padding: 14px 16px 12px; }
.card.is-new { border-color: $accent; }
.led { min-width: 10px; min-height: 10px; border-radius: 99px; background: $accent;
  box-shadow: 0 0 0 3px $accent_soft; }
.card.is-bypass .led { background: $faint; box-shadow: 0 0 0 3px $chip; }
.card.is-starting .led { background: $line_strong; box-shadow: 0 0 0 3px $chip; }
.card.is-failed .led { background: $danger; box-shadow: none; }
button.name { background: none; border: none; box-shadow: none; padding: 0; min-height: 0;
  font-family: $display; font-weight: 700; font-size: 17px; color: $fg; }
button.name:hover label { text-decoration-line: underline; }
.card.is-bypass button.name { color: $muted; }
button.chain-sum { background: none; border: none; box-shadow: none; padding: 2px 0; min-height: 0;
  color: $muted; font-size: 13px; font-weight: 400; }
button.chain-sum:hover { color: $fg; }
.failed-text { color: $danger; font-size: 13px; }
.sw-label { color: $muted; font-size: 13px; }

switch { background: $line_strong; border: none; border-radius: 99px; min-width: 34px; min-height: 20px;
  padding: 0; box-shadow: none; outline: none; }
switch:checked { background: $accent; }
switch slider { background: $card; border: none; border-radius: 99px; min-width: 16px; min-height: 16px;
  margin: 2px; box-shadow: none; }
switch image { color: transparent; }

.row-label { font-size: 11px; color: $muted; font-weight: 600; letter-spacing: 0.8px; }
.drop-ok { background: $accent_soft; border-radius: 12px; box-shadow: inset 0 0 0 1px $accent; }
.card.is-muted .f-val.volume_out { color: $danger; }
flowbox.chips flowboxchild { padding: 0; background: none; border: none; outline: none; }
.chip { background: $chip; border: 1px solid $line; border-radius: 99px; padding: 2px 3px 2px 9px; font-size: 13px; }
.chip.wait { background: none; border-style: dashed; color: $muted; }
.chip.current { background: $accent_soft; border-color: $accent; }
.chip .note { color: $faint; font-size: 12px; }
.chip-icon { color: $muted; }
button.chip-x { min-width: 20px; min-height: 20px; padding: 0; border-radius: 99px; background: none;
  border: none; box-shadow: none; color: $faint; }
button.chip-x:hover { background: $line; color: $fg; }
button.add { min-width: 30px; min-height: 24px; padding: 0 9px; border: 1px dashed $line_strong; border-radius: 99px;
  background: none; color: $accent; font-weight: 700; font-size: 15px; box-shadow: none; }
button.add:hover { border-color: $accent; background: $accent_soft; }
.none { color: $faint; font-size: 13px; }

.faders { border-top: 1px solid $line; padding-top: 9px; }
.f-label { font-size: 12px; color: $muted; }
.f-val { font-family: $mono; font-size: 12px; color: $muted; }
scale { padding: 6px 0; }
scale trough { background: $line; min-height: 4px; border-radius: 2px; border: none; box-shadow: none; }
scale highlight { background: $accent; border-radius: 2px; border: none; min-height: 4px; min-width: 0; margin: 0; }
scale slider { background: $card; border: 1px solid $line_strong; min-width: 14px; min-height: 14px;
  border-radius: 99px; box-shadow: none; margin: -6px; }
scale:hover slider { border-color: $accent; }
button.meter-btn { background: none; border: 1px solid $line; border-radius: 6px; padding: 4px 8px; min-height: 0;
  font-size: 12px; color: $muted; box-shadow: none; font-weight: 400; }
button.meter-btn:hover { border-color: $line_strong; color: $fg; }

.scrim { background: $scrim; }
.sheet { background: $win; border-left: 1px solid $line; box-shadow: -8px 0 28px $shadow; }
.sheet-inner { padding: 14px 18px 28px 18px; }
entry.name-input { font-family: $display; font-weight: 700; font-size: 21px; background: none; border: 1px solid transparent;
  box-shadow: none; outline: none; padding: 2px 6px; margin-left: -6px; min-height: 0; color: $fg; }
entry.name-input:hover, entry.name-input:focus-within { border-color: $line; background: $card; }
.tech-line { color: $faint; font-size: 12px; font-family: $mono; }
.sec-title { font-size: 11px; color: $muted; font-weight: 600; letter-spacing: 0.9px; }
.flash { font-family: $mono; font-size: 11px; color: $accent; background: $accent_soft; border-radius: 4px; padding: 1px 6px; }
.hint { color: $muted; font-size: 13px; }
.fx { background: $card; border: 1px solid $line; border-radius: 8px; padding: 8px 10px 10px; }
.fx-n { min-width: 20px; min-height: 20px; border-radius: 99px; background: $chip; font-family: $mono;
  font-size: 11px; color: $muted; }
.fx-name { font-weight: 600; }
.param-label { color: $muted; font-size: 13px; }
.param-val { font-family: $mono; font-size: 12px; }
.curve-frame { background: $card; border: 1px solid $line; border-radius: 8px; }
.confirm { background: $card; border: 1px solid $line; border-radius: 8px; padding: 12px; }
entry.field { background: $card; border: 1px solid $line; border-radius: 8px; box-shadow: none; outline: none;
  min-height: 0; padding: 6px 10px; color: $fg; }
entry.field:focus-within { border-color: $accent; }
dropdown button { background: $card; border: 1px solid $line; border-radius: 8px; box-shadow: none; min-height: 0;
  padding: 5px 8px; color: $fg; }
dropdown popover > contents { background: $card; color: $fg; border: 1px solid $line; border-radius: 10px;
  box-shadow: none; padding: 4px; font-family: $body; font-size: 14px; }
dropdown popover listview { background: none; color: $fg; }
dropdown popover listview > row { padding: 6px 8px; border-radius: 6px; }
dropdown popover listview > row:hover, dropdown popover listview > row:selected { background: $chip; color: $fg; }

.modal-scrim { background: $scrim; }
.dialog { background: $win; border: 1px solid $line; border-radius: 12px; box-shadow: 0 10px 32px $shadow; }
.dialog-title { font-family: $display; font-weight: 700; font-size: 18px; }
.dialog-foot { border-top: 1px solid $line; padding-top: 10px; }

/* Popovers are separate surfaces: they do not inherit the window's font.
   No shadow: without a compositor it would be drawn as a black frame. */
popover.papa { font-family: $body; font-size: 14px; color: $fg; box-shadow: none; }
popover.papa > contents { background: $win; border: 1px solid $line_strong; border-radius: 10px; padding: 6px;
  box-shadow: none; color: $fg; }
popover.papa entry { background: $card; border: 1px solid $line; border-radius: 8px; box-shadow: none; outline: none;
  min-height: 0; padding: 4px 8px; color: $fg; }
.group { font-size: 11px; color: $muted; font-weight: 600; letter-spacing: 0.9px; margin: 10px 8px 4px 8px; }
button.pick { background: none; border: none; box-shadow: none; border-radius: 8px; padding: 7px 10px; min-height: 0;
  font-weight: 400; color: $fg; }
button.pick:hover { background: $chip; }
button.pick:disabled { background: none; }
button.pick:disabled label { color: $fg; }
button.pick.is-off { opacity: 0.36; }
.pick-sub { color: $faint; font-size: 12px; }
.check { color: $accent; }
button.menu-item { background: none; border: none; box-shadow: none; border-radius: 6px; padding: 7px 10px;
  min-height: 0; font-weight: 400; color: $fg; }
button.menu-item:hover { background: $chip; }

.toast { background: $fg; border-radius: 10px; padding: 10px 14px; box-shadow: 0 8px 24px $shadow; }
.toast label { color: $win; font-size: 13px; }
.toast button.btn { background: transparent; color: $win; border-color: alpha($win, 0.35); padding: 4px 10px; }
.toast button.btn label { color: $win; }
.toast button.btn.primary { background: $accent; border-color: $accent; }
.toast button.btn.primary label { color: $on_accent; }
""")


def stylesheet(palette: dict) -> str:
    return CSS.substitute(palette, display=DISPLAY, body=BODY, mono=MONO)


def rgba(hex_or_rgba: str, alpha: float = 1.0) -> tuple[float, float, float, float]:
    s = hex_or_rgba.strip()
    if s.startswith("#"):
        return int(s[1:3], 16) / 255, int(s[3:5], 16) / 255, int(s[5:7], 16) / 255, alpha
    parts = s[s.index("(") + 1:s.index(")")].split(",")
    r, g, b = (float(p) / 255 for p in parts[:3])
    return r, g, b, float(parts[3]) if len(parts) > 3 else alpha
