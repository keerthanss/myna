"""Record from a microphone, the speakers, or a single app.

Audio is written straight to a WAV file while recording, because a WAV that is
cut short by a crash or power loss is still a valid, playable file. When the
recording stops it is compressed to AAC (.m4a) - about 1/12 of the size - and
the WAV is deleted. If compression fails for any reason the WAV is kept.

No Qt here: the window polls a Recorder for its level and state, and the same
class backs the command-line check at the bottom of this file.

    python -m app.core.recorder --list
    python -m app.core.recorder --test system --seconds 5
"""

from __future__ import annotations

import importlib
import logging
import re
import sys
import threading
import time
import wave
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

from .paths import free_space_gb, recordings_dir

log = logging.getLogger(__name__)

SOURCE_MIC = "mic"
SOURCE_SYSTEM = "system"
SOURCE_APP = "app"

RECORDING_EXTENSIONS = (".m4a", ".wav")
# Below this the recording does not start; while recording, it stops cleanly
# and keeps what it has rather than filling the drive.
MIN_FREE_GB = 0.5

# WAV sizes are 32-bit, so a WAV tops out at 4 GiB: about 6 h of 48 kHz stereo.
_WAV_LIMIT_BYTES = 4 * 1024 ** 3 - 16 * 1024 ** 2


def available() -> bool:
    return sys.platform == "win32"


def app_capture_available() -> bool:
    if not available():
        return False
    from . import wasapi

    return wasapi.process_loopback_supported()


class RecorderError(RuntimeError):
    """Recording could not start; the message is meant for the user."""


@dataclass(frozen=True)
class Source:
    kind: str                 # SOURCE_MIC | SOURCE_SYSTEM | SOURCE_APP
    device_id: str = ""       # endpoint id; "" means the Windows default
    pid: int = 0              # for SOURCE_APP
    name: str = ""            # used in the file name: "Microphone", "chrome"

    def describe(self) -> str:
        if self.kind == SOURCE_APP:
            return f"{self.name or 'app'} audio"
        if self.kind == SOURCE_SYSTEM:
            return "speaker output"
        return "microphone"


@dataclass(frozen=True)
class Device:
    id: str
    name: str
    is_default: bool


def list_devices(kind: str) -> list[Device]:
    """Microphones for SOURCE_MIC, outputs for SOURCE_SYSTEM."""
    if not available():
        return []
    from . import wasapi

    flow = wasapi.E_CAPTURE if kind == SOURCE_MIC else wasapi.E_RENDER
    return [Device(e.id, e.name, e.is_default) for e in wasapi.list_endpoints(flow)]


# ------------------------------------------------------------- file naming

_UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


def _safe(text: str) -> str:
    cleaned = _UNSAFE.sub(" ", text).strip(" .")
    return re.sub(r"\s+", " ", cleaned)[:40] or "Recording"


def new_recording_path(source: Source, folder: Path | None = None) -> Path:
    """'2026-11-04 14.03 - Microphone.wav': sorts by date, says what it was."""
    folder = folder or recordings_dir()
    stamp = datetime.now().strftime("%Y-%m-%d %H.%M")
    label = _safe(source.name or source.describe())
    candidate = folder / f"{stamp} - {label}.wav"
    counter = 2
    while candidate.exists() or candidate.with_suffix(".m4a").exists():
        candidate = folder / f"{stamp} - {label} ({counter}).wav"
        counter += 1
    return candidate


# ---------------------------------------------------------------- recorder


@dataclass
class _Status:
    state: str = "idle"           # idle | starting | recording | saving | done | failed
    error: str = ""
    notes: list[str] = field(default_factory=list)
    path: Path | None = None
    save_progress: float = 0.0


class Recorder:
    """One recording. Not reusable: make a new one for the next take."""

    def __init__(
        self,
        source: Source,
        path: Path | None = None,
        compress: bool = True,
    ) -> None:
        self.source = source
        self.wav_path = path or new_recording_path(source)
        self.compress = compress
        self._status = _Status()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None
        self._started_at = 0.0
        self._stopped_at = 0.0
        self._peak = 0.0
        self._frames = 0
        self._rate = 0

    # --- control --------------------------------------------------------

    def start(self, timeout: float = 15.0) -> None:
        """Open the source and begin recording. Raises RecorderError."""
        if not available():
            raise RecorderError("Recording is only available on Windows.")
        if free_space_gb(self.wav_path.parent) < MIN_FREE_GB:
            raise RecorderError(
                f"Less than {MIN_FREE_GB:g} GB is free in {self.wav_path.parent}. "
                "Free some space or choose another recordings folder."
            )
        # Import (and so initialise comtypes) here on the calling thread, never
        # first on the recording thread: comtypes puts whichever thread imports
        # it first into a single-threaded COM apartment.
        importlib.import_module(".wasapi", __package__)

        self._set(state="starting")
        self._thread = threading.Thread(
            target=self._run, name="myna-recorder", daemon=True
        )
        self._thread.start()
        if not self._ready.wait(timeout):
            self._stop.set()
            raise RecorderError("The audio device did not respond. Try again.")
        if self.state == "failed":
            self._thread.join(2)
            raise RecorderError(self.error)

    def stop(self) -> None:
        """Ask the recording to finish. It then saves in the background."""
        self._stop.set()

    def wait(self, timeout: float | None = None) -> bool:
        if self._thread is None:
            return True
        self._thread.join(timeout)
        return not self._thread.is_alive()

    # --- state for the UI -------------------------------------------------

    def _set(self, **changes) -> None:
        with self._lock:
            for key, value in changes.items():
                setattr(self._status, key, value)

    def _note(self, message: str) -> None:
        with self._lock:
            self._status.notes.append(message)
        log.info("Recorder: %s", message)

    @property
    def state(self) -> str:
        return self._status.state

    @property
    def error(self) -> str:
        return self._status.error

    @property
    def result_path(self) -> Path | None:
        return self._status.path

    @property
    def save_progress(self) -> float:
        return self._status.save_progress

    def take_notes(self) -> list[str]:
        with self._lock:
            notes, self._status.notes = self._status.notes, []
        return notes

    @property
    def elapsed(self) -> float:
        if not self._started_at:
            return 0.0
        end = self._stopped_at or time.monotonic()
        return max(0.0, end - self._started_at)

    @property
    def recorded_seconds(self) -> float:
        return self._frames / self._rate if self._rate else 0.0

    def take_level(self) -> float:
        """Peak level (0..1) since the last call - for a meter."""
        peak, self._peak = self._peak, 0.0
        return peak

    # --- the recording thread -------------------------------------------

    def _run(self) -> None:
        from . import wasapi
        from .app_windows import ProcessWatch

        com_joined = False
        stream = None
        handle = None
        writer = None
        watch = None
        try:
            com_joined = wasapi.com_initialize()
            try:
                stream = wasapi.open_capture(
                    self.source.kind, self.source.device_id, self.source.pid
                )
            except Exception as exc:  # noqa: BLE001 - reported to the user
                log.exception("Could not open %s", self.source)
                self._set(
                    state="failed",
                    error=f"Could not start recording {self.source.describe()}: "
                    + wasapi.describe_error(exc),
                )
                return

            self.wav_path.parent.mkdir(parents=True, exist_ok=True)
            handle = open(self.wav_path, "wb")  # noqa: SIM115 - closed below
            writer = wave.open(handle, "wb")
            writer.setnchannels(stream.channels)
            writer.setsampwidth(wasapi.SAMPLE_WIDTH)
            writer.setframerate(stream.sample_rate)
            self._rate = stream.sample_rate
            if self.source.kind == SOURCE_APP:
                watch = ProcessWatch(self.source.pid)

            self._started_at = time.monotonic()
            self._set(state="recording", path=self.wav_path)
            self._ready.set()
            self._capture_loop(stream, writer, handle, watch)
        except Exception as exc:  # noqa: BLE001
            log.exception("Recording failed")
            message = wasapi.describe_error(exc)
            if self._frames:
                # Keep what was captured; say why it ended early.
                self._note(f"Recording stopped early: {message}")
            else:
                self._set(state="failed", error=message)
        finally:
            self._stopped_at = self._stopped_at or time.monotonic()
            if stream is not None:
                stream.close()
            if writer is not None:
                writer.close()
            if handle is not None:
                handle.close()
            if watch is not None:
                watch.close()
            # Drop COM pointers before leaving the apartment they belong to.
            stream = None
            if com_joined:
                wasapi.com_uninitialize()
            self._ready.set()

        if self.state == "failed":
            self._discard_if_empty()
            return
        self._finish()

    def _capture_loop(self, stream, writer, handle, watch) -> None:
        bytes_per_frame = stream.block_align
        frame_limit = _WAV_LIMIT_BYTES // bytes_per_frame
        last_check = time.monotonic()
        heard_anything = False
        import numpy as np

        while not self._stop.is_set():
            for chunk in stream.read(100):
                # writeframes (not writeframesraw) rewrites the header sizes
                # each time, so the file on disk is always a complete WAV.
                writer.writeframes(chunk)
                self._frames += len(chunk) // bytes_per_frame
                if chunk:
                    samples = np.frombuffer(chunk, dtype="<i2")
                    peak = float(np.abs(samples).max()) / 32768.0 if samples.size else 0.0
                    if peak > self._peak:
                        self._peak = peak
                    heard_anything = heard_anything or peak > 0

            now = time.monotonic()
            if now - last_check >= 1.0:
                last_check = now
                handle.flush()
                if (
                    not heard_anything
                    and self.source.kind == SOURCE_MIC
                    and 5.0 <= self.elapsed < 6.0
                ):
                    # Real microphones always hiss a little. Exact zeros mean
                    # Windows is feeding silence, usually its privacy switch.
                    self._note(
                        "The microphone is sending pure silence. If that's "
                        "unexpected, check Settings → Privacy & security → "
                        "Microphone → Let desktop apps access your microphone."
                    )
                if watch is not None and not watch.alive():
                    self._note(f"{self.source.name or 'The app'} closed, so recording stopped.")
                    break
                if self._frames >= frame_limit:
                    self._note("Reached the 4 GB limit for one recording, so it stopped.")
                    break
                if free_space_gb(self.wav_path.parent) < MIN_FREE_GB / 2:
                    self._note("The drive is nearly full, so recording stopped.")
                    break
        self._stopped_at = time.monotonic()
        if stream.discontinuities:
            log.info("Capture reported %d discontinuities", stream.discontinuities)

    def _discard_if_empty(self) -> None:
        try:
            if self.wav_path.exists() and self._frames == 0:
                self.wav_path.unlink()
        except OSError:
            pass

    def _finish(self) -> None:
        if self._frames == 0:
            self._discard_if_empty()
            hint = (
                " No sound played while it was running."
                if self.source.kind != SOURCE_MIC else ""
            )
            self._set(state="failed", error="Nothing was recorded." + hint)
            return
        final = self.wav_path
        if self.compress:
            self._set(state="saving", save_progress=0.0)
            target = self.wav_path.with_suffix(".m4a")
            try:
                compress_to_m4a(
                    self.wav_path,
                    target,
                    progress=lambda value: self._set(save_progress=value),
                )
                self.wav_path.unlink()
                final = target
            except Exception:  # noqa: BLE001 - the WAV is still good
                log.exception("Compressing the recording failed; keeping the WAV")
                self._note("Could not compress the recording, so it was kept as WAV.")
                try:
                    target.unlink(missing_ok=True)
                except OSError:
                    pass
        self._set(state="done", path=final, save_progress=1.0)


# ------------------------------------------------------------- compression


def compress_to_m4a(
    source: Path,
    target: Path,
    progress: Callable[[float], None] | None = None,
) -> None:
    """Re-encode to AAC with PyAV. Speech needs far less than music bitrates."""
    import av

    with av.open(str(source)) as inp:
        in_stream = inp.streams.audio[0]
        channels = in_stream.codec_context.channels
        rate = in_stream.codec_context.sample_rate
        layout = "mono" if channels == 1 else "stereo"
        duration = float(inp.duration or 0) / 1_000_000 or None

        partial = target.with_name(target.stem + ".partial.m4a")
        with av.open(str(partial), "w", format="mp4") as out:
            stream = out.add_stream("aac", rate=rate)
            try:
                stream.layout = layout
            except (AttributeError, TypeError, ValueError):
                stream.codec_context.layout = layout
            stream.bit_rate = 64_000 if channels == 1 else 128_000
            resampler = av.AudioResampler(format="fltp", layout=layout, rate=rate)

            def write(frames) -> None:
                for frame in frames:
                    for packet in stream.encode(frame):
                        out.mux(packet)

            for frame in inp.decode(in_stream):
                write(resampler.resample(frame))
                if progress and duration and frame.time is not None:
                    progress(min(1.0, frame.time / duration))
            write(resampler.resample(None))
            for packet in stream.encode(None):
                out.mux(packet)

    if partial.stat().st_size == 0:
        raise RuntimeError("The compressed file came out empty")
    partial.replace(target)


# ------------------------------------------------------- recent recordings


@dataclass(frozen=True)
class RecordingInfo:
    path: Path
    modified: datetime
    size_bytes: int
    duration: float | None


_duration_cache: dict[tuple[str, float, int], float | None] = {}


def media_duration(path: Path) -> float | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    key = (str(path), stat.st_mtime, stat.st_size)
    if key not in _duration_cache:
        value: float | None = None
        try:
            import av

            with av.open(str(path)) as container:
                if container.duration:
                    value = container.duration / 1_000_000
        except Exception:  # noqa: BLE001 - unreadable files just show no length
            value = None
        _duration_cache[key] = value
    return _duration_cache[key]


def recent_recordings(
    folder: Path | None = None,
    limit: int = 12,
    exclude: set[Path] | None = None,
) -> list[RecordingInfo]:
    """Newest first. `exclude` hides a file that is still being written."""
    folder = folder or recordings_dir()
    exclude = exclude or set()
    try:
        candidates = [
            p for p in folder.iterdir()
            if p.is_file()
            and p.suffix.lower() in RECORDING_EXTENSIONS
            and ".partial" not in p.name
            and p not in exclude
        ]
    except OSError:
        return []
    entries = []
    for path in candidates:
        try:
            stat = path.stat()
        except OSError:
            continue
        entries.append((stat.st_mtime, stat.st_size, path))
    entries.sort(reverse=True)
    return [
        RecordingInfo(path, datetime.fromtimestamp(mtime), size, media_duration(path))
        for mtime, size, path in entries[:limit]
    ]


def remove_partial_files(folder: Path | None = None) -> None:
    """Delete half-written .m4a files left by quitting while one was saving.

    The WAV beside each one is only removed after compression completes, so
    nothing is lost; the WAV simply stays the recording.
    """
    folder = folder or recordings_dir()
    try:
        for path in folder.glob("*.partial.m4a"):
            path.unlink(missing_ok=True)
    except OSError:
        pass


def format_duration(seconds: float | None) -> str:
    if seconds is None:
        return "–:––"
    total = int(round(seconds))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def format_size(size: int) -> str:
    if size >= 1024 ** 3:
        return f"{size / 1024 ** 3:.1f} GB"
    if size >= 1024 ** 2:
        return f"{size / 1024 ** 2:.1f} MB"
    return f"{max(1, size // 1024)} KB"


# --------------------------------------------------------- command line


def _cli(argv: list[str]) -> int:  # pragma: no cover - manual hardware check
    import argparse

    parser = argparse.ArgumentParser(
        prog="python -m app.core.recorder",
        description="Check that Myna can record on this PC.",
    )
    parser.add_argument("--list", action="store_true", help="list devices and windows")
    parser.add_argument(
        "--test", choices=[SOURCE_MIC, SOURCE_SYSTEM, SOURCE_APP],
        help="record a short test clip",
    )
    parser.add_argument("--pid", type=int, default=0, help="process id for --test app")
    parser.add_argument("--seconds", type=float, default=5.0)
    parser.add_argument("--wav", action="store_true", help="keep the WAV, skip compression")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO)
    if not available():
        print("Recording is only available on Windows.")
        return 1

    from .app_windows import list_app_windows

    if args.list or not args.test:
        print(f"Recordings folder: {recordings_dir()}")
        print(f"Single-app capture supported: {app_capture_available()}")
        for kind, title in ((SOURCE_MIC, "Microphones"), (SOURCE_SYSTEM, "Outputs")):
            print(f"\n{title}:")
            for device in list_devices(kind):
                mark = "*" if device.is_default else " "
                print(f"  {mark} {device.name}")
        print("\nWindows (pid, exe, title):")
        for window in list_app_windows():
            print(f"  {window.pid:>6}  {window.exe:<24} {window.title[:60]}")
        if not args.test:
            return 0

    name = {SOURCE_MIC: "Microphone", SOURCE_SYSTEM: "Speakers"}.get(args.test, "")
    if args.test == SOURCE_APP:
        if not args.pid:
            print("--test app needs --pid (see --list)")
            return 2
        from .app_windows import process_exe

        name = Path(process_exe(args.pid)).stem or "App"
    recorder = Recorder(
        Source(args.test, pid=args.pid, name=f"Test {name}"), compress=not args.wav
    )
    try:
        recorder.start()
    except RecorderError as exc:
        print(f"Failed: {exc}")
        return 1
    print(f"Recording {recorder.source.describe()} for {args.seconds:g} s…")
    deadline = time.monotonic() + args.seconds
    loudest = 0.0
    while time.monotonic() < deadline and recorder.state == "recording":
        time.sleep(0.25)
        loudest = max(loudest, recorder.take_level())
    recorder.stop()
    recorder.wait()
    for note in recorder.take_notes():
        print(f"Note: {note}")
    if recorder.state != "done":
        print(f"Failed: {recorder.error}")
        return 1
    print(f"Saved {recorder.result_path}  ({recorder.recorded_seconds:.1f} s of audio, "
          f"loudest peak {loudest:.0%})")
    if loudest == 0:
        print("The clip is silent - was anything playing / speaking?")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(_cli(sys.argv[1:]))
