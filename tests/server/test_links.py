from __future__ import annotations

import errno
import hashlib
import io
import ipaddress
import logging
import socket
import struct
import threading
import time
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from dataclasses import replace
from fastapi.testclient import TestClient

from conftest import CSRF_HEADERS, PASSWORD
from server import db, linkfetch, links, queue, uploads
from server.app import create_app


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        route = self.server.routes.get(self.path.split("?")[0])
        if route is None:
            self.send_response(404)
            self.end_headers()
            return
        status, headers, body = route
        self.send_response(status)
        send_length = True
        for name, value in headers.items():
            if name.lower() == "content-length":
                # An explicit length is the one the test wants served,
                # including when it disagrees with the body on purpose.
                send_length = False
                if value is None:
                    continue
            self.send_header(name, value)
        if send_length:
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def media_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.routes = {}
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server, server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _resolver(address, port_override=None):
    family = socket.AF_INET6 if ":" in address else socket.AF_INET

    def resolve(host, port):
        return [(family, (address, port_override or port))]

    return resolve


def _only_loopback(address):
    return address.is_loopback


def _drain(client, timeout=20):
    assert client.app.state.link_fetcher.wait(timeout), "the link fetch did not finish"


def _login(client, username="student"):
    response = client.post(
        "/api/login", json={"username": username, "password": PASSWORD}
    )
    assert response.status_code == 200, response.text


def test_fetches_a_direct_media_link(media_server, tmp_path):
    server, port = media_server
    body = b"ID3" + b"\0" * 500
    server.routes["/lecture.mp3"] = (200, {"Content-Type": "audio/mpeg"}, body)
    destination = tmp_path / "lecture.audio"

    size = links.fetch_direct_link(
        "http://media.test/lecture.mp3",
        destination,
        max_bytes=4096,
        resolver=_resolver("127.0.0.1", port),
        policy=_only_loopback,
    )
    assert size == len(body)
    assert destination.read_bytes() == body


def test_redirects_are_followed_and_bounded(media_server, tmp_path):
    server, port = media_server
    server.routes["/a"] = (302, {"Location": "/b"}, b"")
    server.routes["/b"] = (301, {"Location": "http://media.test/c"}, b"")
    server.routes["/c"] = (200, {"Content-Type": "video/mp4"}, b"video")
    for index in range(6):
        server.routes[f"/r{index}"] = (
            302,
            {"Location": f"/r{index + 1}"},
            b"",
        )
    server.routes["/r6"] = (200, {"Content-Type": "audio/wav"}, b"x")

    destination = tmp_path / "hop.audio"
    assert (
        links.fetch_direct_link(
            "http://media.test/a",
            destination,
            max_bytes=4096,
            resolver=_resolver("127.0.0.1", port),
            policy=_only_loopback,
        )
        == 5
    )

    runaway = tmp_path / "runaway.audio"
    with pytest.raises(links.LinkRefused):
        links.fetch_direct_link(
            "http://media.test/r0",
            runaway,
            max_bytes=4096,
            resolver=_resolver("127.0.0.1", port),
            policy=_only_loopback,
        )
    assert not runaway.exists()


def test_non_media_content_type_is_refused(media_server, tmp_path):
    server, port = media_server
    server.routes["/page"] = (200, {"Content-Type": "text/html"}, b"<html>")
    destination = tmp_path / "page.audio"

    with pytest.raises(links.LinkRefused):
        links.fetch_direct_link(
            "http://media.test/page",
            destination,
            max_bytes=4096,
            resolver=_resolver("127.0.0.1", port),
            policy=_only_loopback,
        )
    assert not destination.exists()


def test_declared_size_over_the_cap_is_refused(media_server, tmp_path):
    server, port = media_server
    server.routes["/big.mp3"] = (
        200,
        {"Content-Type": "audio/mpeg"},
        b"x" * 5000,
    )
    destination = tmp_path / "big.audio"

    with pytest.raises(links.LinkRefused):
        links.fetch_direct_link(
            "http://media.test/big.mp3",
            destination,
            max_bytes=1000,
            resolver=_resolver("127.0.0.1", port),
            policy=_only_loopback,
        )
    assert not destination.exists()


def test_streamed_size_over_the_cap_is_refused(media_server, tmp_path):
    server, port = media_server
    server.routes["/stream.mp3"] = (
        200,
        {"Content-Type": "audio/mpeg", "Content-Length": None},
        b"x" * 5000,
    )
    destination = tmp_path / "stream.audio"

    with pytest.raises(links.LinkRefused):
        links.fetch_direct_link(
            "http://media.test/stream.mp3",
            destination,
            max_bytes=1000,
            resolver=_resolver("127.0.0.1", port),
            policy=_only_loopback,
        )
    assert not destination.exists()


def test_a_non_decimal_content_length_is_ignored(media_server, tmp_path):
    server, port = media_server
    server.routes["/odd.mp3"] = (
        200,
        {"Content-Type": "audio/mpeg", "Content-Length": "\u00b2"},
        b"audio",
    )
    destination = tmp_path / "odd.audio"

    size = links.fetch_direct_link(
        "http://media.test/odd.mp3",
        destination,
        max_bytes=4096,
        resolver=_resolver("127.0.0.1", port),
        policy=_only_loopback,
    )
    assert size == 5
    assert destination.read_bytes() == b"audio"


def test_a_body_shorter_than_its_declared_length_is_refused(
    media_server, tmp_path
):
    server, port = media_server
    server.routes["/short.mp3"] = (
        200,
        {"Content-Type": "audio/mpeg", "Content-Length": "1000"},
        b"0123456789",
    )
    destination = tmp_path / "short.audio"

    with pytest.raises(links.LinkRefused):
        links.fetch_direct_link(
            "http://media.test/short.mp3",
            destination,
            max_bytes=4096,
            resolver=_resolver("127.0.0.1", port),
            policy=_only_loopback,
        )
    assert not destination.exists()


def test_an_absurdly_long_content_length_is_refused_without_conversion(
    media_server, tmp_path
):
    server, port = media_server
    server.routes["/long.mp3"] = (
        200,
        {"Content-Type": "audio/mpeg", "Content-Length": "9" * 5000},
        b"audio",
    )
    destination = tmp_path / "long.audio"

    with pytest.raises(links.LinkRefused):
        links.fetch_direct_link(
            "http://media.test/long.mp3",
            destination,
            max_bytes=4096,
            resolver=_resolver("127.0.0.1", port),
            policy=_only_loopback,
        )
    assert not destination.exists()


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.0.0.5",
        "172.16.4.4",
        "192.168.0.9",
        "169.254.1.1",
        "169.254.169.254",
        "0.0.0.0",
        "224.0.0.1",
        "240.0.0.1",
        "100.64.0.1",
        "198.18.0.1",
        "::1",
        "fc00::1",
        "fd00:ec2::254",
        "fe80::1",
        "ff02::1",
        "::",
        "::ffff:127.0.0.1",
    ],
)
def test_blocked_address_classes_are_refused(address, tmp_path):
    destination = tmp_path / "out.audio"
    with pytest.raises(links.LinkRefused):
        links.fetch_direct_link(
            "http://media.test/a.mp3",
            destination,
            max_bytes=4096,
            resolver=_resolver(address),
        )
    assert not destination.exists()


@pytest.mark.parametrize(
    "url",
    [
        "ftp://media.test/a.mp3",
        "file:///C:/Windows/win.ini",
        "javascript:alert(1)",
        "media.test/a.mp3",
        "",
        "http://",
    ],
)
def test_only_http_and_https_urls_reach_the_resolver(url, tmp_path):
    calls = []

    def resolver(host, port):
        calls.append(host)
        return [(socket.AF_INET, ("127.0.0.1", port))]

    with pytest.raises(links.LinkRefused):
        links.fetch_direct_link(
            url, tmp_path / "out.audio", max_bytes=4096, resolver=resolver
        )
    assert calls == []


def test_validate_link_leaves_hostnames_for_the_fetch():
    for url in (
        "http://media.test/a.mp3",
        "https://media.test:8443/a.mp3?token=x",
        "http://nonexistent.invalid/a.mp3",
    ):
        links.validate_link(url)


def test_credentials_in_a_link_are_refused(tmp_path):
    calls = []

    def resolver(host, port):
        calls.append(host)
        return [(socket.AF_INET, ("127.0.0.1", port))]

    with pytest.raises(links.LinkRefused):
        links.fetch_direct_link(
            "http://user:password@media.test/a.mp3",
            tmp_path / "out.audio",
            max_bytes=4096,
            resolver=resolver,
        )
    assert calls == []


def test_resolution_failures_are_refused(tmp_path):
    def empty(host, port):
        return []

    def broken(host, port):
        raise OSError("no dns today")

    for resolver in (empty, broken):
        with pytest.raises(links.LinkRefused):
            links.fetch_direct_link(
                "http://media.test/a.mp3",
                tmp_path / "out.audio",
                max_bytes=4096,
                resolver=resolver,
            )


def test_redirect_to_a_blocked_address_is_refused(media_server, tmp_path):
    server, port = media_server
    server.routes["/start"] = (
        302,
        {"Location": "http://internal.test/secret.mp3"},
        b"",
    )
    server.routes["/secret.mp3"] = (200, {"Content-Type": "audio/mpeg"}, b"x")
    calls = []

    def resolver(host, port_number):
        calls.append(host)
        if host == "media.test":
            return [(socket.AF_INET, ("127.0.0.1", port))]
        return [(socket.AF_INET, ("10.0.0.5", port_number))]

    destination = tmp_path / "redirect.audio"
    with pytest.raises(links.LinkRefused):
        links.fetch_direct_link(
            "http://media.test/start",
            destination,
            max_bytes=4096,
            resolver=resolver,
            policy=_only_loopback,
        )
    assert calls == ["media.test", "internal.test"]
    assert not destination.exists()


def test_dns_rebinding_cannot_swap_the_checked_address(media_server, tmp_path):
    server, port = media_server
    body = b"wav-ish" * 100
    server.routes["/audio.mp3"] = (200, {"Content-Type": "audio/mpeg"}, body)
    calls = []

    def resolver(host, port_number):
        calls.append(host)
        if len(calls) == 1:
            return [(socket.AF_INET, ("127.0.0.1", port))]
        return [(socket.AF_INET, ("10.0.0.5", port_number))]

    destination = tmp_path / "rebound.audio"
    size = links.fetch_direct_link(
        "http://media.test/audio.mp3",
        destination,
        max_bytes=4096,
        resolver=resolver,
        policy=_only_loopback,
    )
    assert size == len(body)
    assert destination.read_bytes() == body
    assert calls == ["media.test"]


def test_every_resolved_address_is_checked(tmp_path):
    def resolver(host, port):
        return [
            (socket.AF_INET, ("93.184.216.34", port)),
            (socket.AF_INET, ("10.0.0.5", port)),
        ]

    with pytest.raises(links.LinkRefused):
        links.fetch_direct_link(
            "http://media.test/a.mp3",
            tmp_path / "multi.audio",
            max_bytes=4096,
            resolver=resolver,
        )


def test_safe_url_drops_the_query_string():
    assert (
        links.safe_url("https://media.test/a.mp3?token=secret&x=1")
        == "https://media.test/a.mp3"
    )
    assert links.safe_url("not a url") == "not a url"


def _wav(seconds=1, rate=8000):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(struct.pack("<h", 0) * int(rate * seconds))
    return buffer.getvalue()


def _fake_fetch(body):
    def fetch(url, destination, *, max_bytes, **kwargs):
        destination.write_bytes(body)
        return len(body)

    return fetch


def _link_body(**overrides):
    body = {
        "url": "http://media.test/lecture.mp3",
        "title": "Linked lecture",
        "model": "large-v3-turbo",
        "language": "auto",
    }
    body.update(overrides)
    return body


def test_link_endpoint_downloads_and_queues(client, add_user, config, dbconn, monkeypatch):
    add_user("student")
    _login(client)
    recording = _wav(1)
    monkeypatch.setattr(links, "fetch_direct_link", _fake_fetch(recording))

    response = client.post(
        "/api/links", json=_link_body(), headers=CSRF_HEADERS
    )
    assert response.status_code == 201, response.text
    job_id = response.json()["job_id"]
    _drain(client)
    job = client.get(f"/api/jobs/{job_id}").json()
    assert job["state"] == "queued"
    assert job["source"] == "link"
    assert job["title"] == "Linked lecture"

    row = dbconn.execute(
        "SELECT upload_id FROM jobs WHERE id = ?", (job_id,)
    ).fetchone()
    audio = config.incoming_dir / f"{row['upload_id']}.audio"
    assert audio.read_bytes() == recording
    upload = dbconn.execute(
        "SELECT state FROM uploads WHERE id = ?", (row["upload_id"],)
    ).fetchone()
    assert upload["state"] == "complete"


def test_link_endpoint_records_a_failed_job(client, add_user, config, dbconn, monkeypatch):
    add_user("student")
    _login(client)

    def refuse(url, destination, *, max_bytes, **kwargs):
        raise links.LinkRefused("that address is not allowed")

    monkeypatch.setattr(links, "fetch_direct_link", refuse)
    response = client.post(
        "/api/links",
        json=_link_body(url="http://blocked.test/secret.mp3"),
        headers=CSRF_HEADERS,
    )
    assert response.status_code == 201
    job_id = response.json()["job_id"]
    _drain(client)
    job = client.get(f"/api/jobs/{job_id}").json()
    assert job["state"] == "failed"
    assert "not allowed" in job["message"]

    row = dbconn.execute(
        "SELECT upload_id FROM jobs WHERE id = ?", (job_id,)
    ).fetchone()
    upload = dbconn.execute(
        "SELECT state FROM uploads WHERE id = ?", (row["upload_id"],)
    ).fetchone()
    assert upload["state"] == "abandoned"
    assert not (config.incoming_dir / f"{row['upload_id']}.audio").exists()
    leftovers = [
        path.name
        for path in config.incoming_dir.iterdir()
        if path.name.endswith(".audio") or ".tmp-" in path.name
    ]
    assert leftovers == []


def test_link_endpoint_caps_the_queue(config, add_user, monkeypatch):
    add_user("student")
    with TestClient(create_app(replace(config, max_queued_jobs=1))) as client:
        _login(client)
        monkeypatch.setattr(links, "fetch_direct_link", _fake_fetch(_wav(1)))
        first = client.post(
            "/api/links", json=_link_body(), headers=CSRF_HEADERS
        )
        assert first.status_code == 201
        _drain(client)
        second = client.post(
            "/api/links", json=_link_body(), headers=CSRF_HEADERS
        )
        assert second.status_code == 429


def test_link_endpoint_validates_metadata(client, add_user, monkeypatch):
    add_user("student")
    _login(client)

    def unexpected(*args, **kwargs):
        raise AssertionError("the link must not be fetched")

    monkeypatch.setattr(links, "fetch_direct_link", unexpected)
    assert (
        client.post(
            "/api/links", json=_link_body(model="tiny"), headers=CSRF_HEADERS
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/links",
            json=_link_body(language="klingon"),
            headers=CSRF_HEADERS,
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/links",
            json=_link_body(expected_speakers=21),
            headers=CSRF_HEADERS,
        ).status_code
        == 400
    )


def test_link_endpoint_requires_authentication(client, monkeypatch):
    def unexpected(*args, **kwargs):
        raise AssertionError("must not fetch")

    monkeypatch.setattr(links, "fetch_direct_link", unexpected)
    response = client.post(
        "/api/links", json=_link_body(), headers=CSRF_HEADERS
    )
    assert response.status_code == 401

@pytest.mark.parametrize(
    "url",
    [
        "ftp://media.test/a.mp3",
        "file:///C:/Windows/win.ini",
        "http://user:password@media.test/a.mp3",
        "http://127.0.0.1/a.mp3",
        "http://10.0.0.5/a.mp3",
        "http://172.16.4.4/a.mp3",
        "http://192.168.0.9/a.mp3",
        "http://169.254.169.254/latest/meta-data",
        "http://0.0.0.0/a.mp3",
        "http://224.0.0.1/a.mp3",
        "http://127.1/a.mp3",
        "http://2130706433/a.mp3",
        "http://0x7f.0.0.1/a.mp3",
        "http://[::1]/a.mp3",
        "http://[fe80::1]/a.mp3",
        "http://[fc00::1]/a.mp3",
        "http://[2002:7f00:1::]/a.mp3",
        "http://[fec0::1]/a.mp3",
    ],
)
def test_an_unfetchable_link_is_refused_before_a_job_exists(
    url, client, add_user, config, dbconn, monkeypatch
):
    add_user("student")
    _login(client)

    def unexpected(*args, **kwargs):
        raise AssertionError("a refused link must never be fetched")

    monkeypatch.setattr(links, "fetch_direct_link", unexpected)
    response = client.post(
        "/api/links", json=_link_body(url=url), headers=CSRF_HEADERS
    )
    assert response.status_code == 400, response.text
    assert response.json()["detail"]
    assert dbconn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0
    assert dbconn.execute("SELECT COUNT(*) FROM uploads").fetchone()[0] == 0
    assert list(config.incoming_dir.iterdir()) == []


def test_a_public_literal_ip_link_is_still_accepted(
    client, add_user, monkeypatch
):
    add_user("student")
    _login(client)
    monkeypatch.setattr(links, "fetch_direct_link", _fake_fetch(_wav(1)))
    response = client.post(
        "/api/links",
        json=_link_body(url="http://93.184.216.34/a.mp3"),
        headers=CSRF_HEADERS,
    )
    assert response.status_code == 201, response.text
    _drain(client)


def test_a_hostname_that_resolves_to_a_private_address_fails_the_job(
    client, add_user, config, dbconn, monkeypatch
):
    add_user("student")
    _login(client)
    real_fetch = links.fetch_direct_link

    def private(url, destination, *, max_bytes, **kwargs):
        kwargs["resolver"] = _resolver("10.0.0.5")
        kwargs["policy"] = links.is_public_address
        return real_fetch(url, destination, max_bytes=max_bytes, **kwargs)

    monkeypatch.setattr(links, "fetch_direct_link", private)
    response = client.post(
        "/api/links", json=_link_body(), headers=CSRF_HEADERS
    )
    assert response.status_code == 201, response.text
    job_id = response.json()["job_id"]
    _drain(client)
    job = client.get(f"/api/jobs/{job_id}").json()
    assert job["state"] == "failed"
    assert "will not fetch" in job["message"]
    upload_id = _upload_id_of(dbconn, job_id)
    assert not (config.incoming_dir / f"{upload_id}.audio").exists()

def test_ipv6_transition_and_special_ranges_are_refused():
    blocked = [
        "2002:7f00:1::",
        "2002:a9fe:a9fe::",
        "64:ff9b::7f00:1",
        "64:ff9b::a9fe:a9fe",
        "64:ff9b:1::7f00:1",
        "2001::1",
        "fec0::1",
        "fec0:0:0:1::1",
        "::7f00:1",
        "::ffff:169.254.169.254",
        "::ffff:127.0.0.1",
    ]
    for value in blocked:
        assert links.is_public_address(ipaddress.ip_address(value)) is False
    assert links.is_public_address(ipaddress.ip_address("8.8.8.8")) is True
    assert links.is_public_address(ipaddress.ip_address("2606:4700:4700::1111"))
    assert links.is_public_address(ipaddress.ip_address("::ffff:8.8.8.8")) is True
class _DripHandler(BaseHTTPRequestHandler):
    delay = 0.5

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "audio/mpeg")
        self.end_headers()
        try:
            for _ in range(100):
                self.wfile.write(b"x")
                self.wfile.flush()
                time.sleep(self.delay)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def log_message(self, *args):
        pass


@pytest.fixture
def drip_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _DripHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server, server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
def test_slow_drip_is_aborted_by_the_total_deadline(drip_server, tmp_path):
    _, port = drip_server
    destination = tmp_path / "drip.audio"
    started = time.monotonic()
    with pytest.raises(links.LinkRefused):
        links.fetch_direct_link(
            "http://media.test/drip.mp3",
            destination,
            max_bytes=10 * 1024 * 1024,
            resolver=_resolver("127.0.0.1", port),
            policy=_only_loopback,
            timeout=1.0,
            deadline_seconds=0.8,
        )
    assert time.monotonic() - started < 6
    assert not destination.exists()


def test_slow_drip_is_aborted_by_minimum_throughput(drip_server, tmp_path):
    _, port = drip_server
    destination = tmp_path / "drip-bps.audio"
    started = time.monotonic()
    with pytest.raises(links.LinkRefused):
        links.fetch_direct_link(
            "http://media.test/drip.mp3",
            destination,
            max_bytes=10 * 1024 * 1024,
            resolver=_resolver("127.0.0.1", port),
            policy=_only_loopback,
            timeout=2.0,
            deadline_seconds=10.0,
            min_bytes_per_second=1024 * 1024,
            grace_seconds=0.0,
        )
    assert time.monotonic() - started < 8
    assert not destination.exists()
def _upload_id_of(dbconn, job_id):
    return dbconn.execute(
        "SELECT upload_id FROM jobs WHERE id = ?", (job_id,)
    ).fetchone()["upload_id"]
def test_link_job_is_not_claimable_until_its_audio_exists(
    client, add_user, config, dbconn, monkeypatch
):
    add_user("student")
    _login(client)
    started = threading.Event()
    release = threading.Event()
    recording = _wav(1)

    def slow(url, destination, *, max_bytes, **kwargs):
        started.set()
        assert release.wait(10)
        destination.write_bytes(recording)
        return len(recording)

    monkeypatch.setattr(links, "fetch_direct_link", slow)
    response = client.post("/api/links", json=_link_body(), headers=CSRF_HEADERS)
    assert response.status_code == 201, response.text
    job_id = response.json()["job_id"]
    assert started.wait(10)
    assert client.get(f"/api/jobs/{job_id}").json()["state"] == "fetching"
    assert queue.claim_next_job() is None
    upload_id = _upload_id_of(dbconn, job_id)
    assert not (config.incoming_dir / f"{upload_id}.audio").exists()

    release.set()
    _drain(client)
    assert client.get(f"/api/jobs/{job_id}").json()["state"] == "queued"
    claimed = queue.claim_next_job()
    assert claimed is not None and claimed["id"] == job_id
def test_unexpected_fetch_error_leaves_no_queued_job(
    client, add_user, config, dbconn, monkeypatch
):
    add_user("student")
    _login(client)

    def boom(url, destination, *, max_bytes, **kwargs):
        raise RuntimeError("boom http://secret/x?token=leak")

    monkeypatch.setattr(links, "fetch_direct_link", boom)
    response = client.post("/api/links", json=_link_body(), headers=CSRF_HEADERS)
    assert response.status_code == 201
    job_id = response.json()["job_id"]
    _drain(client)
    job = client.get(f"/api/jobs/{job_id}").json()
    assert job["state"] == "failed"
    assert job["message"] and "token" not in job["message"]
    upload_id = _upload_id_of(dbconn, job_id)
    upload = dbconn.execute(
        "SELECT state FROM uploads WHERE id = ?", (upload_id,)
    ).fetchone()
    assert upload["state"] == "abandoned"
    assert not (config.incoming_dir / f"{upload_id}.audio").exists()
    assert [path.name for path in config.incoming_dir.iterdir()] == []
    queued = dbconn.execute(
        "SELECT COUNT(*) FROM jobs WHERE state = 'queued'"
    ).fetchone()[0]
    assert queued == 0
def test_per_user_concurrent_link_fetches_are_capped(config, add_user, monkeypatch):
    add_user("student")
    started = threading.Event()
    release = threading.Event()
    recording = _wav(1)

    def slow(url, destination, *, max_bytes, **kwargs):
        started.set()
        assert release.wait(10)
        destination.write_bytes(recording)
        return len(recording)

    monkeypatch.setattr(links, "fetch_direct_link", slow)
    tuned = replace(config, max_user_link_fetches=1)
    with TestClient(create_app(tuned)) as client:
        _login(client)
        first = client.post("/api/links", json=_link_body(), headers=CSRF_HEADERS)
        assert first.status_code == 201, first.text
        assert started.wait(10)
        second = client.post("/api/links", json=_link_body(), headers=CSRF_HEADERS)
        assert second.status_code == 429
        release.set()
        _drain(client)

class _HeaderDripHandler(BaseHTTPRequestHandler):
    delay = 0.2

    def do_GET(self):
        try:
            self.wfile.write(b"HTTP/1.1 200 OK\r\n")
            self.wfile.flush()
            for part in (
                b"Content-Type: ",
                b"audio/mpeg\r\n",
                b"Content-Length: 64\r\n",
                b"\r\n",
            ):
                for byte in part:
                    self.wfile.write(bytes((byte,)))
                    self.wfile.flush()
                    time.sleep(self.delay)
        except OSError:
            pass

    def log_message(self, *args):
        pass


@pytest.fixture
def header_drip_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _HeaderDripHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server, server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_header_trickle_is_cut_off_by_the_deadline(header_drip_server, tmp_path):
    _, port = header_drip_server
    destination = tmp_path / "trickle.audio"
    started = time.monotonic()
    with pytest.raises(links.LinkRefused):
        links.fetch_direct_link(
            "http://media.test/trickle.mp3",
            destination,
            max_bytes=10 * 1024 * 1024,
            resolver=_resolver("127.0.0.1", port),
            policy=_only_loopback,
            timeout=5.0,
            deadline_seconds=0.8,
        )
    assert time.monotonic() - started < 4
    assert not destination.exists()


def test_a_cancelled_download_stops_reading(drip_server, tmp_path):
    _, port = drip_server
    destination = tmp_path / "cancelled.audio"
    started = time.monotonic()

    def should_cancel():
        return time.monotonic() - started > 0.6

    with pytest.raises(links.LinkCancelled):
        links.fetch_direct_link(
            "http://media.test/drip.mp3",
            destination,
            max_bytes=10 * 1024 * 1024,
            resolver=_resolver("127.0.0.1", port),
            policy=_only_loopback,
            timeout=5.0,
            deadline_seconds=30.0,
            should_cancel=should_cancel,
        )
    assert time.monotonic() - started < 5
    assert not destination.exists()

def _file_body():
    return {
        "source": "file",
        "title": "Lecture",
        "model": "large-v3-turbo",
        "language": "en",
    }


def _blocking_fetch(started, release, recording):
    def slow(url, destination, *, max_bytes, should_cancel=None, **kwargs):
        started.set()
        assert release.wait(10)
        destination.write_bytes(recording)
        return len(recording)

    return slow


def test_a_link_upload_does_not_use_an_open_upload_slot(
    client, add_user, monkeypatch
):
    add_user("student")
    _login(client)
    started = threading.Event()
    release = threading.Event()
    monkeypatch.setattr(
        links, "fetch_direct_link", _blocking_fetch(started, release, _wav(1))
    )

    response = client.post("/api/links", json=_link_body(), headers=CSRF_HEADERS)
    assert response.status_code == 201, response.text
    assert started.wait(10)
    for _ in range(3):
        posted = client.post(
            "/api/uploads", json=_file_body(), headers=CSRF_HEADERS
        )
        assert posted.status_code == 201, posted.text
    assert (
        client.post(
            "/api/uploads", json=_file_body(), headers=CSRF_HEADERS
        ).status_code
        == 429
    )
    release.set()
    _drain(client)


def test_a_fetching_link_upload_rejects_chunk_and_complete_routes(
    client, add_user, dbconn, monkeypatch
):
    add_user("student")
    _login(client)
    started = threading.Event()
    release = threading.Event()
    monkeypatch.setattr(
        links, "fetch_direct_link", _blocking_fetch(started, release, _wav(1))
    )

    response = client.post("/api/links", json=_link_body(), headers=CSRF_HEADERS)
    assert response.status_code == 201
    job_id = response.json()["job_id"]
    assert started.wait(10)
    upload_id = _upload_id_of(dbconn, job_id)

    chunk = client.put(
        f"/api/uploads/{upload_id}/chunks/0",
        content=b"x",
        headers={
            **CSRF_HEADERS,
            "X-Chunk-SHA256": hashlib.sha256(b"x").hexdigest(),
        },
    )
    assert chunk.status_code == 409
    complete = client.post(
        f"/api/uploads/{upload_id}/complete",
        json={"chunks": 1},
        headers=CSRF_HEADERS,
    )
    assert complete.status_code == 409
    release.set()
    _drain(client)

def test_cancelling_a_fetching_job_stops_the_download(
    client, add_user, config, dbconn, monkeypatch
):
    add_user("student")
    _login(client)
    started = threading.Event()
    cancelled = threading.Event()

    def slow(url, destination, *, max_bytes, should_cancel=None, **kwargs):
        started.set()
        for _ in range(200):
            if should_cancel is not None and should_cancel():
                cancelled.set()
                raise links.LinkCancelled("the download was cancelled")
            time.sleep(0.05)
        raise AssertionError("the fetch was never cancelled")

    monkeypatch.setattr(links, "fetch_direct_link", slow)
    response = client.post("/api/links", json=_link_body(), headers=CSRF_HEADERS)
    assert response.status_code == 201
    job_id = response.json()["job_id"]
    assert started.wait(10)

    cancel = client.post(f"/api/jobs/{job_id}/cancel", headers=CSRF_HEADERS)
    assert cancel.status_code == 200
    assert cancelled.wait(10)
    _drain(client)

    assert client.get(f"/api/jobs/{job_id}").json()["state"] == "cancelled"
    upload_id = _upload_id_of(dbconn, job_id)
    assert not (config.incoming_dir / f"{upload_id}.audio").exists()
    assert [
        path.name
        for path in config.incoming_dir.iterdir()
        if ".tmp-" in path.name
    ] == []



@pytest.fixture
def tls_handshake_drip_server():
    # A TCP server that drips bytes while the client reads a TLS handshake.
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    listener.settimeout(0.2)
    stop = threading.Event()

    def serve():
        while not stop.is_set():
            try:
                conn, _ = listener.accept()
            except OSError:
                continue

            def drip(sock):
                try:
                    # A valid TLS record header that declares 64 body bytes,
                    # then a body that never finishes. OpenSSL buffers the
                    # whole record before parsing it, so only the deadline
                    # watchdog (not a parse error) can end the handshake.
                    sock.sendall(b"\x16\x03\x01\x00\x40")
                    for _ in range(64):
                        if stop.is_set():
                            return
                        sock.sendall(b"\x00")
                        time.sleep(0.35)
                except OSError:
                    return
                finally:
                    sock.close()

            threading.Thread(target=drip, args=(conn,), daemon=True).start()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        yield listener.getsockname()[1]
    finally:
        stop.set()
        listener.close()
        thread.join(timeout=5)

def test_tls_handshake_trickle_is_cut_off_by_the_deadline(
    tls_handshake_drip_server, tmp_path
):
    port = tls_handshake_drip_server
    destination = tmp_path / "tls-trickle.audio"
    started = time.monotonic()
    with pytest.raises(links.LinkRefused):
        links.fetch_direct_link(
            "https://media.test/trickle.mp3",
            destination,
            max_bytes=10 * 1024 * 1024,
            resolver=_resolver("127.0.0.1", port),
            policy=_only_loopback,
            timeout=30.0,
            deadline_seconds=1.0,
        )
    assert time.monotonic() - started < 3
    assert not destination.exists()


def test_cancel_during_header_trickle_is_prompt(header_drip_server, tmp_path):
    _, port = header_drip_server
    destination = tmp_path / "cancel-headers.audio"
    started = time.monotonic()

    def should_cancel():
        return time.monotonic() - started > 0.6

    with pytest.raises(links.LinkCancelled):
        links.fetch_direct_link(
            "http://media.test/trickle.mp3",
            destination,
            max_bytes=10 * 1024 * 1024,
            resolver=_resolver("127.0.0.1", port),
            policy=_only_loopback,
            timeout=30.0,
            deadline_seconds=30.0,
            should_cancel=should_cancel,
        )
    assert time.monotonic() - started < 3
    assert not destination.exists()


def test_tls_handshake_deadline_is_enforced_by_the_watchdog(
    tls_handshake_drip_server, tmp_path, monkeypatch
):
    port = tls_handshake_drip_server
    aborts = []
    real_abort = links._abort

    def spy(sock_ref):
        aborts.append(sock_ref)
        real_abort(sock_ref)

    monkeypatch.setattr(links, "_abort", spy)
    # Give every socket operation the full timeout, so only the deadline
    # watchdog can end the handshake. With the per-operation timeout clipped to
    # the deadline (the default) this test could pass without the watchdog, so
    # this is what proves it was armed before the handshake started.
    monkeypatch.setattr(
        links, "_remaining_timeout", lambda timeout, deadline: timeout
    )
    destination = tmp_path / "tls-watchdog.audio"
    started = time.monotonic()
    with pytest.raises(links.LinkRefused):
        links.fetch_direct_link(
            "https://media.test/trickle.mp3",
            destination,
            max_bytes=10 * 1024 * 1024,
            resolver=_resolver("127.0.0.1", port),
            policy=_only_loopback,
            timeout=30.0,
            deadline_seconds=1.0,
        )
    assert time.monotonic() - started < 3
    assert aborts, "the deadline watchdog never aborted the handshake"
    assert not destination.exists()


def test_cancel_during_a_stalled_dns_lookup_is_prompt(tmp_path):
    destination = tmp_path / "dns-cancel.audio"
    started = time.monotonic()
    resolving = threading.Event()

    def resolver(host, port):
        resolving.set()
        time.sleep(5)
        return []

    def should_cancel():
        return time.monotonic() - started > 0.5

    with pytest.raises(links.LinkCancelled):
        links.fetch_direct_link(
            "http://media.test/stalled.mp3",
            destination,
            max_bytes=1024,
            resolver=resolver,
            policy=_only_loopback,
            timeout=5.0,
            deadline_seconds=30.0,
            should_cancel=should_cancel,
        )
    assert time.monotonic() - started < 3
    assert resolving.is_set()
    assert not destination.exists()


def test_shutdown_stops_an_in_flight_fetch_promptly(config, monkeypatch):
    pool = linkfetch.LinkFetchPool(config)
    observed = {}

    def fake_process_link(
        config_, user_id, upload_id, job_id, url, should_stop=None
    ):
        observed["called"] = True
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if should_stop is not None and should_stop():
                observed["stopped"] = True
                return
            time.sleep(0.02)

    monkeypatch.setattr(linkfetch, "process_link", fake_process_link)
    pool.submit(1, "u" * 32, "j" * 32, "http://media.test/x")
    deadline = time.monotonic() + 5
    while not observed.get("called") and time.monotonic() < deadline:
        time.sleep(0.01)
    assert observed.get("called"), "the fake fetch never started"

    started = time.monotonic()
    pool.shutdown()
    assert time.monotonic() - started < 3
    assert observed.get("stopped") is True
    assert pool.wait(1), "the pending counter was stranded"
    with pytest.raises(RuntimeError):
        pool.submit(1, "u" * 32, "j" * 32, "http://media.test/y")


def test_cancel_during_connect_is_prompt(tmp_path, monkeypatch):
    destination = tmp_path / "connect-cancel.audio"
    started = time.monotonic()

    class _StuckSocket:
        def setblocking(self, flag):
            pass

        def connect_ex(self, sockaddr):
            return errno.EWOULDBLOCK

        def getsockopt(self, *args):
            return 0

        def shutdown(self, how):
            pass

        def close(self):
            pass

    def stuck_wait(sock, timeout):
        time.sleep(min(timeout, 0.05))
        return [], [], []

    monkeypatch.setattr(links, "_make_socket", lambda family: _StuckSocket())
    monkeypatch.setattr(links, "_connect_wait", stuck_wait)

    def should_cancel():
        return time.monotonic() - started > 0.5

    with pytest.raises(links.LinkCancelled):
        links.fetch_direct_link(
            "http://media.test/a.mp3",
            destination,
            max_bytes=1024,
            resolver=_resolver("127.0.0.1", 80),
            policy=_only_loopback,
            timeout=30.0,
            deadline_seconds=30.0,
            should_cancel=should_cancel,
        )
    assert time.monotonic() - started < 3
    assert not destination.exists()

def test_link_failure_does_not_log_the_url_query(
    client, add_user, monkeypatch, caplog
):
    add_user("student")
    _login(client)

    def boom(url, destination, *, max_bytes, **kwargs):
        raise RuntimeError("boom http://secret/x?token=leak")

    monkeypatch.setattr(links, "fetch_direct_link", boom)
    with caplog.at_level(logging.WARNING):
        response = client.post(
            "/api/links", json=_link_body(), headers=CSRF_HEADERS
        )
        assert response.status_code == 201
        _drain(client)
    messages = "\n".join(record.getMessage() for record in caplog.records)
    assert "token" not in messages
    assert "leak" not in messages


def test_a_refused_link_does_not_log_the_url_query(
    client, add_user, monkeypatch, caplog
):
    add_user("student")
    _login(client)

    def refuse(url, destination, *, max_bytes, **kwargs):
        raise links.LinkRefused("boom http://secret/x?token=leak")

    monkeypatch.setattr(links, "fetch_direct_link", refuse)
    with caplog.at_level(logging.INFO):
        response = client.post(
            "/api/links", json=_link_body(), headers=CSRF_HEADERS
        )
        assert response.status_code == 201
        _drain(client)
    messages = "\n".join(record.getMessage() for record in caplog.records)
    assert "token" not in messages
    assert "leak" not in messages


def test_link_submit_during_shutdown_fails_the_job(client, add_user, dbconn):
    add_user("student")
    _login(client)
    client.app.state.link_fetcher.shutdown()
    response = client.post(
        "/api/links", json=_link_body(), headers=CSRF_HEADERS
    )
    assert response.status_code == 503
    job = dbconn.execute("SELECT state, message FROM jobs").fetchone()
    assert job["state"] == "failed"
    assert "shut" in job["message"]
    upload = dbconn.execute("SELECT state FROM uploads").fetchone()
    assert upload["state"] == "abandoned"