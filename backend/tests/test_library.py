import os
from pathlib import Path

import numpy as np
import pytest

from music_trainer.models import (
    BeatAnalysis,
    MixerSettings,
    Preset,
    VideoMetadata,
)
from music_trainer.services.beat_decoding import BeatActivations
from music_trainer.services.library import (
    Library,
    LibraryError,
    VideoNotInLibraryError,
    require_grid_key,
)
from music_trainer.video_ids import InvalidVideoIdError, watch_url

VIDEO_ID = "jNQXAC9IVRw"


def add_video(library: Library, video_id: str = VIDEO_ID, title: str = "Title") -> VideoMetadata:
    staging = library.create_staging_dir(video_id)
    (staging / "video.mp4").write_bytes(b"media")
    metadata = VideoMetadata(
        video_id=video_id, title=title, source_url=watch_url(video_id), media_file="video.mp4"
    )
    return library.commit(video_id, metadata)


@pytest.fixture
def library(tmp_path: Path) -> Library:
    return Library(tmp_path / "library")


def test_commit_moves_download_into_library(library: Library) -> None:
    stored = add_video(library)

    assert stored.downloaded_at is not None
    assert library.contains(VIDEO_ID)
    assert library.get_video(VIDEO_ID) == stored
    assert library.media_path(VIDEO_ID) == library.root / VIDEO_ID / "video.mp4"
    assert library.thumbnail_path(VIDEO_ID) is None
    assert not (library.root / Library.STAGING_DIR / VIDEO_ID).exists()


def test_list_videos_newest_first(library: Library) -> None:
    add_video(library, VIDEO_ID, "first")
    add_video(library, "dQw4w9WgXcQ", "second")
    assert [v.title for v in library.list_videos()] == ["second", "first"]


def test_list_videos_skips_broken_and_staging_folders(library: Library) -> None:
    add_video(library)
    (library.root / "aaaaaaaaaaa").mkdir()
    (library.root / "aaaaaaaaaaa" / "meta.json").write_text("{not json")
    library.create_staging_dir("dQw4w9WgXcQ")
    assert [v.video_id for v in library.list_videos()] == [VIDEO_ID]


def test_commit_replaces_existing_video(library: Library) -> None:
    add_video(library, title="old")
    add_video(library, title="new")
    assert library.get_video(VIDEO_ID).title == "new"


def test_delete_video(library: Library) -> None:
    add_video(library)
    assert library.delete_video(VIDEO_ID) is True
    assert not library.contains(VIDEO_ID)
    assert library.delete_video(VIDEO_ID) is False


def test_a_video_that_cannot_be_deleted_yet_stays_listed(
    library: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_video(library)
    (library.root / VIDEO_ID / "analysis.json").write_text("{}")
    unlink = os.unlink

    def unlink_unless_open(path: str, *args: object, **kwargs: object) -> None:
        # as on Windows while the video plays somewhere: an open file cannot be deleted
        if os.path.basename(path) == "video.mp4":
            raise PermissionError(13, "The file is being used by another process", path)
        unlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", unlink_unless_open)
    monkeypatch.setattr("music_trainer.services.library.DELETE_RETRY_SECONDS", 0)
    with pytest.raises(LibraryError):
        library.delete_video(VIDEO_ID)
    # still listed: the cleanup only finds listed videos to try again
    assert library.contains(VIDEO_ID)
    assert [video.video_id for video in library.list_videos()] == [VIDEO_ID]

    monkeypatch.undo()
    assert library.delete_video(VIDEO_ID) is True
    assert not (library.root / VIDEO_ID).exists()


def test_media_path_never_leaves_video_folder(library: Library) -> None:
    add_video(library)
    meta_file = library.root / VIDEO_ID / Library.METADATA_FILE
    tampered = library.get_video(VIDEO_ID).model_copy(update={"media_file": "../../secret.txt"})
    meta_file.write_text(tampered.model_dump_json())
    assert library.media_path(VIDEO_ID) is None


def test_invalid_ids_are_rejected(library: Library) -> None:
    with pytest.raises(InvalidVideoIdError):
        library.get_video("../outside!")
    with pytest.raises(InvalidVideoIdError):
        library.create_staging_dir("..")


@pytest.mark.parametrize("grid", ["0123456789ABCDEF", "0123456789abcde", "0123456789abcdef\n"])
def test_invalid_grid_keys_are_rejected(grid: str) -> None:
    assert require_grid_key("0123456789abcdef") == "0123456789abcdef"
    with pytest.raises(ValueError, match="Invalid beat grid key"):
        require_grid_key(grid)  # it becomes part of a file name


def test_clear_staging(library: Library) -> None:
    library.create_staging_dir(VIDEO_ID)
    library.clear_staging()
    assert not (library.root / Library.STAGING_DIR).exists()


def test_beat_analysis_roundtrip(library: Library) -> None:
    add_video(library)
    assert library.read_beat_analysis(VIDEO_ID) is None
    analysis = BeatAnalysis(
        bpm=120.0, beats_per_bar=4, beats=[0.5, 1.0], downbeats=[0.5], analyzer="test"
    )
    library.write_beat_analysis(VIDEO_ID, analysis)
    assert library.read_beat_analysis(VIDEO_ID) == analysis
    assert (library.root / VIDEO_ID / "analysis.json").is_file()
    assert not (library.root / VIDEO_ID / "analysis.json.part").exists()


def test_beat_analysis_needs_the_video(library: Library) -> None:
    analysis = BeatAnalysis(bpm=None, beats_per_bar=None, beats=[], downbeats=[], analyzer="t")
    with pytest.raises(VideoNotInLibraryError):
        library.write_beat_analysis(VIDEO_ID, analysis)


def test_beat_activations_roundtrip(library: Library) -> None:
    add_video(library)
    assert library.read_beat_activations(VIDEO_ID) is None
    beat = np.linspace(-8, 4, 500, dtype=np.float32)
    activations = BeatActivations(beat=beat, downbeat=-beat, fps=50.0, model="beat_this:final0")
    library.write_beat_activations(VIDEO_ID, activations)
    loaded = library.read_beat_activations(VIDEO_ID)
    assert loaded is not None
    assert loaded.model == "beat_this:final0"
    assert loaded.fps == 50.0
    assert np.allclose(loaded.beat, beat, atol=0.01)
    assert np.allclose(loaded.downbeat, -beat, atol=0.01)
    assert not (library.root / VIDEO_ID / "beat_activations.npz.part").exists()


def test_beat_activations_need_the_video(library: Library) -> None:
    activations = BeatActivations(beat=np.zeros(3), downbeat=np.zeros(3), fps=50.0, model="m")
    with pytest.raises(VideoNotInLibraryError):
        library.write_beat_activations(VIDEO_ID, activations)


def test_unreadable_beat_activations_are_ignored(library: Library) -> None:
    add_video(library)
    (library.root / VIDEO_ID / "beat_activations.npz").write_bytes(b"not a zip")
    assert library.read_beat_activations(VIDEO_ID) is None


def test_unreadable_beat_analysis_is_ignored(library: Library) -> None:
    add_video(library)
    (library.root / VIDEO_ID / "analysis.json").write_text("{broken")
    assert library.read_beat_analysis(VIDEO_ID) is None


def test_mixer_rejects_odd_stem_names() -> None:
    with pytest.raises(ValueError):
        MixerSettings(muted=["../video"])


def test_preset_loop_must_end_after_it_starts() -> None:
    with pytest.raises(ValueError, match="end must be after start"):
        Preset(id="x", name="Bad", start=5, end=5)
    with pytest.raises(ValueError, match="both start and end"):
        Preset(id="x", name="Bad", start=5)
    assert Preset(id="x", name="Whole song").start is None
