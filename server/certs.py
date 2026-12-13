"""Local certificate authority and server certificate for LAN HTTPS.

Phones only allow microphone access on secure origins, so the server can serve
HTTPS on the local network with a certificate the owner installs once. The CA
and server private keys live only under ``data\\hosted\\certs``; only the CA's
public certificate is ever served (``GET /ca.crt``).

The CA deliberately carries no NameConstraints extension: ``renew`` re-issues
the server certificate from the same CA when the PC's address changes, so
pinning the CA to the addresses it was created for would make the renewed
certificate fail chain validation. BasicConstraints (CA:TRUE, pathlen:0), a
critical KeyUsage and a short-lived server certificate keep the CA narrow
enough for its one purpose.

Private keys are written with an owner-only mode where the filesystem honours
POSIX modes. On Windows ``os.chmod`` only toggles the read-only bit, so that
mode does not stop other local accounts from reading the keys; the keys rely on
the access control of the user's data folder, and no route serves them.

Usage::

    python -m server.certs init     # create the CA, then a server certificate
    python -m server.certs renew    # re-issue the server certificate (new IP)
"""

from __future__ import annotations

import argparse
import ipaddress
import os
import secrets
import socket
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from .config import Config, load_config

CA_KEY_NAME = "ca.key"
CA_CERT_NAME = "ca.crt"
SERVER_KEY_NAME = "server.key"
SERVER_CERT_NAME = "server.crt"

CA_MEDIA_TYPE = "application/x-x509-ca-cert"
CA_COMMON_NAME = "Myna local certificate authority"
SERVER_COMMON_NAME = "Myna local server"

CA_VALID_DAYS = 3650
SERVER_VALID_DAYS = 397
KEY_BITS = 2048


class CertsError(RuntimeError):
    """A certificate could not be created or loaded."""


@dataclass(frozen=True)
class CertificatePaths:
    cert_dir: Path

    @property
    def ca_key(self) -> Path:
        return self.cert_dir / CA_KEY_NAME

    @property
    def ca_cert(self) -> Path:
        return self.cert_dir / CA_CERT_NAME

    @property
    def server_key(self) -> Path:
        return self.cert_dir / SERVER_KEY_NAME

    @property
    def server_cert(self) -> Path:
        return self.cert_dir / SERVER_CERT_NAME


def certificate_paths(cert_dir: Path | str) -> CertificatePaths:
    return CertificatePaths(Path(cert_dir))


def lan_ipv4_addresses() -> list[str]:
    """Current private LAN IPv4 addresses, excluding loopback and link-local."""

    found: set[str] = set()
    for host in (socket.gethostname(), socket.getfqdn()):
        if not host:
            continue
        try:
            infos = socket.getaddrinfo(host, None, socket.AF_INET)
        except OSError:
            continue
        for info in infos:
            try:
                address = ipaddress.ip_address(str(info[4][0]).split("%")[0])
            except ValueError:
                continue
            if (
                isinstance(address, ipaddress.IPv4Address)
                and address.is_private
                and not address.is_loopback
                and not address.is_link_local
            ):
                found.add(str(address))

    # A connected UDP socket reports the address of the default route.
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("192.0.2.1", 9))
            address = ipaddress.ip_address(probe.getsockname()[0])
            if (
                isinstance(address, ipaddress.IPv4Address)
                and address.is_private
                and not address.is_loopback
                and not address.is_link_local
            ):
                found.add(str(address))
    except (OSError, ValueError):
        pass

    return sorted(found, key=ipaddress.ip_address)


def certificate_names() -> tuple[list[str], list[str]]:
    """The DNS names and IPv4 addresses this server certificate covers."""

    names: list[str] = []
    for name in ("localhost", socket.gethostname(), socket.getfqdn()):
        clean = name.strip().rstrip(".").lower()
        if clean and clean not in names and len(clean) <= 253:
            names.append(clean)
    addresses = ["127.0.0.1", *lan_ipv4_addresses()]
    return names, addresses


def _private_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=KEY_BITS)


def _write_bytes(path: Path, data: bytes, mode: int) -> None:
    with path.open("wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def _temporary_name(path: Path) -> Path:
    return path.with_name(f"{path.name}.tmp-{secrets.token_hex(8)}")


def _write_atomic(path: Path, data: bytes, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = _temporary_name(path)
    try:
        _write_bytes(temporary, data, mode)
        os.replace(temporary, path)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def _write_pair(
    key_path: Path, key_bytes: bytes, cert_path: Path, cert_bytes: bytes
) -> None:
    """Stage both files before renaming either into place.

    The key is renamed first: a crash after that leaves the certificate
    missing, and ``init`` rebuilds it from the key. Renaming the certificate
    first would leave a CA whose key is gone and cannot be recovered.
    """

    key_path.parent.mkdir(parents=True, exist_ok=True)
    key_temp = _temporary_name(key_path)
    cert_temp = _temporary_name(cert_path)
    try:
        _write_bytes(key_temp, key_bytes, 0o600)
        _write_bytes(cert_temp, cert_bytes, 0o644)
        os.replace(key_temp, key_path)
        os.replace(cert_temp, cert_path)
    finally:
        for temporary in (key_temp, cert_temp):
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass


def _write_private(path: Path, data: bytes) -> None:
    # On Windows os.chmod cannot restrict other local accounts; see the module
    # docstring. The mode still protects the key on POSIX filesystems.
    _write_atomic(path, data, 0o600)


def _write_public(path: Path, data: bytes) -> None:
    _write_atomic(path, data, 0o644)


def _key_bytes(key: rsa.RSAPrivateKey) -> bytes:
    return key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )


def _ca_certificate(key: rsa.RSAPrivateKey) -> x509.Certificate:
    now = datetime.now(timezone.utc)
    subject = issuer = x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Myna"),
            x509.NameAttribute(NameOID.COMMON_NAME, CA_COMMON_NAME),
        ]
    )
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(hours=1))
        .not_valid_after(now + timedelta(days=CA_VALID_DAYS))
        .add_extension(
            x509.BasicConstraints(ca=True, path_length=0), critical=True
        )
        .add_extension(
            x509.KeyUsage(
                digital_signature=False,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(key.public_key()),
            critical=False,
        )
    )
    return builder.sign(key, hashes.SHA256())


def _create_ca(cert_dir: Path) -> CertificatePaths:
    paths = certificate_paths(cert_dir)
    key = _private_key()
    certificate = _ca_certificate(key)
    _write_pair(
        paths.ca_key,
        _key_bytes(key),
        paths.ca_cert,
        certificate.public_bytes(serialization.Encoding.PEM),
    )
    return paths


def _rebuild_ca_cert(paths: CertificatePaths) -> None:
    """Recreate a missing CA certificate from its key after a crash."""

    key = _load_ca_key(paths)
    certificate = _ca_certificate(key)
    _write_public(
        paths.ca_cert,
        certificate.public_bytes(serialization.Encoding.PEM),
    )


def _load_ca_key(paths: CertificatePaths) -> rsa.RSAPrivateKey:
    try:
        key = serialization.load_pem_private_key(
            paths.ca_key.read_bytes(), password=None
        )
    except (OSError, ValueError) as exc:
        raise CertsError("the certificate authority key could not be read") from exc
    if not isinstance(key, rsa.RSAPrivateKey):
        raise CertsError("the certificate authority key is not an RSA key")
    return key


def _load_ca(paths: CertificatePaths) -> tuple[x509.Certificate, rsa.RSAPrivateKey]:
    if not paths.ca_key.is_file() or not paths.ca_cert.is_file():
        raise CertsError(
            "no certificate authority found; run: python -m server.certs init"
        )
    key = _load_ca_key(paths)
    try:
        certificate = x509.load_pem_x509_certificate(paths.ca_cert.read_bytes())
    except (OSError, ValueError) as exc:
        raise CertsError("the certificate authority could not be read") from exc
    return certificate, key


def _create_server_certificate(
    paths: CertificatePaths, ca_cert: x509.Certificate, ca_key: rsa.RSAPrivateKey
) -> None:
    key = _private_key()
    names, addresses = certificate_names()
    now = datetime.now(timezone.utc)
    not_before = now - timedelta(hours=1)
    subject = x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Myna"),
            x509.NameAttribute(NameOID.COMMON_NAME, SERVER_COMMON_NAME),
        ]
    )
    general_names: list[x509.GeneralName] = [
        x509.DNSName(name) for name in names
    ] + [x509.IPAddress(ipaddress.ip_address(address)) for address in addresses]
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(ca_cert.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(not_before)
        .not_valid_after(not_before + timedelta(days=SERVER_VALID_DAYS))
        .add_extension(
            x509.BasicConstraints(ca=False, path_length=None), critical=True
        )
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=True,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),
            critical=False,
        )
        .add_extension(
            x509.SubjectAlternativeName(general_names), critical=False
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(key.public_key()),
            critical=False,
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(
                ca_key.public_key()
            ),
            critical=False,
        )
    )
    certificate = builder.sign(ca_key, hashes.SHA256())

    _write_private(paths.server_key, _key_bytes(key))
    _write_public(
        paths.server_cert,
        certificate.public_bytes(serialization.Encoding.PEM),
    )


def init(cert_dir: Path | str) -> CertificatePaths:
    """Create the CA if needed and issue a fresh server certificate."""

    paths = certificate_paths(cert_dir)
    paths.cert_dir.mkdir(parents=True, exist_ok=True)
    have_key = paths.ca_key.is_file()
    have_cert = paths.ca_cert.is_file()
    if not have_key and not have_cert:
        _create_ca(paths.cert_dir)
    elif have_key and not have_cert:
        # A crash between the two renames can leave only the key; the
        # certificate is self-signed, so it can be rebuilt from that key.
        _rebuild_ca_cert(paths)
    elif have_cert and not have_key:
        raise CertsError(
            "the certificate authority key is missing; move"
            f" {paths.cert_dir} aside and run init again"
        )
    ca_cert, ca_key = _load_ca(paths)
    _create_server_certificate(paths, ca_cert, ca_key)
    return paths


def renew(cert_dir: Path | str) -> CertificatePaths:
    """Re-issue the server certificate from the existing CA."""

    paths = certificate_paths(cert_dir)
    ca_cert, ca_key = _load_ca(paths)
    _create_server_certificate(paths, ca_cert, ca_key)
    return paths


def _server_pair_matches(paths: CertificatePaths) -> bool:
    try:
        key = serialization.load_pem_private_key(
            paths.server_key.read_bytes(), password=None
        )
        certificate = x509.load_pem_x509_certificate(
            paths.server_cert.read_bytes()
        )
    except (OSError, ValueError, TypeError):
        return False
    public = key.public_key().public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    certified = certificate.public_key().public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return public == certified


def server_configured(cert_dir: Path | str) -> bool:
    """Both server files exist and the certificate matches the private key.

    A crash between the two writes can leave a new key beside an old
    certificate; uvicorn would reject that pair at startup, so treat it the
    same as a missing certificate (``init`` re-issues it from the CA).
    """

    paths = certificate_paths(cert_dir)
    if not (paths.server_key.is_file() and paths.server_cert.is_file()):
        return False
    return _server_pair_matches(paths)


def phone_urls(port: int) -> list[str]:
    """The HTTPS URLs a phone on the same network can open."""

    urls = [f"https://{address}:{port}" for address in lan_ipv4_addresses()]
    hostname = socket.gethostname().strip()
    if hostname:
        urls.append(f"https://{hostname}:{port}")
    return urls


def _summary(paths: CertificatePaths) -> str:
    names, addresses = certificate_names()
    lines = [
        f"CA certificate: {paths.ca_cert}",
        f"Server certificate: {paths.server_cert}",
        "Names: " + ", ".join(names),
        "Addresses: " + ", ".join(addresses),
        "Next: python -m server --lan",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    config = load_config()
    parser = argparse.ArgumentParser(
        prog="python -m server.certs",
        description="Create or renew the local HTTPS certificates for Myna.",
    )
    parser.add_argument(
        "command",
        choices=("init", "renew"),
        help="init creates the CA (once) and a server certificate;"
        " renew only re-issues the server certificate",
    )
    args = parser.parse_args(argv)
    cert_dir = config.certs_dir
    try:
        if args.command == "init":
            paths = init(cert_dir)
        else:
            paths = renew(cert_dir)
    except CertsError as exc:
        print(f"server.certs: {exc}", file=sys.stderr)
        return 2
    print(_summary(paths))
    return 0


if __name__ == "__main__":
    sys.exit(main())