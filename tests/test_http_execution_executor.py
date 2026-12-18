"""HTTP execution: sending one prepared case.

Most tests talk to a real loopback socket server that records the raw request bytes, so
what is checked is what went over the connection. A few use a mock transport for failures
that cannot be produced reliably with sockets. No test uses the public internet.
"""

from __future__ import annotations

import socket
import ssl
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

import app.services.http_execution as package
from app.services.http_execution import ExecutionConfig, ExecutionResult, execute_prepared_case
from app.services.http_execution import executor as executor_module
from app.services.http_execution.executor import _classify, _execute, _is_faithful
from app.services.http_execution.models import _FAILURE_MESSAGES
from app.services.request_preparation import PreparedCase, PreparedRequest
from app.services.test_generation.models import GeneratedTestCase
from tests.tls_certificates import generate_self_signed_certificate

# A loopback server that records raw requests ----------------------------------------------------


class RawServer:
    """Accepts connections, records each raw request, and answers with `handler(raw)`.

    `handler` returns bytes, or an iterator of bytes that are sent one by one. After the answer
    the connection is closed. `requests` holds the raw bytes of every request received.
    """

    def __init__(self, handler: Callable[[bytes], Any], tls: ssl.SSLContext | None = None) -> None:
        self.handler = handler
        self.requests: list[bytes] = []
        self.connections = 0
        self._tls = tls
        self._socket = socket.socket()
        self._socket.bind(("127.0.0.1", 0))
        self._socket.listen(16)
        self._socket.settimeout(0.05)
        self.port = self._socket.getsockname()[1]
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def __enter__(self) -> RawServer:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        self._thread.join(timeout=5)
        self._socket.close()

    def url(self, path: str = "/", scheme: str = "http", host: str = "127.0.0.1") -> str:
        return f"{scheme}://{host}:{self.port}{path}"

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                connection, _ = self._socket.accept()
            except (TimeoutError, OSError):
                continue
            self.connections += 1
            threading.Thread(target=self._serve, args=(connection,), daemon=True).start()

    def _serve(self, connection: socket.socket) -> None:
        try:
            connection.settimeout(5)
            if self._tls is not None:
                connection = self._tls.wrap_socket(connection, server_side=True)
            raw = self._read_request(connection)
            if raw is None:
                return
            self.requests.append(raw)
            answer = self.handler(raw)
            if answer is None:
                return
            for piece in [answer] if isinstance(answer, bytes) else answer:
                if piece == b"":
                    continue
                connection.sendall(piece)
        except (OSError, ssl.SSLError):
            pass
        finally:
            try:
                connection.close()
            except OSError:
                pass

    @staticmethod
    def _read_request(connection: socket.socket) -> bytes | None:
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = connection.recv(65536)
            if not chunk:
                return data or None
            data += chunk
        head, _, rest = data.partition(b"\r\n\r\n")
        length = 0
        for line in head.split(b"\r\n")[1:]:
            name, _, value = line.partition(b":")
            if name.strip().lower() == b"content-length":
                length = int(value.strip())
        while len(rest) < length:
            chunk = connection.recv(65536)
            if not chunk:
                break
            rest += chunk
        return head + b"\r\n\r\n" + rest


def reply(status: str = "200 OK", headers: list[tuple[str, str]] | None = None, body: bytes = b"") -> bytes:
    lines = [f"HTTP/1.1 {status}"]
    pairs = list(headers or [])
    if not any(name.lower() == "content-length" for name, _ in pairs):
        pairs.append(("Content-Length", str(len(body))))
    lines += [f"{name}: {value}" for name, value in pairs]
    return ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1") + body


def head_lines(raw: bytes) -> list[bytes]:
    return raw.partition(b"\r\n\r\n")[0].split(b"\r\n")


def body_of(raw: bytes) -> bytes:
    return raw.partition(b"\r\n\r\n")[2]


def header_pairs(raw: bytes) -> list[tuple[bytes, bytes]]:
    pairs = []
    for line in head_lines(raw)[1:]:
        name, _, value = line.partition(b":")
        pairs.append((name, value.strip()))
    return pairs


# Helpers ----------------------------------------------------------------------------------------


def make_prepared(
    url: str,
    method: str = "GET",
    headers: tuple[tuple[str, str], ...] = (),
    cookies: tuple[tuple[str, str], ...] = (),
    body: bytes | None = None,
) -> PreparedCase:
    case = GeneratedTestCase(
        case_id="case-1",
        category="positive",
        path="/items",
        method=method.lower(),
        parameters=(),
        request_body=None,
        security=None,
        response_expectations=(),
        provenance=(),
    )
    request = PreparedRequest(method=method, url=url, headers=headers, cookies=cookies, body=body)
    return PreparedCase(request=request, case=case)


def run(prepared: PreparedCase, **config: Any) -> ExecutionResult:
    return execute_prepared_case(prepared, ExecutionConfig(**config))


def code_of(result: ExecutionResult) -> str:
    assert result.failure is not None
    return result.failure.code


def answer(*pieces: bytes) -> Callable[[bytes], Any]:
    return lambda raw: iter(pieces)


def mock(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.MockTransport:
    return httpx.MockTransport(handler)


def via_mock(prepared: PreparedCase, handler: Callable[[httpx.Request], httpx.Response], **config: Any) -> ExecutionResult:
    return _execute(prepared, ExecutionConfig(**config), mock(handler))


class _Chunks(httpx.SyncByteStream):
    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = chunks

    def __iter__(self) -> Iterator[bytes]:
        yield from self._chunks


def streamed(status: int = 200, content: bytes = b"") -> httpx.Response:
    """A mock response whose body is read from a stream, like a response from a socket."""
    return httpx.Response(status, stream=_Chunks([content] if content else []))


def raising(error: BaseException) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        raise error

    return handler


# 1. Requests on the wire ------------------------------------------------------------------------


def test_a_get_without_a_body_is_sent_as_prepared() -> None:
    with RawServer(lambda raw: reply(body=b"hello")) as server:
        result = run(make_prepared(server.url("/v1/items?q=a%20b&n=3")))
    assert len(server.requests) == 1
    raw = server.requests[0]
    assert head_lines(raw)[0] == b"GET /v1/items?q=a%20b&n=3 HTTP/1.1"
    assert (b"host", f"127.0.0.1:{server.port}".encode()) in [(n.lower(), v) for n, v in header_pairs(raw)]
    assert body_of(raw) == b""
    assert all(name.lower() != b"content-length" for name, _ in header_pairs(raw))
    assert result.failure is None and result.response is not None
    assert result.response.status_code == 200 and result.response.body == b"hello"
    assert result.response.body_complete is True
    assert result.response.http_version == "HTTP/1.1"
    assert result.response.reason_phrase == "OK"


def test_a_post_sends_the_exact_body_bytes_and_the_prepared_headers_in_order() -> None:
    body = '{"b":[1,null],"a":"é"}'.encode()
    headers = (("X-Trace", "t1"), ("X-Other", "two words"), ("Content-Type", "application/json"))
    with RawServer(lambda raw: reply("201 Created")) as server:
        result = run(make_prepared(server.url("/items"), "POST", headers, (), body))
    raw = server.requests[0]
    assert head_lines(raw)[0] == b"POST /items HTTP/1.1"
    assert body_of(raw) == body
    pairs = header_pairs(raw)
    assert (b"Content-Length", str(len(body)).encode()) in [(n.title() if n.lower() == b"content-length" else n, v) for n, v in pairs]
    sent = [(n, v) for n, v in pairs if n in (b"X-Trace", b"X-Other", b"Content-Type")]
    assert sent == [(b"X-Trace", b"t1"), (b"X-Other", b"two words"), (b"Content-Type", b"application/json")]
    assert result.response is not None and result.response.status_code == 201


def test_a_json_null_body_is_sent_as_the_four_bytes() -> None:
    with RawServer(lambda raw: reply()) as server:
        run(make_prepared(server.url("/n"), "PUT", (("Content-Type", "application/json"),), (), b"null"))
    assert body_of(server.requests[0]) == b"null"


def test_header_names_keep_their_spelling_on_the_wire() -> None:
    with RawServer(lambda raw: reply()) as server:
        run(make_prepared(server.url("/"), headers=(("x-LOWER", "1"), ("X-Mixed-Case", "2"))))
    names = [n for n, _ in header_pairs(server.requests[0])]
    assert b"x-LOWER" in names and b"X-Mixed-Case" in names
    assert names.index(b"x-LOWER") < names.index(b"X-Mixed-Case")


def test_a_non_ascii_header_value_is_sent_as_utf_8_or_the_request_is_not_sent_at_all() -> None:
    with RawServer(lambda raw: reply()) as server:
        result = run(make_prepared(server.url("/"), headers=(("X-Name", "é ü"),)))
    if result.failure is None:
        assert (b"X-Name", "é ü".encode()) in header_pairs(server.requests[0])
    else:
        assert code_of(result) == "request_not_sendable" and server.requests == []


# 2. Cookies --------------------------------------------------------------------------------------


def test_cookies_are_sent_in_one_explicit_cookie_header_after_the_prepared_headers() -> None:
    with RawServer(lambda raw: reply()) as server:
        run(make_prepared(server.url("/"), headers=(("X-A", "1"),), cookies=(("sid", "abc"), ("tok", "d.e"), ("sid2", ""))))
    pairs = header_pairs(server.requests[0])
    cookie = [v for n, v in pairs if n.lower() == b"cookie"]
    assert cookie == [b"sid=abc; tok=d.e; sid2="]
    names = [n for n, _ in pairs]
    assert names.index(b"X-A") < names.index(b"Cookie")


def test_no_cookie_header_is_sent_without_cookies() -> None:
    with RawServer(lambda raw: reply()) as server:
        run(make_prepared(server.url("/")))
    assert all(n.lower() != b"cookie" for n, _ in header_pairs(server.requests[0]))


def test_a_cookie_set_by_one_response_is_never_sent_by_a_later_request() -> None:
    with RawServer(lambda raw: reply(headers=[("Set-Cookie", "leak=SECRET; Path=/")])) as server:
        first = run(make_prepared(server.url("/login")))
        second = run(make_prepared(server.url("/next")))
        third = run(make_prepared(server.url("/next"), cookies=(("mine", "1"),)))
    assert first.response is not None and (b"Set-Cookie", b"leak=SECRET; Path=/") in first.response.headers
    assert all(n.lower() != b"cookie" for n, _ in header_pairs(server.requests[1]))
    assert [v for n, v in header_pairs(server.requests[2]) if n.lower() == b"cookie"] == [b"mine=1"]
    assert second.failure is None and third.failure is None
    assert all(b"SECRET" not in raw for raw in server.requests)


# 3. Responses ----------------------------------------------------------------------------------


def test_response_headers_keep_order_duplicates_case_and_raw_bytes() -> None:
    raw_response = (
        b"HTTP/1.1 200 OK\r\nSet-Cookie: a=1\r\nX-B: \xe9\xff\r\nset-cookie: b=2\r\nSet-Cookie: a=1\r\n"
        b"X-Empty:\r\nContent-Length: 2\r\n\r\nok"
    )
    with RawServer(lambda raw: raw_response) as server:
        result = run(make_prepared(server.url("/")))
    assert result.response is not None
    assert result.response.headers == (
        (b"Set-Cookie", b"a=1"),
        (b"X-B", b"\xe9\xff"),
        (b"set-cookie", b"b=2"),
        (b"Set-Cookie", b"a=1"),
        (b"X-Empty", b""),
        (b"Content-Length", b"2"),
    )
    assert result.response.body == b"ok"


@pytest.mark.parametrize("status", [400, 401, 404, 418, 422, 500, 502, 503])
def test_an_error_status_is_an_ordinary_complete_response(status: int) -> None:
    with RawServer(lambda raw: reply(f"{status} Whatever", body=b'{"error":"x"}')) as server:
        result = run(make_prepared(server.url("/")))
    assert result.failure is None and result.response is not None
    assert result.response.status_code == status and result.response.body_complete is True
    assert result.response.body == b'{"error":"x"}'
    assert result.response.reason_phrase


def test_an_empty_body_is_a_complete_response() -> None:
    with RawServer(lambda raw: reply("204 No Content")) as server:
        result = run(make_prepared(server.url("/"), "DELETE"))
    assert result.response is not None and result.response.body == b"" and result.response.body_complete is True
    assert result.failure is None


def test_a_binary_body_is_returned_byte_for_byte_and_is_not_decoded() -> None:
    body = bytes(range(256)) * 3
    with RawServer(lambda raw: reply(headers=[("Content-Type", "application/octet-stream")], body=body)) as server:
        result = run(make_prepared(server.url("/")))
    assert result.response is not None and result.response.body == body


def test_a_content_encoding_is_not_decoded() -> None:
    import gzip

    payload = gzip.compress(b'{"a":1}')
    with RawServer(lambda raw: reply(headers=[("Content-Encoding", "gzip")], body=payload)) as server:
        result = run(make_prepared(server.url("/")))
    assert result.failure is None and result.response is not None
    assert result.response.body == payload
    assert (b"Content-Encoding", b"gzip") in result.response.headers


def test_a_redirect_is_returned_and_not_followed() -> None:
    with RawServer(lambda raw: reply("302 Found", [("Location", "/elsewhere")])) as server:
        result = run(make_prepared(server.url("/start")))
    assert len(server.requests) == 1 and head_lines(server.requests[0])[0] == b"GET /start HTTP/1.1"
    assert result.failure is None and result.response is not None
    assert result.response.status_code == 302 and (b"Location", b"/elsewhere") in result.response.headers
    assert result.response.url == server.url("/start")


def test_the_response_url_is_the_url_that_was_requested() -> None:
    with RawServer(lambda raw: reply()) as server:
        result = run(make_prepared(server.url("/a/b?x=1&y=%2F")))
    assert result.response is not None and result.response.url == server.url("/a/b?x=1&y=%2F")


def test_elapsed_time_is_not_negative_and_covers_the_body() -> None:
    def slow(raw: bytes) -> Iterator[bytes]:
        yield reply(headers=[("Content-Length", "4")]).split(b"\r\n\r\n")[0] + b"\r\n\r\n"
        yield b"ab"
        time.sleep(0.2)
        yield b"cd"

    with RawServer(slow) as server:
        result = run(make_prepared(server.url("/")))
    assert result.response is not None and result.response.body == b"abcd"
    assert 0.15 <= result.response.elapsed_seconds < 5


def test_the_result_keeps_the_prepared_case() -> None:
    prepared = make_prepared("http://127.0.0.1:9/")
    with RawServer(lambda raw: reply()) as server:
        prepared = make_prepared(server.url("/"))
        result = run(prepared)
    assert result.prepared is prepared


# 4. Response size ------------------------------------------------------------------------------


def test_a_body_exactly_at_the_limit_is_complete() -> None:
    with RawServer(lambda raw: reply(body=b"x" * 100)) as server:
        result = run(make_prepared(server.url("/")), max_response_bytes=100)
    assert result.failure is None and result.response is not None
    assert len(result.response.body) == 100 and result.response.body_complete is True


def test_a_body_over_the_limit_is_cut_at_the_limit_with_a_partial_response() -> None:
    with RawServer(lambda raw: reply(body=b"abcdefghij" * 11)) as server:
        result = run(make_prepared(server.url("/")), max_response_bytes=100)
    assert result.response is not None and result.failure is not None
    assert result.response.body == (b"abcdefghij" * 10) and result.response.body_complete is False
    assert result.response.status_code == 200
    assert (result.failure.code, result.failure.phase) == ("response_too_large", "receive")
    assert result.failure.message == _FAILURE_MESSAGES["response_too_large"]


def test_a_one_byte_overflow_is_detected() -> None:
    with RawServer(lambda raw: reply(body=b"x" * 101)) as server:
        result = run(make_prepared(server.url("/")), max_response_bytes=100)
    assert code_of(result) == "response_too_large"
    assert result.response is not None and len(result.response.body) == 100 and not result.response.body_complete


def test_an_oversized_body_is_not_read_to_the_end() -> None:
    pulled: list[int] = []

    def stream() -> Iterator[bytes]:
        for index in range(10_000):
            pulled.append(index)
            yield b"x" * 1000

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=stream())

    result = via_mock(make_prepared("http://example.test/"), handler, max_response_bytes=2500)
    assert code_of(result) == "response_too_large"
    assert result.response is not None and len(result.response.body) == 2500
    assert len(pulled) <= 5  # stopped after the chunk that crossed the limit, not after 10 MB


def test_the_limit_is_applied_to_the_bytes_on_the_wire_not_to_decoded_bytes() -> None:
    import gzip

    payload = gzip.compress(b"a" * 100_000)
    assert len(payload) < 1000
    with RawServer(lambda raw: reply(headers=[("Content-Encoding", "gzip")], body=payload)) as server:
        result = run(make_prepared(server.url("/")), max_response_bytes=len(payload))
    assert result.failure is None and result.response is not None and result.response.body == payload


# 5. Failures before and after the headers ---------------------------------------------------------


def test_a_connection_that_closes_after_part_of_the_body_gives_a_partial_response() -> None:
    head = reply(headers=[("Content-Length", "100"), ("X-Kept", "yes")]).split(b"\r\n\r\n")[0] + b"\r\n\r\n"
    with RawServer(answer(head, b"0123456789")) as server:
        result = run(make_prepared(server.url("/")))
    assert result.response is not None and result.failure is not None
    assert result.response.status_code == 200 and result.response.body == b"0123456789"
    assert result.response.body_complete is False and (b"X-Kept", b"yes") in result.response.headers
    assert result.failure.code == "protocol_error" and result.failure.phase == "receive"


def test_a_connection_that_closes_without_an_answer_is_a_failure_without_a_response() -> None:
    with RawServer(lambda raw: None) as server:
        result = run(make_prepared(server.url("/")))
    assert result.response is None and result.failure is not None
    assert result.failure.code == "protocol_error" and result.failure.exception_type == "RemoteProtocolError"


def test_garbage_instead_of_http_is_a_protocol_error() -> None:
    with RawServer(lambda raw: b"this is not http\r\n\r\n") as server:
        result = run(make_prepared(server.url("/")))
    assert result.response is None and code_of(result) == "protocol_error"


def test_an_invalid_status_code_is_a_protocol_error_without_a_response() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(700)

    result = via_mock(make_prepared("http://example.test/"), handler)
    assert result.response is None and code_of(result) == "protocol_error"


def test_a_real_read_timeout_while_waiting_for_the_headers() -> None:
    def never(raw: bytes) -> Iterator[bytes]:
        time.sleep(1.0)
        return iter(())

    with RawServer(never) as server:
        started = time.perf_counter()
        result = run(make_prepared(server.url("/")), read_timeout=0.2)
    assert result.response is None and code_of(result) == "read_timeout"
    assert result.failure is not None and result.failure.phase == "receive"
    assert time.perf_counter() - started < 0.9


def test_a_real_read_timeout_after_the_headers_keeps_the_partial_response() -> None:
    def stalls(raw: bytes) -> Iterator[bytes]:
        yield reply(headers=[("Content-Length", "10")]).split(b"\r\n\r\n")[0] + b"\r\n\r\n"
        yield b"abc"
        time.sleep(1.0)

    with RawServer(stalls) as server:
        result = run(make_prepared(server.url("/")), read_timeout=0.2)
    assert result.response is not None and result.response.body == b"abc" and not result.response.body_complete
    assert code_of(result) == "read_timeout"


def test_a_closed_port_is_a_connection_failure() -> None:
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    result = run(make_prepared(f"http://127.0.0.1:{port}/"))
    assert result.response is None and code_of(result) == "connection_failed"
    assert result.failure is not None and result.failure.phase == "connect"


def test_an_unknown_host_is_a_dns_failure_or_a_connection_failure_never_a_response() -> None:
    result = run(make_prepared("http://no-such-host.invalid/"), connect_timeout=3.0)
    assert result.response is None
    assert code_of(result) in {"dns_resolution_failed", "connection_failed", "connect_timeout"}


def test_a_dns_error_in_the_cause_chain_is_classified_as_dns() -> None:
    error = httpx.ConnectError("boom")
    error.__cause__ = socket.gaierror(-2, "Name or service not known")
    assert _classify(error, before_response=True) == ("dns_resolution_failed", "connect")


# 5b. Host names that cannot be encoded for the lookup ---------------------------------------------
# `socket.getaddrinfo` raises UnicodeError (not OSError) for them; it must be a normal failure.

INVALID_HOSTS = [
    "a..b.test",  # empty label
    "a" * 64 + ".test",  # label over 63 characters
    "x" * 300 + ".test",  # one label over the total length
    ".".join(["abcdefghij" * 5] * 6),  # valid labels, 305 characters in total
]
_SECRETS = ("PASSWORD123", "TOKEN456", "SECRETUSER", "idna", "label", "codec", "position")


def _assert_safe_dns_failure(result: ExecutionResult, *hidden: str) -> None:
    assert result.response is None
    assert result.failure is not None
    assert (result.failure.code, result.failure.phase) == ("dns_resolution_failed", "connect")
    assert result.failure.message == _FAILURE_MESSAGES["dns_resolution_failed"]
    assert result.failure.exception_type in {"UnicodeEncodeError", "ConnectError"}
    text = repr(result.failure) + str(result.failure.model_dump())
    for part in (*_SECRETS, *hidden):
        assert part not in text


@pytest.mark.parametrize("host", INVALID_HOSTS, ids=["empty-label", "long-label", "long-name", "long-total"])
def test_an_invalid_target_host_name_is_a_dns_failure_not_an_exception(host: str) -> None:
    result = run(make_prepared(f"http://{host}:9/items"), connect_timeout=1.0)
    _assert_safe_dns_failure(result, host)


@pytest.mark.parametrize("host", INVALID_HOSTS[:3], ids=["empty-label", "long-label", "long-name"])
def test_an_invalid_proxy_host_name_is_a_dns_failure_not_an_exception(host: str) -> None:
    result = run(make_prepared("http://127.0.0.1:9/items"), proxy_url=f"http://{host}:3128", connect_timeout=1.0)
    _assert_safe_dns_failure(result, host)


def test_proxy_credentials_and_request_values_do_not_reach_the_failure() -> None:
    prepared = make_prepared(
        "http://a..b.test/items?token=TOKEN456", headers=(("Authorization", "Bearer TOKEN456"),), body=b"SECRETUSER"
    )
    direct = run(prepared, connect_timeout=1.0)
    proxied = run(prepared, proxy_url="http://SECRETUSER:PASSWORD123@c..d.test:3128", connect_timeout=1.0)
    _assert_safe_dns_failure(direct, "a..b.test", "items")
    _assert_safe_dns_failure(proxied, "c..d.test", "items")


def test_an_encoding_error_is_a_name_failure_only_before_a_response() -> None:
    error = UnicodeEncodeError("idna", "a..b", 2, 3, "label empty or too long")
    assert _classify(error, before_response=True) == ("dns_resolution_failed", "connect")
    # After a response exists the same exception is not a lookup problem and keeps the old default.
    assert _classify(error, before_response=False) == ("transport_error", "receive")
    assert _classify(UnicodeError("x"), before_response=False) == ("transport_error", "receive")


def test_an_encoding_error_while_the_response_is_read_is_not_turned_into_a_dns_failure() -> None:
    def stream() -> Iterator[bytes]:
        yield b"abc"
        raise UnicodeEncodeError("idna", "a..b", 2, 3, "label empty or too long")

    # The body is read as raw bytes, so no text decoding happens there. An exception that is not a
    # client or network error is a programming error and is still not caught, as before.
    with pytest.raises(UnicodeError):
        via_mock(make_prepared("http://example.test/"), lambda request: httpx.Response(200, content=stream()))


def test_an_encoding_error_before_any_response_from_a_transport_is_a_dns_failure() -> None:
    error = UnicodeEncodeError("idna", "a..b", 2, 3, "label empty or too long")
    result = via_mock(make_prepared("http://example.test/"), raising(error))
    _assert_safe_dns_failure(result, "example.test")
    assert result.failure is not None and result.failure.exception_type == "UnicodeEncodeError"


# 6. Exception mapping -----------------------------------------------------------------------------


def _ssl_error_chain(inner: BaseException) -> httpx.ConnectError:
    error = httpx.ConnectError("x")
    error.__cause__ = inner
    return error


MAPPING: list[tuple[BaseException, str, str]] = [
    (httpx.ConnectTimeout("t"), "connect_timeout", "connect"),
    (httpx.ReadTimeout("t"), "read_timeout", "receive"),
    (httpx.WriteTimeout("t"), "write_timeout", "send"),
    (httpx.PoolTimeout("t"), "pool_timeout", "connect"),
    (httpx.ConnectError("c"), "connection_failed", "connect"),
    (_ssl_error_chain(socket.gaierror(-2, "x")), "dns_resolution_failed", "connect"),
    (_ssl_error_chain(ssl.SSLCertVerificationError(1, "bad certificate")), "tls_certificate_invalid", "connect"),
    (_ssl_error_chain(ssl.SSLError(1, "handshake failure")), "tls_error", "connect"),
    (_ssl_error_chain(ConnectionRefusedError()), "connection_failed", "connect"),
    (httpx.ProxyError("p"), "connection_failed", "connect"),
    (httpx.WriteError("w"), "connection_failed", "send"),
    (httpx.ReadError("r"), "connection_failed", "receive"),
    (httpx.CloseError("c"), "connection_failed", "receive"),
    (httpx.NetworkError("n"), "connection_failed", "receive"),
    (httpx.RemoteProtocolError("p"), "protocol_error", "receive"),
    (httpx.LocalProtocolError("p"), "protocol_error", "receive"),
    (httpx.DecodingError("d"), "response_decoding_failed", "receive"),
    (httpx.UnsupportedProtocol("u"), "request_not_sendable", "prepare"),
    (httpx.TransportError("t"), "transport_error", "send"),
    (OSError("o"), "transport_error", "send"),
]


@pytest.mark.parametrize(("error", "code", "phase"), MAPPING, ids=[type(m[0]).__name__ + ":" + m[1] for m in MAPPING])
def test_the_exception_mapping(error: BaseException, code: str, phase: str) -> None:
    assert _classify(error, before_response=True) == (code, phase)


@pytest.mark.parametrize(("error", "code", "phase"), MAPPING, ids=[type(m[0]).__name__ + ":" + m[1] for m in MAPPING])
def test_every_mapped_exception_becomes_a_safe_failure_through_the_transport(
    error: BaseException, code: str, phase: str
) -> None:
    result = via_mock(make_prepared("http://example.test/"), raising(error))
    assert result.response is None and result.failure is not None
    assert (result.failure.code, result.failure.phase) == (code, phase)
    assert result.failure.message == _FAILURE_MESSAGES[code]
    assert result.failure.exception_type == type(error).__name__


def test_an_unknown_transport_exception_is_a_transport_error() -> None:
    class Strange(httpx.TransportError):
        pass

    result = via_mock(make_prepared("http://example.test/"), raising(Strange("x")))
    assert code_of(result) == "transport_error"
    assert result.failure is not None and result.failure.exception_type == "Strange"


@pytest.mark.parametrize("error", [RuntimeError("bug"), httpx.StreamError("misuse"), KeyError("k")])
def test_an_exception_that_is_not_a_client_or_network_error_is_not_swallowed(error: BaseException) -> None:
    with pytest.raises(type(error)):
        via_mock(make_prepared("http://example.test/"), raising(error))


def test_failure_text_never_contains_the_exception_message_url_or_credentials() -> None:
    secret = "https://user:PASSWORD123@secret.example/path?api_key=QUERYSECRET Authorization: Bearer TOKEN-abc123"
    prepared = make_prepared(
        "http://example.test/items?token=QUERYSECRET",
        headers=(("Authorization", "Bearer TOKEN-abc123"),),
        cookies=(("sid", "PASSWORD123"),),
        body=b"BODYSECRET",
    )
    for error, _, _ in MAPPING:
        error.args = (secret,)
        result = via_mock(prepared, raising(error))
        assert result.failure is not None
        text = repr(result.failure) + str(result.failure.model_dump())
        for part in ("PASSWORD123", "QUERYSECRET", "TOKEN-abc123", "BODYSECRET", "secret.example", "example.test"):
            assert part not in text
        assert result.failure.message == _FAILURE_MESSAGES[result.failure.code]


def test_a_partial_response_failure_text_is_also_safe() -> None:
    def stream() -> Iterator[bytes]:
        yield b"abc"
        raise httpx.ReadError("https://user:PASSWORD123@secret.example/?k=QUERYSECRET")

    result = via_mock(make_prepared("http://example.test/"), lambda request: httpx.Response(200, content=stream()))
    assert result.response is not None and result.response.body == b"abc" and not result.response.body_complete
    assert result.failure is not None and result.failure.code == "connection_failed" and result.failure.phase == "receive"
    assert "PASSWORD123" not in repr(result.failure) and "QUERYSECRET" not in repr(result.failure)


# 7. TLS -----------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def certificate(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    return generate_self_signed_certificate(tmp_path_factory.mktemp("tls"))


def tls_server(certificate: tuple[Path, Path], handler: Callable[[bytes], Any]) -> RawServer:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(str(certificate[1]), str(certificate[0]))
    return RawServer(handler, tls=context)


def test_an_untrusted_certificate_is_a_certificate_failure_by_default(certificate: tuple[Path, Path]) -> None:
    with tls_server(certificate, lambda raw: reply()) as server:
        result = run(make_prepared(server.url("/", "https", "localhost")))
    assert result.response is None and code_of(result) == "tls_certificate_invalid"
    assert result.failure is not None and result.failure.phase == "connect"
    assert server.requests == []


def test_a_custom_ca_bundle_makes_the_certificate_trusted(certificate: tuple[Path, Path]) -> None:
    with tls_server(certificate, lambda raw: reply(body=b"secure")) as server:
        result = run(make_prepared(server.url("/", "https", "localhost")), ca_bundle_path=str(certificate[1]))
    assert result.failure is None and result.response is not None and result.response.body == b"secure"


def test_disabling_tls_verification_is_honoured_only_when_explicit(certificate: tuple[Path, Path]) -> None:
    with tls_server(certificate, lambda raw: reply(body=b"insecure ok")) as server:
        refused = run(make_prepared(server.url("/", "https", "localhost")))
        allowed = run(make_prepared(server.url("/", "https", "localhost")), verify_tls=False)
    assert code_of(refused) == "tls_certificate_invalid"
    assert allowed.failure is None and allowed.response is not None and allowed.response.body == b"insecure ok"


def test_a_host_name_that_does_not_match_the_certificate_is_a_certificate_failure(certificate: tuple[Path, Path]) -> None:
    with tls_server(certificate, lambda raw: reply()) as server:
        result = run(make_prepared(server.url("/", "https", "127.0.0.2")), ca_bundle_path=str(certificate[1]))
    assert result.response is None
    assert code_of(result) in {"tls_certificate_invalid", "connection_failed"}


def test_plain_http_answered_on_a_tls_request_is_a_generic_tls_or_protocol_failure() -> None:
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]

    def answer_plainly() -> None:
        connection, _ = listener.accept()
        with connection:
            connection.settimeout(2)
            try:
                connection.recv(65536)
                connection.sendall(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n")
            except OSError:
                pass

    thread = threading.Thread(target=answer_plainly, daemon=True)
    thread.start()
    try:
        result = run(make_prepared(f"https://127.0.0.1:{port}/"), connect_timeout=3.0)
    finally:
        thread.join(timeout=5)
        listener.close()
    assert result.response is None
    assert code_of(result) in {"tls_error", "connection_failed", "protocol_error"}


def test_a_missing_ca_bundle_is_a_preparation_failure_that_does_not_name_the_path() -> None:
    path = "/definitely/not/here/SECRET-ca.pem"
    result = run(make_prepared("http://127.0.0.1:9/"), ca_bundle_path=path)
    assert result.response is None and code_of(result) == "transport_error"
    assert result.failure is not None and result.failure.phase == "prepare"
    assert "SECRET" not in repr(result.failure)


# 7b. Client initialisation errors ------------------------------------------------------------------

SETUP_SECRET = "user:PASSWORD123@secret-proxy.example:8080/?api_key=QUERYSECRET"
MALFORMED_PROXIES = [
    "",
    " ",
    "not a url",
    "://" + SETUP_SECRET,
    "ftp://" + SETUP_SECRET,
    "gopher://" + SETUP_SECRET,
    "http://user:PASSWORD123@secret-proxy.example:notaport/?api_key=QUERYSECRET",
    "http://user:PASSWORD123@[::1/?api_key=QUERYSECRET",
]


def _assert_safe_setup_failure(result: ExecutionResult) -> None:
    assert result.response is None and result.failure is not None
    assert (result.failure.code, result.failure.phase) == ("transport_error", "prepare")
    assert result.failure.message == _FAILURE_MESSAGES["transport_error"]
    text = repr(result) + str(result.failure.model_dump())
    for part in ("PASSWORD123", "QUERYSECRET", "secret-proxy", "notaport"):
        assert part not in text
    assert result.failure.exception_type in {"ValueError", "InvalidURL", "ImportError", "OSError"}


@pytest.mark.parametrize("proxy", MALFORMED_PROXIES)
def test_a_malformed_proxy_returns_a_safe_prepare_failure_and_sends_nothing(proxy: str) -> None:
    with RawServer(lambda raw: reply()) as server:
        result = run(make_prepared(server.url("/")), proxy_url=proxy)
        time.sleep(0.1)
    _assert_safe_setup_failure(result)
    assert server.connections == 0 and server.requests == []


@pytest.mark.parametrize("proxy", MALFORMED_PROXIES)
def test_a_malformed_proxy_does_not_escape_the_public_function(proxy: str) -> None:
    result = execute_prepared_case(make_prepared("http://127.0.0.1:9/"), ExecutionConfig(proxy_url=proxy))
    assert isinstance(result, ExecutionResult)
    _assert_safe_setup_failure(result)
    assert result.prepared.case.case_id == "case-1"


@pytest.mark.parametrize(
    ("error", "type_name"),
    [
        (httpx.InvalidURL("https://user:PASSWORD123@secret-proxy.example/?api_key=QUERYSECRET"), "InvalidURL"),
        (ValueError("Unknown scheme for proxy URL 'ftp://user:PASSWORD123@secret-proxy.example'"), "ValueError"),
        (ImportError("Using SOCKS proxy, but 'socksio' is not installed (secret-proxy.example)"), "ImportError"),
        (FileNotFoundError(2, "No such file: /home/PASSWORD123/QUERYSECRET.pem"), "FileNotFoundError"),
        (ssl.SSLError(1, "bad certificate store secret-proxy.example"), "SSLError"),
        (PermissionError(13, "denied: PASSWORD123"), "PermissionError"),
    ],
)
def test_every_handled_initialisation_error_is_reported_by_class_name_only(
    monkeypatch: pytest.MonkeyPatch, error: BaseException, type_name: str
) -> None:
    def failing_client(**kwargs: Any) -> httpx.Client:
        raise error

    monkeypatch.setattr(executor_module.httpx, "Client", failing_client)
    result = run(make_prepared("http://127.0.0.1:9/"))
    assert result.response is None and result.failure is not None
    assert (result.failure.code, result.failure.phase) == ("transport_error", "prepare")
    assert result.failure.exception_type == type_name
    assert result.failure.message == _FAILURE_MESSAGES["transport_error"]
    text = repr(result.failure) + str(result.failure.model_dump())
    for part in ("PASSWORD123", "QUERYSECRET", "secret-proxy", "socksio", "Unknown scheme"):
        assert part not in text


@pytest.mark.parametrize("error", [TypeError("bug"), AttributeError("bug"), RuntimeError("bug"), KeyError("k"), AssertionError("bug")])
def test_programming_errors_while_building_the_client_still_propagate(
    monkeypatch: pytest.MonkeyPatch, error: BaseException
) -> None:
    def failing_client(**kwargs: Any) -> httpx.Client:
        raise error

    monkeypatch.setattr(executor_module.httpx, "Client", failing_client)
    with pytest.raises(type(error)):
        run(make_prepared("http://127.0.0.1:9/"))


def test_a_failure_while_sending_is_not_reported_as_an_initialisation_error() -> None:
    result = via_mock(make_prepared("http://example.test/"), raising(httpx.ConnectTimeout("t")))
    assert result.failure is not None
    assert (result.failure.code, result.failure.phase) == ("connect_timeout", "connect")
    with pytest.raises(ValueError, match="boom"):  # the setup handler does not cover sending
        via_mock(make_prepared("http://example.test/"), raising(ValueError("boom")))


def test_a_valid_proxy_url_is_accepted_at_setup_and_a_dead_proxy_is_a_connection_failure() -> None:
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    result = run(make_prepared("http://example.test/"), proxy_url=f"http://127.0.0.1:{port}")
    assert result.response is None and result.failure is not None
    assert result.failure.phase != "prepare" and result.failure.code in {"connection_failed", "connect_timeout"}


def test_a_client_that_was_built_is_closed_after_a_normal_send(monkeypatch: pytest.MonkeyPatch) -> None:
    clients: list[httpx.Client] = []
    real = httpx.Client

    class Recording(real):  # type: ignore[misc, valid-type]
        def __init__(self, **kwargs: Any) -> None:
            super().__init__(**kwargs)
            clients.append(self)

    monkeypatch.setattr(executor_module.httpx, "Client", Recording)
    _execute(make_prepared("http://example.test/"), ExecutionConfig(), mock(lambda r: streamed()))
    assert len(clients) == 1 and clients[0].is_closed


# 8. Client policy ---------------------------------------------------------------------------------


def test_the_client_is_built_with_the_configured_limits_and_the_fixed_policies(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}
    real = httpx.Client

    class Recording(real):  # type: ignore[misc, valid-type]
        def __init__(self, **kwargs: Any) -> None:
            seen.update(kwargs)
            super().__init__(**kwargs)

    monkeypatch.setattr(executor_module.httpx, "Client", Recording)
    config = ExecutionConfig(
        connect_timeout=1.5, read_timeout=2.5, write_timeout=3.5, pool_timeout=4.5,
        max_connections=7, max_keepalive_connections=3, proxy_url="http://proxy.invalid:3128",
    )
    _execute(make_prepared("http://example.test/"), config, mock(lambda r: streamed()))
    timeout = seen["timeout"]
    assert (timeout.connect, timeout.read, timeout.write, timeout.pool) == (1.5, 2.5, 3.5, 4.5)
    assert (seen["limits"].max_connections, seen["limits"].max_keepalive_connections) == (7, 3)
    assert seen["trust_env"] is False and seen["follow_redirects"] is False
    assert seen["proxy"] == "http://proxy.invalid:3128"
    assert seen["verify"] is True
    assert "cookies" not in seen and "auth" not in seen and "headers" not in seen
    assert "http2" not in seen or seen["http2"] is False


def test_verify_false_is_passed_only_when_requested(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}
    real = httpx.Client

    class Recording(real):  # type: ignore[misc, valid-type]
        def __init__(self, **kwargs: Any) -> None:
            seen.update(kwargs)
            super().__init__(**kwargs)

    monkeypatch.setattr(executor_module.httpx, "Client", Recording)
    _execute(make_prepared("http://example.test/"), ExecutionConfig(verify_tls=False), mock(lambda r: streamed()))
    assert seen["verify"] is False


def test_the_process_environment_is_not_used_for_proxies(monkeypatch: pytest.MonkeyPatch) -> None:
    with RawServer(lambda raw: reply(body=b"direct")) as server:
        monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
        monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
        monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:1")
        monkeypatch.setenv("NO_PROXY", "")
        result = run(make_prepared(server.url("/")))
    assert result.failure is None and result.response is not None and result.response.body == b"direct"


# 9. No retries -----------------------------------------------------------------------------------


def test_a_failed_request_is_not_retried() -> None:
    with RawServer(lambda raw: None) as server:
        result = run(make_prepared(server.url("/")))
        time.sleep(0.2)
    assert result.failure is not None
    assert len(server.requests) == 1 and server.connections == 1


def test_a_server_error_is_not_retried() -> None:
    with RawServer(lambda raw: reply("503 Service Unavailable")) as server:
        result = run(make_prepared(server.url("/")))
        time.sleep(0.2)
    assert result.response is not None and result.response.status_code == 503
    assert len(server.requests) == 1


def test_a_failing_transport_is_called_once() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        raise httpx.ConnectTimeout("t")

    via_mock(make_prepared("http://example.test/"), handler)
    assert calls == ["http://example.test/"]


# 10. Request fidelity and arguments ----------------------------------------------------------------


def _request(url: str = "http://h.test/a?b=1", method: str = "GET", headers: Any = (), content: bytes | None = None) -> httpx.Request:
    return httpx.Request(method, url, headers=list(headers), content=content)


def test_the_fidelity_check_accepts_the_matching_request_and_rejects_every_difference() -> None:
    prepared = make_prepared("http://h.test/a?b=1", "POST", (("X-A", "1"), ("X-B", "2")), (), b"xyz")
    headers = list(prepared.request.headers)
    good = _request("http://h.test/a?b=1", "POST", headers, b"xyz")
    assert _is_faithful(good, prepared, headers) is True
    assert _is_faithful(_request("http://h.test/a?b=2", "POST", headers, b"xyz"), prepared, headers) is False
    assert _is_faithful(_request("http://h.test/other?b=1", "POST", headers, b"xyz"), prepared, headers) is False
    assert _is_faithful(_request("http://h.test/a?b=1", "PUT", headers, b"xyz"), prepared, headers) is False
    assert _is_faithful(_request("http://h.test/a?b=1", "POST", headers, b"xy"), prepared, headers) is False
    assert _is_faithful(_request("http://h.test/a?b=1", "POST", headers[:1], b"xyz"), prepared, headers) is False
    assert _is_faithful(_request("http://h.test/a?b=1", "POST", headers[::-1], b"xyz"), prepared, headers) is False
    assert _is_faithful(_request("http://h.test/a?b=1", "POST", [("X-A", "1"), ("X-B", "3")], b"xyz"), prepared, headers) is False


def test_the_fidelity_check_ignores_headers_the_client_adds_and_host_normalisation() -> None:
    prepared = make_prepared("http://H.test:80/a", "GET", (("X-A", "1"),), (), None)
    headers = list(prepared.request.headers)
    request = _request("http://h.test/a", "GET", [("Accept", "*/*"), ("X-A", "1"), ("User-Agent", "u")])
    assert _is_faithful(request, prepared, headers) is True


def test_a_request_the_client_refuses_is_not_sendable_and_nothing_is_sent() -> None:
    result = run(make_prepared("ftp://example.test/"))
    assert result.response is None and code_of(result) == "request_not_sendable"
    result = run(make_prepared("http://example.test:notaport/"))
    assert result.response is None and code_of(result) == "request_not_sendable"
    assert result.failure is not None and result.failure.phase == "prepare"


def test_a_request_that_the_client_would_rewrite_is_not_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return streamed()

    monkeypatch.setattr(executor_module, "_is_faithful", lambda *args: False)
    result = via_mock(make_prepared("http://example.test/"), handler)
    assert sent == [] and result.response is None and code_of(result) == "request_not_sendable"


def test_the_executor_does_not_change_the_prepared_case() -> None:
    prepared = make_prepared("http://example.test/a", "POST", (("X-A", "1"),), (("c", "1"),), b"abc")
    before = prepared.model_dump()
    via_mock(prepared, lambda request: streamed(200, b"ok"))
    assert prepared.model_dump() == before


def test_a_mock_transport_sees_the_prepared_request_exactly() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return streamed(200, b"ok")

    prepared = make_prepared("http://example.test/a/b?x=%2F", "PATCH", (("X-A", "1"),), (("c", "1"),), b'{"a":1}')
    result = via_mock(prepared, handler)
    request = seen[0]
    assert request.method == "PATCH" and request.url.raw_path == b"/a/b?x=%2F"
    assert request.content == b'{"a":1}' and request.headers["cookie"] == "c=1"
    assert result.response is not None and result.response.body == b"ok"


@pytest.mark.parametrize("arguments", [(None, None), ("prepared", "config"), ("prepared", 1), (b"x", None)])
def test_wrong_argument_types_raise_type_error(arguments: tuple[Any, Any]) -> None:
    prepared = make_prepared("http://example.test/")
    first = prepared if arguments[0] == "prepared" else arguments[0]
    second = "x" if arguments[1] == "config" else arguments[1]
    with pytest.raises(TypeError):
        execute_prepared_case(first, second)


def test_the_default_configuration_is_used_when_none_is_given() -> None:
    with RawServer(lambda raw: reply(body=b"d")) as server:
        result = execute_prepared_case(make_prepared(server.url("/")))
    assert result.response is not None and result.response.body == b"d"


def test_the_package_exports_the_executor_and_the_models() -> None:
    assert sorted(package.__all__) == [
        "ApiKeyCredential",
        "AppliedScheme",
        "AuthenticationCredentials",
        "AuthenticationPlan",
        "BasicCredential",
        "BearerCredential",
        "CaseRunResult",
        "CredentialConfigurationError",
        "ExecutionConfig",
        "ExecutionResult",
        "HttpResponse",
        "NamedCredential",
        "PreparationFailure",
        "SuiteRunResult",
        "TransportFailure",
        "execute_prepared_case",
        "execute_suite",
    ]
