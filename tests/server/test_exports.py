from __future__ import annotations

import json

import pytest

from app.core import subtitles
from server import exports

ROWS = [
    {
        "start": 0.0,
        "end": 1.5,
        "text": "hello there",
        "speaker": "Speaker 1",
        "words_json": json.dumps(
            [
                {"start": 0.0, "end": 0.5, "text": "hello"},
                {"start": 0.5, "end": 1.5, "text": " there"},
            ]
        ),
    },
    {
        "start": 1.5,
        "end": 2.0,
        "text": "world",
        "speaker": None,
        "words_json": None,
    },
    {
        "start": 2.0,
        "end": 3.0,
        "text": "again",
        "speaker": "Other speakers",
        "words_json": "not json at all",
    },
]


def test_stored_rows_rebuild_into_desktop_segments():
    segments = exports.segments_from_rows(ROWS)
    assert [segment.text for segment in segments] == [
        "hello there",
        "world",
        "again",
    ]
    assert len(segments[0].words) == 2
    assert segments[0].words[1].text == " there"
    assert segments[0].speaker == "Speaker 1"
    assert segments[1].speaker == ""
    assert segments[2].words == []


def _desktop_segments():
    return [
        subtitles.Segment(
            0.0,
            1.5,
            "hello there",
            [
                subtitles.Word(0.0, 0.5, "hello"),
                subtitles.Word(0.5, 1.5, " there"),
            ],
            "Speaker 1",
        ),
        subtitles.Segment(1.5, 2.0, "world"),
        subtitles.Segment(2.0, 3.0, "again", speaker="Other speakers"),
    ]


def test_render_matches_the_desktop_subtitle_functions():
    expected = _desktop_segments()
    assert exports.render(ROWS, "srt")[0] == subtitles.to_srt(expected, True)
    assert exports.render(ROWS, "vtt")[0] == subtitles.to_vtt(expected, True)
    assert exports.render(ROWS, "txt")[0] == subtitles.to_text(expected, True)


def test_render_without_speakers_matches_the_desktop_functions():
    rows = [dict(row, speaker=None) for row in ROWS]
    expected = _desktop_segments()
    for segment in expected:
        segment.speaker = ""
    assert exports.render(rows, "srt")[0] == subtitles.to_srt(expected, False)
    assert exports.render(rows, "txt")[0] == subtitles.to_text(expected, False)


def test_render_returns_the_right_media_type():
    assert exports.render(ROWS, "txt")[1].startswith("text/plain")
    assert exports.render(ROWS, "srt")[1].startswith("application/x-subrip")
    assert exports.render(ROWS, "vtt")[1].startswith("text/vtt")


def test_an_unknown_format_is_refused():
    with pytest.raises(ValueError):
        exports.render(ROWS, "pdf")
    with pytest.raises(ValueError):
        exports.filename("Lecture", "pdf")


def test_filenames_are_ascii_and_free_of_path_characters():
    name = exports.filename('Café — Lecture 1/2?: "quoted"', "srt")
    assert name.endswith(".srt")
    assert name.isascii()
    for character in '/\\:*?"<>|':
        assert character not in name


def test_an_empty_or_unprintable_title_falls_back_to_transcript():
    assert exports.filename(None, "txt") == "transcript.txt"
    assert exports.filename("   ", "vtt") == "transcript.vtt"
    assert exports.filename("日本語", "srt") == "transcript.srt"
    assert exports.filename("..", "srt") == "transcript.srt"


def test_dot_dot_sequences_cannot_survive_in_a_filename():
    name = exports.filename("../../etc/passwd", "txt")
    assert ".." not in name
    assert "/" not in name
    assert "\\" not in name


def test_windows_reserved_names_are_prefixed():
    name = exports.filename("CON", "txt")
    assert name.startswith("transcript ")
    assert name.endswith(".txt")
    assert exports.filename("com1", "srt").startswith("transcript ")


def test_long_titles_are_truncated():
    stem = exports.safe_stem("x" * 500)
    assert len(stem) <= exports.MAX_STEM_LENGTH
    assert stem
