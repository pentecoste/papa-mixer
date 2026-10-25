# Papa Mixer

Audio plugins for PipeWire that you can wire to anything: a microphone, the
sound of an app, everything playing on an output, another plugin. With
volumes, a level meter, and a setup that survives reboots.

## How it works

Every plugin shows up in the system as two devices with a fixed name, its
sockets:

- **its input**, an audio output (`papa.<id>`): apps can play into it, and
  pavucontrol lists it with the other outputs;
- **its output**, a microphone (`papa.<id>.out`): voice apps can record
  from it directly.

The sockets are never re-created while you change the effects: everything
connected to them, here or in qpwgraph, stays connected. The effects run
between them in two hidden nodes (`papa.<id>.fx.in`, `papa.<id>.fx.out`),
which pavucontrol does not list.

Apps chosen here are linked to two more hidden nodes (`papa.<id>.apps.in`,
`papa.<id>.apps.out`) that pass the audio on to the sockets. PulseAudio
apps (Spotify, Mumble…) take the last device they are linked to as their
own: linked straight to a socket, they would look moved into the plugin, and
pause or stop when it is deleted or renamed. They do not count the hidden
nodes as devices, so for them nothing changes.

For each plugin you only choose:

- **Takes from** anything that plays: microphones, the audio of an output
  (its monitor), apps, other plugins, the outputs of loopbacks and filters;
- **Sends to** anything that records: outputs, apps that record (Mumble,
  Discord, OBS…), other plugins, the inputs of loopbacks and filters.

Every connection is one more link, like one drawn in qpwgraph, and nothing
else: an app keeps playing (or recording) wherever it already did, and Papa
Mixer never unlinks or moves anything you did not connect with it. Removing
or moving the other paths is up to you, in qpwgraph or pavucontrol.
Apps are remembered by name, so they are found again when they restart.
A connection can be dragged from one plugin onto another to add it there
too.

The one exception is yours to ask for, once: click a connection and choose
**Disconnect from everything else**. What the plugin takes from is unlinked
from everything else it plays into; what it sends to, from everything else
that plays into it; it also leaves the other plugins. Level meters stay, and
Undo puts it all back. It is done once, now: whatever you connect later
stays, and an app that starts again is linked where it always goes (Soundrio,
started with `PULSE_SINK=MixedOutput`, gets MixedOutput back each time).
Plugins can be chained (B takes from A). Choices that would feed the audio
back into itself are greyed out.

The **engine** (`papa-mixer.service`) keeps all of this true:

- it makes the sockets in PipeWire itself, where they stay until PipeWire
  stops; renaming a plugin re-makes them and puts back every connection;
- each plugin's effects run as their own unit (`papa-mixer-plugin@<id>`), so
  rebuilding them (adding, removing or moving an effect, a new room size)
  costs a moment of silence in that plugin only, and restarting the engine
  touches none. Rebuilds of one plugin are at least 1.5 s apart: a slider
  dragged back and forth rebuilds once;
- it links plugins port by port as soon as both ends exist, and waits while
  a device is unplugged instead of falling back to something else;
- links drawn in qpwgraph to or from a plugin are adopted and saved, links
  removed there are forgotten here. An app moved into a plugin with
  pavucontrol is left to WirePlumber, which remembers it; any feedback loop
  through a plugin is cut;
- volumes changed from other apps are remembered.

Bypass lets the audio through the plugin untouched, keeping its connections
and volumes. Mute lets nothing out of the plugin (it mutes the output
socket, as pavucontrol would; muting it there shows here too).

## Effects

High-pass, Low-pass, EQ (3 bands), Gain, Noise suppression (RNNoise),
Noise gate, De-esser, Compressor, Auto volume, Limiter, Saturation,
Bitcrusher, Echo, Reverb, Chorus, Pitch, Ring modulator, Voice (RVC).

- **Auto volume** brings the voice to the same loudness, near the mic or far,
  quiet or loud: measured as EBU R128 does (K-weighted, 400 ms), so the
  target is in LUFS. It goes up slowly and down five times faster, and holds
  the volume through pauses instead of raising the noise.
- **De-esser** turns the hiss of s and sh down when it gets loud (only the
  band above its frequency).
- **Limiter**, best last in a chain: nothing gets louder than the ceiling. It
  looks 1.5 ms ahead, so it turns down before a peak instead of clipping it.

- **Pitch** moves the pitch and the formants separately (−24 to +24
  semitones): formants left where they are keep the character of the voice,
  formants moved with the pitch give the chipmunk or the giant. Wobble makes
  the pitch wander at random. It uses Rubber Band's live shifter and adds
  about 55 ms of delay.
- **Chorus** adds up to four copies of the voice, each slightly detuned and
  delayed: a chorus, a double (“clone”) or, one copy alone, a vibrato.
- **Bitcrusher** takes bits and sample rate away: old consoles, toys.
- **Ring modulator** multiplies the voice by a sine (robots, aliens); Metal
  adds a short resonance after it, a voice from inside a tin.

All of them except voice conversion run inside PipeWire's filter-chain:
builtin filters, the RNNoise LADSPA plugin when `noise-suppression-for-voice`
is installed, and Papa Mixer's own LADSPA plugins (pitch, chorus,
bitcrusher, auto volume, limiter), which `install.sh` builds from `papa_mixer/native/` (they need
a C compiler, and pitch also Rubber Band 4: `sudo pacman -S gcc rubberband`;
an effect that could not be built is shown greyed out). The
frequency response drawn in the app is computed with the same formulas as
PipeWire's biquads. `tools/measure.py` plays test signals through a
throwaway plugin and compares what comes out:

| Effect | Measured |
|---|---|
| High-pass, Low-pass, EQ | identical to the drawn curve (0.0 dB difference) |
| Compressor −20 dB, 4:1 | within 0.4 dB of the static curve |
| Noise gate −50 dB | open above the threshold, −90 dB below |
| Echo 300 ms, 50 % | repeats at −6, −12, −18 dB |
| Reverb 50 % | decays about 60 dB in 1.3 s |
| Pitch +5, −7, +12 st | within 2 cents; 55 ms of delay |
| Chorus, 1 and 3 copies, mix 50 % | level within 0.4 dB of the dry voice |
| Bitcrusher 4 bit, 8 kHz | 13 levels, each sample held 6 times |
| Ring modulator 100 Hz | 1 kHz becomes 900 + 1100 Hz, same level; with Metal within 0.8 dB |
| Limiter, ceiling −1 / −6 dB | peaks of +11.4 dBFS come out at −1.00 / −6.00 dBFS; below it, untouched |
| Auto volume, target −18 LUFS | talking at −30 and at −8 LUFS comes out at −18.5; the gain holds through a pause |
| De-esser 6 kHz, −30 dB | 8 kHz at −10 dBFS turned down 9.7 dB; at −50 dBFS, and 1 kHz or 200 Hz, untouched |

Built-in presets, in two groups: **Sound** (Clean voice, Streaming, Radio, Telephone,
Megaphone, Walkie-talkie, Big room, Cave, Slapback, Underwater) and **Voice**
(Male voice, Female voice, Baby, Helium, Demon, Robot, Alien, Atari, Clone,
Mutation). A preset replaces the plugin's chain; the effects in it can then
be tuned like any other, and saved as a preset of your own.

## Voice conversion (RVC)

"Voice (RVC)" turns a voice into the one of a model trained with
[Retrieval-based-Voice-Conversion-WebUI](https://github.com/RVC-Project/Retrieval-based-Voice-Conversion-WebUI),
live. Papa Mixer brings its own copy of what that takes (`papa_mixer/voice/rvc`,
from RVC's inference code, MIT license), so no RVC installation is needed:
`install.sh` sets up a Python of its own with torch for the GPU there is, and
downloads the two base models every RVC voice uses (HuBERT/ContentVec and
RMVPE, from RVC's Hugging Face repository). About 5 GB, once.

- **Model**: the `.pth` files in `~/.local/share/papa-mixer/voices` (also in
  a folder of their own there), those of an RVC WebUI if there is one, or any
  other file. The retrieval index trained with it (`added_*.index`) is found
  by itself next to it (or in the WebUI's `logs/<name>`); **Index** says how
  much it counts (0 % without one).
- **Pitch** and **Formant** in semitones. The pitch of your voice is found
  with RMVPE, as RVC does by default.
- **Loudness follow**: how closely the new voice follows the loudness of
  yours. **Silence below**: quieter input is not converted (off at −60 dB).
- **Block**: the size of the pieces converted at a time, and so the delay.
  Measured through the plugin on an RTX 5060 Ti: about 190 ms with 50 ms
  blocks, 260 ms with 100 ms (the default), 300 ms with 150 ms.

Effects can go before the voice (noise suppression and a gate help it) and
after it. The chain is split around the voice: the effects before and after
it run as usual, and the voice runs in a worker of its own
(`papa-mixer-voice@<id>`). Its two nodes are pw-cat processes that move the
audio through pipes outside PipeWire's realtime thread: a slow worker means
a moment of silence, never a held-up graph. It keeps its output a little
ahead of the player, more after it ran dry.

Starting takes a few seconds (loading torch and the models). Some of the GPU
code torch runs is compiled for the card the first time it is used; the
installer's test run does that, and it is kept in
`~/.cache/papa-mixer/cuda` (it is redone once after a driver update, which
then makes that start take about 20 seconds). Changing the model loads it
in a second or two; the other settings apply at once (Block when the slider
is let go). In bypass the worker stays linked and silent while the dry audio
goes around it. It needs a CUDA GPU (on the CPU it is too slow to keep up);
while running it holds about 650 MB of GPU memory and 2.5 GB of RAM (CUDA's
libraries). Silent input is not converted.

## Install

    ./install.sh               # install or update
    ./install.sh --no-voice    # the same, without voice conversion
    ./install.sh --uninstall   # remove the program, keep plugins, settings and voice models
    ./install.sh --purge       # remove everything

Needs PipeWire with WirePlumber, Python 3 and python-gobject with GTK 4. The
installer puts everything under `~/.local`, enables the engine, adds
“Papa Mixer” to the launcher and downloads the three typefaces of the
interface (Bricolage Grotesque, Instrument Sans, JetBrains Mono; OFL). It
builds Papa Mixer's own effect plugins (see Effects). For
voice conversion it also sets up its runtime (see above); with `uv`
installed it uses uv's own Python for it, which system updates do not break,
else the system's Python and pip. Running the installer again only checks it.

## Use

- `papa-mixer`: the app. In a plugin's panel, **Remove all** empties its
  chain (Undo is in the notice).
- `papa-ctl list`, `papa-ctl bypass "Voice radio" [on|off|toggle]`,
  `papa-ctl mute "Voice radio" [on|off|toggle]`,
  `papa-ctl preset "Voice radio" Telephone`,
  `papa-ctl volume "Voice radio" out 80`. For example in i3:

      bindsym $mod+Shift+v exec --no-startup-id papa-ctl bypass "Voice radio"

## Files

| What | Where |
|---|---|
| Plugins, connections, presets | `~/.config/papa-mixer/config.json` |
| App preferences | `~/.config/papa-mixer/ui.json` |
| Generated PipeWire configs of the effects, reverb rooms | `~/.local/state/papa-mixer/` |
| Engine log | `journalctl --user -u papa-mixer` |
| A plugin's log | `journalctl --user -u papa-mixer-plugin@<id>` |
| Voice conversion: settings, log | `~/.local/state/papa-mixer/plugins/<id>.voice.json`, `journalctl --user -u papa-mixer-voice@<id>` |
| Voice models | `~/.local/share/papa-mixer/voices/` |
| Voice conversion's runtime (Python, torch, base models), its GPU code | `~/.local/share/papa-mixer/voice-runtime/`, `~/.cache/papa-mixer/cuda/` |

## Code

    papa_mixer/
      config.py          plugins, endpoints, effect chains; the JSON file
      effects/           one module per family; each effect builds its piece of filter graph
      native/            Papa Mixer's own LADSPA plugins in C (pitch, chorus, bitcrusher, auto volume, limiter)
      voice/             voice conversion: models, the runtime's installer, the launcher, the worker
        rvc/             RVC's realtime inference, rewritten on torch alone (HuBERT, RMVPE, the synthesizer)
      pipewire/          live graph (pw-dump, pw-metadata), SPA-JSON writer, CLI tool wrappers
      engine/            confgen (plugin -> sockets and effects config), routing (cycles,
                         duplicates, channel mapping), daemon (the engine), ipc (local socket)
      ui/                GTK 4 app: window, plugin cards, effects panel, picker, dialogs
      cli.py             papa-ctl
    systemd/             engine and plugin units
    tests/               offline tests: python3 -m unittest discover tests
    tools/measure.py     measures the effects with real audio (needs numpy)
    prototipo/           the clickable HTML prototype the interface was designed from

Adding an effect: subclass `Effect` in `papa_mixer/effects/`, describe its
parameters, build its nodes and links, return its control values, and add
it to `EFFECTS`. Controls of PipeWire's math filters are clamped to ±10, so
keep values in that range (see the compressor). What the builtin filters
cannot do (anything that rounds, or moves a delay smoothly) can be a LADSPA
plugin in `native/`: one instance per channel, both doing exactly the same.
