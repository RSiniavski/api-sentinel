"""HTTP execution: per-case and suite-level result models."""

from __future__ import annotations

from typing import Any, get_args

import pytest
from pydantic import ValidationError

import app.services.http_execution as package
from app.services.http_execution import (
    CaseRunResult,
    ExecutionResult,
    HttpResponse,
    PreparationFailure,
    SuiteRunResult,
    TransportFailure,
)
from app.services.http_execution.run_models import ENDPOINT_NOT_FOUND_CODE, PreparationFailureSource
from app.services.request_preparation import PreparedCase, PreparedRequest
from app.services.test_generation.models import GeneratedTestCase

# Fixtures ----------------------------------------------------------------------------------------


def make_case(case_id: str = "case-1", path: str = "/items/{id}", method: str = "get") -> GeneratedTestCase:
    return GeneratedTestCase(
        case_id=case_id,
        category="positive",
        path=path,
        method=method,
        parameters=(),
        request_body=None,
        security=None,
        response_expectations=(),
        provenance=("p1",),
    )


def prepared_for(case: GeneratedTestCase) -> PreparedCase:
    request = PreparedRequest(
        method=case.method.upper(), url="https://api.example.com/v1/items/1", headers=(), cookies=(), body=None
    )
    return PreparedCase(request=request, case=case)


def response() -> HttpResponse:
    return HttpResponse(
        status_code=200,
        reason_phrase="OK",
        http_version="HTTP/1.1",
        headers=((b"Content-Type", b"application/json"),),
        body=b"{}",
        url="https://api.example.com/v1/items/1",
        elapsed_seconds=0.1,
        body_complete=True,
    )


def execution_for(case: GeneratedTestCase, **changes: Any) -> ExecutionResult:
    values: dict[str, Any] = {"prepared": prepared_for(case), "response": response()}
    values.update(changes)
    return ExecutionResult(**values)


def failed(source: str = "request_preparation", code: str = "header_name_invalid", **extra: Any) -> PreparationFailure:
    return PreparationFailure(source=source, code=code, **extra)  # type: ignore[arg-type]


def executed(index: int = 0, case: GeneratedTestCase | None = None) -> CaseRunResult:
    case = case or make_case()
    return CaseRunResult(index=index, case=case, execution=execution_for(case))


def rejected(index: int = 0, case: GeneratedTestCase | None = None) -> CaseRunResult:
    return CaseRunResult(index=index, case=case or make_case(), preparation_failure=failed())


def suite(results: tuple[CaseRunResult, ...] = (), **changes: Any) -> SuiteRunResult:
    values: dict[str, Any] = {
        "api_title": "Pets",
        "api_version": "1.2.3",
        "openapi_version": "3.1.0",
        "base_url": "https://api.example.com/v1",
        "results": results,
    }
    values.update(changes)
    return SuiteRunResult(**values)


# PreparationFailure ------------------------------------------------------------------------------

SOURCES = ["endpoint_lookup", "parameter_resolution", "request_preparation", "authentication"]


def test_the_sources_are_exactly_the_approved_set() -> None:
    assert list(get_args(PreparationFailureSource)) == SOURCES


@pytest.mark.parametrize("source", ["parameter_resolution", "request_preparation"])
def test_valid_sources_with_stable_codes(source: str) -> None:
    value = failed(source, "parameter_schema_unsupported")
    assert (value.source, value.code) == (source, "parameter_schema_unsupported")


def test_an_endpoint_lookup_failure_has_the_documented_code() -> None:
    assert ENDPOINT_NOT_FOUND_CODE == "endpoint_not_found"
    value = failed("endpoint_lookup", ENDPOINT_NOT_FOUND_CODE)
    assert value.source == "endpoint_lookup" and value.code == "endpoint_not_found"
    for other in ("header_name_invalid", "case_endpoint_mismatch", "endpoint_missing"):
        with pytest.raises(ValidationError, match="endpoint_not_found"):
            failed("endpoint_lookup", other)


@pytest.mark.parametrize("source", ["", "lookup", "Request_Preparation", "request-preparation", "http", None, 1])
def test_invalid_sources_are_rejected(source: Any) -> None:
    with pytest.raises(ValidationError) as info:
        PreparationFailure(source=source, code="header_name_invalid")
    assert info.value.errors()[0]["loc"] == ("source",)


@pytest.mark.parametrize(
    "code",
    [
        "path_segment_unsafe",
        "header_conflict",
        "case_endpoint_mismatch",
        "request_body_not_serializable",
        "parameter_reference_cycle",
        "x",
        "a1_b2",
    ],
)
def test_the_existing_stable_codes_are_accepted(code: str) -> None:
    assert failed(code=code).code == code


@pytest.mark.parametrize(
    "code",
    [
        "",
        " ",
        "Header_Name",
        "header name invalid",
        "header-name",
        "1header",
        "_header",
        "header_name_invalid ",
        "header_name_invalid\n",
        "The prepared path '/a/../b' is unsafe.",
        "https://user:password@host/x?token=abc",
        "Authorization: Bearer abc",
        "é",
        None,
        1,
        b"code",
    ],
)
def test_a_code_must_be_a_stable_identifier_and_never_free_text(code: Any) -> None:
    with pytest.raises(ValidationError) as info:
        PreparationFailure(source="request_preparation", code=code)
    assert info.value.errors()[0]["loc"] == ("code",)


@pytest.mark.parametrize("bad", ["", "Bad Code", "a-b", "text: with value", "é", 1])
def test_a_resolver_code_must_be_a_stable_identifier_too(bad: Any) -> None:
    with pytest.raises(ValidationError) as info:
        failed(resolver_code=bad)
    assert info.value.errors()[0]["loc"] == ("resolver_code",)


def test_optional_metadata_defaults_to_none_and_can_be_set() -> None:
    bare = failed()
    assert (bare.location, bare.name, bare.resolver_code) == (None, None, None)
    full = failed(code="parameter_serialization_unsupported", location="header", name="X-Form", resolver_code="parameter_style_unsupported")
    assert (full.location, full.name, full.resolver_code) == ("header", "X-Form", "parameter_style_unsupported")
    assert failed(location=None, name=None, resolver_code=None) == bare


def test_resolver_code_is_rejected_for_endpoint_lookup() -> None:
    with pytest.raises(ValidationError, match="only for a request_preparation"):
        failed("endpoint_lookup", ENDPOINT_NOT_FOUND_CODE, resolver_code="parameter_schema_unsupported")


def test_resolver_code_is_rejected_for_parameter_resolution() -> None:
    with pytest.raises(ValidationError, match="only for a request_preparation"):
        failed("parameter_resolution", "parameter_schema_unsupported", resolver_code="parameter_schema_unsupported")


def test_resolver_code_is_accepted_for_request_preparation() -> None:
    value = failed("request_preparation", "parameter_serialization_unsupported", resolver_code="parameter_style_unsupported")
    assert value.resolver_code == "parameter_style_unsupported"


@pytest.mark.parametrize(
    ("source", "code"),
    [
        ("endpoint_lookup", ENDPOINT_NOT_FOUND_CODE),
        ("parameter_resolution", "parameter_schema_unsupported"),
        ("request_preparation", "header_name_invalid"),
    ],
)
def test_no_resolver_code_is_accepted_for_every_source(source: str, code: str) -> None:
    assert failed(source, code).resolver_code is None
    assert failed(source, code, resolver_code=None).resolver_code is None


@pytest.mark.parametrize("field", ["location", "name"])
@pytest.mark.parametrize("value", [1, b"x", ["x"], True])
def test_location_and_name_must_be_strings_or_none(field: str, value: Any) -> None:
    with pytest.raises(ValidationError) as info:
        failed(**{field: value})
    assert info.value.errors()[0]["loc"] == (field,)


def test_the_failure_has_no_message_exception_or_value_fields() -> None:
    assert list(PreparationFailure.model_fields) == ["source", "code", "location", "name", "resolver_code"]
    for name in ("message", "exception", "exception_type", "value", "url", "headers", "cookies", "body", "traceback"):
        with pytest.raises(ValidationError) as info:
            failed(**{name: "x"})
        assert info.value.errors()[0]["type"] == "extra_forbidden"


def test_the_failure_is_frozen_and_strict() -> None:
    value = failed()
    with pytest.raises(ValidationError):
        value.code = "other_code"  # type: ignore[misc]
    with pytest.raises(ValidationError):
        value.source = "endpoint_lookup"  # type: ignore[misc]
    config = PreparationFailure.model_config
    assert (config.get("strict"), config.get("frozen"), config.get("extra")) == (True, True, "forbid")


def test_a_rejected_value_is_not_in_the_rendered_validation_error() -> None:
    secret = "https://user:PASSWORD123@api.example.com/x?api_key=QUERYSECRET"
    with pytest.raises(ValidationError) as info:
        failed(code=secret)
    assert "PASSWORD123" not in str(info.value) and "QUERYSECRET" not in repr(info.value)


# CaseRunResult -----------------------------------------------------------------------------------


def test_a_case_with_an_execution_is_valid() -> None:
    case = make_case()
    result = CaseRunResult(index=0, case=case, execution=execution_for(case))
    assert result.preparation_failure is None and result.execution is not None


def test_a_case_with_a_preparation_failure_is_valid() -> None:
    case = make_case()
    result = CaseRunResult(index=3, case=case, preparation_failure=failed("endpoint_lookup", "endpoint_not_found"))
    assert result.execution is None and result.index == 3
    assert result.preparation_failure is not None and result.preparation_failure.source == "endpoint_lookup"


def test_every_kind_of_execution_result_is_accepted() -> None:
    case = make_case()
    complete = execution_for(case)
    partial = execution_for(
        case,
        response=response().model_copy(update={"body_complete": False}),
        failure=TransportFailure(
            code="response_too_large", message="The response body exceeded the size limit.", phase="receive"
        ),
    )
    refused = ExecutionResult(
        prepared=prepared_for(case),
        failure=TransportFailure(code="connect_timeout", message="The connection was not established in time.", phase="connect"),
    )
    for execution in (complete, partial, refused):
        assert CaseRunResult(index=0, case=case, execution=execution).execution is execution


def test_neither_outcome_is_rejected() -> None:
    with pytest.raises(ValidationError, match="exactly one of preparation_failure and execution"):
        CaseRunResult(index=0, case=make_case())
    with pytest.raises(ValidationError, match="exactly one"):
        CaseRunResult(index=0, case=make_case(), preparation_failure=None, execution=None)


def test_both_outcomes_are_rejected() -> None:
    case = make_case()
    with pytest.raises(ValidationError, match="exactly one of preparation_failure and execution"):
        CaseRunResult(index=0, case=case, preparation_failure=failed(), execution=execution_for(case))


def test_the_exact_case_instance_is_preserved() -> None:
    case = make_case()
    assert executed(case=case).case is case
    assert rejected(case=case).case is case
    result = CaseRunResult(index=0, case=case, execution=execution_for(case))
    assert result.case is case and result.execution is not None and result.execution.prepared.case is case


def test_an_equal_but_different_case_object_is_rejected() -> None:
    case = make_case()
    twin = make_case()
    assert twin == case and twin is not case
    with pytest.raises(ValidationError, match="same object"):
        CaseRunResult(index=0, case=twin, execution=execution_for(case))
    with pytest.raises(ValidationError, match="same object"):
        CaseRunResult(index=0, case=case, execution=execution_for(twin))


def test_a_copied_case_is_rejected_too() -> None:
    case = make_case()
    with pytest.raises(ValidationError, match="same object"):
        CaseRunResult(index=0, case=case.model_copy(deep=True), execution=execution_for(case))
    with pytest.raises(ValidationError, match="same object"):
        CaseRunResult(index=0, case=case.model_copy(), execution=execution_for(case))


def test_a_different_case_with_the_same_case_id_is_rejected() -> None:
    first = make_case("same-id", path="/a")
    second = make_case("same-id", path="/b")
    assert first.case_id == second.case_id and first != second
    with pytest.raises(ValidationError, match="same object"):
        CaseRunResult(index=0, case=first, execution=execution_for(second))


@pytest.mark.parametrize("index", [0, 1, 7, 49_999])
def test_valid_indexes(index: int) -> None:
    assert rejected(index).index == index


@pytest.mark.parametrize("index", [-1, -100, 1.0, 1.5, "0", None, True, False])
def test_invalid_indexes_are_rejected(index: Any) -> None:
    with pytest.raises(ValidationError) as info:
        CaseRunResult(index=index, case=make_case(), preparation_failure=failed())
    assert info.value.errors()[0]["loc"] == ("index",)


def test_the_case_result_is_frozen_closed_and_strict() -> None:
    result = rejected()
    with pytest.raises(ValidationError):
        result.index = 1  # type: ignore[misc]
    with pytest.raises(ValidationError):
        result.execution = None  # type: ignore[misc]
    with pytest.raises(ValidationError) as info:
        CaseRunResult(index=0, case=make_case(), preparation_failure=failed(), passed=True)  # type: ignore[call-arg]
    assert info.value.errors()[0]["type"] == "extra_forbidden"
    with pytest.raises(ValidationError):
        CaseRunResult(index=0, case="case", preparation_failure=failed())  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        CaseRunResult(index=0, case=make_case(), preparation_failure="failed")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        CaseRunResult(index=0, case=make_case(), execution="executed")  # type: ignore[arg-type]
    assert list(CaseRunResult.model_fields) == ["index", "case", "preparation_failure", "execution"]


# SuiteRunResult ----------------------------------------------------------------------------------


def test_an_empty_suite_result_is_valid() -> None:
    result = suite(())
    assert result.results == () and result.base_url == "https://api.example.com/v1"
    assert (result.api_title, result.api_version, result.openapi_version) == ("Pets", "1.2.3", "3.1.0")


def test_contiguous_indexes_in_order_are_valid_and_the_order_is_kept() -> None:
    cases = [make_case(f"c{i}", path=f"/p{i}") for i in range(4)]
    results = (rejected(0, cases[0]), executed(1, cases[1]), rejected(2, cases[2]), executed(3, cases[3]))
    value = suite(results)
    assert value.results == results
    assert [r.index for r in value.results] == [0, 1, 2, 3]
    assert [r.case for r in value.results] == cases
    assert all(r.case is c for r, c in zip(value.results, cases))


@pytest.mark.parametrize(
    "indexes",
    [[1], [1, 0], [0, 2], [0, 0], [0, 1, 1], [1, 2, 3], [0, 1, 3], [2, 1, 0], [0, 2, 1]],
)
def test_indexes_that_are_not_the_positions_are_rejected(indexes: list[int]) -> None:
    results = tuple(rejected(i, make_case(f"c{n}")) for n, i in enumerate(indexes))
    with pytest.raises(ValidationError, match="index equal to position"):
        suite(results)


def test_duplicate_case_ids_are_allowed() -> None:
    first, second = make_case("dup", path="/a"), make_case("dup", path="/b")
    value = suite((rejected(0, first), executed(1, second)))
    assert [r.case.case_id for r in value.results] == ["dup", "dup"]
    assert value.results[0].case is first and value.results[1].case is second


def test_the_same_case_object_may_appear_at_two_positions() -> None:
    case = make_case()
    value = suite((rejected(0, case), rejected(1, case)))
    assert value.results[0].case is value.results[1].case is case


@pytest.mark.parametrize("field", ["api_title", "api_version", "openapi_version", "base_url"])
@pytest.mark.parametrize("bad", [None, 1, b"x", ["x"]])
def test_the_text_fields_must_be_strings(field: str, bad: Any) -> None:
    with pytest.raises(ValidationError) as info:
        suite(**{field: bad})
    assert info.value.errors()[0]["loc"] == (field,)


def test_results_must_be_a_tuple_of_case_results() -> None:
    with pytest.raises(ValidationError):
        suite([rejected(0)])  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        suite(("result",))  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        suite(None)  # type: ignore[arg-type]


def test_the_suite_result_is_frozen_closed_and_has_only_the_approved_fields() -> None:
    value = suite((rejected(0),))
    with pytest.raises(ValidationError):
        value.base_url = "x"  # type: ignore[misc]
    with pytest.raises(ValidationError):
        value.results = ()  # type: ignore[misc]
    for name in ("config", "execution_config", "started_at", "finished_at", "run_id", "counts", "passed", "diagnostics", "timestamp"):
        with pytest.raises(ValidationError) as info:
            suite(**{name: 1})
        assert info.value.errors()[0]["type"] == "extra_forbidden"
    assert list(SuiteRunResult.model_fields) == ["api_title", "api_version", "openapi_version", "base_url", "results"]


def test_the_suite_result_holds_no_pass_fail_and_serializes_deterministically() -> None:
    value = suite((rejected(0), executed(1)))
    assert value.model_dump_json() == value.model_dump_json()
    assert "pass" not in {name.lower() for name in SuiteRunResult.model_fields} | {
        name.lower() for name in CaseRunResult.model_fields
    }


# Package -----------------------------------------------------------------------------------------


def test_the_package_exports_the_run_models() -> None:
    assert {"PreparationFailure", "CaseRunResult", "SuiteRunResult"} <= set(package.__all__)
    assert package.PreparationFailure is PreparationFailure
    assert package.CaseRunResult is CaseRunResult and package.SuiteRunResult is SuiteRunResult
    assert "ENDPOINT_NOT_FOUND_CODE" not in package.__all__ and not hasattr(package, "PreparationFailureSource")
