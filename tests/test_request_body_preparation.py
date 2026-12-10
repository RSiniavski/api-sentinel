"""Request preparation: JSON request body."""

from __future__ import annotations

import copy
import sys
from typing import Any

import pytest

from app.services.openapi import normalize_openapi_document
from app.services.request_preparation import RequestPreparationError
from app.services.request_preparation.body_preparation import (
    PreparedBody,
    _is_supported_media_type,
    _prepare_body,
)
from app.services.test_generation import generate_test_suite
from app.services.test_generation.models import GeneratedBody, GeneratedTestCase

JSON = "application/json"


def make_case(body: GeneratedBody | None, case_id: str = "case-1") -> GeneratedTestCase:
    return GeneratedTestCase(
        case_id=case_id,
        category="positive",
        path="/items",
        method="post",
        parameters=(),
        request_body=body,
        security=None,
        response_expectations=(),
        provenance=(),
    )


def prepare(value: Any, media_type: str = JSON) -> PreparedBody:
    result = _prepare_body(make_case(GeneratedBody(media_type=media_type, value=value)))
    assert result is not None
    return result


def content(value: Any) -> bytes:
    return prepare(value).content


def failure(value: Any, media_type: str = JSON) -> RequestPreparationError:
    with pytest.raises(RequestPreparationError) as info:
        _prepare_body(make_case(GeneratedBody(media_type=media_type, value=value)))
    return info.value


# 1. Absent body versus JSON null ------------------------------------------------------------


def test_an_absent_body_prepares_to_none_and_json_null_to_the_null_bytes() -> None:
    assert _prepare_body(make_case(None)) is None
    result = prepare(None)
    assert result == PreparedBody(content=b"null", content_type=JSON)
    assert result is not None and result.content != b""


# 2-4. Simple values, nesting, booleans and integers --------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("", b'""'),
        ([], b"[]"),
        ({}, b"{}"),
        ("text", b'"text"'),
        (True, b"true"),
        (False, b"false"),
        (0, b"0"),
        (1, b"1"),
        (-7, b"-7"),
        ([None, True, 1, "a"], b'[null,true,1,"a"]'),
        ({"a": {"b": [1, {"c": []}]}, "d": [[], {}]}, b'{"a":{"b":[1,{"c":[]}]},"d":[[],{}]}'),
    ],
)
def test_values_serialize_compactly(value: Any, expected: bytes) -> None:
    assert content(value) == expected


def test_booleans_are_not_integers() -> None:
    assert content([True, 1, False, 0]) == b"[true,1,false,0]"
    assert content({"x": True}) == b'{"x":true}'


# 5. Numbers -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (1.0, b"1.0"),
        (100.0, b"100.0"),
        (0.5, b"0.5"),
        (-0.0, b"-0.0"),
        (1e-07, b"1e-07"),
        (1e16, b"1e+16"),
        (5e-324, b"5e-324"),
        (1.7976931348623157e308, b"1.7976931348623157e+308"),
        (10**30, b"1000000000000000000000000000000"),
        (-(10**30), b"-1000000000000000000000000000000"),
        (2**63, b"9223372036854775808"),
    ],
)
def test_numbers_use_the_standard_json_form(value: Any, expected: bytes) -> None:
    assert content(value) == expected


def test_a_float_stays_a_float_and_an_int_stays_an_int() -> None:
    assert content([1, 1.0]) == b"[1,1.0]"


# 6-7. Unicode and control characters -------------------------------------------------------------


def test_unicode_is_written_as_raw_utf_8() -> None:
    assert content("é日😀") == '"é日😀"'.encode()
    assert content({"ключ": "é"}) == '{"ключ":"é"}'.encode()
    assert b"\\u" not in content("é日😀")


def test_control_characters_are_escaped_but_other_characters_stay_raw() -> None:
    assert content("a\x00b\nc\td\"e\\f\x1f") == b'"a\\u0000b\\nc\\td\\"e\\\\f\\u001f"'
    assert content("\x7f ") == '"\x7f "'.encode()


# 8. Non-finite numbers --------------------------------------------------------------------------


@pytest.mark.parametrize("number", [float("nan"), float("inf"), float("-inf")])
@pytest.mark.parametrize("wrap", [lambda n: n, lambda n: [1, n], lambda n: {"a": {"b": [n]}}])
def test_non_finite_numbers_fail_at_any_level(number: float, wrap: Any) -> None:
    error = failure(wrap(number))
    assert error.code == "request_body_not_serializable"
    assert error.case_id == "case-1"


# 9. Lone surrogates -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    ["\ud800", "a\udfffb", ["x", "\ud800"], {"k": "\ud800"}, {"\ud800": 1}, {"a": {"\udc00": [1]}}],
)
def test_lone_surrogates_in_values_and_keys_fail(value: Any) -> None:
    error = failure(value)
    assert error.code == "request_body_not_serializable"
    assert "UTF-8" in error.message


def test_a_valid_surrogate_pair_written_as_one_character_is_fine() -> None:
    assert content("\U0001f600") == '"\U0001f600"'.encode()


# 10. Excessively large integers -----------------------------------------------------------------


def test_an_integer_beyond_the_digit_limit_fails_and_one_inside_it_does_not() -> None:
    limit = sys.get_int_max_str_digits()
    if limit == 0:
        pytest.skip("integer string conversion is unlimited on this interpreter")
    assert content(10 ** (limit - 2)) == b"1" + b"0" * (limit - 2)
    error = failure(10 ** (limit + 10))
    assert error.code == "request_body_not_serializable"


# 11. Deep nesting -------------------------------------------------------------------------------


def _deep(levels: int) -> Any:
    value: Any = []
    for _ in range(levels):
        value = [value]
    return value


def test_extreme_nesting_fails_with_a_serialization_error_and_does_not_raise_recursion_error() -> None:
    depth = sys.getrecursionlimit() * 100
    body = GeneratedBody.model_construct(media_type=JSON, value=_deep(depth))
    case = make_case(body)
    with pytest.raises(RequestPreparationError) as info:
        _prepare_body(case)
    assert info.value.code == "request_body_not_serializable"
    assert "nested too deeply" in info.value.message


def test_moderate_nesting_prepares() -> None:
    assert content(_deep(20)) == b"[" * 21 + b"]" * 21


# 12. Insertion order ----------------------------------------------------------------------------


def test_insertion_order_is_kept_and_keys_are_not_sorted() -> None:
    assert content({"b": 1, "a": 2, "c": {"z": 1, "y": 2}}) == b'{"b":1,"a":2,"c":{"z":1,"y":2}}'
    assert content({"a": 1, "b": 2}) != content({"b": 2, "a": 1})


# 13-14. Determinism and immutability --------------------------------------------------------


def test_repeated_preparation_gives_identical_bytes() -> None:
    case = make_case(GeneratedBody(media_type=JSON, value={"b": [1.5, "é"], "a": None}))
    results = [_prepare_body(case) for _ in range(3)]
    assert results[0] == results[1] == results[2]
    assert results[0] is not None and isinstance(results[0].content, bytes)


def test_the_case_and_the_body_value_are_not_modified() -> None:
    value = {"b": [1, {"c": "é"}], "a": None}
    snapshot = copy.deepcopy(value)
    case = make_case(GeneratedBody(media_type=JSON, value=value))
    before = case.model_dump()
    _prepare_body(case)
    assert case.request_body is not None
    assert case.request_body.value == snapshot
    assert list(case.request_body.value) == ["b", "a"]
    assert case.model_dump() == before


def test_a_failed_preparation_does_not_modify_the_case_either() -> None:
    case = make_case(GeneratedBody(media_type=JSON, value={"a": [float("inf")]}))
    with pytest.raises(RequestPreparationError):
        _prepare_body(case)
    assert case.request_body is not None and case.request_body.media_type == JSON


def test_the_prepared_body_is_frozen_and_strict() -> None:
    result = prepare({"a": 1})
    with pytest.raises(Exception):
        result.content = b"x"  # type: ignore[misc]
    with pytest.raises(Exception):
        PreparedBody(content="text", content_type=JSON)  # type: ignore[arg-type]
    with pytest.raises(Exception):
        PreparedBody(content=b"x", content_type=JSON, extra=1)  # type: ignore[call-arg]


# 15. Supported media types ---------------------------------------------------------------------

ACCEPTED = [
    "application/json",
    "application/json; charset=utf-8",
    "application/json;charset=utf-8",
    "application/json ; charset = utf-8",
    "application/json;\tcharset\t=\tutf-8",
    "application/json; charset=UTF-8",
    "application/json; CHARSET=Utf-8",
    'application/json; charset="utf-8"',
    'application/json; charset="UTF-8"',
    'application/json;charset = "utf-8"',
    "Application/JSON",
    "APPLICATION/JSON ; Charset=\"utf-8\"",
    "application/problem+json",
    "application/vnd.api+json",
    "application/vnd.api+json; charset=utf-8",
    "application/vnd.x+json;charset=UTF-8",
    "application/x.y-z+JSON",
    "Text/Foo+Json",
    "text/x+json",
    "application/vnd.x*y+json",
    "application/a+json",
    "a/b+json",
]


@pytest.mark.parametrize("media_type", ACCEPTED)
def test_every_supported_media_type_is_returned_unchanged(media_type: str) -> None:
    result = prepare({"a": 1}, media_type)
    assert result.content_type == media_type
    assert result.content == b'{"a":1}'


# 16-17. Unsupported media types ---------------------------------------------------------------

REJECTED = [
    "",
    " ",
    "json",
    "application",
    "application/",
    "/json",
    "text/plain",
    "text/json",
    "application/xml",
    "application/x-www-form-urlencoded",
    "multipart/form-data",
    "application/octet-stream",
    "application/jsonx",
    "application/json5",
    "application/vnd.json",
    "application/+json",
    "application/json+json2",
    "+json",
    "application/*",
    "*/*",
    "*/*+json",
    "*/x+json",
    "a b/x+json",
    "a(b/x+json",
    "/x+json",
    "application/*+json",
    "application/json;",
    "application/json; ",
    "application/json;;",
    "application/json; charset",
    "application/json; charset=",
    "application/json; charset=latin1",
    "application/json; charset=utf8",
    "application/json; charset=utf-16",
    "application/json; charset=utf-8x",
    'application/json; charset="utf-8',
    "application/json; charset='utf-8'",
    "application/json; charset=utf-8;",
    "application/json; charset=utf-8; charset=utf-8",
    "application/json; charset=utf-8; q=1",
    "application/json; q=1",
    "application/json; boundary=x",
    "application/json; charset=utf-8 x",
    "application/json; x=utf-8",
    "application/json charset=utf-8",
    "application/json, text/plain",
    "application/vnd.api+json; charset=latin1",
    "application/vnd.api+json; version=1",
    "application/js on",
    "application /json",
    "application/ json",
    "application//json",
    "application/json/x",
    "application/vnd(x)+json",
    "application/vnd x+json",
    "application/é+json",
    "application/vnd.\u212a+json",
    "\u212a/x+json",
    "é/json",
    "application/json\n",
    "application/json\r\n",
    "application/json\r",
    "\napplication/json",
    "application/json\x00",
    "application/json; charset=utf-8\n",
    "application/json;\ncharset=utf-8",
    "application/json; charset=utf-8\r\nX-A: b",
    "application/json\x0b",
    "application/json ",
    " application/json",
    "application/json; charset=utf‑8",
]


@pytest.mark.parametrize("media_type", REJECTED)
def test_unsupported_media_types_fail_with_the_stable_code(media_type: str) -> None:
    error = failure({"a": 1}, media_type)
    assert error.code == "request_body_media_type_unsupported"
    assert error.case_id == "case-1"
    assert error.location is None and error.name is None and error.resolver_code is None


@pytest.mark.parametrize(
    "media_type",
    [
        " application/json",
        "application/json ",
        "\tapplication/json",
        "application/json\t",
        "  application/json  ",
        " application/problem+json",
        "application/problem+json\t",
        "application/json; charset=utf-8 ",
        " application/json; charset=utf-8",
        'application/json; charset="utf-8"\t',
        "\t application/json;charset=utf-8 \t",
    ],
)
def test_leading_and_trailing_space_or_tab_is_rejected_and_nothing_is_trimmed(media_type: str) -> None:
    assert not _is_supported_media_type(media_type)
    assert failure({"a": 1}, media_type).code == "request_body_media_type_unsupported"


def test_whitespace_inside_the_value_is_still_allowed() -> None:
    assert _is_supported_media_type("application/json ; charset = utf-8")
    assert _is_supported_media_type("application/json;\tcharset=\tutf-8")


def test_an_unsupported_media_type_is_reported_before_the_value_is_serialized() -> None:
    error = failure(float("nan"), "text/plain")
    assert error.code == "request_body_media_type_unsupported"


def test_a_missing_body_is_never_checked_for_a_media_type() -> None:
    assert _prepare_body(make_case(None)) is None


# 18. Agreement with the generator ------------------------------------------------------------


def _generator_accepts(media_type: str) -> tuple[bool, str | None]:
    """Whether the real generator selects `media_type` for a request body, and the stored key."""
    document = {
        "openapi": "3.1.0",
        "info": {"title": "T", "version": "1"},
        "paths": {
            "/items": {
                "post": {
                    "requestBody": {
                        "required": True,
                        "content": {media_type: {"schema": {"type": "object"}}},
                    },
                    "responses": {"200": {"description": "ok"}},
                }
            }
        },
    }
    result = normalize_openapi_document(document)
    suite = generate_test_suite(result)
    bodies = [case.request_body for case in suite.cases if case.request_body is not None]
    if not bodies:
        return False, None
    keys = {body.media_type for body in bodies}
    assert len(keys) == 1
    return True, keys.pop()


MATRIX = sorted(set(ACCEPTED + REJECTED))
# Keys with CR, LF or NUL cannot be written as an OpenAPI key in every parser path; they are
# covered by the direct tests above, and only compared here when the generator can take them.


@pytest.mark.parametrize("media_type", MATRIX)
def test_the_preparer_accepts_exactly_what_the_generator_selects(media_type: str) -> None:
    selected, stored = _generator_accepts(media_type)
    if selected:
        assert stored == media_type
    assert _is_supported_media_type(media_type) == selected


@pytest.mark.parametrize(
    "media_type",
    [
        " application/json",
        "application/json ",
        "\tapplication/json",
        "application/json\t",
        " application/vnd.api+json; charset=utf-8",
        'application/json; charset="utf-8"\t',
    ],
)
def test_the_generator_accepts_edge_whitespace_and_request_preparation_intentionally_does_not(
    media_type: str,
) -> None:
    selected, stored = _generator_accepts(media_type)
    assert selected is True and stored == media_type
    assert _is_supported_media_type(media_type) is False
    assert failure({}, stored).code == "request_body_media_type_unsupported"


@pytest.mark.parametrize("media_type", [m for m in MATRIX if m == m.strip(" \t")])
def test_without_edge_whitespace_the_two_rules_never_differ(media_type: str) -> None:
    assert _is_supported_media_type(media_type) == _generator_accepts(media_type)[0]


# 19-20. Error shape and argument types ---------------------------------------------------------


def test_errors_carry_the_case_id_and_no_location_or_name() -> None:
    for body in (
        GeneratedBody(media_type="text/plain", value="x"),
        GeneratedBody(media_type=JSON, value=float("nan")),
    ):
        with pytest.raises(RequestPreparationError) as info:
            _prepare_body(make_case(body, case_id="abc-123"))
        error = info.value
        assert error.case_id == "abc-123"
        assert error.location is None and error.name is None and error.resolver_code is None
        assert error.code in {"request_body_media_type_unsupported", "request_body_not_serializable"}
        assert error.message and str(error) == error.message


@pytest.mark.parametrize(
    ("value", "media_type"),
    [
        ("SECRET-VALUE-123", "text/plain"),
        ({"password": "SECRET-VALUE-123", "n": float("nan")}, JSON),
        ({"password": "SECRET-VALUE-123", "n": float("nan")}, "text/plain"),
        (["SECRET-VALUE-123", "\ud800"], JSON),
        ({"SECRET-VALUE-123\ud800": 1}, JSON),
        ([["SECRET-VALUE-123"]] * 1, " application/json"),
    ],
)
def test_error_messages_and_chained_exceptions_do_not_contain_the_body(value: Any, media_type: str) -> None:
    error = failure(value, media_type)
    assert "SECRET" not in error.message and "SECRET" not in str(error) and "SECRET" not in repr(error)
    assert error.__cause__ is None and error.__context__ is None


@pytest.mark.parametrize("argument", [None, "case", {}, 1, GeneratedBody(media_type=JSON, value=1)])
def test_a_wrong_argument_type_raises_type_error(argument: Any) -> None:
    with pytest.raises(TypeError):
        _prepare_body(argument)


def test_a_wrong_type_is_a_type_error_and_not_a_preparation_error() -> None:
    with pytest.raises(TypeError) as info:
        _prepare_body(None)  # type: ignore[arg-type]
    assert not isinstance(info.value, RequestPreparationError)


# Scope ----------------------------------------------------------------------------------------


def test_body_preparation_stays_internal_and_does_not_touch_the_prepared_request_model() -> None:
    import app.services.request_preparation as package

    assert package.__all__ == ["PreparedRequest", "RequestPreparationError"]
    assert not hasattr(package, "PreparedBody") and not hasattr(package, "_prepare_body")
    assert set(package.PreparedRequest.model_fields) == {"method", "url", "headers", "cookies", "body"}


def test_the_content_type_is_not_added_to_any_header() -> None:
    case = make_case(GeneratedBody(media_type=JSON, value={}))
    assert case.parameters == ()
    result = _prepare_body(case)
    assert result is not None and result.content_type == JSON


# Real normalizer and generator ------------------------------------------------------------------


def _document(schema: Any, media_type: str = JSON, required: bool = True) -> dict[str, Any]:
    media: dict[str, Any] = {} if schema is None else {"schema": schema}
    return {
        "openapi": "3.1.0",
        "info": {"title": "T", "version": "1"},
        "paths": {
            "/items": {
                "post": {
                    "requestBody": {"required": required, "content": {media_type: media}},
                    "responses": {"200": {"description": "ok"}},
                }
            }
        },
    }


def _prepare_all(document: dict[str, Any]) -> list[tuple[GeneratedTestCase, PreparedBody | None]]:
    suite = generate_test_suite(normalize_openapi_document(document))
    assert suite.cases
    return [(case, _prepare_body(case)) for case in suite.cases]


def test_generated_cases_prepare_with_a_body_or_without_one() -> None:
    schema = {
        "type": "object",
        "required": ["name", "tags"],
        "properties": {
            "name": {"type": "string", "enum": ["é日"]},
            "tags": {"type": "array", "items": {"type": "string"}, "minItems": 1},
            "ok": {"type": "boolean"},
            "n": {"type": "integer", "minimum": 1, "maximum": 3},
        },
    }
    outcomes = _prepare_all(_document(schema))
    assert any(prepared is None and case.request_body is None for case, prepared in outcomes)
    with_body = [(case, prepared) for case, prepared in outcomes if prepared is not None]
    assert with_body
    for case, prepared in with_body:
        assert case.request_body is not None
        assert prepared.content_type == case.request_body.media_type == JSON
        assert prepared.content.decode("utf-8")
    assert any("é日".encode() in prepared.content for _, prepared in with_body)
    assert all(b"\\u" not in prepared.content for _, prepared in with_body if "é日".encode() in prepared.content)


def test_a_generated_json_null_body_is_null_bytes_and_a_missing_body_is_none() -> None:
    for schema in ({"type": "null"}, {"enum": [None]}, None):
        outcomes = _prepare_all(_document(schema, required=False))
        present = [prepared for case, prepared in outcomes if case.request_body is not None]
        absent = [prepared for case, prepared in outcomes if case.request_body is None]
        assert present and all(p is not None and p.content == b"null" for p in present)
        assert absent and all(p is None for p in absent)


def test_a_generated_plus_json_media_type_is_kept_verbatim() -> None:
    media_type = "application/Problem+JSON; charset=UTF-8"
    outcomes = _prepare_all(_document({"type": "object"}, media_type))
    prepared = [p for _, p in outcomes if p is not None]
    assert prepared and {p.content_type for p in prepared} == {media_type}


def test_a_generated_optional_body_gives_both_an_empty_object_and_no_body() -> None:
    outcomes = _prepare_all(_document({"type": "object"}, required=False))
    kinds = {None if p is None else p.content for _, p in outcomes}
    assert None in kinds and b"{}" in kinds


def test_a_generated_lone_surrogate_enum_fails_closed() -> None:
    schema = {"type": "string", "enum": ["\ud800x"]}
    suite = generate_test_suite(normalize_openapi_document(_document(schema)))
    failed = 0
    for case in suite.cases:
        try:
            _prepare_body(case)
        except RequestPreparationError as error:
            assert error.code == "request_body_not_serializable" and error.case_id == case.case_id
            failed += 1
    assert failed
