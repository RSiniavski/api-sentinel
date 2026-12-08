"""Tests for the positive cases that include one optional scalar parameter (Step 8.53).

The baseline omits optional query, header and cookie parameters. For each supported
one, the last step of an endpoint adds one positive case: the baseline plus that one
parameter, in its declaration position, with the value the baseline would choose for
a required parameter. The tests use whole OpenAPI documents, so the Normalizer's
parameter and schema references are covered too.
"""

from __future__ import annotations

import copy
import json
from types import SimpleNamespace
from typing import Any

import pytest

import app.services.test_generation.generator as g
from app.services.openapi import normalize_openapi_document
from app.services.test_generation import GeneratedTestCase, GeneratedTestSuite, generate_test_suite
from app.services.test_generation.generator import build_case_id

STEP = "optional_parameter_inclusion"
OPTIONAL_CODE = "optional_parameter_unsupported_schema"
LOCATIONS = ("query", "header", "cookie")


def param(
    name: str, schema: Any, location: str = "query", required: bool = False, **extra: Any
) -> dict[str, Any]:
    entry: dict[str, Any] = {"name": name, "in": location, "required": required or location == "path"}
    if schema is not None:
        entry["schema"] = schema
    entry.update(extra)
    return entry


def document(
    parameters: list[dict[str, Any]],
    *,
    version: str = "3.1.0",
    schemas: dict[str, Any] | None = None,
    parameter_components: dict[str, Any] | None = None,
    method: str = "get",
    operation_extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    path = "/items" + "".join(
        f"/{{{item['name']}}}" for item in parameters if item.get("in") == "path"
    )
    operation = {
        "parameters": parameters,
        "responses": {"200": {"description": "OK"}},
        **(operation_extra or {}),
    }
    return {
        "openapi": version,
        "info": {"title": "T", "version": "1"},
        "paths": {path: {method: operation}},
        "components": {"schemas": schemas or {}, "parameters": parameter_components or {}},
    }


def suite_of(parameters: list[dict[str, Any]], **kwargs: Any) -> GeneratedTestSuite:
    return generate_test_suite(normalize_openapi_document(document(parameters, **kwargs)))


def is_inclusion(case: GeneratedTestCase) -> bool:
    return case.provenance[-1].startswith("optional_parameter_included:")


def inclusions(suite: GeneratedTestSuite) -> list[GeneratedTestCase]:
    return [case for case in suite.cases if is_inclusion(case)]


def added_parameter(suite: GeneratedTestSuite, case: GeneratedTestCase) -> tuple[str, str, Any]:
    """(name, location, value) of the one parameter the baseline does not hold."""
    baseline = {(i.name, i.location) for i in suite.cases[0].parameters}
    extra = [i for i in case.parameters if (i.name, i.location) not in baseline]
    assert len(extra) == 1, "exactly one optional parameter must be added"
    return extra[0].name, extra[0].location, extra[0].value


def summary(suite: GeneratedTestSuite) -> list[tuple[str, str, Any]]:
    return [added_parameter(suite, case) for case in inclusions(suite)]


def codes(suite: GeneratedTestSuite) -> list[str]:
    return [d.code for d in suite.diagnostics]


def only_step(monkeypatch: pytest.MonkeyPatch) -> None:
    original = g._negative_steps
    monkeypatch.setattr(
        g, "_negative_steps", lambda *args: tuple(item for item in original(*args) if item[0] == STEP)
    )


def without_step(monkeypatch: pytest.MonkeyPatch) -> None:
    original = g._negative_steps
    monkeypatch.setattr(
        g, "_negative_steps", lambda *args: tuple(item for item in original(*args) if item[0] != STEP)
    )


def satisfies(schema: dict[str, Any], value: Any, version: str = "3.1.0") -> bool:
    return bool(g._matches(schema, value, version, "request", 0))


# --- 1. one optional parameter gives one additional positive case ------------


def test_one_optional_query_parameter_gives_one_additional_positive_case() -> None:
    suite = suite_of([param("id", {"type": "string"}, required=True), param("limit", {"type": "integer"})])

    [case] = inclusions(suite)
    assert case.category == "positive"
    assert case.violated_constraint is None and case.affected_property is None
    assert [(i.name, i.location, i.value) for i in suite.cases[0].parameters] == [("id", "query", "sentinel")]
    assert [(i.name, i.location, i.value) for i in case.parameters] == [
        ("id", "query", "sentinel"),
        ("limit", "query", 0),
    ]
    assert suite.cases[-1] is case or suite.cases[-1] == case  # the last case of the endpoint


def test_an_endpoint_without_required_parameters_gets_the_case_too() -> None:
    suite = suite_of([param("limit", {"type": "integer"})])

    assert suite.cases[0].parameters == ()
    assert summary(suite) == [("limit", "query", 0)]


@pytest.mark.parametrize(
    ("schema", "value"),
    [
        ({"type": "string"}, "sentinel"),
        ({"type": "integer"}, 0),
        ({"type": "number"}, 0),
        ({"type": "boolean"}, False),
        ({"type": "string", "format": "uuid"}, "00000000-0000-4000-8000-000000000000"),
        ({"type": "integer", "minimum": 5, "maximum": 9}, 5),
        ({"type": "string", "minLength": 3, "maxLength": 3}, "sen"),
        ({"type": "string", "enum": ["a", "b"]}, "a"),
        ({"type": "string", "const": "fixed"}, "fixed"),
        ({"type": "integer", "default": 7}, 7),
        ({"type": "string", "example": "from-example"}, "from-example"),
        ({"type": ["integer", "null"], "minimum": 2}, 2),
    ],
    ids=lambda value: json.dumps(value) if isinstance(value, dict) else repr(value),
)
@pytest.mark.parametrize("location", LOCATIONS)
def test_the_value_is_the_one_the_baseline_would_choose(
    location: str, schema: dict[str, Any], value: Any
) -> None:
    suite = suite_of([param("p", schema, location)])

    assert summary(suite) == [("p", location, value)]
    assert satisfies(schema, value)


def test_the_optional_value_equals_the_value_of_the_same_required_parameter() -> None:
    schemas = [
        {"type": "string", "enum": ["b", "a"]},
        {"type": "integer", "default": 3},
        {"type": "number", "minimum": 1.5},
        {"type": "string", "format": "uuid"},
    ]
    for schema in schemas:
        optional = suite_of([param("p", schema)])
        required = suite_of([param("p", schema, required=True)])

        assert summary(optional)[0][2] == required.cases[0].parameters[0].value


# --- 2. header and cookie, declaration position -------------------------------


def test_header_and_cookie_parameters_are_included_in_their_declaration_position() -> None:
    suite = suite_of(
        [
            param("a", {"type": "string"}, "query", required=True),
            param("X-Trace", {"type": "integer"}, "header"),
            param("b", {"type": "string"}, "cookie", required=True),
            param("session", {"type": "boolean"}, "cookie"),
            param("c", {"type": "string"}, "header", required=True),
        ]
    )

    assert [[(i.name, i.location) for i in case.parameters] for case in inclusions(suite)] == [
        [("a", "query"), ("X-Trace", "header"), ("b", "cookie"), ("c", "header")],
        [("a", "query"), ("b", "cookie"), ("session", "cookie"), ("c", "header")],
    ]
    assert summary(suite) == [("X-Trace", "header", 0), ("session", "cookie", False)]


def test_an_optional_parameter_first_in_the_list_is_inserted_first() -> None:
    suite = suite_of([param("o", {"type": "integer"}), param("r", {"type": "string"}, required=True)])

    [case] = inclusions(suite)
    assert [i.name for i in case.parameters] == ["o", "r"]


def test_a_path_parameter_is_never_optional() -> None:
    suite = suite_of([param("id", {"type": "integer"}, "path", required=False)])

    assert inclusions(suite) == []
    assert [i.name for i in suite.cases[0].parameters] == ["id"]


# --- 3. several optional parameters: separate cases, no combinations ---------


def test_several_optional_parameters_give_separate_one_parameter_cases() -> None:
    suite = suite_of(
        [
            param("a", {"type": "integer"}),
            param("b", {"type": "string"}, "header"),
            param("c", {"type": "boolean"}, "cookie"),
        ]
    )

    cases = inclusions(suite)
    assert len(cases) == 3  # not 2**3 - 1 combinations
    assert summary(suite) == [("a", "query", 0), ("b", "header", "sentinel"), ("c", "cookie", False)]
    for case in cases:
        assert len(case.parameters) == len(suite.cases[0].parameters) + 1


def test_equal_values_with_different_identities_are_not_merged() -> None:
    suite = suite_of(
        [
            param("x", {"type": "integer"}, "query"),
            param("x", {"type": "integer"}, "header"),
            param("y", {"type": "integer"}, "query"),
        ]
    )

    cases = inclusions(suite)
    assert summary(suite) == [("x", "query", 0), ("x", "header", 0), ("y", "query", 0)]
    assert len({case.case_id for case in cases}) == 3
    assert len({case.provenance[-1] for case in cases}) == 3
    assert [case.case_id for case in cases] == [
        build_case_id("positive", "/items", "get", f"optional-parameter:{loc}:1:{name}")
        for name, loc in (("x", "query"), ("x", "header"), ("y", "query"))
    ]


def test_a_parameter_name_with_a_colon_cannot_collide() -> None:
    suite = suite_of([param("a:b", {"type": "integer"}), param("a", {"type": "integer"}, "header")])

    ids = [case.case_id for case in inclusions(suite)]
    assert ids == [
        build_case_id("positive", "/items", "get", "optional-parameter:query:3:a:b"),
        build_case_id("positive", "/items", "get", "optional-parameter:header:1:a"),
    ]
    assert len(set(ids)) == 2


# --- 4 and 5. baseline and required parameters are unchanged -----------------


def test_the_baseline_case_is_identical_with_and_without_the_optional_parameters() -> None:
    required = [param("id", {"type": "integer"}, "path"), param("q", {"type": "string"}, required=True)]
    plain = suite_of(required)
    with_optional = suite_of([*required, param("o", {"type": "integer"}), param("h", {"type": "string"}, "header")])

    assert with_optional.cases[0] == plain.cases[0]
    assert with_optional.cases[0].model_dump_json() == plain.cases[0].model_dump_json()
    assert with_optional.cases[0].case_id == build_case_id("positive", "/items/{id}", "get", "baseline")


def test_required_parameter_handling_is_unchanged() -> None:
    required = [param("q", {"type": "string"}, required=True), param("n", {"type": "string"}, "header", required=True)]
    plain = suite_of(required)
    with_optional = suite_of([*required, param("o", {"type": "string"})])

    # An unconstrained optional string adds no negative case: only the inclusion
    # case follows, and every other case is identical.
    assert with_optional.cases[:-1] == plain.cases
    assert with_optional.diagnostics == plain.diagnostics
    assert [c.violated_constraint for c in with_optional.cases[:-1]] == [None, "required_parameter", "required_parameter"]


def test_an_endpoint_with_only_required_parameters_is_byte_identical(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = document(
        [
            param("id", {"type": "integer", "minimum": 1}, "path"),
            param("q", {"type": "string", "minLength": 2}, required=True),
            param("X", {"type": "boolean"}, "header", required=True),
        ]
    )
    new = generate_test_suite(normalize_openapi_document(raw))
    without_step(monkeypatch)
    old = generate_test_suite(normalize_openapi_document(raw))

    assert new.model_dump_json() == old.model_dump_json()


def test_the_inclusion_cases_never_change_the_earlier_ones(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = document(
        [
            param("id", {"type": "integer", "minimum": 1, "maximum": 9}, required=True),
            param("o", {"type": "integer", "minimum": 1, "maximum": 5}),
            param("s", {"type": "string", "minLength": 1, "maxLength": 12}, "header", required=True),
        ]
    )
    new = generate_test_suite(normalize_openapi_document(raw))
    without_step(monkeypatch)
    old = generate_test_suite(normalize_openapi_document(raw))

    assert new.cases[: len(old.cases)] == old.cases
    assert [c.case_id for c in new.cases[: len(old.cases)]] == [c.case_id for c in old.cases]
    assert new.diagnostics == old.diagnostics
    assert len(new.cases) == len(old.cases) + 1


def test_every_inclusion_case_copies_everything_but_the_added_parameter() -> None:
    operation_extra = {
        "security": [{"key": []}],
        "responses": {"200": {"description": "OK", "headers": {"X-Rate": {"schema": {"type": "integer"}}}}},
    }
    raw = document(
        [param("id", {"type": "integer"}, "path"), param("o", {"type": "integer"}), param("h", {"type": "string"}, "header")],
        method="post",
        operation_extra=operation_extra,
    )
    next(iter(raw["paths"].values()))["post"]["requestBody"] = {
        "required": True,
        "content": {
            "application/json": {
                "schema": {"type": "object", "required": ["n"], "properties": {"n": {"type": "integer"}}}
            }
        },
    }
    raw["components"]["securitySchemes"] = {"key": {"type": "apiKey", "name": "k", "in": "header"}}
    suite = generate_test_suite(normalize_openapi_document(raw))

    baseline = suite.cases[0]
    cases = inclusions(suite)
    assert [added_parameter(suite, case)[0] for case in cases] == ["o", "h"]
    assert baseline.request_body is not None and baseline.security
    for case in cases:
        name = added_parameter(suite, case)[0]
        assert [i for i in case.parameters if i.name != name] == list(baseline.parameters)
        assert case.request_body == baseline.request_body
        assert case.security == baseline.security
        assert case.response_expectations == baseline.response_expectations
        assert (case.path, case.method) == (baseline.path, baseline.method)


# --- 6. unsupported schemas keep their diagnostic and give no case -----------

UNSUPPORTED = [
    pytest.param({"type": "array", "items": {"type": "string"}}, id="array"),
    pytest.param({"type": "object"}, id="object"),
    pytest.param({"type": "string", "format": "hostname"}, id="format"),
    pytest.param({"type": "string", "pattern": "^(?=a)b$"}, id="pattern"),
    pytest.param({"type": ["integer", "string"]}, id="type-union"),
    pytest.param({"oneOf": [{"type": "string"}, {"type": "integer"}]}, id="composition"),
]


@pytest.mark.parametrize("schema", UNSUPPORTED)
def test_an_unsupported_optional_schema_keeps_exactly_the_baseline_diagnostic(schema: dict[str, Any]) -> None:
    suite = suite_of([param("id", {"type": "string"}, required=True), param("bad", schema)])

    assert inclusions(suite) == []
    assert codes(suite) == [OPTIONAL_CODE]
    assert [c.violated_constraint for c in suite.cases] == [None, "required_parameter"]


def test_an_optional_parameter_without_schema_or_with_content_gives_the_baseline_diagnostic_only() -> None:
    suite = suite_of(
        [
            param("id", {"type": "string"}, required=True),
            param("none", None),
            param("body", None, content={"application/json": {"schema": {"type": "string"}}}),
        ]
    )

    assert inclusions(suite) == []
    assert codes(suite) == [OPTIONAL_CODE, OPTIONAL_CODE]


def test_one_unsupported_parameter_does_not_hide_the_supported_ones() -> None:
    suite = suite_of(
        [
            param("a", {"type": "integer"}),
            param("bad", {"type": "object"}),
            param("b", {"type": "boolean"}, "header"),
        ]
    )

    assert summary(suite) == [("a", "query", 0), ("b", "header", False)]
    assert codes(suite) == [OPTIONAL_CODE]
    assert all("bad" not in {i.name for i in case.parameters} for case in suite.cases)


def test_a_supported_schema_without_a_value_is_reported_and_gives_no_case() -> None:
    suite = suite_of([param("id", {"type": "string"}, required=True), param("p", {"type": "string", "minLength": 5, "maxLength": 2})])

    assert inclusions(suite) == []
    diagnostic = [d for d in suite.diagnostics if d.code == "contradictory_schema_constraints"]
    assert [d.source_pointer for d in diagnostic] == ["/paths/~1items/get/parameters/1/schema/maxLength"]
    assert "optional query parameter 'p'" in diagnostic[0].message
    assert (diagnostic[0].endpoint_path, diagnostic[0].endpoint_method) == ("/items", "get")


def test_an_unsatisfiable_const_is_reported_and_gives_no_case() -> None:
    suite = suite_of([param("p", {"type": "integer", "const": 5, "maximum": 3})])

    assert inclusions(suite) == []
    # Step 8.51 cannot violate the unsatisfiable const; Step 8.53 finds no value.
    assert codes(suite) == ["parameter_negative_no_safe_candidate", "no_positive_schema_value"]
    assert "optional query parameter 'p'" in suite.diagnostics[1].message


def test_a_null_only_optional_parameter_gets_no_case_and_no_extra_diagnostic() -> None:
    suite = suite_of([param("n", {"type": "null"})], version="3.1.0")

    assert inclusions(suite) == []
    assert [i for i in suite.cases[0].parameters] == []


def test_a_reserved_header_is_never_included() -> None:
    suite = suite_of(
        [
            param("id", {"type": "string"}, required=True),
            param("Accept", {"type": "string"}, "header"),
            param("Authorization", {"type": "string"}, "header"),
        ]
    )

    assert inclusions(suite) == []
    assert codes(suite) == ["reserved_header_parameter_ignored"] * 2


# --- 7. references -------------------------------------------------------------


def test_a_referenced_optional_parameter_object_is_included() -> None:
    components = {"Limit": param("limit", {"type": "integer", "minimum": 5})}
    suite = suite_of([{"$ref": "#/components/parameters/Limit"}], parameter_components=components)

    [case] = inclusions(suite)
    assert summary(suite) == [("limit", "query", 5)]
    assert "#/components/parameters/Limit" in case.provenance
    assert case.provenance[-1] == "optional_parameter_included:query:limit"


def test_a_schema_reference_chain_is_followed_and_recorded() -> None:
    schemas = {
        "Alias": {"$ref": "#/components/schemas/Count"},
        "Count": {"type": "integer", "minimum": 3},
    }
    suite = suite_of([param("n", {"$ref": "#/components/schemas/Alias"})], schemas=schemas)

    [case] = inclusions(suite)
    assert summary(suite) == [("n", "query", 3)]
    [added] = [i for i in case.parameters if i.name == "n"]
    assert "#/components/schemas/Alias" in added.provenance
    assert "#/components/schemas/Count" in added.provenance
    assert "/components/schemas/Count" in added.provenance
    assert "/components/schemas/Count/minimum" not in added.provenance


def test_a_parameter_and_a_schema_reference_together() -> None:
    schemas = {"Mode": {"type": "string", "enum": ["fast", "slow"]}}
    components = {"Mode": param("mode", {"$ref": "#/components/schemas/Mode"}, "header")}
    suite = suite_of([{"$ref": "#/components/parameters/Mode"}], schemas=schemas, parameter_components=components)

    assert summary(suite) == [("mode", "header", "fast")]


def test_a_referenced_parameter_with_an_unsupported_schema_keeps_the_baseline_diagnostic() -> None:
    components = {"Bad": param("bad", {"type": "object"})}
    suite = suite_of([{"$ref": "#/components/parameters/Bad"}], parameter_components=components)

    assert inclusions(suite) == []
    assert codes(suite) == [OPTIONAL_CODE]


def test_the_provenance_is_the_baseline_provenance_the_parameter_pointers_and_a_marker() -> None:
    suite = suite_of([param("id", {"type": "string"}, required=True), param("o", {"type": "integer", "default": 4}, "cookie")])

    [case] = inclusions(suite)
    base = suite.cases[0].provenance
    assert case.provenance[: len(base)] == base
    [added] = [i for i in case.parameters if i.name == "o"]
    assert added.provenance == (
        "/paths/~1items/get/parameters/1",
        "/paths/~1items/get/parameters/1/schema",
        "/paths/~1items/get/parameters/1/schema/default",
    )
    assert case.provenance[-1] == "optional_parameter_included:cookie:o"
    assert case.provenance[len(base) : -1] == added.provenance


def test_an_example_of_the_parameter_object_is_used_when_valid() -> None:
    suite = suite_of([param("p", {"type": "string", "minLength": 2}, example="chosen")])

    assert summary(suite) == [("p", "query", "chosen")]
    [case] = inclusions(suite)
    assert case.provenance[-2] == "/paths/~1items/get/parameters/0/example"


# --- 8. stable ids and ordering ------------------------------------------------


def test_case_ids_and_order_are_stable_across_repeated_generation() -> None:
    raw = document(
        [
            param("id", {"type": "integer"}, "path"),
            param("a", {"type": "integer", "minimum": 1, "maximum": 9}),
            param("b", {"type": "string"}, "header"),
            param("c", {"type": "boolean"}, "cookie"),
        ]
    )

    suites = [generate_test_suite(normalize_openapi_document(copy.deepcopy(raw))) for _ in range(3)]

    assert len({s.model_dump_json() for s in suites}) == 1
    ids = [c.case_id for c in suites[0].cases]
    assert len(set(ids)) == len(ids)


def test_the_inclusion_cases_come_last_in_declaration_order() -> None:
    suite = suite_of(
        [
            param("id", {"type": "integer", "minimum": 1, "maximum": 9}, required=True),
            param("z", {"type": "string"}),
            param("a", {"type": "string"}, "header"),
        ]
    )

    first = min(i for i, case in enumerate(suite.cases) if is_inclusion(case))
    assert all(is_inclusion(case) for case in suite.cases[first:])
    assert [added_parameter(suite, c)[0] for c in suite.cases[first:]] == ["z", "a"]  # declaration order
    assert all(not is_inclusion(case) for case in suite.cases[:first])
    assert suite.cases[0].case_id == build_case_id("positive", "/items", "get", "baseline")


def test_two_endpoints_keep_independent_ids() -> None:
    raw = document([param("o", {"type": "integer"})])
    raw["paths"]["/other"] = {
        "get": {"parameters": [param("o", {"type": "integer"})], "responses": {"200": {"description": "OK"}}}
    }
    suite = generate_test_suite(normalize_openapi_document(raw))

    ids = [c.case_id for c in inclusions(suite)]
    assert ids == [
        build_case_id("positive", "/items", "get", "optional-parameter:query:1:o"),
        build_case_id("positive", "/other", "get", "optional-parameter:query:1:o"),
    ]


# --- 9. budgets -----------------------------------------------------------------


def test_the_case_limit_drops_the_step_as_a_whole(monkeypatch: pytest.MonkeyPatch) -> None:
    parameters = [param("a", {"type": "integer"}), param("b", {"type": "string"}, "header")]
    free = suite_of(parameters)
    assert len(inclusions(free)) == 2

    monkeypatch.setattr(g, "_MAX_ENDPOINT_CASES", len(free.cases) - 1)
    limited = suite_of(parameters)

    assert inclusions(limited) == []
    assert [c.model_dump_json() for c in limited.cases] == [c.model_dump_json() for c in free.cases[: len(limited.cases)]]
    assert [d.code for d in limited.diagnostics] == ["generation_case_budget_exceeded"]
    assert f"'{STEP}' step" in limited.diagnostics[0].message


def test_a_step_that_fits_the_limit_keeps_all_its_cases(monkeypatch: pytest.MonkeyPatch) -> None:
    parameters = [param("a", {"type": "integer"}), param("b", {"type": "string"}, "header")]
    free = suite_of(parameters)

    monkeypatch.setattr(g, "_MAX_ENDPOINT_CASES", len(free.cases))
    fitted = suite_of(parameters)

    assert fitted.model_dump_json() == free.model_dump_json()


def test_the_suite_case_limit_drops_the_step_as_a_whole(monkeypatch: pytest.MonkeyPatch) -> None:
    parameters = [param("a", {"type": "integer"}), param("b", {"type": "string"}, "header")]
    free = suite_of(parameters)

    monkeypatch.setattr(g, "_MAX_SUITE_CASES", len(free.cases) - 1)
    limited = suite_of(parameters)

    assert inclusions(limited) == []
    assert [d.code for d in limited.diagnostics] == ["generation_case_budget_exceeded"]


def test_a_dropped_step_does_not_charge_cases_to_the_next_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = document([param("a", {"type": "integer"})])
    raw["paths"]["/other"] = {"get": {"responses": {"200": {"description": "OK"}}}}
    free = generate_test_suite(normalize_openapi_document(raw))
    own = len([c for c in free.cases if c.path == "/items"])

    monkeypatch.setattr(g, "_MAX_ENDPOINT_CASES", own - 1)
    limited = generate_test_suite(normalize_openapi_document(raw))

    assert [c.path for c in limited.cases].count("/other") == 1
    assert inclusions(limited) == []


def test_an_exhausted_expansion_limit_drops_the_step_and_keeps_the_charges(monkeypatch: pytest.MonkeyPatch) -> None:
    schemas = {"Count": {"type": "integer", "minimum": 3}}
    parameters = [param("n", {"$ref": "#/components/schemas/Count"})]
    only_step(monkeypatch)
    free = suite_of(parameters, schemas=schemas)
    assert len(inclusions(free)) == 1

    seen: list[tuple[int, int]] = []
    original = g._GenerationBudget.charge_expansion

    def spy(self: Any, pointer: str, reference_uri: str) -> None:
        try:
            original(self, pointer, reference_uri)
        finally:
            seen.append((self.endpoint_expansions, self.suite_expansions))

    monkeypatch.setattr(g._GenerationBudget, "charge_expansion", spy)
    monkeypatch.setattr(g, "_MAX_ENDPOINT_EXPANSIONS", 1)
    limited = suite_of(parameters, schemas=schemas)

    assert inclusions(limited) == []
    assert [c.model_dump_json() for c in limited.cases] == [free.cases[0].model_dump_json()]
    [diagnostic] = [d for d in limited.diagnostics if d.code == "generation_expansion_budget_exceeded"]
    assert f"'{STEP}' step" in diagnostic.message
    assert seen[-1] == (2, 2)  # the failed charge is counted, never refunded


def test_an_exhausted_expansion_limit_in_a_parameter_reference_drops_the_step(monkeypatch: pytest.MonkeyPatch) -> None:
    components = {"Limit": param("limit", {"type": "integer"})}
    raw = document([{"$ref": "#/components/parameters/Limit"}], parameter_components=components)
    only_step(monkeypatch)
    free = generate_test_suite(normalize_openapi_document(raw))
    assert len(inclusions(free)) == 1

    # The baseline follows the reference once; the step follows it again.
    monkeypatch.setattr(g, "_MAX_ENDPOINT_EXPANSIONS", 1)
    limited = generate_test_suite(normalize_openapi_document(raw))

    assert inclusions(limited) == []
    assert [c.model_dump_json() for c in limited.cases] == [free.cases[0].model_dump_json()]
    [diagnostic] = limited.diagnostics
    assert diagnostic.code == "generation_expansion_budget_exceeded"
    assert f"'{STEP}' step" in diagnostic.message


def alias_chain(hops: int) -> tuple[dict[str, Any], dict[str, Any]]:
    """Schemas where `S0` reaches the integer schema after `hops` reference hops."""
    schemas: dict[str, Any] = {
        f"S{index}": {"$ref": f"#/components/schemas/S{index + 1}"} for index in range(hops - 1)
    }
    schemas[f"S{hops - 1}"] = {"type": "integer", "minimum": 3}
    return schemas, {"$ref": "#/components/schemas/S0"}


def count_expansions(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    """Count the expansion charges made inside the optional-parameter step and in all."""
    counts = {"step": 0, "all": 0}
    inside = {"on": False}
    original_charge = g._GenerationBudget.charge_expansion
    original_step = g._optional_parameter_positive_cases

    def charge(self: Any, pointer: str, reference_uri: str) -> None:
        counts["all"] += 1
        counts["step"] += inside["on"]
        original_charge(self, pointer, reference_uri)

    def step(*args: Any, **kwargs: Any) -> Any:
        inside["on"] = True
        try:
            return original_step(*args, **kwargs)
        finally:
            inside["on"] = False

    monkeypatch.setattr(g._GenerationBudget, "charge_expansion", charge)
    monkeypatch.setattr(g, "_optional_parameter_positive_cases", step)
    return counts


@pytest.mark.parametrize("hops", [1, 2, 3, 5])
def test_the_step_charges_one_expansion_per_schema_reference_hop(
    hops: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    schemas, ref = alias_chain(hops)
    only_step(monkeypatch)
    counts = count_expansions(monkeypatch)

    suite = suite_of([param("n", ref)], schemas=schemas)

    assert len(inclusions(suite)) == 1
    assert counts["step"] == hops
    assert counts["all"] == 2 * hops  # the baseline's own check follows the chain once


@pytest.mark.parametrize("hops", [1, 2, 3])
def test_a_step_with_exactly_enough_expansions_survives(hops: int, monkeypatch: pytest.MonkeyPatch) -> None:
    schemas, ref = alias_chain(hops)
    only_step(monkeypatch)
    free = suite_of([param("n", ref)], schemas=schemas)
    monkeypatch.setattr(g, "_MAX_ENDPOINT_EXPANSIONS", 2 * hops)

    limited = suite_of([param("n", ref)], schemas=schemas)

    assert limited.model_dump_json() == free.model_dump_json()
    assert len(inclusions(limited)) == 1
    assert limited.diagnostics == ()


@pytest.mark.parametrize("hops", [1, 2, 3])
def test_a_step_one_expansion_short_is_dropped_with_the_budget_diagnostic(
    hops: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    schemas, ref = alias_chain(hops)
    only_step(monkeypatch)
    free = suite_of([param("n", ref)], schemas=schemas)
    monkeypatch.setattr(g, "_MAX_ENDPOINT_EXPANSIONS", 2 * hops - 1)

    limited = suite_of([param("n", ref)], schemas=schemas)

    assert inclusions(limited) == []
    assert [c.model_dump_json() for c in limited.cases] == [free.cases[0].model_dump_json()]
    [diagnostic] = limited.diagnostics
    assert diagnostic.code == "generation_expansion_budget_exceeded"
    assert f"'{STEP}' step" in diagnostic.message


def test_the_suite_expansion_limit_has_the_same_boundary(monkeypatch: pytest.MonkeyPatch) -> None:
    schemas, ref = alias_chain(2)
    only_step(monkeypatch)
    monkeypatch.setattr(g, "_MAX_SUITE_EXPANSIONS", 4)
    assert len(inclusions(suite_of([param("n", ref)], schemas=schemas))) == 1

    monkeypatch.setattr(g, "_MAX_SUITE_EXPANSIONS", 3)
    limited = suite_of([param("n", ref)], schemas=schemas)
    assert inclusions(limited) == []
    assert codes(limited) == ["generation_expansion_budget_exceeded"]


def test_a_reused_resolution_gives_the_same_case_and_provenance_as_a_second_traversal() -> None:
    # Expected values were produced by the implementation that followed the chain twice.
    schemas = {
        "A": {"$ref": "#/components/schemas/B"},
        "B": {"$ref": "#/components/schemas/C"},
        "C": {"type": "integer", "minimum": 3},
    }
    suite = suite_of([param("n", {"$ref": "#/components/schemas/A"})], schemas=schemas)

    [case] = inclusions(suite)
    assert case.case_id == "case-fc08d7e02b1744cecea2c42c18c662146b4b709e52a5cc5c970133297978ccf9"
    [added] = [item for item in case.parameters if item.name == "n"]
    assert added.provenance == (
        "/paths/~1items/get/parameters/0",
        "/paths/~1items/get/parameters/0/schema",
        "#/components/schemas/A",
        "#/components/schemas/B",
        "#/components/schemas/C",
        "/components/schemas/C",
    )
    assert case.provenance == (
        "/paths/~1items/get",
        *added.provenance,
        "optional_parameter_included:query:n",
    )


def test_a_parameter_object_reference_and_a_schema_reference_cost_one_each_per_hop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    schemas, ref = alias_chain(2)
    components = {"Limit": param("limit", ref)}
    raw = document([{"$ref": "#/components/parameters/Limit"}], schemas=schemas, parameter_components=components)
    only_step(monkeypatch)
    counts = count_expansions(monkeypatch)

    suite = generate_test_suite(normalize_openapi_document(raw))

    # One Parameter Object hop and two schema hops, each paid again by the step.
    assert len(inclusions(suite)) == 1
    assert counts["step"] == 3
    assert counts["all"] == 6


def test_a_referenced_parameter_step_needs_the_baseline_budget_plus_its_own(monkeypatch: pytest.MonkeyPatch) -> None:
    components = {"Limit": param("limit", {"type": "integer"})}
    raw = document([{"$ref": "#/components/parameters/Limit"}], parameter_components=components)
    only_step(monkeypatch)

    monkeypatch.setattr(g, "_MAX_ENDPOINT_EXPANSIONS", 2)
    assert len(inclusions(generate_test_suite(normalize_openapi_document(raw)))) == 1

    monkeypatch.setattr(g, "_MAX_ENDPOINT_EXPANSIONS", 1)
    assert inclusions(generate_test_suite(normalize_openapi_document(raw))) == []


@pytest.mark.parametrize(
    ("schemas", "ref"),
    [
        pytest.param({}, "#/components/schemas/Missing", id="missing-target"),
        pytest.param(
            {"A": {"$ref": "#/components/schemas/B"}, "B": {"$ref": "#/components/schemas/A"}},
            "#/components/schemas/A",
            id="cycle",
        ),
        pytest.param({}, "https://example.test/other.json#/X", id="remote"),
    ],
)
def test_a_reference_failure_keeps_exactly_the_baseline_diagnostic(
    schemas: dict[str, Any], ref: str
) -> None:
    suite = suite_of([param("id", {"type": "string"}, required=True), param("bad", {"$ref": ref})], schemas=schemas)

    assert inclusions(suite) == []
    [diagnostic] = [d for d in suite.diagnostics]
    assert diagnostic.code == OPTIONAL_CODE
    assert "unsupported_schema_reference" not in diagnostic.code
    assert diagnostic.reference_uri is not None


def test_a_reference_with_siblings_keeps_exactly_the_baseline_diagnostic() -> None:
    schemas = {"Count": {"type": "integer"}}
    suite = suite_of(
        [param("id", {"type": "string"}, required=True), param("bad", {"$ref": "#/components/schemas/Count", "minimum": 1})],
        schemas=schemas,
    )

    assert inclusions(suite) == []
    [diagnostic] = suite.diagnostics
    assert diagnostic.code == OPTIONAL_CODE
    assert "next to $ref" in diagnostic.message


def test_a_supported_reference_chain_with_no_value_is_still_reported_by_the_step() -> None:
    schemas = {
        "Never": {"$ref": "#/components/schemas/Const"},
        "Const": {"type": "integer", "const": 5, "maximum": 3},
    }
    suite = suite_of([param("n", {"$ref": "#/components/schemas/Never"})], schemas=schemas)

    assert inclusions(suite) == []
    [diagnostic] = [d for d in suite.diagnostics if d.code == "no_positive_schema_value"]
    assert diagnostic.message.startswith("No positive case includes the optional query parameter 'n'")
    assert diagnostic.source_pointer == "/components/schemas/Const"


def test_the_diagnostic_limit_keeps_a_prefix_and_never_drops_cases(monkeypatch: pytest.MonkeyPatch) -> None:
    parameters = [
        param("a", {"type": "string", "minLength": 5, "maxLength": 2}),
        param("b", {"type": "string", "minLength": 5, "maxLength": 2}, "header"),
        param("ok", {"type": "integer"}, "cookie"),
    ]
    free = suite_of(parameters)
    assert [d.code for d in free.diagnostics].count("contradictory_schema_constraints") == 2

    monkeypatch.setattr(g, "_MAX_ENDPOINT_DIAGNOSTICS", 1)
    limited = suite_of(parameters)

    # The established behavior: an admitted prefix, then one budget diagnostic.
    assert limited.diagnostics[:1] == free.diagnostics[:1]
    assert [d.code for d in limited.diagnostics[1:]] == ["generation_diagnostic_budget_exceeded"]
    assert limited.cases == free.cases
    assert summary(limited) == [("ok", "cookie", 0)]


def test_an_unusable_exclusive_range_is_reported_not_dropped_silently() -> None:
    # The baseline cannot build a value for this range either.
    suite = suite_of([param("x", {"type": "number", "exclusiveMinimum": 0, "exclusiveMaximum": 1})])

    assert inclusions(suite) == []
    assert [(d.code, d.source_pointer) for d in suite.diagnostics] == [
        ("no_positive_schema_value", "/paths/~1items/get/parameters/0/schema")
    ]


# --- 10. immutability ------------------------------------------------------------


def test_the_input_and_the_normalized_model_are_not_mutated() -> None:
    raw = document(
        [
            param("id", {"type": "string"}, required=True),
            param("o", {"type": "integer", "default": 3}),
            param("h", {"type": "string", "enum": ["x", "y"]}, "header"),
        ]
    )
    frozen = copy.deepcopy(raw)
    model = normalize_openapi_document(raw)
    before = model.model_dump_json()

    suite = generate_test_suite(model)
    baseline_json = suite.cases[0].model_dump_json()
    inclusion_values = [[i.value for i in case.parameters] for case in inclusions(suite)]

    assert raw == frozen
    assert model.model_dump_json() == before
    assert suite.cases[0].model_dump_json() == baseline_json
    assert inclusion_values == [["sentinel", 3], ["sentinel", "x"]]
    for case in inclusions(suite):
        # The shared baseline parameters are copies, not the baseline's objects.
        assert case.parameters[0] is not suite.cases[0].parameters[0]
    assert generate_test_suite(model).model_dump_json() == suite.model_dump_json()


def test_an_enum_value_is_not_shared_with_the_model() -> None:
    raw = document([param("o", {"type": "string", "enum": ["a", "b"]})])
    model = normalize_openapi_document(raw)

    suite = generate_test_suite(model)

    [case] = inclusions(suite)
    assert case.parameters[0].value == "a"
    assert model.model_dump_json() == normalize_openapi_document(raw).model_dump_json()


# --- 11. the sweep: every value satisfies the whole schema ----------------------

SCHEMAS = [
    {"type": "integer", "minimum": 1, "maximum": 100},
    {"type": "integer", "exclusiveMinimum": 0, "exclusiveMaximum": 100},
    {"type": "integer", "minimum": 0, "maximum": 99, "multipleOf": 3},
    {"type": "number", "minimum": -1.5, "maximum": 1.5},
    {"type": "number", "exclusiveMinimum": 0, "exclusiveMaximum": 5},
    {"type": "string", "minLength": 4, "maxLength": 12},
    {"type": "string", "enum": ["a", "b"]},
    {"type": "string", "const": "only"},
    {"type": "boolean"},
    {"type": "boolean", "enum": [True]},
    {"type": ["integer", "null"], "minimum": 2, "maximum": 6},
]


@pytest.mark.parametrize("schema", SCHEMAS, ids=lambda schema: json.dumps(schema))
@pytest.mark.parametrize("location", LOCATIONS)
def test_every_included_value_satisfies_the_complete_schema(schema: dict[str, Any], location: str) -> None:
    suite = suite_of([param("p", schema, location)])

    [(name, loc, value)] = summary(suite)
    assert (name, loc) == ("p", location)
    assert satisfies(schema, value)
    assert len({c.case_id for c in suite.cases}) == len(suite.cases)


@pytest.mark.parametrize("version", ["3.0.3", "3.1.0"])
def test_both_dialects_include_the_parameter(version: str) -> None:
    schema = {"type": "integer", "minimum": 0, "maximum": 10}
    suite = suite_of([param("p", schema)], version=version)

    assert summary(suite) == [("p", "query", 0)]


def test_3_0_nullable_is_supported() -> None:
    suite = suite_of([param("p", {"type": "integer", "nullable": True, "minimum": 2})], version="3.0.3")

    assert summary(suite) == [("p", "query", 2)]
