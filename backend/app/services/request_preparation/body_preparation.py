"""Internal JSON request body preparation of one generated test case.

Only `case.request_body` is read. The result is the UTF-8 bytes of the JSON body and the
`Content-Type` value that belongs to it; no header is built here and nothing is inserted into
a request. The preparation does not depend on parameters, the base URL, the endpoint or any
HTTP client.

Serialization is fixed so that equal input always gives equal bytes:
`json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)` and a strict
UTF-8 encode. Dictionary insertion order is kept (no key sorting), numbers use Python's own
JSON form (an exponent such as `1e-07` is valid JSON), booleans stay booleans, and `-0.0`
stays `-0.0`. NaN, the infinities, a lone surrogate in a string or key, an integer beyond
Python's digit limit and too deep nesting are not serializable and fail the preparation.

A missing body (`None`) and the JSON value null (`GeneratedBody(value=None)`) are different:
the first prepares to `None`, the second to `b"null"`.

Accepted media types are the JSON families the test generator selects, with one stricter rule
of Request Preparation: the string must not start or end with a space or a tab, because it
becomes a header value as it is. The rule is kept here on purpose (it is not imported from the
generator); a test compares both over a matrix of keys.

* `application/json`, with or without `; charset=utf-8`
* a concrete `type/subtype+json`, with or without `; charset=utf-8`

Type, subtype, parameter name and value are case-insensitive, spaces and tabs around `;` and
`=` are allowed, and the charset value may be quoted. Any other parameter or charset, a
wildcard, a non-JSON type or a malformed string is rejected. The accepted string is returned
unchanged: it is never trimmed, lower-cased or rewritten.
"""

from __future__ import annotations

import json

from app.services.openapi.models import Model
from app.services.request_preparation.models import RequestPreparationError
from app.services.test_generation.models import GeneratedTestCase

_PLAIN_JSON = "application/json"
_JSON_SUFFIX = "+json"
_TOKEN_CHARACTERS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789!#$%&'*+-.^_`|~")


class PreparedBody(Model):
    """The JSON bytes of a request body and the `Content-Type` value that describes them."""

    content: bytes
    content_type: str


def _prepare_body(case: GeneratedTestCase) -> PreparedBody | None:
    """The prepared body of `case`, or None when the case has no request body.

    The media type is checked first, then the value is serialized. The first failure raises
    RequestPreparationError with the case id; its message never contains the body value.
    A wrong argument type raises TypeError.
    """
    if not isinstance(case, GeneratedTestCase):
        raise TypeError("case must be a GeneratedTestCase")
    body = case.request_body
    if body is None:
        return None
    if not _is_supported_media_type(body.media_type):
        raise RequestPreparationError(
            "request_body_media_type_unsupported",
            "The request body media type is not a supported JSON media type.",
            case.case_id,
        )
    reason: str | None = None
    content = b""
    try:
        content = json.dumps(
            body.value,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8", errors="strict")
    except UnicodeEncodeError:
        reason = "it contains a character that cannot be encoded as UTF-8"
    except RecursionError:
        reason = "it is nested too deeply"
    except (ValueError, TypeError):
        reason = "it contains a number or value that JSON cannot represent"
    if reason is not None:
        # Raised outside the except blocks so that no exception holding the value is chained.
        raise RequestPreparationError(
            "request_body_not_serializable",
            f"The request body cannot be serialized as JSON: {reason}.",
            case.case_id,
        )
    return PreparedBody(content=content, content_type=body.media_type)


def _is_supported_media_type(media_type: str) -> bool:
    if media_type != media_type.strip(" \t"):
        return False
    essence, *parameters = media_type.split(";")
    stripped = essence.strip(" \t")
    essence = stripped.lower()
    if essence != _PLAIN_JSON and not (stripped.isascii() and _is_json_suffix_type(essence)):
        return False
    if not parameters:
        return True
    if len(parameters) != 1:
        return False
    name, separator, value = parameters[0].partition("=")
    if not separator or name.strip(" \t").lower() != "charset":
        return False
    value = value.strip(" \t")
    if len(value) >= 2 and value[0] == value[-1] == '"':
        value = value[1:-1]
    return value.lower() == "utf-8"


def _is_json_suffix_type(essence: str) -> bool:
    """True for a concrete `type/name+json` essence (already lower-cased)."""
    media_type, separator, subtype = essence.partition("/")
    return (
        bool(separator)
        and bool(media_type)
        and len(subtype) > len(_JSON_SUFFIX)
        and subtype.endswith(_JSON_SUFFIX)
        and media_type != "*"
        and subtype[: -len(_JSON_SUFFIX)] != "*"
        and set(media_type) <= _TOKEN_CHARACTERS
        and set(subtype) <= _TOKEN_CHARACTERS
    )
