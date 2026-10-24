"""Strict request authority parsing for the port-only deployment boundary."""

import ipaddress
import re
from urllib.parse import urlsplit


def authority(value: str, scheme: str) -> tuple[str, int]:
    if not value or not value.isascii() or any(c in value for c in "/?#@,\\"):
        raise ValueError("Invalid authority")
    if any(ord(c) <= 32 or ord(c) == 127 for c in value):
        raise ValueError("Invalid authority")
    parsed = urlsplit(scheme + "://" + value)
    host, port = parsed.hostname, parsed.port
    if not host or (port is not None and not 1 <= port <= 65535) or value.endswith(":"):
        raise ValueError("Invalid authority")
    if ":" in host:
        if not value.startswith("[") or "%" in host:
            raise ValueError("Invalid authority")
        host = str(ipaddress.IPv6Address(host))
    else:
        if not re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9.-]{0,251}[a-zA-Z0-9])?", host):
            raise ValueError("Invalid authority")
        if any(
            not label or len(label) > 63 or label.startswith("-") or label.endswith("-")
            for label in host.split(".")
        ):
            raise ValueError("Invalid authority")
    return host.lower(), port or (443 if scheme == "https" else 80)


def verified_origin(headers: list[tuple[bytes, bytes]]) -> str | None:
    hosts = [v.decode("latin1") for k, v in headers if k.lower() == b"host"]
    origins = [v.decode("latin1") for k, v in headers if k.lower() == b"origin"]
    if len(hosts) != 1 or len(origins) > 1:
        raise ValueError("Ambiguous source")
    authority(hosts[0], "http")
    if not origins:
        return None
    raw = origins[0]
    parsed = urlsplit(raw)
    if (
        parsed.scheme not in {"http", "https"}
        or raw != parsed.scheme + "://" + parsed.netloc
        or authority(parsed.netloc, parsed.scheme) != authority(hosts[0], parsed.scheme)
    ):
        raise ValueError("Cross origin")
    return raw
