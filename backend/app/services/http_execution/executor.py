"""Synchronous transport of one prepared case: the first (and only) network boundary.

`execute_prepared_case` sends an already prepared request with a fresh `httpx.Client` and
returns an `ExecutionResult`: a complete response, a partial response with the failure that
stopped the body, or a failure before any response. It never decides whether a test passed,
and an HTTP 4xx or 5xx answer is an ordinary response.

Fixed policies (not configurable): no redirects, no retries, no use of the process environment
(`trust_env=False`), HTTP/1.1 only, no total timeout. Nothing is added to the request except
the authentication given to `execute_prepared_case` and what the client itself adds (`Host`, `Content-Length`, and the client's default `Accept`,
`Accept-Encoding`, `Connection` and `User-Agent`; no Accept or User-Agent policy exists yet).

DNS pinning: a direct connection resolves the hostname once and connects to the returned
addresses (`pinned_transport.py`), so a later DNS change cannot redirect it; the hostname is kept
for `Host`, TLS SNI and certificate verification. No address range is refused. A request through
a proxy (`proxy_url`) is not pinned: the proxy resolves the target host itself.

Authentication: the wire values of `authentication` (see `authentication.py`) are added to the
outgoing request only: headers after the prepared headers, cookies after the prepared cookies,
query parameters after the prepared query. They are never stored in the `PreparedCase` or in the
result; the result keeps only the non-secret `AuthenticationPlan`. `HttpResponse.url` is the
prepared URL, so an API key sent in the query string is not exposed through it. This module does
not decide which credentials apply; that is resolved before the call. A server may echo a
credential in its response; the response data is stored as received (no scrubbing).

Cookies: the prepared cookie pairs are sent as one explicit `Cookie` header, appended after
the prepared headers. The client's cookie argument is never used, and every call builds its
own client, so a `Set-Cookie` of one response can never reach another request. If a client is
ever reused across calls, its jar must be cleared after every response.

Response bytes are the bytes read from the connection: no content encoding is decoded (a
compressed body stays compressed) and the size limit is applied to those bytes while they are
streamed, so an oversized body is never buffered whole.

A configuration that cannot build the client (for example a malformed proxy URL) returns a
`transport_error` failure in the `prepare` phase; nothing is sent.

Failure messages come from `TransportFailure`'s fixed table. No client exception text, URL,
header or body is stored; only the class name of the exception is kept.
"""

from __future__ import annotations

import socket
import ssl
import time
from collections.abc import Iterator
from urllib.parse import quote, urlsplit

import httpx
from pydantic import SecretStr

from app.services.http_execution.authentication import AuthenticationPlan, WireAuthentication
from app.services.http_execution.config import ExecutionConfig
from app.services.http_execution.models import (
    _FAILURE_MESSAGES,
    ExecutionResult,
    FailureCode,
    FailurePhase,
    HttpResponse,
    TransportFailure,
    _EXCEPTION_TYPE,
)
from app.services.http_execution.pinned_transport import PinnedTransport
from app.services.request_preparation import PreparedCase

_MAX_CAUSE_DEPTH = 8

# Errors that building the client from the configuration can raise: a malformed or unsupported
# proxy URL (`InvalidURL`, `ValueError`), a proxy scheme whose optional package is missing
# (`ImportError`), and an unreadable CA file or certificate store (`OSError`, which includes
# `ssl.SSLError`). They are reported as `transport_error` in the `prepare` phase. Anything else
# raised while building the client (`TypeError`, `AttributeError`, ...) is a programming error
# and is not caught.
_SETUP_ERRORS = (httpx.InvalidURL, ValueError, ImportError, OSError)


def execute_prepared_case(
    prepared: PreparedCase,
    config: ExecutionConfig | None = None,
    authentication: WireAuthentication | None = None,
) -> ExecutionResult:
    """Send `prepared` once and report what happened at transport level.

    `authentication`, when given, is added to the outgoing request only (see the module text).

    A wrong argument type raises TypeError. Transport problems are returned as a
    TransportFailure inside the result; exceptions that are not client or network errors
    (programming errors) are not caught.
    """
    if not isinstance(prepared, PreparedCase):
        raise TypeError("prepared must be a PreparedCase")
    if config is not None and not isinstance(config, ExecutionConfig):
        raise TypeError("config must be an ExecutionConfig")
    if authentication is not None and not isinstance(authentication, WireAuthentication):
        raise TypeError("authentication must be a WireAuthentication")
    return _execute(prepared, config if config is not None else ExecutionConfig(), None, authentication)


def _execute(
    prepared: PreparedCase,
    config: ExecutionConfig,
    transport: httpx.BaseTransport | None,
    authentication: WireAuthentication | None = None,
) -> ExecutionResult:
    plan = authentication.plan if authentication is not None else None
    try:
        client = _build_client(config, transport)
    except _SETUP_ERRORS as error:
        return _failed(prepared, "transport_error", "prepare", error, plan)
    with client:
        return _send(client, prepared, config, authentication)


def _build_client(config: ExecutionConfig, transport: httpx.BaseTransport | None) -> httpx.Client:
    limits = httpx.Limits(
        max_connections=config.max_connections,
        max_keepalive_connections=config.max_keepalive_connections,
    )
    verify = _verify_argument(config)
    if transport is None and config.proxy_url is None:
        # DNS pinning applies only to a direct connection. With a proxy the client uses its own
        # proxy transport, which resolves the proxy host itself and leaves the target host to the
        # proxy, so no pinning is claimed for that case (see pinned_transport.py).
        transport = PinnedTransport(verify=verify, limits=limits)
    return httpx.Client(
        timeout=httpx.Timeout(
            connect=config.connect_timeout,
            read=config.read_timeout,
            write=config.write_timeout,
            pool=config.pool_timeout,
        ),
        limits=limits,
        verify=verify,
        proxy=config.proxy_url,
        trust_env=False,
        follow_redirects=False,
        transport=transport,
    )


def _verify_argument(config: ExecutionConfig) -> bool | ssl.SSLContext:
    if not config.verify_tls:
        return False
    if config.ca_bundle_path is not None:
        return ssl.create_default_context(cafile=config.ca_bundle_path)
    return True


def _send(
    client: httpx.Client,
    prepared: PreparedCase,
    config: ExecutionConfig,
    authentication: WireAuthentication | None = None,
) -> ExecutionResult:
    request_data = prepared.request
    plan = authentication.plan if authentication is not None else None
    headers = list(request_data.headers)
    cookies = list(request_data.cookies)
    url = request_data.url
    if authentication is not None:
        # The only place where secret values are read; they go to the outgoing request only.
        headers.extend((name, value.get_secret_value()) for name, value in authentication.headers)
        cookies.extend((name, value.get_secret_value()) for name, value in authentication.cookies)
        url = _with_query(url, authentication.query)
    if cookies:
        headers.append(("Cookie", "; ".join(f"{name}={value}" for name, value in cookies)))
    try:
        request = client.build_request(request_data.method, url, headers=headers, content=request_data.body)
    except (httpx.InvalidURL, UnicodeError, ValueError, TypeError) as error:
        return _failed(prepared, "request_not_sendable", "prepare", error, plan)
    if not _is_faithful(request, prepared, headers, url):
        return _failed(prepared, "request_not_sendable", "prepare", None, plan)

    started = time.perf_counter()
    try:
        response = client.send(request, stream=True)
    except (httpx.HTTPError, OSError, UnicodeError) as error:
        # UnicodeError: `socket.getaddrinfo` raises it for a host name the IDNA encoder rejects
        # (an empty label, a label over 63 characters, a name over the total length). It is not
        # an OSError and httpx does not wrap it; `_classify` treats it as a failed name lookup,
        # and only here, before any response exists.
        code, phase = _classify(error, before_response=True)
        return _failed(prepared, code, phase, error, plan)
    try:
        return _read(prepared, response, config, started, plan)
    finally:
        response.close()


def _with_query(url: str, pairs: tuple[tuple[str, SecretStr], ...]) -> str:
    """`url` with the authentication query parameters appended, encoded like the prepared ones."""
    if not pairs:
        return url
    extra = "&".join(f"{quote(name, safe='')}={quote(value.get_secret_value(), safe='')}" for name, value in pairs)
    return url + ("&" if "?" in url else "?") + extra


def _read(
    prepared: PreparedCase,
    response: httpx.Response,
    config: ExecutionConfig,
    started: float,
    plan: AuthenticationPlan | None = None,
) -> ExecutionResult:
    if not 100 <= response.status_code <= 599:
        return _failed(prepared, "protocol_error", "receive", None, plan)
    limit = config.max_response_bytes
    chunks: list[bytes] = []
    size = 0
    failure: TransportFailure | None = None
    try:
        for chunk in _raw_chunks(response):
            if size + len(chunk) > limit:
                chunks.append(chunk[: limit - size])
                size = limit
                failure = _failure("response_too_large", "receive", None)
                break
            chunks.append(chunk)
            size += len(chunk)
    except (httpx.HTTPError, OSError) as error:
        code, phase = _classify(error, before_response=False)
        failure = _failure(code, phase, error)
    # The prepared URL, not the sent one: the sent URL may carry an API key in its query string.
    # Redirects are not followed, so it is the URL this response answered.
    http_response = HttpResponse(
        status_code=response.status_code,
        reason_phrase=response.reason_phrase,
        http_version=response.http_version,
        headers=tuple(response.headers.raw),
        body=b"".join(chunks),
        url=prepared.request.url,
        elapsed_seconds=max(0.0, time.perf_counter() - started),
        body_complete=failure is None,
    )
    return ExecutionResult(prepared=prepared, response=http_response, failure=failure, authentication=plan)


def _raw_chunks(response: httpx.Response) -> Iterator[bytes]:
    for chunk in response.iter_raw():
        if chunk:
            yield chunk


def _is_faithful(
    request: httpx.Request, prepared: PreparedCase, headers: list[tuple[str, str]], url: str | None = None
) -> bool:
    """True when the client built exactly the prepared method, target, body and headers.

    `url` is the URL that was meant to be sent (the prepared URL plus any authentication query);
    it defaults to the prepared URL.

    Headers must appear in the prepared order (the client may add others around them), with
    ASCII names and UTF-8 values.
    """
    data = prepared.request
    parts = urlsplit(url if url is not None else data.url)
    target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    if request.method != data.method or request.url.raw_path.decode("ascii", "replace") != target:
        return False
    if request.content != (data.body or b""):
        return False
    try:
        expected = [(name.encode("ascii"), value.encode("utf-8")) for name, value in headers]
    except UnicodeEncodeError:
        return False
    remaining = iter(request.headers.raw)
    return all(any(pair == item for item in remaining) for pair in expected)


def _classify(error: BaseException, *, before_response: bool) -> tuple[FailureCode, FailurePhase]:
    """The failure code and phase of a client or network exception (see the module table)."""
    if before_response and isinstance(error, UnicodeError):
        # Reached only from the connection attempt of `client.send`: the host name (of the target,
        # or of the proxy) could not be encoded for the lookup. Never applied after a response.
        return "dns_resolution_failed", "connect"
    if isinstance(error, httpx.ConnectTimeout):
        return "connect_timeout", "connect"
    if isinstance(error, httpx.PoolTimeout):
        return "pool_timeout", "connect"
    if isinstance(error, httpx.WriteTimeout):
        return "write_timeout", "send"
    if isinstance(error, httpx.ReadTimeout):
        return "read_timeout", "receive"
    if isinstance(error, httpx.ProtocolError):
        return "protocol_error", "receive"
    if isinstance(error, httpx.DecodingError):
        return "response_decoding_failed", "receive"
    if isinstance(error, httpx.UnsupportedProtocol):
        return "request_not_sendable", "prepare"
    if isinstance(error, httpx.ConnectError):
        chain = list(_causes(error))
        if any(isinstance(item, socket.gaierror) for item in chain):
            return "dns_resolution_failed", "connect"
        if any(isinstance(item, ssl.SSLCertVerificationError) for item in chain):
            return "tls_certificate_invalid", "connect"
        if any(isinstance(item, ssl.SSLError) for item in chain):
            return "tls_error", "connect"
        return "connection_failed", "connect"
    if isinstance(error, httpx.ProxyError):
        return "connection_failed", "connect"
    if isinstance(error, httpx.WriteError):
        return "connection_failed", "send"
    if isinstance(error, (httpx.ReadError, httpx.CloseError, httpx.NetworkError)):
        return "connection_failed", "receive"
    return "transport_error", "send" if before_response else "receive"


def _causes(error: BaseException) -> Iterator[BaseException]:
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen and len(seen) < _MAX_CAUSE_DEPTH:
        seen.add(id(current))
        yield current
        current = current.__cause__ or current.__context__


def _failure(code: FailureCode, phase: FailurePhase, error: BaseException | None) -> TransportFailure:
    return TransportFailure(
        code=code,
        message=_FAILURE_MESSAGES[code],
        exception_type=_exception_type(error),
        phase=phase,
    )


def _failed(
    prepared: PreparedCase,
    code: FailureCode,
    phase: FailurePhase,
    error: BaseException | None,
    plan: AuthenticationPlan | None = None,
) -> ExecutionResult:
    return ExecutionResult(prepared=prepared, failure=_failure(code, phase, error), authentication=plan)


def _exception_type(error: BaseException | None) -> str | None:
    if error is None:
        return None
    name = type(error).__name__
    return name if _EXCEPTION_TYPE.fullmatch(name) else None
