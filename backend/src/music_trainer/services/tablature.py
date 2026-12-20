"""Strings and frets for notes that have only a pitch: a fingering search.

A note can be played on several strings (E4 is the open high E string, the 5th
fret of B, the 9th of G, ...); picking one turns notes into a tab:
  1. notes that start together (within 35 ms) form a chord;
  2. every way to play a chord is listed: one note per string, frets 0..20;
  3. each way costs something to hold (a stretch over 4 frets, high positions)
     and to reach from the chord before (how far the hand moves along the neck);
     the cheapest path through the song wins (Viterbi).
Chords no hand can play (bleed from other instruments, octave doublings) first
lose the fewest notes that make them playable.

From experiments/tablature.py on the branch experiment/transcription-and-sections:
on GuitarSet's held-out guitarist it puts 58 % of the notes on the guitarist's
string (lowest fret: 33 %); many of the others are equally playable alternatives.
Guitab hears the string instead and does much better (docs/transcription.md).
"""

import itertools
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

GUITAR_TUNING = (40, 45, 50, 55, 59, 64)
"""Standard tuning, lowest string first: E2 A2 D3 G3 B3 E4."""
BASS_TUNING = (28, 33, 38, 43)
"""E1 A1 D2 G2."""


@dataclass(frozen=True)
class Tuning:
    name: str
    guitar: tuple[int, ...]
    """Open strings, lowest first (MIDI pitches)."""
    bass: tuple[int, ...]


TUNINGS: dict[str, Tuning] = {
    "standard": Tuning("Standard (E A D G B E)", GUITAR_TUNING, BASS_TUNING),
    "half-step-down": Tuning(
        "Half step down (Eb Ab Db Gb Bb Eb)", (39, 44, 49, 54, 58, 63), (27, 32, 37, 42)
    ),
    "full-step-down": Tuning(
        "Full step down (D G C F A D)", (38, 43, 48, 53, 57, 62), (26, 31, 36, 41)
    ),
    "drop-d": Tuning("Drop D (D A D G B E)", (38, 45, 50, 55, 59, 64), (26, 33, 38, 43)),
    "drop-c-sharp": Tuning(
        "Drop C# (C# G# C# F# A# D#)", (37, 44, 49, 54, 58, 63), (25, 32, 37, 42)
    ),
    "drop-c": Tuning("Drop C (C G C F A D)", (36, 43, 48, 53, 57, 62), (24, 31, 36, 41)),
    "two-steps-down": Tuning(
        "Two steps down (C F Bb Eb G C)", (36, 41, 46, 51, 55, 60), (24, 29, 34, 39)
    ),
}
"""Tunings the tab can be written in; the guitar's strings as a tab lists them, lowest first."""

MAX_FRET = 20
CHORD_WINDOW = 0.035

# costs (log-probability-like units), tuned on GuitarSet guitarists 00-04
_SPAN_FREE = 4  # frets the hand covers without stretching
_SPAN_COST = 3.0  # per fret of stretch beyond that
_HEIGHT_COST = 0.15  # per fret of the hand's position (lower positions are more common)
_MOVE_COST = 0.6  # per fret the hand moves between chords
_MOVE_GAP = 0.3  # seconds: moves after a pause cost half
_OPEN_BONUS = 0.4  # open strings are easy
_MAX_PLAYABLE_SPAN = 5  # frets between the lowest and highest fretted note of a chord
_MAX_FINGERINGS = 400
_PREFERRED_BONUS = 4.0  # a string the model heard outweighs a stretch of a fret or two


@dataclass(frozen=True)
class PlainNote:
    onset: float
    offset: float
    pitch: int
    confidence: float = 1.0
    preferred_string: int | None = None
    """The string a model heard the note on (1 = the highest), if any: kept where playable."""
    string_confidence: float | None = None


@dataclass(frozen=True)
class FingeredNote:
    onset: float
    offset: float
    pitch: int
    string: int
    """1 = the highest string, as on a tab."""
    fret: int
    confidence: float = 1.0
    string_confidence: float | None = None


Fingering = tuple[tuple[int, int], ...]
"""(string index from the lowest, fret) per note of a chord; (-1, -1): not playable."""


def positions(pitch: int, tuning: Sequence[int], max_fret: int = MAX_FRET) -> list[tuple[int, int]]:
    """(string index from the lowest, fret) where `pitch` can be played."""
    return [(s, pitch - o) for s, o in enumerate(tuning) if 0 <= pitch - o <= max_fret]


def group_chords(notes: Sequence[PlainNote], window: float = CHORD_WINDOW) -> list[list[int]]:
    """Indices of notes starting together, in time order."""
    order = sorted(range(len(notes)), key=lambda i: (notes[i].onset, notes[i].pitch))
    groups: list[list[int]] = []
    for i in order:
        if groups and notes[i].onset - notes[groups[-1][0]].onset <= window:
            groups[-1].append(i)
        else:
            groups.append([i])
    return groups


def _fingerings(pitches: Sequence[int], tuning: Sequence[int], max_fret: int) -> list[Fingering]:
    options = [positions(p, tuning, max_fret) or [(-1, -1)] for p in pitches]
    out: list[Fingering] = []
    for combo in itertools.product(*options):
        strings = [s for s, _ in combo if s >= 0]
        if len(strings) == len(set(strings)):
            out.append(combo)
        if len(out) > _MAX_FINGERINGS:
            break
    return out or [tuple(o[0] for o in options)]


def _shape_cost(combo: Fingering) -> tuple[float, float]:
    """Cost of holding a fingering, and where the hand is (mean fretted fret, 0 if none)."""
    frets = [f for s, f in combo if s >= 0 and f > 0]
    opens = sum(1 for s, f in combo if s >= 0 and f == 0)
    if not frets:
        return -_OPEN_BONUS * opens, 0.0
    span = max(frets) - min(frets)
    cost = (
        _SPAN_COST * max(0, span - _SPAN_FREE + 1) + _HEIGHT_COST * min(frets) - _OPEN_BONUS * opens
    )
    return cost, float(np.mean(frets))


def _with_preferences(
    shape: list[tuple[float, float]],
    options: list[Fingering],
    preferred: list[int | None],
    tuning: Sequence[int],
) -> list[tuple[float, float]]:
    """Shape costs lowered for every note on the string a model heard it on."""
    out = []
    for (cost, position), combo in zip(shape, options, strict=True):
        kept = sum(
            1
            for (s, _), want in zip(combo, preferred, strict=True)
            if s >= 0 and want is not None and len(tuning) - s == want
        )
        out.append((cost - _PREFERRED_BONUS * kept, position))
    return out


def _playable(pitches: Sequence[int], tuning: Sequence[int], max_fret: int) -> bool:
    for combo in _fingerings(pitches, tuning, max_fret):
        if any(s < 0 for s, _ in combo):
            continue
        frets = [f for _, f in combo if f > 0]
        if not frets or max(frets) - min(frets) <= _MAX_PLAYABLE_SPAN:
            return True
    return False


def playable_subset(
    notes: Sequence[PlainNote], tuning: Sequence[int], max_fret: int = MAX_FRET
) -> list[PlainNote]:
    """Drop the fewest notes so that every chord fits on distinct strings within 5 frets.

    Of a chord's notes, the louder ones are tried first.
    """
    keep: list[int] = []
    for group in group_chords(notes):
        candidates = sorted(group, key=lambda i: -notes[i].confidence)[: len(tuning) + 2]
        best: tuple[int, ...] | None = None
        for size in range(len(candidates), 0, -1):
            for subset in itertools.combinations(candidates, size):
                if _playable([notes[i].pitch for i in subset], tuning, max_fret):
                    best = subset
                    break
            if best:
                break
        keep.extend(best or ())
    return [notes[i] for i in sorted(keep)]


def assign_frets(
    notes: Sequence[PlainNote], tuning: Sequence[int], max_fret: int = MAX_FRET
) -> list[FingeredNote]:
    """Strings and frets for notes, by the fingering search; unplayable notes are dropped."""
    notes = playable_subset(notes, tuning, max_fret)
    if not notes:
        return []
    groups = group_chords(notes)
    options = [_fingerings([notes[i].pitch for i in g], tuning, max_fret) for g in groups]
    shapes = [[_shape_cost(c) for c in opts] for opts in options]
    if any(n.preferred_string is not None for n in notes):
        shapes = [
            _with_preferences(shape, opts, [notes[i].preferred_string for i in group], tuning)
            for shape, opts, group in zip(shapes, options, groups, strict=True)
        ]
    score = np.array([cost for cost, _ in shapes[0]])
    back: list[list[int]] = []
    for k in range(1, len(groups)):
        gap = notes[groups[k][0]].onset - max(notes[i].offset for i in groups[k - 1])
        move = _MOVE_COST * (0.5 if gap > _MOVE_GAP else 1.0)
        prev_pos = np.array([p for _, p in shapes[k - 1]])
        prev_fretted = prev_pos > 0
        new, pointers = [], []
        for cost, pos in shapes[k]:
            # moving from or to open strings only costs nothing
            moves = np.where(prev_fretted & (pos > 0), move * np.abs(prev_pos - pos), 0.0)
            total = score + moves
            j = int(np.argmin(total))
            new.append(total[j] + cost)
            pointers.append(j)
        score = np.array(new)
        back.append(pointers)
    choice = [int(np.argmin(score))]
    for pointers in reversed(back):
        choice.append(pointers[choice[-1]])
    choice.reverse()
    out = []
    for group, opts, c in zip(groups, options, choice, strict=True):
        for i, (s, f) in zip(group, opts[c], strict=True):
            if s >= 0:
                n = notes[i]
                out.append(
                    FingeredNote(
                        onset=n.onset,
                        offset=n.offset,
                        pitch=n.pitch,
                        string=len(tuning) - s,
                        fret=f,
                        confidence=n.confidence,
                        string_confidence=n.string_confidence,
                    )
                )
    return sorted(out, key=lambda n: (n.onset, -n.string))
