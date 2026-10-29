"""The real client address behind trusted reverse proxies (ADR-049); pure rules.

Only the address is derived, never the scheme, host or origin. A forwarded chain is trusted
only when the direct peer is one of the configured proxies, and it is read from the right:
the last address that is not itself a proxy is the client. Anything unexpected falls back to
the direct peer, which is never more permissive than not using the header at all.
"""

import ipaddress
from collections.abc import Iterable

Network = ipaddress.IPv4Network | ipaddress.IPv6Network
MAX_TRUSTED = 32


def parse_trusted_proxies(text: str) -> tuple[Network, ...]:
    """The configured proxy addresses/networks; raises ValueError for anything unsafe."""
    items = [item.strip() for item in text.split(",") if item.strip()]
    if len(items) > MAX_TRUSTED:
        raise ValueError("Too many trusted proxies")
    networks: list[Network] = []
    for item in items:
        try:
            network = ipaddress.ip_network(item, strict=False)
        except ValueError:
            raise ValueError("Invalid trusted proxy entry") from None
        if network.prefixlen == 0:  # 0.0.0.0/0 or ::/0 would let anybody forge an address
            raise ValueError("A trusted proxy network must not cover every address")
        networks.append(network)
    return tuple(networks)


def _address(text: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    value = ipaddress.ip_address(text.strip())
    if isinstance(value, ipaddress.IPv6Address) and value.ipv4_mapped is not None:
        return value.ipv4_mapped
    return value


def _trusted(
    value: ipaddress.IPv4Address | ipaddress.IPv6Address, networks: Iterable[Network]
) -> bool:
    return any(value.version == network.version and value in network for network in networks)


def client_address(
    peer: str | None, forwarded: Iterable[str], networks: tuple[Network, ...], default: str
) -> str:
    """The address to count requests against; ``default`` when there is no peer at all."""
    if not peer:
        return default
    try:
        direct = _address(peer)
    except ValueError:
        return peer
    if not networks or not _trusted(direct, networks):
        return str(direct)
    hops = [part for header in forwarded for part in header.split(",")]
    try:
        for part in reversed(hops):
            hop = _address(part)
            if not _trusted(hop, networks):
                return str(hop)
    except ValueError:
        return str(direct)  # a malformed chain is not believed
    return str(direct)
