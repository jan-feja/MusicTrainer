"""Transcribed notes as a score: Guitar Pro 5 (tab + notation) and MIDI, on the user's beat grid.

1. Every onset gets a position in beats by interpolating between the grid's beats,
   so tempo changes and drift follow the recording.
2. Per beat, the onsets snap to sixteenths or to eighth-note triplets, whichever
   fits clearly better (triplets must halve the timing error).
3. A note lasts until its quantized end; a gap of up to an eighth before the next
   onset is filled (articulation, not a rest worth writing).
4. Bars come from the grid's bar starts; a bar has as many quarter notes as beats.

From experiments/notation.py on the branch experiment/transcription-and-sections:
87-100 % of correctly found notes land at the exact score position with the
true beats; with the app's detected grid the rhythm within the beat is right for
89-100 % of them (whole bars break where the grid itself is off, which the
user's grid fixes repair).

MIDI keeps the times of the recording (tick 0 = 0 s) with a tempo change on every
beat, so it lines up with the audio in a DAW, and its bars are the grid's bars.
"""

import io
import itertools
import struct
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from music_trainer.models import Transcription

TICKS = 960  # Guitar Pro ticks per quarter note
UNIT = 12  # quantization steps per beat: sixteenths are 3, triplet eighths 4
_TRIPLET_GAIN = 0.5
_MIDI_TICKS = 480
_GM_PROGRAMS = {"guitar": 27, "bass": 33, "other": 0}  # clean electric guitar, finger bass, piano
_KEYS_TUNING = (36, 43, 50, 57, 64, 71)  # a wide fake tuning to write non-guitar notes


class NotationError(Exception):
    """The notes cannot be written on this grid (too few beats, no notes)."""


@dataclass
class QNote:
    start: int  # in UNITs from the first beat
    end: int
    pitch: int
    string: int
    fret: int
    confidence: float


def beat_position(times: np.ndarray, beats: np.ndarray) -> np.ndarray:
    """Fractional beat index of each time (linear extrapolation outside the beats)."""
    position = np.interp(times, beats, np.arange(len(beats), dtype=float))
    first, last = beats[1] - beats[0], beats[-1] - beats[-2]
    position = np.where(times < beats[0], (times - beats[0]) / first, position)
    return np.where(times > beats[-1], len(beats) - 1 + (times - beats[-1]) / last, position)


def _check_grid(beats: Sequence[float]) -> np.ndarray:
    grid = np.asarray(beats, dtype=float)
    if len(grid) < 2 or np.any(np.diff(grid) <= 0):
        raise NotationError("The song needs a beat grid first")
    return grid


def quantize(transcription: Transcription, beats: np.ndarray) -> list[QNote]:
    """The notes on the beat grid; notes before the first beat are left out."""
    notes = transcription.notes
    if not notes:
        return []
    onsets = beat_position(np.array([n.start for n in notes]), beats)
    offsets = beat_position(np.array([n.end for n in notes]), beats)
    owner = np.floor(onsets + 1 / 8).astype(int)  # an onset just before a beat belongs to it
    starts = np.zeros(len(notes), dtype=int)
    for beat in np.unique(owner):
        members = np.flatnonzero(owner == beat)
        frac = onsets[members] - beat
        error16 = np.abs(frac * 4 - np.round(frac * 4)) / 4
        error3 = np.abs(frac * 3 - np.round(frac * 3)) / 3
        triplet = len(members) >= 2 and error3.mean() < _TRIPLET_GAIN * error16.mean()
        steps = 3 if triplet else 4
        starts[members] = beat * UNIT + np.round(frac * steps).astype(int) * (UNIT // steps)
    ends = np.maximum(np.round(offsets * 4).astype(int) * (UNIT // 4), starts + UNIT // 4)
    tuning = transcription.tuning or list(_KEYS_TUNING)
    out: list[QNote] = []
    for note, start, end in zip(notes, starts, ends, strict=True):
        if start < 0:
            continue
        string, fret = note.string, note.fret
        if string is None or fret is None:  # notation only: the lowest fret of the wide tuning
            options = [
                (len(tuning) - i, note.pitch - o) for i, o in enumerate(tuning) if note.pitch >= o
            ]
            if not options:
                continue
            string, fret = min(options, key=lambda sf: sf[1])
        out.append(QNote(int(start), int(end), note.pitch, string, fret, note.confidence))
    out.sort(key=lambda q: (q.start, -q.confidence))
    # one note per string at an onset (two onsets close together can land on one step)
    kept: list[QNote] = []
    seen: set[tuple[int, int]] = set()
    for q in out:
        if (q.start, q.string) in seen:
            continue
        seen.add((q.start, q.string))
        kept.append(q)
    # a short gap before the next onset is articulation, not a rest worth writing
    onset_steps = sorted({q.start for q in kept})
    for q in kept:
        k = int(np.searchsorted(onset_steps, q.start, side="right"))
        if k < len(onset_steps) and 0 < onset_steps[k] - q.end <= UNIT // 2:
            q.end = onset_steps[k]
    return kept


def bar_lengths(beats: np.ndarray, downbeats: Sequence[float]) -> list[tuple[int, int]]:
    """(first beat index, beats in bar) of every bar; beats before the first bar start: a pickup."""
    starts = sorted({int(np.argmin(np.abs(beats - d))) for d in downbeats})
    if not starts or starts[0] > 0:
        starts = [0, *starts]
    bars = [(a, b - a) for a, b in itertools.pairwise(starts) if b > a]
    typical = int(np.median([n for _, n in bars])) if bars else 4
    last = starts[-1]
    while last < len(beats):  # bars to the end of the grid
        bars.append((last, typical))
        last += typical
    return bars


# (steps, Guitar Pro duration value, dotted, triplet), longest first
_DURATIONS = [
    (48, 1, False, False),
    (36, 2, True, False),
    (24, 2, False, False),
    (18, 4, True, False),
    (12, 4, False, False),
    (9, 8, True, False),
    (8, 4, False, True),
    (6, 8, False, False),
    (4, 8, False, True),
    (3, 16, False, False),
    (2, 16, False, True),
    (1, 32, False, True),
]


def _pieces(start: int, length: int) -> list[tuple[int, int, bool, bool]]:
    """A span split into note values, never crossing a beat with a triplet or an odd position."""
    out = []
    position, left = start, length
    while left > 0:
        for steps, value, dotted, triplet in _DURATIONS:
            if steps > left:
                continue
            in_beat = position % UNIT
            if steps >= UNIT and in_beat:  # long values start on a beat
                continue
            if steps < UNIT and in_beat + steps > UNIT:  # short values stay inside their beat
                continue
            if triplet and in_beat % 4:
                continue
            if not triplet and steps < UNIT and in_beat % 3:
                continue
            out.append((steps, value, dotted, triplet))
            position += steps
            left -= steps
            break
        else:  # an odd remainder (1 step): absorbed
            left = 0
    return out


def write_gp5(
    transcription: Transcription,
    beats: Sequence[float],
    downbeats: Sequence[float],
    title: str,
) -> bytes:
    """A Guitar Pro 5 file with one track: tab and notation for guitar and bass, else notation."""
    import guitarpro
    from guitarpro import models as gm

    grid = _check_grid(beats)
    notes = quantize(transcription, grid)
    if not notes:
        raise NotationError("No notes to write")
    bars = bar_lengths(grid, downbeats)
    last_step = max(q.end for q in notes)
    bars = [bar for bar in bars if bar[0] * UNIT < last_step] or bars[:1]

    song = gm.Song()
    song.title = title[:100]
    song.tempo = round(60 / float(np.median(np.diff(grid))))
    song.measureHeaders = []
    start = TICKS
    for number, (_, n_beats) in enumerate(bars, 1):
        header = gm.MeasureHeader()
        header.number = number
        header.start = start
        header.timeSignature.numerator = n_beats
        header.timeSignature.denominator.value = 4
        song.addMeasureHeader(header)
        start += n_beats * TICKS
    instrument = transcription.instrument
    tab = instrument in ("guitar", "bass")
    tuning = transcription.tuning if tab and transcription.tuning else list(_KEYS_TUNING)
    channel = gm.MidiChannel(channel=0, effectChannel=1, instrument=_GM_PROGRAMS[instrument])
    names = {"guitar": "Guitar", "bass": "Bass", "other": transcription.source.capitalize()}
    track = gm.Track(
        song, number=1, name=names[instrument], channel=channel, fretCount=24 if tab else 40
    )
    track.settings.tablature = tab
    track.settings.notation = True
    track.strings = [gm.GuitarString(i + 1, v) for i, v in enumerate(sorted(tuning, reverse=True))]

    by_start: dict[int, list[QNote]] = {}
    for q in notes:
        by_start.setdefault(q.start, []).append(q)
    track.measures = []
    for (first_beat, n_beats), header in zip(bars, song.measureHeaders, strict=True):
        measure = gm.Measure(track, header)
        voice = measure.voices[0]
        voice.beats = []
        bar_start, bar_end = first_beat * UNIT, (first_beat + n_beats) * UNIT
        onsets = sorted(s for s in by_start if bar_start <= s < bar_end)
        events: list[tuple[int, int, list[QNote] | None]] = []  # (start, length, notes / rest)
        position = bar_start
        for k, s in enumerate(onsets):
            if s > position:
                events.append((position, s - position, None))
            following = onsets[k + 1] if k + 1 < len(onsets) else bar_end
            length = max(min(max(q.end for q in by_start[s]), following) - s, 1)
            events.append((s, length, by_start[s]))
            if following > s + length:
                events.append((s + length, following - s - length, None))
            position = following
        if not onsets:
            events.append((bar_start, bar_end - bar_start, None))
        for event_start, length, chord in events:
            for i, (_, value, dotted, triplet) in enumerate(_pieces(event_start, length)):
                beat = gm.Beat(voice)
                beat.duration = gm.Duration(
                    value=value,
                    isDotted=dotted,
                    tuplet=gm.Tuplet(3, 2) if triplet else gm.Tuplet(1, 1),
                )
                beat.status = gm.BeatStatus.rest if chord is None else gm.BeatStatus.normal
                for q in chord or []:
                    beat.notes.append(
                        gm.Note(
                            beat,
                            value=q.fret,
                            string=q.string,
                            type=gm.NoteType.tie if i > 0 else gm.NoteType.normal,
                        )
                    )
                voice.beats.append(beat)
        track.measures.append(measure)
    song.tracks = [track]
    out = io.BytesIO()
    guitarpro.write(song, out, version=(5, 1, 0))
    return out.getvalue()


def _vlq(value: int) -> bytes:
    """A MIDI variable-length quantity."""
    out = [value & 0x7F]
    value >>= 7
    while value:
        out.append((value & 0x7F) | 0x80)
        value >>= 7
    return bytes(reversed(out))


def _track_chunk(events: list[tuple[int, int, bytes]]) -> bytes:
    """(tick, order, message) events -> an MTrk chunk; `order` breaks ties (offs before ons)."""
    data = bytearray()
    last = 0
    for tick, _, message in sorted(events, key=lambda e: (e[0], e[1])):
        data += _vlq(tick - last) + message
        last = tick
    data += b"\x00\xff\x2f\x00"
    return b"MTrk" + struct.pack(">I", len(data)) + bytes(data)


def write_midi(
    transcription: Transcription,
    beats: Sequence[float],
    downbeats: Sequence[float],
    title: str,
) -> bytes:
    """A MIDI file (type 1): tick 0 is the start of the recording, its beats are the grid's."""
    grid = _check_grid(beats)
    if not transcription.notes:
        raise NotationError("No notes to write")
    origin = float(beat_position(np.array([0.0]), grid)[0])

    def tick(seconds: float) -> int:
        return round((float(beat_position(np.array([seconds]), grid)[0]) - origin) * _MIDI_TICKS)

    tempo: list[tuple[int, int, bytes]] = [(0, 0, b"\xff\x03" + _vlq(len(b"Tempo")) + b"Tempo")]
    # a tempo for every stretch between beats: before the first one, then beat by beat
    points = [0.0, *[float(b) for b in grid if b > 0]]
    for a, b in itertools.pairwise(points):
        beats_between = (tick(b) - tick(a)) / _MIDI_TICKS
        if beats_between <= 0:
            continue
        micros = min(round((b - a) / beats_between * 1_000_000), 0xFFFFFF)
        tempo.append((tick(a), 1, b"\xff\x51\x03" + micros.to_bytes(3, "big")))
    last_length = 0
    for first_beat, n_beats in bar_lengths(grid, downbeats):
        if n_beats != last_length and n_beats <= 255:
            at = tick(float(grid[first_beat]))
            tempo.append((at, 2, b"\xff\x58\x04" + bytes([n_beats, 2, 24, 8])))
            last_length = n_beats

    name = title.encode("utf-8")[:120]
    program = _GM_PROGRAMS[transcription.instrument]
    notes: list[tuple[int, int, bytes]] = [
        (0, 0, b"\xff\x03" + _vlq(len(name)) + name),
        (0, 1, bytes([0xC0, program])),
    ]
    for n in transcription.notes:
        on, off = tick(n.start), tick(n.end)
        velocity = max(1, min(127, round(40 + 80 * n.confidence)))
        notes.append((on, 3, bytes([0x90, n.pitch, velocity])))
        notes.append((max(off, on + 1), 2, bytes([0x80, n.pitch, 0])))
    header = b"MThd" + struct.pack(">IHHH", 6, 1, 2, _MIDI_TICKS)
    return header + _track_chunk(tempo) + _track_chunk(notes)
