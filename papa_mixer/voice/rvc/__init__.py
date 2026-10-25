"""What realtime voice conversion needs of RVC, Retrieval-based-Voice-Conversion-WebUI
(github.com/RVC-Project, MIT license: see LICENSE here).

Rewritten from its inference code to need nothing but torch, numpy and faiss
(no RVC installation, no transformers, librosa or torchaudio), computing the
same thing:

    hubert   the speech features of what comes in (HuBERT / ContentVec)
    rmvpe    its pitch (RMVPE)
    synth    the trained voice, which speaks those features at that pitch
    dsp      resampling, mel filters, loudness
    convert  all of it for one block of the realtime stream (rtrvc.py)

They load the voice models RVC trains (.pth, v1 and v2, with or without
pitch) and the two base models every RVC voice uses (see voice.install).
"""
