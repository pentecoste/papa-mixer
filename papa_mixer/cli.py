"""papa-ctl: control Papa Mixer from the command line (and i3 key bindings).

    papa-ctl list
    papa-ctl bypass "Voice radio" [on|off|toggle]
    papa-ctl mute "Voice radio" [on|off|toggle]
    papa-ctl preset "Voice radio" Telephone
    papa-ctl volume "Voice radio" in|out 80
"""

from __future__ import annotations

import argparse
import sys

from .engine.ipc import CommandError, request


def find(state: dict, name: str) -> dict:
    wanted = name.casefold()
    for p in state["plugins"]:
        if p["id"] == name or p["name"].casefold() == wanted:
            return p
    raise CommandError(f"No plugin called “{name}”.")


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
    args = parser.parse_args(argv)

    try:
        state = request("state")
        if args.command == "list":
            for plugin in state["plugins"]:
                flags = ["bypass" if plugin["bypass"] else "active"] + (["muted"] if plugin.get("mute") else [])
                print(f"{plugin['name']}  [{', '.join(flags)}, {plugin['status']}]  {plugin['summary']}")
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
    except (ConnectionError, FileNotFoundError):
        print("papa-ctl: the Papa Mixer engine is not running (systemctl --user start papa-mixer)", file=sys.stderr)
        return 1
    except CommandError as e:
        print(f"papa-ctl: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
