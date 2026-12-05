"""Compare the app's Basic Pitch port with notes the original package wrote earlier (bp_demucs cache).

    python check_basic_pitch.py <backend/src> <MT_DATA> <nmp.onnx>

Result (5 Dec 2026): the same number of notes on all three songs (171, 385, 639); the onsets differ
only by the MIDI file's tick rounding. On the real recordings (bench_real.py) the port's scores equal
the original's in results/real_transcription.json (branch experiment/transcription-and-sections).
"""

import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])  # the app's backend/src
import librosa
import pretty_midi

from music_trainer.services.basic_pitch import SAMPLE_RATE, BasicPitchModel, BasicPitchSettings

old = Path(sys.argv[2])
model = BasicPitchModel(Path(sys.argv[3]))
for song in ("funk_100", "metal_180", "acoustic_nodrums_85"):
    y, _ = librosa.load(old / "transcription/stems/htdemucs_6s" / song / "guitar.wav", sr=SAMPLE_RATE, mono=True)
    mine = model.transcribe(y, BasicPitchSettings(minimum_hz=70, maximum_hz=1400, melodia_trick=False))
    pm = pretty_midi.PrettyMIDI(str(old / "transcription/bp_demucs" / f"{song}.mid"))
    inst = next(i for i in pm.instruments if i.name == "guitar")
    ref = sorted((round(n.start, 2), n.pitch) for n in inst.notes)
    got = sorted((round(n.onset, 2), n.pitch) for n in mine)
    common = len(set(ref) & set(got))
    print(f"{song}: original {len(ref)} notes, port {len(got)}, same onset (10 ms) and pitch: {common}")
