"""Guitar on 3 real band recordings vs aligned fan-made MIDI (rough answer key, as test_real_transcription.py).

    python bench_real.py <backend/src> <OLD data dir> <weights dir> <out json>

Onset within 100 ms (the alignment is ~45 ms off); exact pitch, and pitch class (octaves forgiven).
Inputs: the htdemucs_6s guitar stem, the whole mix.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
import librosa
import mir_eval
import numpy as np
import pretty_midi

from music_trainer.services.basic_pitch import BasicPitchModel, BasicPitchSettings
from music_trainer.services.guitab import SAMPLE_RATE, GuitabModel

OLD = Path(sys.argv[2])
WEIGHTS = Path(sys.argv[3])
SONGS = {
    "0027_blackened": ("Metallica/Blackened.mid", "blackened"),
    "0065_deadandbloated": ("Stone Temple Pilots/Dead & Bloated.mid", "deadbloated"),
    "0110_girlsandboys": ("Blur/Girls & Boys.mid", "girlsboys"),
}


def reference(song: str) -> np.ndarray:
    midi, key = SONGS[song]
    path = np.load(OLD / "transcription/align_cache" / f"synctoolbox__{song}__{key}.npz")
    audio_t, score_t = path["audio_t"], path["score_t"]
    order = np.argsort(score_t)
    notes = []
    for inst in pretty_midi.PrettyMIDI(str(OLD / "lakh/clean_midi" / midi)).instruments:
        if inst.is_drum or not 24 <= inst.program <= 31:
            continue
        for n in inst.notes:
            if score_t.min() <= n.start <= score_t.max():
                notes.append((np.interp(n.start, score_t[order], audio_t[order]),
                              np.interp(n.end, score_t[order], audio_t[order]), n.pitch))
    return np.array(notes, dtype=float)


def f_measure(ref: np.ndarray, est: np.ndarray, pitch_class: bool) -> tuple[float, float, float]:
    if len(ref) == 0 or len(est) == 0:
        return 0.0, 0.0, 0.0
    r, e = ref.copy(), est.copy()
    if pitch_class:
        r[:, 2], e[:, 2] = 60 + r[:, 2] % 12, 60 + e[:, 2] % 12
    r[:, 1] = np.maximum(r[:, 1], r[:, 0] + 0.01)
    e[:, 1] = np.maximum(e[:, 1], e[:, 0] + 0.01)
    hz = mir_eval.util.midi_to_hz
    p, rc, f, _ = mir_eval.transcription.precision_recall_f1_overlap(
        r[:, :2], hz(r[:, 2]), e[:, :2], hz(e[:, 2]), onset_tolerance=0.1, offset_ratio=None)
    return round(p, 3), round(rc, 3), round(f, 3)


guitab = GuitabModel(WEIGHTS / "guitab_e25.safetensors")
bp = BasicPitchModel(WEIGHTS / "nmp.onnx")
methods = {
    "guitab": lambda y: [(n.onset, n.offset, n.pitch) for n in guitab.transcribe(y)],
    "basic_pitch": lambda y: [(n.onset, n.offset, n.pitch) for n in bp.transcribe(
        y, BasicPitchSettings(minimum_hz=70, maximum_hz=1400, melodia_trick=False))],
}
rows = {}
for song in SONGS:
    ref = reference(song)
    inputs = {
        "demucs": OLD / "transcription/stems/real_htdemucs_6s" / song / "guitar.wav",
        "mix": OLD / "songs" / f"{song}.wav",
    }
    for input_name, wav in inputs.items():
        y, _ = librosa.load(wav, sr=SAMPLE_RATE, mono=True)
        for method, run in methods.items():
            est = np.array(run(y), dtype=float).reshape(-1, 3)
            row = {"exact": f_measure(ref, est, False), "pitch_class": f_measure(ref, est, True),
                   "ref": len(ref), "est": len(est)}
            rows.setdefault(f"{input_name}/{method}", {})[song] = row
            print(song, input_name, method, row, flush=True)
summary = {
    k: {"exact_F": round(float(np.mean([r["exact"][2] for r in v.values()])), 3),
        "pitch_class_F": round(float(np.mean([r["pitch_class"][2] for r in v.values()])), 3)}
    for k, v in rows.items()
}
print(json.dumps(summary, indent=1))
Path(sys.argv[4]).write_text(json.dumps({"summary": summary, "per_song": rows}, indent=1))
