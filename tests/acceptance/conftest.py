"""Shared fixtures for hosted Myna acceptance tests (black box).

Every test talks HTTP to the real server: ``python -m server`` in its own
subprocess, its own data folder under ``data/tmp/qa`` and accounts created with
``python -m server.manage``.  Nothing here imports the product.
"""
from __future__ import annotations

import io
import json
import os
import socket
import subprocess
import sys
import time
import uuid
import wave
from pathlib import Path

import httpx
import pytest

CSRF_HEADER = "X-Myna-Request"
PASSWORD = "correct-horse-battery"


def repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def venv_python() -> str:
    root = repo_root()
    for candidate in (
        root / "venv" / "Scripts" / "python.exe",
        root / "venv" / "Scripts" / "python",
        Path(sys.executable),
    ):
        if candidate.exists():
            return str(candidate)
    return sys.executable


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)
        return sock.getsockname()[1]


def wav_bytes(seconds: float = 0.2, rate: int = 8000) -> bytes:
    """A tiny valid mono 16-bit WAV, generated with the stdlib."""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(b"\x00\x00" * int(rate * seconds))
    return buffer.getvalue()


def split(data: bytes, parts: int) -> list[bytes]:
    """Split ``data`` into at most ``parts`` consecutive pieces."""
    size = max(1, -(-len(data) // parts))
    return [data[i:i + size] for i in range(0, len(data), size)]


class Server:
    """The real hosted server in a subprocess with its own data folder."""

    def __init__(
        self,
        label: str,
        limits: dict | None = None,
        config: dict | None = None,
        secrets: str | None = None,
    ) -> None:
        self.label = label
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        base = repo_root() / "data" / "tmp" / "qa" / "servers"
        base.mkdir(parents=True, exist_ok=True)
        self.data_dir = base / f"{label}-{uuid.uuid4().hex[:12]}"
        self.limits = dict(limits or {})
        self.extra_config = dict(config or {})
        self.secrets = secrets
        self.proc = None
        self.env = None
        self._stdout = None
        self._stderr = None

    def start(self):
        self.data_dir.mkdir(parents=True, exist_ok=True)
        config = dict(self.extra_config)
        if self.limits:
            config["limits"] = self.limits
        (self.data_dir / "config.json").write_text(
            json.dumps(config), encoding="utf-8"
        )
        if self.secrets is not None:
            (self.data_dir / "secrets.env").write_text(
                self.secrets, encoding="utf-8"
            )
        tmp = repo_root() / "data" / "tmp" / "qa" / "tmp"
        tmp.mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        env["MYNA_HOSTED_DATA"] = str(self.data_dir)
        env["TMP"] = str(tmp)
        env["TEMP"] = str(tmp)
        env["TMPDIR"] = str(tmp)
        env["PYTHONIOENCODING"] = "utf-8"
        self.env = env
        self._stdout = (self.data_dir / "server.stdout.log").open(
            "w", encoding="utf-8"
        )
        self._stderr = (self.data_dir / "server.stderr.log").open(
            "w", encoding="utf-8"
        )
        self.proc = subprocess.Popen(
            [
                venv_python(),
                "-m",
                "server",
                "--host",
                "127.0.0.1",
                "--port",
                str(self.port),
            ],
            cwd=str(repo_root()),
            env=env,
            stdout=self._stdout,
            stderr=self._stderr,
            stdin=subprocess.DEVNULL,
        )
        try:
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                if self.proc.poll() is not None:
                    raise RuntimeError(
                        "server exited during startup:\n" + self.tail_logs()
                    )
                try:
                    response = httpx.get(
                        f"{self.url}/healthz", timeout=1, trust_env=False
                    )
                    if response.status_code == 200:
                        return self
                except Exception:
                    pass
                time.sleep(0.15)
            raise RuntimeError(
                "server did not become healthy:\n" + self.tail_logs()
            )
        except BaseException:
            self.stop()
            raise

    def tail_logs(self) -> str:
        chunks = []
        for name in ("server.stderr.log", "server.stdout.log", "server.log"):
            path = self.data_dir / name
            if path.is_file():
                try:
                    text = path.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                chunks.append(f"--- {name} ---\n{text[-4000:]}")
        return "\n".join(chunks)

    def stop(self) -> None:
        proc, self.proc = self.proc, None
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass
            try:
                proc.wait(timeout=15)
            except Exception:
                pass
        for handle in (self._stdout, self._stderr):
            try:
                if handle is not None:
                    handle.close()
            except OSError:
                pass
        self._stdout = self._stderr = None

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc_info):
        self.stop()
    def create_user(self, username: str, password: str = PASSWORD) -> str:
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
            env=self.env,
            input=password + "\n",
            text=True,
            capture_output=True,
            timeout=120,
        )
        if result.returncode != 0:
            raise RuntimeError(
                f"adduser failed ({result.returncode}):\n"
                f"{result.stdout}\n{result.stderr}"
            )
        return username

    def login(self, username: str, password: str = PASSWORD) -> httpx.Client:
        client = httpx.Client(
            base_url=self.url,
            headers={CSRF_HEADER: "1"},
            follow_redirects=False,
            timeout=httpx.Timeout(30),
            trust_env=False,
        )
        response = client.post(
            "/api/login", json={"username": username, "password": password}
        )
        if response.status_code != 200:
            client.close()
            raise RuntimeError(
                f"login failed ({response.status_code}): {response.text}"
            )
        return client

    def new_client(self, prefix: str = "qa") -> httpx.Client:
        username = f"{prefix}_{uuid.uuid4().hex[:10]}"
        self.create_user(username)
        return self.login(username)

    def anon_client(self) -> httpx.Client:
        return httpx.Client(
            base_url=self.url,
            follow_redirects=False,
            timeout=httpx.Timeout(30),
            trust_env=False,
        )
    def incoming_root(self) -> Path:
        return self.data_dir / "incoming"

    def audio_path(self, upload_id: str) -> Path:
        return self.incoming_root() / f"{upload_id}.audio"

    def incoming_names(self) -> set[str]:
        root = self.incoming_root()
        if not root.is_dir():
            return set()
        return {entry.name for entry in root.iterdir()}

    def files_for(self, upload_id: str) -> list[Path]:
        root = self.incoming_root()
        if not root.is_dir():
            return []
        return [
            entry
            for entry in root.iterdir()
            if entry.name.startswith(upload_id)
        ]

    def log_text(self) -> str:
        chunks = []
        for name in ("server.log", "server.stdout.log", "server.stderr.log"):
            path = self.data_dir / name
            if not path.is_file():
                continue
            try:
                chunks.append(
                    path.read_text(encoding="utf-8", errors="replace")
                )
            except OSError:
                continue
        return "\n".join(chunks)


def _serve(label: str, limits: dict | None = None):
    server = Server(label, limits)
    server.start()
    return server


@pytest.fixture(scope="session")
def default_server():
    server = _serve("default")
    try:
        yield server
    finally:
        server.stop()


@pytest.fixture(scope="module")
def small_server():
    server = _serve(
        "small",
        {
            "max_chunk_bytes": 2048,
            "max_file_bytes": 3000,
            "max_chunks": 4,
            "max_duration_seconds": 60,
        },
    )
    try:
        yield server
    finally:
        server.stop()


@pytest.fixture(scope="module")
def duration_server():
    server = _serve(
        "duration",
        {
            "max_duration_seconds": 1,
            "max_file_bytes": 4_000_000,
            "max_chunk_bytes": 1_000_000,
            "max_chunks": 20,
        },
    )
    try:
        yield server
    finally:
        server.stop()


@pytest.fixture(scope="module")
def queue_server():
    server = _serve(
        "queue",
        {
            "max_queued_jobs": 2,
            "max_open_uploads": 3,
            "max_duration_seconds": 30,
            "max_file_bytes": 4_000_000,
            "max_chunk_bytes": 1_000_000,
            "max_chunks": 20,
        },
    )
    try:
        yield server
    finally:
        server.stop()


@pytest.fixture
def client(default_server):
    client = default_server.new_client()
    try:
        yield client
    finally:
        client.close()


def sha(data: bytes) -> str:
    import hashlib

    return hashlib.sha256(data).hexdigest()


def create_upload(client, **overrides):
    body = {"source": "file", "title": "QA upload", "model": "large-v3-turbo"}
    body.update(overrides)
    response = client.post("/api/uploads", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def put_chunk(client, upload_id, index, data, header=None):
    return client.put(
        f"/api/uploads/{upload_id}/chunks/{index}",
        content=data,
        headers={"X-Chunk-SHA256": sha(data) if header is None else header},
    )


def complete(client, upload_id, chunks):
    return client.post(
        f"/api/uploads/{upload_id}/complete", json={"chunks": chunks}
    )


def queued_upload(client, data=None, parts=1, **overrides):
    data = data if data is not None else wav_bytes(0.2)
    info = create_upload(client, **overrides)
    upload_id = info["id"]
    pieces = split(data, parts)
    for index, piece in enumerate(pieces):
        response = put_chunk(client, upload_id, index, piece)
        assert response.status_code == 200, response.text
    response = complete(client, upload_id, len(pieces))
    assert response.status_code == 200, response.text
    return upload_id, response.json()["job_id"]


# --- Brief 05: real worker and GPU helpers (black box) ----------------------

import contextlib


FIVE_MINUTE_START = 10 * 60
FIVE_MINUTE_LENGTH = 5 * 60


def _clip_is_usable(path: Path) -> bool:
    """A cut clip whose packets run 0-300 s, not the source timeline."""
    try:
        import av

        with av.open(str(path)) as container:
            duration = float(container.duration or 0) / av.time_base
            if not 250 <= duration <= 350:
                return False
            stamps = [
                float(packet.pts * packet.time_base)
                for packet in container.demux(container.streams.audio[0])
                if packet.pts is not None
            ]
        return bool(stamps) and stamps[0] < 2.0 and 290 <= stamps[-1] <= 310
    except Exception:
        return False


def _make_clip(source: Path, destination: Path, start: float, end: float) -> None:
    """Cut a clip by remuxing packets; no re-encode and no network."""
    import av

    destination.parent.mkdir(parents=True, exist_ok=True)
    with av.open(str(source)) as incoming:
        stream = incoming.streams.audio[0]
        with av.open(str(destination), "w", format="mp4") as outgoing:
            template = outgoing.add_stream_from_template(stream)
            incoming.seek(start * av.time_base)
            offset = None
            for packet in incoming.demux(stream):
                if packet.pts is None:
                    continue
                moment = float(packet.pts * packet.time_base)
                if moment >= end:
                    break
                if moment < start:
                    continue
                if offset is None:
                    offset = packet.pts - int(
                        round((moment - start) / packet.time_base)
                    )
                packet.pts -= offset
                if packet.dts is not None:
                    packet.dts -= offset
                packet.stream = template
                outgoing.mux(packet)


@pytest.fixture(scope="session")
def five_minute_clip() -> Path:
    """Five minutes from 10:00 of the lecture, cut once into data/tmp/qa."""
    destination = repo_root() / "data" / "tmp" / "qa" / "clip-AIfBT-10m-5m.m4a"
    if not _clip_is_usable(destination):
        source = repo_root() / "audio_samples" / "AIfBT.mp3"
        if not source.is_file():
            pytest.skip("audio_samples/AIfBT.mp3 is not available")
        _make_clip(
            source,
            destination,
            FIVE_MINUTE_START,
            FIVE_MINUTE_START + FIVE_MINUTE_LENGTH,
        )
    return destination


@pytest.fixture(scope="module")
def worker_server():
    server = _serve("worker")
    try:
        yield server
    finally:
        server.stop()


def upload_media(
    client,
    path,
    chunk_bytes: int = 8 * 1024 * 1024,
    title: str = "QA media",
    **overrides,
):
    """Upload a real media file through the API and queue one job."""
    data = Path(path).read_bytes()
    parts = max(1, -(-len(data) // chunk_bytes))
    return queued_upload(client, data, parts=parts, title=title, **overrides)


def run_worker(server: Server, timeout: float = 900.0):
    """Run the real worker until it has processed at most one job."""
    return subprocess.run(
        [venv_python(), "-m", "server.worker", "--once"],
        cwd=str(repo_root()),
        env=server.env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


@contextlib.contextmanager
def worker_process(server: Server):
    """A background real worker, always killed when the with-block exits."""
    stdout = (server.data_dir / "worker.stdout.log").open("w", encoding="utf-8")
    stderr = (server.data_dir / "worker.stderr.log").open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [venv_python(), "-m", "server.worker", "--once"],
        cwd=str(repo_root()),
        env=server.env,
        stdout=stdout,
        stderr=stderr,
        stdin=subprocess.DEVNULL,
    )
    try:
        yield proc
    finally:
        if proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass
        try:
            proc.wait(timeout=30)
        except Exception:
            pass
        stdout.close()
        stderr.close()


def worker_log_text(server: Server) -> str:
    path = server.data_dir / "worker.log"
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def wait_for_job_state(client, job_id: str, states, timeout: float = 120.0) -> dict:
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        response = client.get(f"/api/jobs/{job_id}")
        assert response.status_code == 200, response.text
        last = response.json()
        if last["state"] in states:
            return last
        time.sleep(0.2)
    raise AssertionError(f"job {job_id} never reached {states}; last was {last}")
