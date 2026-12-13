"""Where Papa Mixer keeps its files, and how its PipeWire objects are named."""

import os
from pathlib import Path


def _xdg(var: str, default: str) -> Path:
    value = os.environ.get(var)
    return Path(value) if value else Path.home() / default


CONFIG_DIR = _xdg("XDG_CONFIG_HOME", ".config") / "papa-mixer"
CONFIG_FILE = CONFIG_DIR / "config.json"
UI_FILE = CONFIG_DIR / "ui.json"
GRAPH_FILE = CONFIG_DIR / "graph.json"  # where the boxes of the Graph tab were put, and the view

STATE_DIR = _xdg("XDG_STATE_HOME", ".local/state") / "papa-mixer"
PLUGIN_CONF_DIR = STATE_DIR / "plugins"
IR_DIR = STATE_DIR / "ir"

DATA_DIR = _xdg("XDG_DATA_HOME", ".local/share") / "papa-mixer"
VOICES_DIR = DATA_DIR / "voices"  # voice models (.pth, and their .index) to choose from
# What voice conversion runs with (see voice.install): its own Python with
# torch, and the two base models every RVC voice needs.
VOICE_RUNTIME = DATA_DIR / "voice-runtime"
VOICE_ASSETS = VOICE_RUNTIME / "assets"
# Text to speech (see tts.install): a small Python of its own with Piper, and Piper's voices.
TTS_RUNTIME = DATA_DIR / "tts-runtime"
TTS_VOICES = DATA_DIR / "tts-voices"
CACHE_DIR = _xdg("XDG_CACHE_HOME", ".cache") / "papa-mixer"

RUNTIME_DIR = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
SOCKET = RUNTIME_DIR / "papa-mixer.sock"

ENGINE_UNIT = "papa-mixer.service"
PLUGIN_UNIT = "papa-mixer-plugin@{}.service"
VOICE_UNIT = "papa-mixer-voice@{}.service"
RUN_DIR = RUNTIME_DIR / "papa-mixer"  # how the voice conversion workers are doing

# Every plugin shows up as two devices, its sockets: an audio output you can
# play into ("papa.<id>") and a microphone carrying the processed audio
# ("papa.<id>.out"). They are never re-created when the effects change: the
# effects run between them, in two hidden nodes of their own. Two more hidden
# nodes are where apps chosen in Papa Mixer are linked (see confgen).
NODE_PREFIX = "papa."
METER_PREFIX = "papa-mixer.meter."


def in_node(plugin_id: str) -> str:
    return f"{NODE_PREFIX}{plugin_id}"


def out_node(plugin_id: str) -> str:
    return f"{NODE_PREFIX}{plugin_id}.out"


def fx_node(plugin_id: str, side: str) -> str:
    """The effects' own input ("in") or output ("out") node."""
    return f"{NODE_PREFIX}{plugin_id}.fx.{side}"


def apps_node(plugin_id: str, side: str) -> str:
    """Where apps that play ("in") or record ("out") are linked."""
    return f"{NODE_PREFIX}{plugin_id}.apps.{side}"


def voice_node(plugin_id: str, side: str) -> str:
    """The hidden nodes that carry audio to ("in") and from ("out") voice conversion."""
    return f"{NODE_PREFIX}{plugin_id}.voice.{side}"


def plugin_conf(plugin_id: str) -> Path:
    return PLUGIN_CONF_DIR / f"{plugin_id}.conf"


def voice_conf(plugin_id: str) -> Path:
    return PLUGIN_CONF_DIR / f"{plugin_id}.voice.json"


def voice_status(plugin_id: str) -> Path:
    return RUN_DIR / f"{plugin_id}.voice.status"


def voice_speech(plugin_id: str) -> Path:
    """The voice conversion worker's socket for text to speech (whole sentences, see voice.worker)."""
    return RUN_DIR / f"{plugin_id}.speech.sock"
