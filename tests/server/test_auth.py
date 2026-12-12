from __future__ import annotations

import pytest

from server import auth


def test_scrypt_hash_round_trip():
    encoded = auth.hash_password("a long enough password")
    assert encoded.startswith("scrypt$16384$8$1$")
    assert auth.verify_password("a long enough password", encoded)
    assert not auth.verify_password("a long enough passworD", encoded)


def test_hashes_are_salted():
    first = auth.hash_password("same password here")
    second = auth.hash_password("same password here")
    assert first != second
    assert auth.verify_password("same password here", first)
    assert auth.verify_password("same password here", second)


def test_short_passwords_are_rejected():
    with pytest.raises(ValueError):
        auth.hash_password("ninechars")
    with pytest.raises(ValueError):
        auth.validate_password("ninechars")
    auth.validate_password("ten chars!")


def test_malformed_hashes_fail_closed():
    assert not auth.verify_password("whatever", "not-a-hash")
    assert not auth.verify_password("whatever", "bcrypt$1$2$3$4$5")
    assert not auth.verify_password("whatever", "scrypt$notanint$8$1$AAAA$AAAA")


def test_token_helpers():
    session = auth.new_session_token()
    api = auth.new_api_token()
    assert len(session) >= 40
    assert api.startswith("myna_")
    assert len(api) > len("myna_") + 40
    assert auth.new_session_token() != session
    assert auth.new_api_token() != api
    digest = auth.hash_token(api)
    assert len(digest) == 64
    assert all(char in "0123456789abcdef" for char in digest)
    assert auth.is_api_token(api) and not auth.is_api_token(session)
    assert digest != api


def test_dummy_verification_does_not_raise():
    auth.verify_dummy("anything at all")


def test_rate_limiter_username_and_ip_windows():
    limiter = auth.LoginRateLimiter(max_attempts=10, window_seconds=900)
    assert not limiter.blocked("student", "1.2.3.4", now=0.0)
    for index in range(10):
        limiter.record_failure("student", f"10.0.0.{index}", now=0.0)
    assert limiter.blocked("Student", "9.9.9.9", now=0.0)
    assert not limiter.blocked("someone-else", "9.9.9.9", now=0.0)
    assert not limiter.blocked("student", "1.2.3.4", now=901.0)


def test_rate_limiter_blocks_by_ip_across_usernames():
    limiter = auth.LoginRateLimiter(max_attempts=10, window_seconds=900)
    for index in range(10):
        limiter.record_failure(f"user{index}", "1.2.3.4", now=0.0)
    assert limiter.blocked("fresh-user", "1.2.3.4", now=0.0)
    assert not limiter.blocked("fresh-user", "5.6.7.8", now=0.0)


def test_success_clears_the_username_counter():
    limiter = auth.LoginRateLimiter(max_attempts=10, window_seconds=900)
    for _ in range(9):
        limiter.record_failure("student", "1.2.3.4", now=0.0)
    limiter.record_success("student")
    assert not limiter.blocked("student", "1.2.3.4", now=0.0)
