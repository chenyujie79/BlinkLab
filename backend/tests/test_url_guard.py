import socket

import pytest

from blinklab.security.url_guard import UnsafeURLError, validate_base_url


def _fake_getaddrinfo(ip: str):
    def _inner(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]

    return _inner


def test_empty_url_allowed():
    assert validate_base_url("") == ""


def test_public_https_allowed(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo("93.184.216.34"))
    assert validate_base_url("https://example.com/v1", resolve=True) == "https://example.com/v1"


def test_http_blocked_in_production():
    with pytest.raises(UnsafeURLError):
        validate_base_url("http://example.com/v1", resolve=False)


def test_literal_private_ip_blocked():
    with pytest.raises(UnsafeURLError):
        validate_base_url("https://127.0.0.1:11434/v1", resolve=False)


def test_private_dns_blocked(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo("10.0.0.5"))
    with pytest.raises(UnsafeURLError):
        validate_base_url("https://internal.example.com/v1", resolve=True)


def test_dev_mode_allows_local():
    assert (
        validate_base_url(
            "http://127.0.0.1:11434/v1",
            allow_private=True,
            resolve=False,
        )
        == "http://127.0.0.1:11434/v1"
    )


def test_credentials_blocked():
    with pytest.raises(UnsafeURLError):
        validate_base_url("https://user:pass@example.com/v1", resolve=False)


def test_unsupported_scheme_blocked():
    with pytest.raises(UnsafeURLError):
        validate_base_url("ftp://example.com/v1", resolve=False)
