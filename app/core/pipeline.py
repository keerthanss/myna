"""Background worker that runs transcription for a queue."""

from __future__ import annotations

import traceback
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import QObject, Signal, Slot

from . import diarization, subtitles, whisper_models
from .model_cache import clear_stale_locks
from .paths import free_space_gb, models_root, whisper_models_dir
from .transcriber import Cancelled, TranscribeOptions, Transcriber


@dataclass
class JobSettings:
    transcribe: TranscribeOptions = field(default_factory=TranscribeOptions)
    output_dir: Path | None = None       # None means "next to the video"
    write_srt: bool = True
    write_vtt: bool = False
    write_txt: bool = False

    # Speaker diarisation
    diarize: bool = False
    expected_speakers: int = 0           # 0 = detect automatically
    diarization_threshold: float = 0.5
    overwrite: bool = True


class PipelineWorker(QObject):
    """Lives on its own QThread; the UI only ever touches it through signals."""

    log = Signal(str)
    file_started = Signal(int, str)          # index, name
    file_progress = Signal(int, float, str)  # index, 0..1, stage label
    file_finished = Signal(int, bool, str)   # index, ok, message
    overall_progress = Signal(float)
    outputs_ready = Signal(int, list)        # index, list of written paths
    finished = Signal()

    def __init__(self, files: list[Path], settings: JobSettings) -> None:
        super().__init__()
        self._files = files
        self._settings = settings
        self._cancel = False
        self._transcriber = Transcriber()

    @Slot()
    def cancel(self) -> None:
        """Ask the run to stop. Checked between segments and between files.

        A model that is part-way through loading cannot be interrupted, so a
        Stop pressed during "Loading model" takes effect once the load returns.
        Everything else aborts within a fraction of a second.
        """
        self._cancel = True
        self.log.emit("Stopping…")

    def _cancelled(self) -> bool:
        return self._cancel

    def _output_dir_for(self, media: Path) -> Path:
        target = self._settings.output_dir or media.parent
        target.mkdir(parents=True, exist_ok=True)
        return target

    def _preflight_disk_check(self) -> None:
        """Fail early and clearly rather than part-way through a 3 GB download."""
        needed = 0.0
        missing: list[str] = []

        choice = whisper_models.find_model(self._settings.transcribe.model)
        if choice is not None:
            if not whisper_models.is_downloaded(choice.key, whisper_models_dir()):
                needed += choice.download_gb
                missing.append(f"Whisper {choice.key} (~{choice.download_gb:.1f} GB)")

        if self._settings.diarize and not diarization.models_present():
            needed += diarization.TOTAL_DOWNLOAD_MB / 1024
            missing.append(
                f"speaker models (~{diarization.TOTAL_DOWNLOAD_MB} MB)"
            )

        if not missing:
            return

        root = models_root()
        free = free_space_gb(root)
        # Hugging Face stages the download before moving it into place, so leave
        # headroom rather than requiring exactly the model size.
        required = needed * 1.15
        self.log.emit(
            f"Need to download: {', '.join(missing)}. "
            f"{free:.1f} GB free in {root}."
        )
        if free < required:
            raise RuntimeError(
                f"Not enough disk space. Downloading {', '.join(missing)} needs about "
                f"{required:.1f} GB, but only {free:.1f} GB is free on the drive "
                f"holding {root}.\n\n"
                "Either free up space, choose a smaller model, or move the model "
                "folder to another drive with File > Change model folder."
            )

    @Slot()
    def run(self) -> None:
        total = len(self._files)
        try:
            try:
                # A previous force quit can leave lock files behind that would
                # otherwise make the next download hang at 0% forever.
                clear_stale_locks(whisper_models_dir(), log=self.log.emit)
                self._preflight_disk_check()
            except Exception as exc:
                self.log.emit(f"ERROR: {exc}")
                for index in range(total):
                    self.file_finished.emit(index, False, str(exc))
                return
            for index, media in enumerate(self._files):
                if self._cancel:
                    break
                self.file_started.emit(index, media.name)
                try:
                    written = self._process(index, media)
                    self.outputs_ready.emit(index, [str(p) for p in written])
                    self.file_finished.emit(index, True, "Done")
                except Cancelled:
                    self.log.emit("Stopped. Partial outputs were not written.")
                    self.file_finished.emit(index, False, "Stopped")
                    break
                except Exception as exc:  # surfaced in the UI, logged in full
                    self.log.emit(f"ERROR on {media.name}: {exc}")
                    self.log.emit(traceback.format_exc())
                    self.file_finished.emit(index, False, str(exc))
                self.overall_progress.emit((index + 1) / total)
        finally:
            self._transcriber.unload()
            self.finished.emit()

    def _stage_weights(self) -> dict[str, tuple[float, float]]:
        """Split the per-file progress bar between the stages that will run."""
        settings = self._settings
        costs = {"transcribe": 10.0}
        if settings.diarize:
            costs["diarize"] = 3.0

        total = sum(costs.values())
        spans: dict[str, tuple[float, float]] = {}
        cursor = 0.0
        for stage, cost in costs.items():
            share = cost / total
            spans[stage] = (cursor, share)
            cursor += share
        return spans

    def _process(self, index: int, media: Path) -> list[Path]:
        settings = self._settings
        out_dir = self._output_dir_for(media)
        stem = media.stem
        written: list[Path] = []
        spans = self._stage_weights()

        def report(stage: str, fraction: float, label: str) -> None:
            base, span = spans[stage]
            self.file_progress.emit(index, base + fraction * span, label)

        # ------------------------------------------------------ transcription
        report("transcribe", 0.0, "Loading model")
        result = self._transcriber.transcribe(
            media,
            settings.transcribe,
            on_progress=lambda p: report("transcribe", p, "Transcribing"),
            should_cancel=self._cancelled,
            log=self.log.emit,
            on_download=lambda fraction, text: self.file_progress.emit(
                index, 0.0, text
            ),
        )
        segments = result.segments
        self.log.emit(f"{media.name}: {len(segments)} segments transcribed.")

        # -------------------------------------------------------- diarisation
        if settings.diarize:
            # Whisper is unloaded first: diarisation runs on the CPU, so the
            # GPU would otherwise sit loaded for nothing.
            self._transcriber.unload()
            report("diarize", 0.0, "Identifying speakers")
            try:
                turns = diarization.diarize(
                    media,
                    expected_speakers=settings.expected_speakers,
                    threshold=settings.diarization_threshold,
                    on_progress=lambda p: report("diarize", p, "Identifying speakers"),
                    should_cancel=self._cancelled,
                    log=self.log.emit,
                )
                segments = diarization.apply_speakers(segments, turns)
            except Cancelled:
                raise
            except Exception as exc:
                self.log.emit(f"Speaker identification failed ({exc}). Continuing without it.")

        show_speakers = settings.diarize and any(s.speaker for s in segments)

        # ------------------------------------------------------ text outputs
        if settings.write_srt:
            written.append(
                self._write(
                    out_dir / f"{stem}.srt", subtitles.to_srt(segments, show_speakers)
                )
            )
        if settings.write_vtt:
            written.append(
                self._write(
                    out_dir / f"{stem}.vtt", subtitles.to_vtt(segments, show_speakers)
                )
            )
        if settings.write_txt:
            written.append(
                self._write(
                    out_dir / f"{stem}.txt", subtitles.to_text(segments, show_speakers)
                )
            )

        self.file_progress.emit(index, 1.0, "Done")
        return written

    def _write(self, path: Path, content: str) -> Path:
        if path.exists() and not self._settings.overwrite:
            counter = 2
            while True:
                candidate = path.with_name(f"{path.stem} ({counter}){path.suffix}")
                if not candidate.exists():
                    path = candidate
                    break
                counter += 1
        path.write_text(content, encoding="utf-8")
        return path
