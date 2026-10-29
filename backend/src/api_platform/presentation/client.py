"""The client address of a request, honouring only the configured trusted proxies."""

from starlette.requests import Request

from api_platform.domain.client_address import Network, client_address


def client_ip(request: Request, default: str = "") -> str:
    networks: tuple[Network, ...] = getattr(request.app.state, "trusted_proxies", ())
    peer = request.client.host if request.client else None
    return client_address(peer, request.headers.getlist("x-forwarded-for"), networks, default)
