"""HTTP execution: sequential orchestration of a generated suite (`execute_suite`)."""

from __future__ import annotations

import socket
import threading
from typing import Any

import pytest
from pydantic import ValidationError

import app.services.http_execution as package
from app.services.http_execution import (
    CaseRunResult,
    ExecutionConfig,
    ExecutionResult,
    HttpResponse,
    PreparationFailure,
    SuiteRunResult,
    TransportFailure,
    execute_suite,
)
from app.services.http_execution import suite_execution as module
from app.services.openapi import normalize_openapi_document
from app.services.openapi.models import ApiModel
from app.services.openapi.parameter_serialization import ParameterResolutionError
from app.services.request_preparation import PreparedCase, RequestPreparationError
from app.services.test_generation import generate_test_suite
from app.services.test_generation.models import GeneratedTestCase, GeneratedTestSuite

BASE = "https://api.example.com/v1"
SECRET = "SECRET-MESSAGE https://user:PASSWORD123@host/x?token=TOKEN456"

# Helpers -----------------------------------------------------------------------------------------


def make_api(paths: dict[str, tuple[str, ...]]) -> ApiModel:
    document = {
        "openapi": "3.1.0",
        "info": {"title": "Pets", "version": "1.2.3"},
        "paths": {
            path: {method: {"responses": {"200": {"description": "ok"}}} for method in methods}
            for path, methods in paths.items()
        },
    }
    return normalize_openapi_document(document).api


def make_case(case_id: str, path: str = "/a", method: str = "get") -> GeneratedTestCase:
    return GeneratedTestCase(
        case_id=case_id,
        category="positive",
        path=path,
        method=method,
        parameters=(),
        request_body=None,
        security=None,
        response_expectations=(),
        provenance=(),
    )


def make_suite(*cases: GeneratedTestCase) -> GeneratedTestSuite:
    return GeneratedTestSuite(
        api_title="Pets", api_version="1.2.3", openapi_version="3.1.0", cases=tuple(cases), diagnostics=()
    )


def ok_response() -> HttpResponse:
    return HttpResponse(
        status_code=200,
        reason_phrase="OK",
        http_version="HTTP/1.1",
        headers=(),
        body=b"",
        url="https://api.example.com/v1/a",
        elapsed_seconds=0.1,
        body_complete=True,
    )


class Spy:
    """Records calls of the three pipeline steps; each can be given a replacement behaviour."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.resolver_calls: list[tuple[str, str]] = []
        self.prepare_calls: list[str] = []
        self.execute_calls: list[tuple[str, Any]] = []
        self.results: list[ExecutionResult] = []
        self.authentications: list[Any] = []
        self.resolver_errors: dict[str, ParameterResolutionError] = {}
        self.prepare_errors: dict[str, Exception] = {}
        self.execute_override: Any = None
        self._real_resolver = module.resolve_parameter_serialization
        self._real_prepare = module.prepare_case
        monkeypatch.setattr(module, "resolve_parameter_serialization", self._resolve)
        monkeypatch.setattr(module, "prepare_case", self._prepare)
        monkeypatch.setattr(module, "execute_prepared_case", self._execute)

    def _resolve(self, api: ApiModel, endpoint: Any) -> Any:
        self.resolver_calls.append((endpoint.path, endpoint.method))
        if endpoint.path in self.resolver_errors:
            raise self.resolver_errors[endpoint.path]
        return self._real_resolver(api, endpoint)

    def _prepare(self, case: GeneratedTestCase, serialization: Any, base_url: str) -> PreparedCase:
        self.prepare_calls.append(case.case_id)
        if case.case_id in self.prepare_errors:
            raise self.prepare_errors[case.case_id]
        return self._real_prepare(case, serialization, base_url)

    def _execute(self, prepared: PreparedCase, config: Any = None, authentication: Any = None) -> Any:
        self.execute_calls.append((prepared.case.case_id, config))
        self.authentications.append(authentication)
        if self.execute_override is not None:
            return self.execute_override(prepared)
        result = ExecutionResult(prepared=prepared, response=ok_response())
        self.results.append(result)
        return result


@pytest.fixture
def spy(monkeypatch: pytest.MonkeyPatch) -> Spy:
    return Spy(monkeypatch)


# Input and preflight -----------------------------------------------------------------------------


@pytest.mark.parametrize("bad", [None, "suite", {}, [], make_api({"/a": ("get",)}), 1])
def test_an_invalid_suite_type_raises_type_error(spy: Spy, bad: Any) -> None:
    with pytest.raises(TypeError, match="suite"):
        execute_suite(bad, make_api({}), BASE)
    assert spy.execute_calls == []


@pytest.mark.parametrize("bad", [None, "api", {}, [], make_suite(), 1])
def test_an_invalid_api_type_raises_type_error(spy: Spy, bad: Any) -> None:
    with pytest.raises(TypeError, match="api"):
        execute_suite(make_suite(), bad, BASE)


@pytest.mark.parametrize("bad", [None, 1, b"http://x", ["http://x"], object()])
def test_a_non_string_base_url_raises_type_error_even_for_an_empty_suite(spy: Spy, bad: Any) -> None:
    with pytest.raises(TypeError, match="base_url"):
        execute_suite(make_suite(), make_api({}), bad)


@pytest.mark.parametrize("bad", [{}, "config", 1, ExecutionConfig().model_dump(), object()])
def test_an_invalid_config_type_raises_type_error_before_anything_runs(spy: Spy, bad: Any) -> None:
    suite = make_suite(make_case("c1"))
    with pytest.raises(TypeError, match="config"):
        execute_suite(suite, make_api({"/a": ("get",)}), BASE, bad)
    assert spy.resolver_calls == [] and spy.prepare_calls == [] and spy.execute_calls == []


def test_exactly_50000_cases_are_accepted(spy: Spy) -> None:
    case = make_case("c1", path="/missing")
    result = execute_suite(make_suite(*([case] * 50_000)), make_api({}), BASE)
    assert len(result.results) == 50_000
    assert result.results[-1].index == 49_999


def test_more_than_50000_cases_raise_value_error_before_any_step(spy: Spy) -> None:
    case = make_case("c1")
    with pytest.raises(ValueError, match="50000"):
        execute_suite(make_suite(*([case] * 50_001)), make_api({"/a": ("get",)}), BASE)
    assert spy.resolver_calls == [] and spy.prepare_calls == [] and spy.execute_calls == []


def test_duplicate_endpoint_keys_raise_value_error_before_execution(spy: Spy) -> None:
    api = make_api({"/a": ("get", "post")})
    duplicated = api.model_copy(update={"endpoints": (*api.endpoints, api.endpoints[0])})
    with pytest.raises(ValueError, match="more than once"):
        execute_suite(make_suite(make_case("c1")), duplicated, BASE)
    assert spy.resolver_calls == [] and spy.prepare_calls == [] and spy.execute_calls == []


def test_endpoints_that_differ_in_path_or_method_are_not_duplicates(spy: Spy) -> None:
    api = make_api({"/a": ("get", "post"), "/a/": ("get",)})
    assert len(api.endpoints) == 3
    assert len(execute_suite(make_suite(make_case("c1")), api, BASE).results) == 1


def test_an_empty_suite_returns_an_empty_result(spy: Spy) -> None:
    result = execute_suite(make_suite(), make_api({"/a": ("get",)}), BASE)
    assert isinstance(result, SuiteRunResult) and result.results == ()
    assert (result.api_title, result.api_version, result.openapi_version, result.base_url) == (
        "Pets",
        "1.2.3",
        "3.1.0",
        BASE,
    )
    assert spy.resolver_calls == [] and spy.execute_calls == []


def test_the_metadata_comes_from_the_suite_and_the_base_url_is_kept_as_given(spy: Spy) -> None:
    suite = GeneratedTestSuite(
        api_title="Other", api_version="9", openapi_version="3.0.3", cases=(make_case("c1"),), diagnostics=()
    )
    api = make_api({"/a": ("get",)})  # a different title and version: not compared
    result = execute_suite(suite, api, "https://api.example.com/v1/")
    assert (result.api_title, result.api_version, result.openapi_version) == ("Other", "9", "3.0.3")
    assert result.base_url == "https://api.example.com/v1/"


# Endpoint lookup ---------------------------------------------------------------------------------


def lookup_failure(result: CaseRunResult) -> PreparationFailure:
    assert result.preparation_failure is not None and result.execution is None
    return result.preparation_failure


def test_a_case_is_matched_to_the_exact_path_and_method(spy: Spy) -> None:
    api = make_api({"/a": ("get", "post"), "/b": ("get",)})
    cases = (make_case("c1", "/a", "post"), make_case("c2", "/b", "get"), make_case("c3", "/a", "get"))
    result = execute_suite(make_suite(*cases), api, BASE)
    assert all(item.execution is not None for item in result.results)
    assert spy.resolver_calls == [("/a", "post"), ("/b", "get"), ("/a", "get")]
    assert [call[0] for call in spy.execute_calls] == ["c1", "c2", "c3"]


def test_a_method_casing_mismatch_is_endpoint_not_found(spy: Spy) -> None:
    result = execute_suite(make_suite(make_case("c1", "/a", "GET")), make_api({"/a": ("get",)}), BASE)
    failure = lookup_failure(result.results[0])
    assert (failure.source, failure.code) == ("endpoint_lookup", "endpoint_not_found")
    assert (failure.location, failure.name, failure.resolver_code) == (None, None, None)
    assert spy.resolver_calls == [] and spy.prepare_calls == [] and spy.execute_calls == []


@pytest.mark.parametrize("path", ["/A", "/a/", "a", "//a", "/a/{id}", "/a?x=1", "/%61", " /a"])
def test_no_path_normalization_is_applied(spy: Spy, path: str) -> None:
    result = execute_suite(make_suite(make_case("c1", path)), make_api({"/a": ("get",)}), BASE)
    assert lookup_failure(result.results[0]).code == "endpoint_not_found"


def test_a_path_template_is_matched_as_written(spy: Spy) -> None:
    api = make_api({"/items/{id}": ("get",)})
    assert lookup_failure(execute_suite(make_suite(make_case("c1", "/items/{name}")), api, BASE).results[0])
    assert lookup_failure(execute_suite(make_suite(make_case("c2", "/items/5")), api, BASE).results[0])


def test_a_missing_endpoint_does_not_stop_later_cases_and_is_not_skipped(spy: Spy) -> None:
    api = make_api({"/a": ("get",)})
    cases = (make_case("c1", "/a"), make_case("c2", "/gone"), make_case("c3", "/a"), make_case("c4", "/gone"))
    result = execute_suite(make_suite(*cases), api, BASE)
    assert [item.execution is not None for item in result.results] == [True, False, True, False]
    assert [item.index for item in result.results] == [0, 1, 2, 3]
    assert [call[0] for call in spy.execute_calls] == ["c1", "c3"]


# Resolver caching --------------------------------------------------------------------------------


def test_the_resolver_runs_once_per_endpoint_and_its_result_is_reused(spy: Spy) -> None:
    api = make_api({"/a": ("get",), "/b": ("get",)})
    cases = (make_case("c1", "/a"), make_case("c2", "/b"), make_case("c3", "/a"), make_case("c4", "/a"), make_case("c5", "/b"))
    result = execute_suite(make_suite(*cases), api, BASE)
    assert spy.resolver_calls == [("/a", "get"), ("/b", "get")]
    assert all(item.execution is not None for item in result.results)


def test_the_resolver_is_lazy_and_skips_endpoints_without_cases(spy: Spy) -> None:
    api = make_api({"/a": ("get",), "/b": ("get",), "/c": ("get",)})
    execute_suite(make_suite(make_case("c1", "/b")), api, BASE)
    assert spy.resolver_calls == [("/b", "get")]


def test_the_cache_is_per_run(spy: Spy) -> None:
    api = make_api({"/a": ("get",)})
    suite = make_suite(make_case("c1", "/a"))
    execute_suite(suite, api, BASE)
    execute_suite(suite, api, BASE)
    assert spy.resolver_calls == [("/a", "get"), ("/a", "get")]


def test_a_resolver_failure_is_cached_and_every_case_gets_its_own_failure(spy: Spy) -> None:
    spy.resolver_errors["/a"] = ParameterResolutionError("parameter_schema_unsupported", SECRET)
    api = make_api({"/a": ("get",), "/b": ("get",)})
    cases = (make_case("c1", "/a"), make_case("c2", "/b"), make_case("c3", "/a"), make_case("c4", "/a"))
    result = execute_suite(make_suite(*cases), api, BASE)
    assert spy.resolver_calls == [("/a", "get"), ("/b", "get")]
    failures = [item.preparation_failure for item in result.results]
    assert failures[1] is None and result.results[1].execution is not None
    for position in (0, 2, 3):
        failure = failures[position]
        assert failure is not None
        assert (failure.source, failure.code) == ("parameter_resolution", "parameter_schema_unsupported")
        assert (failure.location, failure.name, failure.resolver_code) == (None, None, None)
        assert result.results[position].index == position and result.results[position].execution is None
    assert spy.prepare_calls == ["c2"] and [call[0] for call in spy.execute_calls] == ["c2"]
    assert SECRET not in result.model_dump_json() and "PASSWORD123" not in repr(result)


def test_a_real_resolver_failure_is_reported_with_its_code(spy: Spy) -> None:
    document = {
        "openapi": "3.1.0",
        "info": {"title": "T", "version": "1"},
        "paths": {
            "/a": {
                "get": {
                    "parameters": [
                        {"name": "x", "in": "query", "required": True, "content": {"application/json": {"schema": {"type": "string"}}}}
                    ],
                    "responses": {"200": {"description": "ok"}},
                }
            }
        },
    }
    api = normalize_openapi_document(document).api
    result = execute_suite(make_suite(make_case("c1", "/a")), api, BASE)
    failure = lookup_failure(result.results[0])
    assert (failure.source, failure.code) == ("parameter_resolution", "parameter_content_unsupported")


# Request preparation -----------------------------------------------------------------------------


def test_a_prepared_case_proceeds_to_execution_with_the_prepared_object(spy: Spy) -> None:
    case = make_case("c1")
    result = execute_suite(make_suite(case), make_api({"/a": ("get",)}), BASE)
    assert spy.prepare_calls == ["c1"] and len(spy.execute_calls) == 1
    execution = result.results[0].execution
    assert execution is spy.results[0]
    assert execution is not None and execution.prepared.request.url == "https://api.example.com/v1/a"
    assert execution.prepared.request.method == "GET"


def test_a_request_preparation_error_maps_to_the_safe_fields_only(spy: Spy) -> None:
    spy.prepare_errors["c1"] = RequestPreparationError(
        "parameter_serialization_unsupported", SECRET, "c1", "header", "X-Form", "parameter_style_invalid"
    )
    result = execute_suite(make_suite(make_case("c1")), make_api({"/a": ("get",)}), BASE)
    failure = lookup_failure(result.results[0])
    assert failure == PreparationFailure(
        source="request_preparation",
        code="parameter_serialization_unsupported",
        location="header",
        name="X-Form",
        resolver_code="parameter_style_invalid",
    )
    assert spy.execute_calls == []


def test_optional_error_fields_stay_none(spy: Spy) -> None:
    spy.prepare_errors["c1"] = RequestPreparationError("request_body_not_serializable", SECRET, "c1")
    failure = lookup_failure(execute_suite(make_suite(make_case("c1")), make_api({"/a": ("get",)}), BASE).results[0])
    assert (failure.location, failure.name, failure.resolver_code) == (None, None, None)


def test_no_message_or_request_value_reaches_any_result_field(spy: Spy) -> None:
    spy.prepare_errors["c1"] = RequestPreparationError("path_segment_unsafe", SECRET, "c1", "path", "id")
    result = execute_suite(make_suite(make_case("c1")), make_api({"/a": ("get",)}), BASE)
    text = result.model_dump_json() + repr(result) + str(result)
    for secret in ("SECRET-MESSAGE", "PASSWORD123", "TOKEN456", "user:"):
        assert secret not in text
    assert set(PreparationFailure.model_fields) == {"source", "code", "location", "name", "resolver_code"}


def test_a_preparation_failure_does_not_stop_later_cases(spy: Spy) -> None:
    spy.prepare_errors["c2"] = RequestPreparationError("header_forbidden", SECRET, "c2", "header", "Host")
    cases = (make_case("c1"), make_case("c2"), make_case("c3"))
    result = execute_suite(make_suite(*cases), make_api({"/a": ("get",)}), BASE)
    assert [item.execution is not None for item in result.results] == [True, False, True]
    assert spy.prepare_calls == ["c1", "c2", "c3"] and [call[0] for call in spy.execute_calls] == ["c1", "c3"]


def test_a_real_preparation_failure_hits_every_case(spy: Spy) -> None:
    cases = (make_case("c1"), make_case("c2"))
    result = execute_suite(make_suite(*cases), make_api({"/a": ("get",)}), "not a url")
    assert [lookup_failure(item).code for item in result.results] == ["base_url_invalid", "base_url_invalid"]
    assert spy.execute_calls == []
    assert all("not a url" not in item.preparation_failure.model_dump_json() for item in result.results if item.preparation_failure)
    assert result.base_url == "not a url"


# Execution ---------------------------------------------------------------------------------------


def test_an_execution_result_is_preserved_unchanged(spy: Spy) -> None:
    result = execute_suite(make_suite(make_case("c1"), make_case("c2")), make_api({"/a": ("get",)}), BASE)
    assert [item.execution for item in result.results] == spy.results
    assert all(item.execution is own for item, own in zip(result.results, spy.results))


def test_transport_failures_stay_execution_results_and_later_cases_run(spy: Spy) -> None:
    failure = TransportFailure(
        code="connect_timeout", message="The connection was not established in time.", phase="connect"
    )

    def override(prepared: PreparedCase) -> ExecutionResult:
        if prepared.case.case_id == "c1":
            return ExecutionResult(prepared=prepared, failure=failure)
        return ExecutionResult(prepared=prepared, response=ok_response())

    spy.execute_override = override
    result = execute_suite(make_suite(make_case("c1"), make_case("c2")), make_api({"/a": ("get",)}), BASE)
    first, second = result.results
    assert first.preparation_failure is None and first.execution is not None
    assert first.execution.failure == failure and first.execution.response is None
    assert second.execution is not None and second.execution.response is not None
    assert [call[0] for call in spy.execute_calls] == ["c1", "c2"]


def test_the_same_config_object_is_passed_to_every_call(spy: Spy) -> None:
    config = ExecutionConfig(connect_timeout=1.5)
    cases = tuple(make_case(f"c{i}") for i in range(4))
    execute_suite(make_suite(*cases), make_api({"/a": ("get",)}), BASE, config)
    assert len(spy.execute_calls) == 4 and all(call[1] is config for call in spy.execute_calls)


def test_no_config_is_passed_as_none(spy: Spy) -> None:
    execute_suite(make_suite(make_case("c1")), make_api({"/a": ("get",)}), BASE)
    assert spy.execute_calls[0][1] is None


def test_calls_are_sequential_and_in_suite_order(spy: Spy) -> None:
    api = make_api({"/a": ("get",), "/b": ("post",)})
    order: list[str] = []
    running: list[str] = []
    threads: set[int] = set()

    def override(prepared: PreparedCase) -> ExecutionResult:
        assert running == []  # the previous call has returned
        running.append(prepared.case.case_id)
        threads.add(threading.get_ident())
        order.append(prepared.case.case_id)
        running.pop()
        return ExecutionResult(prepared=prepared, response=ok_response())

    spy.execute_override = override
    cases = (make_case("c3", "/b", "post"), make_case("c1", "/a"), make_case("c2", "/b", "post"), make_case("c0", "/a"))
    execute_suite(make_suite(*cases), api, BASE)
    assert order == ["c3", "c1", "c2", "c0"]
    assert threads == {threading.get_ident()}


def test_a_step_order_of_resolve_prepare_execute_holds_for_each_case(spy: Spy) -> None:
    events: list[str] = []
    real_execute = spy._execute

    def traced_prepare(case: GeneratedTestCase, serialization: Any, base_url: str) -> PreparedCase:
        events.append(f"prepare {case.case_id}")
        return spy._real_prepare(case, serialization, base_url)

    def traced_execute(prepared: PreparedCase, config: Any = None) -> Any:
        events.append(f"execute {prepared.case.case_id}")
        return real_execute(prepared, config)

    module.prepare_case = traced_prepare  # type: ignore[assignment]  # restored by monkeypatch
    module.execute_prepared_case = traced_execute  # type: ignore[assignment]
    execute_suite(make_suite(make_case("c1"), make_case("c2")), make_api({"/a": ("get",)}), BASE)
    assert events == ["prepare c1", "execute c1", "prepare c2", "execute c2"]


@pytest.mark.parametrize("method", ["post", "put", "patch", "delete"])
def test_unsafe_methods_are_not_blocked(spy: Spy, method: str) -> None:
    result = execute_suite(make_suite(make_case("c1", "/a", method)), make_api({"/a": (method,)}), BASE)
    execution = result.results[0].execution
    assert execution is not None and execution.prepared.request.method == method.upper()
    assert len(spy.execute_calls) == 1


@pytest.mark.parametrize("method", ["get", "head", "options", "trace"])
def test_the_other_methods_run_too(spy: Spy, method: str) -> None:
    result = execute_suite(make_suite(make_case("c1", "/a", method)), make_api({"/a": (method,)}), BASE)
    assert result.results[0].execution is not None


# Result invariants -------------------------------------------------------------------------------


def test_order_indexes_and_case_identity_are_preserved(spy: Spy) -> None:
    api = make_api({"/a": ("get",), "/b": ("get",)})
    spy.prepare_errors["c3"] = RequestPreparationError("header_conflict", SECRET, "c3")
    cases = (make_case("c1", "/b"), make_case("c2", "/gone"), make_case("c3", "/a"), make_case("c4", "/a"))
    result = execute_suite(make_suite(*cases), api, BASE)
    assert isinstance(result.results, tuple)
    assert [item.index for item in result.results] == [0, 1, 2, 3]
    for item, case in zip(result.results, cases):
        assert item.case is case
        if item.execution is not None:
            assert item.execution.prepared.case is case


def test_duplicate_case_ids_are_not_deduplicated(spy: Spy) -> None:
    first, second = make_case("same", "/a"), make_case("same", "/b")
    result = execute_suite(make_suite(first, second, first), make_api({"/a": ("get",), "/b": ("get",)}), BASE)
    assert [item.case.case_id for item in result.results] == ["same", "same", "same"]
    assert [item.index for item in result.results] == [0, 1, 2]
    assert result.results[0].case is first and result.results[1].case is second and result.results[2].case is first
    assert len(spy.execute_calls) == 3


def test_inputs_are_not_mutated(spy: Spy) -> None:
    api = make_api({"/a": ("get", "post"), "/b": ("get",)})
    cases = (make_case("c1", "/a"), make_case("c2", "/gone"), make_case("c3", "/b"))
    suite = make_suite(*cases)
    config = ExecutionConfig()
    before = (suite.model_dump(), api.model_dump(), [case.model_dump() for case in cases], config.model_dump())
    case_ids = [id(case) for case in suite.cases]
    execute_suite(suite, api, BASE, config)
    after = (suite.model_dump(), api.model_dump(), [case.model_dump() for case in cases], config.model_dump())
    assert before == after and [id(case) for case in suite.cases] == case_ids


def test_unexpected_exceptions_propagate_and_nothing_is_returned(spy: Spy) -> None:
    api = make_api({"/a": ("get",), "/b": ("get",)})
    suite = make_suite(make_case("c1", "/a"), make_case("c2", "/b"), make_case("c3", "/a"))

    spy.prepare_errors["c2"] = RuntimeError("boom")
    with pytest.raises(RuntimeError, match="boom"):
        execute_suite(suite, api, BASE)
    assert spy.execute_calls and [call[0] for call in spy.execute_calls] == ["c1"]  # c3 never ran

    spy.prepare_errors["c2"] = TypeError("bad type")
    with pytest.raises(TypeError, match="bad type"):
        execute_suite(suite, api, BASE)


def test_an_unexpected_resolver_exception_propagates(spy: Spy, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(api: ApiModel, endpoint: Any) -> Any:
        raise RuntimeError("resolver bug")

    monkeypatch.setattr(module, "resolve_parameter_serialization", broken)
    with pytest.raises(RuntimeError, match="resolver bug"):
        execute_suite(make_suite(make_case("c1")), make_api({"/a": ("get",)}), BASE)


def test_an_unexpected_executor_exception_propagates(spy: Spy) -> None:
    def override(prepared: PreparedCase) -> ExecutionResult:
        raise RuntimeError("executor bug")

    spy.execute_override = override
    with pytest.raises(RuntimeError, match="executor bug"):
        execute_suite(make_suite(make_case("c1"), make_case("c2")), make_api({"/a": ("get",)}), BASE)
    assert len(spy.execute_calls) == 1


def test_a_validation_error_from_the_result_models_propagates(spy: Spy) -> None:
    spy.execute_override = lambda prepared: "not an execution result"
    with pytest.raises(ValidationError):
        execute_suite(make_suite(make_case("c1")), make_api({"/a": ("get",)}), BASE)


def test_an_execution_for_another_case_object_is_not_accepted(spy: Spy) -> None:
    def override(prepared: PreparedCase) -> ExecutionResult:
        twin = make_case(prepared.case.case_id)
        return ExecutionResult(prepared=PreparedCase(request=prepared.request, case=twin), response=ok_response())

    spy.execute_override = override
    with pytest.raises(ValidationError, match="same object"):
        execute_suite(make_suite(make_case("c1")), make_api({"/a": ("get",)}), BASE)


# End to end against a loopback server ------------------------------------------------------------


def test_a_generated_suite_runs_against_a_loopback_server_in_order() -> None:
    methods = ("get", "post", "put", "patch", "delete")
    document = {
        "openapi": "3.1.0",
        "info": {"title": "Loop", "version": "1"},
        "paths": {"/things": {m: {"responses": {"200": {"description": "ok"}}} for m in methods}},
    }
    normalized = normalize_openapi_document(document)
    suite = generate_test_suite(normalized)
    assert len(suite.cases) >= 5

    seen: list[bytes] = []
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(16)
    server.settimeout(0.05)
    stop = threading.Event()

    def serve() -> None:
        while not stop.is_set():
            try:
                connection, _ = server.accept()
            except (TimeoutError, OSError):
                continue
            connection.settimeout(5)
            data = b""
            while b"\r\n\r\n" not in data:
                chunk = connection.recv(65536)
                if not chunk:
                    break
                data += chunk
            seen.append(data.split(b"\r\n", 1)[0])
            connection.sendall(b"HTTP/1.1 204 No Content\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            connection.close()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        port = server.getsockname()[1]
        result = execute_suite(suite, normalized.api, f"http://127.0.0.1:{port}")
    finally:
        stop.set()
        thread.join(timeout=5)
        server.close()

    assert len(result.results) == len(suite.cases)
    assert all(item.execution is not None and item.execution.response is not None for item in result.results)
    assert all(item.execution.response.status_code == 204 for item in result.results if item.execution and item.execution.response)
    assert [line.split(b" ")[0].decode().lower() for line in seen] == [case.method for case in suite.cases]
    assert {case.method for case in suite.cases} == set(methods)
    assert all(item.case is case for item, case in zip(result.results, suite.cases))


def test_a_suite_with_an_invalid_host_name_completes_and_keeps_every_result() -> None:
    api = make_api({"/a": ("get",)})
    suite = make_suite(
        make_case("missing", path="/nowhere"),  # a preparation failure before the network cases
        make_case("net-1"),
        make_case("net-2"),
        make_case("net-3"),
    )
    for base_url in ("http://a..b.test", f"http://{'a' * 64}.test", f"http://{'x' * 300}.test"):
        result = execute_suite(suite, api, base_url, ExecutionConfig(connect_timeout=1.0))
        assert [item.index for item in result.results] == [0, 1, 2, 3]
        assert result.results[0].preparation_failure is not None
        assert result.results[0].execution is None
        for item in result.results[1:]:
            assert item.preparation_failure is None and item.execution is not None
            failure = item.execution.failure
            assert item.execution.response is None and failure is not None
            assert (failure.code, failure.phase) == ("dns_resolution_failed", "connect")
            assert base_url.split("//")[1] not in repr(failure)
            assert "idna" not in repr(failure) and "codec" not in repr(failure)


def test_a_suite_with_an_invalid_proxy_host_name_completes() -> None:
    api = make_api({"/a": ("get",)})
    suite = make_suite(make_case("one"), make_case("two"))
    config = ExecutionConfig(proxy_url="http://a..b.test:3128", connect_timeout=1.0)
    result = execute_suite(suite, api, "http://127.0.0.1:9", config)
    codes = [(item.execution.failure.code, item.execution.failure.phase) for item in result.results if item.execution and item.execution.failure]
    assert codes == [("dns_resolution_failed", "connect")] * 2


# Package -----------------------------------------------------------------------------------------


def test_the_package_exports_execute_suite() -> None:
    assert package.execute_suite is execute_suite
    assert "execute_suite" in package.__all__
    assert "MAX_SUITE_CASES" not in package.__all__
    assert module.MAX_SUITE_CASES == 50_000
