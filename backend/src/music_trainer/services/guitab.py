"""Guitab: guitar audio to notes with string and fret (Daniele Morotti, 2026).

A trimmed copy of the inference code of https://github.com/DanieleMorotti/guitab
(MIT licence, copyright (c) 2026 Daniele Morotti): the feature, the network and
the note extraction. The weights are downloaded on first use from
https://huggingface.co/danmor/guitab; they are CC BY-NC-SA 4.0 (non-commercial),
because they were trained on GAPS and SynthTab.

The network hears, about 86 times per second, which fret each of the six
strings plays (or that it is silent) and whether a note starts there. It was
trained on solo guitar (GuitarSet, GAPS, SynthTab and fingerstyle recordings):
give it a guitar stem, not a whole band. Standard tuning only.

Its own measurements (onsets within 50 ms): GuitarSet string+fret F 0.84, pitch
F 0.86; EGDB electric guitar, clean 0.72 / 0.85, through amps 0.65 / 0.79.
On separated guitar stems: docs/transcription.md.
"""

import json
import math
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import numpy as np

SAMPLE_RATE = 22050
HOP = 256
FRAMES_PER_SECOND = SAMPLE_RATE / HOP
N_BINS = 288  # 8 octaves from E1
BINS_PER_OCTAVE = 36
FMIN_MIDI = 28  # E1

OPEN_PITCH = {6: 40, 5: 45, 4: 50, 3: 55, 2: 59, 1: 64}
"""Guitar string number (1 = high E) -> MIDI pitch of the open string, standard tuning."""
STRINGS = (6, 5, 4, 3, 2, 1)
"""The order of the network's string outputs: low E first."""
N_CLASSES = 21  # per string: silent, or frets 0..19

WEIGHTS_REVISION = "883d88c9f134ca8a0db3659fc26656fd027407eb"
WEIGHTS_URL = f"https://huggingface.co/danmor/guitab/resolve/{WEIGHTS_REVISION}/{{file}}"
CHECKPOINTS = {
    # name: (file, SHA-256)
    "e25": (
        "guitab_e25.safetensors",
        "9b25c6361062e6b40e4d5bb0122141b73e5e1fa82bfd850fb18575e4f3089076",
    ),
    "e19": (
        "guitab_e19.safetensors",
        "b6d3528d648a6993c3f23fdd61cc62aa4156a391d3b4fca8b9fe3deed4121eae",
    ),
}
"""E25: the default, 6M parameters, distilled from E19 (24M) and a larger model."""

DEFAULT_PARAMS = {
    "onset": 0.6,
    "frame": 0.6,
    "min_frames": 3,
    "legato": 8,
    "orphan": False,
    "fret_frames": 3,
    "dedup": 4,
    "reattack": 0.75,
}
"""Note extraction, tuned by Guitab on GuitarSet; a checkpoint can change some (E25: onset 0.45)."""

_SIZES = {
    "mid": {"chans": (64, 128, 256), "d_model": 512, "layers": 6, "heads": 8},
    "large": {"chans": (96, 192, 384), "d_model": 768, "layers": 8, "heads": 12},
    "small": {"chans": (64, 128, 256), "d_model": 256, "layers": 4, "heads": 4},
    "half": {"chans": (48, 96, 192), "d_model": 160, "layers": 4, "heads": 4},
}
_BASE_BIN = 36  # E2 in the CQT
_PITCH_BINS = 144  # 4 octaves from E2
_HARMONICS = (0.5, 1, 2, 3, 4, 5)


@dataclass(frozen=True)
class FretNote:
    onset: float
    offset: float
    string: int
    """1 = high E ... 6 = low E."""
    fret: int
    pitch: int
    confidence: float
    """The onset probability where the note starts: the best of the scores tried at telling
    right notes from wrong ones (experiments/transcription_methods/calibrate_confidence.py)."""
    string_confidence: float
    """Share of the note's pitch probability on its string (low: another string is as likely)."""


def compute_cqt(samples: np.ndarray) -> np.ndarray:
    """The network's input: log-magnitude CQT, (frames, 288), scaled to 0-1 per recording."""
    import librosa

    cqt = np.abs(
        librosa.cqt(
            samples,
            sr=SAMPLE_RATE,
            hop_length=HOP,
            fmin=librosa.midi_to_hz(FMIN_MIDI),
            n_bins=N_BINS,
            bins_per_octave=BINS_PER_OCTAVE,
        )
    )
    db = librosa.amplitude_to_db(cqt, ref=np.max(cqt) + 1e-9, top_db=80.0)
    return ((db + 80.0) / 80.0).T.astype(np.float32)


def build_model(size: str):
    """The network (torch.nn.Module) of a size preset, without weights."""
    import torch
    from torch import nn

    cfg = _SIZES[size]

    def conv_block(cin: int, cout: int) -> nn.Module:
        return nn.Sequential(nn.Conv2d(cin, cout, 3, padding=1), nn.BatchNorm2d(cout), nn.GELU())

    class TabModel(nn.Module):
        def __init__(self, max_len: int = 4096) -> None:
            super().__init__()
            c1, c2, c3 = cfg["chans"]
            d = cfg["d_model"]
            self.shifts = [round(36 * math.log2(h)) for h in _HARMONICS]
            self.cnn = nn.Sequential(
                *(conv_block(len(_HARMONICS), c1), conv_block(c1, c1), nn.MaxPool2d((1, 3))),
                *(conv_block(c1, c2), conv_block(c2, c2), nn.MaxPool2d((1, 2))),
                *(conv_block(c2, c3), conv_block(c3, c3), nn.MaxPool2d((1, 2))),
                nn.Dropout(0.1),
            )
            self.proj = nn.Linear(c3 * 12, d)
            self.pos = nn.Parameter(torch.zeros(1, max_len, d))
            layer = nn.TransformerEncoderLayer(
                d,
                cfg["heads"],
                4 * d,
                0.1,
                activation="gelu",
                batch_first=True,
                norm_first=True,
            )
            self.encoder = nn.TransformerEncoder(layer, cfg["layers"], enable_nested_tensor=False)
            self.norm = nn.LayerNorm(d)
            self.tab_head = nn.Linear(d, 6 * N_CLASSES)
            self.onset_head = nn.Linear(d, 6)
            self.pitch_head = nn.Linear(d, _PITCH_BINS // 3)  # a training target only

        def forward(self, x: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
            b, t, _ = x.shape
            # harmonic stack: 6 copies of the CQT shifted so each harmonic lines up with the pitch
            pad = nn.functional.pad(
                x, (0, max(self.shifts) + _BASE_BIN + _PITCH_BINS - x.shape[-1])
            )
            stack = torch.stack(
                [pad[..., _BASE_BIN + s : _BASE_BIN + s + _PITCH_BINS] for s in self.shifts], dim=1
            )
            h = self.cnn(stack).permute(0, 2, 1, 3).reshape(b, t, -1)
            h = self.norm(self.encoder(self.proj(h) + self.pos[:, :t]))
            return self.tab_head(h).view(b, t, 6, N_CLASSES), self.onset_head(h)

    return TabModel()


class GuitabModel:
    """The network with its weights, ready to transcribe."""

    def __init__(self, weights: Path, device: str = "cpu") -> None:
        import torch
        from safetensors import safe_open
        from safetensors.torch import load_file

        with safe_open(str(weights), "pt") as file:
            meta = {k: json.loads(v) for k, v in (file.metadata() or {}).items()}
        self._model = build_model(meta["size"])
        self._model.load_state_dict(load_file(str(weights)))
        self._device = torch.device(device)
        self._model.to(self._device).eval()
        self.params = {**DEFAULT_PARAMS, **meta.get("decoding", {})}

    def probabilities(
        self,
        features: np.ndarray,
        window: int = 432,
        hop: int = 288,
        batch: int = 8,
        on_progress: Callable[[float], None] | None = None,
    ) -> tuple[np.ndarray, np.ndarray]:
        """(fret probabilities (frames, 6, 21), onset probabilities (frames, 6)).

        The network sees 5 s windows overlapping by a third; the overlaps are blended.
        """
        import torch

        total = len(features)
        if total < window:  # short audio: one window, padded with silence
            features = np.pad(features, ((0, window - total), (0, 0)))
        frames = len(features)
        tab = np.zeros((frames, 6, N_CLASSES), dtype=np.float32)
        onset = np.zeros((frames, 6), dtype=np.float32)
        weight = np.zeros((frames, 1), dtype=np.float32)
        starts = list(range(0, frames - window + 1, hop))
        if starts[-1] + window < frames:
            starts.append(frames - window)
        taper = np.hanning(window + 2)[1:-1].astype(np.float32)[:, None] + 1e-3
        with torch.inference_mode():
            for b in range(0, len(starts), batch):
                group = starts[b : b + batch]
                x = torch.from_numpy(np.stack([features[s : s + window] for s in group]))
                tab_logits, onset_logits = self._model(x.to(self._device))
                tab_b = torch.softmax(tab_logits.float(), -1).cpu().numpy()
                onset_b = torch.sigmoid(onset_logits.float()).cpu().numpy()
                for i, s in enumerate(group):
                    tab[s : s + window] += tab_b[i] * taper[:, :, None]
                    onset[s : s + window] += onset_b[i] * taper
                    weight[s : s + window] += taper
                if on_progress:
                    on_progress(min(1.0, (b + batch) / len(starts)))
        tab /= weight[:, :, None]
        onset /= weight
        return tab[:total], onset[:total]

    def transcribe(
        self,
        samples: np.ndarray,
        params: dict | None = None,
        on_progress: Callable[[float], None] | None = None,
    ) -> list[FretNote]:
        """Notes of mono `samples` at SAMPLE_RATE."""
        tab, onset = self.probabilities(compute_cqt(samples), on_progress=on_progress)
        return extract_notes(tab, onset, {**self.params, **(params or {})})


def extract_notes(tab: np.ndarray, onset: np.ndarray, params: dict) -> list[FretNote]:
    """Notes from the network's output, string by string.

    A note starts at an onset peak; its fret is the most likely one over its first
    frames; it ends when the string falls silent, at the next onset on the string,
    or when the fret changes for a while (hammer-on, pull-off, slide: a new note).
    The same pitch starting on two strings at once is kept on the likelier one;
    a split ringing note (a weak onset right where the same note ends) is joined.
    """
    p = params
    total = len(tab)
    found: list[dict] = []
    for col, string in enumerate(STRINGS):
        active = 1.0 - tab[:, col, 0]
        frets = tab[:, col, 1:].argmax(-1)
        o = onset[:, col]
        peaks = {
            t
            for t in range(total)
            if o[t] >= p["onset"] and o[t] >= o[max(t - 1, 0)] and o[t] > o[min(t + 1, total - 1)]
        }
        t = 0
        while t < total:
            start = None
            if t in peaks:
                start = t
            elif p["orphan"] and active[t] > p["frame"] and (t == 0 or active[t - 1] <= p["frame"]):
                run = active[t : t + p["min_frames"]]
                if len(run) == p["min_frames"] and (run > p["frame"]).all():
                    start = t
            if start is None:
                t += 1
                continue
            fret = int(tab[start : start + p["fret_frames"], col, 1:].mean(0).argmax())
            end, changed = start + 1, 0
            while end < total:
                if end in peaks or active[end] <= p["frame"]:
                    break
                changed = changed + 1 if frets[end] != fret else 0
                if changed >= p["legato"]:
                    end -= changed - 1
                    break
                end += 1
            if end - start >= 2 or start in peaks:
                found.append(
                    {
                        "onset": start / FRAMES_PER_SECOND,
                        "offset": end / FRAMES_PER_SECOND,
                        "string": string,
                        "fret": fret,
                        "pitch": OPEN_PITCH[string] + fret,
                        "confidence": float(o[start]),
                        "string_confidence": _string_share(tab, start, col, fret, p["fret_frames"]),
                        "fret_conf": float(tab[start : max(end, start + 1), col, fret + 1].mean()),
                    }
                )
            # a legato change: the next note starts where the fret changed, without an onset
            if end < total and end not in peaks and active[end] > p["frame"]:
                peaks.add(end)
            t = max(end, start + 1)
    found.sort(key=lambda n: (n["onset"], n["string"]))
    if p["dedup"]:
        found = _drop_duplicates(found, p["dedup"] / FRAMES_PER_SECOND)
    if p["reattack"]:
        found = _merge_reattacks(found, onset, p["reattack"])
    return [
        FretNote(
            onset=round(n["onset"], 4),
            offset=round(n["offset"], 4),
            string=n["string"],
            fret=n["fret"],
            pitch=n["pitch"],
            confidence=round(n["confidence"], 3),
            string_confidence=round(n["string_confidence"], 3),
        )
        for n in found
    ]


def _string_share(tab: np.ndarray, start: int, col: int, fret: int, frames: int) -> float:
    """Share of the note's pitch probability (on any string, first frames) on its own string."""
    head = slice(start, min(len(tab), start + frames))
    pitch = OPEN_PITCH[STRINGS[col]] + fret
    total = 0.0
    for other, string in enumerate(STRINGS):
        other_fret = pitch - OPEN_PITCH[string]
        if 0 <= other_fret < N_CLASSES - 1:
            total += float(tab[head, other, other_fret + 1].mean())
    own = float(tab[head, col, fret + 1].mean())
    return min(1.0, own / total) if total > 0 else 0.0


def _drop_duplicates(notes: list[dict], window: float) -> list[dict]:
    keep = [True] * len(notes)
    for i, a in enumerate(notes):
        for j in range(i + 1, len(notes)):
            b = notes[j]
            if b["onset"] - a["onset"] > window:
                break
            if keep[i] and keep[j] and a["pitch"] == b["pitch"] and a["string"] != b["string"]:
                if a["fret_conf"] >= b["fret_conf"]:
                    keep[j] = False
                else:
                    keep[i] = False
    return [n for n, k in zip(notes, keep, strict=True) if k]


def _merge_reattacks(notes: list[dict], onset: np.ndarray, threshold: float) -> list[dict]:
    out: list[dict] = []
    last: dict[int, dict] = {}
    for n in sorted(notes, key=lambda n: n["onset"]):
        prev = last.get(n["string"])
        t = round(n["onset"] * FRAMES_PER_SECOND)
        col = STRINGS.index(n["string"])
        if (
            prev is not None
            and prev["fret"] == n["fret"]
            and abs(prev["offset"] - n["onset"]) <= 1.5 / FRAMES_PER_SECOND
            and onset[t, col] < threshold
        ):
            prev["offset"] = n["offset"]
            continue
        out.append(n)
        last[n["string"]] = n
    return sorted(out, key=lambda n: (n["onset"], n["string"]))
