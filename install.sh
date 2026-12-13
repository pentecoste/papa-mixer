#!/bin/sh
# Papa Mixer installer: everything goes in your home, no root needed.
#
#   ./install.sh               install or update (running plugins are not interrupted)
#   ./install.sh --no-voice    the same, without setting up voice conversion (about 5 GB)
#   ./install.sh --no-tts      the same, without setting up text to speech (about 260 MB)
#   ./install.sh --uninstall   remove the program, keep your plugins, settings and voice models
#   ./install.sh --purge       remove the program, your plugins, settings and voice models
set -eu

HERE=$(cd "$(dirname "$0")" && pwd)
PREFIX="$HOME/.local"
LIB="$PREFIX/share/papa-mixer"
BIN="$PREFIX/bin"
UNITS="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
APPS="$PREFIX/share/applications"
ICONS="$PREFIX/share/icons/hicolor/scalable/apps"
FONTS="$PREFIX/share/fonts/papa-mixer"
CONFIG="${XDG_CONFIG_HOME:-$HOME/.config}/papa-mixer"
STATE="${XDG_STATE_HOME:-$HOME/.local/state}/papa-mixer"
DATA="${XDG_DATA_HOME:-$HOME/.local/share}/papa-mixer"  # the runtimes, voice models, Piper's voices
CACHE="${XDG_CACHE_HOME:-$HOME/.cache}/papa-mixer"

say() { printf '%s\n' "$*"; }

uninstall() {
    systemctl --user disable --now papa-mixer.service 2>/dev/null || true
    systemctl --user stop 'papa-mixer-plugin@*' 'papa-mixer-voice@*' 2>/dev/null || true
    # The plugins' sockets live in PipeWire itself, until it restarts: remove them now.
    pw-dump 2>/dev/null | python3 -c '
import json, sys
for o in json.load(sys.stdin):
    if o.get("type", "").endswith("Node") and (o.get("info") or {}).get("props", {}).get("papa.part") == "socket":
        print(o["id"])' | while read -r id; do pw-cli destroy "$id" >/dev/null 2>&1 || true; done
    rm -f "$UNITS/papa-mixer.service" "$UNITS/papa-mixer-plugin@.service" "$UNITS/papa-mixer-voice@.service"
    systemctl --user daemon-reload
    rm -rf "$LIB/papa_mixer" "$DATA/voice-runtime" "$DATA/tts-runtime" "$CACHE" "$FONTS"
    rmdir "$LIB" "$DATA" 2>/dev/null || true
    rm -f "$BIN/papa-mixer" "$BIN/papa-mixerd" "$BIN/papa-ctl" "$BIN/papa-mixer-voice" "$APPS/papa-mixer.desktop" \
        "$ICONS/papa-mixer.svg"
    say "Papa Mixer removed."
}

voice=yes
tts=yes
for arg in "$@"; do
    case "$arg" in
        --uninstall)
            uninstall
            say "Your plugins and settings are still in $CONFIG."
            [ -d "$DATA/voices" ] && say "Your voice models are still in $DATA/voices."
            exit 0 ;;
        --purge)
            uninstall
            rm -rf "$CONFIG" "$STATE" "$DATA"
            say "Plugins, settings and voice models removed too."
            exit 0 ;;
        --no-voice) voice=no ;;
        --no-tts) tts=no ;;
        *) say "usage: $0 [--no-voice] [--no-tts] | --uninstall | --purge"; exit 2 ;;
    esac
done

missing=""
for tool in python3 pipewire pw-dump pw-link pw-cli pw-metadata pw-record wpctl systemctl; do
    command -v "$tool" >/dev/null 2>&1 || missing="$missing $tool"
done
python3 -c 'import gi; gi.require_version("Gtk", "4.0"); from gi.repository import Gtk' 2>/dev/null \
    || missing="$missing python-gobject+gtk4"
if [ -n "$missing" ]; then
    say "Missing:$missing"
    say "On Arch: sudo pacman -S pipewire wireplumber python-gobject gtk4"
    exit 1
fi

mkdir -p "$LIB" "$BIN" "$UNITS" "$APPS" "$ICONS" "$FONTS"

rm -rf "$LIB/papa_mixer"
cp -r "$HERE/papa_mixer" "$LIB/"
find "$LIB" -name __pycache__ -type d -prune -exec rm -rf {} +
find "$LIB/papa_mixer/native" -name '*.so*' -delete
# Pitch, chorus and bitcrusher are plugins of Papa Mixer's own, in C: built here, in a second.
# (From $LIB: python3 -m looks in the current folder first, and that may be this one.)
(cd "$LIB" && python3 -m papa_mixer.native) || true

wrapper() {  # name, python module
    cat > "$BIN/$1" <<EOF
#!/bin/sh
PYTHONPATH="$LIB\${PYTHONPATH:+:\$PYTHONPATH}" exec python3 -m $2 "\$@"
EOF
    chmod +x "$BIN/$1"
}
wrapper papa-mixer papa_mixer.ui.app
wrapper papa-mixerd papa_mixer.engine.daemon
wrapper papa-ctl papa_mixer.cli
wrapper papa-mixer-voice papa_mixer.voice.launch

cp "$HERE/systemd/papa-mixer.service" "$HERE/systemd/papa-mixer-plugin@.service" \
    "$HERE/systemd/papa-mixer-voice@.service" "$UNITS/"
cp "$HERE/data/papa-mixer.svg" "$ICONS/"
sed "s|@BIN@|$BIN|" "$HERE/data/papa-mixer.desktop" > "$APPS/papa-mixer.desktop"

# The typefaces of the interface (SIL Open Font License), from Google Fonts.
fonts_url="https://raw.githubusercontent.com/google/fonts/main/ofl"
for f in "instrumentsans/InstrumentSans%5Bwdth,wght%5D.ttf InstrumentSans.ttf" \
         "bricolagegrotesque/BricolageGrotesque%5Bopsz,wdth,wght%5D.ttf BricolageGrotesque.ttf" \
         "jetbrainsmono/JetBrainsMono%5Bwght%5D.ttf JetBrainsMono.ttf"; do
    src=${f% *}; dst=${f#* }
    [ -s "$FONTS/$dst" ] && continue
    curl -sfL --max-time 30 -o "$FONTS/$dst.part" "$fonts_url/$src" && mv "$FONTS/$dst.part" "$FONTS/$dst" \
        || { rm -f "$FONTS/$dst.part"; say "Could not download $dst: the app will use your default fonts."; }
done
command -v fc-cache >/dev/null && fc-cache -f "$FONTS" >/dev/null 2>&1 || true

# Voice conversion runs with a Python of its own, with torch: set up (or checked) here.
if [ "$voice" = yes ]; then
    (cd "$LIB" && python3 -m papa_mixer.voice.install) \
        || say "Everything else is installed. To try voice conversion again: ./install.sh"
fi

# Text to speech: Piper in a small Python of its own, and two Italian voices.
if [ "$tts" = yes ]; then
    (cd "$LIB" && python3 -m papa_mixer.tts.install) \
        || say "Everything else is installed. To try text to speech again: ./install.sh"
fi

systemctl --user daemon-reload
# Voice conversion that is running goes on with the new code (a few seconds of silence).
systemctl --user try-restart 'papa-mixer-voice@*.service' 2>/dev/null || true
systemctl --user enable papa-mixer.service >/dev/null 2>&1
# Restarting the engine does not interrupt the plugins: they are separate units.
systemctl --user restart papa-mixer.service

say "Papa Mixer installed."
say "  app:     papa-mixer (also in the launcher)"
say "  engine:  systemctl --user status papa-mixer"
say "  control: papa-ctl list | bypass NAME | preset NAME PRESET | volume NAME in|out PERCENT | say NAME TEXT | voice next|previous|off"
case ":$PATH:" in *":$BIN:"*) ;; *) say "Note: $BIN is not in your PATH." ;; esac
