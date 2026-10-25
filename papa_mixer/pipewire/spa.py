"""Writing SPA-JSON, the relaxed JSON dialect of PipeWire config files."""

import re

_BARE = re.compile(r"[A-Za-z0-9_.\-]+")


def _string(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


def _key(k: str) -> str:
    return k if _BARE.fullmatch(k) else _string(k)


def dumps(value, indent: int = 0) -> str:
    pad, inner = "    " * indent, "    " * (indent + 1)
    if isinstance(value, dict):
        if not value:
            return "{ }"
        items = "\n".join(f"{inner}{_key(k)} = {dumps(v, indent + 1)}" for k, v in value.items())
        return "{\n" + items + "\n" + pad + "}"
    if isinstance(value, (list, tuple)):
        if not value:
            return "[ ]"
        if all(isinstance(v, (str, int, float)) and not isinstance(v, bool) for v in value) and len(value) <= 8:
            return "[ " + " ".join(dumps(v) for v in value) + " ]"
        items = "\n".join(inner + dumps(v, indent + 1) for v in value)
        return "[\n" + items + "\n" + pad + "]"
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, float):
        return repr(round(value, 9))
    if isinstance(value, int):
        return str(value)
    return _string(str(value))
