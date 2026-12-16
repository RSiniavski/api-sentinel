"""DNS pinning for the synchronous executor: one resolution per connection, used for the connect.

By default httpcore connects with `socket.create_connection((host, port))`, which resolves the
hostname at that moment. A check made earlier with a separate lookup can therefore be undone by
DNS rebinding: the connection may go to another address than the one that was looked at. This
module closes that gap for the executor's own connections:

* `PinnedNetworkBackend.connect_tcp` resolves the hostname exactly once per new connection, with
  the same call `socket.create_connection` makes (`getaddrinfo(host, port, 0, SOCK_STREAM)`), and
  then connects to the returned socket addresses in the order the resolver gave them, falling
  back to the next one when a connect fails. The hostname is never resolved a second time.
  A socket address is used as returned, so an IPv6 scope id is kept.
* The URL is not changed. The hostname stays in the request, so the HTTP `Host` header, the TLS
  SNI and the certificate hostname verification all use the original name; httpcore does that
  itself after the TCP connect.

This is a connection-consistency mechanism only. It does NOT decide whether an address may be
used: loopback, private, link-local, VPN-like and public addresses are all connected to. Whether a
destination is allowed is a separate concern that is not implemented here.

Not pinned: a request that goes through a proxy (`ExecutionConfig.proxy_url`). The proxy
resolves the target host itself, and the connection to the proxy is made by httpx's own proxy
transport; the executor does not use this module for such a request (see `executor._build_client`).

Integration points that depend on httpx/httpcore internals (all of them are in this module):

1. `httpx.HTTPTransport._pool`: httpx gives no way to pass a network backend to its transport, so
   `PinnedTransport` replaces the `_pool` attribute that `HTTPTransport.__init__` creates with an
   `httpcore.ConnectionPool(network_backend=...)`. `handle_request` and `close` of the base
   class use `_pool`. (`ConnectionPool` and its `network_backend` argument are public httpcore API.)
2. `httpcore._backends.sync.SyncStream`: the public `NetworkStream` implementation that wraps a
   connected socket and provides TLS (`start_tls`). httpcore has no public way to build one from a
   socket, and writing another would mean re-implementing TLS handling.

Both were checked against httpx 0.28.1 with httpcore 1.0.9. `tests/test_http_execution_pinning.py`
has contract tests that fail if either point changes.
"""

from __future__ import annotations

import socket
import ssl
from collections.abc import Callable, Iterable
from typing import Any

import httpcore
import httpx
from httpcore._backends.sync import SyncStream  # private: see the module docstring

_SocketAddress = tuple[Any, ...]
_AddressInfo = tuple[int, int, int, str, _SocketAddress]
_Resolver = Callable[[str, int, int, int], Iterable[_AddressInfo]]


def _system_resolver(host: str, port: int, family: int, type_: int) -> Iterable[_AddressInfo]:
    # Looked up on every call, so the system resolver is the one used unless a test replaces it.
    return socket.getaddrinfo(host, port, family, type_)


class PinnedNetworkBackend(httpcore.NetworkBackend):
    """A synchronous network backend that resolves once per connection and connects by address."""

    def __init__(self, resolver: _Resolver | None = None) -> None:
        self._resolve = resolver if resolver is not None else _system_resolver

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[tuple[Any, ...]] | None = None,
    ) -> httpcore.NetworkStream:
        try:
            sock = self._connect(host, port, timeout, local_address, socket_options)
        except TimeoutError as error:
            raise httpcore.ConnectTimeout() from error
        except OSError as error:
            raise httpcore.ConnectError() from error
        return SyncStream(sock)

    def _connect(
        self,
        host: str,
        port: int,
        timeout: float | None,
        local_address: str | None,
        socket_options: Iterable[tuple[Any, ...]] | None,
    ) -> socket.socket:
        # The same call, and the same address order, as socket.create_connection.
        addresses = list(self._resolve(host, port, 0, socket.SOCK_STREAM))
        if not addresses:
            raise OSError("the resolver returned no address")
        errors: list[OSError] = []
        for family, type_, proto, _name, address in addresses:
            sock: socket.socket | None = None
            try:
                sock = socket.socket(family, type_, proto)
                sock.settimeout(timeout)
                if local_address is not None:
                    sock.bind((local_address, 0))
                sock.connect(address)  # the full address, so an IPv6 scope id is kept
                for option in socket_options or ():
                    sock.setsockopt(*option)
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                return sock
            except OSError as error:
                errors.append(error)
                if sock is not None:
                    sock.close()
        # Like socket.create_connection (Python 3.11 and later): the first error is reported.
        raise errors[0]


class PinnedTransport(httpx.HTTPTransport):
    """`httpx.HTTPTransport` whose connections are made by a `PinnedNetworkBackend`."""

    def __init__(
        self,
        verify: ssl.SSLContext | bool = True,
        limits: httpx.Limits | None = None,
        resolver: _Resolver | None = None,
    ) -> None:
        limits = limits if limits is not None else httpx.Limits()
        # One context is built (as HTTPTransport would build it) and shared with the new pool.
        context = httpx.create_ssl_context(verify=verify, trust_env=False)
        super().__init__(verify=context, trust_env=False, limits=limits)
        self._pool.close()
        # Private httpx attribute (see the module docstring, point 1).
        self._pool = httpcore.ConnectionPool(
            ssl_context=context,
            max_connections=limits.max_connections,
            max_keepalive_connections=limits.max_keepalive_connections,
            keepalive_expiry=limits.keepalive_expiry,
            network_backend=PinnedNetworkBackend(resolver),
        )
