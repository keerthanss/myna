"""Transcript exports for the hosted server.

Formats are built on request from stored segments through
``app.core.subtitles``, so the desktop's section 5.4 cue rules apply unchanged.
Stored words are rebuilt into ``Word`` objects first; without them an over-long
segment could not be split at word boundaries.
"""

from __future__ import annotations

import json
import re
import unicodedata
from typing import Any, Iterable, Mapping

FORMATS = {
    "txt": "text/plain; charset=utf-8",
    "srt": "application/x-subrip; charset=utf-8",
    "vtt": "text/vtt; charset=utf-8",
}
DEFAULT_STEM = "transcript"
MAX_STEM_LENGTH = 80
_UNSAFE = re.compile(r"[^A-Za-z0-9._ -]+")
_SPACES = re.compile(r"\s+")
_RESERVED = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{number}" for number in range(1, 10)}
    | {f"LPT{number}" for number in range(1, 10)}
)


def _subtitles():
    """Imported late so the server package stays free of heavy imports."""

    from app.core import subtitles

    return subtitles


def _words(raw: Any) -> list:
    subtitles = _subtitles()
    if not raw:
        return []
    try:
        stored = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return []
    words = []
    for item in stored or []:
        try:
            words.append(
                subtitles.Word(
                    start=float(item["start"]),
                    end=float(item["end"]),
                    text=str(item.get("text", item.get("word", ""))),
                )
            )
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
    return words


def segments_from_rows(rows: Iterable[Mapping[str, Any]]) -> list:
    """Rebuild the desktop's Segment objects from stored database rows."""

    subtitles = _subtitles()
    segments = []
    for row in rows:
        segments.append(
            subtitles.Segment(
                start=float(row["start"]),
                end=float(row["end"]),
                text=str(row["text"]),
                words=_words(row["words_json"]),
                speaker=str(row["speaker"] or ""),
            )
        )
    return segments


def show_speakers(segments: Iterable) -> bool:
    return any(segment.speaker for segment in segments)


def render(rows: Iterable[Mapping[str, Any]], fmt: str) -> tuple[str, str]:
    """Return the transcript body and its media type for one format."""

    if fmt not in FORMATS:
        raise ValueError(f"unsupported transcript format: {fmt}")
    subtitles = _subtitles()
    segments = segments_from_rows(rows)
    speakers = show_speakers(segments)
    if fmt == "txt":
        body = subtitles.to_text(segments, speakers)
    elif fmt == "srt":
        body = subtitles.to_srt(segments, speakers)
    else:
        body = subtitles.to_vtt(segments, speakers)
    return body, FORMATS[fmt]


def safe_stem(title: str | None) -> str:
    """An ASCII filename stem with no path characters and no reserved name."""

    text = (
        unicodedata.normalize("NFKD", title or "")
        .encode("ascii", "ignore")
        .decode("ascii")
    )
    text = _UNSAFE.sub(" ", text).replace("..", " ")
    text = _SPACES.sub(" ", text).strip(" ._-")
    text = text[:MAX_STEM_LENGTH].strip(" ._-")
    if not text:
        return DEFAULT_STEM
    if text.split(".")[0].upper() in _RESERVED:
        text = f"transcript {text}"
    return text


def filename(title: str | None, fmt: str) -> str:
    if fmt not in FORMATS:
        raise ValueError(f"unsupported transcript format: {fmt}")
    return f"{safe_stem(title)}.{fmt}"
