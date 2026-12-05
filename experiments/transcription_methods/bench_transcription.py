"""Guitar transcription in the app: Guitab vs Basic Pitch (+ fingering search), with the app's own code.

    python bench_transcription.py <backend/src> <OLD data dir> <weights dir> <cache dir> [run|report]

Sets:
  score   28 synthetic band songs (clean and distorted guitars, exact notes). Inputs: the htdemucs_6s
          guitar stem (what the app separates on a CPU), the true guitar stem, the whole mix.
  gset    GuitarSet guitarist 05, 60 excerpts (acoustic, microphone; notes with strings).
  idmt    IDMT-SMT-Guitar datasets 2+3: electric guitars (DI), licks and pieces with strings.
Metrics: note F (pitch, onset within 50 ms, offsets ignored); tab F (the string right too);
right string among the matched notes.
"""

import json
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, sys.argv[1])
import librosa
import mir_eval
import numpy as np

from music_trainer.services import tablature as tab
from music_trainer.services.basic_pitch import BasicPitchModel, BasicPitchSettings
from music_trainer.services.guitab import SAMPLE_RATE, GuitabModel

OLD = Path(sys.argv[2])
WEIGHTS = Path(sys.argv[3])
CACHE = Path(sys.argv[4])
SR = SAMPLE_RATE  # both models run at 22050 Hz


def score_items(kind: str):
    for song_dir in sorted((OLD / "score_stems").iterdir()):
        notes = json.loads((song_dir / "notes.json").read_text())
        if not notes.get("guitar"):
            continue
        ref = [(a, b, int(p), None) for a, b, p, _ in notes["guitar"]]
        wav = {
            "demucs": OLD / "transcription/stems/htdemucs_6s" / song_dir.name / "guitar.wav",
            "true": song_dir / "stems" / "guitar.wav",
            "mix": song_dir / "mix.wav",
        }[kind]
        yield song_dir.name, wav, ref


def gset_items():
    root = OLD / "guitarset"
    for jams in sorted((root / "annotation").glob("05_*.jams")):
        data = json.loads(jams.read_text())
        ref = []
        for a in data["annotations"]:
            if a["namespace"] == "note_midi":
                idx = int(a["annotation_metadata"]["data_source"])  # 0 = low E
                ref += [(n["time"], n["time"] + n["duration"], round(n["value"]), 6 - idx) for n in a["data"]]
        yield jams.stem, root / "audio_mono-mic" / f"{jams.stem}_mic.wav", sorted(ref)


def idmt_items():
    root = OLD / "idmt" / "IDMT-SMT-GUITAR_V2"
    for ds in ("dataset2", "dataset3"):
        for xml in sorted((root / ds / "annotation").glob("*.xml")):
            if any(k in xml.stem for k in ("NH_", "muted", "V_vibrato", "_DN", "dead")):
                continue
            wav = root / ds / "audio" / f"{xml.stem}.wav"
            if not wav.exists():
                continue
            ref = []
            for e in ET.parse(xml).getroot().iter("event"):
                idx = int(e.findtext("stringNumber")) - 1  # 0 = low E
                ref.append((float(e.findtext("onsetSec")), float(e.findtext("offsetSec")), int(e.findtext("pitch")), 6 - idx))
            group = "scales" if "fret" in xml.stem else ("licks" if "Lick" in xml.stem else ds)
            yield f"{group}/{xml.stem}", wav, sorted(ref)


SETS = {
    "score/demucs": lambda: score_items("demucs"),
    "score/true": lambda: score_items("true"),
    "score/mix": lambda: score_items("mix"),
    "gset": gset_items,
    "idmt": idmt_items,
}

_models: dict = {}


def guitab(name: str):
    if name not in _models:
        _models[name] = GuitabModel(WEIGHTS / f"guitab_{name}.safetensors")
    return _models[name]


def basic_pitch():
    if "bp" not in _models:
        _models["bp"] = BasicPitchModel(WEIGHTS / "nmp.onnx")
    return _models["bp"]


def run_method(method: str, y: np.ndarray) -> list[tuple[float, float, int, int | None]]:
    """(onset, offset, pitch, string 1 = high E or None)."""
    if method in ("guitab", "guitab_e19"):
        notes = guitab("e19" if method.endswith("e19") else "e25").transcribe(y)
        return [(n.onset, n.offset, n.pitch, n.string) for n in notes]
    if method == "basic_pitch":
        notes = basic_pitch().transcribe(y, BasicPitchSettings(minimum_hz=70, maximum_hz=1400, melodia_trick=False))
        return [(n.onset, n.offset, n.pitch, None) for n in notes]
    raise ValueError(method)


def searched(notes):
    plain = [tab.PlainNote(a, b, p) for a, b, p, _ in notes]
    return [(n.onset, n.offset, n.pitch, n.string) for n in tab.assign_frets(plain, tab.GUITAR_TUNING)]


def metrics(ref, est) -> dict:
    hz = mir_eval.util.midi_to_hz
    if not est:
        return {"ref": len(ref), "est": 0, "hits": 0, "string_ok": 0}
    r = np.array([x[:3] for x in ref], dtype=float)
    e = np.array([x[:3] for x in est], dtype=float)
    e[:, 1] = np.maximum(e[:, 1], e[:, 0] + 0.01)
    r[:, 1] = np.maximum(r[:, 1], r[:, 0] + 0.01)
    pairs = mir_eval.transcription.match_notes(r[:, :2], hz(r[:, 2]), e[:, :2], hz(e[:, 2]), onset_tolerance=0.05, offset_ratio=None)
    string_ok = sum(1 for i, j in pairs if ref[i][3] is not None and ref[i][3] == est[j][3])
    return {"ref": len(ref), "est": len(est), "hits": len(pairs), "string_ok": string_ok}


def run(sets, methods) -> None:
    for set_name in sets:
        for item, wav, ref in SETS[set_name]():
            y = None
            for method in methods:
                out = CACHE / set_name / method / f"{item.replace('/', '__')}.json"
                if out.exists():
                    continue
                if y is None:
                    y, _ = librosa.load(wav, sr=SR, mono=True)
                start = time.process_time()
                wall = time.perf_counter()
                est = run_method(method, y)
                cpu, wall = time.process_time() - start, time.perf_counter() - wall
                out.parent.mkdir(parents=True, exist_ok=True)
                result = {"seconds": len(y) / SR, "wall": wall, "cpu": cpu, "notes": est,
                          "m": metrics(ref, est)}
                if set_name in ("gset", "idmt"):
                    result["m_search"] = metrics(ref, searched(est))
                out.write_text(json.dumps(result))
                print(set_name, method, item, result["m"], f"{wall:.1f}s wall / {len(y) / SR:.0f}s audio", flush=True)


def prf(hits, ref, est):
    p = hits / est if est else 0.0
    r = hits / ref if ref else 0.0
    return p, r, (2 * p * r / (p + r) if hits else 0.0)


def report() -> None:
    rows = {}
    for set_dir in sorted(p for p in CACHE.rglob("*") if p.is_dir() and any(p.glob("*.json"))):
        set_name, method = str(set_dir.parent.relative_to(CACHE)).replace("\\", "/"), set_dir.name
        files = [json.loads(f.read_text()) for f in sorted(set_dir.glob("*.json"))]
        for key in ("m", "m_search"):
            if key not in files[0]:
                continue
            # mean of per-item F (as the earlier experiments) and pooled tab F / string share
            note_f = np.mean([prf(f[key]["hits"], f[key]["ref"], f[key]["est"])[2] for f in files])
            tab_f = np.mean([prf(f[key]["string_ok"], f[key]["ref"], f[key]["est"])[2] for f in files])
            hits = sum(f[key]["hits"] for f in files)
            string = sum(f[key]["string_ok"] for f in files) / hits if hits else 0
            p = np.mean([prf(f[key]["hits"], f[key]["ref"], f[key]["est"])[0] for f in files])
            r = np.mean([prf(f[key]["hits"], f[key]["ref"], f[key]["est"])[1] for f in files])
            speed = sum(f["wall"] for f in files) / sum(f["seconds"] for f in files)
            label = method + (" + search" if key == "m_search" else "")
            rows[(set_name, label)] = {
                "items": len(files), "note_P": round(p, 3), "note_R": round(r, 3), "note_F": round(note_f, 3),
                "tab_F": round(tab_f, 3), "right_string": round(string, 3), "s_per_audio_s": round(speed, 3),
            }
    # IDMT broken down by group
    for method_dir in sorted((CACHE / "idmt").glob("*")) if (CACHE / "idmt").exists() else []:
        groups: dict[str, list] = {}
        for f in method_dir.glob("*.json"):
            groups.setdefault(f.stem.split("__")[0], []).append(json.loads(f.read_text()))
        for group, files in sorted(groups.items()):
            for key in ("m", "m_search"):
                note_f = np.mean([prf(f[key]["hits"], f[key]["ref"], f[key]["est"])[2] for f in files])
                tab_f = np.mean([prf(f[key]["string_ok"], f[key]["ref"], f[key]["est"])[2] for f in files])
                hits = sum(f[key]["hits"] for f in files)
                string = sum(f[key]["string_ok"] for f in files) / hits if hits else 0
                label = method_dir.name + (" + search" if key == "m_search" else "")
                rows[(f"idmt/{group}", label)] = {"items": len(files), "note_F": round(note_f, 3),
                                                  "tab_F": round(tab_f, 3), "right_string": round(string, 3)}
    for (set_name, label), row in sorted(rows.items()):
        print(f"{set_name:22s} {label:24s} {row}")
    (CACHE / "summary.json").write_text(json.dumps({f"{s} | {m}": r for (s, m), r in sorted(rows.items())}, indent=1))


if __name__ == "__main__":
    stage = sys.argv[5] if len(sys.argv) > 5 else "run"
    if stage == "report":
        report()
    else:
        sets = sys.argv[6].split(",") if len(sys.argv) > 6 else list(SETS)
        methods = sys.argv[7].split(",") if len(sys.argv) > 7 else ["guitab", "basic_pitch"]
        run(sets, methods)
