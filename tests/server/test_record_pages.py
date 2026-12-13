from __future__ import annotations

from conftest import PASSWORD
from server import certs

CSP = (
    "default-src 'self'; frame-ancestors 'none'; base-uri 'none';"
    " form-action 'self'"
)
CA_MEDIA_TYPE = "application/x-x509-ca-cert"


def _login(client):
    response = client.post(
        "/api/login", json={"username": "student", "password": PASSWORD}
    )
    assert response.status_code == 200, response.text


def test_the_record_page_is_signed_in_only(client):
    signed_out = client.get("/record", follow_redirects=False)
    assert signed_out.status_code == 302
    assert signed_out.headers["location"] == "/login"


def test_a_signed_in_student_gets_the_record_page(client, add_user):
    add_user("student")
    _login(client)
    response = client.get("/record")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-security-policy"] == CSP
    body = response.text
    assert "Start recording" in body
    assert "Save a copy on this device" in body
    assert "recording policy" in body.lower()
    assert "Expected speakers" in body

def test_setup_phone_is_public_and_covers_both_platforms(client):
    response = client.get("/setup-phone")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-security-policy"] == CSP
    body = response.text
    assert "Android" in body
    assert "iPhone" in body
    assert "Certificate Trust Settings" in body
    assert "/ca.crt" in body
    assert "firewall" in body.lower()


def test_the_ca_certificate_is_public_and_only_the_public_part(client, config):
    assert client.get("/ca.crt").status_code == 404
    paths = certs.init(config.certs_dir)
    response = client.get("/ca.crt")
    assert response.status_code == 200
    assert response.headers["content-type"] == CA_MEDIA_TYPE
    assert response.headers["cache-control"] == "no-cache"
    assert (
        response.headers["content-disposition"]
        == 'attachment; filename="myna-ca.crt"'
    )
    body = response.content
    assert body == paths.ca_cert.read_bytes()
    assert b"BEGIN CERTIFICATE" in body
    assert b"PRIVATE KEY" not in body


def test_no_route_serves_a_private_key(client, config):
    paths = certs.init(config.certs_dir)
    assert paths.ca_key.is_file()
    assert paths.server_key.is_file()
    for route in (
        "/ca.key",
        "/server.key",
        "/certs/ca.key",
        "/certs/server.key",
        "/static/ca.key",
        "/static/server.key",
        "/static/%2e%2e/certs/ca.key",
        "/static/..%2fcerts%2fserver.key",
        "/static/C%3A%5CWindows%5Cwin.ini",
        "/data/hosted/certs/ca.key",
    ):
        response = client.get(route)
        assert response.status_code in (404, 405), (route, response.status_code)
        assert b"PRIVATE KEY" not in response.content, route