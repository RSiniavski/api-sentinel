"""HTTP execution: DNS pinning (one resolution per connection, connect by the resolved address).

Unit tests drive `PinnedNetworkBackend` with an injected resolver and a fake `socket.connect`.
End-to-end tests use real loopback servers and replace `socket.getaddrinfo` with a table, so a
hostname such as `pinned.test` can stand for a loopback address and DNS rebinding can be
simulated. No test uses the public internet, a real DNS server or a real proxy.
"""

from __future__ import annotations

import collections
import inspect
import socket
import ssl
import threading
from pathlib import Path
from typing import Any

import httpcore
import httpx
import pytest

from app.services.http_execution import ExecutionConfig, execute_prepared_case
from app.services.http_execution import executor as executor_module
from app.services.http_execution import pinned_transport as module
from app.services.http_execution.executor import _build_client
from app.services.http_execution.pinned_transport import PinnedNetworkBackend, PinnedTransport
from app.services.request_preparation import PreparedCase, PreparedRequest
from app.services.test_generation.models import GeneratedTestCase
from tests.tls_certificates import generate_self_signed_certificate

# Helpers -----------------------------------------------------------------------------------------


def make_prepared(url: str) -> PreparedCase:
    case = GeneratedTestCase(
        case_id="c1",
        category="positive",
        path="/x",
        method="get",
        parameters=(),
        request_body=None,
        security=None,
        response_expectations=(),
        provenance=(),
    )
    return PreparedCase(request=PreparedRequest(method="GET", url=url, headers=(), cookies=(), body=None), case=case)


OK = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok"


class Server:
    """A loopback server that records raw requests (and the TLS server name) and replies OK."""

    def __init__(self, host: str = "127.0.0.1", port: int = 0, tls: ssl.SSLContext | None = None) -> None:
        family = socket.AF_INET6 if ":" in host else socket.AF_INET
        self._socket = socket.socket(family)
        self._socket.bind((host, port))
        self._socket.listen(16)
        self._socket.settimeout(0.05)
        self.port = self._socket.getsockname()[1]
        self.requests: list[bytes] = []
        self.server_names: list[str | None] = []
        self._tls = tls
        if tls is not None:
            tls.sni_callback = lambda sock, name, context: self.server_names.append(name)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def __enter__(self) -> Server:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        self._thread.join(timeout=5)
        self._socket.close()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                connection, _ = self._socket.accept()
            except OSError:
                continue
            try:
                connection.settimeout(3)
                if self._tls is not None:
                    connection = self._tls.wrap_socket(connection, server_side=True)
                data = b""
                while b"\r\n\r\n" not in data:
                    chunk = connection.recv(65536)
                    if not chunk:
                        break
                    data += chunk
                if data:
                    self.requests.append(data)
                    connection.sendall(OK)
            except (OSError, ssl.SSLError):
                pass
            finally:
                connection.close()

    def header(self, name: bytes) -> list[bytes]:
        return [line for line in self.requests[-1].split(b"\r\n") if line.lower().startswith(name.lower() + b":")]


def closed_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def entry(ip: str, port: int) -> tuple[int, int, int, str, tuple[Any, ...]]:
    if ":" in ip:
        return (socket.AF_INET6, socket.SOCK_STREAM, 6, "", (ip, port, 0, 0))
    return (socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))


class DNS:
    """Replaces socket.getaddrinfo: `table[host]` is a list of answers, one per lookup (the last repeats)."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, table: dict[str, list[list[str]]]) -> None:
        self.table = table
        self.calls: list[str] = []
        self._real = socket.getaddrinfo
        self._seen: dict[str, int] = collections.defaultdict(int)
        monkeypatch.setattr(socket, "getaddrinfo", self._lookup)

    def _lookup(self, host: Any, port: Any, *args: Any, **kwargs: Any) -> Any:
        self.calls.append(host)
        if host not in self.table:
            return self._real(host, port, *args, **kwargs)
        answers = self.table[host]
        index = min(self._seen[host], len(answers) - 1)
        self._seen[host] += 1
        return [entry(ip, port) for ip in answers[index]]

    def count(self, host: str) -> int:
        return self.calls.count(host)


def failure_code(result: Any) -> str | None:
    return None if result.failure is None else str(result.failure.code)


class FakeNet:
    """Replaces socket.socket.connect: records every attempt and fails the addresses in `outcomes`."""

    def __init__(self) -> None:
        self.attempts: list[tuple[Any, ...]] = []
        self.sockets: list[socket.socket] = []
        self.outcomes: dict[tuple[Any, ...], BaseException] = {}

    def connect(self, sock: socket.socket, address: tuple[Any, ...]) -> None:
        self.attempts.append(address)
        self.sockets.append(sock)
        if address in self.outcomes:
            raise self.outcomes[address]


@pytest.fixture
def net(monkeypatch: pytest.MonkeyPatch) -> FakeNet:
    fake = FakeNet()
    monkeypatch.setattr(socket.socket, "connect", lambda self, address: fake.connect(self, address))
    return fake


class FakeSocket:
    """A socket that never touches the kernel: records family, options, bind and connect address."""

    net: FakeNet

    def __init__(self, family: int = socket.AF_INET, type_: int = socket.SOCK_STREAM, proto: int = 0) -> None:
        self.family, self.options, self.closed, self.timeout, self.bound = family, [], False, None, None

    def settimeout(self, value: float | None) -> None:
        self.timeout = value

    def bind(self, address: tuple[Any, ...]) -> None:
        self.bound = address

    def connect(self, address: tuple[Any, ...]) -> None:
        self.net.connect(self, address)  # type: ignore[arg-type]

    def setsockopt(self, *args: Any) -> None:
        self.options.append(args)

    def close(self) -> None:
        self.closed = True

    def fileno(self) -> int:
        return -1 if self.closed else 99


@pytest.fixture
def fake_net(monkeypatch: pytest.MonkeyPatch) -> FakeNet:
    fake = FakeNet()
    FakeSocket.net = fake
    monkeypatch.setattr(socket, "socket", FakeSocket)
    return fake


def has_ipv6_sockets() -> bool:
    try:
        socket.socket(socket.AF_INET6).close()
    except OSError:
        return False
    return True


def backend_with(*answers: list[tuple[int, int, int, str, tuple[Any, ...]]]) -> tuple[PinnedNetworkBackend, list[str]]:
    """A backend whose resolver gives the next answer on every call (the last repeats), and its call log."""
    calls: list[str] = []

    def resolver(host: str, port: int, family: int, type_: int) -> list[Any]:
        calls.append(host)
        assert (family, type_) == (0, socket.SOCK_STREAM)
        return answers[min(len(calls) - 1, len(answers) - 1)]

    return PinnedNetworkBackend(resolver), calls


# Resolution happens once per new connection -----------------------------------------------------


def test_each_new_connection_resolves_once(net: FakeNet) -> None:
    backend, calls = backend_with([entry("10.0.0.5", 80)])
    backend.connect_tcp("h.test", 80).close()
    assert calls == ["h.test"]
    backend.connect_tcp("h.test", 80).close()
    assert calls == ["h.test", "h.test"]


def test_falling_back_between_addresses_does_not_resolve_again(net: FakeNet) -> None:
    backend, calls = backend_with([entry("10.0.0.1", 80), entry("10.0.0.2", 80), entry("10.0.0.3", 80)])
    net.outcomes = {("10.0.0.1", 80): ConnectionRefusedError(), ("10.0.0.2", 80): OSError("down")}
    backend.connect_tcp("h.test", 80).close()
    assert calls == ["h.test"]
    assert net.attempts == [("10.0.0.1", 80), ("10.0.0.2", 80), ("10.0.0.3", 80)]


def test_a_later_resolver_answer_cannot_change_the_address_of_this_connection(net: FakeNet) -> None:
    backend, calls = backend_with([entry("93.184.216.34", 80)], [entry("127.0.0.1", 80)])
    backend.connect_tcp("rebind.test", 80).close()
    assert net.attempts == [("93.184.216.34", 80)] and calls == ["rebind.test"]


# Order, fallback, errors -------------------------------------------------------------------------


def test_addresses_are_attempted_in_resolver_order_until_one_connects(net: FakeNet) -> None:
    addresses = [entry("10.0.0.3", 80), entry("10.0.0.1", 80), entry("10.0.0.2", 80)]
    backend, _ = backend_with(addresses)
    net.outcomes = {("10.0.0.3", 80): ConnectionRefusedError()}
    backend.connect_tcp("h.test", 80).close()
    assert net.attempts == [("10.0.0.3", 80), ("10.0.0.1", 80)]  # stops at the first that connects


def test_when_every_address_fails_the_first_error_is_reported_as_a_connect_error(net: FakeNet) -> None:
    backend, _ = backend_with([entry("10.0.0.1", 80), entry("10.0.0.2", 80)])
    first = ConnectionRefusedError("first")
    net.outcomes = {("10.0.0.1", 80): first, ("10.0.0.2", 80): OSError("second")}
    with pytest.raises(httpcore.ConnectError) as info:
        backend.connect_tcp("h.test", 80)
    assert info.value.__cause__ is first
    assert len(net.attempts) == 2


def test_a_connect_timeout_is_reported_as_a_connect_timeout(net: FakeNet) -> None:
    backend, _ = backend_with([entry("10.0.0.1", 80)])
    net.outcomes = {("10.0.0.1", 80): TimeoutError()}
    with pytest.raises(httpcore.ConnectTimeout):
        backend.connect_tcp("h.test", 80, timeout=1.0)


def test_a_resolver_failure_is_a_connect_error_caused_by_the_resolver_error(net: FakeNet) -> None:
    def resolver(*args: Any) -> list[Any]:
        raise socket.gaierror(socket.EAI_NONAME, "no such host")

    with pytest.raises(httpcore.ConnectError) as info:
        PinnedNetworkBackend(resolver).connect_tcp("h.test", 80)
    assert isinstance(info.value.__cause__, socket.gaierror) and net.attempts == []


def test_an_empty_resolver_answer_is_a_connect_error(net: FakeNet) -> None:
    backend, _ = backend_with([])
    with pytest.raises(httpcore.ConnectError):
        backend.connect_tcp("h.test", 80)
    assert net.attempts == []


def test_a_socket_of_a_failed_attempt_is_closed(net: FakeNet) -> None:
    backend, _ = backend_with([entry("10.0.0.1", 80), entry("10.0.0.2", 80)])
    net.outcomes = {("10.0.0.1", 80): ConnectionRefusedError()}
    stream = backend.connect_tcp("h.test", 80)
    assert net.sockets[0].fileno() == -1 and net.sockets[1].fileno() != -1
    stream.close()


def test_other_exceptions_are_not_converted(net: FakeNet) -> None:
    backend, _ = backend_with([entry("10.0.0.1", 80)])
    net.outcomes = {("10.0.0.1", 80): RuntimeError("bug")}
    with pytest.raises(RuntimeError, match="bug"):
        backend.connect_tcp("h.test", 80)


# Address families and scope ids ------------------------------------------------------------------


def test_ipv4_and_ipv6_addresses_are_both_used_in_resolver_order(fake_net: FakeNet) -> None:
    backend, _ = backend_with([entry("::1", 8080), entry("127.0.0.1", 8080)])
    fake_net.outcomes = {("::1", 8080, 0, 0): ConnectionRefusedError()}
    backend.connect_tcp("h.test", 8080).close()
    assert fake_net.attempts == [("::1", 8080, 0, 0), ("127.0.0.1", 8080)]
    assert [sock.family for sock in fake_net.sockets] == [socket.AF_INET6, socket.AF_INET]  # type: ignore[attr-defined]


def test_the_full_ipv6_socket_address_with_flow_info_and_scope_id_is_used(fake_net: FakeNet) -> None:
    scoped = (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("fe80::1", 8080, 7, 5))
    backend, _ = backend_with([scoped])
    backend.connect_tcp("h.test", 8080).close()
    assert fake_net.attempts == [("fe80::1", 8080, 7, 5)]


def test_an_ipv6_first_resolver_order_is_not_reordered(fake_net: FakeNet) -> None:
    backend, _ = backend_with([entry("2001:db8::1", 80), entry("10.0.0.1", 80), entry("fd00::2", 80)])
    fake_net.outcomes = {("2001:db8::1", 80, 0, 0): OSError(), ("10.0.0.1", 80): OSError()}
    backend.connect_tcp("h.test", 80).close()
    assert [attempt[0] for attempt in fake_net.attempts] == ["2001:db8::1", "10.0.0.1", "fd00::2"]


@pytest.mark.skipif(not has_ipv6_sockets(), reason="IPv6 sockets are not available")
def test_a_scope_id_from_the_real_resolver_is_kept_where_the_platform_supports_it(net: FakeNet) -> None:
    try:
        interface = socket.if_nameindex()[0][0]
        infos = socket.getaddrinfo(f"fe80::1%{interface}", 8080, 0, socket.SOCK_STREAM)
    except (OSError, IndexError):
        pytest.skip("the platform cannot resolve a scoped link-local address")
    scope = infos[0][4][3]
    backend = PinnedNetworkBackend()
    backend.connect_tcp(f"fe80::1%{interface}", 8080).close()
    assert net.attempts[0][3] == scope and scope != 0


# No range based rejection --------------------------------------------------------------------------

ANY_RANGE = [
    "127.0.0.1",  # loopback
    "10.1.2.3",  # private
    "172.16.0.9",  # private
    "192.168.1.10",  # private
    "100.64.0.7",  # carrier-grade NAT / VPN-like
    "169.254.169.254",  # link-local
    "0.0.0.0",  # unspecified
    "224.0.0.1",  # multicast
    "93.184.216.34",  # public
    "::1",
    "fd00::5",
    "fe80::1",
    "2606:2800:220:1:248:1893:25c8:1946",
]


@pytest.mark.parametrize("ip", ANY_RANGE)
def test_no_address_is_refused_because_of_its_range(fake_net: FakeNet, ip: str) -> None:
    backend, _ = backend_with([entry(ip, 8080)])
    backend.connect_tcp("h.test", 8080).close()
    assert [attempt[0] for attempt in fake_net.attempts] == [ip]


# Socket options and local address ------------------------------------------------------------------


def test_socket_options_and_nodelay_are_applied(net: FakeNet) -> None:
    backend, _ = backend_with([entry("10.0.0.1", 80)])
    stream = backend.connect_tcp("h.test", 80, socket_options=[(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)])
    sock = net.sockets[0]
    assert sock.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE) != 0
    assert sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY) != 0
    stream.close()


def test_the_connect_timeout_is_set_on_the_socket(net: FakeNet) -> None:
    backend, _ = backend_with([entry("10.0.0.1", 80)])
    stream = backend.connect_tcp("h.test", 80, timeout=2.5)
    assert net.sockets[0].gettimeout() == 2.5
    stream.close()


def test_the_local_address_is_bound_before_connecting(net: FakeNet) -> None:
    backend, _ = backend_with([entry("127.0.0.1", 80)])
    stream = backend.connect_tcp("h.test", 80, local_address="127.0.0.1")
    assert net.sockets[0].getsockname()[0] == "127.0.0.1"
    stream.close()


# End to end through the executor ---------------------------------------------------------------------


def test_the_hostname_is_resolved_once_and_the_host_header_keeps_the_name(monkeypatch: pytest.MonkeyPatch) -> None:
    with Server() as server:
        dns = DNS(monkeypatch, {"pinned.test": [["127.0.0.1"]]})
        result = execute_prepared_case(make_prepared(f"http://pinned.test:{server.port}/x"))
        assert failure_code(result) is None and result.response is not None and result.response.status_code == 200
        assert dns.count("pinned.test") == 1
        assert server.header(b"host") == [f"Host: pinned.test:{server.port}".encode()]


def test_a_plain_client_is_rebindable_so_the_simulation_is_meaningful(monkeypatch: pytest.MonkeyPatch) -> None:
    """Control: a stock httpx client resolves again at connect time and follows the new answer."""
    with Server() as first:
        try:
            decoy_server = Server("127.0.0.2", first.port)
        except OSError:
            pytest.skip("127.0.0.2 is not available")
        with decoy_server as decoy:
            DNS(monkeypatch, {"rebind.test": [["127.0.0.1"], ["127.0.0.2"]]})
            socket.getaddrinfo("rebind.test", first.port)  # the "check"
            with httpx.Client(trust_env=False) as client:
                client.get(f"http://rebind.test:{first.port}/x", timeout=3)
            assert decoy.requests and not first.requests


def test_simulated_dns_rebinding_cannot_change_the_connected_destination(monkeypatch: pytest.MonkeyPatch) -> None:
    with Server() as first:
        try:
            decoy_server = Server("127.0.0.2", first.port)
        except OSError:
            pytest.skip("127.0.0.2 is not available")
        with decoy_server as decoy:
            dns = DNS(monkeypatch, {"rebind.test": [["127.0.0.1"], ["127.0.0.2"]]})
            result = execute_prepared_case(make_prepared(f"http://rebind.test:{first.port}/x"))
            assert failure_code(result) is None
            assert first.requests and not decoy.requests
            assert dns.count("rebind.test") == 1


def test_a_refused_first_address_falls_back_to_the_next_one_in_order(monkeypatch: pytest.MonkeyPatch) -> None:
    with Server() as server:
        dns = DNS(monkeypatch, {"multi.test": [["127.0.0.2", "127.0.0.1"]]})
        result = execute_prepared_case(make_prepared(f"http://multi.test:{server.port}/x"))
        assert failure_code(result) is None and server.requests
        assert dns.count("multi.test") == 1


def test_private_and_loopback_literals_are_connected_to_not_refused() -> None:
    # Only forms every platform resolves. Short and integer IPv4 text (127.1, 2130706433) depends on
    # the operating system's getaddrinfo and is not part of the contract; see the verbatim tests below.
    with Server() as server:
        for host in ("127.0.0.1", "localhost"):
            result = execute_prepared_case(make_prepared(f"http://{host}:{server.port}/x"))
            assert failure_code(result) is None, host
        assert len(server.requests) == 2


class ResolverSpy:
    """Replaces socket.getaddrinfo and records every call exactly as it was made."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, answer: Any = None, error: BaseException | None = None) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self._answer, self._error = answer, error
        monkeypatch.setattr(socket, "getaddrinfo", self._lookup)

    def _lookup(self, *args: Any, **kwargs: Any) -> Any:
        self.calls.append((*args, kwargs))
        if self._error is not None:
            raise self._error
        return [entry("127.0.0.1", args[1])] if self._answer is None else self._answer


NONSTANDARD_HOSTS = ["127.1", "2130706433", "0x7f.0.0.1", "0177.0.0.1", "127.0.1", "LocalHost.", "xn--80ak6aa92e.com"]


@pytest.mark.parametrize("host", NONSTANDARD_HOSTS)
def test_the_backend_passes_the_host_text_to_getaddrinfo_verbatim(
    monkeypatch: pytest.MonkeyPatch, fake_net: FakeNet, host: str
) -> None:
    spy = ResolverSpy(monkeypatch)
    PinnedNetworkBackend().connect_tcp(host, 8080).close()
    assert spy.calls == [(host, 8080, 0, socket.SOCK_STREAM, {})]
    assert spy.calls[0][0] is host  # not even a copy: no parsing, normalization or case change
    assert fake_net.attempts == [("127.0.0.1", 8080)]  # the connection uses the resolver's answer


@pytest.mark.parametrize("host", ["127.1", "2130706433"])
def test_the_executor_hands_short_and_integer_ipv4_text_to_the_resolver_unchanged(
    monkeypatch: pytest.MonkeyPatch, host: str
) -> None:
    """Platform independent: the resolver is replaced, so the result does not depend on the OS parser."""
    with Server() as server:
        spy = ResolverSpy(monkeypatch)
        result = execute_prepared_case(make_prepared(f"http://{host}:{server.port}/x"))
        assert failure_code(result) is None and server.requests
        assert [call[0] for call in spy.calls] == [host]
        assert server.header(b"host") == [f"Host: {host}:{server.port}".encode()]


@pytest.mark.skipif(not has_ipv6_sockets(), reason="IPv6 sockets are not available")
def test_an_ipv6_destination_works_by_literal_and_by_name(monkeypatch: pytest.MonkeyPatch) -> None:
    try:
        server = Server("::1")
    except OSError:
        pytest.skip("::1 is not available")
    with server:
        literal = execute_prepared_case(make_prepared(f"http://[::1]:{server.port}/x"))
        DNS(monkeypatch, {"six.test": [["::1"]]})
        named = execute_prepared_case(make_prepared(f"http://six.test:{server.port}/x"))
        assert failure_code(literal) is None and failure_code(named) is None
        assert server.header(b"host") == [f"Host: six.test:{server.port}".encode()]


def test_one_client_connection_is_resolved_once_for_several_requests() -> None:
    """Keep-alive: pinning is per new connection, so a reused connection triggers no lookup."""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(4)
    port = listener.getsockname()[1]
    connections: list[int] = []

    def serve() -> None:
        connection, _ = listener.accept()
        connections.append(1)
        buffer = b""
        for _ in range(2):
            while b"\r\n\r\n" not in buffer:
                buffer += connection.recv(65536)
            _, _, buffer = buffer.partition(b"\r\n\r\n")
            connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
        connection.close()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    resolved: list[str] = []

    def resolver(host: str, port_: int, family: int, type_: int) -> list[Any]:
        resolved.append(host)
        return [entry("127.0.0.1", port_)]

    with httpx.Client(transport=PinnedTransport(resolver=resolver), trust_env=False) as client:
        client.get(f"http://keep.test:{port}/a", timeout=3)
        client.get(f"http://keep.test:{port}/b", timeout=3)
    thread.join(timeout=5)
    listener.close()
    assert resolved == ["keep.test"] and connections == [1]


# Failures keep their existing results ----------------------------------------------------------------


def test_a_dns_failure_is_dns_resolution_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    def failing(*args: Any, **kwargs: Any) -> Any:
        raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")

    monkeypatch.setattr(socket, "getaddrinfo", failing)
    result = execute_prepared_case(make_prepared("http://nowhere.test:81/x"))
    assert result.response is None and failure_code(result) == "dns_resolution_failed"
    assert result.failure is not None and result.failure.phase == "connect"


@pytest.mark.parametrize("host", ["127.1", "2130706433", "nowhere.test"])
@pytest.mark.parametrize("code", [socket.EAI_NONAME, 11001])
def test_a_resolver_gaierror_is_dns_resolution_failed_for_any_host_text(
    monkeypatch: pytest.MonkeyPatch, host: str, code: int
) -> None:
    """What a strict resolver (for example on Windows) does with text it cannot parse."""
    spy = ResolverSpy(monkeypatch, error=socket.gaierror(code, "resolver error"))
    result = execute_prepared_case(make_prepared(f"http://{host}:81/x"))
    assert result.response is None and failure_code(result) == "dns_resolution_failed"
    assert result.failure is not None and result.failure.phase == "connect"
    assert [call[0] for call in spy.calls] == [host]  # asked once, and nothing was connected


def test_a_refused_connection_is_connection_failed() -> None:
    result = execute_prepared_case(make_prepared(f"http://127.0.0.1:{closed_port()}/x"))
    assert result.response is None and failure_code(result) == "connection_failed"
    assert result.failure is not None and result.failure.phase == "connect"


def test_a_connect_timeout_is_connect_timeout(net: FakeNet) -> None:
    net.outcomes = {("127.0.0.1", 81): TimeoutError()}
    result = execute_prepared_case(make_prepared("http://127.0.0.1:81/x"), ExecutionConfig(connect_timeout=0.5))
    assert failure_code(result) == "connect_timeout"


# TLS: name, SNI, verification, custom CA -----------------------------------------------------------------


@pytest.fixture(scope="module")
def certificate(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    # No IP address in the SAN on purpose: test_the_ip_literal_is_verified_against_the_certificate relies on it.
    return generate_self_signed_certificate(
        tmp_path_factory.mktemp("pinned-tls"), common_name="pinned.test", dns_names=("pinned.test",), ip_addresses=()
    )


def tls_server(certificate: tuple[Path, Path]) -> Server:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(str(certificate[1]), str(certificate[0]))
    return Server(tls=context)


def test_a_valid_certificate_passes_and_the_name_is_used_for_sni_and_host(
    monkeypatch: pytest.MonkeyPatch, certificate: tuple[Path, Path]
) -> None:
    with tls_server(certificate) as server:
        DNS(monkeypatch, {"pinned.test": [["127.0.0.1"]]})
        result = execute_prepared_case(
            make_prepared(f"https://pinned.test:{server.port}/x"), ExecutionConfig(ca_bundle_path=str(certificate[1]))
        )
        assert failure_code(result) is None and result.response is not None and result.response.status_code == 200
        assert server.server_names == ["pinned.test"]
        assert server.header(b"host") == [f"Host: pinned.test:{server.port}".encode()]


def test_a_certificate_that_is_not_trusted_fails(monkeypatch: pytest.MonkeyPatch, certificate: tuple[Path, Path]) -> None:
    with tls_server(certificate) as server:
        DNS(monkeypatch, {"pinned.test": [["127.0.0.1"]]})
        result = execute_prepared_case(make_prepared(f"https://pinned.test:{server.port}/x"))
        assert result.response is None and failure_code(result) == "tls_certificate_invalid"
        assert server.requests == []


def test_a_certificate_for_another_name_fails_even_with_the_ca_trusted(
    monkeypatch: pytest.MonkeyPatch, certificate: tuple[Path, Path]
) -> None:
    with tls_server(certificate) as server:
        DNS(monkeypatch, {"other.test": [["127.0.0.1"]]})
        result = execute_prepared_case(
            make_prepared(f"https://other.test:{server.port}/x"), ExecutionConfig(ca_bundle_path=str(certificate[1]))
        )
        assert result.response is None and failure_code(result) == "tls_certificate_invalid"
        assert server.server_names == ["other.test"] and server.requests == []


def test_verification_is_not_weakened_by_pinning_and_verify_false_still_works(
    monkeypatch: pytest.MonkeyPatch, certificate: tuple[Path, Path]
) -> None:
    with tls_server(certificate) as server:
        DNS(monkeypatch, {"other.test": [["127.0.0.1"]]})
        result = execute_prepared_case(make_prepared(f"https://other.test:{server.port}/x"), ExecutionConfig(verify_tls=False))
        assert failure_code(result) is None and server.requests


def test_the_ip_literal_is_verified_against_the_certificate_not_assumed_trusted(certificate: tuple[Path, Path]) -> None:
    with tls_server(certificate) as server:
        result = execute_prepared_case(
            make_prepared(f"https://127.0.0.1:{server.port}/x"), ExecutionConfig(ca_bundle_path=str(certificate[1]))
        )
        assert failure_code(result) == "tls_certificate_invalid" and server.requests == []


# Proxy ---------------------------------------------------------------------------------------------------


def test_with_a_proxy_the_target_is_not_resolved_or_pinned_by_the_executor(monkeypatch: pytest.MonkeyPatch) -> None:
    used: list[str] = []
    real_connect = PinnedNetworkBackend.connect_tcp

    def spy(self: PinnedNetworkBackend, host: str, *args: Any, **kwargs: Any) -> Any:
        used.append(host)
        return real_connect(self, host, *args, **kwargs)

    monkeypatch.setattr(PinnedNetworkBackend, "connect_tcp", spy)
    with Server() as proxy:
        dns = DNS(monkeypatch, {})
        result = execute_prepared_case(
            make_prepared("http://target.test/x"), ExecutionConfig(proxy_url=f"http://127.0.0.1:{proxy.port}")
        )
        assert failure_code(result) is None
        assert proxy.requests[-1].split(b"\r\n")[0] == b"GET http://target.test/x HTTP/1.1"
    assert used == [] and dns.count("target.test") == 0


def test_without_a_proxy_the_pinned_backend_makes_the_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    used: list[str] = []
    real_connect = PinnedNetworkBackend.connect_tcp

    def spy(self: PinnedNetworkBackend, host: str, *args: Any, **kwargs: Any) -> Any:
        used.append(host)
        return real_connect(self, host, *args, **kwargs)

    monkeypatch.setattr(PinnedNetworkBackend, "connect_tcp", spy)
    with Server() as server:
        execute_prepared_case(make_prepared(f"http://127.0.0.1:{server.port}/x"))
    assert used == ["127.0.0.1"]


# Client construction keeps the configuration -------------------------------------------------------------


class Recorder:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.kwargs: dict[str, Any] = {}
        real = httpx.Client
        outer = self

        class Recording(real):  # type: ignore[misc, valid-type]
            def __init__(self, **kwargs: Any) -> None:
                outer.kwargs = kwargs
                super().__init__(**kwargs)

        monkeypatch.setattr(executor_module.httpx, "Client", Recording)


def test_a_direct_client_uses_the_pinned_transport_with_the_configured_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    recorder = Recorder(monkeypatch)
    config = ExecutionConfig(connect_timeout=1.5, read_timeout=2.5, max_connections=7, max_keepalive_connections=3)
    with _build_client(config, None):
        pass
    kwargs = recorder.kwargs
    assert isinstance(kwargs["transport"], PinnedTransport)
    assert (kwargs["limits"].max_connections, kwargs["limits"].max_keepalive_connections) == (7, 3)
    assert kwargs["timeout"].connect == 1.5 and kwargs["timeout"].read == 2.5
    assert kwargs["trust_env"] is False and kwargs["follow_redirects"] is False and kwargs["proxy"] is None
    assert kwargs["verify"] is True


def test_a_proxy_client_is_built_without_the_pinned_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    recorder = Recorder(monkeypatch)
    with _build_client(ExecutionConfig(proxy_url="http://127.0.0.1:3128"), None):
        pass
    assert recorder.kwargs["transport"] is None and recorder.kwargs["proxy"] == "http://127.0.0.1:3128"


def test_a_given_transport_is_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    recorder = Recorder(monkeypatch)
    given = httpx.MockTransport(lambda request: httpx.Response(200))
    with _build_client(ExecutionConfig(), given):
        pass
    assert recorder.kwargs["transport"] is given


def test_the_custom_ca_context_is_passed_to_the_client(monkeypatch: pytest.MonkeyPatch, certificate: tuple[Path, Path]) -> None:
    recorder = Recorder(monkeypatch)
    with _build_client(ExecutionConfig(ca_bundle_path=str(certificate[1])), None):
        pass
    assert isinstance(recorder.kwargs["verify"], ssl.SSLContext)
    assert recorder.kwargs["verify"].verify_mode == ssl.CERT_REQUIRED and recorder.kwargs["verify"].check_hostname


def test_an_unreadable_ca_bundle_is_still_a_prepare_failure(tmp_path: Path) -> None:
    result = execute_prepared_case(make_prepared("http://127.0.0.1:81/x"), ExecutionConfig(ca_bundle_path=str(tmp_path / "missing.pem")))
    assert failure_code(result) == "transport_error"
    assert result.failure is not None and result.failure.phase == "prepare"


# Contract with httpx and httpcore (the private integration points) ----------------------------------------


def test_the_httpx_and_httpcore_integration_points_exist() -> None:
    assert "network_backend" in inspect.signature(httpcore.ConnectionPool.__init__).parameters
    assert issubclass(module.SyncStream, httpcore.NetworkStream)
    assert issubclass(PinnedNetworkBackend, httpcore.NetworkBackend)
    plain = httpx.HTTPTransport()
    assert isinstance(plain._pool, httpcore.ConnectionPool)  # the attribute PinnedTransport replaces
    plain.close()


def test_the_pinned_transport_replaces_the_pool_and_keeps_the_limits() -> None:
    transport = PinnedTransport(limits=httpx.Limits(max_connections=3, max_keepalive_connections=2))
    assert isinstance(transport, httpx.HTTPTransport) and isinstance(transport._pool, httpcore.ConnectionPool)
    assert isinstance(transport._pool._network_backend, PinnedNetworkBackend)
    assert transport._pool._max_connections == 3 and transport._pool._max_keepalive_connections == 2
    transport.close()


def test_the_sync_stream_wraps_a_connected_socket_and_supports_tls() -> None:
    assert callable(module.SyncStream.start_tls) and callable(module.SyncStream.get_extra_info)
