from __future__ import annotations

import ipaddress
import socket
from datetime import timedelta

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from server import certs


def _cert(path):
    return x509.load_pem_x509_certificate(path.read_bytes())


def test_init_creates_a_ca_and_a_phone_usable_server_certificate(config):
    paths = certs.init(config.certs_dir)
    assert paths.ca_key.is_file()
    assert paths.ca_cert.is_file()
    assert paths.server_key.is_file()
    assert paths.server_cert.is_file()
    assert paths.cert_dir == config.data_dir / "certs"

    ca = _cert(paths.ca_cert)
    constraints = ca.extensions.get_extension_for_class(x509.BasicConstraints)
    assert constraints.value.ca is True
    assert constraints.value.path_length == 0
    usage = ca.extensions.get_extension_for_class(x509.KeyUsage).value
    assert usage.key_cert_sign is True
    assert usage.crl_sign is True
    assert usage.digital_signature is False

    # No NameConstraints: renew re-issues the server certificate from this CA
    # after an address change, so pinning the CA to today's addresses would
    # make the renewed certificate fail chain validation.
    with pytest.raises(x509.ExtensionNotFound):
        ca.extensions.get_extension_for_class(x509.NameConstraints)
    server = _cert(paths.server_cert)
    assert server.issuer == ca.subject
    assert server.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
    assert server.not_valid_before_utc < server.not_valid_after_utc
    assert (
        server.not_valid_after_utc - server.not_valid_before_utc
        <= timedelta(days=397)
    )

    eku = server.extensions.get_extension_for_class(
        x509.ExtendedKeyUsage
    ).value
    assert list(eku) == [ExtendedKeyUsageOID.SERVER_AUTH]

    san = server.extensions.get_extension_for_class(
        x509.SubjectAlternativeName
    ).value
    dns_names = set(san.get_values_for_type(x509.DNSName))
    addresses = {
        str(address) for address in san.get_values_for_type(x509.IPAddress)
    }
    assert "localhost" in dns_names
    assert socket.gethostname().strip().lower() in dns_names
    assert "127.0.0.1" in addresses
    for address in certs.lan_ipv4_addresses():
        assert str(ipaddress.ip_address(address)) in addresses


def test_init_keeps_the_ca_and_renew_reissues_the_server_certificate(config):
    first = certs.init(config.certs_dir)
    ca = first.ca_cert.read_bytes()
    old_server = _cert(first.server_cert)

    second = certs.init(config.certs_dir)
    assert second.ca_cert.read_bytes() == ca
    middle = _cert(second.server_cert)

    third = certs.renew(config.certs_dir)
    assert third.ca_cert.read_bytes() == ca
    renewed = _cert(third.server_cert)
    assert middle.serial_number != renewed.serial_number
    assert old_server.serial_number != renewed.serial_number


def test_renew_without_a_ca_is_refused(tmp_path):
    with pytest.raises(certs.CertsError):
        certs.renew(tmp_path / "certs")
    assert not (tmp_path / "certs" / "server.crt").exists()


def test_phone_urls_use_https_on_the_lan_port(monkeypatch):
    monkeypatch.setattr(certs, "lan_ipv4_addresses", lambda: ["192.168.1.50"])
    monkeypatch.setattr(certs.socket, "gethostname", lambda: "study-pc")
    urls = certs.phone_urls(8443)
    assert "https://192.168.1.50:8443" in urls
    assert "https://study-pc:8443" in urls
    assert all(
        url.startswith("https://") and url.endswith(":8443") for url in urls
    )


def test_init_rebuilds_a_missing_ca_certificate_from_the_key(config):
    first = certs.init(config.certs_dir)
    key_bytes = first.ca_key.read_bytes()
    first.ca_cert.unlink()
    second = certs.init(config.certs_dir)
    assert second.ca_key.read_bytes() == key_bytes
    ca = _cert(second.ca_cert)
    constraints = ca.extensions.get_extension_for_class(x509.BasicConstraints)
    assert constraints.value.ca is True
    assert _cert(second.server_cert).issuer == ca.subject


def test_init_refuses_a_ca_certificate_without_its_key(config):
    first = certs.init(config.certs_dir)
    first.ca_key.unlink()
    with pytest.raises(certs.CertsError):
        certs.init(config.certs_dir)


def test_server_configured_refuses_a_mismatched_key_and_certificate(config):
    first = certs.init(config.certs_dir)
    assert certs.server_configured(config.certs_dir) is True
    stale_key = first.server_key.read_bytes()

    certs.renew(config.certs_dir)
    # A crash between the two writes leaves the renewed certificate beside the
    # previous key: both files exist, but uvicorn would refuse to use them.
    first.server_key.write_bytes(stale_key)
    assert certs.server_configured(config.certs_dir) is False

    certs.init(config.certs_dir)
    assert certs.server_configured(config.certs_dir) is True
    paths = certs.certificate_paths(config.certs_dir)
    certificate = x509.load_pem_x509_certificate(paths.server_cert.read_bytes())
    key = serialization.load_pem_private_key(
        paths.server_key.read_bytes(), password=None
    )
    assert key.public_key().public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ) == certificate.public_key().public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
