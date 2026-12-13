from __future__ import annotations

import os
import threading
import time

import pytest

from app.core.diarization import SpeakerTurn
from app.core.errors import Cancelled
from app.core.subtitles import Segment, Word
from server import db, uploads
from server.queue import REQUEUED_MESSAGE
from server.worker import (
    CPU_FALLBACK_MESSAGE,
    DIARIZATION_FAILED_MESSAGE,
    OTHER_SPEAKERS,
    Worker,
    fold_small_speakers,
)


class FakeResult:
    def __init__(self, segments, duration=120.0, language="en"):
        self.segments = segments
        self.duration = duration
        self.language = language


class FakeTranscriber:
    def __init__(self, segments=None, device="cuda", error=None, events=None):
        self.segments = segments if segments is not None else _segments()
        self.device = device
        self.error = error
        self.events = events
        self.loads = []
        self.calls = []
        self.option_log = []
        self.unloads = 0
        self.active = 0
        self.max_active = 0
        self._lock = threading.Lock()

    def load(self, options, log=lambda message: None, **kwargs):
        self.loads.append(options.model)
        if self.events is not None:
            self.events.append(f"load:{options.model}")
        return (self.device, "int8_float16" if self.device == "cuda" else "int8")

    def unload(self):
        self.unloads += 1
        if self.events is not None:
            self.events.append("unload")

    def transcribe(
        self,
        media_path,
        options,
        on_progress=lambda fraction: None,
        should_cancel=lambda: False,
        log=lambda message: None,
        **kwargs,
    ):
        self.calls.append(options.model)
        self.option_log.append(options)
        if self.events is not None:
            self.events.append(f"transcribe:{options.model}")
        with self._lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            if self.error is not None:
                raise self.error
            for segment in self.segments:
                if should_cancel():
                    raise Cancelled()
                on_progress(segment.end / 120.0)
            return FakeResult(self.segments)
        finally:
            with self._lock:
                self.active -= 1


class Tracker:
    def __init__(self):
        self._lock = threading.Lock()
        self.active = 0
        self.max_active = 0

    def enter(self):
        with self._lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)

    def exit(self):
        with self._lock:
            self.active -= 1

def _segments():
    return [
        Segment(
            0.0,
            1.0,
            "hello there",
            [Word(0.0, 0.5, "hello"), Word(0.5, 1.0, " there")],
        )
    ]


def _turns():
    return [SpeakerTurn(0.0, 1.0, "cluster-a")]


def _diarizer(turns=None, error=None, gate=None, tracker=None):
    def diarize(
        path,
        expected_speakers=0,
        threshold=0.5,
        on_progress=lambda fraction: None,
        should_cancel=lambda: False,
        log=lambda message: None,
    ):
        if tracker is not None:
            tracker.enter()
        try:
            if gate is not None:
                assert gate.wait(10)
            if error is not None:
                raise error
            if should_cancel():
                raise Cancelled()
            on_progress(1.0)
            return list(turns if turns is not None else _turns())
        finally:
            if tracker is not None:
                tracker.exit()

    return diarize


def _user(dbconn, name="student"):
    return db.create_user(dbconn, name, "x" * 20)


def _make_job(
    config,
    dbconn,
    user_id,
    job_id,
    model="large-v3-turbo",
    expected=0,
    state="queued",
    title="Lecture",
):
    upload_id = uploads.new_id()
    db.create_upload(
        dbconn,
        user_id,
        upload_id,
        source="file",
        model=model,
        title=title,
        language="en",
        expected_speakers=expected,
    )
    audio = uploads.audio_file(config.incoming_dir, upload_id)
    audio.parent.mkdir(parents=True, exist_ok=True)
    audio.write_bytes(b"pretend audio")
    db.create_job(
        dbconn,
        user_id,
        job_id,
        source="file",
        model=model,
        upload_id=upload_id,
        title=title,
        language="en",
    )
    if state != "queued":
        dbconn.execute("UPDATE jobs SET state = ? WHERE id = ?", (state, job_id))
        dbconn.commit()
    return upload_id, audio


def _job_row(dbconn, job_id):
    return dbconn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()


def _wait_until(predicate, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False

def test_once_transcribes_labels_stores_and_deletes_audio(config, dbconn):
    user_id = _user(dbconn)
    _upload_id, audio = _make_job(config, dbconn, user_id, "1" * 32)
    worker = Worker(
        config,
        transcriber=FakeTranscriber(),
        diarize=_diarizer([SpeakerTurn(0.0, 5.0, "cluster-a")]),
    )

    worker.run(once=True)

    row = _job_row(dbconn, "1" * 32)
    assert row["state"] == "done"
    assert row["progress"] == 1
    assert row["device_used"] == "cuda"
    assert row["audio_seconds"] == 120.0
    assert row["language"] == "en"
    assert row["message"] is None
    assert row["audio_deleted_at"] is not None
    assert not audio.exists()

    segments = db.get_segments(dbconn, user_id, "1" * 32)
    assert len(segments) == 1
    assert segments[0]["text"] == "hello there"
    assert segments[0]["speaker"] == "Speaker 1"
    assert segments[0]["words_json"].startswith("[")


def test_a_failed_transcription_marks_the_job_failed_and_deletes_audio(
    config, dbconn
):
    user_id = _user(dbconn)
    _upload_id, audio = _make_job(config, dbconn, user_id, "2" * 32)
    worker = Worker(
        config,
        transcriber=FakeTranscriber(error=RuntimeError("the GPU fell over")),
        diarize=_diarizer(),
    )

    worker.run(once=True)

    row = _job_row(dbconn, "2" * 32)
    assert row["state"] == "failed"
    assert row["message"] == "transcription failed: RuntimeError"
    assert row["audio_deleted_at"] is not None
    assert not audio.exists()
    assert db.get_segments(dbconn, user_id, "2" * 32) == []

def test_a_cancelled_job_is_cancelled_and_its_audio_deleted(config, dbconn):
    user_id = _user(dbconn)
    _upload_id, audio = _make_job(config, dbconn, user_id, "3" * 32)
    dbconn.execute(
        "UPDATE jobs SET cancel_requested = 1 WHERE id = ?", ("3" * 32,)
    )
    dbconn.commit()
    worker = Worker(config, transcriber=FakeTranscriber(), diarize=_diarizer())

    worker.run(once=True)

    row = _job_row(dbconn, "3" * 32)
    assert row["state"] == "cancelled"
    assert row["audio_deleted_at"] is not None
    assert not audio.exists()

def test_cpu_fallback_is_recorded_in_the_job(config, dbconn):
    user_id = _user(dbconn)
    _make_job(config, dbconn, user_id, "4" * 32)
    worker = Worker(
        config,
        transcriber=FakeTranscriber(device="cpu"),
        diarize=_diarizer([SpeakerTurn(0.0, 5.0, "cluster-a")]),
    )

    worker.run(once=True)

    row = _job_row(dbconn, "4" * 32)
    assert row["state"] == "done"
    assert row["device_used"] == "cpu"
    assert CPU_FALLBACK_MESSAGE in row["message"]


def test_diarisation_failure_keeps_the_transcript_and_notes_it(config, dbconn):
    user_id = _user(dbconn)
    _make_job(config, dbconn, user_id, "5" * 32)
    worker = Worker(
        config,
        transcriber=FakeTranscriber(),
        diarize=_diarizer(error=RuntimeError("sherpa went missing")),
    )

    worker.run(once=True)

    row = _job_row(dbconn, "5" * 32)
    assert row["state"] == "done"
    assert DIARIZATION_FAILED_MESSAGE in row["message"]
    segments = db.get_segments(dbconn, user_id, "5" * 32)
    assert [segment["text"] for segment in segments] == ["hello there"]
    assert segments[0]["speaker"] is None

def test_a_running_job_is_requeued_once_and_then_failed(config, dbconn):
    user_id = _user(dbconn)
    _upload_id, audio = _make_job(
        config, dbconn, user_id, "6" * 32, state="running"
    )
    worker = Worker(config, transcriber=FakeTranscriber(), diarize=_diarizer())

    worker.startup()
    row = _job_row(dbconn, "6" * 32)
    assert row["state"] == "queued"
    assert row["progress"] == 0
    assert row["message"] == REQUEUED_MESSAGE
    assert row["attempts"] == 1
    assert audio.exists()

    # Pretend the re-queued attempt crashed too, after progress updates had
    # overwritten the marker message: it must still fail rather than loop.
    dbconn.execute(
        "UPDATE jobs SET state = 'running', progress = 0.4,"
        " message = 'Transcribing' WHERE id = ?",
        ("6" * 32,),
    )
    dbconn.commit()
    worker.startup()
    row = _job_row(dbconn, "6" * 32)
    assert row["state"] == "failed"
    assert row["message"] == "worker restarted"
    assert not audio.exists()


def test_a_cancelled_running_job_is_cancelled_at_startup(config, dbconn):
    user_id = _user(dbconn)
    _upload_id, audio = _make_job(
        config, dbconn, user_id, "e" * 32, state="running"
    )
    dbconn.execute(
        "UPDATE jobs SET cancel_requested = 1 WHERE id = ?", ("e" * 32,)
    )
    dbconn.commit()
    worker = Worker(config, transcriber=FakeTranscriber(), diarize=_diarizer())

    worker.startup()

    row = _job_row(dbconn, "e" * 32)
    assert row["state"] == "cancelled"
    assert row["attempts"] == 0
    assert not audio.exists()


def test_a_running_job_without_audio_is_failed(config, dbconn):
    user_id = _user(dbconn)
    _upload_id, audio = _make_job(
        config, dbconn, user_id, "7" * 32, state="running"
    )
    audio.unlink()
    worker = Worker(config, transcriber=FakeTranscriber(), diarize=_diarizer())

    worker.startup()

    row = _job_row(dbconn, "7" * 32)
    assert row["state"] == "failed"
    assert row["message"] == "worker restarted"


def test_orphan_sweep_only_touches_files_inside_incoming(config, dbconn):
    user_id = _user(dbconn)
    _upload_id, keep = _make_job(config, dbconn, user_id, "8" * 32)
    orphan = config.incoming_dir / "deadbeef.audio"
    orphan.write_bytes(b"orphan")
    temporary = config.incoming_dir / "deadbeef.tmp-chunk-00000000"
    temporary.write_bytes(b"partial")
    outside = config.data_dir / "outside.audio"
    outside.write_bytes(b"do not touch")
    chunk_dir = config.incoming_dir / "feedface"
    chunk_dir.mkdir()
    worker = Worker(config, transcriber=FakeTranscriber(), diarize=_diarizer())

    removed = worker.sweep_orphans()

    assert removed == 2
    assert keep.exists()
    assert not orphan.exists()
    assert not temporary.exists()
    assert outside.exists()
    assert chunk_dir.is_dir()

def test_a_slow_diarisation_does_not_block_the_next_transcription(config, dbconn):
    user_id = _user(dbconn)
    first = "9" * 32
    second = "a" * 32
    _make_job(config, dbconn, user_id, first)
    _make_job(config, dbconn, user_id, second)
    fake = FakeTranscriber()
    tracker = Tracker()
    gate = threading.Event()
    worker = Worker(
        config,
        transcriber=fake,
        diarize=_diarizer(
            [SpeakerTurn(0.0, 5.0, "cluster-a")], gate=gate, tracker=tracker
        ),
    )

    worker.start()
    try:
        assert _wait_until(
            lambda: len(fake.calls) == 2 and tracker.active == 1
        )
        assert fake.max_active == 1
        assert tracker.max_active == 1
        gate.set()
        assert _wait_until(
            lambda: all(
                _job_row(dbconn, job_id)["state"] == "done"
                for job_id in (first, second)
            )
        )
    finally:
        gate.set()
        worker.stop()
        worker.join()
    assert tracker.max_active == 1


def test_switching_model_unloads_before_loading_the_next(config, dbconn):
    user_id = _user(dbconn)
    _make_job(config, dbconn, user_id, "b" * 32, model="large-v3-turbo")
    _make_job(config, dbconn, user_id, "c" * 32, model="distil-large-v3")
    events = []
    fake = FakeTranscriber(events=events)
    worker = Worker(
        config,
        transcriber=fake,
        diarize=_diarizer([SpeakerTurn(0.0, 5.0, "cluster-a")]),
    )

    worker.start()
    try:
        assert _wait_until(
            lambda: all(
                _job_row(dbconn, job_id)["state"] == "done"
                for job_id in ("b" * 32, "c" * 32)
            )
        )
    finally:
        worker.stop()
        worker.join()

    assert events == [
        "load:large-v3-turbo",
        "transcribe:large-v3-turbo",
        "unload",
        "load:distil-large-v3",
        "transcribe:distil-large-v3",
    ]

def test_an_expected_speaker_count_skips_the_other_speakers_rule(
    config, dbconn
):
    user_id = _user(dbconn)
    _make_job(config, dbconn, user_id, "d" * 32, expected=2)
    worker = Worker(
        config,
        transcriber=FakeTranscriber(),
        diarize=_diarizer([SpeakerTurn(0.0, 1.0, "Misc")]),
    )

    worker.run(once=True)

    segments = db.get_segments(dbconn, user_id, "d" * 32)
    assert segments[0]["speaker"] == "Misc"
    assert all(segment["speaker"] != OTHER_SPEAKERS for segment in segments)


def test_fold_small_speakers_folds_tiny_labels_and_renumbers():
    turns = [
        SpeakerTurn(0.0, 0.2, "tiny"),
        SpeakerTurn(1.0, 51.0, "second"),
        SpeakerTurn(51.0, 101.0, "first"),
    ]

    folded = fold_small_speakers(turns, audio_seconds=1000.0, min_share=0.01)

    assert [turn.speaker for turn in folded] == [
        OTHER_SPEAKERS,
        "Speaker 1",
        "Speaker 2",
    ]


def test_fold_small_speakers_folds_every_short_label():
    folded = fold_small_speakers(
        [SpeakerTurn(0.0, 0.1, "only")], audio_seconds=1000.0, min_share=0.01
    )
    assert [turn.speaker for turn in folded] == [OTHER_SPEAKERS]


def test_a_label_exactly_at_the_share_is_kept():
    folded = fold_small_speakers(
        [SpeakerTurn(0.0, 10.0, "held")], audio_seconds=1000.0, min_share=0.01
    )
    assert [turn.speaker for turn in folded] == ["Speaker 1"]

class SignatureTranscriber:
    """Mimics the real transcriber, which caches whatever load() settled on."""

    def __init__(self, cuda_broken=False, segments=None):
        self.cuda_broken = cuda_broken
        self.segments = segments if segments is not None else _segments()
        self._signature = None
        self.builds = []
        self.unloads = 0

    def load(
        self,
        options,
        log=lambda message: None,
        on_download=None,
        should_cancel=lambda: False,
    ):
        # Like the real transcriber: the signature comes from what was asked
        # for, so a fallback is remembered as (cpu, int8) and asking for cuda
        # again would rebuild.
        device = "cuda" if options.device == "cuda" else "cpu"
        compute = (
            "int8_float16" if device == "cuda" else "int8"
        ) if options.compute_type == "auto" else options.compute_type
        signature = (options.model, device, compute)
        if signature == self._signature:
            return device, compute
        self.unload()
        if device == "cuda" and self.cuda_broken:
            self.builds.append((options.model, options.device, "cpu"))
            self._signature = (options.model, "cpu", "int8")
            return "cpu", "int8"
        self.builds.append((options.model, options.device, device))
        self._signature = signature
        return device, compute

    def unload(self):
        if self._signature is None:
            return
        self.unloads += 1
        self._signature = None

    def transcribe(
        self,
        media_path,
        options,
        on_progress=lambda fraction: None,
        should_cancel=lambda: False,
        log=lambda message: None,
        **kwargs,
    ):
        self.load(options, log=log)
        if should_cancel():
            raise Cancelled()
        for segment in self.segments:
            on_progress(segment.end / 120.0)
        return FakeResult(self.segments)


def test_the_worker_asks_for_the_desktop_transcription_settings(config, dbconn):
    user_id = _user(dbconn)
    _make_job(config, dbconn, user_id, "f" * 32, model="large-v3-turbo")
    fake = FakeTranscriber()
    worker = Worker(config, transcriber=fake, diarize=_diarizer())

    worker.run(once=True)

    options = fake.option_log[0]
    assert options.model == "large-v3-turbo"
    assert options.device == "cuda"
    assert options.compute_type == "int8_float16"
    assert options.beam_size == 5
    assert options.vad_filter is True
    assert options.task == "transcribe"
    assert options.language == "en"


def test_a_cpu_fallback_is_kept_for_the_next_job(config, dbconn):
    user_id = _user(dbconn)
    first = "e" * 32
    second = "f" * 32
    _make_job(config, dbconn, user_id, first)
    _make_job(config, dbconn, user_id, second)
    fake = SignatureTranscriber(cuda_broken=True)
    worker = Worker(
        config,
        transcriber=fake,
        diarize=_diarizer([SpeakerTurn(0.0, 5.0, "cluster-a")]),
    )

    worker.start()
    try:
        assert _wait_until(
            lambda: all(
                _job_row(dbconn, job_id)["state"] == "done"
                for job_id in (first, second)
            )
        )
    finally:
        worker.stop()
        worker.join()

    assert fake.builds == [("large-v3-turbo", "cuda", "cpu")]
    assert fake.unloads == 0
    for job_id in (first, second):
        row = _job_row(dbconn, job_id)
        assert row["device_used"] == "cpu"
        assert CPU_FALLBACK_MESSAGE in row["message"]


def test_a_labelling_failure_keeps_the_transcript(config, dbconn):
    user_id = _user(dbconn)
    _make_job(config, dbconn, user_id, "e" * 32)

    def failing_apply(segments, turns):
        raise RuntimeError("apply blew up")

    worker = Worker(
        config,
        transcriber=FakeTranscriber(),
        diarize=_diarizer([SpeakerTurn(0.0, 5.0, "cluster-a")]),
        apply_speakers=failing_apply,
    )

    worker.run(once=True)

    row = _job_row(dbconn, "e" * 32)
    assert row["state"] == "done"
    assert DIARIZATION_FAILED_MESSAGE in row["message"]
    segments = db.get_segments(dbconn, user_id, "e" * 32)
    assert [segment["text"] for segment in segments] == ["hello there"]
    assert segments[0]["speaker"] is None


def test_a_cancel_requested_after_transcription_deletes_the_audio(
    config, dbconn
):
    user_id = _user(dbconn)
    _upload_id, audio = _make_job(config, dbconn, user_id, "e" * 32)

    class CancellingTranscriber(FakeTranscriber):
        def transcribe(self, media_path, options, **kwargs):
            dbconn.execute(
                "UPDATE jobs SET cancel_requested = 1 WHERE id = ?",
                ("e" * 32,),
            )
            dbconn.commit()
            return FakeResult(self.segments)

    worker = Worker(
        config,
        transcriber=CancellingTranscriber(),
        diarize=_diarizer([SpeakerTurn(0.0, 5.0, "cluster-a")]),
    )

    worker.run(once=True)

    row = _job_row(dbconn, "e" * 32)
    assert row["state"] == "cancelled"
    assert not audio.exists()


def test_a_job_deleted_during_transcription_stops_and_removes_audio(
    config, dbconn
):
    user_id = _user(dbconn)
    _upload_id, audio = _make_job(config, dbconn, user_id, "a" * 32)

    class DeletingTranscriber(FakeTranscriber):
        def transcribe(
            self, media_path, options, should_cancel=lambda: False, **kwargs
        ):
            db.delete_job(dbconn, user_id, "a" * 32)
            for _segment in self.segments:
                if should_cancel():
                    raise Cancelled()
            return FakeResult(self.segments)

    worker = Worker(
        config,
        transcriber=DeletingTranscriber(),
        diarize=_diarizer([SpeakerTurn(0.0, 5.0, "cluster-a")]),
    )

    worker.run(once=True)

    assert db.get_job(dbconn, user_id, "a" * 32) is None
    assert not audio.exists()


def test_the_orphan_sweep_refuses_a_link_that_leaves_incoming(config, dbconn):
    _user(dbconn)
    config.incoming_dir.mkdir(parents=True, exist_ok=True)
    outside = config.data_dir / "outside.audio"
    outside.write_bytes(b"do not touch")
    link = config.incoming_dir / "feedface.audio"
    try:
        os.symlink(outside, link)
    except (OSError, NotImplementedError):
        pytest.skip("this machine cannot create symlinks")
    worker = Worker(config, transcriber=FakeTranscriber(), diarize=_diarizer())

    removed = worker.sweep_orphans()

    assert removed == 0
    assert outside.exists()


def test_an_unexpected_gpu_failure_exits_nonzero(config, dbconn, monkeypatch):
    worker = Worker(config, transcriber=FakeTranscriber(), diarize=_diarizer())

    def boom():
        raise RuntimeError("the database vanished")

    monkeypatch.setattr("server.worker.job_queue.claim_next_job", boom)

    assert worker.run(once=True) == 1


def test_a_cancel_during_diarisation_deletes_the_audio(config, dbconn):
    user_id = _user(dbconn)
    _upload_id, audio = _make_job(config, dbconn, user_id, "e" * 32)
    worker = Worker(
        config,
        transcriber=FakeTranscriber(),
        diarize=_diarizer(error=Cancelled()),
    )

    worker.run(once=True)

    row = _job_row(dbconn, "e" * 32)
    assert row["state"] == "cancelled"
    assert not audio.exists()
