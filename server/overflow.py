r"""Optional overflow to Groq's hosted Whisper API (SPEC §21).

Everything here is opt-in per job. The API key is read only from
``data\hosted\secrets.env``; it is never logged, returned, or stored in
``config.json``. Audio is re-encoded to 16 kHz mono with PyAV and, when the
encoded file is still above the upload cap, split at quiet points with a small
overlap. Stitching keeps absolute timestamps and drops the overlap so the
same words are never stored twice.
"""

from __future__ import annotations

import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import av
import numpy as np

from app.core.subtitles import Segment, Word

from .groq import GroqCancelled, GroqClient


SECRETS_FILE = "secrets.env"
API_KEY_NAME = "GROQ_API_KEY"
TEMP_PREFIX = "myna-overflow-"
SAMPLE_RATE = 16_000
SAMPLE_BYTES = 2
OVERLAP_SECONDS = 1.0
ENERGY_BLOCK_SECONDS = 0.1
SEARCH_SECONDS = 5.0
MIN_PIECE_SECONDS = 10.0
MAX_SPLIT_ATTEMPTS = 3
MISSING_KEY_WARNING = (
    "Overflow is enabled but GROQ_API_KEY is missing from"
    " data\\hosted\\secrets.env; overflow is off."
)

LANGUAGE_CODES = {
    "english": "en",
    "spanish": "es",
    "french": "fr",
    "german": "de",
    "italian": "it",
    "portuguese": "pt",
    "dutch": "nl",
    "polish": "pl",
    "russian": "ru",
    "ukrainian": "uk",
    "turkish": "tr",
    "arabic": "ar",
    "hindi": "hi",
    "chinese": "zh",
    "japanese": "ja",
    "korean": "ko",
    "swedish": "sv",
}


@dataclass
class AudioPiece:
    """One encoded upload: where it starts and where the next piece starts."""

    path: Path
    start: float
    join: float | None


@dataclass
class OverflowResult:
    segments: list[Segment]
    duration: float
    language: str | None


def secrets_path(data_dir: Path) -> Path:
    return Path(data_dir) / SECRETS_FILE


def read_api_key(data_dir: Path) -> str | None:
    """The Groq key from ``secrets.env``; None when the file or line is absent."""

    try:
        text = secrets_path(data_dir).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        name, separator, value = line.partition("=")
        if separator and name.strip() == API_KEY_NAME:
            value = value.strip()
            if (
                len(value) >= 2
                and value[0] == value[-1]
                and value[0] in "'\""
            ):
                value = value[1:-1]
            if value:
                return value
    return None


def available(config) -> bool:
    """True only when overflow is switched on *and* a key is present."""

    return bool(
        config.overflow_enabled
        and config.overflow_provider == "groq"
        and read_api_key(config.data_dir)
    )


def check_cancelled(should_cancel: Callable[[], bool] | None) -> None:
    if should_cancel is not None and should_cancel():
        raise GroqCancelled("the job was cancelled")


def _samples(frame: av.AudioFrame) -> np.ndarray:
    return np.asarray(frame.to_ndarray()).reshape(-1)


class OverflowAudioError(Exception):
    """The recording could not be prepared for upload."""


def _frame_from(samples: np.ndarray) -> av.AudioFrame:
    if samples.dtype != np.int16:
        samples = samples.astype(np.int16)
    data = np.ascontiguousarray(samples.reshape(1, -1))
    frame = av.AudioFrame.from_ndarray(data, format="s16", layout="mono")
    frame.sample_rate = SAMPLE_RATE
    return frame


def _mux(stream, output, samples: np.ndarray, position: int) -> int:
    if samples.size == 0:
        return position
    from fractions import Fraction

    frame = _frame_from(samples)
    frame.pts = position
    frame.time_base = Fraction(1, SAMPLE_RATE)
    for packet in stream.encode(frame):
        output.mux(packet)
    return position + int(samples.size)


def reencode(
    source: Path,
    destination: Path,
    should_cancel: Callable[[], bool] | None = None,
) -> None:
    """Write ``source`` as 16 kHz mono FLAC at ``destination``."""

    try:
        with av.open(str(source)) as input_file:
            if not input_file.streams.audio:
                raise OverflowAudioError(
                    "the recording has no audio stream"
                )
            resampler = av.AudioResampler(
                format="s16", layout="mono", rate=SAMPLE_RATE
            )
            with av.open(str(destination), mode="w", format="flac") as output:
                stream = output.add_stream(
                    "flac", rate=SAMPLE_RATE, layout="mono"
                )
                position = 0
                for frame in input_file.decode(input_file.streams.audio[0]):
                    check_cancelled(should_cancel)
                    for converted in resampler.resample(frame):
                        position = _mux(
                            stream, output, _samples(converted), position
                        )
                for converted in resampler.resample(None):
                    position = _mux(
                        stream, output, _samples(converted), position
                    )
                for packet in stream.encode(None):
                    output.mux(packet)
    except OverflowAudioError:
        raise
    except (av.error.FFmpegError, OSError) as exc:
        raise OverflowAudioError(
            "the recording could not be re-encoded"
        ) from exc
    if not destination.is_file() or destination.stat().st_size == 0:
        raise OverflowAudioError("the recording produced no audio")


def energy_profile(path: Path) -> tuple[int, list[float]]:
    """Total samples and mean-square energy per 0.1 s block."""

    block = max(1, int(SAMPLE_RATE * ENERGY_BLOCK_SECONDS))
    energies: list[float] = []
    pending = np.empty(0, dtype=np.float64)
    total = 0
    with av.open(str(path)) as container:
        for frame in container.decode(audio=0):
            values = _samples(frame).astype(np.float64) / 32768.0
            total += int(values.size)
            values = np.concatenate([pending, values])
            complete = (values.size // block) * block
            if complete:
                squares = values[:complete].reshape(-1, block)
                energies.extend(
                    np.mean(squares * squares, axis=1).tolist()
                )
                values = values[complete:]
            pending = values
    if pending.size:
        energies.append(float(np.mean(pending * pending)))
    return total, energies


def piece_seconds(max_bytes: int) -> float:
    """Seconds of PCM whose raw size stays comfortably inside the cap."""

    return max(1.0, (max_bytes * 0.8) / (SAMPLE_RATE * SAMPLE_BYTES))


def plan_cuts(
    total_seconds: float, energies: list[float], spacing: float
) -> list[float]:
    """Cut points near ``spacing`` that fall on the quietest local block."""

    block = ENERGY_BLOCK_SECONDS
    min_gap = min(MIN_PIECE_SECONDS, max(0.5, spacing / 2))
    cuts: list[float] = []
    last = 0.0
    target = spacing
    while target + min_gap < total_seconds and len(cuts) < 10_000:
        low = max(last + min_gap, target - SEARCH_SECONDS)
        high = min(total_seconds - min_gap, target)
        if high <= low:
            cut = low
        else:
            first = max(0, int(low / block))
            final = min(len(energies) - 1, int(high / block))
            if final < first:
                cut = (low + high) / 2
            else:
                index = min(
                    range(first, final + 1), key=lambda i: energies[i]
                )
                cut = (index + 0.5) * block
                cut = min(max(cut, low), high)
        cuts.append(cut)
        last = cut
        target = cut + spacing
    return cuts


class _PieceWriter:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.container = av.open(str(path), mode="w", format="flac")
        self.stream = self.container.add_stream(
            "flac", rate=SAMPLE_RATE, layout="mono"
        )
        self.position = 0

    def write(self, samples: np.ndarray) -> None:
        if samples.size == 0:
            return
        from fractions import Fraction

        frame = _frame_from(samples)
        frame.pts = self.position
        frame.time_base = Fraction(1, SAMPLE_RATE)
        self.position += int(samples.size)
        for packet in self.stream.encode(frame):
            self.container.mux(packet)

    def close(self) -> None:
        try:
            for packet in self.stream.encode(None):
                self.container.mux(packet)
        finally:
            self.container.close()


def _write_pieces(
    path: Path,
    cuts: list[float],
    total_samples: int,
    directory: Path,
    should_cancel: Callable[[], bool] | None = None,
    overlap_seconds: float = OVERLAP_SECONDS,
) -> list[AudioPiece]:
    overlap = int(overlap_seconds * SAMPLE_RATE)
    starts = [0] + [int(round(cut * SAMPLE_RATE)) for cut in cuts]
    ends = [int(round(cut * SAMPLE_RATE)) for cut in cuts] + [total_samples]
    ranges: list[tuple[int, int]] = []
    for index, start in enumerate(starts):
        end = ends[index]
        if index < len(cuts):
            end = min(total_samples, end + overlap)
        ranges.append((start, end))

    writers = [
        _PieceWriter(directory / f"part-{index:03d}.flac")
        for index in range(len(ranges))
    ]
    position = 0
    try:
        with av.open(str(path)) as container:
            for frame in container.decode(audio=0):
                check_cancelled(should_cancel)
                values = _samples(frame)
                frame_start = position
                frame_end = position + int(values.size)
                position = frame_end
                for index, (start, end) in enumerate(ranges):
                    low = max(start, frame_start)
                    high = min(end, frame_end)
                    if high > low:
                        writers[index].write(
                            values[low - frame_start : high - frame_start]
                        )
    finally:
        for writer in writers:
            writer.close()

    pieces: list[AudioPiece] = []
    for index, (start, _end) in enumerate(ranges):
        join = cuts[index] if index < len(cuts) else None
        pieces.append(
            AudioPiece(
                path=writers[index].path,
                start=start / SAMPLE_RATE,
                join=join,
            )
        )
    return pieces


def split_file(
    path: Path,
    directory: Path,
    max_bytes: int,
    should_cancel: Callable[[], bool] | None = None,
) -> list[AudioPiece]:
    """Split ``path`` into FLAC pieces that are each below ``max_bytes``."""

    for attempt in range(MAX_SPLIT_ATTEMPTS):
        total_samples, energies = energy_profile(path)
        spacing = piece_seconds(max_bytes) / (2**attempt)
        overlap = min(OVERLAP_SECONDS, max(0.05, spacing / 4))
        cuts = plan_cuts(total_samples / SAMPLE_RATE, energies, spacing)
        pieces = _write_pieces(
            path,
            cuts,
            total_samples,
            directory,
            should_cancel,
            overlap_seconds=overlap,
        )
        if all(
            piece.path.stat().st_size <= max_bytes for piece in pieces
        ):
            return pieces
        for piece in pieces:
            piece.path.unlink(missing_ok=True)
    raise OverflowAudioError(
        "the audio could not be split under the upload limit"
    )


def _language_code(value) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    lowered = value.strip().lower()
    return LANGUAGE_CODES.get(lowered, lowered)


def _payload_words(payload: dict) -> list[Word]:
    raw = payload.get("words")
    if not isinstance(raw, list):
        return []
    words: list[Word] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        try:
            start = float(item["start"])
            end = float(item["end"])
        except (KeyError, TypeError, ValueError):
            continue
        text = item.get("word", item.get("text"))
        if not isinstance(text, str) or not text:
            continue
        words.append(Word(start, end, text))
    return words


def _norm_text(value: str) -> str:
    """Comparable form of a token: letters and digits only, lower case."""

    return "".join(
        character for character in value.lower() if character.isalnum()
    )


def _overlap_seconds(first: Word, second: Word) -> float:
    return min(first.end, second.end) - max(first.start, second.start)


def _same_token(first: str, second: str) -> bool:
    """True when two neighbouring tokens are the same word or its tail."""

    left = _norm_text(first)
    right = _norm_text(second)
    if not left or not right:
        return False
    if left == right:
        return True
    if len(left) < 3 or len(right) < 3:
        return False
    return left.endswith(right) or right.endswith(left)


def _tokens_from_segments(
    raw_segments: list[dict], offset: float, join: float | None
) -> list[Segment]:
    """Build segments from text-only ones by spreading time over their words."""

    segments: list[Segment] = []
    for item in raw_segments:
        try:
            start = float(item.get("start", 0.0)) + offset
            end = float(item.get("end", 0.0)) + offset
        except (TypeError, ValueError):
            continue
        text = str(item.get("text", "")).strip()
        pieces = text.split()
        if not pieces:
            continue
        if end <= start:
            if join is None or start < join:
                segments.append(Segment(start, start, text))
            continue
        step = (end - start) / len(pieces)
        words: list[Word] = []
        for position, token in enumerate(pieces):
            word_start = start + position * step
            word_end = start + (position + 1) * step
            if join is not None and word_start >= join:
                break
            label = token if position == 0 else " " + token
            words.append(Word(word_start, word_end, label))
        if not words:
            continue
        segments.append(
            Segment(
                start=words[0].start,
                end=words[-1].end,
                text="".join(word.text for word in words).strip(),
                words=words,
            )
        )
    return segments


def _segments_from_words(
    words: list[Word],
    raw_segments: list[dict],
    offset: float,
    join: float | None,
) -> list[Segment]:
    if join is not None:
        words = [word for word in words if word.start + offset < join]
    bounds: list[tuple[float, float]] = []
    for item in raw_segments:
        try:
            start = float(item.get("start", 0.0)) + offset
            end = float(item.get("end", 0.0)) + offset
        except (TypeError, ValueError):
            continue
        bounds.append((start, end))
    if not bounds:
        bounds = [(-float("inf"), float("inf"))]
    groups: list[list[Word]] = [[] for _ in bounds]
    for word in words:
        middle = (word.start + word.end) / 2 + offset
        index = None
        for position, (start, end) in enumerate(bounds):
            if start <= middle <= end:
                index = position
                break
        if index is None:
            index = next(
                (
                    position
                    for position, (start, _end) in enumerate(bounds)
                    if middle < start
                ),
                len(bounds) - 1,
            )
        groups[index].append(word)
    segments: list[Segment] = []
    for group in groups:
        if not group:
            continue
        text = "".join(word.text for word in group).strip()
        if not text:
            continue
        segments.append(
            Segment(
                start=min(word.start for word in group) + offset,
                end=max(word.end for word in group) + offset,
                text=text,
                words=[
                    Word(word.start + offset, word.end + offset, word.text)
                    for word in group
                ],
            )
        )
    return segments


def segments_from_payload(
    payload: dict, offset: float, join: float | None
) -> list[Segment]:
    """One piece's segments in absolute time, trimmed at its trailing join.

    Words that start after the join belong to the next piece, so they are
    dropped here. A word that starts before the join and ends after it is kept
    whole; the next piece's fragment of that same word is dropped in ``stitch``.
    """

    raw = payload.get("segments")
    raw_segments = (
        [item for item in raw if isinstance(item, dict)]
        if isinstance(raw, list)
        else []
    )
    words = _payload_words(payload)
    if words:
        return _segments_from_words(words, raw_segments, offset, join)
    if raw_segments:
        return _tokens_from_segments(raw_segments, offset, join)
    return []


def _trim_leading_duplicates(
    piece_segments: list[Segment],
    previous: list[Segment],
    join: float | None,
) -> list[Segment]:
    """Drop the later piece's fragment of a word that crossed the join."""

    if not piece_segments or not previous or join is None:
        return piece_segments
    tail: Word | None = None
    for segment in reversed(previous):
        for word in reversed(segment.words):
            if word.start < join < word.end:
                tail = word
                break
        if tail is not None:
            break
    if tail is None:
        return piece_segments

    first = piece_segments[0]
    kept: list[Word] = []
    trimming = True
    for word in first.words:
        if (
            trimming
            and _overlap_seconds(tail, word) > 0.05
            and _same_token(tail.text, word.text)
        ):
            tail = word
            continue
        trimming = False
        kept.append(word)
    if len(kept) == len(first.words):
        return piece_segments
    if not kept:
        return piece_segments[1:]
    rebuilt = Segment(
        start=kept[0].start,
        end=kept[-1].end,
        text="".join(word.text for word in kept).strip(),
        words=kept,
    )
    return [rebuilt, *piece_segments[1:]]


def stitch(
    results: list[tuple[AudioPiece, dict]],
) -> OverflowResult:
    """Concatenate piece transcripts, de-duplicating the overlap at joins."""

    segments: list[Segment] = []
    duration = 0.0
    language = None
    for index, (piece, payload) in enumerate(results):
        piece_segments = segments_from_payload(payload, piece.start, piece.join)
        if index > 0:
            previous_join = results[index - 1][0].join
            piece_segments = _trim_leading_duplicates(
                piece_segments, segments, previous_join
            )
        segments.extend(piece_segments)
        try:
            reported = float(payload.get("duration") or 0.0)
        except (TypeError, ValueError):
            reported = 0.0
        duration = max(duration, piece.start + reported)
        if language is None:
            language = _language_code(payload.get("language"))
    if segments:
        duration = max(duration, max(segment.end for segment in segments))
    return OverflowResult(segments, duration, language)


def transcribe(
    source: Path,
    *,
    client: GroqClient,
    language: str | None,
    max_upload_bytes: int,
    tmp_dir: Path,
    should_cancel: Callable[[], bool] | None = None,
    on_progress: Callable[[float], None] | None = None,
) -> OverflowResult:
    """Re-encode, upload (splitting if needed) and stitch one recording."""

    Path(tmp_dir).mkdir(parents=True, exist_ok=True)
    directory = Path(
        tempfile.mkdtemp(prefix=TEMP_PREFIX, dir=str(tmp_dir))
    )
    try:
        encoded = directory / "audio.flac"
        reencode(source, encoded, should_cancel)
        if encoded.stat().st_size <= max_upload_bytes:
            pieces = [AudioPiece(encoded, 0.0, None)]
        else:
            pieces = split_file(
                encoded, directory, max_upload_bytes, should_cancel
            )
        results: list[tuple[AudioPiece, dict]] = []
        for index, piece in enumerate(pieces):
            check_cancelled(should_cancel)
            payload = client.transcribe(
                piece.path,
                language=language,
                should_cancel=should_cancel,
            )
            results.append((piece, payload))
            if on_progress is not None:
                on_progress((index + 1) / len(pieces))
        check_cancelled(should_cancel)
        return stitch(results)
    finally:
        shutil.rmtree(directory, ignore_errors=True)