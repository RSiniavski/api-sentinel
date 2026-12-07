"""Tests for the valid boundary-edge cases of scalar parameters (Step 8.52).

One positive case replaces the value of one required or path parameter with the
value at or just inside one declared bound: `minimum`, `maximum` and the exclusive
bounds of integer and number schemas, `minLength` and `maxLength` of string
schemas. The tests use whole OpenAPI documents, so they cover the Normalizer's
parameter and schema references too. Every generated value is checked against the
complete schema of its parameter.
"""

from __future__ import annotations

import copy
import json
from types import SimpleNamespace
from typing import Any

import pytest

import app.services.test_generation.generator as g
from app.services.openapi import normalize_openapi_document
from app.services.openapi.models import LocalReference, Parameter, ParameterReference
from app.services.test_generation import GeneratedTestCase, GeneratedTestSuite, generate_test_suite
from app.services.test_generation.generator import build_case_id

EDGE_CODE = "valid_boundary_no_safe_candidate"
STEP = "parameter_valid_edge"
LOCATIONS = ("path", "query", "header", "cookie")


def param(
    name: str, schema: Any, location: str = "query", required: bool = True, **extra: Any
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


def is_parameter_edge(case: GeneratedTestCase) -> bool:
    return case.provenance[-1].startswith("valid_boundary_edge:") and ":parameter:" in case.provenance[-1]


def edge_cases(suite: GeneratedTestSuite) -> list[GeneratedTestCase]:
    return [case for case in suite.cases if is_parameter_edge(case)]


def changed(suite: GeneratedTestSuite, case: GeneratedTestCase) -> tuple[str, Any]:
    """(parameter name, value) of the single parameter that differs from the baseline."""
    baseline = {(i.name, i.location): i.value for i in suite.cases[0].parameters}
    diff = [
        item
        for item in case.parameters
        if baseline.get((item.name, item.location), object()) != item.value
    ]
    assert len(diff) == 1, "exactly one parameter must change"
    return diff[0].name, diff[0].value


def summary(suite: GeneratedTestSuite) -> list[tuple[str, str, Any]]:
    """(constraint, parameter name, value) of every parameter edge case."""
    result = []
    for case in edge_cases(suite):
        name, value = changed(suite, case)
        result.append((case.provenance[-1].split(":")[1], name, value))
    return result


def edge_diagnostics(suite: GeneratedTestSuite) -> list[tuple[str, str]]:
    return [(d.code, d.source_pointer) for d in suite.diagnostics if d.code == EDGE_CODE]


def satisfies(schema: dict[str, Any], value: Any, version: str = "3.1.0") -> bool:
    return bool(g._matches(schema, value, version, "request", 0))


def without_step(monkeypatch: pytest.MonkeyPatch) -> None:
    original = g._negative_steps

    def steps(*args: Any) -> Any:
        return tuple(item for item in original(*args) if item[0] != STEP)

    monkeypatch.setattr(g, "_negative_steps", steps)


# --- 1. integer and number boundaries in every location ----------------------

NUMERIC = [
    pytest.param({"type": "integer", "minimum": 5, "maximum": 9}, [("maximum", 9)], id="int-max"),
    pytest.param({"type": "integer", "minimum": 5}, [], id="int-min-is-the-baseline"),
    pytest.param(
        {"type": "number", "exclusiveMinimum": 1, "maximum": 3},
        [("exclusiveMinimum", 1.0000000000000002)],
        id="number-exclusive-min",
    ),
    pytest.param(
        {"type": "number", "exclusiveMaximum": 2},
        [("exclusiveMaximum", 1.9999999999999998)],
        id="number-exclusive-max",
    ),
    pytest.param({"type": "integer", "maximum": 9}, [("maximum", 9)], id="int-max-only"),
    pytest.param(
        {"type": "integer", "exclusiveMinimum": 5, "exclusiveMaximum": 9},
        [("exclusiveMaximum", 8)],
        id="int-exclusive",
    ),
    pytest.param(
        {"type": "number", "minimum": 0.5, "maximum": 2.5, "multipleOf": 0.5},
        [("minimum", 0.5), ("maximum", 2.5)],
        id="number-multiple",
    ),
]


@pytest.mark.parametrize("location", LOCATIONS)
@pytest.mark.parametrize(("schema", "expected"), NUMERIC)
def test_numeric_edges_in_every_location(
    location: str, schema: dict[str, Any], expected: list[tuple[str, Any]]
) -> None:
    suite = suite_of([param("p", schema, location)])

    produced = summary(suite)
    assert [(c, v) for c, _, v in produced] == expected
    for _, _, value in produced:
        assert satisfies(schema, value)
        assert value != suite.cases[0].parameters[0].value
    assert edge_diagnostics(suite) == []


def test_the_integer_upper_edge_is_the_declared_bound() -> None:
    suite = suite_of([param("n", {"type": "integer", "minimum": 1, "maximum": 10})])

    assert summary(suite) == [("maximum", "n", 10)]


def test_a_number_edge_inside_an_exclusive_bound_is_the_nearest_float() -> None:
    suite = suite_of([param("x", {"type": "number", "exclusiveMinimum": 1})])

    [(constraint, _, value)] = summary(suite)
    assert constraint == "exclusiveMinimum"
    assert value > 1 and value == 1.0000000000000002


# --- 2. string length boundaries ---------------------------------------------


@pytest.mark.parametrize("location", ["query", "header", "cookie"])
def test_string_length_edges_outside_the_path(location: str) -> None:
    schema = {"type": "string", "minLength": 2, "maxLength": 12}
    suite = suite_of([param("s", schema, location)])

    assert suite.cases[0].parameters[0].value == "sentinel"
    assert summary(suite) == [("minLength", "s", "xx"), ("maxLength", "s", "x" * 12)]
    for _, _, value in summary(suite):
        assert satisfies(schema, value)


def test_a_path_string_edge_is_never_empty() -> None:
    schema = {"type": "string", "minLength": 0, "maxLength": 12}
    suite = suite_of([param("s", schema, "path")])

    values = [value for _, _, value in summary(suite)]
    assert values == ["x" * 12]
    assert "" not in values


EMPTY = {"type": "string", "minLength": 0, "maxLength": 3}


@pytest.mark.parametrize("location", ["header", "cookie"])
def test_an_empty_string_is_a_valid_edge_for_header_and_cookie(location: str) -> None:
    suite = suite_of([param("s", EMPTY, location)])

    assert suite.cases[0].parameters[0].value == "sen"
    assert [value for _, _, value in summary(suite)] == [""]


@pytest.mark.parametrize("allow", [None, False])
def test_a_query_parameter_gets_no_empty_edge_without_allow_empty_value(allow: bool | None) -> None:
    extra = {} if allow is None else {"allowEmptyValue": allow}
    suite = suite_of([param("s", EMPTY, "query", **extra)])

    assert suite.cases[0].parameters[0].value == "sen"
    assert summary(suite) == []
    assert edge_diagnostics(suite) == []


def test_a_query_parameter_gets_the_empty_edge_with_allow_empty_value_true() -> None:
    suite = suite_of([param("s", EMPTY, "query", allowEmptyValue=True)])

    assert [(c, v) for c, _, v in summary(suite)] == [("minLength", "")]


def test_a_non_empty_query_edge_does_not_need_allow_empty_value() -> None:
    suite = suite_of([param("s", {"type": "string", "minLength": 1, "maxLength": 12})])

    assert [value for _, _, value in summary(suite)] == ["x", "x" * 12]


@pytest.mark.parametrize(("allow", "expected"), [(True, [""]), (False, []), (None, [])])
def test_the_allow_empty_value_of_a_referenced_parameter_is_respected(
    allow: bool | None, expected: list[str]
) -> None:
    extra = {} if allow is None else {"allowEmptyValue": allow}
    components = {"Name": param("s", EMPTY, "query", **extra)}
    suite = suite_of([{"$ref": "#/components/parameters/Name"}], parameter_components=components)

    assert [value for _, _, value in summary(suite)] == expected


def test_allow_empty_value_on_a_path_parameter_never_gives_an_empty_value() -> None:
    suite = suite_of([param("s", EMPTY, "path", allowEmptyValue=True)])

    assert "" not in [value for _, _, value in summary(suite)]


def test_allow_empty_value_does_not_change_the_other_edges() -> None:
    schema = {"type": "string", "minLength": 0, "maxLength": 12}
    with_flag = suite_of([param("s", schema, "query", allowEmptyValue=True)])
    without = suite_of([param("s", schema, "query")])

    assert [(c, v) for c, _, v in summary(with_flag)] == [("minLength", ""), ("maxLength", "x" * 12)]
    assert [(c, v) for c, _, v in summary(without)] == [("maxLength", "x" * 12)]


def test_a_baseline_with_the_edge_length_gives_no_duplicate() -> None:
    suite = suite_of([param("s", {"type": "string", "minLength": 5, "maxLength": 5})])

    assert suite.cases[0].parameters[0].value == "senti"
    assert summary(suite) == []


def test_min_and_max_length_of_the_same_size_give_no_second_case() -> None:
    suite = suite_of([param("s", {"type": "string", "minLength": 2, "maxLength": 2})])

    assert suite.cases[0].parameters[0].value == "se"
    assert summary(suite) == []


def test_a_length_above_the_generator_limit_gives_no_case() -> None:
    suite = suite_of([param("s", {"type": "string", "minLength": 1, "maxLength": 101})])

    # Only `minLength`: a length above 100 is beyond the generator limit.
    assert summary(suite) == [("minLength", "s", "x")]
    assert edge_diagnostics(suite) == []


def test_the_length_limit_itself_gives_a_case() -> None:
    suite = suite_of([param("s", {"type": "string", "maxLength": 100})])

    assert [len(value) for _, _, value in summary(suite)] == [100]


def test_a_string_edge_that_breaks_another_keyword_is_skipped_without_a_diagnostic() -> None:
    schema = {"type": "string", "minLength": 2, "maxLength": 12, "pattern": "^s[a-z]*$"}
    suite = suite_of([param("s", schema)])

    assert suite.cases[0].parameters[0].value == "sentinel"
    # "xx" and "x" * 12 do not match the pattern.
    assert summary(suite) == []
    assert edge_diagnostics(suite) == []


def test_a_string_edge_that_matches_the_other_keywords_is_generated() -> None:
    schema = {"type": "string", "minLength": 2, "maxLength": 12, "pattern": "^[a-z]+$"}
    suite = suite_of([param("s", schema)])

    assert summary(suite) == [("minLength", "s", "xx"), ("maxLength", "s", "x" * 12)]
    for _, _, value in summary(suite):
        assert satisfies(schema, value)


# --- 3. OpenAPI 3.0 and 3.1 exclusive bounds ---------------------------------


def test_3_0_boolean_exclusive_bounds() -> None:
    schema = {"type": "integer", "minimum": 1, "exclusiveMinimum": True, "maximum": 9, "exclusiveMaximum": True}
    suite = suite_of([param("n", schema)], version="3.0.3")

    assert summary(suite) == [("exclusiveMaximum", "n", 8)]
    for _, _, value in summary(suite):
        assert satisfies(schema, value, "3.0.3")
    assert suite.cases[0].parameters[0].value == 2


def test_3_0_false_exclusive_flags_keep_the_inclusive_bound() -> None:
    schema = {"type": "integer", "minimum": 1, "exclusiveMinimum": False, "maximum": 9, "exclusiveMaximum": False}
    suite = suite_of([param("n", schema)], version="3.0.3")

    assert summary(suite) == [("maximum", "n", 9)]


def test_3_1_numeric_exclusive_bound_is_its_own_keyword() -> None:
    suite = suite_of([param("n", {"type": "integer", "exclusiveMinimum": 1, "maximum": 9})])

    assert suite.cases[0].parameters[0].value == 9
    assert summary(suite) == [("exclusiveMinimum", "n", 2)]


# --- 4. multipleOf and numeric formats ----------------------------------------


def test_multiple_of_keeps_every_edge_on_the_lattice() -> None:
    schema = {"type": "integer", "minimum": 3, "maximum": 20, "multipleOf": 5}
    suite = suite_of([param("n", schema)])

    assert summary(suite) == [("minimum", "n", 5)]
    assert suite.cases[0].parameters[0].value == 20
    for _, _, value in summary(suite):
        assert satisfies(schema, value)


def test_a_bound_without_a_multiple_inside_has_no_case() -> None:
    schema = {"type": "integer", "minimum": 6, "maximum": 9, "multipleOf": 5}
    suite = suite_of([param("n", schema)])

    assert summary(suite) == []


def test_an_int32_format_range_is_respected() -> None:
    schema = {"type": "integer", "format": "int32", "maximum": 3000000000}
    suite = suite_of([param("n", schema)])

    # The format range (2147483647) is stricter than the declared maximum, so no
    # keyword owns the upper boundary and no case is generated.
    assert summary(suite) == []
    for case in suite.cases:
        assert all(item.value <= 2147483647 for item in case.parameters if isinstance(item.value, int))


def test_an_int32_declared_bound_inside_the_format_range_gives_an_edge() -> None:
    schema = {"type": "integer", "format": "int32", "maximum": 100}
    suite = suite_of([param("n", schema)])

    assert summary(suite) == [("maximum", "n", 100)]


# --- 5. direct schemas, references and alias chains --------------------------


def test_a_schema_reference_chain_is_followed() -> None:
    schemas = {
        "Alias": {"$ref": "#/components/schemas/Count"},
        "Count": {"type": "integer", "minimum": 1, "maximum": 7},
    }
    suite = suite_of([param("n", {"$ref": "#/components/schemas/Alias"})], schemas=schemas)

    [case] = edge_cases(suite)
    assert summary(suite) == [("maximum", "n", 7)]
    assert case.provenance[-2] == "/components/schemas/Count/maximum"
    assert "#/components/schemas/Alias" in case.provenance
    assert "#/components/schemas/Count" in case.provenance


def test_a_parameter_reference_is_followed() -> None:
    components = {"Limit": param("limit", {"type": "integer", "minimum": 1, "maximum": 50})}
    suite = suite_of([{"$ref": "#/components/parameters/Limit"}], parameter_components=components)

    [case] = edge_cases(suite)
    assert summary(suite) == [("maximum", "limit", 50)]
    assert "#/components/parameters/Limit" in case.provenance


def test_parameter_and_schema_references_together() -> None:
    schemas = {"Count": {"type": "integer", "maximum": 12}}
    components = {"Limit": param("limit", {"$ref": "#/components/schemas/Count"})}
    suite = suite_of(
        [{"$ref": "#/components/parameters/Limit"}], schemas=schemas, parameter_components=components
    )

    assert summary(suite) == [("maximum", "limit", 12)]


def test_the_edge_provenance_ends_with_the_keyword_and_the_marker() -> None:
    suite = suite_of([param("n", {"type": "integer", "minimum": 1, "maximum": 9}, "header")])

    [case] = edge_cases(suite)
    assert case.provenance[-2] == "/paths/~1items/get/parameters/0/schema/maximum"
    assert case.provenance[-1] == "valid_boundary_edge:maximum:parameter:header:n"
    [parameter] = case.parameters
    assert parameter.provenance[-1] == case.provenance[-2]
    assert case.provenance[: len(suite.cases[0].provenance)] == suite.cases[0].provenance


# --- 6. several constraints, effective-bound ownership -----------------------


def test_a_weaker_bound_on_the_same_side_defines_no_edge() -> None:
    schema = {"type": "integer", "minimum": 1, "exclusiveMinimum": 5, "maximum": 50, "exclusiveMaximum": 20}
    suite = suite_of([param("n", schema)])

    # exclusiveMinimum 5 owns the lower side, exclusiveMaximum 20 the upper side.
    assert summary(suite) == [("exclusiveMaximum", "n", 19)]
    assert suite.cases[0].parameters[0].value == 6
    assert edge_diagnostics(suite) == []  # the weaker bounds are not even tried


def test_equal_inclusive_and_exclusive_bounds_give_one_case_owned_by_the_exclusive_one() -> None:
    suite = suite_of([param("n", {"type": "integer", "maximum": 10, "exclusiveMaximum": 10})])

    assert summary(suite) == [("exclusiveMaximum", "n", 9)]
    assert edge_diagnostics(suite) == []


def test_the_edge_order_follows_the_constraint_order_of_each_parameter() -> None:
    suite = suite_of(
        [
            param("a", {"type": "integer", "minimum": 1, "maximum": 9}),
            param("b", {"type": "string", "minLength": 1, "maxLength": 3}, "header"),
            param("c", {"type": "number", "maximum": 2.5}, "cookie"),
        ]
    )

    assert [(c, n) for c, n, _ in summary(suite)] == [("maximum", "a"), ("minLength", "b"), ("maximum", "c")]


def test_string_edges_follow_the_numeric_edges_of_the_same_parameter_set() -> None:
    suite = suite_of(
        [
            param("s", {"type": "string", "minLength": 1, "maxLength": 3}),
            param("n", {"type": "integer", "maximum": 9}),
        ]
    )

    assert [n for _, n, _ in summary(suite)] == ["s", "n"]  # declaration order


# --- 7. no safe candidate and conflicting constraints ------------------------


def test_a_range_without_a_lattice_value_gives_no_baseline_and_no_edge() -> None:
    suite = suite_of([param("n", {"type": "integer", "minimum": 6, "maximum": 9, "multipleOf": 5})])

    # The endpoint is skipped by the baseline; the edge step adds nothing.
    assert suite.cases == ()
    assert edge_diagnostics(suite) == []


def test_conflicting_bounds_give_no_baseline_and_no_edge() -> None:
    suite = suite_of([param("n", {"type": "integer", "minimum": 5, "maximum": 1})])

    assert suite.cases == ()
    assert [d.code for d in suite.diagnostics] == ["contradictory_schema_constraints"]


def test_a_second_lattice_value_that_equals_the_baseline_gives_no_case() -> None:
    schema = {"type": "number", "minimum": 0.5, "maximum": 0.7, "multipleOf": 0.5}
    suite = suite_of([param("x", schema)])

    assert suite.cases[0].parameters[0].value == 0.5
    assert summary(suite) == []
    assert edge_diagnostics(suite) == []


def test_a_numeric_edge_without_a_safe_value_reports_the_existing_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # No natural schema reaches this: the baseline uses the same lattice rules and
    # skips the endpoint first. The reporting path is exercised by a helper that
    # finds no value for the upper bound.
    schema = {"type": "integer", "minimum": 1, "maximum": 9}
    original = g._numeric_edge_candidate
    monkeypatch.setattr(
        g,
        "_numeric_edge_candidate",
        lambda s, constraint, version: None if constraint == "maximum" else original(s, constraint, version),
    )

    suite = suite_of([param("n", schema)])

    assert summary(suite) == []
    [diagnostic] = [d for d in suite.diagnostics if d.code == EDGE_CODE]
    assert diagnostic.source_pointer == "/paths/~1items/get/parameters/0/schema/maximum"
    assert "'maximum' of the query parameter 'n'" in diagnostic.message
    assert (diagnostic.endpoint_path, diagnostic.endpoint_method) == ("/items", "get")


def test_a_numeric_edge_that_breaks_the_parameter_schema_is_reported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    schema = {"type": "integer", "minimum": 1, "maximum": 9}
    monkeypatch.setattr(g, "_numeric_edge_candidate", lambda s, constraint, version: (10, "10"))

    suite = suite_of([param("n", schema)])

    assert summary(suite) == []
    pointers = [d.source_pointer for d in suite.diagnostics if d.code == EDGE_CODE]
    assert pointers == [
        "/paths/~1items/get/parameters/0/schema/minimum",
        "/paths/~1items/get/parameters/0/schema/maximum",
    ]
    assert all("does not satisfy the parameter schema" in d.message for d in suite.diagnostics if d.code == EDGE_CODE)


# --- 8. eligible parameters only ---------------------------------------------


def test_an_optional_parameter_gets_no_edge_case() -> None:
    suite = suite_of(
        [
            param("a", {"type": "string"}),
            param("opt", {"type": "integer", "minimum": 1, "maximum": 9}, "header", required=False),
        ]
    )

    assert summary(suite) == []


def test_a_reserved_header_gets_no_edge_case() -> None:
    suite = suite_of(
        [
            param("a", {"type": "string"}),
            param("Accept", {"type": "string", "minLength": 1, "maxLength": 3}, "header"),
        ]
    )

    assert summary(suite) == []


@pytest.mark.parametrize("keyword", ["enum", "const"])
def test_enum_and_const_parameters_get_no_edge_case(keyword: str) -> None:
    value = [1, 2] if keyword == "enum" else 2
    suite = suite_of([param("n", {"type": "integer", keyword: value, "maximum": 9})])

    assert summary(suite) == []


@pytest.mark.parametrize(
    "schema",
    [
        {"type": "boolean"},
        {"type": "array", "items": {"type": "integer"}, "maxItems": 3},
        {"type": "object"},
        {"type": "null"},
        {"maximum": 5},
        {"type": ["integer", "string"], "maximum": 5},
    ],
    ids=lambda schema: json.dumps(schema),
)
def test_other_schemas_get_no_edge_case(schema: dict[str, Any]) -> None:
    suite = suite_of([param("p", schema, required=False), param("r", {"type": "string"})])

    assert summary(suite) == []


def test_a_parameter_with_content_gets_no_edge_case() -> None:
    entry = param("p", None, content={"application/json": {"schema": {"type": "integer", "maximum": 9}}})
    suite = suite_of([entry])

    assert summary(suite) == []


def test_a_3_1_type_list_with_null_supports_edges() -> None:
    schema = {"type": ["integer", "null"], "minimum": 1, "maximum": 9}
    suite = suite_of([param("n", schema)])

    assert summary(suite) == [("maximum", "n", 9)]
    assert satisfies(schema, 9)


def test_3_0_nullable_supports_edges() -> None:
    schema = {"type": "integer", "nullable": True, "minimum": 1, "maximum": 9}
    suite = suite_of([param("n", schema)], version="3.0.3")

    assert summary(suite) == [("maximum", "n", 9)]


# --- 9. stable ids, ordering, determinism ------------------------------------


def test_the_case_id_uses_a_length_prefixed_variant() -> None:
    suite = suite_of([param("a:b", {"type": "integer", "minimum": 1, "maximum": 9}, "header")])

    [case] = edge_cases(suite)
    assert case.case_id == build_case_id(
        "positive", "/items", "get", "parameter-numeric-valid-edge:header:3:a:b:maximum:9"
    )
    assert case.category == "positive"
    assert case.violated_constraint is None
    assert case.affected_property is None


def test_the_string_case_id_uses_the_length() -> None:
    suite = suite_of([param("s", {"type": "string", "minLength": 1, "maxLength": 3}, "cookie")])

    [case] = edge_cases(suite)
    assert case.case_id == build_case_id(
        "positive", "/items", "get", "parameter-string-valid-edge:cookie:1:s:minLength:1"
    )


def test_case_ids_are_unique_and_the_step_runs_last() -> None:
    suite = suite_of(
        [
            param("a", {"type": "integer", "minimum": 1, "maximum": 9}),
            param("s", {"type": "string", "minLength": 1, "maxLength": 3}, "header"),
        ]
    )

    ids = [case.case_id for case in suite.cases]
    assert len(set(ids)) == len(ids)
    first_edge = min(i for i, case in enumerate(suite.cases) if is_parameter_edge(case))
    assert all(is_parameter_edge(case) for case in suite.cases[first_edge:])
    assert all(case.category == "negative" for case in suite.cases[1:first_edge])


def test_repeated_generation_is_byte_identical() -> None:
    raw = document(
        [
            param("id", {"type": "integer", "minimum": 1, "maximum": 9}, "path"),
            param("q", {"type": "string", "minLength": 1, "maxLength": 3}),
            param("x", {"type": "number", "exclusiveMaximum": 2.5}, "cookie"),
        ]
    )

    outputs = {generate_test_suite(normalize_openapi_document(copy.deepcopy(raw))).model_dump_json() for _ in range(3)}
    assert len(outputs) == 1


# --- 10. unaffected data is preserved -----------------------------------------

BODY = {
    "required": True,
    "content": {
        "application/json": {
            "schema": {
                "type": "object",
                "required": ["n"],
                "properties": {"n": {"type": "integer", "minimum": 1, "maximum": 9}},
            }
        }
    },
}


def body_document(parameters: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
    raw = document(parameters, method="post", **kwargs)
    next(iter(raw["paths"].values()))["post"]["requestBody"] = BODY
    return raw


def test_every_edge_case_copies_everything_but_one_parameter() -> None:
    operation_extra = {
        "security": [{"key": []}],
        "responses": {"200": {"description": "OK", "headers": {"X-Rate": {"schema": {"type": "integer"}}}}},
    }
    raw = body_document(
        [
            param("id", {"type": "integer", "minimum": 1, "maximum": 9}, "path"),
            param("q", {"type": "string", "maxLength": 12}),
            param("opt", {"type": "integer", "maximum": 3}, "header", required=False),
            param("c", {"type": "number", "exclusiveMaximum": 4.5}, "cookie"),
        ],
        operation_extra=operation_extra,
    )
    raw["components"]["securitySchemes"] = {"key": {"type": "apiKey", "name": "k", "in": "header"}}
    suite = generate_test_suite(normalize_openapi_document(raw))

    baseline = suite.cases[0]
    edges = edge_cases(suite)
    assert [changed(suite, case)[0] for case in edges] == ["id", "q", "c"]
    for case in edges:
        name, _ = changed(suite, case)
        assert [(i.name, i.location) for i in case.parameters] == [(i.name, i.location) for i in baseline.parameters]
        assert [i for i in case.parameters if i.name != name] == [i for i in baseline.parameters if i.name != name]
        assert case.request_body == baseline.request_body
        assert case.security == baseline.security
        assert case.response_expectations == baseline.response_expectations
        assert (case.path, case.method) == (baseline.path, baseline.method)


def test_body_cases_keep_their_ids_and_order(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = body_document([param("limit", {"type": "integer", "minimum": 1, "maximum": 9})])
    new = generate_test_suite(normalize_openapi_document(raw))
    without_step(monkeypatch)
    old = generate_test_suite(normalize_openapi_document(raw))

    assert [c for c in new.cases if not is_parameter_edge(c)] == list(old.cases)
    assert new.diagnostics == old.diagnostics
    assert len(edge_cases(new)) == 1


@pytest.mark.parametrize(
    "parameters",
    [
        [param("p", {"type": "string"})],
        [param("p", {"type": "integer"}), param("q", {"type": "boolean"}, "header")],
        [param("p", {"type": "integer", "minimum": 1})],
        [param("p", {"type": "string", "minLength": 8}, "path")],
        [param("p", {"type": "integer", "minimum": 1, "maximum": 9}, required=False)],
        [param("p", {"type": "integer", "enum": [1, 2], "maximum": 9})],
    ],
    ids=["string", "unbounded", "lower-only", "path-minlength", "optional", "enum"],
)
def test_suites_without_a_parameter_edge_are_byte_identical(
    parameters: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    raw = document(parameters)
    new = generate_test_suite(normalize_openapi_document(raw))
    without_step(monkeypatch)
    old = generate_test_suite(normalize_openapi_document(raw))

    assert new.model_dump_json() == old.model_dump_json()


def test_added_cases_never_change_the_earlier_ones(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = document([param("n", {"type": "integer", "minimum": 1, "maximum": 9})])
    new = generate_test_suite(normalize_openapi_document(raw))
    without_step(monkeypatch)
    old = generate_test_suite(normalize_openapi_document(raw))

    assert new.cases[: len(old.cases)] == old.cases
    assert len(new.cases) == len(old.cases) + 1
    assert new.diagnostics == old.diagnostics


# --- 11. input immutability ---------------------------------------------------


def test_the_input_and_the_baseline_are_not_mutated() -> None:
    raw = document(
        [
            param("n", {"type": "integer", "minimum": 1, "maximum": 9}),
            param("s", {"type": "string", "minLength": 1, "maxLength": 3}, "header"),
        ]
    )
    frozen = copy.deepcopy(raw)
    result = normalize_openapi_document(raw)
    before = result.model_dump_json()

    suite = generate_test_suite(result)
    baseline_json = suite.cases[0].model_dump_json()

    assert raw == frozen
    assert result.model_dump_json() == before
    assert suite.cases[0].model_dump_json() == baseline_json
    values = [[item.value for item in case.parameters] for case in suite.cases]
    assert values[0] == [1, "sen"]
    # Every edge case owns its parameter values.
    edges = edge_cases(suite)
    assert len(edges) == 2
    assert edges[0].parameters[1] is not suite.cases[0].parameters[1]


# --- 12. every value satisfies the whole supported schema --------------------

SCHEMAS = [
    {"type": "integer", "minimum": 1, "maximum": 100},
    {"type": "integer", "exclusiveMinimum": 0, "exclusiveMaximum": 100},
    {"type": "integer", "minimum": 0, "maximum": 99, "multipleOf": 3},
    {"type": "integer", "format": "int64", "maximum": 5},
    {"type": "number", "minimum": -1.5, "maximum": 1.5},
    {"type": "number", "exclusiveMinimum": 0, "exclusiveMaximum": 1},
    {"type": "number", "minimum": 0.25, "maximum": 3, "multipleOf": 0.25},
    {"type": ["integer", "null"], "minimum": 2, "maximum": 6},
    {"type": "string", "minLength": 1, "maxLength": 12},
    {"type": "string", "minLength": 3, "maxLength": 3},
    {"type": "string", "maxLength": 100},
]


@pytest.mark.parametrize("schema", SCHEMAS, ids=lambda schema: json.dumps(schema))
@pytest.mark.parametrize("location", LOCATIONS)
def test_every_generated_value_satisfies_the_complete_schema(schema: dict[str, Any], location: str) -> None:
    suite = suite_of([param("p", schema, location)])

    for case in edge_cases(suite):
        [parameter] = case.parameters
        assert satisfies(schema, parameter.value), parameter.value
        if location == "path":
            assert parameter.value != ""
    assert len({case.case_id for case in suite.cases}) == len(suite.cases)


def test_the_sweep_produces_edge_cases() -> None:
    counts = [len(edge_cases(suite_of([param("p", schema)]))) for schema in SCHEMAS]

    assert sum(counts) >= 12
    assert counts[0] == 1  # maximum; the baseline already holds the minimum


@pytest.mark.parametrize("version", ["3.0.3", "3.1.0"])
def test_every_value_satisfies_the_schema_in_both_dialects(version: str) -> None:
    schema = {"type": "integer", "minimum": 0, "maximum": 10}
    suite = suite_of([param("p", schema)], version=version)

    assert summary(suite) == [("maximum", "p", 10)]
    for _, _, value in summary(suite):
        assert satisfies(schema, value, version)


# --- 13. budgets ---------------------------------------------------------------


def test_the_case_limit_drops_the_step_as_a_whole(monkeypatch: pytest.MonkeyPatch) -> None:
    parameters = [
        param("a", {"type": "integer", "minimum": 1, "maximum": 9}),
        param("s", {"type": "string", "minLength": 1, "maxLength": 3}, "header"),
    ]
    free = suite_of(parameters)
    assert len(edge_cases(free)) == 2

    monkeypatch.setattr(g, "_MAX_ENDPOINT_CASES", len(free.cases) - 1)
    limited = suite_of(parameters)

    assert edge_cases(limited) == []
    assert [c.case_id for c in limited.cases] == [c.case_id for c in free.cases[: len(limited.cases)]]
    assert [d.code for d in limited.diagnostics] == ["generation_case_budget_exceeded"]
    assert STEP in limited.diagnostics[0].message


def test_a_step_that_fits_the_limit_keeps_all_its_cases(monkeypatch: pytest.MonkeyPatch) -> None:
    parameters = [param("a", {"type": "integer", "minimum": 1, "maximum": 9})]
    free = suite_of(parameters)

    monkeypatch.setattr(g, "_MAX_ENDPOINT_CASES", len(free.cases))
    fitted = suite_of(parameters)

    assert fitted.model_dump_json() == free.model_dump_json()


def test_the_suite_case_limit_drops_the_step_as_a_whole(monkeypatch: pytest.MonkeyPatch) -> None:
    parameters = [param("a", {"type": "integer", "minimum": 1, "maximum": 9})]
    free = suite_of(parameters)

    monkeypatch.setattr(g, "_MAX_SUITE_CASES", len(free.cases) - 1)
    limited = suite_of(parameters)

    assert edge_cases(limited) == []
    assert [d.code for d in limited.diagnostics] == ["generation_case_budget_exceeded"]


def test_an_exhausted_expansion_limit_leaves_no_partial_cases(monkeypatch: pytest.MonkeyPatch) -> None:
    schemas = {"Count": {"type": "integer", "minimum": 1, "maximum": 9}}
    parameters = [param("n", {"$ref": "#/components/schemas/Count"})]
    free = suite_of(parameters, schemas=schemas)
    assert len(edge_cases(free)) == 1

    # Without the other parameter step, the edge step is the one that runs out of
    # expansions: it follows the reference once more than the baseline does.
    original = g._negative_steps
    monkeypatch.setattr(
        g,
        "_negative_steps",
        lambda *args: tuple(item for item in original(*args) if item[0] in (STEP,)),
    )
    only_edge = suite_of(parameters, schemas=schemas)
    assert len(edge_cases(only_edge)) == 1

    monkeypatch.setattr(g, "_MAX_ENDPOINT_EXPANSIONS", 1)
    limited = suite_of(parameters, schemas=schemas)

    assert edge_cases(limited) == []
    assert [c.case_id for c in limited.cases] == [only_edge.cases[0].case_id]
    [diagnostic] = [d for d in limited.diagnostics if d.code == "generation_expansion_budget_exceeded"]
    assert f"'{STEP}' step" in diagnostic.message


def only_edge_step(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run the parameter edge step alone, so that its budget use is isolated."""
    original = g._negative_steps
    monkeypatch.setattr(
        g, "_negative_steps", lambda *args: tuple(item for item in original(*args) if item[0] == STEP)
    )


def charged_expansions(raw: dict[str, Any]) -> tuple[GeneratedTestSuite, int]:
    """Generate and report the expansions that the whole run charged."""
    charged: list[int] = []
    original = g._GenerationBudget.charge_expansion

    def spy(self: Any, pointer: str, reference_uri: str) -> None:
        original(self, pointer, reference_uri)
        charged.append(self.endpoint_expansions)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(g._GenerationBudget, "charge_expansion", spy)
        suite = generate_test_suite(normalize_openapi_document(raw))
    return suite, len(charged)


def test_every_followed_parameter_reference_costs_one_expansion(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = document(
        [{"$ref": "#/components/parameters/Limit"}],
        parameter_components={"Limit": param("limit", {"type": "integer", "minimum": 1, "maximum": 9})},
    )
    plain = document([param("limit", {"type": "integer", "minimum": 1, "maximum": 9})])
    only_edge_step(monkeypatch)

    _, plain_count = charged_expansions(plain)
    _, ref_count = charged_expansions(raw)

    # The baseline and the edge step each follow the one reference once.
    assert plain_count == 0
    assert ref_count == 2


def test_an_exhausted_expansion_limit_in_a_parameter_reference_drops_the_step(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw = document(
        [{"$ref": "#/components/parameters/Limit"}],
        parameter_components={"Limit": param("limit", {"type": "integer", "minimum": 1, "maximum": 9})},
    )
    only_edge_step(monkeypatch)
    free = generate_test_suite(normalize_openapi_document(raw))
    assert len(edge_cases(free)) == 1

    # One unit for the baseline; the edge step's resolution is the second one.
    monkeypatch.setattr(g, "_MAX_ENDPOINT_EXPANSIONS", 1)
    limited = generate_test_suite(normalize_openapi_document(raw))

    assert edge_cases(limited) == []
    assert [c.model_dump_json() for c in limited.cases] == [free.cases[0].model_dump_json()]
    [diagnostic] = limited.diagnostics
    assert diagnostic.code == "generation_expansion_budget_exceeded"
    assert f"'{STEP}' step" in diagnostic.message
    assert diagnostic.reference_uri == "#/components/parameters/Limit"
    assert diagnostic.source_pointer == "/paths/~1items/get/parameters/0"

    # Room for both resolutions keeps the case.
    monkeypatch.setattr(g, "_MAX_ENDPOINT_EXPANSIONS", 2)
    assert generate_test_suite(normalize_openapi_document(raw)).model_dump_json() == free.model_dump_json()


def test_a_parameter_reference_chain_is_charged_per_hop(monkeypatch: pytest.MonkeyPatch) -> None:
    components = {
        "Outer": {"$ref": "#/components/parameters/Limit"},
        "Limit": param("limit", {"type": "integer", "minimum": 1, "maximum": 9}),
    }
    raw = document([{"$ref": "#/components/parameters/Outer"}], parameter_components=components)
    only_edge_step(monkeypatch)

    _, count = charged_expansions(raw)

    assert count == 4  # two hops in the baseline, two in the edge step


def reference(uri: str) -> ParameterReference:
    return ParameterReference(reference=LocalReference(uri=uri), source_scope="operation")


def resolve_with_budget(components: dict[str, Any], entry: ParameterReference) -> tuple[int, str | None]:
    """(expansions charged, code of the unsupported-operation error or None)."""
    api = SimpleNamespace(components=SimpleNamespace(parameters=components))
    budget = g._GenerationBudget()
    token = g._BUDGET.set(budget)
    try:
        try:
            g._resolve_parameter(entry, api, "/paths/~1x/get/parameters/0")  # type: ignore[arg-type]
            code = None
        except g._UnsupportedOperation as error:
            code = error.code
    finally:
        g._BUDGET.reset(token)
    return budget.endpoint_expansions, code


def test_a_parameter_reference_cycle_is_reported_and_charged_only_for_found_targets() -> None:
    components = {"A": reference("#/components/parameters/B"), "B": reference("#/components/parameters/A")}

    count, code = resolve_with_budget(components, reference("#/components/parameters/A"))

    assert code == "unsupported_parameter_reference"
    assert count == 2  # A and B were found and charged; the repeated A is the cycle


def test_a_missing_parameter_reference_is_reported_without_a_charge() -> None:
    count, code = resolve_with_budget({}, reference("#/components/parameters/Missing"))

    assert (count, code) == (0, "unsupported_parameter_reference")


def test_an_unsupported_parameter_reference_form_is_reported_without_a_charge() -> None:
    count, code = resolve_with_budget({}, reference("#/components/schemas/Wrong"))

    assert (count, code) == (0, "unsupported_parameter_reference")


def test_an_inline_parameter_costs_nothing() -> None:
    entry = Parameter(name="p", location="query", required=True, source_scope="operation")
    api = SimpleNamespace(components=SimpleNamespace(parameters={}))
    budget = g._GenerationBudget()
    token = g._BUDGET.set(budget)
    try:
        g._resolve_parameter(entry, api, "/p")  # type: ignore[arg-type]
    finally:
        g._BUDGET.reset(token)

    assert budget.endpoint_expansions == 0


def test_the_expansions_of_a_dropped_step_are_not_refunded(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = document(
        [{"$ref": "#/components/parameters/Limit"}],
        parameter_components={"Limit": param("limit", {"type": "integer", "minimum": 1, "maximum": 9})},
    )
    raw["paths"]["/other"] = {"get": {"responses": {"200": {"description": "OK"}}}}
    only_edge_step(monkeypatch)
    seen: list[tuple[int, int]] = []
    original = g._GenerationBudget.charge_expansion

    def spy(self: Any, pointer: str, reference_uri: str) -> None:
        try:
            original(self, pointer, reference_uri)
        finally:
            seen.append((self.endpoint_expansions, self.suite_expansions))

    monkeypatch.setattr(g._GenerationBudget, "charge_expansion", spy)
    monkeypatch.setattr(g, "_MAX_ENDPOINT_EXPANSIONS", 1)
    suite = generate_test_suite(normalize_openapi_document(raw))

    # The baseline charged 1; the edge step's attempt is charged (2) and kept.
    assert seen == [(1, 1), (2, 2)]
    assert [c.path for c in suite.cases] == ["/items", "/other"]


def test_the_validation_limit_drops_the_step_as_a_whole(monkeypatch: pytest.MonkeyPatch) -> None:
    parameters = [param("a", {"type": "integer", "minimum": 1, "maximum": 9})]
    free = suite_of(parameters)
    assert len(edge_cases(free)) == 1

    monkeypatch.setattr(g, "_MAX_ENDPOINT_VALIDATION_UNITS", 1)
    limited = suite_of(parameters)

    assert edge_cases(limited) == []
    assert [c.case_id for c in limited.cases] == [c.case_id for c in free.cases[: len(limited.cases)]]
    assert [d.code for d in limited.diagnostics] == ["generation_validation_budget_exceeded"]
    assert STEP in limited.diagnostics[0].message


def test_a_dropped_step_does_not_charge_cases_to_the_next_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = document([param("n", {"type": "integer", "minimum": 1, "maximum": 9})])
    raw["paths"]["/other"] = {"get": {"responses": {"200": {"description": "OK"}}}}
    free = generate_test_suite(normalize_openapi_document(raw))
    own = len([c for c in free.cases if c.path == "/items"])

    monkeypatch.setattr(g, "_MAX_ENDPOINT_CASES", own - 1)
    limited = generate_test_suite(normalize_openapi_document(raw))

    assert [c.path for c in limited.cases].count("/other") == 1
