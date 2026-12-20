"""Notes (and tabs) of a song's stems: the transcription methods and their worker process.

Methods (docs/transcription.md has the measurements):
  guitab          Guitab, a guitar network that hears strings and frets; guitar stems only.
                  Best on guitar in our tests; fast on a CPU (~10 s per song).
  basic-pitch     Basic Pitch, small and instrument-agnostic: any pitched stem; strings and
                  frets for guitar and bass come from the fingering search (tablature.py).
  muscriptor      MuScriptor (2026), a large multi-instrument model, on the stem with only
                  the stem's instruments allowed. Optional: `pip install muscriptor`, and its
                  gated weights need a Hugging Face login that accepted their licence.
  muscriptor-mix  MuScriptor on the whole song, keeping the notes of the stem's instrument.

A transcription runs in its own process (transcription_worker.py), like the stem
separation: the models hold memory while they run and the job can be stopped.
"""

import collections
import importlib.util
import logging
import os
import subprocess
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

from pydantic import ValidationError

from music_trainer.models import (
    Transcription,
    TranscriptionInstrument,
    TranscriptionMethod,
    TuningInfo,
)
from music_trainer.services.tablature import TUNINGS

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[float], None]
_ERROR_LINES_KEPT = 20
PROGRESS_PREFIX = "PROGRESS "
RESULT_PREFIX = "RESULT "

Part = Literal["guitar", "bass", "keys", "voice", "other"]
"""What a stem holds, more finely than TranscriptionInstrument: decides model settings."""

GUITAB = "guitab"
BASIC_PITCH = "basic-pitch"
MUSCRIPTOR = "muscriptor"
MUSCRIPTOR_MIX = "muscriptor-mix"

DEFAULT_METHODS: dict[TranscriptionInstrument, str] = {
    "guitar": GUITAB,
    "bass": BASIC_PITCH,
    "other": BASIC_PITCH,
}

NOT_TRANSCRIBED_STEMS = frozenset({"drums"})


class TranscriptionError(Exception):
    """A transcription could not run or did not finish."""


@dataclass(frozen=True)
class MethodSpec:
    id: str
    name: str
    description: str
    instruments: tuple[TranscriptionInstrument, ...]
    licence: str
    from_mix: bool = False
    needs_package: str | None = None


METHODS: dict[str, MethodSpec] = {
    spec.id: spec
    for spec in (
        MethodSpec(
            GUITAB,
            "Guitab",
            "A guitar network that hears which string and fret plays each note. "
            "Trained on solo guitar in standard tuning; for lower tunings the audio is "
            "raised for it.",
            ("guitar",),
            "CC BY-NC-SA 4.0 (non-commercial)",
        ),
        MethodSpec(
            BASIC_PITCH,
            "Basic Pitch",
            "Spotify's small model for any pitched instrument; "
            "strings and frets come from a fingering search.",
            ("guitar", "bass", "other"),
            "Apache-2.0",
        ),
        MethodSpec(
            MUSCRIPTOR,
            "MuScriptor",
            "A large multi-instrument model (2026), here on the stem, "
            "allowed only the stem's instruments. Slow without a GPU.",
            ("guitar", "bass", "other"),
            "CC BY-NC 4.0 (non-commercial), gated on Hugging Face",
            needs_package="muscriptor",
        ),
        MethodSpec(
            MUSCRIPTOR_MIX,
            "MuScriptor (whole song)",
            "MuScriptor on the whole song rather than the stem; "
            "keeps the notes it names as the stem's instrument.",
            ("guitar", "bass", "other"),
            "CC BY-NC 4.0 (non-commercial), gated on Hugging Face",
            from_mix=True,
            needs_package="muscriptor",
        ),
    )
}


def part_of(stem: str) -> Part:
    """What the stem named `stem` holds ('guitar', 'guitar_center', 'bass', 'piano', ...)."""
    if stem.startswith("guitar"):
        return "guitar"
    if stem.startswith("bass"):
        return "bass"
    if stem in ("piano", "keys"):
        return "keys"
    if stem == "vocals":
        return "voice"
    return "other"


def instrument_of(stem: str) -> TranscriptionInstrument:
    part = part_of(stem)
    return part if part in ("guitar", "bass") else "other"


def available_tunings() -> list[TuningInfo]:
    return [
        TuningInfo(id=key, name=t.name, guitar=list(t.guitar), bass=list(t.bass))
        for key, t in TUNINGS.items()
    ]


def tuning_key(source: str, tuning: str) -> str:
    """The tuning a transcription of `source` is stored under: only guitar and bass have one."""
    return tuning if instrument_of(source) in ("guitar", "bass") else "standard"


def _hugging_face_token() -> bool:
    """A Hugging Face login on this machine (HF_TOKEN, or `hf auth login`)."""
    try:
        from huggingface_hub import get_token
    except ImportError:
        return False
    return get_token() is not None


def available_methods() -> list[TranscriptionMethod]:
    """Every method, with whether it can run here."""
    out = []
    for spec in METHODS.values():
        reason = None
        if spec.needs_package and importlib.util.find_spec(spec.needs_package) is None:
            reason = (
                f"Install it into the backend's environment (pip install {spec.needs_package}), "
                "accept the model licence at huggingface.co/MuScriptor/muscriptor-medium "
                "and log in (hf auth login, or set HF_TOKEN); then restart the server."
            )
        elif spec.needs_package == "muscriptor" and not _hugging_face_token():
            reason = (
                "Its weights are gated: accept the licence at "
                "huggingface.co/MuScriptor/muscriptor-medium with a free Hugging Face account, "
                "then log in on this computer (hf auth login, or set HF_TOKEN for the server)."
            )
        out.append(
            TranscriptionMethod(
                id=spec.id,
                name=spec.name,
                description=spec.description,
                instruments=list(spec.instruments),
                from_mix=spec.from_mix,
                available=reason is None,
                unavailable_reason=reason,
                licence=spec.licence,
            )
        )
    return out


@dataclass(frozen=True)
class TranscriptionRequest:
    audio_path: Path
    """The stem, or the whole song's media for a from_mix method."""
    method: str
    source: str
    """The stem whose notes are wanted."""
    tuning: str = "standard"
    """How the guitar or bass is tuned (tablature.TUNINGS); other stems ignore it."""


class Transcriber(Protocol):
    """Transcribes audio files. Tests replace it with a fake."""

    def transcribe(
        self, request: TranscriptionRequest, on_progress: ProgressCallback
    ) -> Transcription: ...

    def stop(self) -> None:
        """End a transcription that is running; its `transcribe` raises TranscriptionError."""
        ...


class WorkerTranscriber:
    """Transcriber running transcription_worker.py in a child process.

    Model weights are downloaded into `models_dir` on first use (Guitab 25 MB,
    Basic Pitch 0.2 MB; MuScriptor into its Hugging Face cache there).
    """

    def __init__(
        self,
        models_dir: Path,
        device: str = "cpu",
        ffmpeg: str = "ffmpeg",
        muscriptor_model: str = "medium",
    ) -> None:
        self._models_dir = models_dir
        self._device = device
        self._ffmpeg = ffmpeg
        self._muscriptor_model = muscriptor_model
        self._processes: set[subprocess.Popen[str]] = set()
        self._stopped: set[subprocess.Popen[str]] = set()
        self._lock = threading.Lock()

    def transcribe(
        self, request: TranscriptionRequest, on_progress: ProgressCallback
    ) -> Transcription:
        if request.method not in METHODS:
            raise TranscriptionError(f"Unknown transcription method {request.method}")
        command = [
            *(sys.executable, "-m", "music_trainer.services.transcription_worker"),
            str(request.audio_path),
            *("--method", request.method, "--source", request.source),
            *("--tuning", request.tuning),
            *("--models-dir", str(self._models_dir), "--device", self._device),
            *("--ffmpeg", self._ffmpeg, "--muscriptor-model", self._muscriptor_model),
        ]
        env = {
            **os.environ,
            # keep downloaded weights with the app's other models, not in the user's cache
            "HF_HUB_CACHE": str(self._models_dir / "huggingface"),
            "TORCH_HOME": str(self._models_dir / "torch"),
            "PYTHONIOENCODING": "utf-8",
        }
        try:
            process = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,  # one pipe: two could fill up and block
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
            )
        except OSError as error:
            raise TranscriptionError(f"Could not start the transcription: {error}") from error
        with self._lock:
            self._processes.add(process)
        result: Transcription | None = None
        other_lines: collections.deque[str] = collections.deque(maxlen=_ERROR_LINES_KEPT)
        try:
            assert process.stdout is not None
            for line in process.stdout:
                line = line.rstrip()
                if line.startswith(PROGRESS_PREFIX):
                    on_progress(float(line.removeprefix(PROGRESS_PREFIX)))
                elif line.startswith(RESULT_PREFIX):
                    result = Transcription.model_validate_json(line.removeprefix(RESULT_PREFIX))
                elif line:
                    other_lines.append(line)
            exit_code = process.wait()
        except (ValueError, ValidationError) as error:
            process.kill()
            raise TranscriptionError(
                f"Unexpected output from the transcription: {error}"
            ) from error
        finally:
            with self._lock:
                self._processes.discard(process)
                stopped = process in self._stopped
                self._stopped.discard(process)
        if stopped:
            raise TranscriptionError("Transcription was stopped")
        if exit_code != 0 or result is None:
            for line in other_lines:
                logger.warning("transcription: %s", line)
            detail = other_lines[-1] if other_lines else f"exit code {exit_code}"
            raise TranscriptionError(f"Transcription failed: {detail}")
        return result

    def stop(self) -> None:
        with self._lock:
            for process in self._processes:
                self._stopped.add(process)
                process.kill()
