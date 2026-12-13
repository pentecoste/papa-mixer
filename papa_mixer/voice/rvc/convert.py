"""Conversion of the realtime stream, block by block: RVC's rtrvc.py (Voice) and
the buffering of its realtime_gui.py (Converter), without the GUI.

Each block is converted with two seconds of what came before it as context
(the speech features and the pitch need it), and joined to the last one where
the two line up best (SOLA), with a short crossfade.

Text to speech does not need any of that: its sentences are there whole
before they are said, so they are converted whole (Voice.infer_whole,
Converter.convert_whole), as RVC's WebUI converts a file: better, and in a
fraction of the time the sentence lasts.
"""

from __future__ import annotations

from pathlib import Path

import faiss
import numpy as np
import torch
import torch.nn.functional as F

from . import dsp, hubert, rmvpe, synth

F0_MIN, F0_MAX = 50, 1100
MEL_MIN, MEL_MAX = (1127 * np.log(1 + f / 700) for f in (F0_MIN, F0_MAX))


class UserError(Exception):
    """Something to tell the user as it is."""


class Voice:
    """A trained voice, with the base models it needs (shared with the voice it replaces)."""

    def __init__(self, model: str, index: str, device: torch.device, half: bool, assets: Path,
                 previous: Voice | None = None):
        self.device, self.half = device, half
        self.hubert = previous.hubert if previous else hubert.load(assets / "hubert_base.bin", device, half)
        self.rmvpe = previous.rmvpe if previous else rmvpe.RMVPE(assets / "rmvpe.pt", device, half)
        self.model = model
        if previous and previous.model == model:
            self.net_g, self.info = previous.net_g, previous.info
        else:
            try:
                self.net_g, self.info = synth.load(model, device, half)
            except Exception as error:
                if "out of memory" in str(error).lower():
                    raise
                raise UserError(f"Could not load the voice model {Path(model).name}: {error}") from error
        self.index = None
        if index:
            self.index = faiss.read_index(index)
            self.big_npy = self.index.reconstruct_n(0, self.index.ntotal)
        self.cache_pitch = torch.zeros(1024, device=device, dtype=torch.long)
        self.cache_pitchf = torch.zeros(1024, device=device, dtype=torch.float32)
        self.resamplers: dict[int, dsp.Resample] = {}

    @property
    def rate(self) -> int:
        return self.info["rate"]

    def pitch(self, x: torch.Tensor, shift: float) -> tuple[torch.Tensor, torch.Tensor]:
        """The pitch of x (16 kHz), shifted, as RVC's 256 steps and in Hz."""
        f0 = self.rmvpe(x, 0.03)
        unvoiced = f0 == 0
        if np.any(~unvoiced):
            f0[unvoiced] = np.interp(np.where(unvoiced)[0], np.where(~unvoiced)[0], f0[~unvoiced])
        f0 *= 2 ** (shift / 12)
        f0 = torch.from_numpy(f0).float().to(self.device)
        mel = 1127 * torch.log(1 + f0 / 700)
        mel[mel > 0] = (mel[mel > 0] - MEL_MIN) * 254 / (MEL_MAX - MEL_MIN) + 1
        mel[mel <= 1] = 1
        mel[mel > 255] = 255
        return torch.round(mel).long(), f0

    def infer(self, wav16: torch.Tensor, block16: int, skip_head: int, return_length: int,
              pitch_shift: float, formant_shift: float, index_rate: float) -> torch.Tensor:
        """The converted audio (at the voice's rate) of the last block of wav16."""
        with torch.no_grad():
            feats = self.hubert((wav16.half() if self.half else wav16.float()).view(1, -1), self.info["version"])
            feats = torch.cat((feats, feats[:, -1:, :]), 1)
            if self.index is not None and index_rate:
                # Lean the features towards the voice's own, found in the index.
                npy = feats[0][skip_head // 2:].cpu().numpy().astype("float32")
                score, ix = self.index.search(npy, k=8)
                if (ix >= 0).all():
                    weight = np.square(1 / np.maximum(score, 1e-8))
                    weight /= weight.sum(axis=1, keepdims=True)
                    npy = np.sum(self.big_npy[ix] * np.expand_dims(weight, axis=2), axis=1)
                    found = torch.from_numpy(npy.astype("float16" if self.half else "float32")).to(self.device)
                    feats[0][skip_head // 2:] = found * index_rate + (1 - index_rate) * feats[0][skip_head // 2:]
            p_len = wav16.shape[0] // 160
            factor = 2 ** (formant_shift / 12)
            return_length2 = int(np.ceil(return_length * factor))
            pitch = pitchf = None
            if self.info["f0"]:
                frames = block16 + 800
                frames = 5120 * ((frames - 1) // 5120 + 1) - 160  # what RMVPE takes best
                coarse, hz = self.pitch(wav16[-frames:], pitch_shift - formant_shift)
                shift = block16 // 160
                self.cache_pitch[:-shift] = self.cache_pitch[shift:].clone()
                self.cache_pitchf[:-shift] = self.cache_pitchf[shift:].clone()
                self.cache_pitch[4 - coarse.shape[0]:] = coarse[3:-1]
                self.cache_pitchf[4 - coarse.shape[0]:] = hz[3:-1]
                pitch = self.cache_pitch[None, -p_len:]
                pitchf = self.cache_pitchf[None, -p_len:] * return_length2 / return_length
            feats = F.interpolate(feats.permute(0, 2, 1), scale_factor=2).permute(0, 2, 1)[:, :p_len, :]
            lengths = torch.LongTensor([p_len]).to(self.device)
            sid = torch.LongTensor([0]).to(self.device)
            audio = self.net_g.infer(feats, lengths, pitch, pitchf, sid, skip_head, return_length,
                                     return_length2).squeeze(1).float()
            upp = int(np.floor(factor * self.rate // 100))
            if upp != self.rate // 100:
                if upp not in self.resamplers:
                    self.resamplers[upp] = dsp.Resample(upp, self.rate // 100).to(self.device)
                audio = self.resamplers[upp](audio[:, : return_length * upp])
            return audio.squeeze()

    def infer_whole(self, wav16: torch.Tensor, pitch_shift: float, formant_shift: float,
                    index_rate: float) -> torch.Tensor:
        """The converted audio (at the voice's rate) of all of wav16 at once: what RVC's WebUI does
        with a file. For speech that is there whole before it is said (text to speech): every
        word has all the sentence around it, and there are no blocks to join."""
        with torch.no_grad():
            feats = self.hubert((wav16.half() if self.half else wav16.float()).view(1, -1), self.info["version"])
            feats = torch.cat((feats, feats[:, -1:, :]), 1)
            if self.index is not None and index_rate:
                npy = feats[0].cpu().numpy().astype("float32")
                score, ix = self.index.search(npy, k=8)
                if (ix >= 0).all():
                    weight = np.square(1 / np.maximum(score, 1e-8))
                    weight /= weight.sum(axis=1, keepdims=True)
                    npy = np.sum(self.big_npy[ix] * np.expand_dims(weight, axis=2), axis=1)
                    found = torch.from_numpy(npy.astype("float16" if self.half else "float32")).to(self.device)
                    feats[0] = found * index_rate + (1 - index_rate) * feats[0]
            length = wav16.shape[0] // 160
            factor = 2 ** (formant_shift / 12)
            pitch = pitchf = None
            if self.info["f0"]:
                coarse, hz = self.pitch(wav16, pitch_shift - formant_shift)
                length = min(length, coarse.shape[0])
            length2 = int(np.ceil(length * factor))
            if self.info["f0"]:
                pitch, pitchf = coarse[None, :length], hz[None, :length] * length2 / length
            feats = F.interpolate(feats.permute(0, 2, 1), scale_factor=2).permute(0, 2, 1)[:, :length, :]
            lengths = torch.LongTensor([length]).to(self.device)
            sid = torch.LongTensor([0]).to(self.device)
            audio = self.net_g.infer(feats, lengths, pitch, pitchf, sid, 0, length, length2).squeeze(1).float()
            upp = int(np.floor(factor * self.rate // 100))
            if upp != self.rate // 100:
                if upp not in self.resamplers:
                    self.resamplers[upp] = dsp.Resample(upp, self.rate // 100).to(self.device)
                audio = self.resamplers[upp](audio[:, : length * upp])
            return audio.squeeze()


class Converter:
    """The realtime stream through a Voice: input buffers, resampling, loudness, SOLA."""

    def __init__(self, settings: dict, assets: Path, previous: Converter | None = None):
        cuda = torch.cuda.is_available()
        self.device = torch.device("cuda:0" if cuda else "cpu")
        model = settings["model"]
        if not model or not Path(model).is_file():
            raise UserError(f"Voice model not found: {model or 'none chosen'}")
        self.index = settings["index"] if settings["index"] and Path(settings["index"]).is_file() else ""
        self.voice = Voice(model, self.index, self.device, cuda, assets, previous.voice if previous else None)
        self.settings = {}
        self.to16k: dict[int, dsp.Resample] = {}  # for whole sentences (convert_whole), by their rate
        self.configure(settings)
        # The first block is slow (CUDA starts up): not while someone talks.
        self.process(np.zeros(self.block, np.float32))

    def configure(self, settings: dict) -> bool:
        """Apply settings: live ones at once, block sizes by setting the buffers up again
        (and running a block through them: new sizes are slow the first time). True then."""
        old, self.settings = self.settings, dict(settings)
        sizes = ("block_time", "crossfade_time", "extra_time", "rate")
        if any(settings[k] != old.get(k) for k in sizes):
            self.setup()
            if old:
                self.process(np.zeros(self.block, np.float32))
            return True
        return False

    def setup(self) -> None:
        s, dev = self.settings, self.device
        rate = s["rate"]
        zc = self.zc = rate // 100

        def frames(seconds):
            return int(np.round(seconds * rate / zc)) * zc

        self.block = frames(s["block_time"])
        self.block16 = 160 * self.block // zc
        crossfade = frames(s["crossfade_time"])
        self.sola_buffer_frame = min(crossfade, 4 * zc)
        self.sola_search_frame = zc
        self.extra = frames(s["extra_time"])
        self.input_wav = torch.zeros(self.extra + crossfade + self.sola_search_frame + self.block,
                                     device=dev, dtype=torch.float32)
        self.input_wav_res = torch.zeros(160 * self.input_wav.shape[0] // zc, device=dev, dtype=torch.float32)
        self.rms_buffer = np.zeros(4 * zc, dtype="float32")
        self.sola_buffer = torch.zeros(self.sola_buffer_frame, device=dev, dtype=torch.float32)
        self.sola_den_kernel = torch.ones(1, 1, self.sola_buffer_frame, device=dev, dtype=torch.float32)
        self.skip_head = self.extra // zc
        self.return_length = (self.block + self.sola_buffer_frame + self.sola_search_frame) // zc
        self.fade_in = torch.sin(0.5 * np.pi * torch.linspace(0.0, 1.0, steps=self.sola_buffer_frame,
                                                               device=dev, dtype=torch.float32)) ** 2
        self.fade_out = 1 - self.fade_in
        self.resampler = dsp.Resample(rate, 16000).to(dev)
        self.resampler2 = dsp.Resample(self.voice.rate, rate).to(dev) if self.voice.rate != rate else None

    def convert_whole(self, samples: np.ndarray, rate: int) -> np.ndarray:
        """A whole sentence (mono, at `rate`) converted at once, at the stream's rate and with its
        peak where it was. Leaves the stream's buffers alone: it can run between its blocks."""
        s, dev = self.settings, self.device
        with torch.no_grad():
            if rate not in self.to16k:
                self.to16k[rate] = dsp.Resample(rate, 16000).to(dev)
            x = torch.from_numpy(np.ascontiguousarray(samples, np.float32)).to(dev)
            pad = torch.zeros(1600, device=dev)  # 100 ms each side: the first and last words get context
            wav16 = torch.cat([pad, self.to16k[rate](x[None]).squeeze(0), pad])
            audio = self.voice.infer_whole(wav16, s["pitch"], s["formant"], s["index_rate"])
            if self.resampler2 is not None:
                audio = self.resampler2(audio[None]).squeeze(0)
            y = audio.cpu().numpy().astype(np.float32)
        peak_in, peak_out = float(np.abs(samples).max(initial=0)), float(np.abs(y).max(initial=0))
        if peak_out > 0:
            y *= peak_in / peak_out
        return y

    def skip(self, indata: np.ndarray) -> np.ndarray:
        """A silent block: keep it as context, convert nothing."""
        block = self.block
        with torch.no_grad():
            self.input_wav[:-block] = self.input_wav[block:].clone()
            self.input_wav[-block:] = torch.from_numpy(np.ascontiguousarray(indata)).to(self.device)
            self.input_wav_res[:-self.block16] = self.input_wav_res[self.block16:].clone()
            self.input_wav_res[-self.block16:] = 0
            self.sola_buffer.zero_()
        return np.zeros(block, np.float32)

    def process(self, indata: np.ndarray) -> np.ndarray:
        s, zc, block = self.settings, self.zc, self.block
        if s["threshold"] > -60:
            # Silence what is quieter than the threshold, 10 ms at a time.
            indata = np.append(self.rms_buffer, indata)
            loudness = dsp.rms(torch.from_numpy(indata), 4 * zc, zc)[2:].numpy()
            self.rms_buffer[:] = indata[-4 * zc:]
            indata = indata[2 * zc - zc // 2:]
            quiet = 20 * np.log10(np.maximum(loudness, 1e-5)) < s["threshold"]
            for i in np.nonzero(quiet)[0]:
                indata[i * zc:(i + 1) * zc] = 0
            indata = indata[zc // 2:]
        with torch.no_grad():
            self.input_wav[:-block] = self.input_wav[block:].clone()
            self.input_wav[-indata.shape[0]:] = torch.from_numpy(np.ascontiguousarray(indata)).to(self.device)
            self.input_wav_res[:-self.block16] = self.input_wav_res[self.block16:].clone()
            resample_input = self.input_wav[-indata.shape[0] - 2 * zc:]
            self.input_wav_res[-160 * (indata.shape[0] // zc + 1):] = self.resampler(resample_input)[160:]
            infer_wav = self.voice.infer(self.input_wav_res, self.block16, self.skip_head, self.return_length,
                                         s["pitch"], s["formant"], s["index_rate"] if self.index else 0.0)
            if self.resampler2 is not None:
                infer_wav = self.resampler2(infer_wav)
            if s["rms_mix_rate"] < 1:
                # Follow the loudness of the voice going in.
                n = infer_wav.shape[0]

                def envelope(x):
                    return F.interpolate(dsp.rms(x, 4 * zc, zc)[None, None], size=n + 1, mode="linear",
                                         align_corners=True)[0, 0, :-1]

                rms1 = envelope(self.input_wav[self.extra:][:n])
                rms2 = torch.clamp(envelope(infer_wav), min=1e-3)
                infer_wav *= torch.pow(rms1 / rms2, 1.0 - s["rms_mix_rate"])
            # SOLA, from DDSP-SVC: join this block to the last one where they line up best.
            conv_input = infer_wav[None, None, : self.sola_buffer_frame + self.sola_search_frame]
            cor_nom = F.conv1d(conv_input, self.sola_buffer[None, None, :])
            cor_den = torch.sqrt(F.conv1d(conv_input ** 2, self.sola_den_kernel) + 1e-8)
            offset = int(torch.argmax(cor_nom[0, 0] / cor_den[0, 0]))
            infer_wav = infer_wav[offset:]
            infer_wav[: self.sola_buffer_frame] *= self.fade_in
            infer_wav[: self.sola_buffer_frame] += self.sola_buffer * self.fade_out
            self.sola_buffer[:] = infer_wav[block: block + self.sola_buffer_frame]
            return infer_wav[:block].cpu().numpy()
