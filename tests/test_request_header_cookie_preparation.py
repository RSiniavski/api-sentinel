"""Request preparation: header and cookie parameters."""

from __future__ import annotations

from typing import Any

import pytest

from app.services.openapi import normalize_openapi_document
from app.services.openapi.parameter_serialization import (
    EndpointParameterSerialization,
    ResolvedParameter,
    UnsupportedParameter,
    resolve_parameter_serialization,
)
from app.services.request_preparation import RequestPreparationError
from app.services.request_preparation.header_cookie_preparation import (
    _prepare_cookies,
    _prepare_headers,
    _prepare_headers_and_cookies,
)
from app.services.request_preparation.url_preparation import _prepare_url
from app.services.test_generation import generate_test_suite
from app.services.test_generation.models import GeneratedParameterValue, GeneratedTestCase

DEFAULT_STYLE = {"header": "simple", "cookie": "form", "query": "form", "path": "simple"}


def make_case(params: list[tuple[str, str, Any]], path: str = "/items", method: str = "get") -> GeneratedTestCase:
    return GeneratedTestCase(
        case_id="case-1",
        category="positive",
        path=path,
        method=method,
        parameters=tuple(
            GeneratedParameterValue(name=name, location=location, value=value, provenance=())  # type: ignore[arg-type]
            for name, location, value in params
        ),
        request_body=None,
        security=None,
        response_expectations=(),
        provenance=(),
    )


def serialization_for(
    params: list[tuple[str, str, Any]],
    path: str = "/items",
    method: str = "get",
    styles: dict[str, str] | None = None,
    allow_reserved: bool = False,
) -> EndpointParameterSerialization:
    styles = styles or {}
    seen: dict[tuple[str, str], ResolvedParameter] = {}
    for name, location, _ in params:
        key = (location, name.lower() if location == "header" else name)
        seen.setdefault(
            key,
            ResolvedParameter(
                name=name,
                location=location,  # type: ignore[arg-type]
                style=styles.get(name, DEFAULT_STYLE[location]),  # type: ignore[arg-type]
                explode=False,
                allow_reserved=allow_reserved,
            ),
        )
    return EndpointParameterSerialization(path=path, method=method, parameters=tuple(seen.values()))


def both(params: list[tuple[str, str, Any]]) -> tuple[Any, Any]:
    return _prepare_headers_and_cookies(make_case(params), serialization_for(params))


def headers(params: list[tuple[str, str, Any]]) -> tuple[tuple[str, str], ...]:
    return _prepare_headers(make_case(params), serialization_for(params))


def cookies(params: list[tuple[str, str, Any]]) -> tuple[tuple[str, str], ...]:
    return _prepare_cookies(make_case(params), serialization_for(params))


def error_of(call: Any) -> RequestPreparationError:
    with pytest.raises(RequestPreparationError) as caught:
        call()
    return caught.value


def header_error(name: str, value: Any = "v") -> RequestPreparationError:
    return error_of(lambda: headers([(name, "header", value)]))


def cookie_error(name: str, value: Any = "v") -> RequestPreparationError:
    return error_of(lambda: cookies([(name, "cookie", value)]))


# 1. Valid headers, order and spelling --------------------------------------------------------


def test_valid_headers_keep_case_order_and_spelling() -> None:
    params = [("X-Trace", "header", "t1"), ("x-lower", "header", "l"), ("X-UPPER", "header", "U"), ("ETag", "header", "e")]

    assert headers(params) == (("X-Trace", "t1"), ("x-lower", "l"), ("X-UPPER", "U"), ("ETag", "e"))


def test_only_header_parameters_are_read_and_other_locations_are_ignored() -> None:
    params = [
        ("id", "path", None),
        ("q", "query", [1]),
        ("X-A", "header", "a"),
        ("sid", "cookie", "c"),
        ("X-B", "header", 2),
    ]
    case = make_case(params)
    serialization = serialization_for([("X-A", "header", ""), ("X-B", "header", ""), ("sid", "cookie", "")])

    assert _prepare_headers(case, serialization) == (("X-A", "a"), ("X-B", "2"))
    assert _prepare_cookies(case, serialization) == (("sid", "c"),)


def test_no_header_or_cookie_parameters_give_empty_tuples() -> None:
    assert both([]) == ((), ())
    assert both([("q", "query", 1)]) == ((), ())


def test_the_results_are_tuples_of_string_pairs() -> None:
    result_headers, result_cookies = both([("X-A", "header", 1), ("sid", "cookie", True)])

    assert result_headers == (("X-A", "1"),) and result_cookies == (("sid", "true"),)
    assert type(result_headers) is tuple and type(result_headers[0]) is tuple
    assert type(result_cookies) is tuple and type(result_cookies[0]) is tuple


# 2. Header names -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    ["X-Trace", "a", "A1", "x_y", "X.Y", "ETag", "0", "!#$%&'*+-.^_`|~", "x-" + "a" * 300, "Ab-Cd_ef.Gh~1"],
)
def test_a_header_name_made_of_token_characters_is_accepted(name: str) -> None:
    assert headers([(name, "header", "v")]) == ((name, "v"),)


@pytest.mark.parametrize(
    "name",
    [
        "", " ", "a b", " a", "a ", "a\tb", "a\r\nb", "a\nb", "a\x00", "a\x7f", "a:b", "a/b", "a(b)", "a)b", "a,b",
        "a;b", "a=b", 'a"b', "a@b", "a[b]", "a]b", "a{b}", "a<b>", "a?b", "a\\b", "é", "Ünï", "日本", "😀", "a b",
        "X-Trace:", "X-Trace\r\nX-Evil",
    ],
)  # fmt: skip
def test_a_header_name_with_a_non_token_character_is_rejected(name: str) -> None:
    error = header_error(name)

    assert (error.code, error.location, error.name, error.case_id) == ("header_name_invalid", "header", name, "case-1")


# 3. Header values ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    ["", "v", "a b", "a\tb", "a  b", "a \t b", "é", "日本語", "😀", "a b", " lead", "trail ", " ", "a​b", "x" * 5000],
)  # fmt: skip
def test_permitted_header_values_are_preserved_exactly(value: str) -> None:
    assert headers([("X-A", "header", value)]) == (("X-A", value),)


@pytest.mark.parametrize(
    ("value", "text"),
    [(1, "1"), (-7, "-7"), (True, "true"), (False, "false"), (2.5, "2.5"), (1e-07, "0.0000001"), (-0.0, "-0.0"), (1e16, "10000000000000000")],
)
def test_header_values_use_the_primitive_conversion_of_the_url_preparation(value: Any, text: str) -> None:
    assert headers([("X-A", "header", value)]) == (("X-A", text),)


@pytest.mark.parametrize("code", [c for c in range(0x00, 0x20) if c != 0x09] + [0x7F] + list(range(0x80, 0xA0)))
def test_every_c0_control_except_htab_del_and_every_c1_control_is_rejected(code: int) -> None:
    for value in (chr(code), f"a{chr(code)}b", f"a{chr(code)}", f"{chr(code)}a"):
        error = header_error("X-A", value)

        assert (error.code, error.location, error.name) == ("header_value_invalid", "header", "X-A")
        assert f"U+{code:04X}" in error.message


@pytest.mark.parametrize(
    "value",
    ["a\r\nX-Evil: 1", "a\rb", "a\nb", "\r\n", "a\r\n b", "v\r", "v\n", "\nv", "a\x00b"],
)
def test_cr_lf_and_nul_cannot_be_smuggled_into_a_header_value(value: str) -> None:
    assert header_error("X-A", value).code == "header_value_invalid"


@pytest.mark.parametrize("value", [" ", "\t", "  ", " \t", " v", "v ", "\tv", "v\t", " v ", "\tv\t", "  v", "v  "])
def test_leading_or_trailing_space_or_htab_is_rejected_and_never_trimmed(value: str) -> None:
    error = header_error("X-A", value)

    assert (error.code, error.name) == ("header_value_invalid", "X-A")
    assert "whitespace" in error.message


# 4. Duplicate headers ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("first", "second"),
    [("X-Trace", "x-trace"), ("X-Trace", "X-TRACE"), ("a", "A"), ("X-Trace", "X-Trace"), ("ETag", "eTAG")],
)
def test_headers_that_differ_only_in_case_are_duplicates(first: str, second: str) -> None:
    error = error_of(lambda: headers([(first, "header", "1"), (second, "header", "2")]))

    assert (error.code, error.location, error.name) == ("case_parameter_duplicate", "header", second)


def test_the_same_name_in_header_and_cookie_is_not_a_duplicate() -> None:
    assert both([("sid", "header", "h"), ("sid", "cookie", "c")]) == ((("sid", "h"),), (("sid", "c"),))


# 5. Managed and transport headers ------------------------------------------------------------


def _variants(name: str) -> list[str]:
    mixed = "".join(char.upper() if index % 2 else char.lower() for index, char in enumerate(name))
    return sorted({name, name.upper(), name.lower(), name.title(), mixed})


@pytest.mark.parametrize("name", [variant for base in ("Accept", "Content-Type", "Authorization", "Cookie") for variant in _variants(base)])
def test_a_managed_header_is_a_conflict_in_any_case(name: str) -> None:
    error = header_error(name)

    assert (error.code, error.location, error.name) == ("header_conflict", "header", name)


@pytest.mark.parametrize(
    "name",
    [
        variant
        for base in ("Host", "Content-Length", "Transfer-Encoding", "Connection", "Keep-Alive", "Proxy-Connection", "Upgrade", "TE")
        for variant in _variants(base)
    ],
)
def test_a_transport_controlled_header_is_forbidden_in_any_case(name: str) -> None:
    error = header_error(name)

    assert (error.code, error.location, error.name) == ("header_forbidden", "header", name)


@pytest.mark.parametrize(
    "name",
    ["Accept-Language", "Accept-Encoding", "X-Accept", "Content-Type-Options", "Content-Encoding", "Content-Language", "Hosts",
     "X-Host", "Te-X", "Connection-Id", "Upgrade-Insecure-Requests", "Authorization-Id", "Cookies", "X-Cookie", "Proxy-Authorization"],
)  # fmt: skip
def test_similar_looking_headers_are_not_restricted(name: str) -> None:
    assert headers([(name, "header", "v")]) == ((name, "v"),)


def test_a_restricted_header_is_reported_before_its_metadata_or_value() -> None:
    case = make_case([("accept", "header", None)])

    assert error_of(lambda: _prepare_headers(case, serialization_for([]))).code == "header_conflict"
    case = make_case([("HOST", "header", [1])])
    assert error_of(lambda: _prepare_headers(case, serialization_for([]))).code == "header_forbidden"


def test_a_name_with_a_space_is_a_bad_name_not_a_restricted_header() -> None:
    assert header_error("Accept ").code == "header_name_invalid"
    assert header_error("Host\t").code == "header_name_invalid"


# 6. Cookies: valid, order --------------------------------------------------------------------


def test_valid_cookies_keep_case_order_and_names() -> None:
    params = [("sid", "cookie", "abc123"), ("Theme", "cookie", "dark"), ("a_b-c.d", "cookie", "x=y"), ("Flag", "cookie", True)]

    assert cookies(params) == (("sid", "abc123"), ("Theme", "dark"), ("a_b-c.d", "x=y"), ("Flag", "true"))


@pytest.mark.parametrize(
    ("value", "text"),
    [(1, "1"), (-7, "-7"), (True, "true"), (False, "false"), (2.5, "2.5"), (-1.5, "-1.5"), (1e-07, "0.0000001"), (1e16, "10000000000000000")],
)
def test_cookie_values_use_the_primitive_conversion_of_the_url_preparation(value: Any, text: str) -> None:
    assert cookies([("c", "cookie", value)]) == (("c", text),)


# 7. Cookie names -----------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["sid", "SID", "a", "A1", "x_y", "x-y", "x.y", "!#$&'*+-.^_`|~", "a" * 300, "%", "a%b"])
def test_a_cookie_name_made_of_token_characters_is_accepted(name: str) -> None:
    assert cookies([(name, "cookie", "v")]) == ((name, "v"),)


@pytest.mark.parametrize(
    "name",
    ["", " ", "a b", " a", "a ", "a\tb", "a\r\nb", "a\x00", "a\x7f", "a=b", "a;b", "a,b", 'a"b', "a(b)", "a/b", "a@b", "a:b", "a[b]",
     "a{b}", "a<b>", "a?b", "a\\b", "é", "日本", "😀", "a b"],
)  # fmt: skip
def test_a_cookie_name_with_a_non_token_character_is_rejected(name: str) -> None:
    error = cookie_error(name)

    assert (error.code, error.location, error.name) == ("cookie_name_invalid", "cookie", name)


# 8. Cookie values ----------------------------------------------------------------------------

_COOKIE_OCTETS = [chr(c) for c in [0x21, *range(0x23, 0x2C), *range(0x2D, 0x3B), *range(0x3C, 0x5C), *range(0x5D, 0x7F)]]


def test_the_allowed_set_is_exactly_the_rfc_cookie_octets_without_the_percent_sign() -> None:
    assert len(_COOKIE_OCTETS) == 90 and "%" in _COOKIE_OCTETS
    for char in (c for c in _COOKIE_OCTETS if c != "%"):
        assert cookies([("c", "cookie", char)]) == (("c", char),), repr(char)
        assert cookies([("c", "cookie", f"a{char}b")]) == (("c", f"a{char}b"),), repr(char)
    assert cookies([("c", "cookie", "".join(c for c in _COOKIE_OCTETS if c != "%"))])


@pytest.mark.parametrize("value", ["", "v", "abc123", "a=b", "a=b=c", "!#$&'()*+-./:<=>?@[]^_`{|}~", "A" * 4000, "0", "-", "."])
def test_empty_and_ordinary_cookie_values_are_preserved_exactly(value: str) -> None:
    assert cookies([("c", "cookie", value)]) == (("c", value),)


@pytest.mark.parametrize(
    "value",
    [
        " ", "a b", " a", "a ", "\t", "a\tb", "\r", "\n", "a\r\nb", "\x00", "\x01", "\x1f", "\x7f", "a\x7fb", "\x80", "\x85", "\x9f",
        "é", "日本", "😀", "a b", " ", "a​b",
        '"', 'a"b', '"a"', ",", "a,b", ";", "a;b", "a=b; Path=/", "\\", "a\\b",
    ],
)  # fmt: skip
def test_a_cookie_value_with_a_prohibited_character_is_rejected(value: str) -> None:
    error = cookie_error("c", value)

    assert (error.code, error.location, error.name) == ("cookie_value_invalid", "cookie", "c")


@pytest.mark.parametrize("code", [c for c in range(0x00, 0x21)] + [0x7F] + list(range(0x80, 0xA0)))
def test_every_control_and_the_space_is_rejected_in_a_cookie_value(code: int) -> None:
    assert cookie_error("c", f"a{chr(code)}b").code == "cookie_value_invalid"


@pytest.mark.parametrize("value", ["%", "100%", "%41", "a%20b", "%%", "a%", "%zz", "%2F"])
def test_a_percent_sign_is_rejected_as_ambiguous_by_api_sentinel_policy(value: str) -> None:
    error = cookie_error("c", value)

    assert (error.code, error.location, error.name) == ("cookie_value_ambiguous", "cookie", "c")
    assert "percent-decode" in error.message


@pytest.mark.parametrize("value", ["a b%", "%\"", "é%", "%;", "%\\", "\t%", "%\x00"])
def test_another_prohibited_character_is_reported_before_the_percent_sign(value: str) -> None:
    assert cookie_error("c", value).code == "cookie_value_invalid"


def test_a_percent_sign_in_a_header_value_is_not_restricted() -> None:
    assert headers([("X-A", "header", "100%25 %zz")]) == (("X-A", "100%25 %zz"),)


def test_cookie_values_are_never_encoded_quoted_or_trimmed() -> None:
    assert cookies([("c", "cookie", "a+b/c=d~")]) == (("c", "a+b/c=d~"),)
    assert cookies([("c", "cookie", "")]) == (("c", ""),)


# 9. Cookie duplicates ------------------------------------------------------------------------


def test_cookie_names_are_compared_case_sensitively() -> None:
    assert cookies([("sid", "cookie", "1"), ("SID", "cookie", "2"), ("Sid", "cookie", "3")]) == (
        ("sid", "1"),
        ("SID", "2"),
        ("Sid", "3"),
    )


def test_the_same_cookie_name_twice_is_a_duplicate() -> None:
    error = error_of(lambda: cookies([("sid", "cookie", "1"), ("sid", "cookie", "2")]))

    assert (error.code, error.location, error.name) == ("case_parameter_duplicate", "cookie", "sid")


# 10. Metadata --------------------------------------------------------------------------------


@pytest.mark.parametrize("location", ["header", "cookie"])
def test_a_parameter_without_metadata_fails(location: str) -> None:
    case = make_case([("p", location, "v")])
    prepare = _prepare_headers if location == "header" else _prepare_cookies
    error = error_of(lambda: prepare(case, serialization_for([])))

    assert (error.code, error.location, error.name) == ("parameter_metadata_missing", location, "p")


def test_metadata_for_another_location_does_not_count() -> None:
    case = make_case([("p", "header", "v")])
    other = serialization_for([("p", "cookie", "x"), ("p", "query", "x")])

    assert error_of(lambda: _prepare_headers(case, other)).code == "parameter_metadata_missing"


def test_header_metadata_is_found_case_insensitively_and_the_spelling_of_the_case_is_kept() -> None:
    case = make_case([("X-Trace", "header", "v")])
    serialization = serialization_for([("x-TRACE", "header", "")])

    assert _prepare_headers(case, serialization) == (("X-Trace", "v"),)


def test_cookie_metadata_is_found_by_the_exact_name_only() -> None:
    case = make_case([("SID", "cookie", "v")])
    serialization = serialization_for([("sid", "cookie", "")])

    assert error_of(lambda: _prepare_cookies(case, serialization)).code == "parameter_metadata_missing"


@pytest.mark.parametrize("location", ["header", "cookie"])
@pytest.mark.parametrize(
    "issue", ["parameter_style_invalid", "parameter_allow_reserved_not_applicable", "parameter_schema_unsupported", "parameter_content_unsupported"]
)
def test_an_unsupported_parameter_fails_and_keeps_the_resolver_code(location: str, issue: str) -> None:
    case = make_case([("p", location, "v")])
    unsupported = UnsupportedParameter(name="p", location=location, code=issue, message="the reason")  # type: ignore[arg-type]
    serialization = EndpointParameterSerialization(path="/items", method="get", unsupported=(unsupported,))
    prepare = _prepare_headers if location == "header" else _prepare_cookies
    error = error_of(lambda: prepare(case, serialization))

    assert (error.code, error.resolver_code, error.location, error.name) == (
        "parameter_serialization_unsupported",
        issue,
        location,
        "p",
    )
    assert "the reason" in error.message


def test_a_resolved_style_that_does_not_fit_the_location_is_unsupported() -> None:
    for location, wrong in (("header", "form"), ("header", "matrix"), ("cookie", "simple"), ("cookie", "label")):
        params = [("p", location, "v")]
        case, serialization = make_case(params), serialization_for(params, styles={"p": wrong})
        prepare = _prepare_headers if location == "header" else _prepare_cookies

        assert error_of(lambda: prepare(case, serialization)).code == "parameter_serialization_unsupported", (location, wrong)


# 11. Unsupported values and allowReserved ----------------------------------------------------


@pytest.mark.parametrize("value", [None, [], [1], {}, {"a": 1}, float("nan"), float("inf"), float("-inf"), "\ud800", "a\udfffb"])
@pytest.mark.parametrize("location", ["header", "cookie"])
def test_an_unsupported_value_is_rejected(value: Any, location: str) -> None:
    params = [("p", location, value)]
    case, serialization = make_case(params), serialization_for(params)
    prepare = _prepare_headers if location == "header" else _prepare_cookies
    error = error_of(lambda: prepare(case, serialization))

    assert (error.code, error.location, error.name) == ("parameter_value_invalid", location, "p")


@pytest.mark.parametrize("location", ["header", "cookie"])
def test_allow_reserved_true_fails_closed(location: str) -> None:
    params = [("p", location, "plain")]
    case = make_case(params)
    prepare = _prepare_headers if location == "header" else _prepare_cookies
    error = error_of(lambda: prepare(case, serialization_for(params, allow_reserved=True)))

    assert (error.code, error.location, error.name) == ("parameter_allow_reserved_unsupported", location, "p")
    assert prepare(case, serialization_for(params, allow_reserved=False)) == (("p", "plain"),)


def test_allow_reserved_on_a_parameter_that_is_not_in_the_case_is_ignored() -> None:
    serialization = serialization_for([("p", "header", ""), ("c", "cookie", "")], allow_reserved=True)

    assert _prepare_headers_and_cookies(make_case([]), serialization) == ((), ())


def test_values_are_not_checked_against_any_schema() -> None:
    assert both([("X-Count", "header", "wrong-type"), ("n", "cookie", -999)]) == ((("X-Count", "wrong-type"),), (("n", "-999"),))


# 12. Identity and argument types -------------------------------------------------------------


@pytest.mark.parametrize(
    ("serial_path", "serial_method"),
    [("/other", "get"), ("/items", "post"), ("/items/", "get"), ("/Items", "get")],
)
def test_the_serialization_must_belong_to_the_case_endpoint(serial_path: str, serial_method: str) -> None:
    params = [("X-A", "header", "v"), ("c", "cookie", "v")]
    case = make_case(params)
    serialization = serialization_for(params, path=serial_path, method=serial_method)

    for prepare in (_prepare_headers, _prepare_cookies, _prepare_headers_and_cookies):
        assert error_of(lambda prepare=prepare: prepare(case, serialization)).code == "case_endpoint_mismatch"


def test_wrong_argument_types_raise_a_type_error() -> None:
    case, serialization = make_case([]), serialization_for([])

    for prepare in (_prepare_headers, _prepare_cookies, _prepare_headers_and_cookies):
        with pytest.raises(TypeError):
            prepare({}, serialization)  # type: ignore[arg-type]
        with pytest.raises(TypeError):
            prepare(case, {})  # type: ignore[arg-type]


# 13. Order of checks, atomicity, immutability, determinism -----------------------------------


def test_the_header_checks_run_in_the_documented_order() -> None:
    def code(params: list[tuple[str, str, Any]], metadata: list[tuple[str, str, Any]] | None = None) -> str:
        case = make_case(params)
        serialization = serialization_for(params if metadata is None else metadata)
        return error_of(lambda: _prepare_headers(case, serialization)).code

    assert code([("Accept ", "header", None)]) == "header_name_invalid"
    assert code([("Accept", "header", None), ("Accept", "header", None)]) == "header_conflict"
    assert code([("X-A", "header", "1"), ("x-a", "header", None)]) == "case_parameter_duplicate"
    assert code([("X-A", "header", None)], metadata=[]) == "parameter_metadata_missing"
    assert code([("X-A", "header", None)]) == "parameter_value_invalid"
    assert code([("X-A", "header", " ")]) == "header_value_invalid"


def test_the_cookie_checks_run_in_the_documented_order() -> None:
    def code(params: list[tuple[str, str, Any]], metadata: list[tuple[str, str, Any]] | None = None) -> str:
        case = make_case(params)
        serialization = serialization_for(params if metadata is None else metadata)
        return error_of(lambda: _prepare_cookies(case, serialization)).code

    assert code([("a b", "cookie", None)]) == "cookie_name_invalid"
    assert code([("a", "cookie", "1"), ("a", "cookie", None)]) == "case_parameter_duplicate"
    assert code([("a", "cookie", None)], metadata=[]) == "parameter_metadata_missing"
    assert code([("a", "cookie", None)]) == "parameter_value_invalid"
    assert code([("a", "cookie", "a b")]) == "cookie_value_invalid"
    assert code([("a", "cookie", "%")]) == "cookie_value_ambiguous"


def test_the_first_bad_parameter_in_case_order_is_reported() -> None:
    params = [("X-A", "header", "ok"), ("X-B", "header", " bad"), ("X-C", "header", None)]

    assert error_of(lambda: headers(params)).name == "X-B"


def test_headers_are_prepared_before_cookies_and_nothing_is_returned_on_failure() -> None:
    params = [("c", "cookie", "a b"), ("X-A", "header", "\n"), ("X-B", "header", "ok")]
    case, serialization = make_case(params), serialization_for(params)

    error = error_of(lambda: _prepare_headers_and_cookies(case, serialization))
    assert (error.code, error.location) == ("header_value_invalid", "header")

    only_cookie = [("X-B", "header", "ok"), ("c", "cookie", "a b")]
    error = error_of(lambda: _prepare_headers_and_cookies(make_case(only_cookie), serialization_for(only_cookie)))
    assert (error.code, error.location) == ("cookie_value_invalid", "cookie")


def test_inputs_are_not_modified_and_repeated_calls_are_equal() -> None:
    params = [("X-B", "header", "é"), ("X-A", "header", 1.5), ("z", "cookie", "1"), ("a", "cookie", False)]
    case, serialization = make_case(params), serialization_for(params)
    before = (case.model_dump_json(), serialization.model_dump_json())

    first = _prepare_headers_and_cookies(case, serialization)
    second = _prepare_headers_and_cookies(case, serialization)

    assert first == second == ((("X-B", "é"), ("X-A", "1.5")), (("z", "1"), ("a", "false")))
    assert (case.model_dump_json(), serialization.model_dump_json()) == before


def test_a_failed_preparation_changes_nothing() -> None:
    params = [("X-A", "header", "bad value "), ("c", "cookie", "ok")]
    case, serialization = make_case(params), serialization_for(params)
    before = case.model_dump_json()

    assert error_of(lambda: _prepare_headers_and_cookies(case, serialization)).code == "header_value_invalid"
    assert case.model_dump_json() == before


# 14. Real normalizer, generator and resolver -------------------------------------------------


def _document() -> dict[str, Any]:
    return {
        "openapi": "3.1.0",
        "info": {"title": "T", "version": "1"},
        "paths": {
            "/items": {
                "get": {
                    "parameters": [
                        {"name": "X-Trace", "in": "header", "required": True, "schema": {"type": "string", "enum": ["é ü"]}},
                        {"name": "X-Count", "in": "header", "schema": {"type": "integer", "minimum": 1, "maximum": 3}},
                        {"name": "X-Flag", "in": "header", "schema": {"type": "boolean"}},
                        {"name": "Accept", "in": "header", "schema": {"type": "string"}},
                        {"name": "X-Form", "in": "header", "style": "form", "schema": {"type": "string"}},
                        {"name": "sid", "in": "cookie", "required": True, "schema": {"type": "string", "enum": ["abc", "d.e-f"]}},
                        {"name": "ratio", "in": "cookie", "schema": {"type": "number", "minimum": 0.5, "maximum": 1.5}},
                        {"name": "bad", "in": "cookie", "schema": {"type": "string", "enum": ["a;b", "a b", "a%20b"]}},
                        {"name": "reserved", "in": "cookie", "allowReserved": True, "schema": {"type": "string"}},
                        {"name": "limit", "in": "query", "schema": {"type": "integer"}},
                    ],
                    "responses": {"200": {"description": "ok"}},
                }
            }
        },
    }


def test_every_generated_case_prepares_or_fails_with_a_stable_code_and_nothing_is_dropped() -> None:
    result = normalize_openapi_document(_document())
    suite = generate_test_suite(result)
    serialization = resolve_parameter_serialization(result.api, result.api.endpoints[0])
    assert suite.cases
    assert "Accept" not in {p.name for case in suite.cases for p in case.parameters}  # skipped by the generator
    seen_codes: set[str] = set()
    prepared = 0

    for case in suite.cases:
        expected_headers = [p for p in case.parameters if p.location == "header"]
        expected_cookies = [p for p in case.parameters if p.location == "cookie"]
        try:
            result_headers, result_cookies = _prepare_headers_and_cookies(case, serialization)
        except RequestPreparationError as error:
            seen_codes.add(error.code)
            assert error.case_id == case.case_id
            assert error.name in {p.name for p in case.parameters}
            continue
        prepared += 1
        assert [name for name, _ in result_headers] == [p.name for p in expected_headers]
        assert [name for name, _ in result_cookies] == [p.name for p in expected_cookies]
        assert len(result_headers) == len(expected_headers) and len(result_cookies) == len(expected_cookies)

    assert prepared
    assert seen_codes == {"parameter_serialization_unsupported", "cookie_value_invalid"}


def test_the_integration_values_and_errors_are_exact() -> None:
    result = normalize_openapi_document(_document())
    suite = generate_test_suite(result)
    serialization = resolve_parameter_serialization(result.api, result.api.endpoints[0])
    outcomes: dict[tuple[str, str], str] = {}
    unicode_seen = False

    for case in suite.cases:
        for item in case.parameters:
            if item.location not in ("header", "cookie"):
                continue
            try:
                (_prepare_headers if item.location == "header" else _prepare_cookies)(case, serialization)
            except RequestPreparationError as error:
                if error.name == item.name:
                    outcomes[(item.location, item.name)] = f"{error.code}/{error.resolver_code}"
        try:
            prepared_headers = _prepare_headers(case, serialization)
        except RequestPreparationError:
            continue
        if ("X-Trace", "é ü") in prepared_headers:
            unicode_seen = True  # a non-ASCII header value is returned as Unicode text, unchanged

    assert unicode_seen
    assert outcomes[("header", "X-Form")] == "parameter_serialization_unsupported/parameter_style_invalid"
    assert outcomes[("cookie", "reserved")] == (
        "parameter_serialization_unsupported/parameter_allow_reserved_not_applicable"
    )
    assert outcomes[("cookie", "bad")] == "cookie_value_invalid/None"


# 15. The URL preparation and the package API are unchanged -----------------------------------


def test_the_url_preparation_still_ignores_header_and_cookie_parameters() -> None:
    params = [("X-A", "header", None), ("c", "cookie", ["x"]), ("q", "query", 1), ("Accept", "header", " bad\n")]
    case = make_case(params)
    serialization = serialization_for([("q", "query", "")])

    assert _prepare_url(case, serialization, "https://h") == "https://h/items?q=1"


def test_header_and_cookie_preparation_ignore_path_and_query_parameters() -> None:
    params = [("id", "path", None), ("q", "query", {}), ("X-A", "header", "a")]
    case = make_case(params, path="/items/{id}")
    serialization = serialization_for([("X-A", "header", "")], path="/items/{id}")

    assert _prepare_headers_and_cookies(case, serialization) == ((("X-A", "a"),), ())


def test_the_package_still_exports_only_the_model_and_the_error() -> None:
    import app.services.request_preparation as package

    assert sorted(package.__all__) == ["PreparedRequest", "RequestPreparationError"]
    assert not hasattr(package, "_prepare_headers_and_cookies")
