from __future__ import annotations

import os
import socket
import ssl
import subprocess
import sys
import threading
import time

import httpx
import pytest

from conftest import CSRF_HEADERS, PASSWORD, REPO_ROOT
from server import auth, certs, db
from server.app import create_app, uvicorn_configs


def _wait_started(server, timeout=30):
    deadline = time.monotonic() + timeout
    while not server.started:
        if time.monotonic() > deadline:
            raise AssertionError("the HTTPS listener did not start")
        time.sleep(0.02)


def _https_port(server):
    return server.servers[0].sockets[0].getsockname()[1]


def test_uvicorn_configs_bind_http_to_loopback_and_https_everywhere(config):
    certs.init(config.certs_dir)
    app = create_app(config)
    http, https = uvicorn_configs(app, config, lan_port=8443)
    assert (http.host, http.port) == (config.host, config.port)
    assert (https.host, https.port) == ("0.0.0.0", 8443)
    assert https.ssl_keyfile == str(config.certs_dir / "server.key")
    assert https.ssl_certfile == str(config.certs_dir / "server.crt")
    assert http.lifespan == "auto"
    assert https.lifespan == "off"


def test_uvicorn_configs_refuse_to_start_without_certificates(config):
    app = create_app(config)
    with pytest.raises(certs.CertsError):
        uvicorn_configs(app, config)

def test_https_listener_is_trusted_by_the_generated_ca(config, add_user):
    import uvicorn

    add_user("student")
    paths = certs.init(config.certs_dir)
    app = create_app(config)
    # Drive the HTTPS listener through the same configuration --lan ships
    # (lifespan off, generated certificate), bound to loopback on port 0.
    _, https_config = uvicorn_configs(app, config, lan_port=0)
    https_config.host = "127.0.0.1"
    server = uvicorn.Server(https_config)
    thread = threading.Thread(
        target=server.run, name="myna-https-test", daemon=True
    )
    thread.start()
    try:
        _wait_started(server)
        port = _https_port(server)
        trusted = ssl.create_default_context(cafile=str(paths.ca_cert))
        untrusted = ssl.create_default_context()
        with pytest.raises(httpx.ConnectError):
            httpx.get(
                f"https://127.0.0.1:{port}/healthz",
                verify=untrusted,
                trust_env=False,
                timeout=httpx.Timeout(20),
            )
        with httpx.Client(
            base_url=f"https://127.0.0.1:{port}",
            verify=trusted,
            trust_env=False,
            timeout=httpx.Timeout(20),
        ) as client:
            assert client.get("/healthz").json() == {"ok": True}
            login = client.post(
                "/api/login",
                json={"username": "student", "password": PASSWORD},
                headers=CSRF_HEADERS,
            )
            assert login.status_code == 200, login.text
            cookie = login.headers.get("set-cookie", "").lower()
            assert "secure" in cookie
            assert "httponly" in cookie
            assert client.get("/api/me").json() == {"username": "student"}
            ca = client.get("/ca.crt")
            assert ca.status_code == 200
            assert ca.content == paths.ca_cert.read_bytes()
    finally:
        server.should_exit = True
        thread.join(timeout=20)
    assert not thread.is_alive()


def test_the_session_cookie_is_not_secure_over_plain_http(client, add_user):
    add_user("student")
    login = client.post(
        "/api/login",
        json={"username": "student", "password": PASSWORD},
        headers=CSRF_HEADERS,
    )
    assert login.status_code == 200, login.text
    cookie = login.headers.get("set-cookie", "").lower()
    assert "httponly" in cookie
    assert "secure" not in cookie


def _free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _wait_for(client, path, timeout=30):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            response = client.get(path)
            if response.status_code == 200:
                return response
        except httpx.HTTPError as exc:
            last = exc
        time.sleep(0.1)
    raise AssertionError(f"{path} did not answer on the --lan listener: {last}")


def test_serve_lan_starts_both_listeners_with_the_generated_ca(config, tmp_path):
    paths = certs.init(config.certs_dir)
    conn = db.connect(config.db_path)
    try:
        db.init_db(conn)
        db.create_user(conn, "student", auth.hash_password(PASSWORD))
    finally:
        conn.close()

    http_port = _free_port()
    https_port = _free_port()
    while https_port == http_port:
        https_port = _free_port()
    log_path = tmp_path / "serve-lan.log"
    env = dict(os.environ, MYNA_HOSTED_DATA=str(config.data_dir))
    with open(log_path, "wb") as output:
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "server",
                "--lan",
                "--host",
                "127.0.0.1",
                "--port",
                str(http_port),
                "--lan-port",
                str(https_port),
            ],
            cwd=str(REPO_ROOT),
            env=env,
            stdout=output,
            stderr=subprocess.STDOUT,
        )
        try:
            trusted = ssl.create_default_context(cafile=str(paths.ca_cert))
            with httpx.Client(
                base_url=f"https://127.0.0.1:{https_port}",
                verify=trusted,
                trust_env=False,
                timeout=httpx.Timeout(20),
            ) as client:
                _wait_for(client, "/healthz")
                login = client.post(
                    "/api/login",
                    json={"username": "student", "password": PASSWORD},
                    headers=CSRF_HEADERS,
                )
                assert login.status_code == 200, login.text
                cookie = login.headers.get("set-cookie", "").lower()
                assert "secure" in cookie
                assert "httponly" in cookie
                ca = client.get("/ca.crt")
                assert ca.content == paths.ca_cert.read_bytes()
            with httpx.Client(
                base_url=f"http://127.0.0.1:{http_port}",
                trust_env=False,
                timeout=httpx.Timeout(20),
            ) as plain:
                _wait_for(plain, "/healthz")
        finally:
            process.terminate()
            try:
                process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)
    assert process.returncode is not None