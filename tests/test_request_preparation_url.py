"""Request preparation, first slice: models, base URL, path template, path and query."""

from __future__ import annotations

import copy
from typing import Any

import pytest
from pydantic import ValidationError

from app.services.openapi import normalize_openapi_document
from app.services.openapi.parameter_serialization import (
    EndpointParameterSerialization,
    ResolvedParameter,
    UnsupportedParameter,
    resolve_parameter_serialization,
)
from app.services.request_preparation import PreparedRequest, RequestPreparationError
from app.services.request_preparation.url_preparation import _prepare_url
from app.services.test_generation import generate_test_suite
from app.services.test_generation.models import GeneratedParameterValue, GeneratedTestCase

BASE = "https://api.example.com"


def make_case(path: str, params: list[tuple[str, str, Any]], method: str = "get") -> GeneratedTestCase:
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


def make_serialization(
    path: str,
    params: list[tuple[str, str, str]],
    method: str = "get",
    allow_reserved: bool = False,
    unsupported: tuple[UnsupportedParameter, ...] = (),
) -> EndpointParameterSerialization:
    return EndpointParameterSerialization(
        path=path,
        method=method,
        parameters=tuple(
            ResolvedParameter(name=name, location=location, style=style, explode=False, allow_reserved=allow_reserved)  # type: ignore[arg-type]
            for name, location, style in params
        ),
        unsupported=unsupported,
    )


def url(
    path: str = "/items",
    params: list[tuple[str, str, Any]] | None = None,
    styles: dict[str, str] | None = None,
    base: str = BASE,
) -> str:
    """Prepare a URL; every parameter gets its default style unless `styles` says otherwise."""
    params = params or []
    styles = styles or {}
    metadata = [
        (name, location, styles.get(name, "form" if location == "query" else "simple"))
        for name, location, _ in params
    ]
    return _prepare_url(make_case(path, params), make_serialization(path, metadata), base)


def code_of(call: Any) -> RequestPreparationError:
    with pytest.raises(RequestPreparationError) as caught:
        call()
    return caught.value


def fails(path: str = "/items", params: list[tuple[str, str, Any]] | None = None, **kwargs: Any) -> RequestPreparationError:
    return code_of(lambda: url(path, params, **kwargs))


# 1. Models and the error -------------------------------------------------------------------


def make_request(**overrides: Any) -> PreparedRequest:
    fields: dict[str, Any] = dict(method="GET", url="https://h/x", headers=(("A", "b"),), cookies=(("c", "d"),), body=b"{}")
    fields.update(overrides)
    return PreparedRequest(**fields)


def test_a_prepared_request_holds_exactly_the_approved_fields() -> None:
    request = make_request()

    assert list(PreparedRequest.model_fields) == ["method", "url", "headers", "cookies", "body"]
    assert (request.method, request.url, request.headers, request.cookies, request.body) == (
        "GET",
        "https://h/x",
        (("A", "b"),),
        (("c", "d"),),
        b"{}",
    )
    assert make_request(body=None).body is None


def test_every_prepared_request_field_is_required() -> None:
    for name in PreparedRequest.model_fields:
        assert PreparedRequest.model_fields[name].is_required()
        fields = dict(method="GET", url="u", headers=(), cookies=(), body=None)
        del fields[name]
        with pytest.raises(ValidationError):
            PreparedRequest(**fields)  # type: ignore[arg-type]


def test_a_prepared_request_is_frozen_and_strict() -> None:
    request = make_request()

    with pytest.raises(ValidationError):
        request.url = "https://other"  # type: ignore[misc]
    with pytest.raises(ValidationError):
        make_request(extra=1)
    for field, bad in (
        ("method", 1),
        ("url", b"u"),
        ("headers", [("A", "b")]),
        ("headers", (("A", 1),)),
        ("cookies", (("c",),)),
        ("body", "text"),
        ("body", bytearray(b"x")),
    ):
        with pytest.raises(ValidationError):
            make_request(**{field: bad})
    assert isinstance(request.headers, tuple) and isinstance(request.cookies, tuple)


def test_the_error_carries_the_approved_fields() -> None:
    error = RequestPreparationError("some_code", "text", "case-9", "query", "q", "parameter_style_invalid")

    assert (error.code, error.message, error.case_id) == ("some_code", "text", "case-9")
    assert (error.location, error.name, error.resolver_code) == ("query", "q", "parameter_style_invalid")
    assert str(error) == "text"
    minimal = RequestPreparationError("c", "m", "id")
    assert (minimal.location, minimal.name, minimal.resolver_code) == (None, None, None)


def test_the_package_exports_only_the_model_and_the_error() -> None:
    import app.services.request_preparation as package

    assert sorted(package.__all__) == ["PreparedRequest", "RequestPreparationError"]
    assert not hasattr(package, "_prepare_url") and not hasattr(package, "prepare_url")


# 2. Argument types, method and endpoint identity -------------------------------------------


def test_wrong_argument_types_raise_a_type_error() -> None:
    case, serialization = make_case("/items", []), make_serialization("/items", [])

    with pytest.raises(TypeError):
        _prepare_url({}, serialization, BASE)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        _prepare_url(case, {}, BASE)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        _prepare_url(case, serialization, None)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        _prepare_url(case, serialization, b"https://h")  # type: ignore[arg-type]


@pytest.mark.parametrize("method", ["get", "put", "post", "delete", "options", "head", "patch", "trace"])
def test_each_approved_method_is_accepted(method: str) -> None:
    assert _prepare_url(make_case("/items", [], method), make_serialization("/items", [], method), BASE) == BASE + "/items"


@pytest.mark.parametrize("method", ["GET", "Get", "connect", "", "brew", " get"])
def test_any_other_method_is_invalid(method: str) -> None:
    error = code_of(lambda: _prepare_url(make_case("/items", [], method), make_serialization("/items", [], method), BASE))

    assert (error.code, error.case_id) == ("request_method_invalid", "case-1")


@pytest.mark.parametrize(
    ("case_path", "case_method", "serial_path", "serial_method"),
    [
        ("/items", "get", "/other", "get"),
        ("/items", "get", "/items", "post"),
        ("/items", "get", "/items/", "get"),
        ("/Items", "get", "/items", "get"),
        ("/items/{id}", "get", "/items/{ID}", "get"),
    ],
)
def test_the_serialization_must_match_the_case_exactly(
    case_path: str, case_method: str, serial_path: str, serial_method: str
) -> None:
    error = code_of(
        lambda: _prepare_url(
            make_case(case_path, [], case_method), make_serialization(serial_path, [], serial_method), BASE
        )
    )

    assert error.code == "case_endpoint_mismatch"


def test_an_exact_identity_match_is_accepted() -> None:
    assert url("/items/{id}", [("id", "path", 1)]) == BASE + "/items/1"


# 3. Base URL -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("base", "expected"),
    [
        ("https://api.example.com", "https://api.example.com/items"),
        ("https://api.example.com/", "https://api.example.com/items"),
        ("http://localhost:8080", "http://localhost:8080/items"),
        ("http://127.0.0.1:8000/", "http://127.0.0.1:8000/items"),
        ("https://api.example.com/v1", "https://api.example.com/v1/items"),
        ("https://api.example.com/v1/", "https://api.example.com/v1/items"),
        ("https://api.example.com/a/b/c", "https://api.example.com/a/b/c/items"),
        ("https://[::1]:9000/api", "https://[::1]:9000/api/items"),
        ("HTTPS://Api.Example.COM/V1", "HTTPS://Api.Example.COM/V1/items"),
        ("https://h/a%20b", "https://h/a%20b/items"),
        ("https://h/v1//", "https://h/v1//items"),
        ("https://h:65535", "https://h:65535/items"),
    ],
)
def test_a_valid_base_url_keeps_its_prefix_and_loses_only_one_trailing_slash(base: str, expected: str) -> None:
    assert url("/items", base=base) == expected


@pytest.mark.parametrize(
    "base",
    [
        "",
        "api.example.com",
        "//api.example.com",
        "/v1",
        "ftp://h",
        "file:///etc/passwd",
        "ws://h",
        "javascript:alert(1)",
        "https://",
        "http:///path",
        "https:///",
        "https://user@h",
        "https://user:pw@h",
        "https://@h",
        "https://h?x=1",
        "https://h/?",
        "https://h/v1?x",
        "https://h#top",
        "https://h/#",
        "https://h:0x50",
        "https://h:99999",
        "https://h:-1",
        "https://h:abc",
        "https://h:",
        "https://h:/v1",
        "https://h x",
        " https://h",
        "https://h ",
        "https://h/a b",
        "https://h/\t",
        "https://h/\n",
        "https://h/\x00",
        "https://h/\x7f",
        "https://hé",
        "https://h/é",
        "https://h/\u00a0",
        "https://h\\v1",
        "https://[::1",
    ],
)
def test_an_invalid_base_url_is_rejected(base: str) -> None:
    error = fails("/items", base=base)

    assert (error.code, error.case_id) == ("base_url_invalid", "case-1")


def test_a_base_url_is_not_changed_by_preparation() -> None:
    base = "https://Api.Example.com:443/V1/"

    assert url("/items", base=base) == "https://Api.Example.com:443/V1/items"
    assert base == "https://Api.Example.com:443/V1/"


# 4. Path template --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "items",
        "",
        "items/{id}",
        "{id}",
        "/items/{id",
        "/items/id}",
        "/items/{}",
        "/items/{{id}}",
        "/items/{id}}",
        "/items/{{id}",
        "/items/{a/b}",
        "/items/{/}",
        "/items/{a{b}c}",
        "/{a}}",
        "/{a}{",
        "/items/}{id}",
        "/items/{id}{",
    ],
)
def test_a_malformed_path_template_is_rejected(path: str) -> None:
    error = code_of(lambda: _prepare_url(make_case(path, []), make_serialization(path, []), BASE))

    assert error.code == "path_template_invalid"


_VALID_NAMES = [
    "id", "ID", "user_id", "user-id", "user.id", "user~id", "id2", "2", "é", "日本", "😀", "a:b", "a@b", "a$b",
    "a&b", "a=b", "a+b", "a,b", "a;b", "a!b", "a'b", "a(b)", "a*b", "a[b]", "a|b", "a^b", "a`b", 'a"b', "a<b>",
    "a%b", "a%20b", "a" * 300,
]  # fmt: skip
_INVALID_NAMES = [
    # whitespace
    " ", "a b", " a", "a ", "a\tb", "a\nb", "a\rb", "a\x0bb", "a\x0cb", "a\u00a0b", "a\u2003b", "a\u3000b",
    "a\u2028b", "a\u2029b",
    # control characters
    "\x00", "a\x01b", "a\x1fb", "a\x7fb", "a\x85b", "a\x9fb",
    # invisible format characters
    "a\u200bb", "a\u200db", "a\u202eb", "a\u2066b", "\ufeff", "a\u00adb",
    # surrogate, private use, unassigned
    "a\ud800b", "a\udfffb", "a\ue000b", "a\U000f0000b", "a\u0378b",
    # characters with a meaning in a URL or in the template
    "a?b", "a#b", "a\\b", "a/b", "a{b", "a}b",
]  # fmt: skip


@pytest.mark.parametrize("name", _VALID_NAMES)
def test_a_placeholder_name_may_hold_any_non_forbidden_character(name: str) -> None:
    assert url("/items/{" + name + "}", [(name, "path", "v")]) == BASE + "/items/v"


@pytest.mark.parametrize("name", _INVALID_NAMES)
def test_an_invalid_placeholder_name_is_rejected(name: str) -> None:
    path = "/items/{" + name + "}"
    error = code_of(lambda: _prepare_url(make_case(path, []), make_serialization(path, []), BASE))

    assert (error.code, error.case_id) == ("path_template_invalid", "case-1")


def test_an_invalid_placeholder_name_is_rejected_before_any_parameter_is_read() -> None:
    path = "/items/{a b}"
    case = make_case(path, [("a b", "path", None)])

    assert code_of(lambda: _prepare_url(case, make_serialization(path, []), BASE)).code == "path_template_invalid"


def test_one_invalid_name_among_valid_ones_rejects_the_whole_template() -> None:
    path = "/a/{x}/b/{y z}/c/{w}"
    error = code_of(lambda: _prepare_url(make_case(path, []), make_serialization(path, []), BASE))

    assert error.code == "path_template_invalid" and "y z" in error.message


def test_ordinary_non_ascii_and_dotted_names_work_with_the_real_normalizer_and_generator() -> None:
    document = {
        "openapi": "3.1.0",
        "info": {"title": "T", "version": "1"},
        "paths": {
            "/u/{user.id}/{ünï}": {
                "get": {
                    "parameters": [
                        {"name": "user.id", "in": "path", "required": True, "schema": {"type": "integer", "minimum": 1, "maximum": 2}},
                        {"name": "ünï", "in": "path", "required": True, "schema": {"type": "string", "enum": ["x y"]}},
                    ],
                    "responses": {"200": {"description": "ok"}},
                }
            }
        },
    }
    result = normalize_openapi_document(document)
    suite = generate_test_suite(result)
    serialization = resolve_parameter_serialization(result.api, result.api.endpoints[0])
    urls = {_prepare_url(case, serialization, BASE) for case in suite.cases if case.category == "positive"}

    assert urls == {BASE + "/u/1/x%20y", BASE + "/u/2/x%20y"}


@pytest.mark.parametrize(
    "path", ["/a b", "/a?x", "/a#x", "/a\\b", "/é", "/a\tb", "/a\x00", "/a%", "/a%zz", "/a%2"]
)
def test_fixed_template_text_that_would_change_the_url_is_rejected(path: str) -> None:
    error = code_of(lambda: _prepare_url(make_case(path, []), make_serialization(path, []), BASE))

    assert error.code == "path_template_invalid"


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/", "/"),
        ("/items/", "/items/"),
        ("/a-b_c.d~e", "/a-b_c.d~e"),
        ("/a%20b", "/a%20b"),
        ("/a;b=c", "/a;b=c"),
        ("/items/{id}/sub", "/items/7/sub"),
        ("/{id}", "/7"),
        ("/f/{id}.json", "/f/7.json"),
    ],
)
def test_valid_fixed_template_text_is_kept_unchanged(path: str, expected: str) -> None:
    params = [("id", "path", 7)] if "{id}" in path else []

    assert url(path, params) == BASE + expected


# 5. Path styles and encoding ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("style", "expected"),
    [("simple", "/items/5"), ("label", "/items/.5"), ("matrix", "/items/;id=5")],
)
def test_the_three_path_styles(style: str, expected: str) -> None:
    assert url("/items/{id}", [("id", "path", 5)], {"id": style}) == BASE + expected


@pytest.mark.parametrize(
    ("name", "encoded"),
    [("é", "%C3%A9"), ("a&b", "a%26b"), ("a=b", "a%3Db"), ("a;b", "a%3Bb"), ("a:b", "a%3Ab"), ("a.b-c_d~", "a.b-c_d~")],
)
def test_the_matrix_style_encodes_the_parameter_name_too(name: str, encoded: str) -> None:
    assert url("/items/{" + name + "}", [(name, "path", "x")], {name: "matrix"}) == BASE + f"/items/;{encoded}=x"


def test_the_styles_apply_to_each_parameter_independently() -> None:
    result = url(
        "/a/{x}/b/{y}/c/{z}",
        [("x", "path", "1"), ("y", "path", "2"), ("z", "path", "3")],
        {"x": "simple", "y": "label", "z": "matrix"},
    )

    assert result == BASE + "/a/1/b/.2/c/;z=3"


@pytest.mark.parametrize(
    ("value", "encoded"),
    [
        ("plain", "plain"),
        ("A-Za-z0-9", "A-Za-z0-9"),
        ("-._~", "-._~"),
        ("a b", "a%20b"),
        ("a/b", "a%2Fb"),
        ("a+b", "a%2Bb"),
        ("100%", "100%25"),
        ("%41", "%2541"),
        ("é", "%C3%A9"),
        ("日本", "%E6%97%A5%E6%9C%AC"),
        ("😀", "%F0%9F%98%80"),
        ("a&b=c", "a%26b%3Dc"),
        ("a?b#c", "a%3Fb%23c"),
        ("a:b@c", "a%3Ab%40c"),
        ("!$'()*,;", "%21%24%27%28%29%2A%2C%3B"),
        ("[]{}", "%5B%5D%7B%7D"),
        ('"<>\\^`|', "%22%3C%3E%5C%5E%60%7C"),
        ("\n\t", "%0A%09"),
        ("\x00", "%00"),
        ("\x7f", "%7F"),
    ],
)
def test_percent_encoding_uses_utf8_uppercase_hex_and_only_unreserved_characters_stay(value: str, encoded: str) -> None:
    assert url("/items/{id}", [("id", "path", value)]) == BASE + "/items/" + encoded
    assert url("/items", [("q", "query", value)]) == BASE + "/items?q=" + encoded


def test_a_query_name_is_encoded_with_the_same_rules() -> None:
    assert url("/items", [("a b&c", "query", "x")]) == BASE + "/items?a%20b%26c=x"


def test_a_substituted_value_is_never_scanned_for_placeholders() -> None:
    assert url("/a/{x}/{y}", [("x", "path", "{y}"), ("y", "path", "v")]) == BASE + "/a/%7By%7D/v"
    assert url("/a/{x}", [("x", "path", "{x}")]) == BASE + "/a/%7Bx%7D"


def test_a_placeholder_that_appears_twice_gets_the_same_value() -> None:
    assert url("/a/{id}/b/{id}", [("id", "path", 3)]) == BASE + "/a/3/b/3"
    assert url("/a/{id}/b/{id}", [("id", "path", 3)], {"id": "matrix"}) == BASE + "/a/;id=3/b/;id=3"


def test_several_placeholders_in_one_segment() -> None:
    assert url("/f/{a}.{b}", [("a", "path", "x"), ("b", "path", "y")]) == BASE + "/f/x.y"


def test_path_values_are_placed_by_name_not_by_case_order() -> None:
    result = url("/a/{first}/b/{second}", [("second", "path", "2"), ("first", "path", "1")])

    assert result == BASE + "/a/1/b/2"


# 6. Missing, unused, empty and unsafe path values ------------------------------------------


def test_a_placeholder_without_a_value_is_missing() -> None:
    error = fails("/items/{id}", [])

    assert error.code == "path_parameter_missing"
    assert "id" in error.message


def test_the_first_missing_placeholder_in_template_order_is_reported() -> None:
    error = fails("/a/{x}/b/{y}", [("y", "path", 1)])

    assert error.code == "path_parameter_missing" and "{x}" in error.message


def test_a_path_value_without_a_placeholder_is_unused() -> None:
    error = fails("/items", [("id", "path", 1)])

    assert (error.code, error.location, error.name) == ("path_parameter_unused", "path", "id")


def test_path_names_are_compared_exactly() -> None:
    assert fails("/items/{id}", [("ID", "path", 1)]).code == "path_parameter_missing"


@pytest.mark.parametrize("style", ["simple", "label", "matrix"])
def test_an_empty_path_value_fails_in_every_style(style: str) -> None:
    error = fails("/items/{id}", [("id", "path", "")], styles={"id": style})

    assert (error.code, error.location, error.name) == ("path_parameter_empty", "path", "id")


@pytest.mark.parametrize(
    ("style", "value"),
    [("simple", "."), ("simple", ".."), ("label", "."), ("matrix", None)],
)
def test_a_dot_segment_is_unsafe_after_substitution(style: str, value: str | None) -> None:
    if value is None:  # matrix output is ";id=.", never a dot segment
        assert url("/items/{id}", [("id", "path", ".")], {"id": style}) == BASE + "/items/;id=."
        return

    assert fails("/items/{id}", [("id", "path", value)], styles={"id": style}).code == "path_segment_unsafe"


def test_dot_segments_made_of_two_values_or_in_the_template_are_unsafe() -> None:
    assert fails("/a/{x}", [("x", "path", "..")]).code == "path_segment_unsafe"
    assert fails("/a/../{x}", [("x", "path", "1")]).code == "path_segment_unsafe"
    assert fails("/a/./b").code == "path_segment_unsafe"


@pytest.mark.parametrize("value", ["...", ".a", "a.", "..a", "a..", "%2E", "%2e%2e", ". ", "a/b", "a\\b", "/", "a/"])
def test_values_that_are_not_exactly_a_dot_segment_stay_safe(value: str) -> None:
    result = url("/items/{id}", [("id", "path", value)])

    assert "/./" not in result and not result.endswith(("/.", "/.."))
    assert result.count("/") == 4  # "https://" and "/items/"; a slash inside the value is encoded


@pytest.mark.parametrize(
    "path",
    [
        "/a/./b", "/a/../b", "/.", "/..", "/a/.", "/a/..", "/a/./", "/a/../",
        "/a/%2E/b", "/a/%2e/b", "/a/%2E%2E/b", "/a/%2e%2e/b", "/a/%2E%2e/b", "/a/%2e%2E/b",
        "/a/.%2E/b", "/a/.%2e/b", "/a/%2E./b", "/a/%2e./b",
        "/%2E", "/%2e%2e", "/a/%2E", "/a/%2E%2E", "/a/%2E%2E/", "/a/b/.%2E", "/%2E./c",
    ],
)  # fmt: skip
def test_a_fixed_dot_segment_is_unsafe_in_literal_or_escaped_form(path: str) -> None:
    error = code_of(lambda: _prepare_url(make_case(path, []), make_serialization(path, []), BASE))

    assert (error.code, error.case_id) == ("path_segment_unsafe", "case-1")


@pytest.mark.parametrize(
    "path",
    [
        "/a/.../b", "/a/..../b", "/a/.a", "/a/a.", "/a/..a", "/a/a..", "/a/a.b", "/a/%2Ea", "/a/a%2E",
        "/a/%2E%2Ea", "/a/%2E%2E%2E", "/a/%2E..", "/a/..%2E", "/a/.%2E.", "/a/%252E", "/a/%252e%252e",
        "/a/%2F", "/a/%2E%20", "/a/%2E.%2E",
    ],
)  # fmt: skip
def test_a_fixed_segment_that_is_not_exactly_a_dot_segment_is_kept_unchanged(path: str) -> None:
    assert _prepare_url(make_case(path, []), make_serialization(path, []), BASE) == BASE + path


@pytest.mark.parametrize("path", ["/a/%2", "/a/.%2", "/a/%2E%2"])
def test_an_incomplete_escape_is_a_template_error_not_a_dot_segment(path: str) -> None:
    error = code_of(lambda: _prepare_url(make_case(path, []), make_serialization(path, []), BASE))

    assert error.code == "path_template_invalid"


def test_a_fixed_dot_segment_is_reported_before_any_parameter_is_read() -> None:
    path = "/a/%2E%2E/{id}"
    case = make_case(path, [("id", "path", None)])

    assert code_of(lambda: _prepare_url(case, make_serialization(path, []), BASE)).code == "path_segment_unsafe"


@pytest.mark.parametrize(
    ("path", "value"),
    [
        ("/a/.{x}", "."),
        ("/a/{x}.", "."),
        ("/a/%2E{x}", "."),
        ("/a/%2e{x}", "."),
        ("/a/{x}%2E", "."),
        ("/a/{x}%2e", "."),
        ("/a/{x}", "."),
        ("/a/{x}", ".."),
    ],
)
def test_a_substituted_dot_segment_is_unsafe_in_literal_or_escaped_form(path: str, value: str) -> None:
    assert fails(path, [("x", "path", value)]).code == "path_segment_unsafe"


def test_the_label_prefix_can_make_a_dot_segment_but_the_other_styles_cannot() -> None:
    assert fails("/a/{x}", [("x", "path", ".")], styles={"x": "label"}).code == "path_segment_unsafe"
    assert url("/a/{x}", [("x", "path", ".")], {"x": "matrix"}) == BASE + "/a/;x=."
    assert fails("/a/{x}", [("x", "path", ".")], styles={"x": "simple"}).code == "path_segment_unsafe"
    assert url("/a/{x}", [("x", "path", "a")], {"x": "label"}) == BASE + "/a/.a"


@pytest.mark.parametrize(
    ("path", "value", "expected"),
    [
        ("/a/{x}", "%2E", "/a/%252E"),
        ("/a/{x}", "%2e%2e", "/a/%252e%252e"),
        ("/a/{x}", "...", "/a/..."),
        ("/a/{x}", ".a", "/a/.a"),
        ("/a/{x}", "a.", "/a/a."),
        ("/a/.{x}", "%2E", "/a/.%252E"),
        ("/a/%2E{x}", "a", "/a/%2Ea"),
        ("/a/{x}%2E", "a", "/a/a%2E"),
        ("/a/{x}", "a/b", "/a/a%2Fb"),
        ("/a/{x}", "a/.../b", "/a/a%2F...%2Fb"),
        ("/a/{x}", "a/..b", "/a/a%2F..b"),
        ("/a/{x}", "a\\b", "/a/a%5Cb"),
        ("/a/{x}", "/", "/a/%2F"),
        ("/a/{x}", "//", "/a/%2F%2F"),
        ("/a/{x}", "a/", "/a/a%2F"),
        ("/a/{x}", "%2E%2E%2F", "/a/%252E%252E%252F"),
        ("/a/{x}", "%2F..", "/a/%252F.."),
        ("/a/{x}", "..%5C", "/a/..%255C"),
    ],
)
def test_an_escaped_or_embedded_value_that_is_not_a_dot_segment_stays_safe(path: str, value: str, expected: str) -> None:
    assert url(path, [("x", "path", value)]) == BASE + expected


def test_the_dot_check_never_decodes_or_rewrites_the_url() -> None:
    assert url("/a/%2Eb/c") == BASE + "/a/%2Eb/c"
    assert url("/a/%2e/c".replace("%2e", "%2e%2e%2e")) == BASE + "/a/%2e%2e%2e/c"


# Encoded separators: one level of decoding may expose a dot segment --------------------------


@pytest.mark.parametrize(
    "path",
    [
        # %2F, both cases, next to escaped and literal dots
        "/a/%2E%2E%2Fb", "/a/%2e%2e%2fb", "/a/%2E%2e%2Fb", "/a/%2e%2E%2fb", "/a/%2E%2E%2F", "/a/%2E%2E%2f",
        "/a/..%2Fb", "/a/..%2fb", "/a/.%2Fb", "/a/.%2fb", "/a/%2E%2Fb", "/a/%2e%2fb", "/a/%2E.%2Fb",
        "/a/.%2E%2Fb", "/a/%2E%2F%2E", "/a/%2F%2E", "/a/%2f%2e", "/a/%2F..", "/a/%2F.", "/a/%2F..%2F",
        "/a/b%2F%2E%2E", "/a/b%2F..", "/a/b%2F.", "/a/%2E%20%2F%2E", "/a/%2E%2F%2Eb", "/a/b%2F%2E%2E%2Fc", "/a/b%2F..%2Fc", "/a%2F..", "/a%2F%2E%2E",
        "/%2E%2E%2F", "/..%2F", "/%2F..", "/a/%2E%2E%2F%2E%2E%2Fb", "/a/x%2F%2E%2F%2Fy",
        # %5C, treated as a separator by the API Sentinel policy
        "/a/%2E%2E%5Cb", "/a/%2e%2e%5cb", "/a/..%5Cb", "/a/..%5cb", "/a/.%5Cb", "/a/%2E%5C", "/a/%5C%2E%2E",
        "/a/%5C..", "/a/b%5C%2E%2E", "/a/b%5C..%5Cc", "/a/%2F..%5C", "/a/%5C%2E%2F", "/%2E%2E%5C", "/a%5C..",
    ],
)  # fmt: skip
def test_an_encoded_separator_that_exposes_a_dot_segment_is_unsafe_in_fixed_text(path: str) -> None:
    error = code_of(lambda: _prepare_url(make_case(path, []), make_serialization(path, []), BASE))

    assert (error.code, error.case_id) == ("path_segment_unsafe", "case-1")


@pytest.mark.parametrize(
    "path",
    [
        "/a/%2Fb", "/a/b%2Fc", "/a/%2F%2F", "/a/%2f", "/a/b%5Cc", "/a/%5C", "/a/%5C%5C", "/a/%2F%5C",
        "/a/...%2Fb", "/a/%2F...", "/a/.a%2Fb", "/a/a.%2Fb", "/a/..a%2F..b", "/a/..b%5Ca..", "/a/%2E%2E%2Eb",
        "/a/%2E%2E%2E%2Fb", "/a/%2Ea%2Fb", "/a/b%2F%2Ec", "/a/%2E%20%2Fb",
        # a second level of encoding is never decoded
        "/a/%252E", "/a/%252E%252E%252Fb", "/a/%252e%252e%252fb", "/a/%252F", "/a/%255C..%255C", "/a/..%252F",
        "/a/%2E%2E%252Fb", "/a/%252E%2Eb", "/a/%25252E", "/a/%2525x",
    ],
)  # fmt: skip
def test_encoded_separators_that_expose_no_dot_segment_stay_unchanged(path: str) -> None:
    assert _prepare_url(make_case(path, []), make_serialization(path, []), BASE) == BASE + path


@pytest.mark.parametrize(
    ("path", "value"),
    [
        ("/a/{x}%2F..", "b"),
        ("/a/{x}%2F%2E%2E", "b"),
        ("/a/..%2F{x}", "b"),
        ("/a/%2E%2E%2F{x}", "b"),
        ("/a/%2e%2e%2f{x}", "b"),
        ("/a/{x}%5C%2E%2E", "b"),
        ("/a/%2E%2E%5C{x}", "b"),
        ("/a/{x}%2F", ".."),
        ("/a/{x}%5C", "."),
        ("/a/%2F{x}", ".."),
        ("/a/%5C{x}", ".."),
        ("/a/.%2F{x}", "b"),
        ("/a/{x}%2F.", "b"),
        ("/a/%2E{x}%2F", "."),
        ("/a/{x}%2F{y}", ".."),
    ],
)
def test_an_encoded_separator_in_a_segment_with_a_placeholder_is_checked_after_substitution(path: str, value: str) -> None:
    params = [("x", "path", "b"), ("y", "path", value)] if "{y}" in path else [("x", "path", value)]

    assert fails(path, params).code == "path_segment_unsafe"


@pytest.mark.parametrize(
    ("path", "value", "expected"),
    [
        ("/a/{x}%2Fb", "a", "/a/a%2Fb"),
        ("/a/...%2F{x}", "a", "/a/...%2Fa"),
        ("/a/{x}%2F...", "a", "/a/a%2F..."),
        ("/a/{x}%5Cb", "a", "/a/a%5Cb"),
        ("/a/%2E%2E%252F{x}", "a", "/a/%2E%2E%252Fa"),
        ("/a/{x}%2F{y}", "a", "/a/a%2Fa"),
    ],
)
def test_an_encoded_separator_in_a_segment_with_a_placeholder_can_be_safe(path: str, value: str, expected: str) -> None:
    params = [("x", "path", value)] + ([("y", "path", value)] if "{y}" in path else [])

    assert url(path, params) == BASE + expected


@pytest.mark.parametrize(
    "value",
    ["../b", "..\\b", "a/..", "a/../b", "a\\..", "a\\..\\b", "./.", "./", "/..", "\\..", "a/./b", "../../etc/passwd", "x/.."],
)
def test_a_value_with_a_separator_that_forms_a_dot_segment_is_unsafe(value: str) -> None:
    error = fails("/items/{id}", [("id", "path", value)])

    assert (error.code, error.location, error.name) == ("path_segment_unsafe", None, None)


@pytest.mark.parametrize("style", ["simple", "label", "matrix"])
def test_the_style_prefix_is_part_of_the_decoded_check(style: str) -> None:
    # the label prefix "." joins the first piece: "." + "../b" is ".../b", but "." + "/" is "./"
    unsafe = {"simple": ["../b", "a/.."], "label": ["/", "a/.."], "matrix": ["a/.."]}
    safe = {"simple": ["/", "a/b"], "label": ["a/b", "a", "../b"], "matrix": ["/", "../b", "a/b", ".."]}

    for value in unsafe[style]:
        assert fails("/p/{x}", [("x", "path", value)], styles={"x": style}).code == "path_segment_unsafe", (style, value)
    for value in safe[style]:
        assert url("/p/{x}", [("x", "path", value)], {"x": style}).startswith(BASE + "/p/"), (style, value)


def test_safe_values_with_separators_are_returned_encoded_and_unchanged() -> None:
    assert url("/a/{x}", [("x", "path", "a/b")]) == BASE + "/a/a%2Fb"
    assert url("/a/{x}", [("x", "path", "a\\b")]) == BASE + "/a/a%5Cb"
    assert url("/a/{x}", [("x", "path", "/")]) == BASE + "/a/%2F"
    assert url("/a/{x}", [("x", "path", "../b")], {"x": "matrix"}) == BASE + "/a/;x=..%2Fb"


def test_an_escaped_percent_is_never_decoded_a_second_time() -> None:
    assert url("/a/{x}", [("x", "path", "%2E%2E%2F")]) == BASE + "/a/%252E%252E%252F"
    assert url("/a/{x}", [("x", "path", "%5C..")]) == BASE + "/a/%255C.."
    assert _prepare_url(make_case("/a/%252E%252E%252Fb", []), make_serialization("/a/%252E%252E%252Fb", []), BASE) == (
        BASE + "/a/%252E%252E%252Fb"
    )


def test_an_encoded_separator_in_fixed_text_is_reported_before_any_parameter_is_read() -> None:
    path = "/a/%2E%2E%2F{id}"
    case = make_case(path, [("id", "path", None)])

    assert code_of(lambda: _prepare_url(case, make_serialization(path, []), BASE)).code == "path_segment_unsafe"
    for static_only in ("/a/{id}%2F..", "/a/..%5C{id}", "/a/%2e%2e%2f{id}"):
        case = make_case(static_only, [("id", "path", None)])
        assert code_of(lambda: _prepare_url(case, make_serialization(static_only, []), BASE)).code == "path_segment_unsafe"
    safe_path = "/a/%2E%2E%2E%2F{id}"
    safe_case = make_case(safe_path, [("id", "path", None)])
    assert code_of(lambda: _prepare_url(safe_case, make_serialization(safe_path, []), BASE)).code == "parameter_metadata_missing"
    only_final = "/a/.{id}"  # needs the value to decide, so the parameter is read first
    final_case = make_case(only_final, [("id", "path", None)])
    assert code_of(lambda: _prepare_url(final_case, make_serialization(only_final, []), BASE)).code == "parameter_metadata_missing"


def test_the_query_string_is_not_checked_for_encoded_separators() -> None:
    assert url("/items", [("q", "query", "../b"), ("r", "query", "a\\..")]) == BASE + "/items?q=..%2Fb&r=a%5C.."


def test_the_query_string_is_not_checked_for_dot_segments() -> None:
    assert url("/items", [("q", "query", ".."), ("r", "query", "%2E")]) == BASE + "/items?q=..&r=%252E"


# 7. Query form serialization ---------------------------------------------------------------


def test_query_pairs_follow_the_case_order() -> None:
    result = url("/items", [("b", "query", 2), ("a", "query", 1), ("c", "query", 3)])

    assert result == BASE + "/items?b=2&a=1&c=3"


def test_an_empty_query_value_keeps_the_equals_sign() -> None:
    assert url("/items", [("q", "query", "")]) == BASE + "/items?q="
    assert url("/items", [("q", "query", ""), ("r", "query", "1")]) == BASE + "/items?q=&r=1"


def test_no_question_mark_without_query_parameters() -> None:
    assert url("/items") == BASE + "/items"
    assert url("/items/{id}", [("id", "path", 1)]) == BASE + "/items/1"
    assert url("/items", [("X-Trace", "header", "t"), ("sid", "cookie", "c")], styles={"X-Trace": "simple", "sid": "form"}) == BASE + "/items"


def test_explode_does_not_change_a_primitive_query_value() -> None:
    case = make_case("/items", [("q", "query", "v")])

    def prepared(explode: bool) -> str:
        serialization = EndpointParameterSerialization(
            path="/items",
            method="get",
            parameters=(ResolvedParameter(name="q", location="query", style="form", explode=explode, allow_reserved=False),),
        )
        return _prepare_url(case, serialization, BASE)

    assert prepared(True) == prepared(False) == BASE + "/items?q=v"


def test_path_and_query_values_are_combined_with_a_base_path() -> None:
    result = url(
        "/users/{id}/posts",
        [("limit", "query", 10), ("id", "path", "é"), ("tag", "query", "a b")],
        base="https://h/api/v2/",
    )

    assert result == "https://h/api/v2/users/%C3%A9/posts?limit=10&tag=a%20b"


def test_header_and_cookie_parameters_are_left_alone() -> None:
    """They are neither read nor required to have metadata in this slice."""
    case = make_case(
        "/items", [("X-Bad", "header", None), ("sid", "cookie", ["list"]), ("q", "query", 1), ("h", "header", "a\r\nb")]
    )
    serialization = make_serialization("/items", [("q", "query", "form")])

    assert _prepare_url(case, serialization, BASE) == BASE + "/items?q=1"


# 8. Resolver metadata ----------------------------------------------------------------------


def test_a_path_or_query_parameter_without_metadata_fails() -> None:
    for location, name in (("path", "id"), ("query", "q")):
        path = "/items/{id}" if location == "path" else "/items"
        case = make_case(path, [(name, location, 1)])
        error = code_of(lambda: _prepare_url(case, make_serialization(path, []), BASE))

        assert (error.code, error.location, error.name) == ("parameter_metadata_missing", location, name)


def test_metadata_is_found_by_exact_location_and_name() -> None:
    case = make_case("/items", [("q", "query", 1)])
    wrong_location = make_serialization("/items", [("q", "path", "simple")])
    wrong_name = make_serialization("/items", [("Q", "query", "form")])

    assert code_of(lambda: _prepare_url(case, wrong_location, BASE)).code == "parameter_metadata_missing"
    assert code_of(lambda: _prepare_url(case, wrong_name, BASE)).code == "parameter_metadata_missing"


@pytest.mark.parametrize("location", ["path", "query"])
@pytest.mark.parametrize(
    "issue",
    [
        "parameter_style_schema_incompatible",
        "parameter_style_invalid",
        "parameter_allow_reserved_not_applicable",
        "parameter_schema_unsupported",
        "parameter_content_unsupported",
    ],
)
def test_an_unsupported_parameter_fails_and_keeps_the_resolver_code(location: str, issue: str) -> None:
    path = "/items/{id}" if location == "path" else "/items"
    case = make_case(path, [("p" if location == "query" else "id", location, "v")])
    name = case.parameters[0].name
    unsupported = UnsupportedParameter(name=name, location=location, code=issue, message="the reason")  # type: ignore[arg-type]
    error = code_of(lambda: _prepare_url(case, make_serialization(path, [], unsupported=(unsupported,)), BASE))

    assert (error.code, error.resolver_code, error.location, error.name) == (
        "parameter_serialization_unsupported",
        issue,
        location,
        name,
    )
    assert "the reason" in error.message


def test_a_resolved_style_that_does_not_fit_the_location_is_unsupported() -> None:
    assert fails("/items/{id}", [("id", "path", 1)], styles={"id": "form"}).code == "parameter_serialization_unsupported"
    assert fails("/items", [("q", "query", 1)], styles={"q": "matrix"}).code == "parameter_serialization_unsupported"
    assert fails("/items", [("q", "query", 1)], styles={"q": "simple"}).code == "parameter_serialization_unsupported"


@pytest.mark.parametrize("location", ["path", "query"])
def test_allow_reserved_true_fails_closed(location: str) -> None:
    path = "/items/{id}" if location == "path" else "/items"
    name = "id" if location == "path" else "q"
    style = "simple" if location == "path" else "form"
    case = make_case(path, [(name, location, "plain")])
    error = code_of(lambda: _prepare_url(case, make_serialization(path, [(name, location, style)], allow_reserved=True), BASE))

    assert (error.code, error.location, error.name) == ("parameter_allow_reserved_unsupported", location, name)
    assert make_serialization(path, [(name, location, style)], allow_reserved=False)  # false is accepted
    assert _prepare_url(case, make_serialization(path, [(name, location, style)]), BASE).endswith("plain" if location == "path" else "q=plain")


def test_allow_reserved_on_a_parameter_that_is_not_in_the_case_is_ignored() -> None:
    serialization = make_serialization("/items", [("q", "query", "form")], allow_reserved=True)

    assert _prepare_url(make_case("/items", []), serialization, BASE) == BASE + "/items"


# 9. Duplicates -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "location", "name"),
    [("/items/{id}", "path", "id"), ("/items", "query", "q")],
)
def test_a_parameter_repeated_in_the_case_fails(path: str, location: str, name: str) -> None:
    style = "simple" if location == "path" else "form"
    case = make_case(path, [(name, location, 1), (name, location, 2)])
    error = code_of(lambda: _prepare_url(case, make_serialization(path, [(name, location, style)]), BASE))

    assert (error.code, error.location, error.name) == ("case_parameter_duplicate", location, name)


def test_the_same_name_in_different_locations_is_not_a_duplicate() -> None:
    assert url("/items/{id}", [("id", "path", 1), ("id", "query", 2)]) == BASE + "/items/1?id=2"


def test_query_names_that_differ_only_in_case_are_different_parameters() -> None:
    assert url("/items", [("a", "query", 1), ("A", "query", 2)]) == BASE + "/items?a=1&A=2"


# 10. Primitive conversion ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (True, "true"),
        (False, "false"),
        (0, "0"),
        (1, "1"),
        (-7, "-7"),
        (10**30, "1" + "0" * 30),
        ("text", "text"),
        ("", ""),
        ("True", "True"),
        ("1e5", "1e5"),
        (1.0, "1.0"),
        (0.0, "0.0"),
        (-0.0, "-0.0"),
        (2.5, "2.5"),
        (-2.5, "-2.5"),
        (0.1, "0.1"),
        (123.456, "123.456"),
        (0.0001, "0.0001"),
        (1e-05, "0.00001"),
        (1e-07, "0.0000001"),
        (1.5e-07, "0.00000015"),
        (-1.5e-07, "-0.00000015"),
        (1e16, "10000000000000000"),
        (1.2345678901234568e17, "123456789012345680"),
        (-1e22, "-10000000000000000000000"),
        (5e-324, "0." + "0" * 323 + "5"),
        (1.7976931348623157e308, "17976931348623157" + "0" * 292),
        (2**53 + 0.0, "9007199254740992.0"),
    ],
)
def test_primitive_conversion(value: Any, text: str) -> None:
    assert url("/items", [("q", "query", value)]) == BASE + "/items?q=" + text


def test_a_boolean_is_never_read_as_an_integer() -> None:
    assert url("/items", [("a", "query", True), ("b", "query", 1), ("c", "query", False), ("d", "query", 0)]) == (
        BASE + "/items?a=true&b=1&c=false&d=0"
    )


def test_a_converted_float_never_contains_an_exponent() -> None:
    for value in (1e-300, 1e300, 1.5e-10, 2e20, 1e100, -3e-9):
        query = url("/items", [("q", "query", value)]).split("q=")[1]

        assert "e" not in query.lower() and "E" not in query


def test_a_converted_float_reads_back_as_the_same_number() -> None:
    for value in (1e-07, 1e16, 123456.789, 5e-324, 1.7976931348623157e308, 0.1 + 0.2):
        assert float(url("/items", [("q", "query", value)]).split("q=")[1]) == value


@pytest.mark.parametrize("value", [None, [], [1], {}, {"a": 1}, float("nan"), float("inf"), float("-inf"), "\ud800", "a\udfffb", "\udc80"])
@pytest.mark.parametrize("location", ["path", "query"])
def test_an_invalid_primitive_value_is_rejected(value: Any, location: str) -> None:
    path = "/items/{id}" if location == "path" else "/items"
    name = "id" if location == "path" else "q"
    error = fails(path, [(name, location, value)])

    assert (error.code, error.location, error.name) == ("parameter_value_invalid", location, name)


def test_a_huge_integer_that_cannot_be_converted_is_invalid_not_a_crash() -> None:
    import sys

    limit = sys.get_int_max_str_digits() if hasattr(sys, "get_int_max_str_digits") else 0
    if not limit:
        pytest.skip("no integer string conversion limit in this Python")

    assert fails("/items", [("q", "query", 10 ** (limit + 10))]).code == "parameter_value_invalid"


def test_values_are_not_checked_against_any_schema() -> None:
    """A negative case such as 'wrong-type' for an integer parameter is sent as generated."""
    assert url("/items/{id}", [("id", "path", "wrong-type"), ("n", "query", -999999)]) == BASE + "/items/wrong-type?n=-999999"


# 11. Order of checks, input immutability, determinism -------------------------------------


def test_the_first_failing_check_in_the_documented_order_is_reported() -> None:
    bad_case = make_case("items/{id}", [("id", "path", None), ("id", "path", 1)], "GET")
    bad_serialization = make_serialization("/other", [], "post")

    def prepared(case: GeneratedTestCase, serialization: EndpointParameterSerialization, base: str) -> str:
        return code_of(lambda: _prepare_url(case, serialization, base)).code

    assert prepared(bad_case, bad_serialization, "ftp://h") == "request_method_invalid"
    fixed_method = make_case("items/{id}", [("id", "path", None), ("id", "path", 1)])
    assert prepared(fixed_method, bad_serialization, "ftp://h") == "case_endpoint_mismatch"
    match = make_serialization("items/{id}", [("id", "path", "simple")])
    assert prepared(fixed_method, match, "ftp://h") == "base_url_invalid"
    assert prepared(fixed_method, match, BASE) == "path_template_invalid"
    valid_template = make_case("/items/{id}", [("id", "path", None), ("id", "path", 1)])
    match = make_serialization("/items/{id}", [("id", "path", "simple")])
    assert prepared(valid_template, match, BASE) == "parameter_value_invalid"
    only_dup = make_case("/items/{id}", [("id", "path", 1), ("id", "path", 1)])
    assert prepared(only_dup, match, BASE) == "case_parameter_duplicate"
    assert prepared(make_case("/items/{id}", []), match, BASE) == "path_parameter_missing"


def test_a_parameter_error_comes_before_a_completeness_error() -> None:
    case = make_case("/items/{id}", [("q", "query", None)])
    serialization = make_serialization("/items/{id}", [("q", "query", "form")])

    assert code_of(lambda: _prepare_url(case, serialization, BASE)).code == "parameter_value_invalid"


def test_the_inputs_are_not_modified_and_the_result_is_deterministic() -> None:
    case = make_case("/a/{id}", [("id", "path", "é"), ("q", "query", 1e-07), ("r", "query", True)])
    serialization = make_serialization("/a/{id}", [("id", "path", "label"), ("q", "query", "form"), ("r", "query", "form")])
    before = (case.model_dump_json(), serialization.model_dump_json(), copy.copy(BASE))

    first = _prepare_url(case, serialization, BASE)
    second = _prepare_url(case, serialization, BASE)

    assert first == second == BASE + "/a/.%C3%A9?q=0.0000001&r=true"
    assert (case.model_dump_json(), serialization.model_dump_json(), BASE) == before


def test_a_failed_preparation_returns_nothing_and_changes_nothing() -> None:
    case = make_case("/items/{id}", [("id", "path", 1), ("q", "query", None)])
    serialization = make_serialization("/items/{id}", [("id", "path", "simple"), ("q", "query", "form")])
    before = case.model_dump_json()

    assert code_of(lambda: _prepare_url(case, serialization, BASE)).code == "parameter_value_invalid"
    assert case.model_dump_json() == before


# 12. Integration with the real normalizer, generator and resolver --------------------------


def _document() -> dict[str, Any]:
    return {
        "openapi": "3.1.0",
        "info": {"title": "T", "version": "1"},
        "servers": [{"url": "https://ignored.example.com"}],
        "paths": {
            "/users/{id}/posts": {
                "get": {
                    "parameters": [
                        {"name": "id", "in": "path", "required": True, "schema": {"type": "integer", "minimum": 1, "maximum": 9}},
                        {"name": "q", "in": "query", "required": True, "schema": {"type": "string", "enum": ["a b", "é&x"]}},
                        {"name": "limit", "in": "query", "schema": {"type": "number", "minimum": 0.5, "maximum": 2.5}},
                        {"name": "flag", "in": "query", "schema": {"type": "boolean"}},
                        {"name": "sort", "in": "query", "style": "deepObject", "schema": {"type": "string"}},
                        {"name": "X-Trace", "in": "header", "schema": {"type": "string"}},
                        {"name": "sid", "in": "cookie", "schema": {"type": "string"}},
                    ],
                    "responses": {"200": {"description": "ok"}},
                }
            },
            "/files/{name}": {
                "get": {
                    "parameters": [
                        {"name": "name", "in": "path", "required": True, "style": "matrix", "schema": {"type": "string", "enum": ["a/b", "x y"]}},
                    ],
                    "responses": {"200": {"description": "ok"}},
                }
            },
        },
    }


def test_every_case_of_a_generated_suite_prepares_or_fails_with_a_stable_code() -> None:
    result = normalize_openapi_document(_document())
    suite = generate_test_suite(result)
    resolved = {
        (endpoint.path, endpoint.method): resolve_parameter_serialization(result.api, endpoint)
        for endpoint in result.api.endpoints
    }
    assert suite.cases
    outcomes: dict[str, set[str]] = {}
    for case in suite.cases:
        serialization = resolved[(case.path, case.method)]
        try:
            prepared = _prepare_url(case, serialization, "https://api.example.com/v1/")
        except RequestPreparationError as error:
            outcomes.setdefault(case.path, set()).add(error.code)
            assert error.case_id == case.case_id
            assert error.code == "parameter_serialization_unsupported" and error.resolver_code == (
                "parameter_style_schema_incompatible"
            )
            assert error.name == "sort"
            continue
        assert prepared.startswith("https://api.example.com/v1/")
        assert "{" not in prepared and "}" not in prepared and " " not in prepared and "#" not in prepared
        outcomes.setdefault(case.path, set()).add("prepared")
    assert outcomes["/files/{name}"] == {"prepared"}
    assert outcomes["/users/{id}/posts"] == {"prepared", "parameter_serialization_unsupported"}


def test_generated_values_are_serialized_to_exact_urls() -> None:
    result = normalize_openapi_document(_document())
    suite = generate_test_suite(result)
    resolved = {(e.path, e.method): resolve_parameter_serialization(result.api, e) for e in result.api.endpoints}

    urls = {
        _prepare_url(case, resolved[(case.path, case.method)], "https://h")
        for case in suite.cases
        if case.path == "/files/{name}"
    }

    assert "https://h/files/;name=a%2Fb" in urls
    assert all(item.startswith("https://h/files/;name=") for item in urls)


def test_the_unsupported_deep_object_parameter_is_never_silently_dropped() -> None:
    result = normalize_openapi_document(_document())
    suite = generate_test_suite(result)
    endpoint = next(item for item in result.api.endpoints if item.path == "/users/{id}/posts")
    serialization = resolve_parameter_serialization(result.api, endpoint)
    with_sort = [case for case in suite.cases if any(p.name == "sort" for p in case.parameters)]

    assert with_sort and isinstance(serialization.find("query", "sort"), UnsupportedParameter)
    for case in with_sort:
        assert code_of(lambda case=case: _prepare_url(case, serialization, BASE)).code == "parameter_serialization_unsupported"


def test_a_resolved_parameter_model_is_used_as_resolved() -> None:
    api = normalize_openapi_document(_document()).api
    endpoint = api.endpoints[0]
    resolved = resolve_parameter_serialization(api, endpoint)

    assert isinstance(resolved, EndpointParameterSerialization)
