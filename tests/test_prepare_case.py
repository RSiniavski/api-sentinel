"""Request preparation: the atomic prepare_case operation."""

from __future__ import annotations

from typing import Any

import pytest

import app.services.request_preparation as package
from app.services.openapi import normalize_openapi_document
from app.services.openapi.parameter_serialization import (
    EndpointParameterSerialization,
    ResolvedParameter,
    resolve_parameter_serialization,
)
from app.services.request_preparation import (
    PreparedCase,
    PreparedRequest,
    RequestPreparationError,
    prepare_case,
)
from app.services.test_generation import generate_test_suite
from app.services.test_generation.models import GeneratedBody, GeneratedParameterValue, GeneratedTestCase

BASE = "https://api.example.com/v1"
DEFAULT_STYLE = {"header": "simple", "cookie": "form", "query": "form", "path": "simple"}
Param = tuple[str, str, Any]


def make_case(
    params: list[Param] | None = None,
    body: GeneratedBody | None = None,
    path: str = "/items/{id}",
    method: str = "post",
    category: str = "positive",
    **extra: Any,
) -> GeneratedTestCase:
    return GeneratedTestCase(
        case_id="case-1",
        category=category,
        path=path,
        method=method,
        parameters=tuple(
            GeneratedParameterValue(name=n, location=loc, value=v, provenance=())  # type: ignore[arg-type]
            for n, loc, v in (params if params is not None else [("id", "path", 7)])
        ),
        request_body=body,
        security=None,
        response_expectations=(),
        provenance=("p1",),
        **extra,
    )


def serialization_for(case: GeneratedTestCase, path: str | None = None, method: str | None = None) -> Any:
    seen: dict[tuple[str, str], ResolvedParameter] = {}
    for item in case.parameters:
        key = (item.location, item.name.lower() if item.location == "header" else item.name)
        seen.setdefault(
            key,
            ResolvedParameter(
                name=item.name,
                location=item.location,
                style=DEFAULT_STYLE[item.location],  # type: ignore[arg-type]
                explode=False,
                allow_reserved=False,
            ),
        )
    return EndpointParameterSerialization(
        path=path or case.path, method=method or case.method, parameters=tuple(seen.values())
    )


def run(case: GeneratedTestCase, base_url: str = BASE) -> PreparedCase:
    return prepare_case(case, serialization_for(case), base_url)


def code_of(case: GeneratedTestCase, serialization: Any = None, base_url: str = BASE) -> RequestPreparationError:
    with pytest.raises(RequestPreparationError) as info:
        prepare_case(case, serialization or serialization_for(case), base_url)
    return info.value


FULL = [
    ("id", "path", 7),
    ("q", "query", "a b"),
    ("n", "query", 3),
    ("X-Trace", "header", "t1"),
    ("X-Other", "header", "é"),
    ("sid", "cookie", "abc"),
    ("tok", "cookie", "d.e"),
]
JSON = "application/json"


# 1-4. Success -------------------------------------------------------------------------------


def test_a_full_case_prepares_every_part() -> None:
    case = make_case(FULL, GeneratedBody(media_type=JSON, value={"b": [1, None], "a": "é"}))
    prepared = run(case)
    assert isinstance(prepared, PreparedCase) and isinstance(prepared.request, PreparedRequest)
    assert prepared.request.method == "POST"
    assert prepared.request.url == f"{BASE}/items/7?q=a%20b&n=3"
    assert prepared.request.headers == (("X-Trace", "t1"), ("X-Other", "é"), ("Content-Type", JSON))
    assert prepared.request.cookies == (("sid", "abc"), ("tok", "d.e"))
    assert prepared.request.body == '{"b":[1,null],"a":"é"}'.encode()


@pytest.mark.parametrize("method", ["get", "put", "post", "delete", "options", "head", "patch", "trace"])
def test_the_method_is_uppercase(method: str) -> None:
    assert run(make_case(method=method)).request.method == method.upper()


def test_content_type_is_appended_after_all_parameter_headers_and_is_verbatim() -> None:
    media_type = "Application/Problem+JSON ; Charset=\"UTF-8\""
    case = make_case(
        [("id", "path", 1), ("B-Header", "header", "1"), ("a-header", "header", "2")],
        GeneratedBody(media_type=media_type, value={}),
    )
    headers = run(case).request.headers
    assert headers == (("B-Header", "1"), ("a-header", "2"), ("Content-Type", media_type))
    assert [name for name, _ in headers].count("Content-Type") == 1


def test_no_accept_or_other_header_is_added() -> None:
    assert run(make_case()).request.headers == ()
    assert run(make_case(body=GeneratedBody(media_type=JSON, value=1))).request.headers == (
        ("Content-Type", JSON),
    )


def test_query_header_and_cookie_order_follow_the_case() -> None:
    params: list[Param] = [
        ("id", "path", 1),
        ("z", "query", "1"),
        ("Z-H", "header", "a"),
        ("b", "cookie", "1"),
        ("a", "query", "2"),
        ("A-H", "header", "b"),
        ("a", "cookie", "2"),
    ]
    request = run(make_case(params)).request
    assert request.url.endswith("?z=1&a=2")
    assert [n for n, _ in request.headers] == ["Z-H", "A-H"]
    assert [n for n, _ in request.cookies] == ["b", "a"]


# 5-7. Body ----------------------------------------------------------------------------------


def test_no_body_gives_none_and_no_content_type() -> None:
    prepared = run(make_case(body=None))
    assert prepared.request.body is None
    assert all(name.lower() != "content-type" for name, _ in prepared.request.headers)


def test_a_json_null_body_is_the_null_bytes_with_a_content_type() -> None:
    prepared = run(make_case(body=GeneratedBody(media_type=JSON, value=None)))
    assert prepared.request.body == b"null"
    assert prepared.request.headers == (("Content-Type", JSON),)


def test_empty_values_are_bodies_and_not_absent() -> None:
    for value, expected in (("", b'""'), ([], b"[]"), ({}, b"{}")):
        assert run(make_case(body=GeneratedBody(media_type=JSON, value=value))).request.body == expected


@pytest.mark.parametrize("name", ["Content-Type", "content-type", "CONTENT-TYPE"])
def test_a_content_type_parameter_is_still_rejected(name: str) -> None:
    case = make_case([("id", "path", 1), (name, "header", "text/plain")], GeneratedBody(media_type=JSON, value={}))
    error = code_of(case)
    assert error.code == "header_conflict" and error.name == name and error.location == "header"


# 8. Each stage propagates its own error --------------------------------------------------------


def test_a_url_failure_propagates_unchanged() -> None:
    error = code_of(make_case(), base_url="ftp://x")
    assert (error.code, error.case_id, error.location, error.name) == ("base_url_invalid", "case-1", None, None)


def test_a_path_parameter_failure_propagates_with_its_metadata() -> None:
    error = code_of(make_case([("id", "path", "")]))
    assert (error.code, error.location, error.name) == ("path_parameter_empty", "path", "id")


def test_a_header_failure_propagates_with_its_metadata() -> None:
    error = code_of(make_case([("id", "path", 1), ("Bad Name", "header", "x")]))
    assert (error.code, error.location, error.name) == ("header_name_invalid", "header", "Bad Name")


def test_a_cookie_failure_propagates_with_its_metadata() -> None:
    error = code_of(make_case([("id", "path", 1), ("c", "cookie", "a;b")]))
    assert (error.code, error.location, error.name) == ("cookie_value_invalid", "cookie", "c")


def test_a_body_media_type_failure_propagates() -> None:
    error = code_of(make_case(body=GeneratedBody(media_type="text/plain", value="x")))
    assert (error.code, error.case_id, error.location, error.name) == (
        "request_body_media_type_unsupported",
        "case-1",
        None,
        None,
    )


def test_a_body_serialization_failure_propagates() -> None:
    error = code_of(make_case(body=GeneratedBody(media_type=JSON, value={"a": float("nan")})))
    assert error.code == "request_body_not_serializable" and error.case_id == "case-1"


def test_the_resolver_code_is_preserved() -> None:
    case = make_case([("id", "path", 1), ("X-Form", "header", "a")])
    from app.services.openapi.parameter_serialization import UnsupportedParameter

    serialization = EndpointParameterSerialization(
        path=case.path,
        method=case.method,
        parameters=serialization_for(case).parameters[:1],
        unsupported=(
            UnsupportedParameter(
                name="X-Form", location="header", code="parameter_style_invalid", message="not supported"
            ),
        ),
    )
    error = code_of(case, serialization)
    assert error.code == "parameter_serialization_unsupported"
    assert error.resolver_code == "parameter_style_invalid"
    assert (error.location, error.name) == ("header", "X-Form")


def test_the_same_error_class_and_message_as_the_component_raises() -> None:
    from app.services.request_preparation.url_preparation import _prepare_url

    case = make_case()
    serialization = serialization_for(case)
    with pytest.raises(RequestPreparationError) as direct:
        _prepare_url(case, serialization, "ftp://x")
    error = code_of(case, serialization, "ftp://x")
    assert type(error) is RequestPreparationError
    assert (error.code, error.message, error.case_id) == (direct.value.code, direct.value.message, direct.value.case_id)


# 9. Atomicity ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "case",
    [
        make_case([("id", "path", "")]),
        make_case([("id", "path", 1), ("Bad Name", "header", "x")]),
        make_case([("id", "path", 1), ("c", "cookie", "a;b")]),
        make_case(body=GeneratedBody(media_type="text/plain", value="x")),
    ],
)
def test_a_failure_returns_nothing_and_leaves_the_case_unchanged(case: GeneratedTestCase) -> None:
    before = case.model_dump()
    result: Any = None
    with pytest.raises(RequestPreparationError):
        result = prepare_case(case, serialization_for(case), BASE)
    assert result is None
    assert case.model_dump() == before


# 10-11. Order ---------------------------------------------------------------------------------


def test_the_stage_order_is_url_then_headers_then_cookies_then_body() -> None:
    bad_body = GeneratedBody(media_type="text/plain", value="x")
    every = [("id", "path", ""), ("Bad Name", "header", "x"), ("c", "cookie", "a;b")]
    assert code_of(make_case(every, bad_body)).code == "path_parameter_empty"
    assert code_of(make_case(every[1:] + [("id", "path", 1)], bad_body)).code == "header_name_invalid"
    assert code_of(make_case([("id", "path", 1), every[2]], bad_body)).code == "cookie_value_invalid"
    assert code_of(make_case(body=bad_body)).code == "request_body_media_type_unsupported"


def test_a_bad_base_url_is_reported_before_header_cookie_and_body_errors() -> None:
    case = make_case([("id", "path", 1), ("Bad Name", "header", "x")], GeneratedBody(media_type="x/y", value=1))
    assert code_of(case, base_url="").code == "base_url_invalid"


@pytest.mark.parametrize(
    "case",
    [
        make_case([("id", "path", 1), ("Bad Name", "header", "x")]),
        make_case([("id", "path", 1), ("c", "cookie", "a;b")]),
        make_case(body=GeneratedBody(media_type="text/plain", value="x")),
        make_case([("id", "path", 1), ("Content-Type", "header", "x")]),
    ],
)
def test_an_endpoint_mismatch_is_reported_before_every_other_error(case: GeneratedTestCase) -> None:
    for wrong in (
        serialization_for(case, path="/other/{id}"),
        serialization_for(case, method="get"),
    ):
        error = code_of(case, wrong)
        assert error.code == "case_endpoint_mismatch" and error.case_id == "case-1"


# 12-14. Case context and determinism ----------------------------------------------------------


def test_the_original_case_instance_is_retained_with_its_context() -> None:
    case = make_case(
        FULL,
        GeneratedBody(media_type=JSON, value={}),
        expected_outcome="request_rejection_status_unspecified",
        violated_constraint="type",
        affected_property="/a",
        category="negative",
    )
    before = case.model_dump()
    prepared = run(case)
    assert prepared.case is case
    assert (prepared.case.case_id, prepared.case.category) == ("case-1", "negative")
    assert (prepared.case.path, prepared.case.method) == ("/items/{id}", "post")
    assert prepared.case.expected_outcome == "request_rejection_status_unspecified"
    assert prepared.case.violated_constraint == "type" and prepared.case.affected_property == "/a"
    assert prepared.case.provenance == ("p1",)
    assert prepared.case.response_expectations == ()
    assert case.model_dump() == before


def test_repeated_calls_give_equal_results() -> None:
    case = make_case(FULL, GeneratedBody(media_type=JSON, value={"b": 1, "a": [None]}))
    serialization = serialization_for(case)
    results = [prepare_case(case, serialization, BASE) for _ in range(3)]
    assert results[0] == results[1] == results[2]
    assert results[0].request is not results[1].request
    assert results[0].request.body == results[1].request.body


# 15. Model strictness ---------------------------------------------------------------------------


def test_prepared_case_is_frozen_strict_and_closed() -> None:
    prepared = run(make_case())
    with pytest.raises(Exception):
        prepared.request = prepared.request  # type: ignore[misc]
    with pytest.raises(Exception):
        prepared.case = prepared.case  # type: ignore[misc]
    with pytest.raises(Exception):
        PreparedCase(request=prepared.request, case=prepared.case, run_id="x")  # type: ignore[call-arg]
    with pytest.raises(Exception):
        PreparedCase(request=prepared.request)  # type: ignore[call-arg]
    with pytest.raises(Exception):
        PreparedCase(request="request", case=prepared.case)  # type: ignore[arg-type]
    with pytest.raises(Exception):
        PreparedCase(request=prepared.request, case="case")  # type: ignore[arg-type]
    assert set(PreparedCase.model_fields) == {"request", "case"}


def test_the_prepared_request_model_is_unchanged() -> None:
    assert set(PreparedRequest.model_fields) == {"method", "url", "headers", "cookies", "body"}


# 16. Arguments and exports ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "arguments",
    [
        (None, "ser", BASE),
        ("case", None, BASE),
        ("case", "ser", None),
        ("case", "ser", b"https://x"),
    ],
)
def test_wrong_argument_types_raise_type_error(arguments: tuple[Any, Any, Any]) -> None:
    case = make_case()
    case_arg, ser_arg, base_arg = arguments
    with pytest.raises(TypeError):
        prepare_case(
            case if case_arg == "case" else case_arg,
            serialization_for(case) if ser_arg == "ser" else ser_arg,
            base_arg,
        )


def test_the_package_exports_the_public_names_and_no_internal_function() -> None:
    assert sorted(package.__all__) == ["PreparedCase", "PreparedRequest", "RequestPreparationError", "prepare_case"]
    for name in package.__all__:
        assert hasattr(package, name)
    assert package.prepare_case is prepare_case and package.PreparedCase is PreparedCase
    for hidden in ("_prepare_url", "_prepare_headers", "_prepare_cookies", "_prepare_body", "PreparedBody"):
        assert hidden not in package.__all__


# Real normalizer, generator and resolver -------------------------------------------------------------


def _document() -> dict[str, Any]:
    return {
        "openapi": "3.1.0",
        "info": {"title": "T", "version": "1"},
        "paths": {
            "/items/{id}": {
                "post": {
                    "parameters": [
                        {"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}},
                        {"name": "q", "in": "query", "required": True, "schema": {"type": "string", "enum": ["a b"]}},
                        {"name": "X-Trace", "in": "header", "required": True, "schema": {"type": "string", "enum": ["t1"]}},
                        {"name": "sid", "in": "cookie", "required": True, "schema": {"type": "string", "enum": ["abc"]}},
                    ],
                    "requestBody": {
                        "required": False,
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "required": ["name"],
                                    "properties": {"name": {"type": "string", "enum": ["é"]}},
                                }
                            }
                        },
                    },
                    "responses": {"200": {"description": "ok", "content": {"application/json": {"schema": {"type": "object"}}}}},
                }
            },
            "/nullbody": {
                "put": {
                    "requestBody": {"required": False, "content": {"application/json": {"schema": {"type": "null"}}}},
                    "responses": {"200": {"description": "ok"}},
                }
            },
        },
    }


def test_every_generated_case_prepares_or_fails_with_a_stable_code() -> None:
    result = normalize_openapi_document(_document())
    suite = generate_test_suite(result)
    serializations = {
        (endpoint.path, endpoint.method): resolve_parameter_serialization(result.api, endpoint)
        for endpoint in result.api.endpoints
    }
    prepared: list[PreparedCase] = []
    codes: set[str] = set()
    for case in suite.cases:
        try:
            outcome = prepare_case(case, serializations[(case.path, case.method)], BASE)
        except RequestPreparationError as error:
            assert error.case_id == case.case_id
            codes.add(error.code)
            continue
        assert outcome.case is case
        assert outcome.request.method == case.method.upper()
        assert outcome.request.url.startswith(BASE + "/")
        has_body = case.request_body is not None
        assert (outcome.request.body is not None) == has_body
        content_types = [v for n, v in outcome.request.headers if n == "Content-Type"]
        assert content_types == ([case.request_body.media_type] if case.request_body else [])
        prepared.append(outcome)
        assert prepare_case(case, serializations[(case.path, case.method)], BASE) == outcome
    assert prepared
    assert any(p.request.body is None for p in prepared if p.case.path == "/items/{id}")
    assert any(p.request.body == '{"name":"é"}'.encode() for p in prepared)
    assert any(p.request.body == b"null" and p.request.headers == (("Content-Type", JSON),) for p in prepared)
    assert any(p.request.body is None and p.case.path == "/nullbody" for p in prepared)
    assert {p.request.headers[0] for p in prepared if p.case.path == "/items/{id}" and p.request.headers} >= {
        ("X-Trace", "t1")
    }
