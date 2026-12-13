"""The GPU worker: one process that turns queued jobs into transcripts.

The GPU thread transcribes one job at a time and hands the finished
transcription to the CPU thread, which labels speakers and stores the result.
That way diarisation of job N overlaps transcription of job N+1. Audio is
deleted as soon as the segments are stored, and also on failure and on
cancellation.

Run it with ``python -m server.worker``; ``--once`` processes at most one job.
"""

from __future__ import annotations

import argparse
import logging
import queue as threading_queue
import shutil
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from app.core.errors import Cancelled

from . import overflow, uploads
from . import queue as job_queue
from .config import Config, configure_temp, load_config
from .groq import GroqCancelled, GroqClient

logger = logging.getLogger("myna.worker")

TRANSCRIBE_SHARE = 0.7
DIARIZE_SHARE = 0.3
OTHER_SPEAKERS = "Other speakers"
RESTARTED_MESSAGE = "worker restarted"
CPU_FALLBACK_MESSAGE = (
    "CUDA was not available; the transcript was produced on the CPU."
)
DIARIZATION_FAILED_MESSAGE = (
    "Speaker labels are missing because speaker identification failed."
)
GROQ_NOTE = "Transcribed by Groq (hosted)"
GROQ_FALLBACK_MESSAGE = (
    "Groq could not transcribe this audio, so it will run on the GPU."
)


@dataclass
class Transcription:
    """A finished GPU pass waiting for the CPU stage."""

    job: dict[str, Any]
    audio: Path
    result: Any
    device_used: str
    notes: list[str] = field(default_factory=list)


def transcribe_options(job: Mapping[str, Any]):
    """The desktop transcriber settings the hosted worker always uses."""

    from app.core.transcriber import TranscribeOptions

    language = job.get("language") or ""
    if language == "auto":
        language = ""
    return TranscribeOptions(
        model=str(job["model"]),
        device="cuda",
        compute_type="int8_float16",
        language=str(language),
        task="transcribe",
        beam_size=5,
        vad_filter=True,
    )


def segment_rows(segments: Iterable[Any]) -> list[dict[str, Any]]:
    """Turn desktop segments into the rows ``queue.finish_job`` stores."""

    rows = []
    for index, segment in enumerate(segments):
        rows.append(
            {
                "idx": index,
                "start": float(segment.start),
                "end": float(segment.end),
                "text": segment.text,
                "speaker": segment.speaker or None,
                "words_json": [
                    {
                        "start": float(word.start),
                        "end": float(word.end),
                        "text": word.text,
                    }
                    for word in segment.words
                ],
            }
        )
    return rows


def upload_id_from_filename(name: str) -> str | None:
    """The upload id a leftover incoming file belongs to, if it has one."""

    if name.endswith(uploads.AUDIO_SUFFIX):
        return name[: -len(uploads.AUDIO_SUFFIX)] or None
    if uploads.TEMP_INFIX in name:
        return name.split(uploads.TEMP_INFIX, 1)[0] or None
    return None


def fold_small_speakers(
    turns: Iterable[Any], audio_seconds: float, min_share: float
) -> list:
    """Fold labels below a share of the recording into ``Other speakers``.

    The remaining labels are renumbered ``Speaker 1..n`` in order of first
    appearance, so a tiny label disappearing leaves no gap in the numbering.
    """

    turns = list(turns)
    if not turns:
        return []
    from app.core.diarization import SpeakerTurn

    speaking: dict[str, float] = {}
    first_seen: dict[str, float] = {}
    for turn in turns:
        speaking[turn.speaker] = speaking.get(turn.speaker, 0.0) + (
            turn.end - turn.start
        )
        first_seen.setdefault(turn.speaker, turn.start)

    span = float(audio_seconds or 0.0)
    if span <= 0:
        span = max((turn.end for turn in turns), default=0.0)
    cutoff = span * float(min_share)
    small = {name for name, seconds in speaking.items() if seconds < cutoff}
    ordered = sorted(
        (name for name in speaking if name not in small),
        key=lambda name: first_seen[name],
    )
    names = {name: f"Speaker {index + 1}" for index, name in enumerate(ordered)}
    return [
        SpeakerTurn(
            start=turn.start,
            end=turn.end,
            speaker=names.get(turn.speaker, OTHER_SPEAKERS),
        )
        for turn in turns
    ]


class Worker:
    """One GPU model, two pipelined stages, started and stopped once."""

    def __init__(
        self,
        config: Config,
        transcriber=None,
        diarize: Callable[..., list[Any]] | None = None,
        apply_speakers: Callable[..., list[Any]] | None = None,
        groq_client=None,
    ) -> None:
        self.config = config
        self._transcriber = transcriber
        self._diarize = diarize
        self._apply_speakers = apply_speakers
        self._groq = groq_client
        self._overflow_active = False
        self._overflow_checked = False
        self._producers = 1
        self._stage_lock = threading.Lock()
        self._stage: threading_queue.Queue = threading_queue.Queue(maxsize=1)
        self._stop = threading.Event()
        self._loaded: tuple[str, str, str] | None = None
        self._fatal: BaseException | None = None
        self._once = False
        self._gpu = threading.Thread(
            target=self._gpu_loop, name="myna-gpu", daemon=True
        )
        self._cpu = threading.Thread(
            target=self._cpu_loop, name="myna-cpu", daemon=True
        )
        self._overflow = threading.Thread(
            target=self._overflow_loop, name="myna-overflow", daemon=True
        )

    @property
    def transcriber(self):
        if self._transcriber is None:
            from app.core.transcriber import Transcriber

            self._transcriber = Transcriber()
        return self._transcriber

    def run(self, once: bool = False) -> int:
        """Run until both stages finish; 0, or 1 if a stage died unexpectedly."""

        self.startup()
        self._once = once
        self._gpu.start()
        if self._overflow_active:
            self._overflow.start()
        self._cpu.start()
        self._gpu.join()
        if self._overflow_active:
            self._overflow.join()
        self._cpu.join()
        return 1 if self._fatal is not None else 0

    def start(self) -> None:
        """Start the stages without blocking (used by tests and the server)."""

        self.startup()
        self._gpu.start()
        if self._overflow_active:
            self._overflow.start()
        self._cpu.start()

    def stop(self) -> None:
        self._stop.set()

    def join(self) -> None:
        self._gpu.join()
        if self._overflow_active:
            self._overflow.join()
        self._cpu.join()

    def startup(self) -> None:
        """Recover a crashed run and delete audio nothing is waiting for."""

        self.config.ensure_dirs()
        self._prepare_overflow()
        self._producers = 2 if self._overflow_active else 1
        running = job_queue.running_jobs()
        if running:
            logger.info(
                "Recovering %d job(s) left running. This assumes no other"
                " worker is using this database.",
                len(running),
            )
        for job in running:
            job_id = str(job["id"])
            audio = job_queue.audio_path(job_id)
            exists = audio is not None and audio.is_file()
            if job.get("cancel_requested"):
                logger.info(
                    "Cancelling job %s: the user cancelled it before the crash.",
                    job_id,
                )
                job_queue.cancel_running_job(job_id)
                if exists:
                    self._delete_audio(job_id)
                continue
            if exists and int(job.get("attempts") or 0) < 1:
                job_queue.requeue_job(job_id)
                logger.info("Re-queued job %s after a worker restart.", job_id)
                continue
            logger.warning("Failing job %s: the worker restarted.", job_id)
            job_queue.fail_job(job_id, RESTARTED_MESSAGE)
            if exists:
                self._delete_audio(job_id)
        removed = self.sweep_orphans()
        if removed:
            logger.info("Removed %d orphaned file(s) from incoming.", removed)
        swept = self.sweep_overflow_temps()
        if swept:
            logger.info(
                "Removed %d leftover overflow folder(s) from tmp.", swept
            )

    def _prepare_overflow(self) -> None:
        """Decide once whether the overflow stage can run on this machine.

        The settings and the key are read once per worker process; restart the
        worker after changing either.
        """

        if self._overflow_checked:
            return
        self._overflow_checked = True
        if not self.config.overflow_enabled:
            return
        if self.config.overflow_provider != "groq":
            logger.warning(
                "Overflow provider %s is not supported; overflow is off.",
                self.config.overflow_provider,
            )
            return
        if self._groq is not None:
            self._overflow_active = True
            return
        key = overflow.read_api_key(self.config.data_dir)
        if not key:
            logger.warning(overflow.MISSING_KEY_WARNING)
            return
        self._groq = GroqClient(key, model=self.config.overflow_model)
        self._overflow_active = True

    def sweep_overflow_temps(self) -> int:
        """Delete crash-leftover overflow work directories under tmp."""

        base = self.config.tmp_dir
        base.mkdir(parents=True, exist_ok=True)
        resolved = base.resolve()
        removed = 0
        for entry in base.iterdir():
            try:
                if not entry.name.startswith(overflow.TEMP_PREFIX):
                    continue
                if entry.is_symlink() or not entry.is_dir():
                    continue
                entry.resolve().relative_to(resolved)
            except (OSError, ValueError):
                continue
            shutil.rmtree(entry, ignore_errors=True)
            if not entry.exists():
                removed += 1
        return removed

    def sweep_orphans(self) -> int:
        """Delete files in incoming that no waiting job or upload owns."""

        incoming = self.config.incoming_dir
        incoming.mkdir(parents=True, exist_ok=True)
        keep = job_queue.referenced_upload_ids()
        base = incoming.resolve()
        removed = 0
        for entry in incoming.iterdir():
            try:
                if not entry.is_file():
                    continue
                entry.resolve().relative_to(base)
            except (OSError, ValueError):
                continue
            upload_id = upload_id_from_filename(entry.name)
            if upload_id is not None and upload_id in keep:
                continue
            if uploads.unlink(entry):
                removed += 1
        return removed

    def _gpu_loop(self) -> None:
        try:
            while not self._stop.is_set():
                job = job_queue.claim_next_job(
                    overflow_after_minutes=(
                        self.config.overflow_wait_minutes
                        if self._overflow_active
                        else None
                    )
                )
                if job is None:
                    if self._once:
                        break
                    self._stop.wait(1.0)
                    continue
                prepared = self._transcribe(job)
                if prepared is not None:
                    self._stage.put(prepared)
                if self._once:
                    break
        except Exception as exc:
            self._fatal = exc
            logger.exception("The GPU stage stopped unexpectedly.")
        finally:
            self._stage_finished()

    def _stage_finished(self) -> None:
        """Let the CPU stage stop once every producer has stopped."""

        with self._stage_lock:
            self._producers -= 1
            last = self._producers <= 0
        if last:
            self._stage.put(None)

    def _transcribe(self, job: Mapping[str, Any]) -> Transcription | None:
        job_id = str(job["id"])
        audio = job_queue.audio_path(job_id)
        if job_queue.is_cancel_requested(job_id):
            self._cancel(job_id, audio)
            return None
        if audio is None or not audio.is_file():
            logger.warning("Failing job %s: its audio is missing.", job_id)
            self._fail(job_id, "the audio file is missing")
            return None

        options = transcribe_options(job)
        if self._loaded is not None:
            if self._loaded[0] == options.model:
                # Reuse whatever the previous load settled on. On a host where
                # CUDA failed that is the CPU, not a fresh CUDA attempt.
                options.device = self._loaded[1]
                options.compute_type = self._loaded[2]
            else:
                self.transcriber.unload()
                self._loaded = None
        try:
            device_used, compute_type = self.transcriber.load(
                options,
                log=self._log,
                on_download=lambda fraction, message: job_queue.update_progress(
                    job_id,
                    TRANSCRIBE_SHARE / 10 * fraction,
                    message or "Downloading the model",
                ),
                should_cancel=lambda: job_queue.is_cancel_requested(job_id),
            )
            self._loaded = (options.model, device_used, compute_type)
            # transcribe() loads again internally; handing it the effective
            # device and compute type makes that a no-op instead of a rebuild.
            options.device = device_used
            options.compute_type = compute_type
            result = self.transcriber.transcribe(
                audio,
                options,
                on_progress=lambda fraction: job_queue.update_progress(
                    job_id, TRANSCRIBE_SHARE * fraction, "Transcribing"
                ),
                should_cancel=lambda: job_queue.is_cancel_requested(job_id),
                log=self._log,
            )
        except Cancelled:
            self._cancel(job_id, audio)
            return None
        except Exception as exc:
            logger.exception("Job %s failed during transcription.", job_id)
            message = f"transcription failed: {type(exc).__name__}"
            if int(job.get("overflow_attempted") or 0):
                message = f"{GROQ_FALLBACK_MESSAGE} {message}"
            self._fail(job_id, message, audio)
            return None

        notes = []
        if int(job.get("overflow_attempted") or 0):
            notes.append(GROQ_FALLBACK_MESSAGE)
        if device_used != "cuda":
            notes.append(CPU_FALLBACK_MESSAGE)
            logger.warning(
                "Job %s ran on %s because CUDA was unavailable.",
                job_id,
                device_used,
            )
        return Transcription(
            job=dict(job),
            audio=audio,
            result=result,
            device_used=device_used,
            notes=notes,
        )

    def _overflow_loop(self) -> None:
        try:
            while not self._stop.is_set():
                job = job_queue.claim_next_job(
                    overflow=True,
                    overflow_after_minutes=self.config.overflow_wait_minutes,
                )
                if job is None:
                    if self._once:
                        break
                    self._stop.wait(1.0)
                    continue
                prepared = self._overflow_transcribe(job)
                if prepared is not None:
                    self._stage.put(prepared)
                if self._once:
                    break
        except Exception as exc:
            self._fatal = exc
            logger.exception("The overflow stage stopped unexpectedly.")
        finally:
            self._stage_finished()

    def _overflow_transcribe(self, job: Mapping[str, Any]) -> Transcription | None:
        job_id = str(job["id"])
        audio = job_queue.audio_path(job_id)
        if job_queue.is_cancel_requested(job_id):
            self._cancel(job_id, audio)
            return None
        if audio is None or not audio.is_file():
            logger.warning("Failing job %s: its audio is missing.", job_id)
            self._fail(job_id, "the audio file is missing")
            return None

        language = job.get("language") or ""
        if language == "auto":
            language = ""
        job_queue.update_progress(
            job_id, 0.05, "Sending this audio to Groq (hosted)"
        )
        try:
            result = overflow.transcribe(
                audio,
                client=self._groq,
                language=str(language) or None,
                max_upload_bytes=self.config.overflow_max_upload_bytes,
                tmp_dir=self.config.tmp_dir,
                should_cancel=lambda: job_queue.is_cancel_requested(job_id),
                on_progress=lambda fraction: job_queue.update_progress(
                    job_id,
                    TRANSCRIBE_SHARE * fraction,
                    "Transcribing with Groq (hosted)",
                ),
            )
        except GroqCancelled:
            self._cancel(job_id, audio)
            return None
        except Exception as exc:
            logger.warning(
                "Groq overflow failed for job %s (%s); falling back to"
                " the GPU.",
                job_id,
                type(exc).__name__,
            )
            job_queue.requeue_for_gpu(job_id, GROQ_FALLBACK_MESSAGE)
            return None
        if job_queue.is_cancel_requested(job_id):
            self._cancel(job_id, audio)
            return None
        return Transcription(
            job=dict(job),
            audio=audio,
            result=result,
            device_used="groq",
            notes=[GROQ_NOTE],
        )

    def _log(self, message: str) -> None:
        logger.info("%s", message)

    def _finish(self, item: Transcription) -> None:
        job = item.job
        job_id = str(job["id"])
        result = item.result
        segments = list(result.segments)
        notes = list(item.notes)

        if job_queue.is_cancel_requested(job_id):
            self._cancel(job_id, item.audio)
            return
        expected = int(job.get("expected_speakers") or 0)
        job_queue.update_progress(
            job_id, TRANSCRIBE_SHARE, "Identifying speakers"
        )
        before = [segment.speaker for segment in segments]
        try:
            turns = self._diarize_call(item.audio, expected, job_id)
            if turns and expected == 0:
                turns = fold_small_speakers(
                    turns, result.duration, self.config.min_speaker_share
                )
            if turns:
                segments = self._apply(segments, turns)
        except Cancelled:
            self._cancel(job_id, item.audio)
            return
        except Exception as exc:
            logger.warning(
                "Speaker identification failed for job %s (%s); keeping the"
                " transcript without labels.",
                job_id,
                type(exc).__name__,
            )
            for segment, speaker in zip(segments, before):
                segment.speaker = speaker
            notes.append(DIARIZATION_FAILED_MESSAGE)
        if job_queue.is_cancel_requested(job_id):
            self._cancel(job_id, item.audio)
            return
        message = "\n".join(notes) if notes else None
        stored = job_queue.finish_job(
            job_id,
            segment_rows(segments),
            result.language,
            result.duration,
            item.device_used,
            message=message,
        )
        if not stored:
            logger.info(
                "Job %s was no longer running when it finished; output discarded.",
                job_id,
            )
        self._delete_audio(job_id, item.audio)

    def _diarize_call(self, audio: Path, expected: int, job_id: str):
        diarize = self._diarize
        if diarize is None:
            from app.core.diarization import diarize as default_diarize

            diarize = default_diarize
        return diarize(
            audio,
            expected_speakers=expected,
            threshold=self.config.speaker_threshold,
            on_progress=lambda fraction: job_queue.update_progress(
                job_id,
                TRANSCRIBE_SHARE + DIARIZE_SHARE * fraction,
                "Identifying speakers",
            ),
            should_cancel=lambda: job_queue.is_cancel_requested(job_id),
            log=self._log,
        )

    def _apply(self, segments, turns):
        apply = self._apply_speakers
        if apply is None:
            from app.core.diarization import apply_speakers

            apply = apply_speakers
        return apply(segments, turns)

    def _cpu_loop(self) -> None:
        while True:
            item = self._stage.get()
            if item is None:
                break
            job_id = str(item.job["id"])
            try:
                self._finish(item)
            except Cancelled:
                self._cancel(job_id, item.audio)
            except Exception:
                logger.exception("Job %s failed while finishing.", job_id)
                self._fail(
                    job_id, "the job failed while storing its transcript", item.audio
                )

    def _fail(
        self, job_id: str, message: str, path: Path | None = None
    ) -> None:
        job_queue.fail_job(job_id, message)
        self._delete_audio(job_id, path)

    def _cancel(self, job_id: str, path: Path | None = None) -> None:
        job_queue.cancel_running_job(job_id)
        self._delete_audio(job_id, path)

    def _delete_audio(self, job_id: str, path: Path | None = None) -> None:
        target = path if path is not None else job_queue.audio_path(job_id)
        if target is None:
            return
        if uploads.unlink(target):
            job_queue.mark_audio_deleted(job_id)


def setup_logging(config: Config, level: str = "INFO") -> None:
    """Log to stdout and ``data\\hosted\\worker.log``; never log transcripts."""

    config.ensure_dirs()
    formatter = logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    for handler in list(root.handlers):
        root.removeHandler(handler)
    stream = logging.StreamHandler()
    stream.setFormatter(formatter)
    file_handler = logging.FileHandler(config.worker_log_path, encoding="utf-8")
    file_handler.setFormatter(formatter)
    root.addHandler(stream)
    root.addHandler(file_handler)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m server.worker",
        description="Transcribe queued Myna jobs on the GPU.",
    )
    parser.add_argument(
        "--once", action="store_true", help="process at most one job and exit"
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"),
        help="logging level (default: INFO)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    config = load_config()
    configure_temp(config)
    setup_logging(config, args.log_level)
    worker = Worker(config)
    logger.info(
        "Myna worker starting%s.", " (one job)" if args.once else ""
    )
    exit_code = 0
    try:
        exit_code = worker.run(once=args.once)
    except KeyboardInterrupt:
        worker.stop()
        worker.join()
        return 130
    finally:
        logger.info("Myna worker stopped.")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
