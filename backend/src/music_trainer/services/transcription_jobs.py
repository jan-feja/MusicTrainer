"""Transcribes stems in the background, one at a time.

A job is one stem of one song by one method. The result is stored with the song
(Library.write_transcription) and shared by everyone who has it; separating the
song again deletes it, since it was made from the old stems.
"""

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from music_trainer.models import (
    AnalysisStatus,
    TranscriptionOverview,
    TranscriptionResultInfo,
    TranscriptionState,
)
from music_trainer.services.audio import AudioDecodeError
from music_trainer.services.library import Library, VideoNotInLibraryError
from music_trainer.services.transcription import (
    DEFAULT_METHODS,
    METHODS,
    NOT_TRANSCRIBED_STEMS,
    Transcriber,
    TranscriptionError,
    TranscriptionRequest,
    available_methods,
    instrument_of,
)
from music_trainer.video_ids import require_valid_video_id

logger = logging.getLogger(__name__)


class TranscriptionUnavailableError(Exception):
    """The stem or the method is not there (no stems yet, unknown or uninstalled method, ...)."""


@dataclass
class _Job:
    video_id: str
    source: str
    method: str
    status: AnalysisStatus = AnalysisStatus.QUEUED
    progress: float | None = None
    error: str | None = None
    cancelled: bool = False


class TranscriptionManager:
    """Starts transcriptions and reports their state; results go to the Library."""

    def __init__(self, transcriber: Transcriber, library: Library) -> None:
        self._transcriber = transcriber
        self._library = library
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="transcription")
        self._jobs: dict[tuple[str, str, str], _Job] = {}
        self._queue: list[_Job] = []
        self._running: _Job | None = None
        self._lock = threading.Lock()

    def overview(self, video_id: str) -> TranscriptionOverview:
        """The methods, and the transcriptions of the video that exist or run."""
        self._require_video(video_id)
        results = {
            (source, method): AnalysisStatus.COMPLETED
            for source, method in self._library.list_transcriptions(video_id)
        }
        with self._lock:
            for (vid, source, method), job in self._jobs.items():
                if vid == video_id and job.status is not AnalysisStatus.COMPLETED:
                    results[(source, method)] = job.status
        return TranscriptionOverview(
            methods=available_methods(),
            defaults=DEFAULT_METHODS,
            results=[
                TranscriptionResultInfo(source=source, method=method, status=status)
                for (source, method), status in sorted(results.items())
            ],
        )

    def start(
        self, video_id: str, source: str, method: str, force: bool = False
    ) -> TranscriptionState:
        """Transcribe the stem `source` with `method` unless that is running or done."""
        self._require_video(video_id)
        self._require_possible(video_id, source, method)
        key = (video_id, source, method)
        with self._lock:
            job = self._jobs.get(key)
            if job is not None and job.status.is_active:
                return self._state_of(job)
            if not force:
                done = self._library.read_transcription(video_id, source, method)
                if done is not None:
                    return TranscriptionState(
                        video_id=video_id,
                        source=source,
                        method=method,
                        status=AnalysisStatus.COMPLETED,
                        transcription=done,
                    )
            job = _Job(video_id, source, method)
            self._jobs[key] = job
            self._queue.append(job)
            self._executor.submit(self._run_next)
            return self._state_of(job)

    def get_state(self, video_id: str, source: str, method: str) -> TranscriptionState:
        self._require_video(video_id)
        with self._lock:
            job = self._jobs.get((video_id, source, method))
            if job is not None and job.status is not AnalysisStatus.COMPLETED:
                return self._state_of(job)
        done = self._library.read_transcription(video_id, source, method)
        if done is not None:
            return TranscriptionState(
                video_id=video_id,
                source=source,
                method=method,
                status=AnalysisStatus.COMPLETED,
                transcription=done,
            )
        return TranscriptionState(
            video_id=video_id, source=source, method=method, status=AnalysisStatus.NOT_STARTED
        )

    def forget(self, video_id: str) -> None:
        """Drop the video's jobs, stopping the one that runs, e.g. after the video was deleted."""
        with self._lock:
            for key in [k for k in self._jobs if k[0] == video_id]:
                job = self._jobs.pop(key)
                job.cancelled = True
                if job in self._queue:
                    self._queue.remove(job)
                if job is self._running:
                    self._transcriber.stop()

    def shutdown(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)
        self._transcriber.stop()

    def _require_possible(self, video_id: str, source: str, method: str) -> None:
        spec = METHODS.get(method)
        if spec is None:
            raise TranscriptionUnavailableError(f"Unknown transcription method {method}")
        info = next(m for m in available_methods() if m.id == method)
        if not info.available:
            raise TranscriptionUnavailableError(
                f"{spec.name} is not available: {info.unavailable_reason}"
            )
        if source in NOT_TRANSCRIBED_STEMS:
            raise TranscriptionUnavailableError(f"{source} has no pitched notes to transcribe")
        if instrument_of(source) not in spec.instruments:
            raise TranscriptionUnavailableError(f"{spec.name} does not transcribe {source}")
        if self._library.stem_path(video_id, source) is None:
            raise TranscriptionUnavailableError(
                f"The song has no {source} stem yet; transcription needs the stems"
            )

    def _run_next(self) -> None:
        with self._lock:
            if not self._queue:  # its job was dropped
                return
            job = self._queue.pop(0)
            self._running = job
            job.status = AnalysisStatus.ANALYZING
            job.progress = 0.0
        try:
            stems = self._library.read_stems(job.video_id)
            stem_path = self._library.stem_path(job.video_id, job.source)
            if stems is None or stem_path is None:
                raise TranscriptionError(f"The {job.source} stem is gone")
            audio = stem_path
            if METHODS[job.method].from_mix:
                audio = self._library.media_path(job.video_id)
                if audio is None:
                    raise VideoNotInLibraryError(job.video_id)
            transcription = self._transcriber.transcribe(
                TranscriptionRequest(audio_path=audio, method=job.method, source=job.source),
                lambda progress: self._update(job, progress=progress),
            )
            transcription = transcription.model_copy(
                update={"source": job.source, "stems_model": stems.model}
            )
            with self._lock:
                if job.cancelled:
                    return
            self._library.write_transcription(job.video_id, job.method, transcription)
        except (TranscriptionError, AudioDecodeError, VideoNotInLibraryError, OSError) as error:
            self._fail(job, str(error))
        except Exception:
            logger.exception("Transcription of %s/%s failed unexpectedly", job.video_id, job.source)
            self._fail(job, "Unexpected error during transcription; see the server log.")
        else:
            logger.info(
                "Transcribed %s of %s with %s: %d notes",
                job.source,
                job.video_id,
                job.method,
                len(transcription.notes),
            )
            self._update(job, status=AnalysisStatus.COMPLETED, progress=1.0)
        finally:
            with self._lock:
                self._running = None

    def _fail(self, job: _Job, error: str) -> None:
        if not job.cancelled:
            logger.warning("Transcription of %s/%s failed: %s", job.video_id, job.source, error)
        self._update(job, status=AnalysisStatus.FAILED, error=error)

    def _require_video(self, video_id: str) -> None:
        if not self._library.contains(require_valid_video_id(video_id)):
            raise VideoNotInLibraryError(video_id)

    def _state_of(self, job: _Job) -> TranscriptionState:
        """Call with the lock held."""
        position = None
        if job in self._queue:
            position = self._queue.index(job) + (1 if self._running is not None else 0)
        return TranscriptionState(
            video_id=job.video_id,
            source=job.source,
            method=job.method,
            status=job.status,
            progress=job.progress,
            queue_position=position,
            error=job.error,
        )

    def _update(self, job: _Job, **changes: object) -> None:
        with self._lock:
            for name, value in changes.items():
                setattr(job, name, value)
