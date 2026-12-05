"""Basic Pitch: notes of any pitched instrument (Spotify, ICASSP 2022).

Runs the published ONNX model (nmp.onnx, 230 kB, Apache-2.0) with onnxruntime;
the note decoding is a port of basic_pitch/note_creation.py (Apache-2.0,
copyright Spotify AB): https://github.com/spotify/basic-pitch. The package
itself is not used: on Windows it would install TensorFlow, which pins old
numpy versions.

Instrument-agnostic and tiny (17 k parameters): one network for guitar, bass,
piano, voice, ... Weaker than the guitar-specific Guitab on guitar
(docs/transcription.md), but the only choice here for the other stems
unless MuScriptor is installed. No strings or frets: the fingering search
(tablature.py) adds them.
"""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import numpy as np

SAMPLE_RATE = 22050
FFT_HOP = 256
_FRAMES_PER_SECOND = SAMPLE_RATE // FFT_HOP  # 86 (rounded down, as Basic Pitch does)
_WINDOW_SAMPLES = SAMPLE_RATE * 2 - FFT_HOP  # 43844
_WINDOW_FRAMES = _FRAMES_PER_SECOND * 2
_OVERLAP_FRAMES = 30
_OVERLAP_SAMPLES = _OVERLAP_FRAMES * FFT_HOP
_HOP_SAMPLES = _WINDOW_SAMPLES - _OVERLAP_SAMPLES
_MIDI_OFFSET = 21  # the lowest of the 88 outputs is A0
_MAX_FREQ_INDEX = 87
_ENERGY_TOLERANCE = 11

MODEL_COMMIT = "dfb20ef559dff1792e11e022f3f0c7008c1dee6d"
MODEL_URL = (
    f"https://raw.githubusercontent.com/spotify/basic-pitch/{MODEL_COMMIT}"
    "/basic_pitch/saved_models/icassp_2022/nmp.onnx"
)
MODEL_SHA256 = "2c3c1d144bfa61ad236e92e169c13535c880469a12a047d4e73451f2c059a0ec"


@dataclass(frozen=True)
class PitchNote:
    onset: float
    offset: float
    pitch: int
    confidence: float


@dataclass(frozen=True)
class BasicPitchSettings:
    """Note decoding; the defaults are Basic Pitch's own."""

    onset_threshold: float = 0.5
    frame_threshold: float = 0.3
    minimum_note_seconds: float = 0.1277
    minimum_hz: float | None = None
    maximum_hz: float | None = None
    melodia_trick: bool = True
    """Also make notes from strong pitch energy without an onset (helps melodies)."""


class BasicPitchModel:
    def __init__(self, model_path: Path) -> None:
        import onnxruntime

        options = onnxruntime.SessionOptions()
        options.log_severity_level = 3
        self._session = onnxruntime.InferenceSession(
            str(model_path), options, providers=["CPUExecutionProvider"]
        )

    def activations(
        self, samples: np.ndarray, on_progress: Callable[[float], None] | None = None
    ) -> dict[str, np.ndarray]:
        """'note', 'onset' (frames, 88) and 'contour' (frames, 264) for mono `samples`."""
        length = len(samples)
        padded = np.concatenate(
            [np.zeros(_OVERLAP_SAMPLES // 2, dtype=np.float32), samples.astype(np.float32)]
        )
        outputs: dict[str, list[np.ndarray]] = {"note": [], "onset": [], "contour": []}
        for start in range(0, len(padded), _HOP_SAMPLES):
            window = padded[start : start + _WINDOW_SAMPLES]
            if len(window) < _WINDOW_SAMPLES:
                window = np.pad(window, (0, _WINDOW_SAMPLES - len(window)))
            note, onset, contour = self._session.run(
                [
                    "StatefulPartitionedCall:1",
                    "StatefulPartitionedCall:2",
                    "StatefulPartitionedCall:0",
                ],
                {"serving_default_input_2:0": window[None, :, None]},
            )
            outputs["note"].append(note)
            outputs["onset"].append(onset)
            outputs["contour"].append(contour)
            if on_progress:
                on_progress(min(1.0, (start + _HOP_SAMPLES) / len(padded)))
        frames = int(np.floor(length * (_FRAMES_PER_SECOND / SAMPLE_RATE)))
        half = _OVERLAP_FRAMES // 2
        result = {}
        for key, parts in outputs.items():
            stacked = np.concatenate(parts)[:, half:-half, :]
            result[key] = stacked.reshape(-1, stacked.shape[-1])[:frames]
        return result

    def transcribe(
        self,
        samples: np.ndarray,
        settings: BasicPitchSettings = BasicPitchSettings(),
        on_progress: Callable[[float], None] | None = None,
    ) -> list[PitchNote]:
        """Notes of mono `samples` at SAMPLE_RATE."""
        output = self.activations(samples, on_progress)
        events = notes_from_activations(output["note"], output["onset"], settings)
        times = _frame_times(len(output["note"]))
        last = len(times) - 1
        notes = [
            PitchNote(
                onset=round(float(times[start]), 4),
                offset=round(float(times[min(end, last)]), 4),
                pitch=pitch,
                confidence=round(float(amplitude), 3),
            )
            for start, end, pitch, amplitude in events
        ]
        return sorted(notes, key=lambda n: (n.onset, n.pitch))


def _frame_times(frames: int) -> np.ndarray:
    """Seconds of each output frame, with Basic Pitch's correction for its windows."""
    times = np.arange(frames) * FFT_HOP / SAMPLE_RATE
    window_numbers = np.floor(np.arange(frames) / _WINDOW_FRAMES)
    window_offset = (FFT_HOP / SAMPLE_RATE) * (
        _WINDOW_FRAMES - (_WINDOW_SAMPLES / FFT_HOP)
    ) + 0.0018  # Basic Pitch's own constant
    return times - window_offset * window_numbers


def _hz_to_index(hz: float) -> int:
    return round(12 * np.log2(hz / 440.0) + 69 - _MIDI_OFFSET)


def notes_from_activations(
    frames: np.ndarray, onsets: np.ndarray, settings: BasicPitchSettings
) -> list[tuple[int, int, int, float]]:
    """(start frame, end frame, MIDI pitch, amplitude) per note (output_to_notes_polyphonic)."""
    frames = frames.copy()
    onsets = onsets.copy()
    n_frames = len(frames)
    min_len = round(settings.minimum_note_seconds * _FRAMES_PER_SECOND)
    if settings.maximum_hz is not None:
        index = _hz_to_index(settings.maximum_hz)
        frames[:, index:] = 0
        onsets[:, index:] = 0
    if settings.minimum_hz is not None:
        index = _hz_to_index(settings.minimum_hz)
        frames[:, :index] = 0
        onsets[:, :index] = 0
    onsets = _with_inferred_onsets(onsets, frames)

    import scipy.signal

    peaks = np.zeros_like(onsets)
    peak_index = scipy.signal.argrelmax(onsets, axis=0)
    peaks[peak_index] = onsets[peak_index]
    times_idx, freqs_idx = np.where(peaks >= settings.onset_threshold)
    energy = frames.copy()
    threshold = settings.frame_threshold
    events: list[tuple[int, int, int, float]] = []

    def clear(start: int, end: int, freq: int) -> None:
        energy[start:end, freq] = 0
        if freq < _MAX_FREQ_INDEX:
            energy[start:end, freq + 1] = 0
        if freq > 0:
            energy[start:end, freq - 1] = 0

    for start, freq in zip(times_idx[::-1], freqs_idx[::-1], strict=True):  # backwards in time
        if start >= n_frames - 1:
            continue
        i, below = start + 1, 0
        while i < n_frames - 1 and below < _ENERGY_TOLERANCE:
            below = below + 1 if energy[i, freq] < threshold else 0
            i += 1
        i -= below
        if i - start <= min_len:
            continue
        clear(start, i, freq)
        events.append(
            (int(start), int(i), int(freq) + _MIDI_OFFSET, float(frames[start:i, freq].mean()))
        )

    if settings.melodia_trick:
        while np.max(energy) > threshold:
            middle, freq = np.unravel_index(np.argmax(energy), energy.shape)
            energy[middle, freq] = 0
            i, below = middle + 1, 0
            while i < n_frames - 1 and below < _ENERGY_TOLERANCE:
                below = below + 1 if energy[i, freq] < threshold else 0
                clear(i, i + 1, freq)
                i += 1
            end = i - 1 - below
            i, below = middle - 1, 0
            while i > 0 and below < _ENERGY_TOLERANCE:
                below = below + 1 if energy[i, freq] < threshold else 0
                clear(i, i + 1, freq)
                i -= 1
            start = i + 1 + below
            if end - start <= min_len:
                continue
            events.append(
                (
                    int(start),
                    int(end),
                    int(freq) + _MIDI_OFFSET,
                    float(frames[start:end, freq].mean()),
                )
            )
    return events


def _with_inferred_onsets(onsets: np.ndarray, frames: np.ndarray, n_diff: int = 2) -> np.ndarray:
    """Onsets plus large jumps in the frame activations (get_infered_onsets)."""
    diffs = []
    for n in range(1, n_diff + 1):
        shifted = np.concatenate([np.zeros((n, frames.shape[1])), frames])
        diffs.append(shifted[n:, :] - shifted[:-n, :])
    diff = np.min(diffs, axis=0)
    diff[diff < 0] = 0
    diff[:n_diff, :] = 0
    peak = np.max(diff)
    if peak > 0:
        diff = np.max(onsets) * diff / peak
    return np.max([onsets, diff], axis=0)
