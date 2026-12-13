#!/usr/bin/env python3
"""Measure what the effects really do, with real audio through PipeWire.

Runs a throwaway plugin ("papa.measure", connected to nothing else), plays
test signals into it and records what comes out. Needs numpy.

    python3 tools/measure.py            # every check
    python3 tools/measure.py eq comp    # only some
"""

import atexit
import json
import shutil
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from papa_mixer import effects  # noqa: E402
from papa_mixer.config import Fx, Plugin  # noqa: E402
from papa_mixer.effects.space import decay_time  # noqa: E402
from papa_mixer.engine import confgen  # noqa: E402
from papa_mixer.pipewire import spa  # noqa: E402

RATE = 48000
TMP = Path(tempfile.mkdtemp(prefix="papa-measure-"))
atexit.register(shutil.rmtree, TMP, ignore_errors=True)


def write_wav(path, x):
    x = np.clip(x, -1, 1)
    pcm = (np.stack([x, x], axis=1) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm.tobytes())


def read_wav(path):
    with wave.open(str(path)) as w:
        data = np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(float) / 32768
    return data.reshape(-1, 2)[:, 0]


def node_ids(*names):
    dump = json.loads(subprocess.run(["pw-dump"], capture_output=True, text=True).stdout)
    found = {o["info"]["props"].get("node.name"): o["id"] for o in dump if o.get("type", "").endswith("Node")}
    return [found.get(n) for n in names]


class Rig:
    """A whole plugin, sockets and effects, wired to nothing else."""

    def __init__(self, chain, bypass=False):
        self.plugin = Plugin("measure", "Measure", chain=chain, bypass=bypass)
        gen = confgen.build(self.plugin, TMP / "ir")
        self.conf = TMP / "measure.conf"
        self.conf.write_text(gen.text)

    def __enter__(self):
        try:
            return self._start()
        except BaseException:
            self.__exit__()
            raise

    def _start(self):
        for side in ("in", "out"):
            # Without the papa.* marks, so that a running engine does not count them as a plugin.
            props = {k: v for k, v in confgen.socket_props(self.plugin, side).items() if not k.startswith("papa.")}
            props["object.linger"] = True
            subprocess.run(["pw-cli", "create-node", "adapter", spa.dumps(props)], check=True, stdout=subprocess.DEVNULL)
        self.proc = subprocess.Popen(["pipewire", "-c", str(self.conf)], stdout=subprocess.DEVNULL,
                                     stderr=open(TMP / "pw.log", "w"))
        names = ("papa.measure", "papa.measure.fx.in", "papa.measure.fx.out", "papa.measure.out")
        for _ in range(50):
            if all(node_ids(*names)):
                break
            time.sleep(0.1)
        else:
            raise RuntimeError((TMP / "pw.log").read_text())
        time.sleep(0.2)
        for a, b in (("papa.measure:monitor", "papa.measure.fx.in:input"),
                     ("papa.measure.fx.out:output", "papa.measure.out:input")):
            for ch in ("FL", "FR"):
                subprocess.run(["pw-link", f"{a}_{ch}", f"{b}_{ch}"], check=True)
        time.sleep(0.2)
        return self

    def __exit__(self, *exc):
        if getattr(self, "proc", None):
            self.proc.terminate()
            self.proc.wait()
        for node in node_ids("papa.measure", "papa.measure.out"):
            if node:
                subprocess.run(["pw-cli", "destroy", str(node)], stdout=subprocess.DEVNULL)

    def run(self, x):
        src, dst = TMP / "in.wav", TMP / "out.wav"
        write_wav(src, np.concatenate([x, np.zeros(RATE // 2)]))
        rec = subprocess.Popen(["pw-record", "--target", "papa.measure.out", "--rate", str(RATE), "--channels", "2",
                                "-P", '{ node.dont-reconnect = true node.dont-fallback = true }', str(dst)],
                               stderr=subprocess.DEVNULL)
        time.sleep(0.4)
        subprocess.run(["pw-play", "--target", "papa.measure", "-P", '{ node.dont-fallback = true }', str(src)],
                       check=True)
        time.sleep(0.3)
        rec.terminate()
        rec.wait()
        return read_wav(dst)


def rms_db(x):
    return 20 * np.log10(np.sqrt(np.mean(x ** 2)) + 1e-12)


def tone(freq, db, seconds=1.0):
    t = np.arange(int(RATE * seconds)) / RATE
    return 10 ** (db / 20) * np.sin(2 * np.pi * freq * t)


def tone_level(y, freq, steady=False):
    """Level of a steady tone: the loudest part of the recording, or with
    steady=True the typical level once it has settled (skips attack overshoot)."""
    win = int(RATE * 0.1)
    levels = [rms_db(y[i:i + win]) for i in range(0, len(y) - win, win // 2)]
    if steady:
        audible = sorted(v for v in levels if v > max(levels) - 20)
        return audible[len(audible) // 2] + 3.01
    return max(levels) + 3.01  # sine RMS to peak dBFS


def check_response(name, chain, freqs=(50, 100, 200, 300, 500, 1000, 2000, 3400, 5000, 10000, 15000)):
    stages = []
    for fx in chain:
        e = effects.get(fx.type)
        stages += [effects.coefficients(b) for b in e.response(e.values(fx.params))]
    worst = 0.0
    rows = []
    with Rig(chain) as rig:
        for f in freqs:
            got = tone_level(rig.run(tone(f, -12, 0.6)), f) + 12
            want = effects.magnitude_db(stages, f)
            if want > -30:
                worst = max(worst, abs(got - want))
            rows.append(f"{f:>6} Hz  measured {got:+6.1f} dB  drawn {want:+6.1f} dB")
    print(f"[{name}] max difference {worst:.2f} dB (where above -30 dB)")
    print("    " + "\n    ".join(rows))
    return worst


def vowel(f0, seconds=2.0, formants=((700, 80), (1220, 90), (2600, 120))):
    """A sung "a": harmonics of f0 shaped by three formants."""
    t = np.arange(int(RATE * seconds)) / RATE
    x = np.zeros_like(t)
    for h in range(1, int(5000 / f0)):
        amp = sum(1 / (1 + ((h * f0 - fc) / bw) ** 2) for fc, bw in formants) / h ** 0.3
        x += amp * np.sin(2 * np.pi * h * f0 * t)
    return 0.3 * x / np.max(np.abs(x))


def f0_of(y, lo=50, hi=1000):
    """The fundamental, by autocorrelation."""
    y = y - y.mean()
    c = np.correlate(y, y, "full")[len(y) - 1:]
    a = int(RATE / hi)
    return RATE / (a + np.argmax(c[a:int(RATE / lo)]))


def pitch_track(y, win=2048, hop=512):
    return np.array([f0_of(y[i:i + win]) for i in range(0, len(y) - win, hop)])


def audible(y, threshold=0.01):
    """The part of a recording with sound in it (the recordings start and end with silence)."""
    loud = np.flatnonzero(np.abs(y) > threshold)
    return y[loud[0]:loud[-1]] if len(loud) else y[:0]


def peak_freqs(y, count):
    s = np.abs(np.fft.rfft(y * np.hanning(len(y))))
    f = np.fft.rfftfreq(len(y), 1 / RATE)
    return sorted(round(float(f[i])) for i in np.argsort(s)[-count:])


def k_weighted(x):
    """ITU-R BS.1770's K-weighting, at 48 kHz."""
    def biquad(x, b, a):
        y, z1, z2 = np.zeros_like(x), 0.0, 0.0
        for i, v in enumerate(x):
            y[i] = o = b[0] * v + z1
            z1, z2 = b[1] * v - a[1] * o + z2, b[2] * v - a[2] * o
        return y
    x = biquad(x, (1.53512485958697, -2.69169618940638, 1.19839281085285), (1, -1.69065929318241, 0.73248077421585))
    return biquad(x, (1.0, -2.0, 1.0), (1, -1.99004745483398, 0.99007225036621))


def lufs(x):
    return -0.691 + 10 * np.log10(np.mean(k_weighted(np.asarray(x, float)) ** 2) + 1e-20)


def speech(seconds, loudness, seed=5):
    """Something like talking: a vowel in syllables (4 a second), a little hiss between them."""
    rng = np.random.default_rng(seed)
    t = np.arange(int(RATE * seconds)) / RATE
    phase = np.cumsum((140 + 15 * np.sin(2 * np.pi * 0.7 * t)) / RATE)
    x = sum(np.sin(2 * np.pi * h * phase) / h for h in range(1, 25))
    x = x * np.clip(np.sin(2 * np.pi * 4 * t), 0, None) ** 0.5
    x = x + 0.05 * rng.normal(size=len(t)) * (np.sin(2 * np.pi * 4 * t + 2) > 0.8)
    return x * 10 ** ((loudness - lufs(x)) / 20)


def check_levels(name, chain, levels, expect, steady=False):
    with Rig(chain) as rig:
        for db in levels:
            got = tone_level(rig.run(tone(1000, db, 1.0)), 1000, steady)
            print(f"[{name}] in {db:+5.1f} dBFS -> out {got:+6.1f} dBFS   expected {expect(db):+6.1f}")


def main(which):
    if not which or "filters" in which:
        check_response("high-pass 300", [Fx("highpass", {"freq": 300})])
        check_response("low-pass 3400", [Fx("lowpass", {"freq": 3400})])
    if not which or "eq" in which:
        check_response("eq", [Fx("eq", {"low": 6, "mid": -4, "mid_freq": 1000, "high": 3})])
    if not which or "gain" in which:
        check_levels("gain -6", [Fx("gain", {"gain": -6})], (-12,), lambda d: d - 6)
    if not which or "bypass" in which:
        with Rig([Fx("gain", {"gain": -12})], bypass=True) as rig:
            print(f"[bypass] gain -12 bypassed: in -10 -> out {tone_level(rig.run(tone(1000, -10)), 1000):+.1f}")
    if not which or "comp" in which:
        th, ratio = -20, 4

        def comp(d):
            return d if d < th else th + (d - th) / ratio

        check_levels("compressor -20 4:1", [Fx("compressor", {"threshold": th, "ratio": ratio, "response": 20})],
                     (-40, -30, -20, -10, -3), comp, steady=True)
    if not which or "sat" in which:
        def sat(d, drive=12):
            g = 10 ** (drive / 20)
            a = 10 ** (d / 20) * g
            return 20 * np.log10(a / (1 + a)) - drive / 2  # peak of the clipped sine, roughly

        check_levels("saturation 12 dB", [Fx("saturation", {"drive": 12})], (-30, -20, -10, -3), sat)
    if not which or "gate" in which:
        check_levels("gate -50", [Fx("gate", {"threshold": -50})], (-70, -56, -52, -48, -40), lambda d: d if d >= -50 else d + 6 * (d + 50))
    if not which or "echo" in which:
        with Rig([Fx("echo", {"time": 300, "feedback": 50, "level": 50})]) as rig:
            click = np.zeros(RATE * 2)
            click[:48] = 0.5
            y = np.abs(rig.run(click))
            start = int(np.argmax(y > 0.1))
            peaks = [round(20 * np.log10(y[start + k * 14400 - 200: start + k * 14400 + 200].max() + 1e-9), 1)
                     for k in range(4)]
            print(f"[echo 300 ms, 50 %] peaks at 0/300/600/900 ms: {peaks} dB (expect 0, -6, -12, -18 below the click)")
    if not which or "reverb" in which:
        with Rig([Fx("reverb", {"size": 50, "mix": 100})]) as rig:
            burst = np.zeros(RATE * 3)
            burst[:RATE // 10] = np.random.default_rng(1).normal(0, 0.1, RATE // 10)
            y = rig.run(burst)
            start = int(np.argmax(np.abs(y) > 0.01))
            env = [round(rms_db(y[start + int(t * RATE): start + int((t + 0.1) * RATE)]), 1) for t in (0.1, 0.5, 1.0, 1.5)]
            print(f"[reverb 50 %, RT60 {decay_time(50):.2f} s] level at "
                  f"0.1/0.5/1.0/1.5 s: {env} dB (should fall ~ 60 dB per RT60)")
    if not which or "denoise" in which:
        with Rig([Fx("denoise", {})]) as rig:
            noise = np.random.default_rng(2).normal(0, 0.05, RATE * 2)
            print(f"[denoise] white noise {rms_db(noise):+.1f} dB -> {rms_db(rig.run(noise)[RATE // 2:RATE * 2]):+.1f} dB")
    if not which or "pitch" in which:
        voice = vowel(150)
        for pitch, formant in ((5, 0), (-7, -3), (12, 12)):
            with Rig([Fx("pitch", {"pitch": pitch, "formant": formant})]) as rig:
                y = audible(rig.run(voice))
                got = np.median(pitch_track(y[RATE // 4:-RATE // 4]))
                want = 150 * 2 ** (pitch / 12)
                print(f"[pitch {pitch:+} st, formant {formant:+}] 150 Hz -> {got:.1f} Hz (want {want:.1f}, "
                      f"{1200 * np.log2(got / want):+.0f} cents), level {rms_db(y) - rms_db(voice):+.1f} dB")
        with Rig([Fx("pitch", {"pitch": 0, "wobble": 3, "wobble_rate": 1})]) as rig:
            y = audible(rig.run(vowel(150, 4.0)))
            st = 12 * np.log2(pitch_track(y[RATE // 4:-RATE // 4]) / 150)
            print(f"[pitch, wobble 3 st at 1 Hz] wanders between {st.min():+.1f} and {st.max():+.1f} st")
        burst = np.zeros(RATE)
        burst[:2400] = np.random.default_rng(3).normal(0, 0.2, 2400)
        delays = []
        for chain in ([], [Fx("pitch", {"pitch": 0})]):
            with Rig(chain) as rig:
                y = rig.run(burst)
                delays.append(int(np.argmax(np.abs(np.correlate(y, burst[:2400], "valid")))))
        print(f"[pitch] delay it adds: {(delays[1] - delays[0]) / RATE * 1000:.1f} ms")
    if not which or "chorus" in which:
        voice = vowel(150)
        for copies in (1, 3):
            with Rig([Fx("chorus", {"voices": copies, "mix": 50})]) as rig:
                y = audible(rig.run(voice))
                print(f"[chorus, {copies} copies, mix 50 %] level {rms_db(y) - rms_db(voice):+.1f} dB (expect about 0)")
        with Rig([Fx("chorus", {"voices": 1, "detune": 20, "rate": 1, "mix": 100})]) as rig:
            y = audible(rig.run(vowel(150, 3.0)))
            cents = 1200 * np.log2(pitch_track(y[RATE // 4:-RATE // 4], win=1024, hop=256) / 150)
            print(f"[chorus as vibrato, 20 cents] pitch between {cents.min():+.0f} and {cents.max():+.0f} cents")
    if not which or "crusher" in which:
        with Rig([Fx("crusher", {"bits": 4, "rate": 8000})]) as rig:
            y = audible(rig.run(tone(440, -2)), 0.05)
            changes = np.diff(np.flatnonzero(np.abs(np.diff(y)) > 1e-3))
            print(f"[bitcrusher 4 bit, 8 kHz] {len(np.unique(np.round(y, 2)))} levels (at most 17), "
                  f"each held {np.median(changes):.0f} samples (6)")
    if not which or "limiter" in which:
        x = speech(3, -20)
        x[RATE:RATE + 48] += 0.9  # a click
        for gain, ceiling in ((0, -1), (12, -1), (12, -6)):
            with Rig([Fx("limiter", {"gain": gain, "ceiling": ceiling})]) as rig:
                y = rig.run(x)
                print(f"[limiter +{gain} dB, ceiling {ceiling} dB] peaks of {20 * np.log10(np.abs(x).max()) + gain:+.1f} "
                      f"dBFS come out at {20 * np.log10(np.abs(y).max()):+.2f} dBFS")
        with Rig([Fx("limiter", {"ceiling": -1})]) as rig:
            print(f"[limiter, below the ceiling] 1 kHz at -12 dBFS -> {tone_level(rig.run(tone(1000, -12)), 1000):+.2f}")
    if not which or "autovol" in which:
        for loudness in (-30, -8):
            with Rig([Fx("autovolume", {"target": -18})]) as rig:
                y = audible(rig.run(speech(12, loudness)))
                print(f"[auto volume, target -18 LUFS] speech at {loudness} LUFS -> {lufs(y[-4 * RATE:]):.1f} LUFS "
                      "over the last 4 s")
        pause = 10 ** (-65 / 20) * np.random.default_rng(6).normal(size=4 * RATE)
        x = np.concatenate([speech(8, -30), pause, speech(3, -30, seed=7)])
        with Rig([Fx("autovolume", {"target": -18})]) as rig:
            y = rig.run(x)
            start = int(np.argmax(np.abs(y) > 0.01))
            gain_speech = lufs(y[start + 5 * RATE:start + 8 * RATE]) - lufs(x[5 * RATE:8 * RATE])
            gain_pause = lufs(y[start + 9 * RATE:start + 12 * RATE]) - lufs(x[9 * RATE:12 * RATE])
            print(f"[auto volume] gain while talking {gain_speech:+.1f} dB, in the pause after {gain_pause:+.1f} dB "
                  "(held, not raised)")
    if not which or "deesser" in which:
        for freq, db in ((8000, -10), (8000, -50), (1000, -6), (200, -3)):
            with Rig([Fx("deesser", {"threshold": -30, "range": 12})]) as rig:
                got = tone_level(rig.run(tone(freq, db)), freq, steady=True)
                print(f"[de-esser 6 kHz, -30 dB] {freq} Hz at {db} dBFS -> {got:+.1f} dBFS ({got - db:+.1f} dB)")
    if not which or "ringmod" in which:
        with Rig([Fx("ringmod", {"freq": 100})]) as rig:
            y = audible(rig.run(tone(1000, -12)))
            print(f"[ring mod 100 Hz] 1 kHz -> peaks at {peak_freqs(y, 2)} Hz (900, 1100), "
                  f"level {rms_db(y) + 12 + 3.01:+.1f} dB (expect about 0)")
        noise = np.random.default_rng(4).normal(0, 0.05, RATE * 2)
        for metal in (0, 50, 100):
            with Rig([Fx("ringmod", {"freq": 60, "metal": metal})]) as rig:
                y = rig.run(noise)[RATE // 4:RATE * 2]
                print(f"[ring mod, metal {metal} %] noise level {rms_db(y) - rms_db(noise):+.1f} dB (expect about 0)")


if __name__ == "__main__":
    main(set(sys.argv[1:]))
