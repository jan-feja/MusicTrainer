"""/api/library/{video_id}/transcriptions: the notes (and tabs) of a song's stems.

A transcription is one stem by one method, shared by everyone who has the song.
Exports put it on the user's own beat grid (their fixes), as Guitar Pro 5 or MIDI.
"""

import re
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import APIRouter, Body, HTTPException, Query, Response, status
from fastapi import Path as PathParameter

from music_trainer.api.dependencies import (
    BeatAnalysisDependency,
    LibraryDependency,
    OptionalUser,
    TranscriptionDependency,
    VideoIdParameter,
    require_account_to_change,
)
from music_trainer.models import (
    STEM_NAME_PATTERN,
    TRANSCRIPTION_METHOD_PATTERN,
    TUNING_PATTERN,
    AnalysisStatus,
    BeatGridHints,
    TranscriptionOverview,
    TranscriptionState,
)
from music_trainer.services.beat_analysis import BeatsNotDetectedError
from music_trainer.services.beats import NO_HINTS
from music_trainer.services.library import VideoNotInLibraryError
from music_trainer.services.notation import NotationError, write_gp5, write_midi
from music_trainer.services.transcription_jobs import TranscriptionUnavailableError

router = APIRouter(prefix="/api/library", tags=["transcriptions"])

SourceParameter = Annotated[
    str, PathParameter(pattern=STEM_NAME_PATTERN, description="The stem, e.g. 'guitar'")
]
MethodParameter = Annotated[
    str,
    PathParameter(pattern=TRANSCRIPTION_METHOD_PATTERN, description="e.g. 'guitab', 'basic-pitch'"),
]

TuningQuery = Annotated[
    str,
    Query(
        pattern=TUNING_PATTERN,
        description="How the guitar or bass is tuned (ids in the overview's `tunings`); "
        "other stems ignore it",
    ),
]

_EXPORTS = {
    "gp5": ("application/octet-stream", "gp5"),
    "midi": ("audio/midi", "mid"),
}


@router.get("/{video_id}/transcriptions", response_model=TranscriptionOverview)
def get_overview(
    video_id: VideoIdParameter, transcription: TranscriptionDependency
) -> TranscriptionOverview:
    """The transcription methods (and whether they can run here) and the video's results."""
    try:
        return transcription.overview(video_id)
    except VideoNotInLibraryError as error:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(error)) from error


@router.get("/{video_id}/transcriptions/{source}/{method}", response_model=TranscriptionState)
def get_transcription(
    video_id: VideoIdParameter,
    source: SourceParameter,
    method: MethodParameter,
    transcription: TranscriptionDependency,
    tuning: TuningQuery = "standard",
) -> TranscriptionState:
    """State of one transcription; contains the notes once it is `completed`."""
    try:
        return transcription.get_state(video_id, source, method, tuning)
    except VideoNotInLibraryError as error:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(error)) from error
    except TranscriptionUnavailableError as error:
        raise HTTPException(status.HTTP_409_CONFLICT, str(error)) from error


@router.post(
    "/{video_id}/transcriptions/{source}/{method}",
    response_model=TranscriptionState,
    status_code=status.HTTP_202_ACCEPTED,
)
def start_transcription(
    video_id: VideoIdParameter,
    source: SourceParameter,
    method: MethodParameter,
    transcription: TranscriptionDependency,
    user: OptionalUser,
    force: Annotated[bool, Query(description="Transcribe again even if it was done")] = False,
    tuning: TuningQuery = "standard",
) -> TranscriptionState:
    """Transcribe the stem with the method (in the background; poll GET).

    409 when the song has no such stem yet or the method cannot run here.
    `force` needs an account (the notes are shared by everyone who has the song).
    """
    if force:
        require_account_to_change(user, "transcribe the stem again")
    try:
        return transcription.start(video_id, source, method, force=force, tuning=tuning)
    except VideoNotInLibraryError as error:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(error)) from error
    except TranscriptionUnavailableError as error:
        raise HTTPException(status.HTTP_409_CONFLICT, str(error)) from error


@router.post("/{video_id}/transcriptions/{source}/{method}/export")
def export_transcription(
    video_id: VideoIdParameter,
    source: SourceParameter,
    method: MethodParameter,
    transcription: TranscriptionDependency,
    beats: BeatAnalysisDependency,
    library: LibraryDependency,
    format: Annotated[Literal["gp5", "midi"], Query(description="File format")] = "gp5",
    tuning: TuningQuery = "standard",
    min_confidence: Annotated[
        float,
        Query(
            alias="minConfidence",
            ge=0,
            le=1,
            description="Leave out the notes the model was less sure of than this",
        ),
    ] = 0.0,
    hints: Annotated[
        BeatGridHints | None, Body(description="The user's beat grid fixes; default: none")
    ] = None,
) -> Response:
    """The transcription as a Guitar Pro 5 or MIDI file, its bars on the user's beat grid.

    409 until the transcription is done or while the beats are not detected.
    """
    try:
        state = transcription.get_state(video_id, source, method, tuning)
        if state.status is not AnalysisStatus.COMPLETED or state.transcription is None:
            raise HTTPException(status.HTTP_409_CONFLICT, "The stem is not transcribed yet")
        notes = [n for n in state.transcription.notes if n.confidence >= min_confidence]
        sure = state.transcription.model_copy(update={"notes": notes})
        grid = beats.grid(video_id, hints or NO_HINTS)
        video = library.get_video(video_id)
        title = video.title if video else video_id
        writer = write_gp5 if format == "gp5" else write_midi
        data = writer(sure, grid.beats, grid.downbeats, title)
    except VideoNotInLibraryError as error:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(error)) from error
    except BeatsNotDetectedError as error:
        raise HTTPException(status.HTTP_409_CONFLICT, f"{error}; the score needs them") from error
    except (NotationError, TranscriptionUnavailableError) as error:
        raise HTTPException(status.HTTP_409_CONFLICT, str(error)) from error
    media_type, extension = _EXPORTS[format]
    name = f"{_file_name(title)} - {source}.{extension}"
    return Response(
        content=data,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{_ascii(name)}"; '
            f"filename*=UTF-8''{quote(name)}"
        },
    )


def _file_name(title: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", title).strip()
    return re.sub(r"\s+", " ", cleaned)[:80] or "song"


def _ascii(name: str) -> str:
    return name.encode("ascii", "replace").decode().replace("?", "_")
