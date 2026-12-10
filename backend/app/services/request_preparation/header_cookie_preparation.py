"""Internal header and cookie preparation of one generated test case.

Only parameters whose location is `header` or `cookie` are read, in case order. Metadata
comes from the parameter serialization result and values are converted with the same
primitive rules as the URL preparation. Nothing is trimmed, normalized, encoded, quoted or
dropped: a value is returned exactly as converted, or the preparation fails. Header values
are Unicode text, not wire bytes: the HTTP execution stage must check that its client can
send them faithfully and must not rewrite them. Cookies stay (name, value) pairs; they are
not joined into a Cookie header here.

What is a protocol rule and what is an API Sentinel restriction (both are written from the
RFC text as the project understands it, and were not re-checked against the RFCs here):

* Protocol: a header name is a token; a header value must not contain CR, LF or NUL, and
  must not start or end with whitespace; a cookie name is a token; a cookie value, when
  unquoted, is made of cookie-octets (printable ASCII except space, double quote, comma,
  semicolon and backslash). The transport fields below are set by the HTTP layer itself.
* API Sentinel restriction: rejecting every other C0 control, DEL and C1 control in a header
  value; rejecting the managed headers (a later stage owns them) and the whole listed set of
  connection-specific headers; rejecting `%` in a cookie value (a server that percent-decodes
  would read another value, and the server is not known).
"""

from __future__ import annotations

import re

from app.services.openapi.parameter_serialization import EndpointParameterSerialization, parameter_key
from app.services.request_preparation.url_preparation import _error, _metadata, _primitive_text
from app.services.test_generation.models import GeneratedParameterValue, GeneratedTestCase

_TOKEN = re.compile(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+")
_COOKIE_VALUE = re.compile(r"[\x21\x23-\x2b\x2d-\x3a\x3c-\x5b\x5d-\x7e]*")
# Headers a later stage owns: the body media type, the response media type, credentials, cookies.
_MANAGED_HEADERS = frozenset({"accept", "content-type", "authorization", "cookie"})
# Headers the HTTP layer sets itself or that only describe one connection.
_TRANSPORT_HEADERS = frozenset(
    {"host", "content-length", "transfer-encoding", "connection", "keep-alive", "proxy-connection", "upgrade", "te"}
)

_Pairs = tuple[tuple[str, str], ...]


def _prepare_headers_and_cookies(
    case: GeneratedTestCase, serialization: EndpointParameterSerialization
) -> tuple[_Pairs, _Pairs]:
    """The ordered header pairs and the ordered cookie pairs of `case`.

    Headers are prepared first. The first failure raises RequestPreparationError, and
    nothing is returned for the other part. Wrong argument types raise TypeError.
    """
    return _prepare_headers(case, serialization), _prepare_cookies(case, serialization)


def _prepare_headers(case: GeneratedTestCase, serialization: EndpointParameterSerialization) -> _Pairs:
    """The (name, value) pairs of the header parameters, in case order, with their spelling.

    Per parameter the checks run in this order: name syntax, managed or transport header,
    duplicate (names compared case-insensitively), metadata, value conversion, value rules.
    """
    _check_arguments(case, serialization)
    seen: set[tuple[str, str]] = set()
    pairs: list[tuple[str, str]] = []
    for item in case.parameters:
        if item.location != "header":
            continue
        if not _TOKEN.fullmatch(item.name):
            raise _error("header_name_invalid", f"Header name {item.name!r} is not a valid token.", case, item)
        folded = item.name.lower()
        if folded in _MANAGED_HEADERS:
            raise _error(
                "header_conflict",
                f"Header '{item.name}' is managed by another stage and cannot be a parameter.",
                case,
                item,
            )
        if folded in _TRANSPORT_HEADERS:
            raise _error(
                "header_forbidden",
                f"Header '{item.name}' is controlled by the HTTP transport and cannot be a parameter.",
                case,
                item,
            )
        _remember(seen, item, case)
        _metadata(item, serialization, case)
        value = _primitive_text(item, case)
        _check_header_value(value, item, case)
        pairs.append((item.name, value))
    return tuple(pairs)


def _prepare_cookies(case: GeneratedTestCase, serialization: EndpointParameterSerialization) -> _Pairs:
    """The (name, value) pairs of the cookie parameters, in case order, values unchanged.

    Per parameter the checks run in this order: name syntax, duplicate (names compared
    exactly), metadata, value conversion, value rules.
    """
    _check_arguments(case, serialization)
    seen: set[tuple[str, str]] = set()
    pairs: list[tuple[str, str]] = []
    for item in case.parameters:
        if item.location != "cookie":
            continue
        if not _TOKEN.fullmatch(item.name):
            raise _error("cookie_name_invalid", f"Cookie name {item.name!r} is not a valid token.", case, item)
        _remember(seen, item, case)
        _metadata(item, serialization, case)
        value = _primitive_text(item, case)
        _check_cookie_value(value, item, case)
        pairs.append((item.name, value))
    return tuple(pairs)


def _check_arguments(case: GeneratedTestCase, serialization: EndpointParameterSerialization) -> None:
    if not isinstance(case, GeneratedTestCase):
        raise TypeError("case must be a GeneratedTestCase")
    if not isinstance(serialization, EndpointParameterSerialization):
        raise TypeError("serialization must be an EndpointParameterSerialization")
    if (serialization.path, serialization.method) != (case.path, case.method):
        raise _error(
            "case_endpoint_mismatch",
            f"The parameter metadata is for {serialization.method.upper()} {serialization.path}, "
            f"not for {case.method.upper()} {case.path}.",
            case,
        )


def _remember(seen: set[tuple[str, str]], item: GeneratedParameterValue, case: GeneratedTestCase) -> None:
    key = parameter_key(item.location, item.name)  # folds header names, keeps cookie names exact
    if key in seen:
        raise _error(
            "case_parameter_duplicate",
            f"Parameter '{item.name}' in {item.location} appears twice in the case.",
            case,
            item,
        )
    seen.add(key)


def _check_header_value(value: str, item: GeneratedParameterValue, case: GeneratedTestCase) -> None:
    for char in value:
        code = ord(char)
        if (code < 0x20 and char != "\t") or 0x7F <= code <= 0x9F:
            raise _error(
                "header_value_invalid",
                f"The value of header '{item.name}' contains the control character U+{code:04X}.",
                case,
                item,
            )
    if value and (value[0] in " \t" or value[-1] in " \t"):
        raise _error(
            "header_value_invalid",
            f"The value of header '{item.name}' starts or ends with whitespace.",
            case,
            item,
        )


def _check_cookie_value(value: str, item: GeneratedParameterValue, case: GeneratedTestCase) -> None:
    if not _COOKIE_VALUE.fullmatch(value):
        raise _error(
            "cookie_value_invalid",
            f"The value of cookie '{item.name}' has a character that is not a cookie-octet.",
            case,
            item,
        )
    if "%" in value:
        raise _error(
            "cookie_value_ambiguous",
            f"The value of cookie '{item.name}' contains '%', which a server may percent-decode.",
            case,
            item,
        )
