"""HTTP client for the address of an OpenAI-compatible key (specs/019). An admin or a
teacher writes that address, so a deployed server calls only public ones over https;
development may use a local server."""

import ipaddress
import socket
from typing import Any

import httpx

from app.core.config import Settings

_GLOBAL_IPV6 = ipaddress.IPv6Network("2000::/3")


class AddressNotAllowed(httpx.ConnectError):
    pass


def _is_public(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped:
            return _is_public(ip.ipv4_mapped)
        # 6to4 addresses carry an IPv4 one, which may be private.
        return ip in _GLOBAL_IPV6 and ip.is_global and ip.sixtofour is None
    return ip.is_global and not ip.is_multicast


def public_address(url: httpx.URL) -> str:
    """The IP address to call. Raises AddressNotAllowed unless the URL is https and
    every address of its host is public, and ConnectError if it does not resolve."""
    if url.scheme != "https":
        raise AddressNotAllowed("The address must use https.")
    try:
        found = socket.getaddrinfo(url.host, url.port or 443, type=socket.SOCK_STREAM)
        addresses = [ipaddress.ip_address(info[4][0]) for info in found]
    except (OSError, ValueError) as exc:
        raise httpx.ConnectError("The address does not resolve.") from exc
    if not addresses or not all(_is_public(ip) for ip in addresses):
        raise AddressNotAllowed("The address is not public.")
    # IPv4 first: a container may have no IPv6 route.
    return str(min(addresses, key=lambda ip: ip.version))


class _PublicTransport(httpx.HTTPTransport):
    """Checks each request and connects to the address it checked: resolving the name
    again could give another one."""

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        address = public_address(request.url)
        return super().handle_request(
            httpx.Request(
                request.method,
                request.url.copy_with(host=address),
                headers=request.headers,
                stream=request.stream,
                # The certificate is still checked against the name.
                extensions={**request.extensions, "sni_hostname": request.url.host},
            )
        )


def http_client(settings: Settings) -> Any:
    """For the OpenAI SDK, which also takes an httpx client but declares only its own
    fork's type: hence Any."""
    # A redirect would leave the address that was accepted.
    if settings.environment == "development":
        return httpx.Client(follow_redirects=False)
    # trust_env: a proxy from the environment would replace the transport.
    return httpx.Client(
        follow_redirects=False, trust_env=False, transport=_PublicTransport()
    )
