"""Fetch a direct media URL into the incoming folder, safely.

The host is resolved exactly once per hop, every resolved address is checked
against a policy, and the socket is opened to the very address that was
checked. Nothing resolves the name a second time, so a DNS server cannot
answer "public" for the check and "private" for the connection.
"""

from __future__ import annotations

import errno
import http.client
import ipaddress
import logging
import select
import socket
import ssl
import threading
import time
from pathlib import Path
from typing import Callable, Sequence
from urllib.parse import urljoin, urlsplit

logger = logging.getLogger(__name__)

MAX_REDIRECTS = 3
LINK_TIMEOUT_SECONDS = 30
COPY_BLOCK_BYTES = 1024 * 1024
CANCEL_POLL_SECONDS = 0.1
_CONNECT_IN_PROGRESS = frozenset(
    (errno.EINPROGRESS, errno.EWOULDBLOCK, errno.EALREADY, errno.EINTR)
)
ALLOWED_TYPE_PREFIXES = ("audio/", "video/")
ALLOWED_TYPES = frozenset({"application/octet-stream", "application/ogg"})
DEFAULT_PORTS = {"http": 80, "https": 443}
MAX_URL_LENGTH = 2048
MAX_DECLARED_LENGTH_DIGITS = 20

# Address families no public media host can legitimately need, refused
# explicitly so the policy does not depend on the running Python version.
_BLOCKED_V6_NETWORKS = tuple(
    ipaddress.ip_network(value)
    for value in (
        "2002::/16",       # 6to4
        "64:ff9b::/96",    # NAT64
        "64:ff9b:1::/48",  # local-use NAT64
        "2001::/32",       # Teredo
        "fec0::/10",       # deprecated site-local
        "::/96",           # deprecated IPv4-compatible
    )
)

Resolver = Callable[[str, int], Sequence[tuple[int, tuple]]]
Policy = Callable[[object], bool]

_SSL_CONTEXT = ssl.create_default_context()


class LinkRefused(Exception):
    """The URL is not a direct, public, media link this server will fetch."""


class LinkCancelled(Exception):
    """The job was cancelled while its download was running."""


def safe_url(url: str) -> str:
    """The URL without its query string, for logs."""

    try:
        parts = urlsplit(url)
    except ValueError:
        return "<unparseable url>"
    if not parts.scheme and not parts.netloc:
        return url.split("?", 1)[0]
    return f"{parts.scheme}://{parts.netloc}{parts.path}"


def is_public_address(address) -> bool:
    """True only for addresses a public media host could legitimately use."""

    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            return is_public_address(address.ipv4_mapped)
        if any(address in network for network in _BLOCKED_V6_NETWORKS):
            return False
    return (
        address.is_global
        and not address.is_private
        and not address.is_loopback
        and not address.is_link_local
        and not address.is_multicast
        and not address.is_unspecified
        and not address.is_reserved
    )


def _default_resolver(host: str, port: int) -> list[tuple[int, tuple]]:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [(info[0], info[4]) for info in infos]


def resolve_targets(
    host: str,
    port: int,
    resolver: Resolver,
    policy: Policy,
) -> list[tuple[int, tuple]]:
    """Resolve once and refuse the whole host if any address is not allowed."""

    try:
        answers = resolver(host, port)
    except (OSError, UnicodeError) as exc:
        raise LinkRefused("could not resolve the link's host") from exc
    if not answers:
        raise LinkRefused("the link's host did not resolve")
    targets: list[tuple[int, tuple]] = []
    for family, sockaddr in answers:
        try:
            address = ipaddress.ip_address(str(sockaddr[0]).split("%")[0])
        except ValueError as exc:
            raise LinkRefused("the link's host resolved oddly") from exc
        if not policy(address):
            raise LinkRefused(
                "the link resolves to an address this server will not fetch"
            )
        targets.append((family, sockaddr))
    return targets


def _parse_url(url: str):
    if not isinstance(url, str) or not url or len(url) > MAX_URL_LENGTH:
        raise LinkRefused("the link is empty or too long")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError as exc:
        raise LinkRefused("the link is not a valid URL") from exc
    if parts.scheme not in DEFAULT_PORTS:
        raise LinkRefused("only http and https links are supported")
    if parts.username or parts.password:
        raise LinkRefused("links with a username or password are not supported")
    host = parts.hostname
    if not host:
        raise LinkRefused("the link has no host")
    if port is None:
        port = DEFAULT_PORTS[parts.scheme]
    return parts, host, port


def _literal_address(host: str):
    """The IP a host names literally, or None when it is a DNS name.

    ``ipaddress`` refuses the numeric IPv4 shorthands (``127.1``,
    ``2130706433`` and the hex and octal forms), but the resolver still treats
    them as addresses, so they are converted here to be checked too.
    """

    try:
        return ipaddress.ip_address(host)
    except ValueError:
        pass
    try:
        return ipaddress.IPv4Address(socket.inet_aton(host))
    except OSError:
        return None


def validate_link(url: str, policy: Policy = is_public_address) -> None:
    """Refuse, before a job exists, a link that can never be fetched.

    Checks everything decidable without DNS: the scheme, credentials and a
    host that is a literal IP address in a blocked range. A hostname is left
    for the fetch, which resolves it exactly once and checks every address it
    gets back. The fetcher and this check share ``is_public_address`` so the
    two can never disagree.
    """

    _, host, _ = _parse_url(url)
    literal = host.split("%", 1)[0].rstrip(".")
    address = _literal_address(literal)
    if address is None:
        return
    if not policy(address):
        raise LinkRefused(
            "the link points at an address this server will not fetch"
        )


def _remaining_timeout(timeout: float, deadline: float | None) -> float:
    """The per-operation timeout, clipped to whatever is left of the deadline."""

    if deadline is None:
        return timeout
    left = deadline - time.monotonic()
    if left <= 0:
        raise LinkRefused("the download took too long")
    return min(timeout, left)


def _check_deadline(deadline: float | None) -> None:
    if deadline is not None and time.monotonic() >= deadline:
        raise LinkRefused("the download took too long")


def _make_socket(family: int) -> socket.socket:
    """Create the socket for one checked address (a seam for tests)."""

    return socket.socket(family, socket.SOCK_STREAM)


def _connect_wait(sock, timeout: float):
    """Wait up to ``timeout`` seconds for a pending connect to finish."""

    return select.select([], [sock], [sock], timeout)


def _connect_socket(
    sock,
    sockaddr: tuple,
    timeout: float,
    deadline: float | None,
    should_cancel: Callable[[], bool] | None,
) -> None:
    """Connect without blocking past the deadline or a cancel.

    ``connect_ex`` on a non-blocking socket returns straight away, so the wait
    for the handshake is a short ``select`` loop that re-checks the deadline and
    the cancel flag between slices. On Windows ``shutdown`` cannot wake a socket
    blocked inside ``connect``, so this polling is what makes a cancel during
    connect prompt instead of bounded by the socket timeout.
    """

    sock.setblocking(False)
    result = sock.connect_ex(sockaddr)
    if result == 0:
        return
    if result not in _CONNECT_IN_PROGRESS:
        raise OSError(result, "could not connect to the link's host")
    attempt_deadline = None if timeout is None else time.monotonic() + timeout
    while True:
        _check_deadline(deadline)
        _check_cancelled(should_cancel)
        now = time.monotonic()
        if attempt_deadline is not None and now >= attempt_deadline:
            raise OSError("the connect timed out")
        waits = [CANCEL_POLL_SECONDS]
        if attempt_deadline is not None:
            waits.append(attempt_deadline - now)
        if deadline is not None:
            waits.append(deadline - now)
        _, writable, failed = _connect_wait(sock, max(0.0, min(waits)))
        if writable or failed:
            error = sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
            _check_cancelled(should_cancel)
            if error:
                raise OSError(error, "could not connect to the link's host")
            return


def _open_connection(
    targets: Sequence[tuple[int, tuple]],
    host: str,
    port: int,
    scheme: str,
    timeout: float,
    deadline: float | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> tuple[http.client.HTTPConnection, threading.Timer | None, threading.Event | None]:
    """Connect to one of the already-checked addresses; never resolve again.

    The deadline and cancel watchdogs are armed before ``connect`` so a host
    that trickles bytes during the TLS handshake cannot pin the worker past the
    deadline, nor delay a cancel until a socket timeout. The caller must stop
    the watchdogs once the connection is closed.
    """

    for family, sockaddr in targets:
        sock = _make_socket(family)
        sock_ref = [sock]
        deadline_timer, cancel_stop = _arm_watchdog(
            sock_ref, deadline, should_cancel
        )
        try:
            _connect_socket(
                sock, sockaddr, timeout, deadline, should_cancel
            )
            if scheme == "https":
                sock.settimeout(_remaining_timeout(timeout, deadline))
                tls_sock = _SSL_CONTEXT.wrap_socket(
                    sock, server_hostname=host, do_handshake_on_connect=False
                )
                sock_ref[0] = tls_sock
                tls_sock.do_handshake()
                sock = tls_sock
            _check_deadline(deadline)
        except OSError as exc:
            _stop_watchdogs(deadline_timer, cancel_stop)
            sock_ref[0].close()
            _check_cancelled(should_cancel)
            if deadline is not None and time.monotonic() >= deadline:
                raise LinkRefused("the download took too long") from exc
            continue
        except LinkRefused:
            _stop_watchdogs(deadline_timer, cancel_stop)
            sock_ref[0].close()
            raise
        except LinkCancelled:
            _stop_watchdogs(deadline_timer, cancel_stop)
            sock_ref[0].close()
            raise
        connection = http.client.HTTPConnection(host, port, timeout=timeout)
        connection.sock = sock
        return connection, deadline_timer, cancel_stop
    raise LinkRefused("could not connect to the link's host")


def _declared_content_length(value: str | None, max_bytes: int) -> int | None:
    """Parse a Content-Length only after bounding its digits.

    A digit string longer than ``MAX_DECLARED_LENGTH_DIGITS`` is refused as too
    large without ever being converted, so an absurd header cannot make the
    server spend time on a huge ``int()``.
    """

    if value is None:
        return None
    text = value.strip()
    if not text.isascii() or not text.isdigit():
        return None
    if len(text) > MAX_DECLARED_LENGTH_DIGITS:
        raise LinkRefused("the file is larger than this server accepts")
    length = int(text)
    if length > max_bytes:
        raise LinkRefused("the file is larger than this server accepts")
    return length


def _allowed_content_type(value: str | None) -> bool:
    if not value:
        return False
    media = value.split(";", 1)[0].strip().lower()
    return media.startswith(ALLOWED_TYPE_PREFIXES) or media in ALLOWED_TYPES


def fetch_direct_link(
    url: str,
    destination: Path,
    *,
    max_bytes: int,
    resolver: Resolver = _default_resolver,
    policy: Policy = is_public_address,
    timeout: float = LINK_TIMEOUT_SECONDS,
    deadline_seconds: float | None = None,
    min_bytes_per_second: float | None = None,
    grace_seconds: float = 0.0,
    should_cancel: Callable[[], bool] | None = None,
) -> int:
    """Download one direct media URL to ``destination``; return its size.

    ``deadline_seconds`` bounds the whole transfer (connect, the TLS
    handshake, headers and body),
    and after ``grace_seconds`` an average below ``min_bytes_per_second`` aborts
    a slow-drip server instead of holding a worker thread forever.
    """

    deadline = (
        None if deadline_seconds is None else time.monotonic() + deadline_seconds
    )
    destination = Path(destination)
    try:
        return _fetch(
            url,
            destination,
            max_bytes,
            resolver,
            policy,
            timeout,
            deadline,
            min_bytes_per_second,
            grace_seconds,
            should_cancel,
        )
    except BaseException:
        try:
            destination.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _check_cancelled(should_cancel: Callable[[], bool] | None) -> None:
    if should_cancel is not None and should_cancel():
        raise LinkCancelled("the download was cancelled")


def _abort(sock_ref) -> None:
    """Wake a blocked read by breaking the connection, not just a timeout.

    ``sock_ref`` is a one-element list so the watchdog can shut down the TLS
    socket that is actually blocked: ``wrap_socket`` detaches the raw socket's
    descriptor, so aborting the original object would not wake the handshake.
    """

    try:
        sock_ref[0].shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


def _arm_watchdog(
    sock_ref, deadline: float | None, should_cancel
) -> tuple[threading.Timer | None, threading.Event | None]:
    """Break the connection at the deadline or as soon as it is cancelled.

    A deadline timer and a cancel watcher share the same ``shutdown``, so a
    fetch blocked in connect, the TLS handshake, headers or the body is always
    woken -- not merely left to a per-recv socket timeout.
    """

    deadline_timer = None
    if deadline is not None:
        deadline_timer = threading.Timer(
            max(0.0, deadline - time.monotonic()), _abort, (sock_ref,)
        )
        deadline_timer.daemon = True
        deadline_timer.start()

    cancel_stop = None
    if should_cancel is not None:
        cancel_stop = threading.Event()

        def run() -> None:
            while not cancel_stop.is_set():
                try:
                    cancelled = should_cancel()
                except Exception:
                    return
                if cancelled:
                    _abort(sock_ref)
                    return
                cancel_stop.wait(CANCEL_POLL_SECONDS)

        threading.Thread(
            target=run, name="myna-link-cancel", daemon=True
        ).start()

    return deadline_timer, cancel_stop


def _stop_watchdogs(
    deadline_timer: threading.Timer | None,
    cancel_stop: threading.Event | None,
) -> None:
    if deadline_timer is not None:
        deadline_timer.cancel()
    if cancel_stop is not None:
        cancel_stop.set()


def _resolve_with_deadline(
    host: str,
    port: int,
    resolver: Resolver,
    policy: Policy,
    deadline: float | None,
    should_cancel: Callable[[], bool] | None = None,
) -> list[tuple[int, tuple]]:
    """Resolve without letting a stalled lookup outlive the deadline or a cancel.

    ``getaddrinfo`` cannot be interrupted, so the lookup runs on a daemon
    thread that the caller waits on in short slices, checking the deadline and
    the cancel flag between them. A resolver that never returns therefore
    cannot hold the fetch, or delay a cancel, for as long as the OS resolver
    takes.
    """

    if deadline is None and should_cancel is None:
        return resolve_targets(host, port, resolver, policy)
    outcome: dict[str, object] = {}

    def work() -> None:
        try:
            outcome["targets"] = resolve_targets(host, port, resolver, policy)
        except BaseException as exc:
            outcome["error"] = exc

    thread = threading.Thread(target=work, name="myna-link-resolve", daemon=True)
    thread.start()
    while thread.is_alive():
        slice_seconds = CANCEL_POLL_SECONDS
        if deadline is not None:
            left = deadline - time.monotonic()
            if left <= 0:
                raise LinkRefused("the download took too long")
            slice_seconds = min(slice_seconds, left)
        thread.join(slice_seconds)
        if thread.is_alive():
            _check_cancelled(should_cancel)
    error = outcome.get("error")
    if isinstance(error, BaseException):
        raise error
    targets = outcome.get("targets")
    if not isinstance(targets, list):
        raise LinkRefused("the link's host did not resolve")
    return targets


def _fetch(
    url: str,
    destination: Path,
    max_bytes: int,
    resolver: Resolver,
    policy: Policy,
    timeout: float,
    deadline: float | None = None,
    min_bytes_per_second: float | None = None,
    grace_seconds: float = 0.0,
    should_cancel: Callable[[], bool] | None = None,
) -> int:
    current = url
    for hop in range(MAX_REDIRECTS + 1):
        _check_deadline(deadline)
        _check_cancelled(should_cancel)
        parts, host, port = _parse_url(current)
        targets = _resolve_with_deadline(
            host, port, resolver, policy, deadline, should_cancel
        )
        connection, deadline_timer, cancel_stop = _open_connection(
            targets, host, port, parts.scheme, timeout, deadline, should_cancel
        )
        sock = connection.sock
        try:
            target = parts.path or "/"
            if parts.query:
                target = f"{target}?{parts.query}"
            sock.settimeout(_remaining_timeout(timeout, deadline))
            connection.request(
                "GET",
                target,
                headers={
                    "User-Agent": "Myna/1.0",
                    "Accept": (
                        "audio/*,video/*,application/octet-stream,"
                        "application/ogg;q=0.9,*/*;q=0.1"
                    ),
                },
            )
            sock.settimeout(_remaining_timeout(timeout, deadline))
            response = connection.getresponse()
            _check_deadline(deadline)
            status = response.status
            if status in (301, 302, 303, 307, 308):
                location = response.getheader("Location")
                if not location:
                    raise LinkRefused("the link redirected without a location")
                if hop == MAX_REDIRECTS:
                    raise LinkRefused("the link redirected too many times")
                current = urljoin(current, location)
                continue
            if not 200 <= status < 300:
                raise LinkRefused(f"the link answered HTTP {status}")
            if not _allowed_content_type(response.getheader("Content-Type")):
                raise LinkRefused("the link does not point at audio or video")
            declared_length = _declared_content_length(
                response.getheader("Content-Length"), max_bytes
            )
            total = 0
            started = time.monotonic()
            with destination.open("wb") as output:
                while True:
                    _check_deadline(deadline)
                    _check_cancelled(should_cancel)
                    sock.settimeout(
                        _remaining_timeout(timeout, deadline)
                    )
                    block = response.read1(COPY_BLOCK_BYTES)
                    if not block:
                        break
                    total += len(block)
                    if total > max_bytes:
                        raise LinkRefused(
                            "the file is larger than this server accepts"
                        )
                    output.write(block)
                    if min_bytes_per_second is not None:
                        elapsed = time.monotonic() - started
                        if (
                            elapsed > 0
                            and elapsed >= grace_seconds
                            and total / elapsed < min_bytes_per_second
                        ):
                            raise LinkRefused("the download was too slow")
            _check_cancelled(should_cancel)
            if declared_length is not None and total != declared_length:
                raise LinkRefused("could not download the link")
        except LinkRefused:
            raise
        except (OSError, http.client.HTTPException) as exc:
            _check_cancelled(should_cancel)
            if deadline is not None and time.monotonic() >= deadline:
                raise LinkRefused("the download took too long") from exc
            raise LinkRefused("could not download the link") from exc
        finally:
            _stop_watchdogs(deadline_timer, cancel_stop)
            connection.close()
        _check_deadline(deadline)
        if total == 0:
            raise LinkRefused("the link returned an empty file")
        logger.info("fetched %s (%d bytes)", safe_url(current), total)
        return total
    raise LinkRefused("the link redirected too many times")
