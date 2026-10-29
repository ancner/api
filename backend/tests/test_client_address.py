"""The real client address behind trusted reverse proxies (ADR-049)."""

import pytest
from starlette.applications import Starlette
from starlette.requests import Request

from api_platform.bootstrap.settings import Settings
from api_platform.domain.client_address import client_address, parse_trusted_proxies
from api_platform.presentation.client import client_ip

PROXIES = parse_trusted_proxies("172.18.0.0/16, 10.0.0.5")


@pytest.mark.parametrize(
    "bad", ["0.0.0.0/0", "::/0", "not-an-address", "10.0.0.1/99", "172.18.0.0/16,*"]
)
def test_unsafe_or_malformed_lists_are_refused(bad: str) -> None:
    with pytest.raises(ValueError):
        parse_trusted_proxies(bad)
    with pytest.raises(ValueError):
        parse_trusted_proxies(",".join(["10.0.0.1"] * 33))


def test_empty_and_valid_lists() -> None:
    assert parse_trusted_proxies("") == () and parse_trusted_proxies(" , ") == ()
    assert len(PROXIES) == 2


@pytest.mark.parametrize(
    ("peer", "forwarded", "expected"),
    [
        # A client that is not a proxy cannot forge the header.
        ("203.0.113.9", ["8.8.8.8"], "203.0.113.9"),
        # A trusted proxy vouches for the address it saw.
        ("172.18.0.2", ["198.51.100.7"], "198.51.100.7"),
        # A forged left-most value is ignored: the chain is read from the right.
        ("172.18.0.2", ["1.2.3.4, 198.51.100.7"], "198.51.100.7"),
        ("172.18.0.2", ["1.2.3.4", "198.51.100.7"], "198.51.100.7"),
        # Several trusted hops are skipped.
        ("172.18.0.2", ["198.51.100.7, 10.0.0.5, 172.18.0.3"], "198.51.100.7"),
        # Everything in the chain is a proxy, no header, or a malformed one: use the peer.
        ("172.18.0.2", ["10.0.0.5"], "172.18.0.2"),
        ("172.18.0.2", [], "172.18.0.2"),
        ("172.18.0.2", ["garbage"], "172.18.0.2"),
        ("172.18.0.2", ["198.51.100.7, garbage"], "172.18.0.2"),
        # IPv6 and IPv4-mapped forms are normalised.
        ("172.18.0.2", ["2001:DB8::1"], "2001:db8::1"),
        ("::ffff:172.18.0.2", ["198.51.100.7"], "198.51.100.7"),
    ],
)
def test_client_address(peer: str, forwarded: list[str], expected: str) -> None:
    assert client_address(peer, forwarded, PROXIES, "unknown") == expected


def test_without_configured_proxies_the_header_is_never_read() -> None:
    assert client_address("172.18.0.2", ["8.8.8.8"], (), "unknown") == "172.18.0.2"


def test_missing_peer_uses_the_default() -> None:
    assert client_address(None, ["1.2.3.4"], PROXIES, "unknown") == "unknown"
    assert client_address("", [], (), "") == ""


def request(peer: str | None, headers: list[tuple[bytes, bytes]], networks=()) -> Request:
    app = Starlette()
    app.state.trusted_proxies = networks
    return Request(
        {
            "type": "http",
            "app": app,
            "headers": headers,
            "client": (peer, 1234) if peer else None,
            "method": "POST",
            "path": "/",
        }
    )


def test_request_helper_reads_every_forwarded_header() -> None:
    headers = [(b"x-forwarded-for", b"1.2.3.4"), (b"x-forwarded-for", b"198.51.100.7")]
    assert client_ip(request("172.18.0.2", headers, PROXIES), "unknown") == "198.51.100.7"
    assert client_ip(request("172.18.0.2", headers), "unknown") == "172.18.0.2"
    assert client_ip(request(None, headers, PROXIES), "unknown") == "unknown"


def test_settings_reject_a_catch_all_proxy_list(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("API_DATABASE_URL", "postgresql+asyncpg://u:p@h/d")
    monkeypatch.setenv("API_REDIS_URL", "redis://h:6379/0")
    monkeypatch.setenv("API_TRUSTED_PROXIES", "0.0.0.0/0")
    with pytest.raises(ValueError) as caught:
        Settings()
    assert "0.0.0.0" not in str(caught.value)
    monkeypatch.setenv("API_TRUSTED_PROXIES", "172.18.0.0/16")
    assert Settings().trusted_proxies == "172.18.0.0/16"
