"""The one HTTP layer for Groq's OpenAI-compatible transcription API.

Kept deliberately small: callers hand it one audio file and get the parsed
``verbose_json`` payload back. Retries are limited to 429 and 5xx answers and
honour ``Retry-After``. Nothing here ever logs or returns the API key, and the
key is only placed in the request's Authorization header.
"""

from __future__ import annotations

import time
from datetime import timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Callable

import httpx

GROQ_ENDPOINT = "https://api.groq.com/openai/v1/audio/transcriptions"
RETRYABLE_STATUS = frozenset({429} | set(range(500, 600)))
MAX_ATTEMPTS = 3
MAX_RETRY_WAIT_SECONDS = 60.0
TIMEOUT = httpx.Timeout(connect=15.0, read=600.0, write=300.0, pool=15.0)


class GroqError(Exception):
    """Groq could not transcribe a piece of audio."""


class GroqCancelled(GroqError):
    """The job was cancelled while overflow was running."""


def retry_delay(response: httpx.Response, attempt: int) -> float:
    """Seconds to wait before retrying: Retry-After, else exponential backoff."""

    value = response.headers.get("retry-after", "").strip()
    try:
        seconds = float(value)
    except ValueError:
        seconds = _date_delay(value)
    if seconds <= 0:
        seconds = 2.0**attempt
    return min(MAX_RETRY_WAIT_SECONDS, seconds)


def _date_delay(value: str) -> float:
    """Seconds until an HTTP-date ``Retry-After``; 0 when it is unreadable."""

    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    if when is None:
        return 0.0
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    try:
        return when.timestamp() - time.time()
    except (OverflowError, OSError, ValueError):
        return 0.0


class GroqClient:
    """One configured client for the hosted Whisper endpoint."""

    def __init__(
        self,
        api_key: str,
        model: str = "whisper-large-v3-turbo",
        *,
        endpoint: str = GROQ_ENDPOINT,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        max_attempts: int = MAX_ATTEMPTS,
    ) -> None:
        self._api_key = api_key
        self.model = model
        self.endpoint = endpoint
        self.transport = transport
        self._sleep = sleep
        self.max_attempts = max(1, int(max_attempts))
    def transcribe(
        self,
        path: Path,
        *,
        language: str | None = None,
        on_retry: Callable[[int, float], None] | None = None,
        should_cancel: Callable[[], bool] | None = None,
    ) -> dict:
        """Upload one file and return its parsed ``verbose_json`` payload."""

        for attempt in range(self.max_attempts):
            if should_cancel is not None and should_cancel():
                raise GroqCancelled("the job was cancelled")
            try:
                response = self._post(Path(path), language)
            except httpx.HTTPError as exc:
                raise GroqError(
                    f"could not reach Groq ({type(exc).__name__})"
                ) from exc
            if response.status_code == 200:
                try:
                    payload = response.json()
                except ValueError as exc:
                    raise GroqError(
                        "Groq returned a malformed response"
                    ) from exc
                if not isinstance(payload, dict) or (
                    not isinstance(payload.get("segments"), list)
                    and not isinstance(payload.get("text"), str)
                ):
                    raise GroqError("Groq returned a malformed response")
                return payload
            if (
                response.status_code in RETRYABLE_STATUS
                and attempt + 1 < self.max_attempts
            ):
                delay = retry_delay(response, attempt)
                if on_retry is not None:
                    on_retry(response.status_code, delay)
                self._sleep(delay)
                continue
            raise GroqError(f"Groq returned HTTP {response.status_code}")
        raise GroqError("Groq did not answer")
    def _post(self, path: Path, language: str | None) -> httpx.Response:
        data = {
            "model": self.model,
            "response_format": "verbose_json",
            "timestamp_granularities[]": ["segment", "word"],
        }
        if language and language != "auto":
            data["language"] = str(language)
        headers = {"Authorization": f"Bearer {self._api_key}"}
        with path.open("rb") as handle:
            files = {"file": (path.name, handle, "application/octet-stream")}
            with httpx.Client(
                transport=self.transport, timeout=TIMEOUT
            ) as client:
                return client.post(
                    self.endpoint, headers=headers, data=data, files=files
                )