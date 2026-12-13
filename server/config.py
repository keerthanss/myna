"""Configuration for the hosted Myna server.

Configuration is a frozen dataclass loaded from ``data\\hosted\\config.json``
when that file exists, otherwise from the defaults below. The data folder can
be moved with the ``MYNA_HOSTED_DATA`` environment variable; it must stay
inside the repository's ``data\\`` folder so nothing lands on C:.

Secrets are never read here. API keys arrive later from
``data\\hosted\\secrets.env`` (SPEC §21), which is not parsed by this module.
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
DATA_ROOT = REPO_ROOT / "data"
DEFAULT_DATA_DIR = DATA_ROOT / "hosted"
DEFAULT_SESSION_DAYS = 14
DEFAULT_MAX_FILE_BYTES = 4 * 1024**3
DEFAULT_MAX_DURATION_SECONDS = 6 * 60 * 60
DEFAULT_MAX_CHUNK_BYTES = 16 * 1024**2
DEFAULT_MAX_CHUNKS = 2000
DEFAULT_MODELS = ("large-v3-turbo", "distil-large-v3")
DEFAULT_MODEL = "large-v3-turbo"
DEFAULT_MAX_OPEN_UPLOADS = 3
DEFAULT_MAX_QUEUED_JOBS = 20
DEFAULT_MAX_LINK_FETCHES = 2
DEFAULT_MAX_USER_LINK_FETCHES = 2
DEFAULT_LINK_DEADLINE_SECONDS = 30 * 60
DEFAULT_LINK_MIN_BYTES_PER_SECOND = 32 * 1024
DEFAULT_LINK_THROUGHPUT_GRACE_SECONDS = 60
DEFAULT_SPEAKER_THRESHOLD = 0.8
DEFAULT_MIN_SPEAKER_SHARE = 0.01
DEFAULT_OVERFLOW_MODEL = "whisper-large-v3-turbo"
DEFAULT_OVERFLOW_WAIT_MINUTES = 20.0
DEFAULT_OVERFLOW_MAX_UPLOAD_BYTES = 19 * 1024**2


def _is_inside(path: Path, base: Path) -> bool:
    try:
        path.relative_to(base)
    except ValueError:
        return False
    return True


def _require_inside(path: Path, base: Path, label: str) -> Path:
    resolved = path.resolve()
    if not _is_inside(resolved, base.resolve()):
        raise ValueError(f"{label} must stay inside {base}: {resolved}")
    return resolved


def _resolve_under(base: Path, value: str | os.PathLike[str], label: str) -> Path:
    path = Path(value)
    if not path.is_absolute():
        path = base / path
    return _require_inside(path, base, label)


def _positive_int(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{label} must be a positive integer")
    return value


def _parse_fraction(
    value: Any, label: str, allow_zero: bool = False
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a number between 0 and 1")
    number = float(value)
    lower_ok = number >= 0 if allow_zero else number > 0
    if not lower_ok or number > 1:
        raise ValueError(f"{label} must be a number between 0 and 1")
    return number


def _parse_limits(raw: dict[str, Any]) -> dict[str, int]:
    limits = raw.get("limits") or {}
    if not isinstance(limits, dict):
        raise ValueError("limits must be an object")
    parsed = {
        "max_file_bytes": limits.get("max_file_bytes", DEFAULT_MAX_FILE_BYTES),
        "max_duration_seconds": limits.get(
            "max_duration_seconds", DEFAULT_MAX_DURATION_SECONDS
        ),
        "max_chunk_bytes": limits.get("max_chunk_bytes", DEFAULT_MAX_CHUNK_BYTES),
        "max_chunks": limits.get("max_chunks", DEFAULT_MAX_CHUNKS),
        "max_open_uploads": limits.get(
            "max_open_uploads", DEFAULT_MAX_OPEN_UPLOADS
        ),
        "max_queued_jobs": limits.get(
            "max_queued_jobs", DEFAULT_MAX_QUEUED_JOBS
        ),
        "max_link_fetches": limits.get(
            "max_link_fetches", DEFAULT_MAX_LINK_FETCHES
        ),
        "max_user_link_fetches": limits.get(
            "max_user_link_fetches", DEFAULT_MAX_USER_LINK_FETCHES
        ),
        "link_deadline_seconds": limits.get(
            "link_deadline_seconds", DEFAULT_LINK_DEADLINE_SECONDS
        ),
        "link_min_bytes_per_second": limits.get(
            "link_min_bytes_per_second", DEFAULT_LINK_MIN_BYTES_PER_SECOND
        ),
        "link_throughput_grace_seconds": limits.get(
            "link_throughput_grace_seconds", DEFAULT_LINK_THROUGHPUT_GRACE_SECONDS
        ),
    }
    for key, value in parsed.items():
        _positive_int(value, f"limits.{key}")
    return parsed


def _parse_overflow(raw: dict[str, Any]) -> tuple[bool, str, str, float, int]:
    overflow = raw.get("overflow") or {}
    if not isinstance(overflow, dict):
        raise ValueError("overflow must be an object")
    enabled = overflow.get("enabled", raw.get("overflow_enabled", False))
    provider = overflow.get(
        "provider", raw.get("overflow_provider", "groq")
    )
    if not isinstance(enabled, bool):
        raise ValueError("overflow.enabled must be true or false")
    if not isinstance(provider, str) or not provider:
        raise ValueError("overflow.provider must be a non-empty string")
    model = overflow.get(
        "model", raw.get("overflow_model", DEFAULT_OVERFLOW_MODEL)
    )
    if not isinstance(model, str) or not model:
        raise ValueError("overflow.model must be a non-empty string")
    wait_minutes = overflow.get(
        "wait_minutes",
        raw.get("overflow_wait_minutes", DEFAULT_OVERFLOW_WAIT_MINUTES),
    )
    if (
        isinstance(wait_minutes, bool)
        or not isinstance(wait_minutes, (int, float))
        or wait_minutes <= 0
    ):
        raise ValueError("overflow.wait_minutes must be a positive number")
    max_upload_bytes = _positive_int(
        overflow.get(
            "max_upload_bytes",
            raw.get(
                "overflow_max_upload_bytes",
                DEFAULT_OVERFLOW_MAX_UPLOAD_BYTES,
            ),
        ),
        "overflow.max_upload_bytes",
    )
    return enabled, provider, model, float(wait_minutes), max_upload_bytes


@dataclass(frozen=True)
class Config:
    """Server configuration with every path resolved from the repo root."""

    repo_root: Path
    data_dir: Path
    db_path: Path
    incoming_dir: Path
    host: str = "127.0.0.1"
    port: int = 8000
    session_days: int = DEFAULT_SESSION_DAYS
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES
    max_duration_seconds: int = DEFAULT_MAX_DURATION_SECONDS
    max_chunk_bytes: int = DEFAULT_MAX_CHUNK_BYTES
    max_chunks: int = DEFAULT_MAX_CHUNKS
    max_open_uploads: int = DEFAULT_MAX_OPEN_UPLOADS
    max_queued_jobs: int = DEFAULT_MAX_QUEUED_JOBS
    max_link_fetches: int = DEFAULT_MAX_LINK_FETCHES
    max_user_link_fetches: int = DEFAULT_MAX_USER_LINK_FETCHES
    link_deadline_seconds: int = DEFAULT_LINK_DEADLINE_SECONDS
    link_min_bytes_per_second: int = DEFAULT_LINK_MIN_BYTES_PER_SECOND
    link_throughput_grace_seconds: int = DEFAULT_LINK_THROUGHPUT_GRACE_SECONDS
    models: tuple[str, ...] = DEFAULT_MODELS
    default_model: str = DEFAULT_MODEL
    overflow_enabled: bool = False
    overflow_provider: str = "groq"
    overflow_model: str = DEFAULT_OVERFLOW_MODEL
    overflow_wait_minutes: float = DEFAULT_OVERFLOW_WAIT_MINUTES
    overflow_max_upload_bytes: int = DEFAULT_OVERFLOW_MAX_UPLOAD_BYTES
    trust_proxy_headers: bool = False
    speaker_threshold: float = DEFAULT_SPEAKER_THRESHOLD
    min_speaker_share: float = DEFAULT_MIN_SPEAKER_SHARE

    @property
    def session_lifetime_seconds(self) -> int:
        return self.session_days * 24 * 60 * 60

    @property
    def log_path(self) -> Path:
        return self.data_dir / "server.log"

    @property
    def worker_log_path(self) -> Path:
        return self.data_dir / "worker.log"

    @property
    def certs_dir(self) -> Path:
        return self.data_dir / "certs"

    @property
    def tmp_dir(self) -> Path:
        return self.repo_root / "data" / "tmp"

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.incoming_dir.mkdir(parents=True, exist_ok=True)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

    def with_bind(self, host: str, port: int) -> "Config":
        return replace(self, host=host, port=port)


def load_config() -> Config:
    """Load ``data\\hosted\\config.json`` when present, else the defaults."""

    override = os.environ.get("MYNA_HOSTED_DATA")
    data_dir = Path(override) if override else DEFAULT_DATA_DIR
    if not data_dir.is_absolute():
        data_dir = REPO_ROOT / data_dir
    data_dir = _require_inside(data_dir, DATA_ROOT, "data folder")

    raw: dict[str, Any] = {}
    config_file = data_dir / "config.json"
    if config_file.is_file():
        with config_file.open("r", encoding="utf-8") as handle:
            raw = json.load(handle)
        if not isinstance(raw, dict):
            raise ValueError(f"{config_file} must contain a JSON object")

    host = raw.get("host", "127.0.0.1")
    if not isinstance(host, str) or not host:
        raise ValueError("host must be a non-empty string")
    port = raw.get("port", 8000)
    if isinstance(port, bool) or not isinstance(port, int) or not 0 < port < 65536:
        raise ValueError("port must be an integer between 1 and 65535")

    session_days = _positive_int(raw.get("session_days", DEFAULT_SESSION_DAYS), "session_days")
    models = raw.get("models", list(DEFAULT_MODELS))
    if not isinstance(models, list) or not models or not all(
        isinstance(model, str) and model for model in models
    ):
        raise ValueError("models must be a non-empty list of strings")
    default_model = raw.get("default_model", DEFAULT_MODEL)
    if default_model not in models:
        raise ValueError("default_model must be one of models")

    limits = _parse_limits(raw)
    (
        overflow_enabled,
        overflow_provider,
        overflow_model,
        overflow_wait_minutes,
        overflow_max_upload_bytes,
    ) = _parse_overflow(raw)
    trust_proxy_headers = raw.get("trust_proxy_headers", False)
    if not isinstance(trust_proxy_headers, bool):
        raise ValueError("trust_proxy_headers must be true or false")
    speaker_threshold = _parse_fraction(
        raw.get("speaker_threshold", DEFAULT_SPEAKER_THRESHOLD),
        "speaker_threshold",
    )
    min_speaker_share = _parse_fraction(
        raw.get("min_speaker_share", DEFAULT_MIN_SPEAKER_SHARE),
        "min_speaker_share",
        allow_zero=True,
    )

    db_path = _resolve_under(data_dir, raw.get("db", "myna.db"), "db path")
    incoming_dir = _resolve_under(
        data_dir, raw.get("incoming", "incoming"), "incoming directory"
    )

    return Config(
        repo_root=REPO_ROOT,
        data_dir=data_dir,
        db_path=db_path,
        incoming_dir=incoming_dir,
        host=host,
        port=port,
        session_days=session_days,
        models=tuple(models),
        default_model=default_model,
        overflow_enabled=overflow_enabled,
        overflow_provider=overflow_provider,
        overflow_model=overflow_model,
        overflow_wait_minutes=overflow_wait_minutes,
        overflow_max_upload_bytes=overflow_max_upload_bytes,
        trust_proxy_headers=trust_proxy_headers,
        speaker_threshold=speaker_threshold,
        min_speaker_share=min_speaker_share,
        **limits,
    )


def configure_temp(config: Config) -> Path:
    """Point TMP, TEMP and tempfile at ``data\\tmp`` so nothing lands on C:."""

    tmp_dir = config.tmp_dir
    tmp_dir.mkdir(parents=True, exist_ok=True)
    for name in ("TMP", "TEMP", "TMPDIR"):
        os.environ[name] = str(tmp_dir)
    tempfile.tempdir = str(tmp_dir)
    return tmp_dir
