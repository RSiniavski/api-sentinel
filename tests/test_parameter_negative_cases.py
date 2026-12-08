"""Tests for the negative cases of scalar parameters (Step 8.51).

One case violates one constraint of one scalar path, query, header or cookie
parameter: enum, const, the numeric bounds, the string length bounds and, for
integer, number and boolean schemas only, the type. The tests use whole OpenAPI
documents, so they cover the Normalizer's parameter and schema references too.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

import app.services.test_generation.generator as g
from app.services.openapi import normalize_openapi_document
from app.services.test_generation import GeneratedTestCase, GeneratedTestSuite, generate_test_suite
from app.services.test_generation.generator import build_case_id

CODE = "parameter_negative_no_safe_candidate"
STEP = "parameter_constraints"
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
        "components": {
            "schemas": schemas or {},
            "parameters": parameter_components or {},
        },
    }


def suite_of(parameters: list[dict[str, Any]], **kwargs: Any) -> GeneratedTestSuite:
    return generate_test_suite(normalize_openapi_document(document(parameters, **kwargs)))


def parameter_cases(suite: GeneratedTestSuite) -> list[GeneratedTestCase]:
    """The negative cases of the parameter-constraint step (these endpoints have no body)."""
    return [
        case
        for case in suite.cases
        if case.category == "negative" and case.violated_constraint != "required_parameter"
    ]


def values_of(case: GeneratedTestCase) -> list[tuple[str, str, Any]]:
    return [(item.name, item.location, item.value) for item in case.parameters]


def summary(suite: GeneratedTestSuite) -> list[tuple[str, str, Any]]:
    """(constraint, parameter name, value) of every parameter-constraint case."""
    result = []
    baseline = {(i.name, i.location): i.value for i in suite.cases[0].parameters}
    for case in parameter_cases(suite):
        changed = [
            item
            for item in case.parameters
            if (item.name, item.location) not in baseline
            or baseline[(item.name, item.location)] != item.value
        ]
        assert len(changed) == 1, "exactly one parameter must change"
        result.append((case.violated_constraint, changed[0].name, changed[0].value))
    return result


def diagnostics_of(suite: GeneratedTestSuite) -> list[tuple[str, str]]:
    return [(item.code, item.source_pointer) for item in suite.diagnostics if item.code == CODE]


def only_violates(schema: dict[str, Any], keyword: str, value: Any, version: str = "3.1.0") -> bool:
    """`value` breaks `keyword` and satisfies every other keyword of the schema."""
    others = {key: item for key, item in schema.items() if key != keyword}
    if keyword == "type":
        # The same exclusions as the generator: `type`, the 3.0 `nullable` flag and,
        # for integer and number, `format` (it only describes numbers).
        base = schema["type"] if isinstance(schema["type"], str) else next(
            item for item in schema["type"] if item != "null"
        )
        ignored = {"type", "nullable"} | ({"format"} if base in {"integer", "number"} else set())
        remaining = {key: item for key, item in schema.items() if key not in ignored}
        return not g._matches(schema, value, version, "request", 0) and g._matches(
            remaining, value, version, "request", 0
        )
    return not g._matches(schema, value, version, "request", 0) and g._matches(
        others, value, version, "request", 0
    )


# --- 1. every constraint family, in all four locations -----------------------

FAMILIES = [
    pytest.param(
        {"type": "string", "enum": ["a", "b"]}, "enum", "sentinel", id="enum"
    ),
    pytest.param({"type": "string", "const": "a"}, "const", "sentinel", id="const"),
    pytest.param({"type": "integer", "minimum": 1}, "minimum", 0, id="minimum"),
    pytest.param({"type": "integer", "maximum": 100}, "maximum", 101, id="maximum"),
    pytest.param(
        {"type": "integer", "exclusiveMinimum": 5}, "exclusiveMinimum", 5, id="exclusiveMinimum"
    ),
    pytest.param(
        {"type": "integer", "exclusiveMaximum": 5}, "exclusiveMaximum", 5, id="exclusiveMaximum"
    ),
    pytest.param({"type": "string", "minLength": 2}, "minLength", "x", id="minLength"),
    pytest.param({"type": "string", "maxLength": 3}, "maxLength", "xxxx", id="maxLength"),
    pytest.param({"type": "integer"}, "type", "wrong-type", id="type-integer"),
    pytest.param({"type": "number"}, "type", "wrong-type", id="type-number"),
    pytest.param({"type": "boolean"}, "type", "wrong-type", id="type-boolean"),
]


@pytest.mark.parametrize("location", LOCATIONS)
@pytest.mark.parametrize(("schema", "constraint", "expected"), FAMILIES)
def test_every_constraint_family_in_every_location(
    location: str, schema: dict[str, Any], constraint: str, expected: Any
) -> None:
    suite = suite_of([param("p", schema, location)])

    expected_cases = [(constraint, "p", expected)]
    if constraint != "type" and schema["type"] in {"integer", "number", "boolean"}:
        expected_cases.append(("type", "p", "wrong-type"))  # wrong-type is always added too
    assert summary(suite) == expected_cases
    [case] = [c for c in parameter_cases(suite) if c.violated_constraint == constraint]
    assert only_violates(schema, constraint, case.parameters[0].value)
    assert suite.diagnostics == ()


@pytest.mark.parametrize("location", LOCATIONS)
def test_the_case_is_identified_by_variant_and_provenance_only(location: str) -> None:
    suite = suite_of([param("limit", {"type": "integer", "minimum": 1}, location)])

    [case] = [c for c in parameter_cases(suite) if c.violated_constraint == "minimum"]
    assert case.case_id == build_case_id(
        "negative", suite.cases[0].path, "get", f"parameter-minimum:{location}:5:limit"
    )
    assert case.affected_property is None
    assert case.violated_constraint == "minimum"
    assert case.expected_outcome == "request_rejection_status_unspecified"
    assert case.provenance[-1] == f"violated_constraint:minimum:parameter:{location}:limit"
    assert case.provenance[-2] == "/paths/~1items" + (
        "~1{limit}" if location == "path" else ""
    ) + "/get/parameters/0/schema/minimum"
    assert case.parameters[0].provenance == case.provenance[-7:-1][-len(case.parameters[0].provenance):]


def test_variant_is_length_prefixed_so_that_a_colon_in_a_name_is_unambiguous() -> None:
    first = suite_of([param("a:b", {"type": "integer", "minimum": 1}, "header")])
    second = suite_of([param("a", {"type": "integer", "minimum": 1}, "header")])

    [case] = [c for c in parameter_cases(first) if c.violated_constraint == "minimum"]
    assert case.case_id == build_case_id("negative", "/items", "get", "parameter-minimum:header:3:a:b")
    assert case.provenance[-1] == "violated_constraint:minimum:parameter:header:a:b"
    assert case.case_id != [c for c in parameter_cases(second) if c.violated_constraint == "minimum"][0].case_id


def test_cases_of_one_parameter_follow_the_fixed_constraint_order() -> None:
    schema = {"type": "integer", "minimum": 1, "maximum": 9, "exclusiveMaximum": 12}
    suite = suite_of([param("n", schema)])

    # exclusiveMaximum 12 is looser than maximum 9: its violation would also break
    # maximum, so it only gets a diagnostic.
    assert [item[0] for item in summary(suite)] == ["minimum", "maximum", "type"]
    assert diagnostics_of(suite) == [(CODE, "/paths/~1items/get/parameters/0/schema/exclusiveMaximum")]
    free = suite_of([param("n", {"type": "integer", "minimum": 1, "maximum": 9, "exclusiveMinimum": 0})])
    assert [item[0] for item in summary(free)][-1] == "type"
    assert len({case.case_id for case in suite.cases}) == len(suite.cases)


def test_string_cases_follow_the_family_order() -> None:
    schema = {"type": "string", "enum": ["abc", "abcd"], "minLength": 3, "maxLength": 4}
    suite = suite_of([param("s", schema)])

    # The enum candidate satisfies both length bounds; a length violation cannot
    # satisfy the enum, so neither length bound has a safe candidate.
    assert summary(suite) == [("enum", "s", "abcx")]
    assert diagnostics_of(suite) == [
        (CODE, "/paths/~1items/get/parameters/0/schema/minLength"),
        (CODE, "/paths/~1items/get/parameters/0/schema/maxLength"),
    ]


# --- 2. required, optional and path parameters, declaration order ------------


def test_required_and_path_parameters_replace_their_baseline_value_in_place() -> None:
    suite = suite_of(
        [
            param("id", {"type": "integer", "minimum": 1}, "path"),
            param("q", {"type": "integer", "maximum": 9}),
            param("h", {"type": "string"}, "header"),
        ]
    )

    baseline = values_of(suite.cases[0])
    by_constraint = {}
    for c in parameter_cases(suite):
        changed = [v for v in values_of(c) if v not in baseline]
        by_constraint[(c.violated_constraint, changed[0][0])] = values_of(c)
    assert baseline == [("id", "path", 1), ("q", "query", 0), ("h", "header", "sentinel")]
    assert by_constraint[("minimum", "id")] == [("id", "path", 0), ("q", "query", 0), ("h", "header", "sentinel")]
    assert by_constraint[("maximum", "q")] == [("id", "path", 1), ("q", "query", 10), ("h", "header", "sentinel")]


@pytest.mark.parametrize("position", [0, 1, 2])
def test_an_optional_parameter_is_inserted_at_its_declaration_position(position: int) -> None:
    declared = [
        param("a", {"type": "string"}),
        param("b", {"type": "string"}, "header"),
        param("c", {"type": "string"}, "cookie"),
    ]
    declared.insert(position, param("opt", {"type": "integer", "minimum": 1}, required=False))

    suite = suite_of(declared)

    assert [name for name, _, _ in values_of(suite.cases[0])] == ["a", "b", "c"]
    [minimum] = [c for c in parameter_cases(suite) if c.violated_constraint == "minimum"]
    expected_names = ["a", "b", "c"]
    expected_names.insert(position, "opt")
    assert [name for name, _, _ in values_of(minimum)] == expected_names
    assert dict((n, v) for n, _, v in values_of(minimum))["opt"] == 0


def test_an_optional_parameter_is_placed_after_skipped_declarations_correctly() -> None:
    suite = suite_of(
        [
            param("Accept", {"type": "string"}, "header"),  # reserved, never sent
            param("early", {"type": "array", "items": {"type": "string"}}, required=False),
            param("a", {"type": "string"}),
            param("opt", {"type": "integer", "minimum": 1}, required=False),
            param("b", {"type": "string"}, "header"),
        ]
    )

    [minimum] = [c for c in parameter_cases(suite) if c.violated_constraint == "minimum"]
    assert [name for name, _, _ in values_of(suite.cases[0])] == ["a", "b"]
    assert [name for name, _, _ in values_of(minimum)] == ["a", "opt", "b"]


def test_an_optional_parameter_does_not_change_the_baseline_or_the_omission_cases() -> None:
    plain = suite_of([param("a", {"type": "string"})])
    with_optional = suite_of(
        [param("a", {"type": "string"}), param("opt", {"type": "integer", "minimum": 1}, required=False)]
    )

    assert with_optional.cases[:2] == plain.cases[:2]
    # The negative cases, then the inclusion case of Step 8.53.
    assert [c.violated_constraint for c in with_optional.cases[2:]] == ["minimum", "type", None]


def test_an_optional_enum_case_uses_the_value_the_baseline_would_have_selected() -> None:
    suite = suite_of(
        [param("mode", {"type": "string", "enum": ["a", "b"]}, required=False, example="b")]
    )

    assert summary(suite) == [("enum", "mode", "sentinel")]
    assert [item for item in suite.cases[0].parameters] == []


def test_a_path_parameter_is_always_required() -> None:
    suite = suite_of([param("id", {"type": "integer", "minimum": 1}, "path", required=False)])

    assert [c.violated_constraint for c in suite.cases] == [None, "minimum", "type"]
    assert [name for name, _, _ in values_of(suite.cases[0])] == ["id"]


# --- 3. OpenAPI 3.0 and 3.1 exclusive bounds ---------------------------------


def test_3_0_boolean_exclusive_bounds_replace_their_inclusive_bound() -> None:
    schema = {"type": "integer", "minimum": 0, "exclusiveMinimum": True, "maximum": 9}
    suite = suite_of([param("n", schema)], version="3.0.3")

    # `minimum` is not a target while `exclusiveMinimum` is true; the value 0 is the
    # first one the exclusive bound excludes.
    assert summary(suite) == [
        ("maximum", "n", 10),
        ("exclusiveMinimum", "n", 0),
        ("type", "n", "wrong-type"),
    ]


def test_3_0_false_exclusive_flags_are_not_targets() -> None:
    schema = {"type": "integer", "minimum": 1, "exclusiveMinimum": False, "maximum": 3, "exclusiveMaximum": False}
    suite = suite_of([param("n", schema)], version="3.0.3")

    assert [item[0] for item in summary(suite)] == ["minimum", "maximum", "type"]


def test_3_1_numeric_exclusive_bounds_are_independent_keywords() -> None:
    schema = {"type": "integer", "minimum": 1, "exclusiveMinimum": 0, "maximum": 9, "exclusiveMaximum": 10}
    suite = suite_of([param("n", schema)])

    # Every keyword is checked on its own: a violation of one that also breaks
    # another keyword is not a single-constraint violation and gets no case.
    assert summary(suite) == [("type", "n", "wrong-type")]
    assert [code for code, _ in diagnostics_of(suite)] == [CODE] * 4

    independent = suite_of(
        [param("n", {"type": "integer", "minimum": 1, "exclusiveMaximum": 10})]
    )
    assert summary(independent) == [
        ("minimum", "n", 0),
        ("exclusiveMaximum", "n", 10),
        ("type", "n", "wrong-type"),
    ]


def test_a_number_parameter_uses_the_decimal_lattice() -> None:
    suite = suite_of([param("x", {"type": "number", "minimum": 0.5})])

    assert summary(suite) == [("minimum", "x", 0.4), ("type", "x", "wrong-type")]


# --- 4. [T, null] and nullable ------------------------------------------------


def test_3_1_type_list_with_null_supports_the_constraints_of_its_scalar_type() -> None:
    suite = suite_of([param("n", {"type": ["integer", "null"], "minimum": 1})])

    assert summary(suite) == [("minimum", "n", 0), ("type", "n", "wrong-type")]
    assert diagnostics_of(suite) == []


def test_3_0_nullable_supports_the_constraints_of_its_scalar_type() -> None:
    suite = suite_of(
        [param("n", {"type": "integer", "nullable": True, "minimum": 1})], version="3.0.3"
    )

    assert summary(suite) == [("minimum", "n", 0), ("type", "n", "wrong-type")]


def test_a_single_element_type_list_behaves_like_the_type() -> None:
    suite = suite_of([param("n", {"type": ["integer"], "maximum": 5})])

    assert summary(suite) == [("maximum", "n", 6), ("type", "n", "wrong-type")]


def test_a_nullable_string_has_length_cases_but_no_wrong_type_case() -> None:
    nullable = suite_of([param("s", {"type": ["string", "null"], "maxLength": 3})])
    legacy = suite_of([param("s", {"type": "string", "nullable": True, "maxLength": 3})], version="3.0.3")

    assert summary(nullable) == [("maxLength", "s", "xxxx")]
    assert summary(legacy) == [("maxLength", "s", "xxxx")]


def test_a_type_list_with_null_supports_enum_and_boolean_wrong_type() -> None:
    suite = suite_of(
        [
            param("e", {"type": ["string", "null"], "enum": ["a", None]}),
            param("b", {"type": ["boolean", "null"]}),
        ]
    )

    assert summary(suite) == [("enum", "e", "sentinel"), ("type", "b", "wrong-type")]


@pytest.mark.parametrize("version", ["3.0.3", "3.1.0"])
def test_a_null_candidate_is_never_generated(version: str) -> None:
    suite = suite_of(
        [param("n", {"type": ["integer", "null"] if version == "3.1.0" else "integer", "minimum": 1})],
        version=version,
    )

    assert all(item.value is not None for case in suite.cases for item in case.parameters)


def test_a_baseline_value_of_none_gives_no_enum_or_const_case() -> None:
    suite = suite_of([param("n", {"type": ["integer", "null"], "const": None})])

    # `None` is no usable const original, and "wrong-type" breaks the const as well.
    assert [c.violated_constraint for c in suite.cases] == [None, "required_parameter"]
    assert all(c.violated_constraint != "const" for c in suite.cases)
    assert diagnostics_of(suite) == [(CODE, "/paths/~1items/get/parameters/0/schema/type")]


# --- 5. string parameters never get a wrong-type case ------------------------


@pytest.mark.parametrize(
    "schema",
    [
        {"type": "string"},
        {"type": "string", "minLength": 1, "maxLength": 9},
        {"type": ["string", "null"]},
        {"type": "string", "nullable": True},
        {"type": "string", "enum": ["a"]},
    ],
)
def test_no_wrong_type_case_for_a_string_parameter(schema: dict[str, Any]) -> None:
    version = "3.0.3" if "nullable" in schema else "3.1.0"
    suite = suite_of([param("s", schema)], version=version)

    assert "type" not in {c.violated_constraint for c in suite.cases}


# --- 6. unsupported, null-only, typeless and union schemas -------------------


@pytest.mark.parametrize(
    "schema",
    [
        {"type": ["integer", "string"], "minimum": 1},
        {"type": "null"},
        {"type": ["null"]},
        {"enum": ["a", "b"]},
        {"minimum": 1},
        {"type": "array", "items": {"type": "string"}, "minItems": 1},
        {"type": "object", "properties": {}},
        {"allOf": [{"type": "string"}]},
    ],
)
def test_optional_schemas_without_a_supported_scalar_type_get_no_case(schema: dict[str, Any]) -> None:
    suite = suite_of([param("a", {"type": "string"}), param("u", schema, required=False)])

    assert parameter_cases(suite) == []
    assert [c.violated_constraint for c in suite.cases] == [None, "required_parameter"]
    assert diagnostics_of(suite) == []


@pytest.mark.parametrize(
    "schema", [{"type": "null"}, {"type": ["null"]}]
)
def test_a_required_null_only_parameter_gets_no_negative_case(schema: dict[str, Any]) -> None:
    suite = suite_of([param("u", schema)])

    assert parameter_cases(suite) == []
    assert diagnostics_of(suite) == []


def test_a_required_union_skips_the_endpoint_as_before() -> None:
    suite = suite_of([param("u", {"type": ["integer", "string"]})])

    assert suite.cases == ()
    assert [item.code for item in suite.diagnostics] == ["unsupported_schema_type_union"]


def test_a_3_0_type_list_is_unsupported() -> None:
    suite = suite_of([param("u", {"type": ["integer", "null"], "minimum": 1}, required=False)], version="3.0.3")

    assert parameter_cases(suite) == []
    assert diagnostics_of(suite) == []


def test_an_unsupported_optional_parameter_reports_only_the_baseline_diagnostic() -> None:
    suite = suite_of([param("a", {"type": "string"}), param("arr", {"type": "array", "items": {"type": "string"}}, required=False)])

    assert [item.code for item in suite.diagnostics] == ["optional_parameter_unsupported_schema"]
    assert parameter_cases(suite) == []


# --- 7. parameter references and schema reference chains ---------------------


def test_a_referenced_parameter_records_the_reference_in_the_provenance() -> None:
    parameter = param("limit", {"type": "integer", "minimum": 1})
    parameters = document([{"$ref": "#/components/parameters/Limit"}], parameter_components={"Limit": parameter})

    suite = generate_test_suite(normalize_openapi_document(parameters))

    [minimum, wrong] = parameter_cases(suite)
    assert minimum.provenance == (
        "/paths/~1items/get",
        "/paths/~1items/get/parameters/0",
        "#/components/parameters/Limit",
        "/components/parameters/Limit/schema",
        "/components/parameters/Limit/schema/minimum",
        "violated_constraint:minimum:parameter:query:limit",
    )
    assert values_of(minimum) == [("limit", "query", 0)]
    assert wrong.violated_constraint == "type"


def test_a_schema_reference_chain_points_at_the_final_schema() -> None:
    schemas = {
        "Alias": {"$ref": "#/components/schemas/Count"},
        "Count": {"type": "integer", "minimum": 1},
    }
    suite = suite_of([param("n", {"$ref": "#/components/schemas/Alias"})], schemas=schemas)

    minimum = parameter_cases(suite)[0]
    assert minimum.violated_constraint == "minimum"
    assert minimum.provenance[1:-1] == (
        "/paths/~1items/get/parameters/0",
        "/paths/~1items/get/parameters/0/schema",
        "#/components/schemas/Alias",
        "#/components/schemas/Count",
        "/components/schemas/Count",
        "/components/schemas/Count/minimum",
    )
    assert minimum.parameters[0].provenance == minimum.provenance[1:-1]


def test_a_diagnostic_points_into_the_referenced_schema() -> None:
    schemas = {"Flag": {"type": "boolean", "enum": [True, False]}}
    suite = suite_of([param("f", {"$ref": "#/components/schemas/Flag"})], schemas=schemas)

    assert diagnostics_of(suite) == [
        (CODE, "/components/schemas/Flag/enum"),
        (CODE, "/components/schemas/Flag/type"),
    ]


@pytest.mark.parametrize(
    "reference",
    ["#/components/schemas/Missing", "#/components/schemas/Loop", "other.json#/Schema"],
)
def test_an_unresolvable_optional_schema_reference_adds_nothing(reference: str) -> None:
    schemas = {"Loop": {"$ref": "#/components/schemas/Loop"}}
    suite = suite_of(
        [param("a", {"type": "string"}), param("u", {"$ref": reference}, required=False)],
        schemas=schemas,
    )

    assert parameter_cases(suite) == []
    assert diagnostics_of(suite) == []
    assert len([i for i in suite.diagnostics if i.code == "optional_parameter_unsupported_schema"]) == 1


# --- 8. reserved headers ------------------------------------------------------


@pytest.mark.parametrize("name", ["Accept", "content-type", "Authorization"])
def test_reserved_headers_are_skipped_without_a_second_diagnostic(name: str) -> None:
    suite = suite_of(
        [param(name, {"type": "integer", "minimum": 1}, "header"), param("a", {"type": "string"})]
    )

    assert parameter_cases(suite) == []
    assert len(suite.diagnostics) == 1
    assert suite.diagnostics[0].code != CODE
    assert [name for name, _, _ in values_of(suite.cases[0])] == ["a"]


# --- 9. boolean enum candidates ---------------------------------------------


@pytest.mark.parametrize(("enum", "expected"), [([True], False), ([False], True)])
def test_a_boolean_enum_with_a_gap_has_the_other_value_as_its_candidate(
    enum: list[bool], expected: bool
) -> None:
    suite = suite_of([param("b", {"type": "boolean", "enum": enum})])

    # "wrong-type" would break the enum as well, so there is no type case.
    assert summary(suite) == [("enum", "b", expected)]
    assert diagnostics_of(suite) == [(CODE, "/paths/~1items/get/parameters/0/schema/type")]


def test_a_boolean_const_has_the_other_value_as_its_candidate() -> None:
    suite = suite_of([param("b", {"type": "boolean", "const": False})])

    assert summary(suite) == [("const", "b", True)]
    assert diagnostics_of(suite) == [(CODE, "/paths/~1items/get/parameters/0/schema/type")]


def test_a_boolean_enum_without_a_gap_reports_no_safe_candidate() -> None:
    suite = suite_of([param("b", {"type": "boolean", "enum": [True, False]})])

    assert summary(suite) == []
    assert diagnostics_of(suite) == [
        (CODE, "/paths/~1items/get/parameters/0/schema/enum"),
        (CODE, "/paths/~1items/get/parameters/0/schema/type"),
    ]


# --- 10. the empty string ------------------------------------------------------


@pytest.mark.parametrize("location", ["query", "header", "cookie"])
def test_an_empty_string_violates_min_length_outside_the_path(location: str) -> None:
    suite = suite_of([param("s", {"type": "string", "minLength": 1}, location)])

    assert summary(suite) == [("minLength", "s", "")]


def test_an_empty_string_is_never_a_path_candidate() -> None:
    suite = suite_of([param("s", {"type": "string", "minLength": 1}, "path")])

    assert parameter_cases(suite) == []
    assert diagnostics_of(suite) == [(CODE, "/paths/~1items~1{s}/get/parameters/0/schema/minLength")]


def test_a_longer_min_length_still_has_a_non_empty_path_candidate() -> None:
    suite = suite_of([param("s", {"type": "string", "minLength": 2}, "path")])

    assert summary(suite) == [("minLength", "s", "x")]


@pytest.mark.parametrize("location", LOCATIONS)
@pytest.mark.parametrize("keyword", ["enum", "const"])
def test_enum_and_const_candidates_are_never_empty(location: str, keyword: str) -> None:
    value = ["a"] if keyword == "enum" else "a"
    suite = suite_of([param("s", {"type": "string", keyword: value, "minLength": 0}, location)])

    [(_, _, candidate)] = [item for item in summary(suite) if item[0] == keyword]
    assert candidate not in ("", "a")
    assert candidate == "sentinel"


def test_the_enum_exclusion_does_not_change_the_declared_schema() -> None:
    schema = {"type": "string", "enum": ["a"]}
    original = json.dumps(schema)
    suite = suite_of([param("s", schema)])

    [(_, _, candidate)] = summary(suite)
    assert candidate == "sentinel"
    assert json.dumps(schema) == original


def test_the_next_candidate_is_used_when_the_first_is_in_the_enum() -> None:
    suite = suite_of([param("s", {"type": "string", "enum": ["sentinel", "negative"]})])

    assert summary(suite) == [("enum", "s", "enum-negative")]


# --- 11. maxLength of 100 or more ---------------------------------------------


@pytest.mark.parametrize(("limit", "cases"), [(99, ["xxx"]), (100, []), (255, [])])
def test_max_length_of_100_or_more_has_no_candidate(limit: int, cases: list[str]) -> None:
    suite = suite_of([param("s", {"type": "string", "maxLength": limit})])

    assert [len(value) for _, _, value in summary(suite)] == ([limit + 1] if cases else [])
    assert diagnostics_of(suite) == (
        [] if cases else [(CODE, "/paths/~1items/get/parameters/0/schema/maxLength")]
    )


# --- 12. no candidate available ------------------------------------------------


def test_a_constraint_without_a_candidate_gives_a_diagnostic_and_no_case() -> None:
    suite = suite_of(
        [param("s", {"type": "string", "format": "uuid", "enum": ["6ba7b810-9dad-11d1-80b4-00c04fd430c8"]})]
    )

    assert summary(suite) == []
    [diagnostic] = [item for item in suite.diagnostics if item.code == CODE]
    assert diagnostic.endpoint_path == "/items"
    assert diagnostic.endpoint_method == "get"
    assert diagnostic.source_pointer == "/paths/~1items/get/parameters/0/schema/enum"
    assert diagnostic.reference_uri is None
    assert diagnostic.message == (
        "No deterministic value safely violates 'enum' of the query parameter 's' "
        "while satisfying the other supported constraints."
    )


def test_min_length_zero_has_no_violating_value() -> None:
    suite = suite_of([param("s", {"type": "string", "minLength": 0})])

    assert summary(suite) == []
    assert diagnostics_of(suite) == [(CODE, "/paths/~1items/get/parameters/0/schema/minLength")]


def test_inapplicable_keywords_are_ignored() -> None:
    suite = suite_of(
        [
            param("s", {"type": "string", "minimum": 1, "maxItems": 2}),
            param("n", {"type": "integer", "minLength": 3, "maxItems": 1}),
        ]
    )

    assert summary(suite) == [("type", "n", "wrong-type")]
    assert diagnostics_of(suite) == []


# --- 13. budgets ---------------------------------------------------------------


def budget_codes(suite: GeneratedTestSuite) -> list[str]:
    return [item.code for item in suite.diagnostics if item.code != CODE]


def test_the_case_limit_drops_the_whole_step_and_nothing_else(monkeypatch: pytest.MonkeyPatch) -> None:
    parameters = [param("n", {"type": "integer", "minimum": 1, "maximum": 9})]
    free = suite_of(parameters)
    # The last case is the valid edge `maximum: 9` of the parameter (Step 8.52).
    assert [c.violated_constraint for c in free.cases] == [
        None, "required_parameter", "minimum", "maximum", "type", None,
    ]

    # Room for the baseline, the omission case and two of the three new cases: the
    # step is dropped as a whole, and an exhausted endpoint runs no later step.
    monkeypatch.setattr(g, "_MAX_ENDPOINT_CASES", 4)
    limited = suite_of(parameters)

    assert [c.violated_constraint for c in limited.cases] == [None, "required_parameter"]
    [diagnostic] = [item for item in limited.diagnostics if item.code != CODE]
    assert STEP in diagnostic.message


def test_the_suite_case_limit_drops_the_whole_step(monkeypatch: pytest.MonkeyPatch) -> None:
    parameters = [param("n", {"type": "integer", "minimum": 1})]
    monkeypatch.setattr(g, "_MAX_SUITE_CASES", 3)

    suite = suite_of(parameters)

    assert [c.violated_constraint for c in suite.cases] == [None, "required_parameter"]
    assert any(STEP in item.message for item in suite.diagnostics)


def test_a_step_that_fits_the_limit_keeps_all_its_cases(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(g, "_MAX_ENDPOINT_CASES", 6)

    suite = suite_of([param("n", {"type": "integer", "minimum": 1, "maximum": 9})])

    assert [c.violated_constraint for c in suite.cases] == [
        None, "required_parameter", "minimum", "maximum", "type", None,
    ]
    assert suite.diagnostics == ()


def test_the_dropped_step_does_not_charge_cases_to_the_next_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    first = document([param("n", {"type": "integer", "minimum": 1, "maximum": 9})])
    first["paths"]["/other"] = {"get": {"responses": {"200": {"description": "OK"}}}}
    monkeypatch.setattr(g, "_MAX_SUITE_CASES", 4)

    suite = generate_test_suite(normalize_openapi_document(first))

    # Three parameter cases would exceed the suite limit: the whole step is dropped,
    # no partial cases remain, and the budget diagnostic names the step.
    assert [(c.path, c.violated_constraint) for c in suite.cases] == [
        ("/items", None), ("/items", "required_parameter"),
    ]
    assert [d.code for d in suite.diagnostics] == ["generation_case_budget_exceeded"]


def test_the_diagnostic_limit_admits_a_prefix_and_keeps_the_cases(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(g, "_MAX_ENDPOINT_DIAGNOSTICS", 1)
    parameters = [
        param("a", {"type": "string", "minLength": 0, "maxLength": 100}),
        param("n", {"type": "integer", "minimum": 1}),
    ]

    suite = suite_of(parameters)

    assert diagnostics_of(suite) == [(CODE, "/paths/~1items/get/parameters/0/schema/minLength")]
    assert [c.violated_constraint for c in suite.cases] == [
        None, "required_parameter", "required_parameter", "minimum", "type", None,
    ]  # the last one is the valid edge `maxLength: 100` (Step 8.52); a query `minLength: 0`
    # gets no empty edge without `allowEmptyValue`


def test_an_exhausted_expansion_limit_leaves_no_partial_cases(monkeypatch: pytest.MonkeyPatch) -> None:
    schemas = {"Count": {"type": "integer", "minimum": 1}}
    parameters = [param("n", {"$ref": "#/components/schemas/Count"})]
    free = suite_of(parameters, schemas=schemas)
    assert [c.violated_constraint for c in free.cases] == [None, "required_parameter", "minimum", "type"]

    # The baseline follows the reference once; the new step needs a second hop.
    monkeypatch.setattr(g, "_MAX_ENDPOINT_EXPANSIONS", 1)
    limited = suite_of(parameters, schemas=schemas)

    assert [c.violated_constraint for c in limited.cases] == [None, "required_parameter"]
    assert any(STEP in item.message for item in limited.diagnostics)


# --- 14. exactly one parameter changes, the rest is copied -------------------


def test_every_case_changes_exactly_one_parameter_and_copies_the_rest() -> None:
    operation_extra = {
        "security": [{"key": []}],
        "responses": {"200": {"description": "OK", "headers": {"X-Rate": {"schema": {"type": "integer"}}}}},
    }
    raw = document(
        [
            param("id", {"type": "integer", "minimum": 1}, "path"),
            param("q", {"type": "string", "maxLength": 3}),
            param("opt", {"type": "boolean", "enum": [True]}, "header", required=False),
            param("c", {"type": "number", "exclusiveMaximum": 4.5}, "cookie"),
        ],
        operation_extra=operation_extra,
    )
    raw["components"]["securitySchemes"] = {"key": {"type": "apiKey", "in": "header", "name": "X-Key"}}
    suite = generate_test_suite(normalize_openapi_document(raw))
    baseline = suite.cases[0]

    cases = parameter_cases(suite)
    assert len(cases) >= 6
    for case in cases:
        assert case.path == baseline.path and case.method == baseline.method
        assert case.request_body == baseline.request_body
        assert case.security == baseline.security
        assert case.response_expectations == baseline.response_expectations
        assert case.affected_property is None
        base_values = {(i.name, i.location): i for i in baseline.parameters}
        case_values = {(i.name, i.location): i for i in case.parameters}
        changed = [
            key for key in case_values if key not in base_values or case_values[key].value != base_values[key].value
        ]
        assert len(changed) == 1
        assert set(base_values) <= set(case_values)
        # Nothing is shared with the baseline: the case is a deep copy.
        for key, item in case_values.items():
            if key in base_values and key not in changed:
                assert item == base_values[key] and item is not base_values[key]
    summary(suite)  # asserts "exactly one" again through the shared helper


# --- 15. body cases and existing suites are unchanged ------------------------

BODY = {
    "required": True,
    "content": {
        "application/json": {
            "schema": {
                "type": "object",
                "required": ["n", "tags", "s"],
                "properties": {
                    "n": {"type": "integer", "minimum": 1},
                    "s": {"type": "string", "maxLength": 4, "enum": ["ab"]},
                    "tags": {"type": "array", "minItems": 1, "items": {"type": "string"}},
                },
            }
        }
    },
}


def without_step(monkeypatch: pytest.MonkeyPatch) -> None:
    original = g._negative_steps

    def steps(*args: Any) -> Any:
        return tuple(item for item in original(*args) if item[0] != STEP)

    monkeypatch.setattr(g, "_negative_steps", steps)


def body_document(parameters: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
    raw = document(parameters, method="post", **kwargs)
    next(iter(raw["paths"].values()))["post"]["requestBody"] = BODY
    return raw


def test_body_cases_are_unchanged_by_the_new_step(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = body_document([param("limit", {"type": "integer", "minimum": 1}), param("m", {"type": "string", "maxLength": 2}, required=False)])
    with_step = generate_test_suite(normalize_openapi_document(raw))
    new_ids = {c.case_id for c in parameter_cases_of_body_endpoint(with_step)}
    without_step(monkeypatch)
    old = generate_test_suite(normalize_openapi_document(raw))

    assert new_ids
    assert [c for c in with_step.cases if c.case_id not in new_ids] == list(old.cases)
    assert with_step.diagnostics == old.diagnostics


def parameter_cases_of_body_endpoint(suite: GeneratedTestSuite) -> list[GeneratedTestCase]:
    return [c for c in suite.cases if c.provenance and c.provenance[-1].split(":")[2:3] == ["parameter"]]


def test_body_cases_keep_their_ids_and_relative_order_without_parameters(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = body_document([])
    with_step = generate_test_suite(normalize_openapi_document(raw))
    without_step(monkeypatch)
    old = generate_test_suite(normalize_openapi_document(raw))

    assert with_step.model_dump_json() == old.model_dump_json()
    assert len(old.cases) > 3


@pytest.mark.parametrize(
    "parameters",
    [
        [],
        [param("s", {"type": "string"})],
        [param("s", {"type": "string"}, "path"), param("h", {"type": "string", "format": "uuid"}, "header")],
        [param("arr", {"type": "array", "items": {"type": "string"}}, required=False)],
        [param("Accept", {"type": "integer"}, "header")],
        [param("u", {"type": ["integer", "string"]}, required=False)],
        [param("n", {"type": "null"})],
        [param("t", {"type": "string", "pattern": "^[a-z]+$", "format": "email"}, "cookie")],
    ],
)
def test_a_suite_without_constrained_scalar_parameters_is_byte_identical(
    monkeypatch: pytest.MonkeyPatch, parameters: list[dict[str, Any]]
) -> None:
    raw = body_document(parameters)
    new = generate_test_suite(normalize_openapi_document(raw)).model_dump_json()
    without_step(monkeypatch)
    old = generate_test_suite(normalize_openapi_document(raw)).model_dump_json()

    assert new == old


def test_the_new_cases_are_purely_additive(monkeypatch: pytest.MonkeyPatch) -> None:
    parameters = [param("a", {"type": "integer", "minimum": 1}), param("o", {"type": "string", "maxLength": 3}, "header", required=False)]
    raw = document(parameters)
    new = generate_test_suite(normalize_openapi_document(raw))
    added = {c.case_id for c in parameter_cases(new)}
    without_step(monkeypatch)
    old = generate_test_suite(normalize_openapi_document(raw))

    assert [c for c in new.cases if c.case_id not in added] == list(old.cases)
    assert len(added) == len(new.cases) - len(old.cases) > 0


# --- 16. placement ------------------------------------------------------------


def test_the_step_runs_after_array_bounds_and_before_the_valid_edge_cases() -> None:
    suite = generate_test_suite(
        normalize_openapi_document(body_document([param("limit", {"type": "integer", "minimum": 1})]))
    )

    constraints = [c.violated_constraint for c in suite.cases]
    array_index = max(i for i, c in enumerate(suite.cases) if c.provenance[-1].startswith("violated_constraint:minItems"))
    parameter_index = min(i for i, c in enumerate(suite.cases) if c.provenance[-1].endswith(":parameter:query:limit"))
    assert array_index < parameter_index
    assert [c.violated_constraint for c in suite.cases[parameter_index:]] == ["minimum", "type"]
    assert constraints[0] is None


# --- 17. determinism ------------------------------------------------------------


def test_repeated_generation_is_byte_identical() -> None:
    raw = body_document(
        [
            param("id", {"type": "integer", "minimum": 1, "maximum": 9}, "path"),
            param("q", {"type": "string", "enum": ["a", "b"], "maxLength": 3}),
            param("o", {"type": ["number", "null"], "exclusiveMinimum": 0.5}, "cookie", required=False),
        ]
    )

    outputs = {
        generate_test_suite(normalize_openapi_document(json.loads(json.dumps(raw)))).model_dump_json()
        for _ in range(3)
    }

    assert len(outputs) == 1
    suite = GeneratedTestSuite.model_validate_json(next(iter(outputs)))
    assert len({c.case_id for c in suite.cases}) == len(suite.cases)


def test_the_order_of_the_cases_follows_the_declaration_order() -> None:
    forward = suite_of([param("a", {"type": "integer", "minimum": 1}), param("b", {"type": "integer", "maximum": 3})])
    backward = suite_of([param("b", {"type": "integer", "maximum": 3}), param("a", {"type": "integer", "minimum": 1})])

    assert [(c, n) for c, n, _ in summary(forward)] == [("minimum", "a"), ("type", "a"), ("maximum", "b"), ("type", "b")]
    assert [(c, n) for c, n, _ in summary(backward)] == [("maximum", "b"), ("type", "b"), ("minimum", "a"), ("type", "a")]


# --- review corrections: wrong-type respects every other constraint ----------

TYPE_POINTER = "/paths/~1items/get/parameters/0/schema/type"


def type_cases(suite: GeneratedTestSuite) -> list[tuple[str, str, Any]]:
    return [item for item in summary(suite) if item[0] == "type"]


@pytest.mark.parametrize(
    "schema",
    [
        {"type": "integer", "enum": [1, 2]},
        {"type": "number", "enum": [0.5, 1.5]},
        {"type": "boolean", "enum": [True]},
        {"type": "boolean", "enum": [False]},
        {"type": "boolean", "enum": [True, False]},
        {"type": "integer", "const": 7},
        {"type": "number", "const": 2.5},
        {"type": "boolean", "const": True},
    ],
    ids=lambda schema: str(schema),
)
def test_no_wrong_type_case_when_enum_or_const_would_also_be_violated(schema: dict[str, Any]) -> None:
    suite = suite_of([param("p", schema)])

    # The default "wrong-type" string is not in the enum / equal to the const: it
    # would break two constraints, so no `type` case is emitted.
    assert type_cases(suite) == []
    assert (CODE, TYPE_POINTER) in diagnostics_of(suite)
    assert not g._matches({"type": schema["type"]}, "wrong-type", "3.1.0", "request", 0)
    assert not g._matches(
        {key: item for key, item in schema.items() if key != "type"}, "wrong-type", "3.1.0", "request", 0
    )


@pytest.mark.parametrize(
    ("schema", "expected"),
    [
        ({"type": "integer", "enum": [1, "a"]}, "a"),
        ({"type": "number", "enum": [1.5, "x", "y"]}, "x"),
        ({"type": "boolean", "enum": [True, "yes"]}, "yes"),
        ({"type": "integer", "enum": [1, 2.5]}, 2.5),
        ({"type": ["integer", "null"], "enum": [1, None, "x"]}, "x"),
    ],
    ids=lambda value: str(value),
)
def test_a_member_of_another_type_is_a_valid_isolated_wrong_type_candidate(
    schema: dict[str, Any], expected: Any
) -> None:
    suite = suite_of([param("p", schema)])

    assert type_cases(suite) == [("type", "p", expected)]
    [case] = [c for c in parameter_cases(suite) if c.violated_constraint == "type"]
    assert only_violates(schema, "type", case.parameters[0].value)
    assert not any(code == CODE and pointer == TYPE_POINTER for code, pointer in diagnostics_of(suite))


@pytest.mark.parametrize(
    "schema",
    [
        {"type": "integer", "enum": [1, "5"]},
        {"type": "number", "enum": [1.5, "2.5"]},
        {"type": "boolean", "enum": [True, "false"]},
        {"type": ["integer", "null"], "enum": [1, "null"]},
    ],
    ids=lambda schema: str(schema),
)
def test_a_string_the_wire_reads_as_the_declared_type_is_no_wrong_type(schema: dict[str, Any]) -> None:
    suite = suite_of([param("p", schema)])

    assert type_cases(suite) == []
    assert (CODE, TYPE_POINTER) in diagnostics_of(suite)


def test_wrong_type_satisfies_the_numeric_bounds_and_format_of_the_parameter() -> None:
    schema = {"type": "integer", "format": "int32", "minimum": 5, "maximum": 9, "minLength": 3}
    suite = suite_of([param("p", schema)])

    assert type_cases(suite) == [("type", "p", "wrong-type")]
    assert TYPE_POINTER not in [pointer for _, pointer in diagnostics_of(suite)]


def test_wrong_type_is_not_generated_when_a_string_keyword_would_also_break() -> None:
    suite = suite_of([param("p", {"type": "integer", "minLength": 20})])

    assert type_cases(suite) == []
    assert diagnostics_of(suite) == [(CODE, TYPE_POINTER)]


@pytest.mark.parametrize(
    "schema",
    [
        {"type": "integer", "enum": [1, "a", 5], "minimum": 1, "maximum": 5},
        {"type": "integer", "const": 3, "minimum": 1},
        {"type": "boolean", "enum": [True, "x"]},
        {"type": "number", "enum": [1.5, "x"], "minimum": 1},
    ],
    ids=lambda schema: str(schema),
)
def test_every_generated_case_violates_exactly_one_supported_constraint(schema: dict[str, Any]) -> None:
    suite = suite_of([param("p", schema)])

    results = summary(suite)
    assert results
    for constraint, _, candidate in results:
        assert only_violates(schema, constraint, candidate), (constraint, candidate)


# --- review corrections: unconstrained scalar parameters ---------------------


@pytest.mark.parametrize("kind", ["integer", "number", "boolean"])
def test_unconstrained_scalars_differ_from_the_old_output_by_one_added_type_case(
    kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw = document([param("p", {"type": kind})])
    new = generate_test_suite(normalize_openapi_document(raw))
    without_step(monkeypatch)
    old = generate_test_suite(normalize_openapi_document(raw))

    # Not byte-identical: this is the declared scope (wrong type for integer, number
    # and boolean). Everything that was generated before is unchanged and in the same
    # order; the only difference is the added `type` case at the end of the step.
    assert new.model_dump_json() != old.model_dump_json()
    assert new.cases[: len(old.cases)] == old.cases
    assert [c.violated_constraint for c in new.cases[len(old.cases):]] == ["type"]
    assert new.diagnostics == old.diagnostics
    assert [c.violated_constraint for c in old.cases] == [None, "required_parameter"]


def test_an_unconstrained_string_parameter_is_byte_identical(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = document([param("p", {"type": "string"})])
    new = generate_test_suite(normalize_openapi_document(raw))
    without_step(monkeypatch)
    old = generate_test_suite(normalize_openapi_document(raw))

    assert new.model_dump_json() == old.model_dump_json()


# --- review corrections: integer and number wire representations -------------


@pytest.mark.parametrize(
    ("text", "kind", "expected"),
    [
        ("5", "integer", True), ("-3", "integer", True), ("+7", "integer", True),
        ("5.0", "integer", True), ("1e2", "integer", True), (" 5 ", "integer", True),
        ("2.5", "integer", False), ("1e-1", "integer", False), (".5", "integer", False),
        ("a", "integer", False), ("", "integer", False), ("nan", "integer", False),
        ("inf", "integer", False), ("1_0", "integer", False), ("0x10", "integer", False),
        ("5", "number", True), ("2.5", "number", True), (".5", "number", True),
        ("-1e3", "number", True), ("5.", "number", True),
        ("nan", "number", False), ("inf", "number", False), ("1e", "number", False),
        ("a", "number", False), ("", "number", False),
        ("true", "boolean", True), ("FALSE", "boolean", True),
        ("1", "boolean", False), ("yes", "boolean", False),
        ("null", "integer", True), ("NULL", "number", True), ("null", "boolean", True),
    ],
)
def test_wire_representation_of_the_declared_scalar_type(text: str, kind: str, expected: bool) -> None:
    assert g._reads_as_type(text, kind) is expected


def test_a_decimal_string_is_a_wrong_type_candidate_for_an_integer() -> None:
    schema = {"type": "integer", "enum": [1, "2.5"]}
    suite = suite_of([param("p", schema)])

    assert type_cases(suite) == [("type", "p", "2.5")]
    [case] = [c for c in parameter_cases(suite) if c.violated_constraint == "type"]
    assert only_violates(schema, "type", case.parameters[0].value)
    assert TYPE_POINTER not in [pointer for _, pointer in diagnostics_of(suite)]


def test_a_decimal_string_is_no_wrong_type_candidate_for_a_number() -> None:
    suite = suite_of([param("p", {"type": "number", "enum": [1.5, "2.5"]})])

    assert type_cases(suite) == []
    assert (CODE, TYPE_POINTER) in diagnostics_of(suite)


def test_an_integral_decimal_string_is_no_wrong_type_candidate_for_an_integer() -> None:
    suite = suite_of([param("p", {"type": "integer", "enum": [1, "5.0"]})])

    assert type_cases(suite) == []
    assert (CODE, TYPE_POINTER) in diagnostics_of(suite)


# --- review corrections: the helper proves exactly one violation -------------


def test_the_helper_rejects_a_type_candidate_that_breaks_another_keyword() -> None:
    schema = {"type": "integer", "enum": [1, 2]}

    assert not only_violates(schema, "type", "wrong-type")  # also breaks the enum
    assert only_violates({"type": "integer", "enum": [1, "a"]}, "type", "a")
    assert not only_violates({"type": "integer", "enum": [1, "a"]}, "type", 1)  # satisfies type
    assert only_violates({"type": "integer", "format": "int32", "minimum": 1}, "type", "x")
    assert only_violates({"type": "integer", "nullable": True, "minimum": 1}, "type", "x", version="3.0.3")


SWEEP = [
    {"type": "integer"},
    {"type": "number"},
    {"type": "boolean"},
    {"type": "integer", "minimum": 1, "maximum": 9},
    {"type": "integer", "format": "int32", "minimum": 5},
    {"type": "number", "exclusiveMinimum": 0.5, "format": "double"},
    {"type": ["integer", "null"], "minimum": 1},
    {"type": ["boolean", "null"]},
    {"type": "integer", "enum": [1, "a", 2.5]},
    {"type": "number", "enum": [1.5, "x"], "minimum": 1},
    {"type": "boolean", "enum": [True, "yes"]},
    {"type": "integer", "const": 3},
    {"type": "integer", "minLength": 3, "maxLength": 50},
]


@pytest.mark.parametrize("schema", SWEEP, ids=lambda schema: str(schema))
@pytest.mark.parametrize("location", LOCATIONS)
def test_every_generated_wrong_type_case_passes_the_strong_helper(
    schema: dict[str, Any], location: str
) -> None:
    suite = suite_of([param("p", schema, location)])

    produced = type_cases(suite)
    cases = [c for c in parameter_cases(suite) if c.violated_constraint == "type"]
    assert len(cases) == len(produced)
    for case in cases:
        assert only_violates(schema, "type", case.parameters[0].value), case.parameters[0].value


def test_the_sweep_produces_wrong_type_cases() -> None:
    counts = [len(type_cases(suite_of([param("p", schema)]))) for schema in SWEEP]

    # Only the `const` schema has no wrong-type value: "wrong-type" would break it too.
    assert counts == [1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 0, 1]
