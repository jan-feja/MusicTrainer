"""Which per-note score tells right notes from wrong ones? Precision of the notes above a threshold.

    python calibrate_confidence.py <backend/src> <MT_DATA> <weights dir> <out json>

Results (5 Dec 2026): results/transcription_confidence.json; Guitab's onset probability ranks right notes best (docs/transcription.md).

Sets: score songs (htdemucs_6s guitar stems), IDMT licks (every 4th file), 2 real recordings.
A note is right if a reference note has its pitch and an onset within 50 ms (100 ms for the real ones).
Scores per note (Guitab): the app's first one (max of onset and string activity at the start),
the onset peak, the pitch probability (any string playing that pitch, first frames), the note's
length, and products of those. Basic Pitch: its mean note activation.
"""

import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, sys.argv[1])
import librosa
import mir_eval
import numpy as np
import pretty_midi

from music_trainer.services import guitab as G
from music_trainer.services.basic_pitch import BasicPitchModel, BasicPitchSettings

OLD, WEIGHTS = Path(sys.argv[2]), Path(sys.argv[3])
SR = G.SAMPLE_RATE
model = G.GuitabModel(WEIGHTS / "guitab_e25.safetensors")
bp = BasicPitchModel(WEIGHTS / "nmp.onnx")
OPEN = np.array([G.OPEN_PITCH[s] for s in G.STRINGS])


def items():
    for song_dir in sorted((OLD / "score_stems").iterdir()):
        notes = json.loads((song_dir / "notes.json").read_text()).get("guitar")
        if notes:
            yield "score", OLD / "transcription/stems/htdemucs_6s" / song_dir.name / "guitar.wav", [(a, b, int(p)) for a, b, p, _ in notes], 0.05
    root = OLD / "idmt/IDMT-SMT-GUITAR_V2/dataset2"
    licks = [x for x in sorted((root / "annotation").glob("*Lick*.xml")) if (root / "audio" / f"{x.stem}.wav").exists()][::4]
    for xml in licks:
        ref = [(float(e.findtext("onsetSec")), float(e.findtext("offsetSec")), int(e.findtext("pitch")))
               for e in ET.parse(xml).getroot().iter("event")]
        yield "idmt", root / "audio" / f"{xml.stem}.wav", ref, 0.05
    real = {"0027_blackened": ("Metallica/Blackened.mid", "blackened"), "0110_girlsandboys": ("Blur/Girls & Boys.mid", "girlsboys")}
    for song, (midi, key) in real.items():
        path = np.load(OLD / "transcription/align_cache" / f"synctoolbox__{song}__{key}.npz")
        a, s = path["audio_t"], path["score_t"]
        o = np.argsort(s)
        ref = [(np.interp(n.start, s[o], a[o]), np.interp(n.end, s[o], a[o]), n.pitch)
               for inst in pretty_midi.PrettyMIDI(str(OLD / "lakh/clean_midi" / midi)).instruments
               if not inst.is_drum and 24 <= inst.program <= 31 for n in inst.notes if s.min() <= n.start <= s.max()]
        yield "real", OLD / "transcription/stems/real_htdemucs_6s" / song / "guitar.wav", ref, 0.1


def matched(ref, est, tol):
    if not est or not ref:
        return np.zeros(len(est), bool)
    r = np.array(ref, float)
    e = np.array([n[:3] for n in est], float)
    r[:, 1] = np.maximum(r[:, 1], r[:, 0] + 0.01)
    e[:, 1] = np.maximum(e[:, 1], e[:, 0] + 0.01)
    hz = mir_eval.util.midi_to_hz
    pairs = mir_eval.transcription.match_notes(r[:, :2], hz(r[:, 2]), e[:, :2], hz(e[:, 2]), onset_tolerance=tol, offset_ratio=None)
    ok = np.zeros(len(est), bool)
    ok[[j for _, j in pairs]] = True
    return ok


rows = {"score": [], "idmt": [], "real": []}
bp_rows = {"score": [], "idmt": [], "real": []}
totals = {"score": 0, "idmt": 0, "real": 0}
for kind, wav, ref, tol in items():
    y, _ = librosa.load(wav, sr=SR, mono=True)
    tab, onset = model.probabilities(G.compute_cqt(y))
    notes = G.extract_notes(tab, onset, model.params)
    feats = []
    for n in notes:
        t = int(round(n.onset * G.FRAMES_PER_SECOND))
        frames = max(1, int(round((n.offset - n.onset) * G.FRAMES_PER_SECOND)))
        col = G.STRINGS.index(n.string)
        head = slice(t, min(len(tab), t + 3))
        # probability that some string plays this pitch, over the first frames
        frets = n.pitch - OPEN
        valid = (frets >= 0) & (frets < G.N_CLASSES - 1)
        p_each = np.zeros((head.stop - head.start, 6))
        for s in np.flatnonzero(valid):
            p_each[:, s] = tab[head, s, frets[s] + 1]
        pitch_p = float((1 - np.prod(1 - p_each, axis=1)).mean())
        onset_p = float(onset[t, col])
        active = float(1 - tab[t, col, 0])
        string_share = float(p_each[:, col].mean() / max(p_each.sum(axis=1).mean(), 1e-6))
        feats.append({"current": max(onset_p, active), "onset": onset_p, "pitch": pitch_p,
                      "frames": frames, "string_share": string_share})
    ok = matched(ref, [(n.onset, n.offset, n.pitch) for n in notes], tol)
    rows[kind] += [dict(f, ok=bool(k)) for f, k in zip(feats, ok)]
    totals[kind] += len(ref)
    bnotes = bp.transcribe(y, BasicPitchSettings(minimum_hz=70, maximum_hz=1400, melodia_trick=False))
    bok = matched(ref, [(n.onset, n.offset, n.pitch) for n in bnotes], tol)
    bp_rows[kind] += [{"amp": n.confidence, "ok": bool(k)} for n, k in zip(bnotes, bok)]
    print(kind, wav.stem, len(notes), int(ok.sum()), len(ref), flush=True)


def scores(r):
    length = min(1.0, r["frames"] / 6)
    return {
        "current": r["current"], "onset": r["onset"], "pitch": r["pitch"],
        "onset*pitch": r["onset"] * r["pitch"],
        "pitch*length": r["pitch"] * length,
        "onset*pitch*length": r["onset"] * r["pitch"] * length,
        "sqrt(onset*pitch)*length": (r["onset"] * r["pitch"]) ** 0.5 * length,
    }


def curve(values, ok, total):
    """Average precision, and precision / share of right notes kept at a few thresholds."""
    order = np.argsort(-np.asarray(values))
    hits = np.asarray(ok)[order]
    precision = np.cumsum(hits) / np.arange(1, len(hits) + 1)
    ap = float((precision * hits).sum() / max(hits.sum(), 1))
    out = {"AP": round(ap, 3)}
    for keep in (1.0, 0.75, 0.5, 0.25):  # keep the top share of the notes
        k = max(1, int(len(hits) * keep))
        out[f"top{int(keep * 100)}%"] = (round(float(precision[k - 1]), 3), round(float(hits[:k].sum() / total), 3))
    return out


result = {}
for kind in rows:
    ok = [r["ok"] for r in rows[kind]]
    per = {name: curve([scores(r)[name] for r in rows[kind]], ok, totals[kind]) for name in scores(rows[kind][0])}
    per["basic_pitch amp"] = curve([r["amp"] for r in bp_rows[kind]], [r["ok"] for r in bp_rows[kind]], totals[kind])
    # thresholds of the chosen score: precision and recall above each
    sel = np.array([scores(r)["sqrt(onset*pitch)*length"] for r in rows[kind]])
    okk = np.array(ok)
    per["thresholds sqrt(onset*pitch)*length"] = {
        f"{t:.1f}": (round(float(okk[sel >= t].mean()), 3) if (sel >= t).any() else None,
                     round(float(okk[sel >= t].sum() / totals[kind]), 3)) for t in (0.0, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8)}
    result[kind] = per
    print(f"\n== {kind} ({len(ok)} notes, {sum(ok)} right, {totals[kind]} in the reference)")
    for name, c in per.items():
        print(f"  {name:28s} {c}")
Path(sys.argv[4]).write_text(json.dumps(result, indent=1))
