"""Transcription: note decoding, fingering, notation export, the worker, the job and its API.

The models themselves (Guitab, Basic Pitch) are not run here: their weights are downloaded on
first use. Their accuracy is measured in experiments/transcription/ (docs/transcription.md).
"""

import io
import json
import struct
import subprocess
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from music_trainer.models import TranscribedNote, Transcription
from music_trainer.services import basic_pitch, guitab, tablature, transcription_worker
from music_trainer.services.library import Library
from music_trainer.services.notation import (
    NotationError,
    bar_lengths,
    beat_position,
    quantize,
    write_gp5,
    write_midi,
)
from music_trainer.services.transcription import (
    PROGRESS_PREFIX,
    RESULT_PREFIX,
    TranscriptionError,
    TranscriptionRequest,
    WorkerTranscriber,
    instrument_of,
    part_of,
)
from tests.fakes import (
    VIDEO_ID,
    FakeStemSeparator,
    FakeTranscriber,
    wait_for_beats,
    wait_for_download,
    wait_for_stems,
    wait_for_transcription,
)
from tests.test_library import add_video

URL = f"/api/library/{VIDEO_ID}/transcriptions"
GUITAR_STEMS = ("drums", "bass", "guitar", "piano", "other")


# --- stems and methods --------------------------------------------------------------------------


def test_stems_map_to_instruments() -> None:
    assert [instrument_of(s) for s in ("guitar", "guitar_center", "bass", "piano", "vocals")] == [
        "guitar",
        "guitar",
        "bass",
        "other",
        "other",
    ]
    assert part_of("piano") == "keys"
    assert part_of("vocals") == "voice"


# --- fingering search ---------------------------------------------------------------------------


def test_open_e_minor_chord_is_fingered_in_first_position() -> None:
    # E2 B2 E3 G3 B3 E4: the open E minor chord
    chord = [tablature.PlainNote(0.0, 1.0, p) for p in (40, 47, 52, 55, 59, 64)]
    fingered = tablature.assign_frets(chord, tablature.GUITAR_TUNING)
    shape = {n.string: n.fret for n in fingered}
    assert shape == {6: 0, 5: 2, 4: 2, 3: 0, 2: 0, 1: 0}


def test_a_melody_stays_in_one_position() -> None:
    # A minor pentatonic: A3 C4 D4 E4 G4 A4 (first position with the open E, as most would play it)
    melody = [
        tablature.PlainNote(i * 0.25, i * 0.25 + 0.2, p)
        for i, p in enumerate((57, 60, 62, 64, 67, 69))
    ]
    fingered = tablature.assign_frets(melody, tablature.GUITAR_TUNING)
    fretted = [n.fret for n in fingered if n.fret > 0]
    assert max(fretted) - min(fretted) <= 4  # one hand position
    assert all(tablature.GUITAR_TUNING[6 - n.string] + n.fret == n.pitch for n in fingered)


def test_unplayable_chord_loses_the_fewest_notes() -> None:
    # E2 + E6 (no fret reaches) + two notes a hand can play with E2
    chord = [
        tablature.PlainNote(0.0, 1.0, 40, 0.9),
        tablature.PlainNote(0.0, 1.0, 88, 0.2),
        tablature.PlainNote(0.01, 1.0, 47, 0.8),
        tablature.PlainNote(0.02, 1.0, 52, 0.7),
    ]
    fingered = tablature.assign_frets(chord, tablature.GUITAR_TUNING)
    assert sorted(n.pitch for n in fingered) == [40, 47, 52]


def test_bass_notes_get_four_strings() -> None:
    notes = [
        tablature.PlainNote(i * 0.5, i * 0.5 + 0.4, p) for i, p in enumerate((28, 33, 38, 43, 45))
    ]
    fingered = tablature.assign_frets(notes, tablature.BASS_TUNING)
    assert all(1 <= n.string <= 4 for n in fingered)
    assert all(tablature.BASS_TUNING[4 - n.string] + n.fret == n.pitch for n in fingered)


# --- note decoding ------------------------------------------------------------------------------


def test_basic_pitch_decodes_a_held_note() -> None:
    frames = np.zeros((200, 88), dtype=np.float32)
    onsets = np.zeros_like(frames)
    a4 = 69 - 21
    frames[50:120, a4] = 0.8
    onsets[50, a4] = 0.9
    events = basic_pitch.notes_from_activations(frames, onsets, basic_pitch.BasicPitchSettings())
    assert len(events) == 1
    start, end, pitch, amplitude = events[0]
    assert (start, pitch) == (50, 69)
    assert 118 <= end <= 121
    assert amplitude == pytest.approx(0.8, abs=0.01)


def test_basic_pitch_frequency_limits_drop_notes_outside() -> None:
    frames = np.zeros((200, 88), dtype=np.float32)
    onsets = np.zeros_like(frames)
    frames[50:120, 69 - 21] = 0.8
    onsets[50, 69 - 21] = 0.9
    settings = basic_pitch.BasicPitchSettings(maximum_hz=300.0, melodia_trick=False)
    assert basic_pitch.notes_from_activations(frames, onsets, settings) == []


def test_guitab_notes_follow_onsets_and_frets() -> None:
    frames = 120
    tab = np.zeros((frames, 6, guitab.N_CLASSES), dtype=np.float32)
    tab[:, :, 0] = 1.0  # every string silent ...
    onset = np.zeros((frames, 6), dtype=np.float32)
    col = guitab.STRINGS.index(1)  # ... except the high E string: fret 3 from frame 10 to 60
    tab[10:60, col, 0] = 0.0
    tab[10:60, col, 4] = 1.0
    onset[10, col] = 0.9
    notes = guitab.extract_notes(tab, onset, guitab.DEFAULT_PARAMS)
    assert len(notes) == 1
    note = notes[0]
    assert (note.string, note.fret, note.pitch) == (1, 3, 67)
    assert note.onset == pytest.approx(10 / guitab.FRAMES_PER_SECOND, abs=1e-3)
    assert note.offset == pytest.approx(60 / guitab.FRAMES_PER_SECOND, abs=1e-3)


# --- the worker: tuning correction --------------------------------------------------------------


def test_worker_corrects_a_detuned_recording_and_keeps_its_times(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rate = guitab.SAMPLE_RATE
    t = np.arange(int(4 * rate)) / rate
    sharp = 440 * 2 ** (30 / 1200)  # A4, 30 cents sharp, starting at 1 s
    samples = np.where(t >= 1.0, 0.5 * np.sin(2 * np.pi * sharp * t), 0).astype(np.float32)
    seen = {}

    def fake_basic_pitch(audio: np.ndarray, part: str, models_dir: Path, progress) -> list:
        # what a model would hear: the pitch (A440 again?) and when the tone starts
        spectrum = np.abs(np.fft.rfft(audio[rate * 2 : rate * 3]))
        seen["hz"] = float(np.argmax(spectrum))  # 1 s window: bins are 1 Hz apart
        onset = float(np.argmax(np.abs(audio) > 0.1)) / rate
        return [transcription_worker.RawNote(onset, onset + 0.5, 69, confidence=0.9)]

    monkeypatch.setattr(transcription_worker, "decode_audio", lambda *_: samples)
    monkeypatch.setattr(transcription_worker, "run_basic_pitch", fake_basic_pitch)
    result = transcription_worker.transcribe(
        tmp_path / "guitar.flac", "basic-pitch", "guitar", tmp_path
    )
    assert result.tuning_cents == pytest.approx(30, abs=4)
    assert seen["hz"] == pytest.approx(440, abs=2)
    assert result.notes[0].start == pytest.approx(1.0, abs=0.01)
    assert (result.notes[0].string, result.notes[0].fret) in {(1, 5), (2, 10), (3, 14), (4, 19)}
    assert result.tuning == list(tablature.GUITAR_TUNING)


def test_worker_refuses_guitab_on_a_bass_stem(tmp_path: Path) -> None:
    with pytest.raises(TranscriptionError, match="does not transcribe bass"):
        transcription_worker.transcribe(tmp_path / "bass.flac", "guitab", "bass", tmp_path)


def low_d_recording() -> np.ndarray:
    """D2 (the low string of a guitar tuned a whole step down) from 1 s, 4 s long."""
    rate = guitab.SAMPLE_RATE
    t = np.arange(int(4 * rate)) / rate
    return np.where(t >= 1.0, 0.5 * np.sin(2 * np.pi * 73.416 * t), 0).astype(np.float32)


def fake_guitab(heard: dict):
    """Stands in for Guitab: hears the tone's pitch and plays it as standard tuning would."""

    def run(audio: np.ndarray, models_dir: Path, device: str, progress) -> list:
        rate = guitab.SAMPLE_RATE
        spectrum = np.abs(np.fft.rfft(audio[rate * 2 : rate * 3]))
        pitch = round(12 * np.log2(float(np.argmax(spectrum)) / 440) + 69)
        heard["pitch"] = pitch
        onset = float(np.argmax(np.abs(audio) > 0.1)) / rate
        # the lowest string it can: E2 open is (6, 0); in standard tuning nothing is lower
        string, fret = next(
            (s, pitch - o) for s, o in sorted(guitab.OPEN_PITCH.items(), reverse=True) if pitch >= o
        )
        return [transcription_worker.RawNote(onset, onset + 0.5, pitch, string, fret, 0.8, 0.9)]

    return run


@pytest.mark.parametrize(
    ("tuning", "string", "fret"),
    [("full-step-down", 6, 0), ("drop-d", 6, 0)],
)
def test_guitab_hears_a_lower_tuning_through_raised_audio(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, tuning: str, string: int, fret: int
) -> None:
    heard: dict = {}
    monkeypatch.setattr(transcription_worker, "decode_audio", lambda *_: low_d_recording())
    monkeypatch.setattr(transcription_worker, "run_guitab", fake_guitab(heard))
    result = transcription_worker.transcribe(
        tmp_path / "guitar.flac", "guitab", "guitar", tmp_path, tuning_name=tuning
    )
    assert heard["pitch"] == 40  # raised a whole step: low E for Guitab
    note = result.notes[0]
    assert note.pitch == 38  # D2 again
    assert (note.string, note.fret) == (string, fret)
    assert note.start == pytest.approx(1.0, abs=0.01)
    assert result.tuning_name == tuning
    assert result.tuning == list(tablature.TUNINGS[tuning].guitar)


def test_standard_tuning_moved_down_keeps_guitabs_strings() -> None:
    raw = [transcription_worker.RawNote(0.0, 0.5, 45, 6, 7, 0.9)]  # A2 on the low string
    heard = tuple(p - 2 for p in tablature.GUITAR_TUNING)
    kept = transcription_worker.in_tuning(raw, tablature.TUNINGS["full-step-down"].guitar, heard)
    assert (kept[0].string, kept[0].fret) == (6, 7)


def test_drop_tunings_keep_guitabs_string_where_playable() -> None:
    drop_d = tablature.TUNINGS["drop-d"].guitar
    heard = tuple(p - 2 for p in tablature.GUITAR_TUNING)  # what Guitab's strings mean here
    raw = [
        transcription_worker.RawNote(0.0, 0.5, 52, 5, 9, 0.9),  # E3 on the A string: fret 7
        transcription_worker.RawNote(1.0, 1.5, 45, 5, 2, 0.9),  # A2 on the A string: open
        transcription_worker.RawNote(2.0, 2.5, 43, 5, 0, 0.9),  # G2 below the A string: moved
    ]
    fingered = transcription_worker.in_tuning(raw, drop_d, heard)
    assert [(n.string, n.fret) for n in fingered] == [(5, 7), (5, 0), (6, 5)]


class TestWorkerTranscriber:
    """The child-process protocol, with a stand-in worker instead of the models."""

    def run(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: str) -> list[float]:
        worker = tmp_path / "worker.py"
        worker.write_text(script)
        original_popen = subprocess.Popen

        def popen(command: list[str], **kwargs: object) -> subprocess.Popen[str]:
            return original_popen([command[0], str(worker), *command[3:]], **kwargs)

        monkeypatch.setattr("music_trainer.services.transcription.subprocess.Popen", popen)
        progress: list[float] = []
        request = TranscriptionRequest(tmp_path / "guitar.flac", "guitab", "guitar")
        self.result = WorkerTranscriber(tmp_path / "models").transcribe(request, progress.append)
        return progress

    def test_reads_progress_and_result(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        result = Transcription(
            method="guitab:e25",
            source="guitar",
            instrument="guitar",
            notes=[TranscribedNote(start=1, end=2, pitch=64, string=1, fret=0)],
        )
        script = (
            "import sys\n"
            "print('a warning', file=sys.stderr)\n"
            f"print('{PROGRESS_PREFIX}0.5')\n"
            f"print('{RESULT_PREFIX}' + {json.dumps(result.model_dump_json())})\n"
        )
        assert self.run(tmp_path, monkeypatch, script) == [0.5]
        assert self.result == result

    def test_failure_reports_the_last_line(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        script = "import sys\nprint('Could not download the model', file=sys.stderr)\nsys.exit(1)\n"
        with pytest.raises(TranscriptionError, match="Could not download the model"):
            self.run(tmp_path, monkeypatch, script)


# --- notation -----------------------------------------------------------------------------------

BEATS = [0.5 + 0.5 * i for i in range(17)]  # 120 BPM from 0.5 s
DOWNBEATS = BEATS[::4]


def guitar_transcription(notes: list[tuple[float, float, int, int, int]]) -> Transcription:
    return Transcription(
        method="test",
        source="guitar",
        instrument="guitar",
        tuning=list(tablature.GUITAR_TUNING),
        notes=[
            TranscribedNote(start=a, end=b, pitch=p, string=s, fret=f) for a, b, p, s, f in notes
        ],
    )


def test_beat_positions_extrapolate_outside_the_grid() -> None:
    grid = np.array(BEATS)
    assert beat_position(np.array([0.5, 0.75, 0.0, 9.5]), grid).tolist() == [0, 0.5, -1, 18]


def test_quantize_snaps_to_sixteenths_and_triplets() -> None:
    grid = np.array(BEATS)
    straight = guitar_transcription([(0.51, 0.6, 64, 1, 0), (0.63, 0.7, 67, 1, 3)])
    assert [q.start for q in quantize(straight, grid)] == [0, 3]  # beat 0, its second sixteenth
    triplets = guitar_transcription(
        [(1.0, 1.1, 64, 1, 0), (1.0 + 0.5 / 3, 1.3, 67, 1, 3), (1.0 + 1 / 3, 1.45, 69, 1, 5)]
    )
    assert [q.start for q in quantize(triplets, grid)] == [12, 16, 20]
    early = guitar_transcription([(0.2, 0.4, 64, 1, 0)])  # before the first beat: left out
    assert quantize(early, grid) == []


def test_bars_follow_the_bar_starts() -> None:
    grid = np.array(BEATS)
    assert bar_lengths(grid, DOWNBEATS)[:3] == [(0, 4), (4, 4), (8, 4)]
    # a pickup of one beat, then bars of three
    assert bar_lengths(grid, [BEATS[1], BEATS[4], BEATS[7]])[:3] == [(0, 1), (1, 3), (4, 3)]


def test_gp5_holds_the_tab_in_bars() -> None:
    import guitarpro

    transcription = guitar_transcription(
        [(0.5, 1.0, 64, 1, 0), (1.0, 1.5, 67, 1, 3), (2.5, 3.5, 52, 4, 2), (2.5, 3.5, 59, 2, 0)]
    )
    data = write_gp5(transcription, BEATS, DOWNBEATS, "Test song")
    song = guitarpro.parse(io.BytesIO(data))
    assert song.title == "Test song"
    assert song.tempo == 120
    track = song.tracks[0]
    assert [s.value for s in track.strings] == [64, 59, 55, 50, 45, 40]
    played = [
        (m.number, n.string, n.value)
        for m in track.measures
        for b in m.voices[0].beats
        for n in b.notes
        if n.type.name == "normal"
    ]
    assert played == [(1, 1, 0), (1, 1, 3), (2, 2, 0), (2, 4, 2)]
    assert all(m.header.timeSignature.numerator == 4 for m in track.measures)


def test_gp5_needs_a_grid_and_notes() -> None:
    with pytest.raises(NotationError):
        write_gp5(guitar_transcription([(0.5, 1, 64, 1, 0)]), [1.0], [], "x")
    with pytest.raises(NotationError):
        write_gp5(guitar_transcription([]), BEATS, DOWNBEATS, "x")


def read_midi(data: bytes) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
    """(tick, microseconds per beat) tempo changes and (tick, pitch) note-ons of our MIDI files."""
    assert data[:4] == b"MThd"
    position = 14
    tempos, ons = [], []
    while position < len(data):
        assert data[position : position + 4] == b"MTrk"
        (length,) = struct.unpack(">I", data[position + 4 : position + 8])
        track = data[position + 8 : position + 8 + length]
        position += 8 + length
        i = tick = 0
        while i < len(track):
            delta = 0
            while True:
                byte = track[i]
                i += 1
                delta = (delta << 7) | (byte & 0x7F)
                if byte < 0x80:
                    break
            tick += delta
            kind = track[i]
            if kind == 0xFF:
                meta, size = track[i + 1], track[i + 2]
                if meta == 0x51:
                    tempos.append((tick, int.from_bytes(track[i + 3 : i + 6], "big")))
                i += 3 + size
            elif kind == 0xC0:
                i += 2
            else:
                if kind & 0xF0 == 0x90:
                    ons.append((tick, track[i + 1]))
                i += 3
    return tempos, ons


def test_midi_notes_land_at_their_recorded_times() -> None:
    # a grid that slows down: beats 0.5 s apart, then 0.6 s
    beats = [0.4 + 0.5 * i for i in range(8)] + [4.0 + 0.6 * i for i in range(1, 8)]
    transcription = guitar_transcription(
        [(0.1, 0.3, 64, 1, 0), (2.0, 2.4, 67, 1, 3), (5.5, 6.0, 69, 1, 5)]
    )
    tempos, ons = read_midi(write_midi(transcription, beats, beats[::4], "x"))

    def seconds(tick: int) -> float:
        total, last_tick, micros = 0.0, 0, 500_000
        for at, value in tempos:
            if at > tick:
                break
            total += (at - last_tick) * micros / 480 / 1e6
            last_tick, micros = at, value
        return total + (tick - last_tick) * micros / 480 / 1e6

    assert [p for _, p in ons] == [64, 67, 69]
    assert [round(seconds(t), 2) for t, _ in ons] == [0.1, 2.0, 5.5]


# --- storage ------------------------------------------------------------------------------------


def test_library_stores_transcriptions_and_drops_them_with_new_stems(tmp_path: Path) -> None:
    library = Library(tmp_path / "library")
    add_video(library)
    transcription = guitar_transcription([(0.5, 1, 64, 1, 0)])
    library.write_transcription(VIDEO_ID, "guitab", transcription)
    assert library.read_transcription(VIDEO_ID, "guitar", "guitab") == transcription
    lower = transcription.model_copy(update={"tuning_name": "drop-d"})
    library.write_transcription(VIDEO_ID, "guitab", lower)
    assert library.read_transcription(VIDEO_ID, "guitar", "guitab", "drop-d") == lower
    assert library.list_transcriptions(VIDEO_ID) == [
        ("guitar", "guitab", "drop-d"),
        ("guitar", "guitab", "standard"),
    ]
    with pytest.raises(ValueError):
        library.read_transcription(VIDEO_ID, "../guitar", "guitab")
    with pytest.raises(ValueError):
        library.read_transcription(VIDEO_ID, "guitar", "guitab\n")
    with pytest.raises(ValueError):
        library.read_transcription(VIDEO_ID, "guitar", "guitab", "../drop-d")

    from music_trainer.models import StemSet

    library.create_stems_staging_dir(VIDEO_ID)
    library.commit_stems(VIDEO_ID, StemSet(model="fake", sample_rate=44100, duration=1, stems=[]))
    assert library.list_transcriptions(VIDEO_ID) == []


# --- the API ------------------------------------------------------------------------------------


@pytest.fixture
def separated(client: TestClient, fake_stem_separator: FakeStemSeparator) -> TestClient:
    """A downloaded song with beats and stems including a guitar."""
    fake_stem_separator.names = GUITAR_STEMS
    client.post("/api/downloads", json={"videoId": VIDEO_ID})
    assert wait_for_download(client, VIDEO_ID)["status"] == "completed"
    assert wait_for_beats(client, VIDEO_ID)["status"] == "completed"
    client.post(f"/api/library/{VIDEO_ID}/stems")
    assert wait_for_stems(client, VIDEO_ID)["status"] == "completed"
    return client


class TestTranscriptionApi:
    def test_overview_lists_methods_and_defaults(self, separated: TestClient) -> None:
        overview = separated.get(URL).json()
        methods = {m["id"]: m for m in overview["methods"]}
        assert methods["guitab"]["available"] is True
        assert methods["guitab"]["instruments"] == ["guitar"]
        assert methods["basic-pitch"]["available"] is True
        assert methods["muscriptor-mix"]["fromMix"] is True
        assert overview["defaults"] == {
            "guitar": "guitab",
            "bass": "basic-pitch",
            "other": "basic-pitch",
        }
        assert overview["results"] == []
        tunings = {t["id"]: t for t in overview["tunings"]}
        assert overview["tunings"][0]["id"] == "standard"
        assert tunings["drop-d"]["guitar"] == [38, 45, 50, 55, 59, 64]
        assert tunings["full-step-down"]["bass"] == [26, 31, 36, 41]

    def test_transcribe_a_guitar_stem(
        self, separated: TestClient, fake_transcriber: FakeTranscriber
    ) -> None:
        response = separated.post(f"{URL}/guitar/guitab")
        assert response.status_code == 202
        state = wait_for_transcription(separated, VIDEO_ID, "guitar", "guitab")
        assert state["status"] == "completed"
        result = state["transcription"]
        assert result["source"] == "guitar"
        assert result["stemsModel"] == "fake"
        assert result["notes"][0] == {
            "start": 0.5,
            "end": 1.0,
            "pitch": 64,
            "string": 1,
            "fret": 0,
            "confidence": 1.0,
            "stringConfidence": None,
        }
        assert fake_transcriber.requests[0].audio_path.name == "guitar.flac"
        assert separated.get(URL).json()["results"] == [
            {"source": "guitar", "method": "guitab", "tuning": "standard", "status": "completed"}
        ]
        # asked again: the stored notes, no new job
        assert separated.post(f"{URL}/guitar/guitab").json()["status"] == "completed"
        assert len(fake_transcriber.requests) == 1

    def test_whole_song_methods_get_the_media(
        self,
        separated: TestClient,
        fake_transcriber: FakeTranscriber,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from music_trainer.models import TranscriptionMethod
        from music_trainer.services import transcription_jobs

        everything = [
            TranscriptionMethod(id=m.id, name=m.name, description="", instruments=m.instruments,
                                from_mix=m.from_mix, available=True, licence="")
            for m in transcription_jobs.available_methods()
        ]  # fmt: skip
        monkeypatch.setattr(transcription_jobs, "available_methods", lambda: everything)
        separated.post(f"{URL}/bass/muscriptor-mix")
        assert (
            wait_for_transcription(separated, VIDEO_ID, "bass", "muscriptor-mix")["status"]
            == "completed"
        )
        assert fake_transcriber.requests[0].audio_path.name == "video.mp4"

    def test_each_tuning_is_its_own_transcription(
        self, separated: TestClient, fake_transcriber: FakeTranscriber
    ) -> None:
        separated.post(f"{URL}/guitar/guitab?tuning=drop-d")
        state = wait_for_transcription(separated, VIDEO_ID, "guitar", "guitab", tuning="drop-d")
        assert state["status"] == "completed"
        assert state["tuning"] == "drop-d"
        assert fake_transcriber.requests[0].tuning == "drop-d"
        standard = separated.get(f"{URL}/guitar/guitab").json()
        assert standard["status"] == "not_started"
        # other stems have no tab: their tuning is always standard
        separated.post(f"{URL}/piano/basic-pitch?tuning=drop-d")
        piano = wait_for_transcription(separated, VIDEO_ID, "piano", "basic-pitch")
        assert piano["status"] == "completed"
        assert fake_transcriber.requests[1].tuning == "standard"
        assert separated.post(f"{URL}/guitar/guitab?tuning=nonsense").status_code == 409
        assert separated.get(f"{URL}/guitar/guitab?tuning=nonsense").status_code == 409

    def test_refusals(self, client: TestClient, separated: TestClient) -> None:
        assert separated.post(f"{URL}/drums/basic-pitch").status_code == 409
        assert separated.post(f"{URL}/bass/guitab").status_code == 409
        assert separated.post(f"{URL}/vocals/basic-pitch").status_code == 409  # no such stem
        assert separated.post(f"{URL}/guitar/nonsense").status_code == 409
        assert separated.post(f"{URL}/guitar/Guitab").status_code == 422
        assert (
            separated.post("/api/library/xxxxxxxxxxx/transcriptions/guitar/guitab").status_code
            == 404
        )

    def test_before_stems_there_is_nothing_to_transcribe(self, client: TestClient) -> None:
        client.post("/api/downloads", json={"videoId": VIDEO_ID})
        wait_for_download(client, VIDEO_ID)
        response = client.post(f"{URL}/guitar/guitab")
        assert response.status_code == 409
        assert "stems" in response.json()["detail"]

    def test_failure_is_reported(
        self, separated: TestClient, fake_transcriber: FakeTranscriber
    ) -> None:
        fake_transcriber.error = "Could not download the model"
        separated.post(f"{URL}/guitar/guitab")
        state = wait_for_transcription(separated, VIDEO_ID, "guitar", "guitab")
        assert state["status"] == "failed"
        assert state["error"] == "Could not download the model"

    def test_force_needs_an_account(self, separated: TestClient, guest_client: TestClient) -> None:
        separated.post(f"{URL}/guitar/guitab")
        wait_for_transcription(separated, VIDEO_ID, "guitar", "guitab")
        assert guest_client.post(f"{URL}/guitar/guitab?force=true").status_code == 401
        assert separated.post(f"{URL}/guitar/guitab?force=true").status_code == 202

    def test_export_gp5_and_midi_on_the_users_grid(self, separated: TestClient) -> None:
        import guitarpro

        assert separated.post(f"{URL}/guitar/guitab/export").status_code == 409  # not done yet
        separated.post(f"{URL}/guitar/guitab")
        wait_for_transcription(separated, VIDEO_ID, "guitar", "guitab")
        gp5 = separated.post(f"{URL}/guitar/guitab/export?format=gp5", json={"beatsPerBar": 3})
        assert gp5.status_code == 200
        assert "attachment" in gp5.headers["content-disposition"]
        assert gp5.headers["content-disposition"].endswith(".gp5")
        song = guitarpro.parse(io.BytesIO(gp5.content))
        assert song.tracks[0].measures[1].header.timeSignature.numerator == 3
        sure = separated.post(f"{URL}/guitar/guitab/export?format=gp5&minConfidence=1.1")
        assert sure.status_code == 422
        nothing = separated.post(f"{URL}/guitar/guitab/export?format=gp5&minConfidence=1")
        assert nothing.status_code == 200  # the fake's notes are all sure (confidence 1)
        midi = separated.post(f"{URL}/guitar/guitab/export?format=midi")
        assert midi.status_code == 200
        assert midi.headers["content-type"] == "audio/midi"
        assert midi.content[:4] == b"MThd"
        assert separated.post(f"{URL}/guitar/guitab/export?format=pdf").status_code == 422

    def test_deleting_the_song_forgets_its_transcriptions(
        self, separated: TestClient, fake_transcriber: FakeTranscriber
    ) -> None:
        fake_transcriber.release.clear()
        separated.post(f"{URL}/guitar/guitab")
        assert fake_transcriber.started.wait(5)
        assert separated.delete(f"/api/me/library/{VIDEO_ID}").status_code == 204
        assert fake_transcriber.stopped == 1
