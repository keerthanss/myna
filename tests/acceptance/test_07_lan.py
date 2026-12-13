"""Acceptance tests: certificates and HTTPS on the local network (brief 07).

Black box: ``python -m server.certs`` and ``python -m server --lan`` run as
real subprocesses with their own data folders under ``data/tmp/qa``; clients
talk to them with httpx, trusting only the generated CA certificate.
"""
from __future__ import annotations

import ipaddress
import os
import socket
import ssl
import subprocess
import time
import uuid
from datetime import datetime, timezone

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.x509.oid import ExtendedKeyUsageOID

from .conftest import (
    CSRF_HEADER,
    PASSWORD,
    free_port,
    repo_root,
    venv_python,
)

CA_MEDIA_TYPE = "application/x-x509-ca-cert"
NETSTAT = ["netstat", "-ano", "-p", "tcp"]


def _env(data_dir):
    tmp = repo_root() / "data" / "tmp" / "qa" / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["MYNA_HOSTED_DATA"] = str(data_dir)
    env["TMP"] = str(tmp)
    env["TEMP"] = str(tmp)
    env["TMPDIR"] = str(tmp)
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _scratch(label):
    base = repo_root() / "data" / "tmp" / "qa" / "brief07-lan"
    folder = base / ("%s-%s" % (label, uuid.uuid4().hex[:10]))
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _certs(data_dir, env, command):
    return subprocess.run(
        [venv_python(), "-m", "server.certs", command],
        cwd=str(repo_root()),
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )


def _load(path):
    return x509.load_pem_x509_certificate(path.read_bytes())


def _default_route_ipv4():
    """This PC's private IPv4 address for the default route, if there is one."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("192.0.2.1", 9))
            address = ipaddress.ip_address(probe.getsockname()[0])
    except (OSError, ValueError):
        return None
    if (
        isinstance(address, ipaddress.IPv4Address)
        and address.is_private
        and not address.is_loopback
        and not address.is_link_local
    ):
        return str(address)
    return None
class LanServer:
    """``python -m server`` in a subprocess, with or without ``--lan``."""

    def __init__(self, label, lan=True):
        self.label = label
        self.lan = lan
        self.data_dir = _scratch(label)
        self.http_port = free_port()
        self.https_port = free_port()
        while self.https_port == self.http_port:
            self.https_port = free_port()
        self.env = _env(self.data_dir)
        self.stdout_path = self.data_dir / "server.stdout.log"
        self.stderr_path = self.data_dir / "server.stderr.log"
        self.proc = None
        self._stdout = None
        self._stderr = None

    @property
    def ca_cert(self):
        return self.data_dir / "certs" / "ca.crt"

    def init_certs(self):
        result = _certs(self.data_dir, self.env, "init")
        assert result.returncode == 0, result.stdout + result.stderr
        return self.ca_cert

    def args(self):
        args = [venv_python(), "-m", "server"]
        if self.lan:
            args += [
                "--lan",
                "--host",
                "127.0.0.1",
                "--port",
                str(self.http_port),
                "--lan-port",
                str(self.https_port),
            ]
        else:
            args += ["--port", str(self.http_port)]
        return args
    def start(self):
        self._stdout = self.stdout_path.open("w", encoding="utf-8")
        self._stderr = self.stderr_path.open("w", encoding="utf-8")
        self.proc = subprocess.Popen(
            self.args(),
            cwd=str(repo_root()),
            env=self.env,
            stdout=self._stdout,
            stderr=self._stderr,
            stdin=subprocess.DEVNULL,
        )
        return self

    def log_text(self):
        chunks = []
        for path in (self.stdout_path, self.stderr_path):
            try:
                chunks.append(path.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                pass
        return "\n".join(chunks)

    def stop(self):
        proc, self.proc = self.proc, None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass
            try:
                proc.wait(timeout=20)
            except Exception:
                try:
                    proc.kill()
                except OSError:
                    pass
                try:
                    proc.wait(timeout=10)
                except Exception:
                    pass
        for handle in (self._stdout, self._stderr):
            try:
                if handle is not None:
                    handle.close()
            except OSError:
                pass
        self._stdout = self._stderr = None

def _wait_http(server, timeout=60.0):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        if server.proc.poll() is not None:
            raise AssertionError(
                "the server exited during startup:\n" + server.log_text()
            )
        try:
            response = httpx.get(
                "http://127.0.0.1:%s/healthz" % server.http_port,
                timeout=2,
                trust_env=False,
            )
            if response.status_code == 200:
                return
        except httpx.HTTPError as exc:
            last = exc
        time.sleep(0.15)
    raise AssertionError(
        "the HTTP listener did not answer: %s\n%s"
        % (last, server.log_text())
    )

def _wait_https(server, ca_path, timeout=60.0):
    context = ssl.create_default_context(cafile=str(ca_path))
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        if server.proc.poll() is not None:
            raise AssertionError(
                "the server exited during startup:\n" + server.log_text()
            )
        try:
            with httpx.Client(
                base_url="https://127.0.0.1:%s" % server.https_port,
                verify=context,
                trust_env=False,
                timeout=httpx.Timeout(5),
            ) as client:
                if client.get("/healthz").status_code == 200:
                    return
        except httpx.HTTPError as exc:
            last = exc
        time.sleep(0.15)
    raise AssertionError(
        "the HTTPS listener did not answer: %s\n%s"
        % (last, server.log_text())
    )

def _add_user(server, username):
    result = subprocess.run(
        [
            venv_python(),
            "-m",
            "server.manage",
            "adduser",
            username,
            "--password-stdin",
        ],
        cwd=str(repo_root()),
        env=server.env,
        input=PASSWORD + "\n",
        text=True,
        capture_output=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return username


def _local_addresses(port):
    """Local TCP addresses on ``port`` from netstat (locale-proof)."""
    result = subprocess.run(
        NETSTAT, capture_output=True, text=True, timeout=60
    )
    suffix = ":" + str(port)
    addresses = set()
    for line in result.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[0].upper() == "TCP":
            if parts[1].endswith(suffix):
                addresses.add(parts[1])
    return addresses

def test_certs_init_creates_a_phone_usable_authority():
    data_dir = _scratch("certs")
    env = _env(data_dir)
    result = _certs(data_dir, env, "init")
    assert result.returncode == 0, result.stdout + result.stderr
    folder = data_dir / "certs"
    assert {path.name for path in folder.iterdir()} >= {
        "ca.key",
        "ca.crt",
        "server.key",
        "server.crt",
    }
    assert "Next: python -m server --lan" in result.stdout

    ca = _load(folder / "ca.crt")
    server = _load(folder / "server.crt")
    constraints = ca.extensions.get_extension_for_class(
        x509.BasicConstraints
    ).value
    assert constraints.ca is True
    assert constraints.path_length == 0
    usage = ca.extensions.get_extension_for_class(x509.KeyUsage).value
    assert usage.key_cert_sign is True
    assert usage.crl_sign is True
    assert ca.issuer == ca.subject

    eku = server.extensions.get_extension_for_class(
        x509.ExtendedKeyUsage
    ).value
    assert list(eku) == [ExtendedKeyUsageOID.SERVER_AUTH]
    assert server.issuer == ca.subject
    assert datetime.now(timezone.utc) >= server.not_valid_before_utc
    assert datetime.now(timezone.utc) <= server.not_valid_after_utc
    assert (
        server.not_valid_after_utc - server.not_valid_before_utc
    ).days <= 397

    san = server.extensions.get_extension_for_class(
        x509.SubjectAlternativeName
    ).value
    names = {
        name.lower() for name in san.get_values_for_type(x509.DNSName)
    }
    addresses = {
        str(address) for address in san.get_values_for_type(x509.IPAddress)
    }
    assert "localhost" in names
    assert "127.0.0.1" in addresses
    assert socket.gethostname().strip().rstrip(".").lower() in names
    route = _default_route_ipv4()
    if route:
        assert route in addresses, (route, addresses)
    key = serialization.load_pem_private_key(
        (folder / "server.key").read_bytes(), password=None
    )
    assert key.public_key().public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ) == server.public_key().public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    ca.public_key().verify(
        server.signature,
        server.tbs_certificate_bytes,
        padding.PKCS1v15(),
        server.signature_hash_algorithm,
    )

    keys = [
        path
        for path in data_dir.rglob("*")
        if path.is_file() and b"BEGIN PRIVATE KEY" in path.read_bytes()
    ]
    assert {path.name for path in keys} == {"ca.key", "server.key"}
    assert all(path.parent == folder for path in keys)

    ca_bytes = (folder / "ca.crt").read_bytes()
    first_serial = server.serial_number
    renewed_result = _certs(data_dir, env, "renew")
    assert renewed_result.returncode == 0, (
        renewed_result.stdout + renewed_result.stderr
    )
    renewed = _load(folder / "server.crt")
    assert renewed.serial_number != first_serial
    assert renewed.issuer == ca.subject
    assert (folder / "ca.crt").read_bytes() == ca_bytes
    renewed_key = serialization.load_pem_private_key(
        (folder / "server.key").read_bytes(), password=None
    )
    assert renewed_key.public_key().public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ) == renewed.public_key().public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )

def test_lan_server_serves_https_trusted_by_the_generated_ca():
    server = LanServer("lan")
    try:
        ca_path = server.init_certs()
        server.start()
        _wait_http(server)
        _wait_https(server, ca_path)

        with pytest.raises(httpx.ConnectError):
            httpx.get(
                "https://127.0.0.1:%s/healthz" % server.https_port,
                timeout=10,
                trust_env=False,
            )

        context = ssl.create_default_context(cafile=str(ca_path))
        client = httpx.Client(
            base_url="https://127.0.0.1:%s" % server.https_port,
            verify=context,
            trust_env=False,
            timeout=httpx.Timeout(60),
            headers={CSRF_HEADER: "1"},
        )
        try:
            assert client.get("/healthz").json() == {"ok": True}
            username = _add_user(server, "phone_" + uuid.uuid4().hex[:8])
            login = client.post(
                "/api/login",
                json={"username": username, "password": PASSWORD},
            )
            assert login.status_code == 200, login.text
            cookie = login.headers.get("set-cookie", "").lower()
            assert "secure" in cookie
            assert "httponly" in cookie
            assert "samesite=lax" in cookie
            assert client.get("/api/me").json() == {"username": username}
            assert client.get("/record").status_code == 200
            setup = client.get("/setup-phone")
            assert setup.status_code == 200
            assert "Certificate Trust Settings" in setup.text
            ca = client.get("/ca.crt")
            assert ca.status_code == 200, ca.text
            assert ca.headers["content-type"] == CA_MEDIA_TYPE
            assert ca.content == ca_path.read_bytes()
            assert b"BEGIN CERTIFICATE" in ca.content
            assert b"PRIVATE KEY" not in ca.content
            for route in (
                "/ca.key",
                "/server.key",
                "/certs/ca.key",
                "/certs/server.key",
                "/static/%2e%2e/certs/ca.key",
                "/static/..%2fcerts%2fserver.key",
                "/data/hosted/certs/ca.key",
            ):
                response = client.get(route)
                assert response.status_code in (404, 405), (
                    route,
                    response.status_code,
                )
                assert b"PRIVATE KEY" not in response.content, route
        finally:
            client.close()

        with httpx.Client(
            base_url="http://127.0.0.1:%s" % server.http_port,
            trust_env=False,
            timeout=httpx.Timeout(30),
        ) as plain:
            assert plain.get("/healthz").json() == {"ok": True}
        https_addresses = _local_addresses(server.https_port)
        assert "0.0.0.0:%s" % server.https_port in https_addresses, https_addresses
        http_addresses = _local_addresses(server.http_port)
        assert "127.0.0.1:%s" % server.http_port in http_addresses, http_addresses
        assert "0.0.0.0:%s" % server.http_port not in http_addresses, http_addresses

        log = server.log_text()
        assert "Phone URL: https://" in log, log[-3000:]
        assert "/setup-phone" in log
        assert "Myna HTTPS on port %s" % server.https_port in log
    finally:
        server.stop()


def test_plain_server_without_lan_stays_on_loopback():
    server = LanServer("plain", lan=False)
    try:
        server.start()
        _wait_http(server)
        addresses = _local_addresses(server.http_port)
        assert "127.0.0.1:%s" % server.http_port in addresses, addresses
        assert "0.0.0.0:%s" % server.http_port not in addresses, addresses
        assert "[::]:%s" % server.http_port not in addresses, addresses
        log = server.log_text()
        assert "Phone URL" not in log
        assert not (server.data_dir / "certs").exists()
    finally:
        server.stop()

def test_lan_without_certificates_refuses_to_start():
    server = LanServer("nocerts")
    result = subprocess.run(
        [
            venv_python(),
            "-m",
            "server",
            "--lan",
            "--host",
            "127.0.0.1",
            "--port",
            str(server.http_port),
            "--lan-port",
            str(server.https_port),
        ],
        cwd=str(repo_root()),
        env=server.env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 2, (
        result.returncode,
        result.stdout,
        result.stderr,
    )
    assert "server.certs init" in (result.stdout + result.stderr)