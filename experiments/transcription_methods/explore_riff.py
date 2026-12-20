"""What the tools hear in a passage of a guitar stem: Basic Pitch, Guitab as is, Guitab a whole step up.

    python explore_riff.py <backend/src> <guitar stem> <models dir> <start s> <end s>

<models dir> holds guitab/guitab_e25.safetensors and basic_pitch/nmp.onnx (the app's data/models).
"""

import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
import librosa
import numpy as np

from music_trainer.services.audio import decode_audio
from music_trainer.services.basic_pitch import BasicPitchModel, BasicPitchSettings
from music_trainer.services.guitab import SAMPLE_RATE, GuitabModel

stem, models = Path(sys.argv[2]), Path(sys.argv[3])
start, end = float(sys.argv[4]), float(sys.argv[5])
pad = 5.0
y = decode_audio(stem, SAMPLE_RATE)[int((start - pad) * SAMPLE_RATE) : int((end + 1) * SAMPLE_RATE)]
offset = start - pad
NAMES = "C C# D D# E F F# G G# A A# B".split()


def name(p: int) -> str:
    return f"{NAMES[p % 12]}{p // 12 - 1}"


# energy of the low notes (D2 .. A2), averaged over the passage
cqt = np.abs(librosa.cqt(y[int(pad * SAMPLE_RATE) :], sr=SAMPLE_RATE, fmin=librosa.midi_to_hz(33), n_bins=24))
energy = cqt.mean(axis=1)
print("low-note energy (relative to the loudest of A1..G#3):")
for i in range(5, 13):
    print(f"  {name(33 + i):4s} {energy[i] / energy.max():.2f}")

bp = BasicPitchModel(models / "basic_pitch" / "nmp.onnx").transcribe(
    y, BasicPitchSettings(minimum_hz=60, maximum_hz=1400, melodia_trick=False)
)
print("\nBasic Pitch (60-1400 Hz):")
for n in bp:
    if start <= n.onset + offset < end:
        print(f"  {n.onset + offset:7.2f} {n.offset - n.onset:5.2f}s {name(n.pitch):4s} conf {n.confidence:.2f}")

model = GuitabModel(models / "guitab" / "guitab_e25.safetensors")
for shift in (0, 2):
    # claimed at a higher rate, the audio sounds `shift` semitones higher (and shorter)
    ratio = 2 ** (shift / 12)
    shifted = y if shift == 0 else librosa.resample(y, orig_sr=SAMPLE_RATE * ratio, target_sr=SAMPLE_RATE)
    notes = model.transcribe(shifted)
    print(f"\nGuitab, audio {shift} semitones up (pitches moved back down; frets as on a guitar tuned {shift} down):")
    for n in notes:
        t = n.onset * ratio + offset
        if start <= t < end:
            length = (n.offset - n.onset) * ratio
            print(f"  {t:7.2f} {length:5.2f}s {name(n.pitch - shift):4s} s{n.string} f{n.fret:<2} conf {n.confidence:.2f}")
