"""papa-ctl: control Papa Mixer from the command line (and i3 key bindings).

    papa-ctl list
    papa-ctl bypass "Voice radio" [on|off|toggle]
    papa-ctl mute "Voice radio" [on|off|toggle]
    papa-ctl preset "Voice radio" Telephone
    papa-ctl volume "Voice radio" in|out 80
    papa-ctl say "Voice radio" Ciao a tutti      (no text, or -: read it from stdin)
    papa-ctl say "Voice radio" --stop
    papa-ctl voice next|previous|off             (the voice keys: the plugin and its voices are
                                                  chosen in the app; shows a notification)
"""

from __future__ import annotations

import argparse
import subprocess
import sys

from . import paths
from .engine.ipc import CommandError, request

NOTICE_ID = paths.RUNTIME_DIR / "papa-mixer-voice-notice"  # one notification, replaced at every key


def find(state: dict, name: str) -> dict:
    wanted = name.casefold()
    for p in state["plugins"]:
        if p["id"] == name or p["name"].casefold() == wanted:
            return p
    raise CommandError(f"No plugin called “{name}”.")


def notify(title: str, text: str) -> None:
    """A short desktop notification, replacing the one of the key pressed before."""
    try:
        last = NOTICE_ID.read_text().strip()
    except OSError:
        last = ""
    command = ["notify-send", "--app-name=Papa Mixer", "--icon=audio-input-microphone", "--expire-time=1500",
               "--transient", "--print-id", title, text]
    if last.isdigit():
        command[1:1] = [f"--replace-id={last}"]
    try:
        out = subprocess.run(command, capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return
    if out.isdigit():
        NOTICE_ID.write_text(out)


def voice(state: dict, action: str) -> None:
    keys = state.get("voice_keys", {})
    plugin = next((p for p in state["plugins"] if p["id"] == keys.get("plugin")), None)
    if action == "off":
        if not plugin:
            raise CommandError("No plugin for the voice keys: choose one in Papa Mixer (a plugin's VOICE KEYS).")
        off = not plugin["bypass"]
        request("update", plugin=plugin["id"], bypass=off)
        name, text = plugin["name"], "Effects off" if off else (keys.get("at") or plugin["summary"])
    else:
        result = request("voice_step", step=1 if action == "next" else -1)
        name, text = result["plugin"], result["voice"]
    print(f"{name}: {text}")
    notify(name, text)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="papa-ctl", description="Control Papa Mixer plugins.")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="show the plugins")
    b = sub.add_parser("bypass", help="let the audio through without effects")
    b.add_argument("plugin")
    b.add_argument("mode", nargs="?", choices=("on", "off", "toggle"), default="toggle")
    m = sub.add_parser("mute", help="let nothing out of a plugin")
    m.add_argument("plugin")
    m.add_argument("mode", nargs="?", choices=("on", "off", "toggle"), default="toggle")
    p = sub.add_parser("preset", help="replace a plugin's effects with a preset")
    p.add_argument("plugin")
    p.add_argument("preset")
    v = sub.add_parser("volume", help="set a plugin's input or output volume")
    v.add_argument("plugin")
    v.add_argument("side", choices=("in", "out"))
    v.add_argument("percent", type=int)
    s = sub.add_parser("say", help="say a text into a plugin, through its effects (text to speech)")
    s.add_argument("plugin")
    s.add_argument("text", nargs="*", help="what to say; nothing or - to read it from stdin")
    s.add_argument("--stop", action="store_true", help="stop saying")
    k = sub.add_parser("voice", help="the voice keys: next or previous voice, or effects off and on again")
    k.add_argument("action", choices=("next", "previous", "off"))
    args = parser.parse_args(argv)

    try:
        state = request("state")
        if args.command == "list":
            for plugin in state["plugins"]:
                flags = ["bypass" if plugin["bypass"] else "active"] + (["muted"] if plugin.get("mute") else [])
                print(f"{plugin['name']}  [{', '.join(flags)}, {plugin['status']}]  {plugin['summary']}")
            return 0
        if args.command == "voice":
            voice(state, args.action)
            return 0
        plugin = find(state, args.plugin)
        if args.command == "bypass":
            on = {"on": True, "off": False, "toggle": not plugin["bypass"]}[args.mode]
            request("update", plugin=plugin["id"], bypass=on)
            print(f"{plugin['name']}: {'bypass' if on else 'active'}")
        elif args.command == "mute":
            on = {"on": True, "off": False, "toggle": not plugin.get("mute", False)}[args.mode]
            request("update", plugin=plugin["id"], mute=on)
            print(f"{plugin['name']}: {'muted' if on else 'unmuted'}")
        elif args.command == "preset":
            chain = next((c for n, c in state["presets"].items() if n.casefold() == args.preset.casefold()), None)
            if chain is None:
                raise CommandError(f"No preset called “{args.preset}”. Presets: {', '.join(state['presets'])}")
            request("set_chain", plugin=plugin["id"], chain=chain)
        elif args.command == "volume":
            request("update", plugin=plugin["id"], **{f"volume_{args.side}": args.percent})
        elif args.command == "say":
            if args.stop:
                request("say_stop", plugin=plugin["id"])
            else:
                text = " ".join(args.text) if args.text not in ([], ["-"]) else sys.stdin.read()
                request("say", plugin=plugin["id"], text=text)
    except (ConnectionError, FileNotFoundError, CommandError) as e:
        message = (str(e) if isinstance(e, CommandError)
                   else "The Papa Mixer engine is not running (systemctl --user start papa-mixer)")
        print(f"papa-ctl: {message}", file=sys.stderr)
        if args.command == "voice":  # pressed a key: say why nothing happened
            notify("Papa Mixer", message)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
