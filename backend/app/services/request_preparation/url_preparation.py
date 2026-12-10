"""Internal URL preparation: base URL, path template and query string of one case.

Only path and query parameters are handled here. Header and cookie parameters of the
case are neither read nor prepared here; see header_cookie_preparation. Nothing here
validates a value against its schema: a generated negative case is sent as generated.
The case, the serialization and the base URL are never modified.
"""

from __future__ import annotations

import math
import re
import unicodedata
from decimal import Decimal
from typing import Any
from urllib.parse import quote, urlsplit

from app.services.openapi.models import ParameterLocation
from app.services.openapi.parameter_serialization import (
    EndpointParameterSerialization,
    ResolvedParameter,
    UnsupportedParameter,
    parameter_key,
)
from app.services.request_preparation.models import RequestPreparationError
from app.services.test_generation.models import GeneratedParameterValue, GeneratedTestCase

_METHODS = frozenset({"get", "put", "post", "delete", "options", "head", "patch", "trace"})
_PLACEHOLDER = re.compile(r"\{([^{}/]+)\}")
_BAD_TEMPLATE_CHARACTER = re.compile(r"[\x00-\x20\x7f-\U0010ffff?#\\]|%(?![0-9A-Fa-f]{2})")
# The resolved styles each location can be prepared with. Header and cookie styles are used
# by header_cookie_preparation, which shares `_metadata`.
_LOCATION_STYLES = {
    "path": frozenset({"simple", "label", "matrix"}),
    "query": frozenset({"form"}),
    "header": frozenset({"simple"}),
    "cookie": frozenset({"form"}),
}
# A placeholder name may hold any character except these: braces and "/" end or split the
# placeholder, "?", "#" and "\\" have a meaning in a URL, and no whitespace, control, format,
# surrogate, private-use or unassigned character is allowed (Unicode categories Z* and C*).
_NAME_FORBIDDEN = frozenset("{}/?#\\")
# The escapes that one level of percent-decoding turns into a dot or a path separator.
_PATH_ESCAPE = re.compile(r"%(?:2[eE]|2[fF]|5[cC])")
_PATH_ESCAPE_TEXT = {"2e": ".", "2f": "/", "5c": "/"}


def _prepare_url(case: GeneratedTestCase, serialization: EndpointParameterSerialization, base_url: str) -> str:
    """The final URL of `case`: base URL, substituted path, and query string.

    Checks run in this order and the first failure raises RequestPreparationError:
    method, endpoint identity, base URL, path template, each path and query parameter
    in case order, then path completeness. Wrong argument types raise TypeError. The path
    template check covers its syntax, its placeholder names, its fixed text and its fixed
    segments that are a dot segment.
    """
    if not isinstance(case, GeneratedTestCase):
        raise TypeError("case must be a GeneratedTestCase")
    if not isinstance(serialization, EndpointParameterSerialization):
        raise TypeError("serialization must be an EndpointParameterSerialization")
    if not isinstance(base_url, str):
        raise TypeError("base_url must be a str")

    if case.method not in _METHODS:
        raise _error("request_method_invalid", f"Method {case.method!r} is not an HTTP method this stage supports.", case)
    if (serialization.path, serialization.method) != (case.path, case.method):
        raise _error(
            "case_endpoint_mismatch",
            f"The parameter metadata is for {serialization.method.upper()} {serialization.path}, "
            f"not for {case.method.upper()} {case.path}.",
            case,
        )
    base = _checked_base_url(base_url, case)
    placeholders = _checked_template(case.path, case)

    path_values: dict[str, str] = {}
    query: list[str] = []
    seen: set[tuple[ParameterLocation, str]] = set()
    for item in case.parameters:
        if item.location not in ("path", "query"):
            continue
        key = parameter_key(item.location, item.name)
        if key in seen:
            raise _error(
                "case_parameter_duplicate",
                f"Parameter '{item.name}' in {item.location} appears twice in the case.",
                case,
                item,
            )
        seen.add(key)
        metadata = _metadata(item, serialization, case)
        text = _primitive_text(item, case)
        if item.location == "query":
            query.append(f"{_encode(item.name)}={_encode(text)}")
            continue
        if text == "":
            raise _error("path_parameter_empty", f"Path parameter '{item.name}' has an empty value.", case, item)
        encoded = _encode(text)
        if metadata.style == "label":
            path_values[item.name] = "." + encoded
        elif metadata.style == "matrix":
            path_values[item.name] = f";{_encode(item.name)}={encoded}"
        else:
            path_values[item.name] = encoded

    for name in placeholders:
        if name not in path_values:
            raise _error(
                "path_parameter_missing", f"The path has a placeholder '{{{name}}}' but the case has no such value.", case
            )
    for name in path_values:
        if name not in placeholders:
            raise _error(
                "path_parameter_unused",
                f"The case has a path parameter '{name}' but the path has no such placeholder.",
                case,
                location="path",
                name=name,
            )

    path = _PLACEHOLDER.sub(lambda match: path_values[match.group(1)], case.path)
    if _has_dot_segment(path):
        raise _error(
            "path_segment_unsafe", f"The prepared path {path!r} has a segment that is '.' or '..'.", case
        )
    return base + path + ("?" + "&".join(query) if query else "")


def _error(
    code: str,
    message: str,
    case: GeneratedTestCase,
    item: GeneratedParameterValue | None = None,
    *,
    location: ParameterLocation | None = None,
    name: str | None = None,
    resolver_code: str | None = None,
) -> RequestPreparationError:
    if item is not None:
        location, name = item.location, item.name
    return RequestPreparationError(code, message, case.case_id, location, name, resolver_code)


def _checked_base_url(base_url: str, case: GeneratedTestCase) -> str:
    """The base URL without its trailing slash, if it is acceptable."""

    def invalid(reason: str) -> RequestPreparationError:
        return _error("base_url_invalid", f"The base URL is not valid: {reason}.", case)

    if not base_url:
        raise invalid("it is empty")
    if not base_url.isascii():
        raise invalid("it contains non-ASCII characters")
    if any(ord(char) <= 0x20 or ord(char) == 0x7F for char in base_url):
        raise invalid("it contains whitespace or control characters")
    if "\\" in base_url:
        raise invalid("it contains a backslash")
    if "?" in base_url:
        raise invalid("it contains a query")
    if "#" in base_url:
        raise invalid("it contains a fragment")
    try:
        parts = urlsplit(base_url)
        parts.port  # noqa: B018 - raises ValueError for an invalid port
    except ValueError:
        raise invalid("its authority or port is malformed") from None
    if parts.scheme not in ("http", "https"):
        raise invalid("the scheme must be http or https")
    if not parts.hostname:
        raise invalid("it has no host")
    if "@" in parts.netloc:
        raise invalid("it contains user information")
    if parts.netloc.endswith(":"):
        raise invalid("its port is empty")
    return base_url[:-1] if base_url.endswith("/") else base_url


def _checked_template(template: str, case: GeneratedTestCase) -> tuple[str, ...]:
    """The placeholder names of a valid path template, in order of appearance."""

    def invalid(reason: str) -> RequestPreparationError:
        return _error("path_template_invalid", f"The path template {template!r} is not valid: {reason}.", case)

    if not template.startswith("/"):
        raise invalid("it must start with '/'")
    literal = _PLACEHOLDER.sub("", template)
    if "{" in literal or "}" in literal:
        raise invalid("it has a malformed placeholder")
    names = tuple(_PLACEHOLDER.findall(template))
    for name in names:
        if not _valid_placeholder_name(name):
            raise invalid(f"the placeholder name {name!r} is not valid")
    if _BAD_TEMPLATE_CHARACTER.search(literal):
        raise invalid("its fixed text has a character that would change the URL")
    # A placeholder stands for a value that is not a dot; the final path is checked again.
    if _has_dot_segment(_PLACEHOLDER.sub("{}", template)):
        raise _error(
            "path_segment_unsafe", f"The path template {template!r} has a segment that is '.' or '..'.", case
        )
    return names


def _valid_placeholder_name(name: str) -> bool:
    """True for a non-empty name without a forbidden character (see `_NAME_FORBIDDEN`)."""
    return bool(name) and not any(
        char in _NAME_FORBIDDEN or unicodedata.category(char)[0] in "ZC" for char in name
    )


def _has_dot_segment(path: str) -> bool:
    """True when one level of percent-decoding would show a '.' or '..' path segment.

    Only three escapes are read, in either case of the hex digits: %2E as a dot, and %2F
    and %5C as a path separator. The decoded text is split at every separator and no
    piece may be exactly '.' or '..'. Reading %5C as a separator is an API Sentinel
    restriction, not an HTTP rule: some servers and proxies treat a backslash as a slash.
    The decoding happens once and in one pass, so %252E or %252F stay as they are, and
    the URL itself is never decoded or changed. Fixed template text can hold such
    escapes; a substituted value always can, because "/" and "\\" are percent-encoded.
    """
    decoded = _PATH_ESCAPE.sub(lambda match: _PATH_ESCAPE_TEXT[match.group(0)[1:].lower()], path)
    return any(piece in (".", "..") for piece in decoded.split("/"))


def _metadata(item: GeneratedParameterValue, serialization: EndpointParameterSerialization, case: GeneratedTestCase) -> ResolvedParameter:
    entry = serialization.find(item.location, item.name)
    if entry is None:
        raise _error(
            "parameter_metadata_missing",
            f"No serialization metadata for parameter '{item.name}' in {item.location}.",
            case,
            item,
        )
    if isinstance(entry, UnsupportedParameter):
        raise _error(
            "parameter_serialization_unsupported",
            f"Parameter '{item.name}' in {item.location} cannot be serialized: {entry.message}",
            case,
            item,
            resolver_code=entry.code,
        )
    if entry.allow_reserved:
        raise _error(
            "parameter_allow_reserved_unsupported",
            f"Parameter '{item.name}' in {item.location} has allowReserved set, which is not supported.",
            case,
            item,
        )
    if entry.style not in _LOCATION_STYLES[item.location]:
        raise _error(
            "parameter_serialization_unsupported",
            f"Style {entry.style!r} cannot be used for a {item.location} parameter.",
            case,
            item,
        )
    return entry


def _primitive_text(item: GeneratedParameterValue, case: GeneratedTestCase) -> str:
    """The text of a primitive value, before percent-encoding."""
    value: Any = item.value
    text: str | None = None
    if isinstance(value, bool):
        text = "true" if value else "false"
    elif isinstance(value, int):
        try:
            text = str(value)
        except ValueError:
            text = None
    elif isinstance(value, float):
        if math.isfinite(value):
            text = repr(value)
            if "e" in text or "E" in text:
                text = format(Decimal(text), "f")
    elif isinstance(value, str):
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            return _invalid_value(item, case)
        text = value
    if text is None:
        return _invalid_value(item, case)
    return text


def _invalid_value(item: GeneratedParameterValue, case: GeneratedTestCase) -> str:
    raise _error(
        "parameter_value_invalid",
        f"The value of parameter '{item.name}' in {item.location} cannot be serialized as a primitive.",
        case,
        item,
    )


def _encode(text: str) -> str:
    """Percent-encode UTF-8 bytes; only A-Z a-z 0-9 - . _ ~ stay, hex digits are uppercase."""
    return quote(text, safe="")
