"""Password hashing, token generation and login rate limiting.

Passwords use stdlib scrypt with the parameters encoded alongside the hash, so
a future parameter change can be applied without invalidating old accounts.
Session and personal tokens are random; only their SHA-256 is ever stored.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import threading
import time
from collections import deque
from dataclasses import dataclass, field

SCRYPT_N = 2**14
SCRYPT_R = 8
SCRYPT_P = 1
SALT_BYTES = 16
KEY_BYTES = 64
MIN_PASSWORD_LENGTH = 10
SCRYPT_N_MIN = 2**13
SCRYPT_N_MAX = 2**15
SCRYPT_R_MIN, SCRYPT_R_MAX = 4, 16
SCRYPT_P_MIN, SCRYPT_P_MAX = 1, 4
SALT_BYTES_MIN, SALT_BYTES_MAX = 8, 64
KEY_BYTES_MIN, KEY_BYTES_MAX = 32, 128

SESSION_COOKIE = "myna_session"
CSRF_HEADER = "X-Myna-Request"
API_TOKEN_PREFIX = "myna_"

RATE_LIMIT_ATTEMPTS = 10
RATE_LIMIT_WINDOW_SECONDS = 15 * 60
RATE_LIMIT_MAX_KEYS = 4096


def validate_password(password: str) -> None:
    if not isinstance(password, str) or len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(
            f"password must be at least {MIN_PASSWORD_LENGTH} characters"
        )


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.b64decode(text.encode("ascii"), validate=True)


def hash_password(password: str) -> str:
    validate_password(password)
    salt = secrets.token_bytes(SALT_BYTES)
    key = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        dklen=KEY_BYTES,
    )
    return "$".join(
        ("scrypt", str(SCRYPT_N), str(SCRYPT_R), str(SCRYPT_P), _b64(salt), _b64(key))
    )


def _scrypt_parameters_in_policy(
    n: int, r: int, p: int, salt: bytes, expected: bytes
) -> bool:
    """Refuse stored parameters outside the range this server writes."""

    return (
        SCRYPT_N_MIN <= n <= SCRYPT_N_MAX
        and n & (n - 1) == 0
        and SCRYPT_R_MIN <= r <= SCRYPT_R_MAX
        and SCRYPT_P_MIN <= p <= SCRYPT_P_MAX
        and SALT_BYTES_MIN <= len(salt) <= SALT_BYTES_MAX
        and KEY_BYTES_MIN <= len(expected) <= KEY_BYTES_MAX
    )


def verify_password(password: str, encoded: str) -> bool:
    """Constant-time check of a password against an encoded scrypt hash."""

    try:
        scheme, n, r, p, salt_b64, key_b64 = encoded.split("$")
        if scheme != "scrypt":
            return False
        n_int, r_int, p_int = int(n), int(r), int(p)
        salt = _unb64(salt_b64)
        expected = _unb64(key_b64)
        if not _scrypt_parameters_in_policy(n_int, r_int, p_int, salt, expected):
            return False
        candidate = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=n_int,
            r=r_int,
            p=p_int,
            dklen=len(expected),
        )
    except (ValueError, TypeError, MemoryError, OverflowError):
        return False
    return hmac.compare_digest(candidate, expected)


_dummy_hash: str | None = None
_dummy_lock = threading.Lock()


def verify_dummy(password: str) -> None:
    """Spend roughly the same time as a real check for an unknown username."""

    global _dummy_hash
    if _dummy_hash is None:
        with _dummy_lock:
            if _dummy_hash is None:
                _dummy_hash = hash_password(secrets.token_hex(16))
    verify_password(password, _dummy_hash)


def new_session_token() -> str:
    return secrets.token_urlsafe(32)


def new_api_token() -> str:
    return API_TOKEN_PREFIX + secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def is_api_token(token: str) -> bool:
    return token.startswith(API_TOKEN_PREFIX)


@dataclass
class LoginRateLimiter:
    """Sliding window of failed login attempts by username and by client IP.

    An attempt is reserved under the lock before the password is verified, so
    concurrent logins cannot exceed the cap; a successful login releases its
    reservation. Expired entries are pruned and the number of tracked keys is
    capped so a spray of random usernames cannot grow the dictionary forever.
    """

    max_attempts: int = RATE_LIMIT_ATTEMPTS
    window_seconds: float = RATE_LIMIT_WINDOW_SECONDS
    max_keys: int = RATE_LIMIT_MAX_KEYS
    _failures: dict[str, deque[tuple[float, int]]] = field(
        default_factory=dict, repr=False
    )
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _next_attempt: int = field(default=0, repr=False)

    @staticmethod
    def _username_key(username: str) -> str:
        return f"user:{username.strip().casefold()}"

    @staticmethod
    def _ip_key(ip: str) -> str:
        return f"ip:{ip}"

    def _count(self, key: str, now: float) -> int:
        timestamps = self._failures.get(key)
        if timestamps is None:
            return 0
        cutoff = now - self.window_seconds
        while timestamps and timestamps[0][0] <= cutoff:
            timestamps.popleft()
        if not timestamps:
            del self._failures[key]
            return 0
        return len(timestamps)

    def _prune_all(self, now: float) -> None:
        for key in list(self._failures):
            self._count(key, now)
        while len(self._failures) > self.max_keys:
            oldest = min(
                self._failures, key=lambda key: self._failures[key][-1][0]
            )
            del self._failures[oldest]

    def _append(self, key: str, now: float, attempt_id: int) -> None:
        self._count(key, now)
        self._failures.setdefault(key, deque()).append((now, attempt_id))

    def _remove(self, key: str, attempt_id: int, now: float) -> None:
        timestamps = self._failures.get(key)
        if timestamps is None:
            return
        cutoff = now - self.window_seconds
        kept = deque(
            entry
            for entry in timestamps
            if entry[0] > cutoff and entry[1] != attempt_id
        )
        if kept:
            self._failures[key] = kept
        else:
            del self._failures[key]

    def blocked(self, username: str, ip: str, now: float | None = None) -> bool:
        current = time.monotonic() if now is None else now
        with self._lock:
            return (
                self._count(self._username_key(username), current)
                >= self.max_attempts
                or self._count(self._ip_key(ip), current) >= self.max_attempts
            )

    def reserve(
        self, username: str, ip: str, now: float | None = None
    ) -> int | None:
        """Reserve a login attempt, or return None when the limit is reached."""

        current = time.monotonic() if now is None else now
        with self._lock:
            if (
                self._count(self._username_key(username), current)
                >= self.max_attempts
                or self._count(self._ip_key(ip), current) >= self.max_attempts
            ):
                return None
            attempt_id = self._next_attempt
            self._next_attempt += 1
            self._append(self._username_key(username), current, attempt_id)
            self._append(self._ip_key(ip), current, attempt_id)
            self._prune_all(current)
            return attempt_id

    def release(
        self, username: str, ip: str, attempt_id: int, now: float | None = None
    ) -> None:
        """Drop the reservation of a successful login from both counters."""

        current = time.monotonic() if now is None else now
        with self._lock:
            self._remove(self._username_key(username), attempt_id, current)
            self._remove(self._ip_key(ip), attempt_id, current)

    def record_failure(
        self, username: str, ip: str, now: float | None = None
    ) -> None:
        current = time.monotonic() if now is None else now
        with self._lock:
            attempt_id = self._next_attempt
            self._next_attempt += 1
            self._append(self._username_key(username), current, attempt_id)
            self._append(self._ip_key(ip), current, attempt_id)
            self._prune_all(current)

    def record_success(self, username: str) -> None:
        with self._lock:
            self._failures.pop(self._username_key(username), None)
