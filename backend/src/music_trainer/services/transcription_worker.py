"""Transcribes one audio file into notes; runs as its own process.

    python -m music_trainer.services.transcription_worker <audio file> --method guitab
        --source guitar [--models-dir ...] [--device cpu] [--ffmpeg ffmpeg]

Reports on stdout, one line each: `PROGRESS <0-1>` while it runs and
`RESULT <Transcription JSON>` at the end. Errors go to stderr with a non-zero
exit code.

1. The audio is decoded to mono.
2. Its tuning is measured; a recording more than 5 cents off A440 is resampled
   to A440 first, and the notes' times are scaled back afterwards. Without that,
   a recording a quarter tone off loses up to 3/4 of its notes (experiments on
   the branch experiment/transcription-and-sections, docs/transcription-and-sections.md).
3. The method finds the notes (see transcription.py). Guitab knows standard tuning
   only: for a guitar tuned lower (--tuning), the audio is raised in the same step
   so the lowest string sounds as low E, and the pitches are moved back after.
4. Strings and frets in the chosen tuning: Guitab's carry over when the tuning is
   standard moved down as a whole (half / full step down, ...); in drop tunings each
   note keeps Guitab's string where it is playable there, and the fingering search
   places the rest. Basic Pitch's and MuScriptor's notes get theirs from the search.
"""

import argparse
import hashlib
import sys
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np

from music_trainer.models import TranscribedNote, Transcription
from music_trainer.services import basic_pitch, guitab, tablature
from music_trainer.services.audio import AudioDecodeError, decode_audio
from music_trainer.services.transcription import (
    BASIC_PITCH,
    GUITAB,
    METHODS,
    MUSCRIPTOR,
    MUSCRIPTOR_MIX,
    PROGRESS_PREFIX,
    RESULT_PREFIX,
    Part,
    TranscriptionError,
    instrument_of,
    part_of,
    tuning_key,
)

TUNING_TOLERANCE_CENTS = 5.0
MUSCRIPTOR_SAMPLE_RATE = 16000

# Basic Pitch per part: (lowest Hz, highest Hz, melodia trick); as in the experiments
_BASIC_PITCH = {
    "guitar": basic_pitch.BasicPitchSettings(minimum_hz=70, maximum_hz=1400, melodia_trick=False),
    "bass": basic_pitch.BasicPitchSettings(minimum_hz=30, maximum_hz=400, melodia_trick=True),
    "keys": basic_pitch.BasicPitchSettings(minimum_hz=27, maximum_hz=4200, melodia_trick=False),
    "voice": basic_pitch.BasicPitchSettings(minimum_hz=80, maximum_hz=1400, melodia_trick=True),
    "other": basic_pitch.BasicPitchSettings(minimum_hz=27, maximum_hz=4200, melodia_trick=False),
}

# MuScriptor's instrument groups per part
_MUSCRIPTOR_GROUPS: dict[str, list[str]] = {
    "guitar": ["acoustic_guitar", "clean_electric_guitar", "distorted_electric_guitar"],
    "bass": ["acoustic_bass", "electric_bass", "contrabass"],
    "keys": ["acoustic_piano", "electric_piano", "organ", "chromatic_percussion"],
    "voice": ["voice"],
}
_MUSCRIPTOR_OTHER = [
    "violin", "viola", "cello", "orchestral_harp", "timpani", "string_ensemble",
    "synth_strings", "orchestra_hit", "trumpet", "trombone", "tuba", "french_horn",
    "brass_section", "soprano_and_alto_sax", "tenor_sax", "baritone_sax", "oboe",
    "english_horn", "bassoon", "clarinet", "flutes", "synth_lead", "synth_pad",
]  # fmt: skip

Progress = Callable[[float], None]


@dataclass(frozen=True)
class RawNote:
    onset: float
    offset: float
    pitch: int
    string: int | None = None
    """1 = the highest string; None until a tab gives it one."""
    fret: int | None = None
    confidence: float = 1.0
    string_confidence: float | None = None


def download_model(url: str, sha256: str, target: Path) -> Path:
    """The model file at `target`, downloaded first if it is not there yet."""
    if target.is_file():
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".part")
    digest = hashlib.sha256()
    request = urllib.request.Request(url, headers={"User-Agent": "music-trainer"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response, partial.open("wb") as file:
            while chunk := response.read(1 << 20):
                digest.update(chunk)
                file.write(chunk)
    except OSError as error:
        partial.unlink(missing_ok=True)
        raise TranscriptionError(
            f"Could not download the model ({error}). Download {url} by hand and save it as "
            f"{target}."
        ) from error
    if digest.hexdigest() != sha256:
        partial.unlink(missing_ok=True)
        raise TranscriptionError(f"The downloaded model {url} is corrupt (checksum)")
    partial.replace(target)
    return target


def estimate_cents(samples: np.ndarray, sample_rate: int, lowest_hz: float = 150.0) -> float:
    """How far the recording is from A440, in cents (-50..50); 0 if it holds no clear pitch.

    lowest_hz: the lowest frequency looked at (librosa's default 150 Hz skips a bass).
    """
    import warnings

    import librosa

    if len(samples) < sample_rate // 4:
        return 0.0
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # "empty frequency set": nothing to go by, 0 below
        tuning = librosa.estimate_tuning(y=samples, sr=sample_rate, fmin=lowest_hz)
    return 0.0 if not np.isfinite(tuning) else float(tuning) * 100


def run_guitab(
    samples: np.ndarray, models_dir: Path, device: str, progress: Progress
) -> list[RawNote]:
    file, sha256 = guitab.CHECKPOINTS["e25"]
    weights = download_model(
        guitab.WEIGHTS_URL.format(file=file), sha256, models_dir / "guitab" / file
    )
    model = guitab.GuitabModel(weights, device)
    notes = model.transcribe(samples, on_progress=progress)
    return [
        RawNote(n.onset, n.offset, n.pitch, n.string, n.fret, n.confidence, n.string_confidence)
        for n in notes
    ]


def run_basic_pitch(
    samples: np.ndarray, part: Part, models_dir: Path, progress: Progress
) -> list[RawNote]:
    path = download_model(
        basic_pitch.MODEL_URL, basic_pitch.MODEL_SHA256, models_dir / "basic_pitch" / "nmp.onnx"
    )
    model = basic_pitch.BasicPitchModel(path)
    notes = model.transcribe(samples, _BASIC_PITCH[part], on_progress=progress)
    return [RawNote(n.onset, n.offset, n.pitch, confidence=n.confidence) for n in notes]


def run_muscriptor(
    samples: np.ndarray, part: Part, from_mix: bool, size: str, device: str, progress: Progress
) -> list[RawNote]:
    try:
        import torch
        from muscriptor import TranscriptionModel
        from muscriptor.events import NoteEndEvent, ProgressEvent
    except ImportError as error:
        raise TranscriptionError(
            "MuScriptor is not installed: pip install muscriptor (in the backend's environment)"
        ) from error
    try:
        from muscriptor.utils.download import ModelDownloadError
    except ImportError:  # another version: no special message
        ModelDownloadError = RuntimeError  # noqa: N806
    groups = _MUSCRIPTOR_GROUPS.get(part, _MUSCRIPTOR_OTHER)
    try:
        model = TranscriptionModel.load_model(size, device=device)
    except ModelDownloadError as error:
        raise TranscriptionError(str(error).splitlines()[0]) from error
    audio = (torch.from_numpy(np.ascontiguousarray(samples)), MUSCRIPTOR_SAMPLE_RATE)
    notes: list[RawNote] = []
    # on the stem, only the stem's instruments may appear; on the whole song, any (kept if theirs)
    for event in model.transcribe(audio, instruments=None if from_mix else groups):
        if isinstance(event, ProgressEvent) and event.total:
            progress(event.completed / event.total)
        elif isinstance(event, NoteEndEvent):
            start = event.start_event
            if from_mix and start.instrument not in groups:
                continue
            notes.append(RawNote(start.start_time, event.end_time, start.pitch))
    return notes


def in_tuning(
    raw: list[RawNote], tuning: Sequence[int], heard_in: Sequence[int] | None = None
) -> list[RawNote]:
    """The notes with strings and frets in `tuning` (open strings, lowest first).

    heard_in: the tuning the strings in `raw` refer to (Guitab: standard tuning moved by the
    shift of the audio), whose open strings are as many semitones from `tuning`'s as the
    notes' pitches. Moved as a whole, the strings and frets stay; otherwise a note keeps its
    string where it is playable in `tuning`, and the fingering search places the rest.
    """
    if heard_in is not None and all(r.string is not None for r in raw):
        offsets = {a - b for a, b in zip(heard_in, tuning, strict=True)}
        if offsets == {0}:
            return raw
    plain = []
    for r in raw:
        preferred = None
        if r.string is not None and r.string <= len(tuning):
            fret = r.pitch - tuning[len(tuning) - r.string]
            preferred = r.string if 0 <= fret <= tablature.MAX_FRET else None
        plain.append(
            tablature.PlainNote(
                r.onset, r.offset, r.pitch, r.confidence, preferred, r.string_confidence
            )
        )
    fingered = tablature.assign_frets(plain, tuning)
    return [
        RawNote(n.onset, n.offset, n.pitch, n.string, n.fret, n.confidence, n.string_confidence)
        for n in fingered
    ]


def transcribe(
    audio_path: Path,
    method: str,
    source: str,
    models_dir: Path,
    device: str = "cpu",
    ffmpeg: str = "ffmpeg",
    muscriptor_model: str = "medium",
    on_progress: Progress = lambda _: None,
    tuning_name: str = "standard",
) -> Transcription:
    spec = METHODS.get(method)
    if spec is None:
        raise TranscriptionError(f"Unknown transcription method {method}")
    part = part_of(source)
    instrument = instrument_of(source)
    if instrument not in spec.instruments:
        raise TranscriptionError(f"{spec.name} does not transcribe {source}")
    tuning_name = tuning_key(source, tuning_name)
    if tuning_name not in tablature.TUNINGS:
        raise TranscriptionError(f"Unknown tuning {tuning_name}")
    tuning: tuple[int, ...] = ()
    if instrument == "guitar":
        tuning = tablature.TUNINGS[tuning_name].guitar
    elif instrument == "bass":
        tuning = tablature.TUNINGS[tuning_name].bass
    # Guitab hears standard tuning: raise the audio until the lowest string sounds as low E
    shift = tablature.GUITAR_TUNING[0] - tuning[0] if method == GUITAB else 0

    muscriptor = method in (MUSCRIPTOR, MUSCRIPTOR_MIX)
    sample_rate = MUSCRIPTOR_SAMPLE_RATE if muscriptor else guitab.SAMPLE_RATE
    samples = decode_audio(audio_path, sample_rate, ffmpeg)
    cents = estimate_cents(samples, sample_rate, 40.0 if part == "bass" else 150.0)
    correction = cents if abs(cents) >= TUNING_TOLERANCE_CENTS else 0.0
    # played at sample_rate * ratio, the recording sounds `ratio` higher (or lower);
    # a note at t in the resampled audio is at t * ratio in the recording
    ratio = 2 ** ((100 * shift - correction) / 1200)
    if ratio != 1.0:
        import librosa

        samples = librosa.resample(samples, orig_sr=sample_rate * ratio, target_sr=sample_rate)
    on_progress(0.05)

    def progress(share: float) -> None:
        on_progress(0.05 + 0.9 * share)

    if method == GUITAB:
        raw = run_guitab(samples, models_dir, device, progress)
        raw = [replace(r, pitch=r.pitch - shift) for r in raw]
        label = "guitab:e25"
        heard_in: tuple[int, ...] | None = tuple(p - shift for p in tablature.GUITAR_TUNING)
    elif method == BASIC_PITCH:
        raw = run_basic_pitch(samples, part, models_dir, progress)
        label = BASIC_PITCH
        heard_in = None
    else:
        raw = run_muscriptor(samples, part, spec.from_mix, muscriptor_model, device, progress)
        label = f"muscriptor:{muscriptor_model}"
        heard_in = None
    if tuning:
        raw = in_tuning(raw, tuning, heard_in)

    notes = []
    for r in raw:
        start = max(0.0, r.onset * ratio)
        end = max(r.offset * ratio, start + 0.02)
        notes.append(
            TranscribedNote(
                start=round(start, 4),
                end=round(end, 4),
                pitch=int(r.pitch),
                string=r.string if tuning else None,
                fret=r.fret if tuning else None,
                confidence=_unit(r.confidence),
                string_confidence=None
                if r.string_confidence is None or not tuning
                else _unit(r.string_confidence),
            )
        )
    notes.sort(key=lambda n: (n.start, n.pitch))
    on_progress(1.0)
    return Transcription(
        method=label,
        source=source,
        from_mix=spec.from_mix,
        instrument=instrument,
        tuning_name=tuning_name,
        tuning=list(tuning),
        tuning_cents=round(cents, 1),
        notes=notes,
    )


def _unit(value: float) -> float:
    return round(min(max(float(value), 0.0), 1.0), 3)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("audio", type=Path)
    parser.add_argument("--method", required=True, choices=sorted(METHODS))
    parser.add_argument("--source", required=True, help="The stem whose notes are wanted")
    parser.add_argument("--models-dir", type=Path, default=Path("models"))
    parser.add_argument("--device", default="cpu")
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--muscriptor-model", default="medium")
    parser.add_argument("--tuning", default="standard", choices=sorted(tablature.TUNINGS))
    args = parser.parse_args(argv)

    last = -1.0

    def on_progress(progress: float) -> None:
        nonlocal last
        if progress - last >= 0.01 or progress >= 1.0:  # at most ~100 lines
            last = progress
            print(f"{PROGRESS_PREFIX}{min(progress, 1.0):.3f}", flush=True)

    try:
        result = transcribe(
            args.audio,
            args.method,
            args.source,
            args.models_dir,
            args.device,
            args.ffmpeg,
            args.muscriptor_model,
            on_progress,
            args.tuning,
        )
    except (AudioDecodeError, TranscriptionError) as error:
        print(error, file=sys.stderr)
        return 1
    print(f"{RESULT_PREFIX}{result.model_dump_json()}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
