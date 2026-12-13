"""Offline tests: routing decisions and generated configs (no PipeWire needed).

    python3 -m unittest discover tests
"""

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from papa_mixer import effects, native, paths, tts, voice
from papa_mixer.config import Config, Endpoint, Fx, Plugin
from papa_mixer.engine import confgen
from papa_mixer.engine.daemon import Engine
from papa_mixer.engine.ipc import CommandError
from papa_mixer.effects.base import NativeEffect
from papa_mixer.effects.voice import VoiceConversion
from papa_mixer.engine.routing import Topology, map_ports
from papa_mixer.pipewire.graph import Link, Node, Port, View, parse_meta_line
from papa_mixer.ui import graphmodel
from papa_mixer.ui.model import Model


class TopologyTest(unittest.TestCase):
    # mic -> plugin -> SoundBoard, whose audio comes back out of SoundBoardMic
    edges = {("mic", "papa.v"), ("papa.v", "papa.v.out"), ("papa.v.out", "SoundBoard"), ("SoundBoard", "SoundBoardMic")}

    def test_feedback_is_refused(self):
        topo = Topology(self.edges)
        self.assertTrue(topo.would_cycle("SoundBoardMic", "papa.v"))  # take from SoundBoardMic
        self.assertTrue(topo.would_cycle("SoundBoard", "papa.v"))     # take from SoundBoard's monitor
        self.assertFalse(topo.would_cycle("speakers", "papa.v"))

    def test_duplicate_path(self):
        found = Topology(self.edges).duplicate("mic", "SoundBoard")
        self.assertEqual(found, ("mic", "SoundBoard", ["mic", "papa.v", "papa.v.out", "SoundBoard"]))
        self.assertIsNone(Topology(self.edges).duplicate("other", "SoundBoard"))

    def test_find_cycle(self):
        topo = Topology(self.edges | {("SoundBoardMic", "papa.v")})
        cycle = topo.find_cycle({"papa.v"})
        self.assertEqual(cycle[0], cycle[-1])
        self.assertIn("SoundBoard", cycle)


class PortsTest(unittest.TestCase):
    def port(self, pid, channel):
        return Port(pid, 0, "out", f"p_{channel}", channel, False)

    def test_mono_to_stereo(self):
        pairs = map_ports([self.port(1, "MONO")], [self.port(2, "FL"), self.port(3, "FR")])
        self.assertEqual([(o.id, i.id) for o, i in pairs], [(1, 2), (1, 3)])

    def test_stereo_by_channel(self):
        pairs = map_ports([self.port(1, "FR"), self.port(2, "FL")], [self.port(3, "FL"), self.port(4, "FR")])
        self.assertEqual(sorted((o.id, i.id) for o, i in pairs), [(1, 4), (2, 3)])


class ConfigTest(unittest.TestCase):
    def test_runtime_changes_keep_structure(self):
        p = Plugin("v", "Voice", chain=[Fx("lowpass", {"freq": 3000})])
        first = confgen.build(p)
        p.chain[0].params["freq"] = 1000
        p.bypass = True
        second = confgen.build(p)
        self.assertEqual(first.structure, second.structure)
        self.assertEqual(second.controls["in"]["fx0:Freq"], 1000)
        self.assertEqual(second.controls["in"]["out:Gain 1"], 0.0)

    def test_new_effect_changes_structure(self):
        p = Plugin("v", "Voice", chain=[Fx("lowpass")])
        a = confgen.build(p).structure
        p.chain.append(Fx("gain"))
        self.assertNotEqual(a, confgen.build(p).structure)

    def test_controls_stay_in_pipewire_ranges(self):
        # PipeWire clamps linear/log/exp/mixer controls to ±10.
        chain = [Fx("gate", {"threshold": -80}), Fx("compressor", {"threshold": -60, "ratio": 20, "makeup": 24}),
                 Fx("saturation", {"drive": 20, "level": 12}), Fx("gain", {"gain": 20}),
                 Fx("deesser", {"threshold": -60, "range": 24})]
        controls = confgen.build(Plugin("v", "V", chain=chain)).controls["in"]
        for key, value in controls.items():
            if not key.split(":")[1] in ("Freq", "Q", "Gain"):
                self.assertLessEqual(abs(value), 10, key)

    def test_endpoint_round_trip(self):
        for ep in (Endpoint("node", "SoundBoard", "SoundBoard"), Endpoint("app", "Spotify", "Spotify"),
                   Endpoint("rec", "Mumble", "Mumble")):
            self.assertEqual(Endpoint.from_dict(ep.to_dict()), ep)
        self.assertEqual(Endpoint("rec", "Mumble").key, "rec:Mumble")
        self.assertEqual(Endpoint.from_dict({"app": "Spotify", "move": False}).key, "app:Spotify")  # older files

    def test_effects_are_hidden_between_sockets(self):
        text = confgen.build(Plugin("v", "Voice", chain=[Fx("lowpass")])).text
        self.assertIn('node.name = "papa.v.fx.in"', text)
        self.assertIn('node.name = "papa.v.fx.out"', text)
        self.assertIn('media.class = "Papa/Effects"', text)
        self.assertNotIn('"papa.v"', text)  # the sockets are not part of the effects
        sink, mic = (confgen.socket_props(Plugin("v", "Voice"), side) for side in ("in", "out"))
        self.assertEqual((sink["node.name"], sink["media.class"]), ("papa.v", "Audio/Sink"))
        self.assertEqual((mic["node.name"], mic["media.class"]), ("papa.v.out", "Audio/Source/Virtual"))

    def test_only_room_size_rebuilds_the_reverb(self):
        p = Plugin("v", "Voice", chain=[Fx("reverb", {"size": 40})])
        a = confgen.build(p).structure
        p.chain[0].params["mix"] = 70
        self.assertEqual(a, confgen.build(p).structure)
        p.chain[0].params["size"] = 80  # another room: a rebuild
        self.assertNotEqual(a, confgen.build(p).structure)


def node(nid, name, media_class, **props):
    return Node(nid, {"node.name": name, "media.class": media_class, **props}, {})


def socket(nid, plugin, side):
    return node(nid, f"papa.{plugin}" + (".out" if side == "out" else ""),
                "Audio/Sink" if side == "in" else "Audio/Source/Virtual",
                **{"papa.plugin": plugin, "papa.part": "socket", "papa.side": side})


def scratch_config(*plugins) -> Config:
    """A configuration that is never saved over the real one."""
    return Config(plugins=list(plugins), path=Path(tempfile.mkdtemp()) / "config.json")


class AdoptionTest(unittest.TestCase):
    """What a link drawn in another app means for the configuration."""

    def setUp(self):
        self.engine = Engine(scratch_config(Plugin("v", "Voice")))
        self.sin, self.sout = socket(1, "v", "in"), socket(2, "v", "out")
        self.spotify = node(3, "spotify", "Stream/Output/Audio", **{"application.name": "Spotify"})
        self.mumble = node(4, "Capture", "Stream/Input/Audio", **{"application.name": "Mumble"})
        self.pavu = node(5, "pavucontrol", "Stream/Input/Audio",
                         **{"application.name": "pavucontrol", "stream.monitor": True})

    def view(self, targets=None):
        nodes = [self.sin, self.sout, self.spotify, self.mumble, self.pavu]
        return View({n.id: n for n in nodes}, {}, [], targets or {}, "speakers", "mic")

    def test_app_linked_in_qpwgraph_is_saved_by_application(self):
        _, direction, ep = self.engine.classify(self.view(), self.spotify, self.sin)
        self.assertEqual((direction, ep.key), ("in", "app:Spotify"))

    def test_app_moved_in_pavucontrol_is_its_own_business(self):
        # WirePlumber remembers the move, and pavucontrol can move it away again.
        self.assertIsNone(self.engine.classify(self.view({3: "papa.v"}), self.spotify, self.sin))

    def test_recording_app_is_saved_by_application(self):
        _, direction, ep = self.engine.classify(self.view(), self.sout, self.mumble)
        self.assertEqual((direction, ep.key), ("out", "rec:Mumble"))  # not "Capture", a name many apps use

    def test_app_using_the_plugin_as_microphone_is_its_own_business(self):
        self.assertIsNone(self.engine.classify(self.view({4: "papa.v.out"}), self.sout, self.mumble))
        self.assertIsNone(self.engine.classify(self.view(), self.sout, self.pavu))


class RemovalTest(unittest.IsolatedAsyncioTestCase):
    """A connection is forgotten when its link is removed by hand, not when the session manager moves a stream."""

    def setUp(self):
        self.engine = Engine(scratch_config(Plugin("v", "Voice", inputs=[Endpoint("app", "Spotify", "Spotify")])))
        apps = node(5, "papa.v.apps.in", "Papa/Apps", **{"papa.plugin": "v", "papa.part": "apps", "papa.side": "in"})
        spotify = node(3, "spotify", "Stream/Output/Audio", **{"application.name": "Spotify"})
        ports = [Port(51, 5, "in", "input_FL", "FL", False), Port(52, 5, "in", "input_FR", "FR", False),
                 Port(31, 3, "out", "output_FL", "FL", False), Port(32, 3, "out", "output_FR", "FR", False)]
        self.nodes, self.ports = {5: apps, 3: spotify}, {p.id: p for p in ports}

    def round(self, t, links):
        view = View(self.nodes, self.ports, links, {}, "speakers", "mic")
        existing = {(l.out_port, l.in_port): l for l in links}
        self.engine.track_removals(view, self.engine.desired(view), existing, t)

    def links(self, lingers):
        return [Link(100, 3, 31, 5, 51, lingers), Link(101, 3, 32, 5, 52, lingers)]

    async def test_session_manager_link_going_away_is_not_a_removal(self):
        self.round(0, self.links(lingers=False))
        self.round(5, [])
        self.round(6, [])
        self.assertEqual([ep.key for ep in self.engine.config.plugins[0].inputs], ["app:Spotify"])

    async def test_link_removed_by_hand_is_forgotten(self):
        self.round(0, self.links(lingers=True))
        self.round(5, [])
        self.round(6, [])
        self.assertEqual(self.engine.config.plugins[0].inputs, [])


class AppsNodeTest(unittest.TestCase):
    """Apps chosen in Papa Mixer are linked to the hidden apps node, never to the socket."""

    def test_app_goes_through_the_apps_node(self):
        engine = Engine(scratch_config(Plugin("v", "Voice", inputs=[Endpoint("app", "Spotify")],
                                              outputs=[Endpoint("rec", "Mumble")])))
        nodes = [socket(1, "v", "in"), socket(2, "v", "out"),
                 node(5, "papa.v.apps.in", "Papa/Apps", **{"papa.plugin": "v", "papa.part": "apps", "papa.side": "in"}),
                 node(6, "papa.v.apps.out", "Papa/Apps", **{"papa.plugin": "v", "papa.part": "apps", "papa.side": "out"}),
                 node(3, "spotify", "Stream/Output/Audio", **{"application.name": "Spotify"}),
                 node(4, "Capture", "Stream/Input/Audio", **{"application.name": "Mumble"})]
        ports = [Port(11, 1, "in", "playback_FL", "FL", False), Port(13, 1, "out", "monitor_FL", "FL", True),
                 Port(21, 2, "in", "input_FL", "FL", False), Port(23, 2, "out", "capture_FL", "FL", True),
                 Port(51, 5, "in", "input_FL", "FL", False), Port(53, 5, "out", "monitor_FL", "FL", True),
                 Port(61, 6, "in", "input_FL", "FL", False), Port(63, 6, "out", "monitor_FL", "FL", True),
                 Port(31, 3, "out", "output_FL", "FL", False), Port(41, 4, "in", "input_FL", "FL", False)]
        view = View({n.id: n for n in nodes}, {p.id: p for p in ports}, [], {}, "speakers", "mic")
        desired = engine.desired(view)
        self.assertEqual(desired[(31, 51)][1:], ("in", "app:Spotify"))     # Spotify -> apps node
        self.assertEqual(desired[(63, 41)][1:], ("out", "rec:Mumble"))     # apps node -> Mumble
        self.assertEqual(desired[(53, 11)][1], "internal")                 # apps node -> socket
        self.assertNotIn((31, 11), desired)                                # never Spotify -> socket


@mock.patch.object(VoiceConversion, "available", return_value=True)
class VoiceTest(unittest.TestCase):
    """A chain with voice conversion is split around it, and bypass goes around it too."""

    chain = [Fx("highpass"), Fx("rvc", {"model": "/nowhere/voice.pth", "pitch": 5}), Fx("reverb")]

    def test_chain_is_split_around_the_voice(self, _):
        gen = confgen.build(Plugin("v", "Voice", chain=self.chain))
        self.assertEqual(set(gen.controls), {"in", "post"})
        self.assertIn("fx0:Freq", gen.controls["in"])        # before the voice
        self.assertIn("fx2_mix:Gain 2", gen.controls["post"])  # after it
        self.assertIn('node.name = "papa.v.fx.pre"', gen.text)
        self.assertIn('node.name = "papa.v.fx.post"', gen.text)
        self.assertEqual(gen.voice["pitch"], 5)
        self.assertEqual(gen.voice["nodes"]["in"]["node.name"], "papa.v.voice.in")
        self.assertEqual(gen.voice["index_rate"], 0.0)  # no index next to that model

    def test_voice_settings_do_not_rebuild_the_effects(self, _):
        plugin = Plugin("v", "Voice", chain=[Fx(fx.type, dict(fx.params)) for fx in self.chain])
        before = confgen.build(plugin).structure
        plugin.chain[1].params["pitch"] = -3
        plugin.chain[1].params["model"] = "/nowhere/other.pth"
        self.assertEqual(before, confgen.build(plugin).structure)

    def test_bypass_adds_the_dry_path(self, _):
        plugin = Plugin("v", "Voice", chain=self.chain)
        engine = Engine(scratch_config(plugin))
        parts = [("effects", "pre", 10), ("effects", "post", 11), ("voice", "in", 12), ("voice", "out", 13)]
        nodes = [node(nid, f"papa.v.{part}.{side}", "Papa/X", **{"papa.plugin": "v", "papa.part": part, "papa.side": side})
                 for part, side, nid in parts]
        ports = [Port(101, 10, "out", "output_FL", "FL", False), Port(111, 11, "in", "input_FL", "FL", False),
                 Port(121, 12, "in", "input_FL", "FL", False), Port(131, 13, "out", "output_MONO", "MONO", False)]
        view = View({n.id: n for n in nodes}, {p.id: p for p in ports}, [], {}, "speakers", "mic")
        self.assertEqual(set(engine.desired(view)), {(101, 121), (131, 111)})
        plugin.bypass = True
        self.assertEqual(set(engine.desired(view)), {(101, 121), (131, 111), (101, 111)})


class IsolateTest(unittest.IsolatedAsyncioTestCase):
    """"Disconnect from everything else": once, now; what is connected later stays."""

    def setUp(self):
        self.plugin = Plugin("v", "Voice", inputs=[Endpoint("app", "Soundrio", "Soundrio")],
                             outputs=[Endpoint("rec", "Discord", "Discord")])
        self.other = Plugin("w", "Other", inputs=[Endpoint("app", "Soundrio", "Soundrio")])
        self.engine = Engine(scratch_config(self.plugin, self.other))
        nodes = [socket(1, "v", "in"), socket(2, "v", "out"), socket(8, "w", "in"),
                 node(5, "papa.v.apps.in", "Papa/Apps", **{"papa.plugin": "v", "papa.part": "apps", "papa.side": "in"}),
                 node(6, "papa.v.apps.out", "Papa/Apps", **{"papa.plugin": "v", "papa.part": "apps", "papa.side": "out"}),
                 node(3, "java", "Stream/Output/Audio", **{"application.name": "Soundrio"}),
                 node(4, "Capture", "Stream/Input/Audio", **{"application.name": "Discord"}),
                 node(7, "MixedOutput", "Audio/Sink"), node(9, "mic", "Audio/Source"),
                 node(10, "peak", "Stream/Input/Audio", **{"application.name": "pavucontrol", "stream.monitor": "true"})]
        ports = [Port(31, 3, "out", "output_FL", "FL", False), Port(41, 4, "in", "input_FL", "FL", False),
                 Port(51, 5, "in", "input_FL", "FL", False), Port(63, 6, "out", "monitor_FL", "FL", True),
                 Port(71, 7, "in", "playback_FL", "FL", False), Port(81, 8, "in", "playback_FL", "FL", False),
                 Port(93, 9, "out", "capture_FL", "FL", False), Port(101, 10, "in", "input_FL", "FL", False)]
        links = [Link(901, 3, 31, 5, 51),     # Soundrio -> this plugin
                 Link(902, 3, 31, 7, 71),     # Soundrio -> MixedOutput, by the session manager
                 Link(903, 3, 31, 10, 101),   # Soundrio -> pavucontrol's level meter
                 Link(904, 3, 31, 8, 81),     # Soundrio -> the other plugin
                 Link(905, 6, 63, 4, 41),     # this plugin -> Discord
                 Link(906, 9, 93, 4, 41)]     # the mic -> Discord
        self.engine.view = View({n.id: n for n in nodes}, {p.id: p for p in ports}, links, {}, "speakers", "mic")

    @mock.patch("papa_mixer.engine.daemon.tools.unlink", new_callable=mock.AsyncMock, return_value=True)
    async def test_takes_from(self, unlink):
        result = await self.engine.cmd_isolate({"plugin": "v", "direction": "in", "key": "app:Soundrio"})
        self.assertEqual([c.args[0] for c in unlink.call_args_list], [902])  # not the meter, not plugins
        self.assertEqual(result["pairs"], [[31, 71]])
        self.assertEqual(result["from"], ["MixedOutput"])
        self.assertEqual(len(self.other.inputs), 1)  # the other plugin keeps it

    @mock.patch("papa_mixer.engine.daemon.tools.unlink", new_callable=mock.AsyncMock, return_value=True)
    async def test_sends_to(self, unlink):
        result = await self.engine.cmd_isolate({"plugin": "v", "direction": "out", "key": "rec:Discord"})
        self.assertEqual([c.args[0] for c in unlink.call_args_list], [906])
        self.assertEqual(result["from"], ["mic"])

    @mock.patch("papa_mixer.engine.daemon.tools.link", new_callable=mock.AsyncMock, return_value=True)
    @mock.patch("papa_mixer.engine.daemon.tools.unlink", new_callable=mock.AsyncMock, return_value=True)
    async def test_one_at_a_time(self, unlink, link):
        args = {"plugin": "v", "direction": "in", "key": "app:Soundrio"}
        result = await self.engine.cmd_isolate({**args, "keys": ["speakers"]})
        unlink.assert_not_called()
        self.assertEqual(result["from"], [])
        await self.engine.cmd_isolate({**args, "keys": ["MixedOutput"]})
        self.assertEqual([c.args[0] for c in unlink.call_args_list], [902])
        self.plugin.inputs[0].away.append("speakers")
        self.engine.view.links = [l for l in self.engine.view.links if l.id != 902]
        await self.engine.cmd_allow({**args, "keys": ["MixedOutput"]})
        link.assert_called_once_with(31, 71)
        self.assertEqual(self.plugin.inputs[0].away, ["speakers"])

    @mock.patch("papa_mixer.engine.daemon.tools.link", new_callable=mock.AsyncMock, return_value=True)
    @mock.patch("papa_mixer.engine.daemon.tools.unlink", new_callable=mock.AsyncMock, return_value=True)
    async def test_undo_puts_it_all_back(self, _unlink, link):
        result = await self.engine.cmd_isolate({"plugin": "v", "direction": "in", "key": "app:Soundrio"})
        self.engine.view.links = [l for l in self.engine.view.links if l.id != 902]
        await self.engine.cmd_reconnect({"direction": "in", **result})
        link.assert_called_once_with(31, 71)
        self.assertEqual([ep.key for ep in self.other.inputs], ["app:Soundrio"])
        self.assertEqual(self.plugin.inputs[0].away, [])

    @mock.patch("papa_mixer.engine.daemon.tools.unlink", new_callable=mock.AsyncMock, return_value=True)
    async def test_new_streams_are_kept_away(self, unlink):
        """Soundrio makes a stream for every sound, which the session manager links to MixedOutput."""
        await self.engine.cmd_isolate({"plugin": "v", "direction": "in", "key": "app:Soundrio"})
        self.assertEqual(self.plugin.inputs[0].away, ["MixedOutput"])
        self.assertEqual(Plugin.from_dict(self.plugin.to_dict()).inputs[0].away, ["MixedOutput"])
        unlink.reset_mock()
        view = self.engine.view
        view.links = [l for l in view.links if l.id not in (902, 904)] + [Link(907, 3, 31, 7, 71)]
        self.assertTrue(await self.engine.keep_away(view))
        unlink.assert_called_once_with(907)
        # Linked there by hand: the user wants it there again.
        unlink.reset_mock()
        view.links[-1] = Link(908, 3, 31, 7, 71, lingers=True)
        self.assertFalse(await self.engine.keep_away(view))
        unlink.assert_not_called()
        self.assertEqual(self.plugin.inputs[0].away, [])

    @mock.patch("papa_mixer.engine.daemon.tools.unlink", new_callable=mock.AsyncMock, return_value=True)
    async def test_moved_there_in_pavucontrol(self, unlink):
        await self.engine.cmd_isolate({"plugin": "v", "direction": "in", "key": "app:Soundrio"})
        with mock.patch("papa_mixer.engine.daemon.now", return_value=100.0):
            await self.engine.keep_away(self.engine.view)  # 902 is still in the test's view
        unlink.reset_mock()
        self.engine.view.targets[3] = "MixedOutput"
        with mock.patch("papa_mixer.engine.daemon.now", return_value=105.0):
            await self.engine.keep_away(self.engine.view)
        unlink.assert_not_called()
        self.assertEqual(self.plugin.inputs[0].away, [])

    @mock.patch("papa_mixer.engine.daemon.tools.unlink", new_callable=mock.AsyncMock, return_value=True)
    async def test_sent_there_by_what_the_session_manager_remembers(self, unlink):
        """After a reboot an app's stream comes with the target WirePlumber remembers for it."""
        await self.engine.cmd_isolate({"plugin": "v", "direction": "in", "key": "app:Soundrio"})
        unlink.reset_mock()
        with mock.patch("papa_mixer.engine.daemon.now", return_value=100.0):
            await self.engine.keep_away(self.engine.view)
        self.engine.view.targets[3] = "MixedOutput"  # set a moment after the stream showed up
        for t in (100.3, 105.0):
            with mock.patch("papa_mixer.engine.daemon.now", return_value=t):
                await self.engine.keep_away(self.engine.view)
        self.assertEqual([c.args[0] for c in unlink.call_args_list], [902, 902, 902])
        self.assertEqual(self.plugin.inputs[0].away, ["MixedOutput"])

    @mock.patch("papa_mixer.engine.daemon.tools.unlink", new_callable=mock.AsyncMock, return_value=True)
    async def test_other_plugins_are_never_kept_away(self, unlink):
        self.plugin.inputs[0].away = ["papa.w"]
        self.assertFalse(await self.engine.keep_away(self.engine.view))
        unlink.assert_not_called()

    @mock.patch("papa_mixer.engine.daemon.tools.link", new_callable=mock.AsyncMock, return_value=True)
    @mock.patch("papa_mixer.engine.daemon.tools.unlink", new_callable=mock.AsyncMock, return_value=True)
    async def test_let_it_connect_again(self, _unlink, link):
        await self.engine.cmd_isolate({"plugin": "v", "direction": "in", "key": "app:Soundrio"})
        self.engine.view.links = [l for l in self.engine.view.links if l.id != 902]
        await self.engine.cmd_allow({"plugin": "v", "direction": "in", "key": "app:Soundrio"})
        link.assert_called_once_with(31, 71)
        self.assertEqual(self.plugin.inputs[0].away, [])


class VoiceKeysTest(unittest.IsolatedAsyncioTestCase):
    """The voice keys: one plugin, the presets they go through, round and round."""

    def setUp(self):
        self.plugin = Plugin("v", "Voice", bypass=True)
        self.engine = Engine(scratch_config(self.plugin))
        self.engine.apply_plugin = mock.AsyncMock()
        self.engine.send_controls = mock.AsyncMock()

    async def test_round_and_round(self):
        with self.assertRaises(CommandError):
            await self.engine.cmd_voice_step({"step": 1})  # no plugin chosen
        await self.engine.cmd_voice_keys({"plugin": "v"})
        with self.assertRaises(CommandError):
            await self.engine.cmd_voice_step({"step": 1})  # no voices
        await self.engine.cmd_voice_keys({"voices": ["Robot", "Gone", "Demon", "Robot"]})
        self.assertEqual(self.engine.config.voice_keys.voices, ["Robot", "Gone", "Demon"])
        said = [(await self.engine.cmd_voice_step({"step": s}))["voice"] for s in (1, 1, 1, -1)]
        self.assertEqual(said, ["Robot", "Demon", "Robot", "Demon"])  # a preset that is gone is skipped
        self.assertEqual(self.plugin.chain, effects.BUILTIN_PRESETS["Demon"])
        self.assertFalse(self.plugin.bypass)  # a voice comes with its effects on

    async def test_kept_and_forgotten(self):
        await self.engine.cmd_voice_keys({"plugin": "v", "voices": ["Robot"]})
        await self.engine.cmd_voice_step({"step": 1})
        self.engine.config.save()
        self.assertEqual(Config.load(self.engine.config.path).voice_keys, self.engine.config.voice_keys)
        self.engine.stop_plugin = mock.AsyncMock()
        await self.engine.cmd_delete({"plugin": "v"})
        self.assertEqual(self.engine.config.voice_keys.plugin, "")


class SpeechTest(unittest.IsolatedAsyncioTestCase):
    """Text to speech: Piper's voices, a plugin's choice of voice, what the engine asks the worker."""

    def test_where_piper_keeps_a_voice(self):
        self.assertEqual(tts.url("it_IT-riccardo-x_low", ".onnx"), f"{tts.DOWNLOADS}/it/it_IT/riccardo/x_low/"
                                                                   "it_IT-riccardo-x_low.onnx")

    def test_voices_put_in_the_folder_are_offered(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(paths, "TTS_VOICES", Path(tmp)):
            for name in ("mine.onnx", "mine.onnx.json", "half.onnx"):  # half: no .json, not a voice yet
                (Path(tmp) / name).write_text("")
            ids = [v for v, _ in tts.voices()]
            self.assertEqual(ids[:len(tts.VOICES)], list(tts.VOICES))
            self.assertEqual(ids[len(tts.VOICES):], ["mine"])

    def test_plugin_keeps_its_voice(self):
        plugin = Plugin("v", "Voice", tts_voice="it_IT-serena-medium", tts_speed=1.25)
        self.assertEqual(Plugin.from_dict(plugin.to_dict()), plugin)
        self.assertEqual(Plugin.from_dict({"id": "old"}).tts_speed, 1.0)  # files from before

    async def test_said_into_the_plugin(self):
        engine = Engine(scratch_config(Plugin("v", "Voice", tts_speed=1.5)))
        engine.speech.say = mock.AsyncMock()
        with mock.patch.object(tts, "ready", return_value=True):
            await engine.cmd_say({"plugin": "v", "text": "  Ciao  "})
        engine.speech.say.assert_called_once_with("v", "papa.v", "Ciao", tts.DEFAULT, 1.5, "")
        with mock.patch.object(tts, "ready", return_value=False), self.assertRaises(CommandError):
            await engine.cmd_say({"plugin": "v", "text": "Ciao"})

    async def test_with_voice_conversion_the_sentences_go_to_its_worker(self):
        plugin = Plugin("v", "Voice", chain=[Fx("rvc", {"model": "/voices/x.pth"})])
        engine = Engine(scratch_config(plugin))
        engine.speech.say = mock.AsyncMock()
        with mock.patch.object(tts, "ready", return_value=True), \
                mock.patch("papa_mixer.effects.voice.voice.ready", return_value=Path("/python")):
            await engine.cmd_say({"plugin": "v", "text": "Ciao"})
            self.assertEqual(engine.speech.say.call_args.args[-1], str(paths.voice_speech("v")))
            plugin.bypass = True  # the dry audio goes around the worker: so does what is said
            await engine.cmd_say({"plugin": "v", "text": "Ciao"})
            self.assertEqual(engine.speech.say.call_args.args[-1], "")
        with mock.patch("papa_mixer.effects.voice.voice.ready", return_value=Path("/python")):
            self.assertEqual(confgen.build(plugin).voice["speech"], str(paths.voice_speech("v")))


class CharacterTest(unittest.TestCase):
    """Pitch, chorus and bitcrusher (Papa Mixer's own plugins), the ring modulator, the presets."""

    @mock.patch.object(native, "has", return_value=True)
    def test_own_plugins_are_ladspa_nodes(self, _):
        gen = confgen.build(Plugin("v", "V", chain=[Fx("pitch", {"pitch": -3}), Fx("chorus"), Fx("crusher")]))
        self.assertEqual(gen.skipped, [])
        self.assertIn('label = "papa_pitch"', gen.text)
        self.assertIn(str(native.path("pitch")), gen.text)
        self.assertEqual(gen.controls["in"]["fx0:Pitch"], -3)
        self.assertEqual(gen.controls["in"]["fx1:Mix"], 0.5)

    @mock.patch.object(native, "has", return_value=True)
    def test_pitch_changes_do_not_rebuild(self, _):
        plugin = Plugin("v", "V", chain=[Fx("pitch")])
        before = confgen.build(plugin).structure
        plugin.chain[0].params.update(pitch=-7, formant=3, wobble=2)
        self.assertEqual(before, confgen.build(plugin).structure)

    def test_de_esser_untouched_is_the_input(self):
        deesser = effects.get("deesser")
        controls = deesser.controls("d", deesser.values({"range": 0}))
        self.assertEqual((controls["d_hiss:Gain 1"], controls["d_hiss:Gain 2"]), (1.0, -1.0))  # in - low-pass
        self.assertEqual((controls["d_out:Gain 1"], controls["d_out:Gain 2"]), (1.0, 1.0))    # low-pass + that
        self.assertEqual((controls["d_limit:Min"], controls["d_limit:Max"]), (0.0, 0.0))      # no reduction allowed

    @mock.patch.object(native, "has", return_value=False)
    def test_own_plugins_not_built_are_skipped(self, _):
        gen = confgen.build(Plugin("v", "V", chain=[Fx("pitch"), Fx("gain")]))
        self.assertEqual(gen.skipped, ["pitch"])
        self.assertNotIn("papa_pitch", gen.text)

    def test_ring_modulator_stays_in_range(self):
        ring = effects.get("ringmod")
        for metal in (0, 50, 100):
            for mix in (0, 50, 100):
                controls = ring.controls("r", ring.values({"metal": metal, "mix": mix}))
                self.assertLess(controls["r_comb:Feedback"], 1)
                for gain in ("Gain 1", "Gain 2", "Gain 3"):
                    self.assertTrue(0 <= controls[f"r_mix:{gain}"] <= 10)
        controls = ring.controls("r", ring.values({"metal": 0, "mix": 100}))
        self.assertAlmostEqual(controls["r_mix:Gain 2"], 2 ** 0.5)  # a sine halves the power
        self.assertAlmostEqual(controls["r_mix:Gain 1"], 0)

    def test_presets_use_known_effects_and_settings(self):
        for name, chain in effects.BUILTIN_PRESETS.items():
            for fx in chain:
                effect = effects.get(fx.type)
                self.assertIsNotNone(effect, name)
                self.assertEqual(set(fx.params) - set(effect.defaults()), set(), name)
        grouped = [n for names in effects.PRESET_GROUPS.values() for n in names]
        self.assertEqual(sorted(grouped), sorted(effects.BUILTIN_PRESETS))

    @unittest.skipUnless(shutil.which("cc"), "needs a C compiler")
    def test_every_own_plugin_is_built(self):
        with tempfile.TemporaryDirectory() as tmp:
            problems = native.build(Path(tmp))
            for effect in effects.EFFECTS.values():
                if isinstance(effect, NativeEffect) and not any(p.startswith(effect.library) for p in problems):
                    self.assertIn(effect.label, native.read_labels(Path(tmp) / native.path(effect.library).name))


class PickerTest(unittest.TestCase):
    state = {
        "plugins": [{"id": "v", "name": "Voice", "bypass": False, "inputs": [], "outputs": [{"rec": "Mumble"}]}],
        "graph": {"nodes": [
            {"key": "speakers", "name": "speakers", "label": "Speakers", "kind": "sink"},
            {"key": "mic", "name": "mic", "label": "Mic", "kind": "source"},
            {"key": "rec:Mumble", "name": "Mumble", "label": "Mumble", "kind": "rec", "now_on": "mic"},
            {"key": "app:Spotify", "name": "Spotify", "label": "Spotify", "kind": "app"},
            {"key": "lb.in", "name": "lb.in", "label": "Mic -> SoundBoard (input)", "kind": "stream-in"},
            {"key": "lb.out", "name": "lb.out", "label": "Mic -> SoundBoard (output)", "kind": "stream-out"},
        ], "edges": []},
    }

    def groups(self, direction):
        model = Model(self.state)
        return {title: [(c.label, c.sub, c.selected) for c in items]
                for title, items in model.candidates(model.plugin("v"), direction)}

    def test_sends_to_everything_that_records(self):
        groups = self.groups("out")
        self.assertEqual(groups["APPS"], [("Mumble", "records from Mic", True)])
        self.assertEqual(groups["OTHER INPUTS"], [("Mic -> SoundBoard (input)", "", False)])
        self.assertNotIn("Spotify", str(groups))

    def test_takes_from_everything_that_plays(self):
        groups = self.groups("in")
        self.assertEqual([c[0] for c in groups["APPS"]], ["Spotify"])
        self.assertEqual([c[0] for c in groups["OTHER OUTPUTS"]], ["Mic -> SoundBoard (output)"])
        self.assertNotIn("Mumble", str(groups))


class VoiceModelsTest(unittest.TestCase):
    """Voice models are found in the voices folder, each with the index trained with it."""

    def test_models_and_their_indexes(self):
        with tempfile.TemporaryDirectory() as tmp:
            voices = Path(tmp)
            for name in ("alto.pth", "added_IVF97_Flat_nprobe_1_alto_v2.index", "trained_IVF97_alto_v2.index",
                         "bass.pth", "tenor/tenor.pth", "tenor/added_IVF40_Flat_nprobe_1_v2.index"):
                (voices / name).parent.mkdir(exist_ok=True)
                (voices / name).touch()
            with mock.patch.object(voice.paths, "VOICES_DIR", voices), mock.patch.object(voice, "find_webui",
                                                                                          return_value=None):
                found = {p.name: voice.index_for(p) for p in voice.models()}
        self.assertEqual(set(found), {"alto.pth", "bass.pth", "tenor.pth"})
        self.assertEqual(found["alto.pth"].name, "added_IVF97_Flat_nprobe_1_alto_v2.index")
        self.assertIsNone(found["bass.pth"])  # alto's index is not bass's
        self.assertEqual(found["tenor.pth"].name, "added_IVF40_Flat_nprobe_1_v2.index")  # alone in its folder


class GraphPictureTest(unittest.TestCase):
    """The Graph tab: a plugin is one box, its hidden nodes and the level meters do not show."""
    state = {
        "plugins": [{"id": "v", "name": "Voice", "bypass": False, "status": "running", "summary": "Pitch",
                     "inputs": [{"node": "mic", "label": "Mic"}, {"app": "Spotify"}, {"app": "Discord"}],
                     "outputs": [{"rec": "Mumble"}]}],
        "graph": {"nodes": [
            {"key": "speakers", "name": "speakers", "label": "Speakers", "kind": "sink"},
            {"key": "mic", "name": "mic", "label": "Mic", "kind": "source"},
            {"key": "rec:Mumble", "name": "Mumble", "label": "Mumble", "kind": "rec"},
            {"key": "app:Spotify", "name": "Spotify", "label": "Spotify", "kind": "app"},
            {"key": "papa.v", "name": "papa.v", "label": "Papa · Voice", "kind": "plugin-in"},
            {"key": "papa.v.out", "name": "papa.v.out", "label": "Papa · Voice", "kind": "plugin-out"},
            {"key": "lonely", "name": "lonely", "label": "HDMI", "kind": "sink"},
        ], "edges": [
            ("mic", "papa.v"), ("app:Spotify", "papa.v.apps.in"), ("papa.v.apps.in", "papa.v"),
            ("papa.v", "papa.v.fx.in"), ("papa.v.fx.out", "papa.v.out"), ("papa.v.out", "papa.v.apps.out"),
            ("papa.v.apps.out", "rec:Mumble"), ("papa.v.out", "papa-mixer.meter.v"), ("app:Spotify", "speakers"),
        ]},
    }

    def test_plugin_is_one_box(self):
        pic = graphmodel.picture(Model(self.state))
        self.assertEqual(set(pic.nodes), {"plugin:v", "mic", "app:Spotify", "app:Discord", "rec:Mumble", "speakers"})
        edges = {(e.src, e.dst): e for e in pic.edges}
        self.assertEqual(set(edges), {("mic", "plugin:v"), ("app:Spotify", "plugin:v"), ("plugin:v", "rec:Mumble"),
                                      ("app:Spotify", "speakers"), ("app:Discord", "plugin:v")})
        self.assertEqual(edges[("app:Spotify", "plugin:v")].owner[:2], ("v", "in"))
        self.assertEqual(edges[("plugin:v", "rec:Mumble")].owner[:2], ("v", "out"))
        self.assertIsNone(edges[("app:Spotify", "speakers")].owner)  # the session manager's
        self.assertFalse(edges[("app:Discord", "plugin:v")].live)    # chosen, not running
        self.assertTrue(pic.nodes["app:Discord"].waiting)

    def test_columns_follow_the_audio(self):
        pic = graphmodel.picture(Model(self.state))
        col = {k: n.col for k, n in pic.nodes.items()}
        self.assertEqual((col["mic"], col["app:Spotify"], col["plugin:v"]), (0, 0, 1))
        self.assertEqual((col["rec:Mumble"], col["speakers"]), (2, 2))

    def test_unconnected_only_when_asked(self):
        self.assertNotIn("lonely", graphmodel.picture(Model(self.state)).nodes)
        self.assertIn("lonely", graphmodel.picture(Model(self.state), show_all=True).nodes)

    def test_boxes_stay_where_they_were_put(self):
        pic = graphmodel.picture(Model(self.state))
        auto = graphmodel.auto_positions(pic, 200, 50, 100, 10, 10)
        self.assertEqual(graphmodel.place(pic, {}, auto, 200, 50, 100, 10), auto)
        saved = {k: (1000.0 + i * 300, 500.0) for i, k in enumerate(pic.nodes) if k != "rec:Mumble"}
        pos = graphmodel.place(pic, saved, auto, 200, 50, 100, 10)
        self.assertEqual({k: pos[k] for k in saved}, saved)
        # A box no one put anywhere: right of the plugin it takes from, not on another box.
        x, y = pos["rec:Mumble"]
        self.assertEqual(x, saved["plugin:v"][0] + 300)
        self.assertTrue(all(abs(x - px) >= 208 or abs(y - py) >= 59
                            for k, (px, py) in pos.items() if k != "rec:Mumble"))

    def test_loops_outside_plugins_are_laid_out(self):
        state = {"plugins": [], "graph": {"nodes": [
            {"key": k, "name": k, "label": k, "kind": kind}
            for k, kind in (("sink", "sink"), ("lb.in", "stream-in"), ("lb.out", "stream-out"))],
            "edges": [("sink", "lb.in"), ("lb.in", "lb.out"), ("lb.out", "sink")]}}
        pic = graphmodel.picture(Model(state))
        self.assertEqual(len(pic.nodes), 3)
        self.assertEqual(pic.related("sink")[0], {"sink", "lb.in", "lb.out"})


class MetadataTest(unittest.TestCase):
    def test_lines(self):
        self.assertEqual(parse_meta_line("update: id:202 key:'target.object' value:'papa.v' type:'Spa:String'"),
                         ("update", 202, "target.object", "papa.v"))
        self.assertEqual(parse_meta_line("update: id:153 key:'target.object' value:'85' type:'Spa:Id'"),
                         ("update", 153, "target.object", 85))
        self.assertEqual(parse_meta_line("remove: id:202 key:'target.object'"), ("remove", 202, "target.object", None))


if __name__ == "__main__":
    unittest.main()
