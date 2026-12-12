"""Measure the numbers hosted capacity and pricing depend on.

Transcribes a clip with each Whisper model on the GPU, with and without
batching, and times the CPU diarisation stage, then writes the raw results as
JSON plus a Markdown table. With --diarize-sweep it skips Whisper entirely and
measures diarisation settings alone, over a grid of thresholds and expected
speaker counts. It is meant to run on the reference machine
(GTX 1660 Ti 6 GB, Ryzen 5 4600H) and nowhere else - the numbers are only
meaningful for the hardware they were taken on.

Run on the real GPU:

    venv\\Scripts\\python.exe tools\\bench_hosted.py --audio samples\\lecture.mp3

Run the offline checks (no GPU, models or audio needed):

    venv\\Scripts\\python.exe tools\\bench_hosted.py --self-check

Nothing is installed or downloaded except the Whisper models themselves, which
go through the app's own watchdogged downloader into data\\models like the
desktop app does. Everything written stays under data\\.
"""

from __future__ import annotations

import argparse
import gc
import hashlib
import json
import os
import platform
import signal
import statistics
import subprocess
import sys
import threading
import time
import wave
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# Imported first and deliberately: paths.py redirects HF_HOME/HUGGINGFACE_HUB_CACHE
# to data\models\hf-cache at import time, and huggingface_hub reads those once,
# on its own first import. Anything imported before this would send multi-GB
# downloads to C:\Users instead.
from app.core import paths                              # noqa: E402
from app.core import whisper_models                     # noqa: E402

BENCH_MODELS = ("large-v3", "large-v3-turbo", "distil-large-v3")

# distil-large-v3 is English-only; asking it to auto-detect is not supported.
ENGLISH_ONLY = frozenset({"distil-large-v3"})

# The desktop default for CUDA, and the one SPEC §6 quotes throughput for.
COMPUTE_TYPE_CUDA = "int8_float16"
COMPUTE_TYPE_CPU = "int8"

# The VAD settings app/core/transcriber.py passes when VAD is on. Both the
# plain and the batched transcribe() accept them in faster-whisper 1.1.1, so
# every run gets the desktop pipeline's chunking rather than the library's
# 160 ms (unbatched) / 2000 ms (batched) defaults, which change the window count
# and therefore the capacity number.
VAD_PARAMETERS = {"min_silence_duration_ms": 500}

# Only used to size the download-progress display. large-v3-turbo is not in
# Myna's catalogue, so its figure is an estimate of the CTranslate2 repo size.
DOWNLOAD_GB = {"large-v3": 3.1, "distil-large-v3": 1.6, "large-v3-turbo": 1.6}
DOWNLOAD_GB_FALLBACK = 2.0

VRAM_SAMPLE_SECONDS = 0.5
VRAM_RETURN_TIMEOUT_S = 30.0
VRAM_RETURN_TOLERANCE_MB = 256.0

GIB = 1024 ** 3

# Set by the SIGINT handler so long-running loops can notice a Ctrl+C without
# the exception unwinding through a half-written result file.
_STOP = threading.Event()

TABLE_COLUMNS: list[tuple[str, str, str]] = [
    ("Model", "model", "s"),
    ("Mode", "mode", "s"),
    ("Batch", "batch_size", "s"),
    ("Load s", "load_s", "1f"),
    ("Transcribe s", "transcribe_s", "1f"),
    ("Min/audio h", "min_per_audio_hour", "2f"),
    ("Peak VRAM MB", "peak_vram_mb", "0f"),
    ("Over baseline MB", "peak_vram_over_baseline_mb", "0f"),
    ("VRAM returned", "vram_returned_to_baseline", "yesno"),
    ("Language", "language", "s"),
    ("Segments", "segments", "s"),
    ("Words", "words", "s"),
    ("Device", "device", "s"),
    ("Note", "note", "s"),
]

# The sweep table is separate from the capacity table: one row per
# (threshold, expected speakers) point, with the speech-share summary that
# picking a setting for lectures needs, not just a timing.
SWEEP_TABLE_COLUMNS: list[tuple[str, str, str]] = [
    ("Threshold", "threshold", "2f"),
    ("Expected", "expected_speakers_label", "s"),
    ("Wall s", "wall_s", "1f"),
    ("Speakers", "speakers_found", "s"),
    ("Turns", "speaker_turns", "s"),
    ("Median turn s", "median_turn_s", "2f"),
    ("Top 1 %", "top1_share_pct", "1f"),
    ("Top 2 %", "top2_share_pct", "1f"),
    ("Top labels (share of speech)", "top_labels_text", "s"),
    ("Note", "note", "s"),
]

SWEEP_TOP_LABELS = 5


# ---------------------------------------------------------------------------
# Pure helpers - all checked by --self-check
# ---------------------------------------------------------------------------


def clip_bounds(
    total_duration_s: float,
    start_minutes: float = 0.0,
    clip_minutes: float = 30.0,
) -> tuple[float, float]:
    """The [start, end) seconds of the clip to benchmark, clamped to the file.

    A clip length of zero or less means "to the end of the file" from start.
    """
    total = max(0.0, float(total_duration_s))
    start = min(max(0.0, float(start_minutes)) * 60.0, total)
    if clip_minutes is None or float(clip_minutes) <= 0:
        return start, total
    end = min(total, start + float(clip_minutes) * 60.0)
    return start, end


def minutes_per_audio_hour(transcribe_s: float | None, clip_s: float | None) -> float | None:
    """Minutes of processing needed for one hour of audio.

    This is the number SPEC §6 quotes as "6-10 minutes per hour" and the one
    capacity planning divides by. 600 s of work on a 1800 s clip is 20.
    """
    if transcribe_s is None or clip_s is None or clip_s <= 0:
        return None
    return float(transcribe_s) * 60.0 / float(clip_s)


def record_timings(
    run: dict[str, Any], transcribe_s: float | None, clip_s: float
) -> dict[str, Any]:
    """Store a measured transcription time and the ratio derived from it.

    Both fields are set here and nowhere else, so a run row can never carry a
    time without the min/audio-hour the table and capacity work read.
    """
    run["transcribe_s"] = transcribe_s
    run["min_per_audio_hour"] = minutes_per_audio_hour(transcribe_s, clip_s)
    return run


def format_diarization_timing(diar: dict[str, Any]) -> str:
    """Diarisation duration, with one-off setup kept out of it and shown apart."""
    wall = diar.get("wall_s")
    text = f"{float(wall):.1f} s" if isinstance(wall, (int, float)) else "—"
    setup = diar.get("setup_s")
    if isinstance(setup, (int, float)):
        state = "cold, models fetched" if diar.get("models_present_before") is False else "warm"
        text += f" (+ {float(setup):.2f} s setup, {state})"
    return text


def _cell(run: dict[str, Any], key: str, kind: str) -> str:
    if key == "note":
        value: Any = run.get("note") or run.get("error") or ""
    else:
        value = run.get(key)

    if value is None or value == "":
        return "—"
    if kind == "yesno":
        return "yes" if value else "no"
    if kind in ("1f", "2f", "0f") and isinstance(value, (int, float)):
        return format(float(value), ".0f" if kind == "0f" else ".1f" if kind == "1f" else ".2f")
    text = str(value).replace("|", "/").replace("\n", " ").strip()
    return text or "—"


def format_markdown_table(runs: list[dict[str, Any]]) -> str:
    """The results table, as Markdown. Empty runs still produce a header."""
    header = "| " + " | ".join(name for name, _key, _kind in TABLE_COLUMNS) + " |"
    rule = "|" + "|".join(" --- " for _ in TABLE_COLUMNS) + "|"
    lines = [header, rule]
    for run in runs:
        lines.append(
            "| " + " | ".join(_cell(run, key, kind) for _name, key, kind in TABLE_COLUMNS) + " |"
        )
    return "\n".join(lines)


def speaker_share_metrics(turns, top_n: int = SWEEP_TOP_LABELS) -> dict[str, Any]:
    """Speech time per label, and how concentrated that speech is.

    A lecture with one presenter should show a top-1 share near 100%; the
    defaults that produced 142 labels spread the same speech over dozens of
    labels, and these numbers show that. Durations are summed per label
    (sherpa-onnx returns non-overlapping turns sorted by start time).
    """
    totals: dict[str, float] = {}
    for turn in turns:
        span = max(0.0, float(turn.end) - float(turn.start))
        label = str(turn.speaker)
        totals[label] = totals.get(label, 0.0) + span

    total_s = sum(totals.values())
    ranked = sorted(totals.items(), key=lambda item: (-item[1], item[0]))
    labels = [
        {
            "label": label,
            "seconds": round(seconds, 3),
            "share": (seconds / total_s) if total_s > 0 else 0.0,
        }
        for label, seconds in ranked
    ]
    shares = [item["share"] for item in labels]
    return {
        "total_speech_s": round(total_s, 3),
        "labels_speaking": len(totals),
        "top_labels": labels[:top_n],
        "top1_share": shares[0] if shares else None,
        "top2_share": sum(shares[:2]) if shares else None,
    }


def median_turn_length(turns) -> float | None:
    """Median speaker-turn duration in seconds, or None when nothing was labelled."""
    spans = [max(0.0, float(turn.end) - float(turn.start)) for turn in turns]
    return float(statistics.median(spans)) if spans else None


def _share_pct(share: float | None) -> float | None:
    """A 0-1 share as a percentage to one decimal, or None when there is none."""
    return round(float(share) * 100.0, 1) if share is not None else None


def format_top_labels(labels: list[dict[str, Any]]) -> str:
    """'Speaker 1 42.3% / Speaker 2 21.0%' for the table's per-label column."""
    parts = []
    for item in labels:
        share = item.get("share")
        percent = f"{float(share) * 100:.1f}%" if isinstance(share, (int, float)) else "?"
        parts.append(f"{item.get('label')} {percent}")
    return " · ".join(parts)


def format_sweep_table(rows: list[dict[str, Any]]) -> str:
    """The sweep results table, as Markdown. Empty rows still produce a header."""
    header = "| " + " | ".join(name for name, _key, _kind in SWEEP_TABLE_COLUMNS) + " |"
    rule = "|" + "|".join(" --- " for _ in SWEEP_TABLE_COLUMNS) + "|"
    lines = [header, rule]
    for row in rows:
        lines.append(
            "| "
            + " | ".join(_cell(row, key, kind) for _name, key, kind in SWEEP_TABLE_COLUMNS)
            + " |"
        )
    return "\n".join(lines)


def _blank_sweep_row(threshold: float, expected_speakers: int) -> dict[str, Any]:
    expected = int(expected_speakers)
    return {
        "threshold": float(threshold),
        "expected_speakers": expected,
        "expected_speakers_label": "auto" if expected <= 0 else str(expected),
        "wall_s": None,
        "min_per_audio_hour": None,
        "speakers_found": None,
        "speaker_turns": None,
        "median_turn_s": None,
        "total_speech_s": None,
        "top1_share": None,
        "top2_share": None,
        "top1_share_pct": None,
        "top2_share_pct": None,
        "top_labels": [],
        "top_labels_text": None,
        "error": None,
        "note": None,
    }


def hf_cache_dir_name(repo_id: str) -> str:
    return "models--" + repo_id.replace("/", "--")


def resolve_repo(key: str, table: dict[str, str] | None = None) -> tuple[str, str]:
    """The Hugging Face repo to load for a model key, and where that came from.

    faster-whisper's own table is authoritative because it is what
    WhisperModel() will look up at load time: it maps "large-v3-turbo" to
    mobiuslabsgmbh/faster-whisper-large-v3-turbo, which app.core.whisper_models'
    Systran convention would get wrong. The convention is only the fallback,
    for a faster-whisper release that has no such table.
    """
    models = faster_whisper_model_table() if table is None else table
    if key in models:
        return models[key], "faster_whisper.utils._MODELS"
    return whisper_models.repo_id(key), "app.core.whisper_models.repo_id convention"


def faster_whisper_model_table() -> dict[str, str]:
    try:
        from faster_whisper.utils import _MODELS

        return dict(_MODELS)
    except Exception:
        return {}


def expected_download_bytes(key: str) -> int:
    choice = whisper_models.find_model(key)
    if choice is not None:
        return int(choice.download_gb * GIB)
    return int(DOWNLOAD_GB.get(key, DOWNLOAD_GB_FALLBACK) * GIB)


def hf_model_is_cached(root: Path, repo_id: str) -> bool:
    """True when this repo already has weights in the Hugging Face cache."""
    folder = Path(root) / hf_cache_dir_name(repo_id)
    return folder.is_dir() and any(folder.rglob("model.bin"))


def sha256_of(path: Path, chunk_size: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest()


# ---------------------------------------------------------------------------
# Machine and VRAM probing
# ---------------------------------------------------------------------------

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0


def _nvidia_smi(args: list[str], timeout: float = 5.0) -> str | None:
    try:
        proc = subprocess.run(
            ["nvidia-smi", *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            creationflags=_CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.strip()


def nvidia_memory_used_mb(gpu_index: int = 0) -> int | None:
    """Current VRAM in use on one GPU, in MB, or None when nvidia-smi is absent."""
    output = _nvidia_smi(
        [
            "--query-gpu=memory.used",
            "--format=csv,noheader,nounits",
            f"--id={gpu_index}",
        ]
    )
    if not output:
        return None
    first = output.splitlines()[0].strip()
    try:
        return int(float(first.split(",")[0]))
    except (ValueError, IndexError):
        return None


def nvidia_gpu_info(gpu_index: int = 0) -> dict[str, Any]:
    output = _nvidia_smi(
        [
            "--query-gpu=name,driver_version,memory.total",
            "--format=csv,noheader,nounits",
            f"--id={gpu_index}",
        ]
    )
    if not output:
        return {"available": False}
    parts = [part.strip() for part in output.splitlines()[0].split(",")]
    if len(parts) < 3:
        return {"available": False, "raw": output}
    return {
        "available": True,
        "name": parts[0],
        "driver_version": parts[1],
        "vram_total_mb": int(float(parts[2])),
    }


class VramSampler:
    """Peak VRAM, sampled from nvidia-smi on a background thread.

    Sampling rather than reading a counter is the only way to see peak use:
    CTranslate2 exposes no allocator statistics, and the peak during a batched
    run is what decides whether the card fits.
    """

    def __init__(self, interval: float = VRAM_SAMPLE_SECONDS, gpu_index: int = 0) -> None:
        self._interval = interval
        self._gpu_index = gpu_index
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._samples: list[int] = []
        self.baseline_mb: int | None = None

    def start(self) -> None:
        # Taken before the model loads, so "over baseline" excludes whatever
        # the desktop or a stale CUDA context was already holding.
        self.baseline_mb = nvidia_memory_used_mb(self._gpu_index)
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.wait(self._interval):
            used = nvidia_memory_used_mb(self._gpu_index)
            if used is not None:
                self._samples.append(used)

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=max(2.0, self._interval * 2))
        used = nvidia_memory_used_mb(self._gpu_index)
        if used is not None:
            self._samples.append(used)

    @property
    def peak_mb(self) -> int | None:
        return max(self._samples) if self._samples else None

    def peak_over_baseline_mb(self) -> int | None:
        peak = self.peak_mb
        if peak is None or self.baseline_mb is None:
            return None
        return peak - self.baseline_mb


def wait_for_vram_return(
    baseline_mb: int | None,
    timeout_s: float = VRAM_RETURN_TIMEOUT_S,
    tolerance_mb: float = VRAM_RETURN_TOLERANCE_MB,
    gpu_index: int = 0,
    samples: list[dict[str, Any]] | None = None,
) -> bool | None:
    """Wait until VRAM is back near the pre-load baseline.

    Without this the next model can be measured while the previous one's
    memory is still resident, which makes every number after the first wrong.
    Every reading taken during the wait is appended to `samples` as
    {"t_s", "mb"}, so a timeout can be read as a slow drain or a hold.
    """
    if baseline_mb is None:
        return None
    started = time.monotonic()
    deadline = started + timeout_s
    while True:
        used = nvidia_memory_used_mb(gpu_index)
        if used is not None and samples is not None:
            samples.append({"t_s": round(time.monotonic() - started, 2), "mb": used})
        if used is not None and used <= baseline_mb + tolerance_mb:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(VRAM_SAMPLE_SECONDS)


def _cpu_name() -> str:
    if sys.platform == "win32":
        try:
            import winreg

            key = winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
            )
            with key:
                return str(winreg.QueryValueEx(key, "ProcessorNameString")[0]).strip()
        except OSError:
            pass
    return platform.processor() or platform.machine() or "unknown"


def _package_version(name: str) -> str | None:
    try:
        from importlib.metadata import version

        return version(name)
    except Exception:
        return None


def machine_info(gpu_index: int = 0) -> dict[str, Any]:
    gpu = nvidia_gpu_info(gpu_index)
    return {
        "gpu_index": gpu_index,
        "gpu_name": gpu.get("name"),
        "gpu_driver": gpu.get("driver_version"),
        "gpu_vram_total_mb": gpu.get("vram_total_mb"),
        "nvidia_smi_available": bool(gpu.get("available")),
        "cpu_name": _cpu_name(),
        "cpu_logical_cores": os.cpu_count(),
        "python": platform.python_version(),
        "faster_whisper": _package_version("faster-whisper"),
        "ctranslate2": _package_version("ctranslate2"),
        "sherpa_onnx": _package_version("sherpa-onnx"),
        "platform": platform.platform(),
        "datetime": datetime.now().isoformat(timespec="seconds"),
        "install_dir": str(paths.INSTALL_DIR),
        "data_dir": str(paths.data_dir()),
        "models_root": str(paths.models_root()),
    }


# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------


def _split_csv(text: str) -> list[str]:
    return [part.strip() for part in text.split(",") if part.strip()]


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Benchmark Whisper and diarisation on this machine and write the "
            "numbers to data\\bench. Writes nothing outside data\\."
        )
    )
    parser.add_argument("--audio", help="media file to benchmark (required unless --self-check)")
    parser.add_argument(
        "--clip-minutes",
        type=float,
        default=30.0,
        help="length of the clip to use, in minutes (0 or less means to the end; default 30)",
    )
    parser.add_argument(
        "--clip-start-minutes",
        type=float,
        default=0.0,
        help="where the clip starts, in minutes (default 0)",
    )
    parser.add_argument(
        "--models",
        default=",".join(BENCH_MODELS),
        help=f"comma-separated model keys (default {','.join(BENCH_MODELS)})",
    )
    parser.add_argument(
        "--batched",
        default="off,on",
        help=(
            "comma-separated modes: off (plain transcribe) and/or on "
            "(BatchedInferencePipeline); default off,on"
        ),
    )
    parser.add_argument(
        "--batch-size", type=int, default=8, help="batched pipeline batch size (default 8)"
    )
    parser.add_argument(
        "--beam-size", type=int, default=5, help="beam size for every run (default 5)"
    )
    parser.add_argument(
        "--no-diarize", action="store_true", help="skip the sherpa-onnx diarisation run"
    )
    parser.add_argument(
        "--diarize-only",
        action="store_true",
        help="run only the diarisation benchmark (no Whisper models loaded)",
    )
    parser.add_argument(
        "--diarize-sweep",
        action="store_true",
        help=(
            "measure diarisation settings only, over a grid of thresholds and "
            "expected speaker counts (no Whisper runs, CPU only)"
        ),
    )
    parser.add_argument(
        "--thresholds",
        default="0.5,0.6,0.7,0.8,0.9",
        help=(
            "comma-separated clustering thresholds for --diarize-sweep "
            "(default 0.5,0.6,0.7,0.8,0.9)"
        ),
    )
    parser.add_argument(
        "--expected-speakers",
        default="0,2,3",
        help=(
            "comma-separated expected speaker counts for --diarize-sweep, "
            "0 meaning automatic (default 0,2,3)"
        ),
    )
    parser.add_argument(
        "--out-dir",
        default="data/bench",
        help="where the .json and .md results go (must be inside data/; default data\\bench)",
    )
    parser.add_argument(
        "--self-check",
        action="store_true",
        help=(
            "run the offline checks for the pure helpers and exit "
            "(no GPU, models or audio needed)"
        ),
    )

    args = parser.parse_args(argv)

    if args.diarize_only and args.no_diarize:
        parser.error("--diarize-only and --no-diarize cannot be used together")
    if args.diarize_sweep and args.no_diarize:
        parser.error("--diarize-sweep and --no-diarize cannot be used together")
    if args.diarize_sweep and args.diarize_only:
        parser.error("--diarize-sweep and --diarize-only cannot be used together")

    args.model_list = _split_csv(args.models)
    if not args.model_list:
        parser.error("--models must name at least one model")

    args.mode_list = []
    for token in _split_csv(args.batched):
        if token not in ("off", "on"):
            parser.error(f"--batched takes 'off' and/or 'on', not {token!r}")
        args.mode_list.append(token == "on")
    if not args.mode_list:
        parser.error("--batched must name at least one mode")

    if args.batch_size < 1:
        parser.error("--batch-size must be at least 1")
    if args.beam_size < 1:
        parser.error("--beam-size must be at least 1")

    args.threshold_list = []
    for token in _split_csv(args.thresholds):
        try:
            threshold = float(token)
        except ValueError:
            parser.error(f"--thresholds takes numbers, not {token!r}")
        if not 0.0 < threshold <= 1.0:
            parser.error(f"--thresholds values must be in (0, 1], not {threshold}")
        args.threshold_list.append(threshold)
    if not args.threshold_list:
        parser.error("--thresholds must name at least one value")

    args.expected_speaker_list = []
    for token in _split_csv(args.expected_speakers):
        try:
            expected = int(token)
        except ValueError:
            parser.error(f"--expected-speakers takes whole numbers, not {token!r}")
        if expected < 0:
            parser.error(f"--expected-speakers values must be 0 or more, not {expected}")
        args.expected_speaker_list.append(expected)
    if not args.expected_speaker_list:
        parser.error("--expected-speakers must name at least one value")

    return args


# ---------------------------------------------------------------------------
# Audio
# ---------------------------------------------------------------------------


def decode_media(media_path: Path):
    """Decode the whole file once to 16 kHz mono float32 and report its length."""
    from faster_whisper import decode_audio

    audio = decode_audio(str(media_path), sampling_rate=16000)
    return audio, float(len(audio)) / 16000.0


def slice_clip(audio, start_s: float, end_s: float):
    import numpy as np

    start_sample = max(0, int(round(start_s * 16000)))
    end_sample = max(start_sample, int(round(end_s * 16000)))
    return np.ascontiguousarray(audio[start_sample:end_sample])


def write_wav_16k(path: Path, audio) -> None:
    """Write the clip as a plain 16-bit WAV so diarisation can read it.

    app.core.diarization.diarize() decodes the media file itself, and the
    clipping happens in memory here, so the clip has to exist as a file for it.
    """
    import numpy as np

    pcm = (np.clip(audio, -1.0, 1.0) * 32767.0).astype(np.int16)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(16000)
        handle.writeframes(pcm.tobytes())


# ---------------------------------------------------------------------------
# Model preparation
# ---------------------------------------------------------------------------


def _progress_printer(label: str) -> Callable[[float, str], None]:
    last = {"pct": -10}

    def on_progress(fraction: float, text: str) -> None:
        pct = int(max(0.0, min(1.0, fraction)) * 10) * 10
        if pct != last["pct"]:
            last["pct"] = pct
            print(f"  {text}", flush=True)

    return on_progress


def ensure_model_cached(
    key: str,
    repo_id: str,
    root: Path,
    log: Callable[[str], None],
) -> None:
    """Fetch the weights through the app's watchdogged downloader if needed.

    Going through download_with_watchdog is the point: a single stuck CDN
    connection has been observed to hold a plain huggingface_hub download open
    forever with zero bytes and no exception, which would hang the benchmark.
    """
    if hf_model_is_cached(root, repo_id):
        return

    from app.core.model_cache import download_with_watchdog

    log(f"Downloading {key} ({repo_id}) into {root}. This happens once.")
    download_with_watchdog(
        "whisper",
        repo_id,
        root,
        expected_download_bytes(key),
        on_progress=_progress_printer(key),
        should_cancel=_STOP.is_set,
        log=log,
        label=f"Downloading {key}",
    )
    if not hf_model_is_cached(root, repo_id):
        raise RuntimeError(f"{key} downloaded but no model.bin was found under {root}")


# ---------------------------------------------------------------------------
# Transcription benchmark
# ---------------------------------------------------------------------------


def _blank_run(
    model_key: str,
    mode: str,
    batch_size: int | None,
    repo_id: str,
) -> dict[str, Any]:
    return {
        "model": model_key,
        "mode": mode,
        "batch_size": batch_size,
        "device": None,
        "compute_type": None,
        "load_s": None,
        "transcribe_s": None,
        "min_per_audio_hour": None,
        "peak_vram_mb": None,
        "peak_vram_over_baseline_mb": None,
        "vram_baseline_mb": None,
        "vram_returned_to_baseline": None,
        "vram_return_samples": None,
        "language": None,
        "segments": None,
        "words": None,
        "sample_text": None,
        "error": None,
        "repo": repo_id,
        "device_fallback": False,
        "note": None,
    }


def run_whisper(
    key: str,
    repo_id: str,
    mode: str,
    args: argparse.Namespace,
    clip,
    clip_s: float,
    root: Path,
    gpu_index: int,
    log: Callable[[str], None],
) -> dict[str, Any]:
    """Load one model, transcribe the clip one way, and return its row."""
    from faster_whisper import BatchedInferencePipeline, WhisperModel

    batched = mode == "batched"
    run = _blank_run(key, mode, args.batch_size if batched else None, repo_id)

    sampler = VramSampler(gpu_index=gpu_index)
    sampler.start()

    model = None
    try:
        started = time.perf_counter()
        try:
            model = WhisperModel(
                repo_id,
                device="cuda",
                compute_type=COMPUTE_TYPE_CUDA,
                download_root=str(root),
            )
            run["device"] = "cuda"
            run["compute_type"] = COMPUTE_TYPE_CUDA
        except Exception as exc:  # noqa: BLE001 - any CUDA failure means fall back
            # The app itself falls back here, and so must the benchmark, but a
            # CPU number labelled as a GPU number would silently poison the
            # capacity case, so it is marked in every output.
            warning = f"CUDA load failed ({type(exc).__name__}: {exc}) - falling back to CPU."
            log("")
            log("!! " + warning)
            log("!! These numbers will be CPU numbers, not GPU numbers.")
            model = WhisperModel(
                repo_id,
                device="cpu",
                compute_type=COMPUTE_TYPE_CPU,
                download_root=str(root),
            )
            run["device"] = "cpu"
            run["compute_type"] = COMPUTE_TYPE_CPU
            run["device_fallback"] = True
            run["note"] = "CPU FALLBACK - CUDA load failed; not a GPU number"
        run["load_s"] = time.perf_counter() - started

        kwargs: dict[str, Any] = {
            "language": "en" if key in ENGLISH_ONLY else None,
            "beam_size": args.beam_size,
            "vad_filter": True,
            "vad_parameters": dict(VAD_PARAMETERS),
            "word_timestamps": True,
            "condition_on_previous_text": False,
        }

        started = time.perf_counter()
        if batched:
            segment_iter, info = BatchedInferencePipeline(model).transcribe(
                clip, batch_size=args.batch_size, **kwargs
            )
        else:
            segment_iter, info = model.transcribe(clip, **kwargs)
        # The generator is lazy: all the work happens in this loop, so the
        # clock must run until it is exhausted.
        segments = list(segment_iter)
        record_timings(run, time.perf_counter() - started, clip_s)

        run["language"] = getattr(info, "language", None)
        run["segments"] = len(segments)
        run["words"] = sum(len(segment.words or []) for segment in segments)
        text = " ".join(segment.text.strip() for segment in segments).strip()
        run["sample_text"] = text[:300]
        log(
            f"  {key} {mode}: {run['transcribe_s']:.1f} s, "
            f"{minutes_per_audio_hour(run['transcribe_s'], clip_s):.2f} min/audio h, "
            f"{len(segments)} segments, {run['words']} words"
        )
    except Exception as exc:  # noqa: BLE001 - one bad run must not stop the rest
        run["error"] = f"{type(exc).__name__}: {exc}"
        log(f"  {key} {mode} FAILED: {run['error']}")
    finally:
        if model is not None:
            del model
        model = None
        gc.collect()
        sampler.stop()

    run["peak_vram_mb"] = sampler.peak_mb
    run["peak_vram_over_baseline_mb"] = sampler.peak_over_baseline_mb()
    run["vram_baseline_mb"] = sampler.baseline_mb
    # The readings taken while waiting, so a "did not return" note can be read
    # as a slow drain or a hold instead of being taken on trust.
    return_samples: list[dict[str, Any]] = []
    run["vram_returned_to_baseline"] = wait_for_vram_return(
        sampler.baseline_mb, gpu_index=gpu_index, samples=return_samples
    )
    run["vram_return_samples"] = return_samples or None
    if run["peak_vram_mb"] is None:
        run["note"] = run["note"] or "no nvidia-smi VRAM samples"
    elif run["vram_returned_to_baseline"] is False:
        message = (
            f"VRAM did not return to baseline within {VRAM_RETURN_TIMEOUT_S:.0f} s"
        )
        run["note"] = f"{run['note']}; {message}" if run["note"] else message
        log(f"  {key} {mode}: {message}")
    return run


# ---------------------------------------------------------------------------
# Diarisation benchmark
# ---------------------------------------------------------------------------


def run_diarization(
    clip,
    clip_s: float,
    stamp: str,
    log: Callable[[str], None],
) -> dict[str, Any]:
    """Time sherpa-onnx on the same clip. It runs on the CPU, by design.

    The model download and the clip WAV are one-off setup, so they happen
    before the clock starts and are reported as their own number: a cold run
    would otherwise be inflated by a 48 MB download that a real job pays once.
    """
    from app.core import diarization

    result: dict[str, Any] = {
        "enabled": True,
        "ran": False,
        "setup_s": None,
        "models_present_before": None,
        "wall_s": None,
        "min_per_audio_hour": None,
        "speakers_found": None,
        "speaker_turns": None,
        "cpu_name": _cpu_name(),
        "cpu_logical_cores": os.cpu_count(),
        # diarize() builds its recogniser with app.core.diarization._build_recogniser,
        # whose num_threads default is 4. It is not a benchmark flag, so it is
        # recorded here rather than varied.
        "sherpa_threads": 4,
        "sherpa_threads_source": "app/core/diarization.py _build_recogniser default",
        "clip_wav": None,
        "error": None,
    }

    wav_path = paths.data_dir() / "tmp" / f"bench-clip-{stamp}.wav"
    try:
        started = time.perf_counter()
        result["models_present_before"] = diarization.models_present()
        diarization.ensure_models(log=log)
        write_wav_16k(wav_path, clip)
        result["setup_s"] = time.perf_counter() - started

        result["clip_wav"] = str(wav_path)
        started = time.perf_counter()
        turns = diarization.diarize(wav_path, should_cancel=_STOP.is_set, log=log)
        result["wall_s"] = time.perf_counter() - started
        result["ran"] = True
        result["speaker_turns"] = len(turns)
        result["speakers_found"] = len({turn.speaker for turn in turns})
        result["min_per_audio_hour"] = minutes_per_audio_hour(result["wall_s"], clip_s)
        log(
            f"  diarisation: {result['wall_s']:.1f} s "
            f"(setup {result['setup_s']:.2f} s), "
            f"{result['speakers_found']} speaker(s), "
            f"{result['min_per_audio_hour']:.2f} min/audio h"
        )
    except Exception as exc:  # noqa: BLE001 - recorded, benchmark continues
        result["error"] = f"{type(exc).__name__}: {exc}"
        log(f"  diarisation FAILED: {result['error']}")
    finally:
        # The only file this script ever deletes: the clip WAV it created.
        wav_path.unlink(missing_ok=True)
    return result


# ---------------------------------------------------------------------------
# Diarisation settings sweep
# ---------------------------------------------------------------------------


def _sweep_state(
    args: argparse.Namespace,
    machine: dict[str, Any],
    audio_info: dict[str, Any],
    clip_s: float,
) -> dict[str, Any]:
    """The JSON document the sweep writes, before any point has run."""
    return {
        "title": "Diarisation settings sweep",
        "machine": machine,
        "audio": audio_info,
        "settings": {
            "mode": "diarize-sweep",
            "thresholds": list(args.threshold_list),
            "expected_speakers": list(args.expected_speaker_list),
            "threshold_source": (
                "app/core/diarization.py diarize(threshold=...) -> FastClusteringConfig"
            ),
            "expected_speakers_source": (
                "app/core/diarization.py _label_speakers (top N kept, the rest -> Misc)"
            ),
            "num_clusters": -1,
            "num_clusters_source": (
                "app/core/diarization.py _build_recogniser (the threshold decides the count)"
            ),
            "sherpa_threads": 4,
            "sherpa_threads_source": "app/core/diarization.py _build_recogniser default",
            "clip_start_minutes": args.clip_start_minutes,
            "clip_minutes": args.clip_minutes,
            "clip_duration_s": clip_s,
            "setup_s": None,
            "models_present_before": None,
            "clip_wav": None,
        },
        "diarization_sweep": [],
        "notes": [
            "The threshold goes to FastClusteringConfig with num_clusters=-1, so "
            "it decides how many clusters the audio is split into.",
            "expected_speakers is applied after clustering: the top N clusters by "
            "speaking time keep their labels and every other cluster is merged "
            "into Misc. It does not change the clustering, so it only relabels.",
            "Share of speech is summed speaker-turn duration per label divided by "
            "the summed duration of all turns.",
        ],
    }


def run_diarize_sweep(
    args: argparse.Namespace,
    machine: dict[str, Any],
    audio_info: dict[str, Any],
    clip,
    clip_s: float,
    out_dir: Path,
    stamp: str,
) -> int:
    """Time diarize() over the threshold x expected-speakers grid. CPU only."""
    from app.core import diarization

    state = _sweep_state(args, machine, audio_info, clip_s)
    settings = state["settings"]

    wav_path = paths.data_dir() / "tmp" / f"bench-sweep-clip-{stamp}.wav"
    try:
        started = time.perf_counter()
        settings["models_present_before"] = diarization.models_present()
        diarization.ensure_models(log=_log)
        write_wav_16k(wav_path, clip)
        settings["setup_s"] = time.perf_counter() - started
        settings["clip_wav"] = str(wav_path)

        json_path, _md_path = write_results(state, out_dir, stamp, prefix="diarize-sweep")
        _log(f"Writing results to {json_path}")
        _log(
            f"Setup (models + {clip_s / 60:.2f} min clip WAV) took "
            f"{settings['setup_s']:.2f} s, outside every wall time"
        )
        for threshold in args.threshold_list:
            for expected_speakers in args.expected_speaker_list:
                row = run_sweep_point(wav_path, clip_s, threshold, expected_speakers, _log)
                state["diarization_sweep"].append(row)
                write_results(state, out_dir, stamp, prefix="diarize-sweep")
    except KeyboardInterrupt:
        _log("\nInterrupted - writing what has been measured so far.")
        write_results(state, out_dir, stamp, prefix="diarize-sweep")
        _log("\n" + format_sweep_table(state["diarization_sweep"]))
        return 130
    finally:
        # The only file this script ever deletes: the clip WAV it created.
        wav_path.unlink(missing_ok=True)

    json_path, md_path = write_results(state, out_dir, stamp, prefix="diarize-sweep")
    _log("")
    _log(format_sweep_table(state["diarization_sweep"]))
    _log("")
    _log(f"JSON: {json_path}")
    _log(f"Markdown: {md_path}")
    return 0


def run_sweep_point(
    wav_path: Path,
    clip_s: float,
    threshold: float,
    expected_speakers: int,
    log: Callable[[str], None],
) -> dict[str, Any]:
    """One diarize() call at one setting, measured and summarised."""
    from app.core import diarization

    row = _blank_sweep_row(threshold, expected_speakers)
    started = time.perf_counter()
    try:
        turns = diarization.diarize(
            wav_path,
            expected_speakers=int(expected_speakers),
            threshold=float(threshold),
            should_cancel=_STOP.is_set,
        )
    except Exception as exc:  # noqa: BLE001 - one bad point must not stop the sweep
        row["error"] = f"{type(exc).__name__}: {exc}"
        log(
            f"  threshold {threshold:.2f}, expected {row['expected_speakers_label']}: "
            f"FAILED: {row['error']}"
        )
        return row

    row["wall_s"] = time.perf_counter() - started
    row["min_per_audio_hour"] = minutes_per_audio_hour(row["wall_s"], clip_s)
    row["speaker_turns"] = len(turns)
    metrics = speaker_share_metrics(turns)
    row["speakers_found"] = metrics["labels_speaking"]
    row["total_speech_s"] = metrics["total_speech_s"]
    row["top_labels"] = metrics["top_labels"]
    row["top_labels_text"] = format_top_labels(metrics["top_labels"])
    row["top1_share"] = metrics["top1_share"]
    row["top2_share"] = metrics["top2_share"]
    row["top1_share_pct"] = _share_pct(metrics["top1_share"])
    row["top2_share_pct"] = _share_pct(metrics["top2_share"])
    row["median_turn_s"] = median_turn_length(turns)
    median = row["median_turn_s"]
    median_text = f"{median:.2f} s" if median is not None else "-"
    if row["top1_share_pct"] is None or row["top2_share_pct"] is None:
        share_text = "no labelled speech"
    else:
        share_text = (
            f"top 1 {row['top1_share_pct']:.1f}% / top 2 {row['top2_share_pct']:.1f}%"
        )
    log(
        f"  threshold {threshold:.2f}, expected {row['expected_speakers_label']}: "
        f"{row['wall_s']:.1f} s, {row['speakers_found']} speaker(s), "
        f"{row['speaker_turns']} turn(s), median {median_text}, {share_text}"
    )
    return row


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------


def _summarise_machine(machine: dict[str, Any]) -> str:
    parts = []
    if machine.get("gpu_name"):
        parts.append(
            f"{machine['gpu_name']} (driver {machine.get('gpu_driver') or '?'}, "
            f"{machine.get('gpu_vram_total_mb') or '?'} MB)"
        )
    else:
        parts.append("no NVIDIA GPU detected (nvidia-smi unavailable)")
    parts.append(f"{machine.get('cpu_name')} ({machine.get('cpu_logical_cores')} threads)")
    parts.append(f"Python {machine.get('python')}")
    parts.append(f"faster-whisper {machine.get('faster_whisper') or '?'}")
    parts.append(f"ctranslate2 {machine.get('ctranslate2') or '?'}")
    return " · ".join(parts)


def build_sweep_markdown(state: dict[str, Any]) -> str:
    machine = state.get("machine", {})
    audio = state.get("audio", {})
    settings = state.get("settings", {})
    rows = state.get("diarization_sweep", [])

    lines = [
        f"# Diarisation settings sweep — {machine.get('datetime', '')}",
        "",
    ]
    lines.append(f"**Machine.** {_summarise_machine(machine)}")
    lines.append("")
    if audio:
        lines.append(
            f"**Audio.** {audio.get('file')} · sha256 `{audio.get('sha256')}` · "
            f"{audio.get('duration_s'):.1f} s total · clip "
            f"{audio.get('clip_start_s'):.1f}–{audio.get('clip_end_s'):.1f} s "
            f"({audio.get('clip_duration_s', 0) / 60:.2f} min)"
        )
        lines.append("")
    setup = settings.get("setup_s")
    lines.append(
        "**Settings.** thresholds "
        + ", ".join(f"{value:g}" for value in settings.get("thresholds", []))
        + " · expected speakers "
        + ", ".join(
            "auto" if value <= 0 else str(value)
            for value in settings.get("expected_speakers", [])
        )
        + " · automatic clustering (num_clusters=-1) · "
        f"{settings.get('sherpa_threads')} sherpa-onnx threads · "
        + (
            f"setup {float(setup):.2f} s outside every wall time"
            if isinstance(setup, (int, float))
            else "setup time not recorded"
        )
    )
    lines.append("")
    lines.append(format_sweep_table(rows))
    lines.append("")
    notes = state.get("notes") or []
    if notes:
        lines.append("**Notes**")
        for note in notes:
            lines.append(f"- {note}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def build_markdown(state: dict[str, Any]) -> str:
    if state.get("diarization_sweep") is not None:
        return build_sweep_markdown(state)
    machine = state.get("machine", {})
    audio = state.get("audio", {})
    settings = state.get("settings", {})
    runs = state.get("runs", [])
    diar = state.get("diarization") or {}

    lines = [f"# Hosted capacity benchmark — {machine.get('datetime', '')}", ""]
    lines.append(f"**Machine.** {_summarise_machine(machine)}")
    lines.append("")

    if audio:
        lines.append(
            f"**Audio.** {audio.get('file')} · sha256 `{audio.get('sha256')}` · "
            f"{audio.get('duration_s'):.1f} s total · clip "
            f"{audio.get('clip_start_s'):.1f}–{audio.get('clip_end_s'):.1f} s "
            f"({audio.get('clip_duration_s', 0) / 60:.2f} min)"
        )
        lines.append("")

    vad_ms = (settings.get("vad_parameters") or {}).get("min_silence_duration_ms")
    vad_text = "VAD on" + (f" (min silence {vad_ms} ms)" if vad_ms is not None else "")
    lines.append(
        "**Settings.** compute "
        f"{settings.get('compute_type')} on CUDA · beam {settings.get('beam_size')} · "
        f"batch {settings.get('batch_size')} · {vad_text} · word timestamps on · "
        "condition_on_previous_text off"
    )
    lines.append("")
    lines.append(format_markdown_table(runs))
    lines.append("")

    if diar:
        if diar.get("ran"):
            lines.append(
                f"**Diarisation.** {format_diarization_timing(diar)} · "
                f"{diar.get('min_per_audio_hour', 0):.2f} min/audio hour · "
                f"{diar.get('speakers_found')} speaker(s) · "
                f"{diar.get('cpu_name')} · {diar.get('cpu_logical_cores')} logical cores · "
                f"{diar.get('sherpa_threads')} sherpa-onnx threads"
            )
        elif diar.get("error"):
            lines.append(f"**Diarisation.** FAILED — {diar['error']}")
        else:
            lines.append("**Diarisation.** not run")
        lines.append("")

    notes = state.get("notes") or []
    if notes:
        lines.append("**Notes**")
        for note in notes:
            lines.append(f"- {note}")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def write_results(
    state: dict[str, Any], out_dir: Path, stamp: str, prefix: str = "bench"
) -> tuple[Path, Path]:
    """Write both files. Called after every run so a later crash keeps earlier data."""
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / f"{prefix}-{stamp}.json"
    md_path = out_dir / f"{prefix}-{stamp}.md"
    json_path.write_text(
        json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    md_path.write_text(build_markdown(state), encoding="utf-8")
    return json_path, md_path


def resolve_out_dir(spec: str) -> Path:
    """Resolve --out-dir and refuse anything outside the app's data folder."""
    candidate = Path(spec)
    if not candidate.is_absolute():
        candidate = paths.INSTALL_DIR / candidate
    candidate = candidate.resolve()
    data_root = paths.data_dir().resolve()
    if candidate != data_root and data_root not in candidate.parents:
        raise SystemExit(
            f"--out-dir must be inside {data_root} "
            f"(nothing may be written outside it): {candidate}"
        )
    return candidate


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def _log(message: str) -> None:
    print(message, flush=True)


def _install_interrupt_handler() -> None:
    def handler(_signum, _frame) -> None:
        _STOP.set()
        raise KeyboardInterrupt

    try:
        signal.signal(signal.SIGINT, handler)
    except (ValueError, OSError):
        pass


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    if args.self_check:
        return self_check()

    if not args.audio:
        print("error: --audio is required (or use --self-check)", file=sys.stderr)
        return 2

    _install_interrupt_handler()
    out_dir = resolve_out_dir(args.out_dir)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    gpu_index = 0

    machine = machine_info(gpu_index)
    _log(f"Machine: {_summarise_machine(machine)}")

    media_path = Path(args.audio).resolve()
    if not media_path.is_file():
        print(f"error: audio file not found: {media_path}", file=sys.stderr)
        return 2

    _log(f"Hashing {media_path.name}…")
    digest = sha256_of(media_path)

    _log("Decoding audio…")
    decoded, full_s = decode_media(media_path)
    start_s, end_s = clip_bounds(full_s, args.clip_start_minutes, args.clip_minutes)
    if end_s - start_s < 1.0:
        print(
            f"error: the clip is only {end_s - start_s:.1f} s long "
            f"(file is {full_s:.1f} s, start {start_s:.1f} s)",
            file=sys.stderr,
        )
        return 2
    clip = slice_clip(decoded, start_s, end_s)
    clip_s = float(len(clip)) / 16000.0
    del decoded

    audio_info = {
        "file": media_path.name,
        "path": str(media_path),
        "sha256": digest,
        "duration_s": full_s,
        "clip_start_s": start_s,
        "clip_end_s": end_s,
        "clip_duration_s": clip_s,
        "sampling_rate": 16000,
        "channels": 1,
    }
    _log(
        f"Audio: {media_path.name}, {full_s:.1f} s total, clip "
        f"{start_s:.1f}-{end_s:.1f} s ({clip_s / 60:.2f} min)"
    )

    if args.diarize_sweep:
        _log("\nDiarisation settings sweep (CPU only, no Whisper runs)")
        return run_diarize_sweep(args, machine, audio_info, clip, clip_s, out_dir, stamp)

    # CUDA is only needed for the Whisper part; the sweep above never touches it.
    from app.core.cuda_setup import cuda_available, ensure_cuda_dlls

    ensure_cuda_dlls()
    has_cuda = cuda_available()
    if not has_cuda:
        _log(
            "!! CTranslate2 sees no CUDA device. Every Whisper run will fall back "
            "to the CPU and be labelled as such - these are not GPU numbers."
        )

    # Resolve every repo before measuring, so a bad model name fails early.
    repos: dict[str, dict[str, str]] = {}
    notes: list[str] = []
    for key in args.model_list:
        repo_id, source = resolve_repo(key)
        repos[key] = {"repo": repo_id, "source": source}
        notes.append(f"{key}: {repo_id} (resolved from {source})")
    for key, info in repos.items():
        if info["source"] != "faster_whisper.utils._MODELS":
            notes.append(
                f"WARNING: {key} was not in faster-whisper's model table; the repo "
                f"came from the Systran naming convention and may not exist."
            )

    state: dict[str, Any] = {
        "machine": machine,
        "audio": audio_info,
        "settings": {
            "compute_type": COMPUTE_TYPE_CUDA,
            "compute_type_cpu_fallback": COMPUTE_TYPE_CPU,
            "beam_size": args.beam_size,
            "batch_size": args.batch_size,
            "vad_filter": True,
            "vad_parameters": dict(VAD_PARAMETERS),
            "vad_parameters_source": "app/core/transcriber.py Transcriber.transcribe",
            "word_timestamps": True,
            "condition_on_previous_text": False,
            "models": args.model_list,
            "modes": ["batched" if on else "unbatched" for on in args.mode_list],
            "clip_start_minutes": args.clip_start_minutes,
            "clip_minutes": args.clip_minutes,
            "gpu_index": gpu_index,
            "vram_sample_seconds": VRAM_SAMPLE_SECONDS,
            "vram_return_timeout_s": VRAM_RETURN_TIMEOUT_S,
            "model_repos": repos,
            "cuda_available": has_cuda,
        },
        "runs": [],
        "diarization": None,
        "notes": notes,
    }

    json_path, md_path = write_results(state, out_dir, stamp)
    _log(f"Writing results to {json_path}")

    root = paths.whisper_models_dir()
    try:
        from app.core.model_cache import clear_stale_locks

        # Same hygiene the app does at startup: an abandoned lock from an
        # earlier force quit otherwise blocks the download forever.
        clear_stale_locks(root, log=_log)
    except Exception:  # noqa: BLE001 - only a convenience, never fatal
        pass

    try:
        if not args.diarize_only:
            for key in args.model_list:
                repo_id = repos[key]["repo"]
                _log(f"\n{key} ({repo_id})")
                try:
                    ensure_model_cached(key, repo_id, root, _log)
                except Exception as exc:  # noqa: BLE001 - recorded, keep going
                    for batched in args.mode_list:
                        run = _blank_run(
                            key,
                            "batched" if batched else "unbatched",
                            args.batch_size if batched else None,
                            repo_id,
                        )
                        run["error"] = f"download failed: {type(exc).__name__}: {exc}"
                        state["runs"].append(run)
                    write_results(state, out_dir, stamp)
                    _log(f"  download FAILED: {exc}")
                    continue

                for batched in args.mode_list:
                    mode = "batched" if batched else "unbatched"
                    run = run_whisper(
                        key, repo_id, mode, args, clip, clip_s, root, gpu_index, _log
                    )
                    state["runs"].append(run)
                    write_results(state, out_dir, stamp)

        if not args.no_diarize:
            _log("\nDiarisation (CPU)")
            state["diarization"] = run_diarization(clip, clip_s, stamp, _log)
            write_results(state, out_dir, stamp)
        else:
            state["diarization"] = {"enabled": False, "ran": False}
            write_results(state, out_dir, stamp)
    except KeyboardInterrupt:
        _log("\nInterrupted - writing what has been measured so far.")
        write_results(state, out_dir, stamp)
        _log("\n" + format_markdown_table(state["runs"]))
        return 130

    json_path, md_path = write_results(state, out_dir, stamp)
    _log("")
    _log(format_markdown_table(state["runs"]))
    _log("")
    _log(f"JSON: {json_path}")
    _log(f"Markdown: {md_path}")
    return 0


# ---------------------------------------------------------------------------
# Self-check
# ---------------------------------------------------------------------------


def self_check() -> int:
    """Exercise the pure helpers. No GPU, no models, no audio."""
    failures: list[str] = []

    def check(condition: bool, description: str) -> None:
        print(f"  [{'PASS' if condition else 'FAIL'}] {description}")
        if not condition:
            failures.append(description)

    print("bench_hosted self-check")

    print("\nClip arithmetic")
    check(clip_bounds(7200, 0, 30) == (0.0, 1800.0), "first 30 minutes of a 2 h file")
    check(clip_bounds(7200, 60, 30) == (3600.0, 5400.0), "30 minutes starting at 1 h")
    check(clip_bounds(600, 30, 30) == (600.0, 600.0), "start past the end clamps to the end")
    check(clip_bounds(600, 5, 30) == (300.0, 600.0), "clip longer than the rest is clamped")
    check(clip_bounds(7200, 0, 0) == (0.0, 7200.0), "zero clip length means the whole file")
    check(clip_bounds(-5, 0, 30) == (0.0, 0.0), "negative duration clamps to zero")

    print("\nMinutes per audio hour")
    check(minutes_per_audio_hour(600, 1800) == 20.0, "10 min of work on 30 min of audio is 20")
    check(minutes_per_audio_hour(3600, 3600) == 60.0, "realtime is 60")
    check(minutes_per_audio_hour(90, 3600) == 1.5, "faster than realtime is under 60")
    check(minutes_per_audio_hour(10, 0) is None, "no clip duration means no ratio")
    check(minutes_per_audio_hour(None, 600) is None, "no time means no ratio")

    print("\nRepository resolution")
    turbo_repo, turbo_source = resolve_repo(
        "large-v3-turbo",
        {"large-v3-turbo": "mobiuslabsgmbh/faster-whisper-large-v3-turbo"},
    )
    check(
        turbo_repo == "mobiuslabsgmbh/faster-whisper-large-v3-turbo",
        "faster-whisper's table wins when it has the key",
    )
    check(turbo_source == "faster_whisper.utils._MODELS", "the source of that repo is recorded")
    fallback_repo, fallback_source = resolve_repo("large-v3-turbo", {})
    check(
        fallback_repo == "Systran/faster-whisper-large-v3-turbo",
        "an empty table falls back to the Systran convention",
    )
    check(fallback_source == "app.core.whisper_models.repo_id convention", "fallback is labelled")
    check(
        resolve_repo("large-v3", {"large-v3": "Systran/faster-whisper-large-v3"})
        == ("Systran/faster-whisper-large-v3", "faster_whisper.utils._MODELS"),
        "large-v3 resolves through the table too",
    )
    check(
        hf_cache_dir_name("mobiuslabsgmbh/faster-whisper-large-v3-turbo")
        == "models--mobiuslabsgmbh--faster-whisper-large-v3-turbo",
        "cache folder name follows Hugging Face's convention",
    )
    check(expected_download_bytes("large-v3") == int(3.1 * GIB), "known sizes come from the catalogue")
    check(expected_download_bytes("large-v3-turbo") > 0, "an unknown size still gets an estimate")

    print("\nMarkdown table")
    good = {
        "model": "large-v3",
        "mode": "batched",
        "batch_size": 8,
        "load_s": 4.24,
        "transcribe_s": 123.4,
        "min_per_audio_hour": 4.11,
        "peak_vram_mb": 5120,
        "peak_vram_over_baseline_mb": 4800,
        "vram_returned_to_baseline": True,
        "language": "en",
        "segments": 42,
        "words": 700,
        "device": "cuda",
        "note": "",
        "error": None,
    }
    failed = dict(good, device=None, error="RuntimeError: out of memory", transcribe_s=None)
    table = format_markdown_table([good, failed])
    rows = [line for line in table.splitlines() if line.strip()]
    check("Min/audio h" in rows[0], "header carries the capacity column")
    check(len(rows) == 4, f"header, rule and one row per run ({len(rows)} lines)")
    check(len({line.count("|") for line in rows}) == 1, "every row has the same column count")
    check("4.11" in rows[2], "minutes per hour formatted to two decimals")
    check("yes" in rows[2], "a returned VRAM reading renders as yes")
    check("—" in rows[3] and "out of memory" in rows[3], "a failed run shows a dash and the error")
    check(format_markdown_table([]).count("\n") == 1, "an empty run list still renders a header")
    check(
        all(key in _blank_run("large-v3", "unbatched", None, "x") for _n, key, _k in TABLE_COLUMNS),
        "every table column names a field that exists on a run row",
    )

    print("\nRun timing")
    # Built through the same path a real run takes, not a hand-written dict:
    # the smoke run's table was empty in the Min/audio h column while this
    # section passed, because the row was assembled by hand.
    measured = _blank_run("large-v3", "unbatched", None, "Systran/faster-whisper-large-v3")
    record_timings(measured, 123.4, 1800.0)
    check(
        measured["min_per_audio_hour"] == minutes_per_audio_hour(123.4, 1800.0),
        "a measured run records the ratio alongside the time",
    )
    measured_row = format_markdown_table([measured]).splitlines()
    min_cell = measured_row[2].split("|")[6].strip()
    check(min_cell == "4.11", f"a measured run renders 4.11 in Min/audio h ({min_cell!r})")
    record_timings(measured, None, 1800.0)
    check(measured["min_per_audio_hour"] is None, "a run with no time has no ratio")

    print("\nDiarisation timing")
    check(
        format_diarization_timing(
            {"wall_s": 13.4, "setup_s": 0.42, "models_present_before": True}
        )
        == "13.4 s (+ 0.42 s setup, warm)",
        "setup time is reported apart from diarisation time",
    )
    check(
        "cold, models fetched"
        in format_diarization_timing(
            {"wall_s": 13.4, "setup_s": 48.0, "models_present_before": False}
        ),
        "a run that had to fetch the models says so",
    )
    check(
        format_diarization_timing({"wall_s": None}) == "—",
        "a diarisation run without a time renders a dash",
    )

    print("\nSpeech-share maths")

    class FakeTurn:
        def __init__(self, start: float, end: float, speaker: str) -> None:
            self.start = start
            self.end = end
            self.speaker = speaker

    turns = [
        FakeTurn(0.0, 10.0, "Speaker 1"),
        FakeTurn(10.0, 15.0, "Speaker 2"),
        FakeTurn(15.0, 25.0, "Speaker 1"),
        FakeTurn(25.0, 26.0, "Misc"),
    ]
    shares = speaker_share_metrics(turns)
    check(shares["labels_speaking"] == 3, "three labels are counted")
    check(shares["total_speech_s"] == 26.0, "total speech is the sum of the turns")
    check(
        [item["label"] for item in shares["top_labels"]]
        == ["Speaker 1", "Speaker 2", "Misc"],
        "labels are ranked by speaking time",
    )
    check(
        abs(shares["top_labels"][0]["share"] - 20 / 26) < 1e-9,
        "Speaker 1 has 20 s of 26 s",
    )
    check(abs(shares["top1_share"] - 20 / 26) < 1e-9, "top 1 share is the largest label")
    check(abs(shares["top2_share"] - 25 / 26) < 1e-9, "top 2 share adds the second label")
    check(_share_pct(20 / 26) == 76.9, "a share renders as a percentage to one decimal")
    check(_share_pct(None) is None, "no share renders as no percentage")

    single = speaker_share_metrics([FakeTurn(0.0, 30.0, "Speaker 1")])
    check(
        single["top1_share"] == 1.0 and single["top2_share"] == 1.0,
        "one label is 100% of speech",
    )
    empty = speaker_share_metrics([])
    check(
        empty["labels_speaking"] == 0
        and empty["top1_share"] is None
        and empty["top2_share"] is None,
        "no turns means no shares",
    )
    seven = [FakeTurn(0.0, 1.0, f"S{i}") for i in range(7)]
    check(
        len(speaker_share_metrics(seven)["top_labels"]) == 5,
        "only the top five labels are kept",
    )
    check(
        speaker_share_metrics([FakeTurn(10.0, 5.0, "Speaker 1")])["total_speech_s"] == 0.0,
        "a negative-length turn contributes no speech",
    )
    check(
        format_top_labels(shares["top_labels"])
        == "Speaker 1 76.9% · Speaker 2 19.2% · Misc 3.8%",
        "the label column carries each label's percentage",
    )

    print("\nMedian turn length")
    check(
        median_turn_length(
            [FakeTurn(0, 10, "a"), FakeTurn(10, 30, "a"), FakeTurn(30, 60, "a")]
        )
        == 20.0,
        "median of 10, 20 and 30 is 20",
    )
    check(
        median_turn_length([FakeTurn(0, 2, "a"), FakeTurn(2, 6, "a")]) == 3.0,
        "an even count averages the two middle turns",
    )
    check(median_turn_length([]) is None, "no turns means no median")
    check(
        median_turn_length([FakeTurn(4, 5.5, "a")]) == 1.5,
        "a single turn's own length is the median",
    )

    print("\nSweep table")
    point = _blank_sweep_row(0.6, 2)
    point.update(
        {
            "wall_s": 668.4,
            "speakers_found": 3,
            "speaker_turns": 412,
            "median_turn_s": 3.85,
            "top1_share_pct": 91.2,
            "top2_share_pct": 99.4,
            "top_labels_text": "Speaker 1 91.2% · Speaker 2 8.2% · Misc 0.6%",
        }
    )
    bad_point = _blank_sweep_row(0.9, 0)
    bad_point["error"] = "RuntimeError: out of memory"
    sweep_table = format_sweep_table([point, bad_point])
    sweep_rows = [line for line in sweep_table.splitlines() if line.strip()]
    check(
        "Threshold" in sweep_rows[0] and "Top 1 %" in sweep_rows[0],
        "sweep header carries the share columns",
    )
    check(len(sweep_rows) == 4, f"header, rule and one row per point ({len(sweep_rows)} lines)")
    check(
        len({line.count("|") for line in sweep_rows}) == 1,
        "every sweep row has the same column count",
    )
    check("0.60" in sweep_rows[2], "the threshold renders with two decimals")
    check("0.90" in sweep_rows[3] and "auto" in sweep_rows[3], "expected 0 renders as auto")
    check("91.2" in sweep_rows[2] and "99.4" in sweep_rows[2], "the top 1 and 2 shares render")
    check("3.85" in sweep_rows[2], "median turn length renders to two decimals")
    check(
        "—" in sweep_rows[3] and "out of memory" in sweep_rows[3],
        "a failed point shows a dash and the error",
    )
    check(format_sweep_table([]).count("\n") == 1, "an empty sweep still renders a header")
    check(
        all(key in _blank_sweep_row(0.5, 0) for _n, key, _k in SWEEP_TABLE_COLUMNS),
        "every sweep column names a field that exists on a point row",
    )

    print("\nArgument parsing")
    defaults = parse_args([])
    check(defaults.model_list == list(BENCH_MODELS), "all three models by default")
    check(defaults.mode_list == [False, True], "unbatched then batched by default")
    check(defaults.batch_size == 8 and defaults.beam_size == 5, "batch 8, beam 5 by default")
    check(defaults.clip_minutes == 30.0, "30-minute clip by default")
    check(defaults.out_dir.replace("\\", "/") == "data/bench", "results default to data/bench")
    check(not defaults.no_diarize and not defaults.diarize_only, "both stages run by default")
    check(
        defaults.threshold_list == [0.5, 0.6, 0.7, 0.8, 0.9],
        "five thresholds by default",
    )
    check(
        defaults.expected_speaker_list == [0, 2, 3],
        "automatic, 2 and 3 expected speakers by default",
    )
    check(not defaults.diarize_sweep, "the sweep is off by default")

    custom = parse_args(
        [
            "--audio", "talk.mp3",
            "--models", "large-v3, distil-large-v3",
            "--batched", "on",
            "--batch-size", "4",
            "--beam-size", "3",
            "--no-diarize",
        ]
    )
    check(custom.model_list == ["large-v3", "distil-large-v3"], "comma-separated models split")
    check(custom.mode_list == [True], "batched-only is one mode")
    check(custom.batch_size == 4 and custom.beam_size == 3, "numeric flags override")
    check(custom.no_diarize, "--no-diarize is honoured")

    sweep = parse_args(
        [
            "--audio", "talk.mp3",
            "--diarize-sweep",
            "--thresholds", "0.55, 0.75",
            "--expected-speakers", "1,4",
        ]
    )
    check(sweep.diarize_sweep, "the sweep flag reaches the parsed arguments")
    check(sweep.threshold_list == [0.55, 0.75], "comma-separated thresholds split")
    check(sweep.expected_speaker_list == [1, 4], "comma-separated expected counts split")

    check(parse_args(["--self-check"]).self_check, "--self-check parses")
    check(parse_args(["--diarize-only"]).diarize_only, "--diarize-only parses")
    check(parse_args(["--diarize-sweep"]).diarize_sweep, "--diarize-sweep parses")

    import contextlib
    import io

    for bad in (
        ["--batched", "maybe"],
        ["--models", ""],
        ["--batch-size", "0"],
        ["--beam-size", "0"],
        ["--diarize-only", "--no-diarize"],
        ["--thresholds", "0"],
        ["--thresholds", "1.5"],
        ["--thresholds", "high"],
        ["--expected-speakers", "-1"],
        ["--expected-speakers", "two"],
        ["--diarize-sweep", "--no-diarize"],
        ["--diarize-sweep", "--diarize-only"],
    ):
        stderr = io.StringIO()
        try:
            with contextlib.redirect_stderr(stderr):
                parse_args(bad)
        except SystemExit as exc:
            check(exc.code == 2 and bool(stderr.getvalue()), f"rejects {' '.join(bad)}")
        else:
            check(False, f"should have rejected {' '.join(bad)}")

    print("\nOutput guard")
    data_root = paths.data_dir().resolve()
    out = resolve_out_dir("data/bench")
    check(out == data_root or data_root in out.parents, "a relative --out-dir lands inside data/")
    refused = False
    try:
        resolve_out_dir(str(paths.INSTALL_DIR.parent / "elsewhere"))
    except SystemExit:
        refused = True
    check(refused, "an --out-dir outside data/ is refused")

    print()
    if failures:
        print(f"SELF-CHECK FAILED: {len(failures)} check(s)")
        for failure in failures:
            print(f"  - {failure}")
        return 1
    print("SELF-CHECK PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
