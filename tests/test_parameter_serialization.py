"""Tests for the resolved parameter serialization metadata."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from app.services.openapi import normalize_openapi_document
from app.services.openapi.models import (
    ApiInfo,
    ApiModel,
    Components,
    Endpoint,
    LocalReference,
    MediaType,
    NormalizationResult,
    Parameter,
    ParameterReference,
    Response,
    Schema,
)
from app.services.openapi.parameter_serialization import (
    EndpointParameterSerialization,
    ParameterResolutionError,
    ResolvedParameter,
    UnsupportedParameter,
    parameter_key,
    resolve_parameter_serialization,
)
from app.services.test_generation import generate_test_suite


def param(name: str = "p", location: str = "query", **fields: Any) -> Parameter:
    """A required parameter with a string schema, unless the fields say otherwise."""
    fields.setdefault("required", True)
    if fields.get("content") is None:
        fields.setdefault("schema", Schema(raw={"type": "string"}))
    return Parameter(name=name, location=location, source_scope="operation", **fields)


def optional(name: str = "p", location: str = "query", **fields: Any) -> Parameter:
    return param(name, location, required=False, **fields)


def _content() -> dict[str, MediaType]:
    return {"application/json": MediaType(schema=Schema(raw={"type": "object"}))}


def content_param(name: str = "filter", **fields: Any) -> Parameter:
    return param(name, "query", content=_content(), **fields)


def ref(uri: str) -> ParameterReference:
    return ParameterReference(reference=LocalReference(uri=uri), source_scope="operation")


def model(
    entries: list[Any],
    components: dict[str, Any] | None = None,
    schemas: dict[str, Any] | None = None,
    version: str = "3.1.0",
) -> tuple[ApiModel, Endpoint]:
    endpoint = Endpoint(
        path="/items/{id}",
        method="get",
        parameters=tuple(entries),
        responses={"200": Response(description="ok")},
    )
    api = ApiModel(
        openapi_version=version,
        info=ApiInfo(title="T", version="1"),
        endpoints=(endpoint,),
        components=Components(
            parameters=components or {}, schemas={name: Schema(raw=raw) for name, raw in (schemas or {}).items()}
        ),
    )
    return api, endpoint


def solve(entries: list[Any], components: dict[str, Any] | None = None, **kwargs: Any) -> EndpointParameterSerialization:
    api, endpoint = model(entries, components, **kwargs)
    return resolve_parameter_serialization(api, endpoint)


def resolve(entries: list[Any], components: dict[str, Any] | None = None, **kwargs: Any) -> tuple[ResolvedParameter, ...]:
    result = solve(entries, components, **kwargs)
    assert result.unsupported == ()
    return result.parameters


def failure(entries: list[Any], components: dict[str, Any] | None = None, **kwargs: Any) -> ParameterResolutionError:
    with pytest.raises(ParameterResolutionError) as caught:
        solve(entries, components, **kwargs)
    return caught.value


def only_unsupported(entries: list[Any], **kwargs: Any) -> UnsupportedParameter:
    result = solve(entries, **kwargs)
    [item] = result.unsupported
    assert result.parameters == ()
    return item


def fields(item: ResolvedParameter) -> tuple[Any, ...]:
    return item.name, item.location, item.style, item.explode, item.allow_reserved


# 1. Direct declarations ------------------------------------------------------------------


def test_a_direct_parameter_resolves_to_its_metadata() -> None:
    [item] = resolve([param("limit", "query")])

    assert fields(item) == ("limit", "query", "form", True, False)


def test_an_endpoint_without_parameters_resolves_to_an_empty_tuple() -> None:
    assert resolve([]) == ()


def test_the_metadata_model_is_strict_and_frozen() -> None:
    [item] = resolve([param()])

    with pytest.raises(ValidationError):
        item.style = "simple"  # type: ignore[misc]
    with pytest.raises(ValidationError):
        ResolvedParameter(name="p", location="query", style="form", explode="yes", allow_reserved=False)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        ResolvedParameter(name="p", location="query", style="bogus", explode=True, allow_reserved=False)  # type: ignore[arg-type]


# 2. Local references ---------------------------------------------------------------------


def test_a_parameter_reference_resolves_through_the_api_model() -> None:
    items = resolve(
        [ref("#/components/parameters/Trace")],
        {"Trace": param("X-Trace", "header", style="simple", explode=True)},
    )

    assert [fields(item) for item in items] == [("X-Trace", "header", "simple", True, False)]


def test_an_alias_chain_resolves_to_the_final_declaration() -> None:
    items = resolve(
        [ref("#/components/parameters/A")],
        {
            "A": ref("#/components/parameters/B"),
            "B": ref("#/components/parameters/C"),
            "C": param("q", "query", allow_reserved=True),
        },
    )

    assert [fields(item) for item in items] == [("q", "query", "form", True, True)]


def test_a_reference_name_is_decoded_like_the_generator_does() -> None:
    items = resolve([ref("#/components/parameters/a~1b%20c~0d")], {"a/b c~d": param("q")})

    assert [item.name for item in items] == ["q"]


@pytest.mark.parametrize("uri", ["#/components/parameters/a%2Fb", "#/components/parameters/a%2fb", "#/components/parameters/a~1b"])
def test_a_percent_encoded_slash_belongs_to_the_component_name(uri: str) -> None:
    items = resolve([ref(uri)], {"a/b": param("q", allow_reserved=True)})

    assert [fields(item) for item in items] == [("q", "query", "form", True, True)]


def test_a_percent_encoded_slash_without_a_matching_component_is_unresolved_not_unsupported() -> None:
    error = failure([ref("#/components/parameters/a%2Fb")], {"a": param("q"), "b": param("q")})

    assert error.code == "parameter_reference_unresolved"


def test_the_prefix_is_matched_on_the_raw_reference_before_any_decoding() -> None:
    # An encoded prefix is not the prefix; the decoded form would have matched.
    for uri in ("#/components%2Fparameters/a", "#%2Fcomponents/parameters/a"):
        assert failure([ref(uri)], {"a": param("q")}).code == "parameter_reference_unsupported"


def test_a_cycle_through_differently_spelled_references_is_still_a_cycle() -> None:
    components = {"a/b": ref("#/components/parameters/a%2Fb"), "x": ref("#/components/parameters/a~1b")}

    assert failure([ref("#/components/parameters/a~1b")], components).code == "parameter_reference_cycle"


_PARITY_URIS = [
    "#/components/parameters/a~1b",
    "#/components/parameters/a%2Fb",
    "#/components/parameters/a%2fb",
    "#/components/parameters/a%20b",
    "#/components/parameters/a~0b",
    "#/components/parameters/a",
    "#/components/parameters/a/b",
    "#/components/parameters/",
    "#/components/parameters/Missing",
    "#/components/parameters/%41",
    "#/components%2Fparameters/a",
    "#/components/schemas/a",
    "#/a",
]


@pytest.mark.parametrize("uri", _PARITY_URIS)
def test_reference_parsing_agrees_with_the_generator(uri: str) -> None:
    components = {"a/b": param("q"), "a b": param("q"), "a~b": param("q"), "a": param("q"), "A": param("q")}
    api, endpoint = model([param("id", "path"), ref(uri)], components)

    suite = generate_test_suite(NormalizationResult(api=api))
    emitted = any(item.name == "q" for case in suite.cases for item in case.parameters)
    try:
        resolve_parameter_serialization(api, endpoint)
    except ParameterResolutionError:
        resolved = False
    else:
        resolved = True

    assert resolved == emitted


@pytest.mark.parametrize(
    "uri",
    [
        "#/components/schemas/Limit",
        "#/components/parameters/",
        "#/components/parameters/a/b",
        "#/Limit",
    ],
)
def test_unsupported_reference_forms_fail_explicitly(uri: str) -> None:
    error = failure([ref(uri)], {"a": param()})

    assert error.code == "parameter_reference_unsupported"
    assert uri in error.message


def test_a_missing_reference_target_fails_explicitly() -> None:
    error = failure([ref("#/components/parameters/Missing")])

    assert error.code == "parameter_reference_unresolved"
    assert "#/components/parameters/Missing" in error.message


def test_a_missing_target_inside_an_alias_chain_fails_explicitly() -> None:
    error = failure([ref("#/components/parameters/A")], {"A": ref("#/components/parameters/Gone")})

    assert error.code == "parameter_reference_unresolved"
    assert "#/components/parameters/Gone" in error.message


@pytest.mark.parametrize(
    "components",
    [
        {"A": ref("#/components/parameters/A")},
        {"A": ref("#/components/parameters/B"), "B": ref("#/components/parameters/A")},
    ],
    ids=["self", "two-step"],
)
def test_a_reference_cycle_fails_explicitly(components: dict[str, Any]) -> None:
    assert failure([ref("#/components/parameters/A")], components).code == "parameter_reference_cycle"


# 3-5. Style and explode defaults ---------------------------------------------------------


@pytest.mark.parametrize(
    ("location", "style", "explode"),
    [("path", "simple", False), ("query", "form", True), ("header", "simple", False), ("cookie", "form", True)],
)
def test_location_defaults_are_applied(location: str, style: str, explode: bool) -> None:
    [item] = resolve([param("p", location)])

    assert (item.style, item.explode) == (style, explode)


@pytest.mark.parametrize(
    ("location", "style"),
    [
        ("path", "simple"),
        ("path", "label"),
        ("path", "matrix"),
        ("query", "form"),
        ("header", "simple"),
        ("cookie", "form"),
    ],
)
def test_explode_defaults_to_true_only_for_form(location: str, style: str) -> None:
    [item] = resolve([param("p", location, style=style)])

    assert item.style == style
    assert item.explode is (style == "form")


@pytest.mark.parametrize("explicit", [True, False])
@pytest.mark.parametrize(
    ("location", "style"),
    [("path", None), ("path", "matrix"), ("query", None), ("query", "form"), ("header", None), ("cookie", None)],
)
def test_an_explicit_explode_overrides_the_default(location: str, style: str | None, explicit: bool) -> None:
    [item] = resolve([param("p", location, style=style, explode=explicit)])

    assert item.explode is explicit


# 6. allowReserved ------------------------------------------------------------------------


def test_allow_reserved_defaults_to_false_for_every_location() -> None:
    items = resolve([param("a", "path"), param("b", "query"), param("c", "header"), param("d", "cookie")])

    assert [item.allow_reserved for item in items] == [False] * 4


@pytest.mark.parametrize("explicit", [True, False])
def test_an_explicit_allow_reserved_is_kept_for_a_query_parameter(explicit: bool) -> None:
    [item] = resolve([param("q", "query", allow_reserved=explicit)])

    assert item.allow_reserved is explicit


@pytest.mark.parametrize("location", ["path", "header", "cookie"])
def test_allow_reserved_true_outside_a_query_parameter_fails_explicitly(location: str) -> None:
    error = failure([param("p", location, allow_reserved=True)])

    assert error.code == "parameter_allow_reserved_not_applicable"
    assert f"'p' in {location}" in error.message


@pytest.mark.parametrize("location", ["path", "header", "cookie"])
def test_allow_reserved_false_outside_a_query_parameter_is_accepted(location: str) -> None:
    [item] = resolve([param("p", location, allow_reserved=False)])

    assert item.allow_reserved is False


# 7-8. Identity ---------------------------------------------------------------------------


def test_the_key_folds_header_names_only() -> None:
    assert parameter_key("header", "X-Trace-ID") == ("header", "x-trace-id")
    for location in ("path", "query", "cookie"):
        assert parameter_key(location, "Mixed-Case") == (location, "Mixed-Case")  # type: ignore[arg-type]


def test_a_resolved_header_keeps_its_declared_spelling_and_a_folded_key() -> None:
    [item] = resolve([param("X-Trace-ID", "header")])

    assert item.name == "X-Trace-ID"
    assert item.key == ("header", "x-trace-id")


@pytest.mark.parametrize("location", ["path", "query", "cookie"])
def test_names_that_differ_only_in_case_are_distinct_outside_headers(location: str) -> None:
    items = resolve([param("Id", location), param("id", location)])

    assert [item.name for item in items] == ["Id", "id"]
    assert len({item.key for item in items}) == 2


def test_the_same_name_in_different_locations_is_distinct() -> None:
    items = resolve([param("id", "path"), param("id", "query"), param("id", "header"), param("id", "cookie")])

    assert [item.location for item in items] == ["path", "query", "header", "cookie"]
    assert len({item.key for item in items}) == 4


@pytest.mark.parametrize("location", ["path", "query", "header", "cookie"])
def test_a_repeated_identity_fails_explicitly(location: str) -> None:
    error = failure([param("id", location), param("id", location)])

    assert error.code == "parameter_duplicate"


def test_header_names_that_differ_only_in_case_are_the_same_identity() -> None:
    assert failure([param("X-Trace", "header"), param("x-trace", "header")]).code == "parameter_duplicate"


def test_a_reference_and_a_direct_parameter_with_one_identity_fail_explicitly() -> None:
    error = failure([param("X-Trace", "header"), ref("#/components/parameters/T")], {"T": param("x-TRACE", "header")})

    assert error.code == "parameter_duplicate"


def test_the_effective_parameter_list_of_the_normalizer_is_used_as_it_is() -> None:
    raw = {
        "openapi": "3.1.0",
        "info": {"title": "T", "version": "1"},
        "paths": {
            "/items/{id}": {
                "parameters": [
                    {"name": "id", "in": "path", "required": True, "schema": {"type": "string"}},
                    {"name": "X-Trace", "in": "header", "schema": {"type": "string"}, "explode": False},
                    {"name": "q", "in": "query", "schema": {"type": "string"}},
                ],
                "get": {
                    "parameters": [
                        {"name": "x-trace", "in": "header", "schema": {"type": "string"}, "explode": True},
                        {"name": "z", "in": "query", "allowReserved": True, "schema": {"type": "string"}},
                    ],
                    "responses": {"200": {"description": "ok"}},
                },
            }
        },
    }
    result = normalize_openapi_document(raw)
    [endpoint] = result.api.endpoints

    items = resolve_parameter_serialization(result.api, endpoint).parameters

    # The operation header replaced the path-level one in place; no merge is repeated here.
    assert [fields(item) for item in items] == [
        ("id", "path", "simple", False, False),
        ("x-trace", "header", "simple", True, False),
        ("q", "query", "form", True, False),
        ("z", "query", "form", True, True),
    ]


# 9. Invalid or unsupported combinations --------------------------------------------------


@pytest.mark.parametrize(
    ("location", "style"),
    [
        ("path", "form"),
        ("path", "spaceDelimited"),
        ("path", "deepObject"),
        ("query", "simple"),
        ("query", "matrix"),
        ("query", "label"),
        ("header", "form"),
        ("header", "label"),
        ("header", "matrix"),
        ("cookie", "simple"),
        ("cookie", "spaceDelimited"),
        ("cookie", "deepObject"),
    ],
)
def test_a_style_that_does_not_belong_to_the_location_fails_explicitly(location: str, style: str) -> None:
    error = failure([param("p", location, style=style)])

    assert error.code == "parameter_style_invalid"
    assert repr(style) in error.message
    assert f"'p' in {location}" in error.message


@pytest.mark.parametrize("style", ["Form", "SIMPLE", "space_delimited", "bogus", ""])
def test_an_unknown_or_miscased_style_is_never_replaced_by_the_default(style: str) -> None:
    for location in ("path", "query", "header", "cookie"):
        assert failure([param("p", location, style=style)]).code == "parameter_style_invalid"


def test_a_parameter_with_content_fails_explicitly() -> None:
    error = failure([content_param("filter")])

    assert error.code == "parameter_content_unsupported"
    assert "'filter' in query" in error.message


def test_a_referenced_parameter_is_validated_like_a_direct_one() -> None:
    error = failure([ref("#/components/parameters/Bad")], {"Bad": param("p", "header", style="form")})

    assert error.code == "parameter_style_invalid"


def test_an_error_names_the_endpoint() -> None:
    assert "GET /items/{id}" in failure([param("p", "query", style="simple")]).message


def test_one_invalid_parameter_fails_the_whole_endpoint() -> None:
    with pytest.raises(ParameterResolutionError):
        resolve([param("good"), param("bad", "path", style="form")])


# 11. Determinism -------------------------------------------------------------------------


def test_the_result_follows_the_declaration_order() -> None:
    items = resolve([param("z", "query"), param("a", "header"), param("m", "cookie"), param("b", "path")])

    assert [item.name for item in items] == ["z", "a", "m", "b"]


def test_repeated_resolution_gives_identical_results() -> None:
    api, endpoint = model(
        [
            ref("#/components/parameters/T"),
            param("q", "query", allow_reserved=True),
            param("id", "path", style="label"),
            content_param("filter", required=False),
        ],
        {"T": param("X-Trace", "header")},
    )

    first = resolve_parameter_serialization(api, endpoint)
    second = resolve_parameter_serialization(api, endpoint)

    assert first == second
    assert first.model_dump_json() == second.model_dump_json()
    assert isinstance(first.parameters, tuple) and isinstance(first.unsupported, tuple)


def test_equal_models_built_separately_resolve_equally() -> None:
    def build() -> tuple[ApiModel, Endpoint]:
        return model([ref("#/components/parameters/T"), param("q")], {"T": param("X-Trace", "header")})

    assert resolve_parameter_serialization(*build()) == resolve_parameter_serialization(*build())


# 12. Inputs stay unchanged ---------------------------------------------------------------


def test_the_input_models_are_not_changed() -> None:
    api, endpoint = model(
        [ref("#/components/parameters/T"), param("q", "query", style="form", allow_reserved=True), param("id", "path"), content_param(required=False)],
        {"T": param("X-Trace", "header")},
    )
    api_before, endpoint_before = api.model_dump_json(), endpoint.model_dump_json()

    resolve_parameter_serialization(api, endpoint)

    assert api.model_dump_json() == api_before
    assert endpoint.model_dump_json() == endpoint_before


def test_a_failed_resolution_does_not_change_the_inputs() -> None:
    api, endpoint = model([param("p", "query", style="simple")])
    api_before = api.model_dump_json()

    with pytest.raises(ParameterResolutionError):
        resolve_parameter_serialization(api, endpoint)

    assert api.model_dump_json() == api_before


# Optional parameters that the generator omits --------------------------------------------


def test_an_optional_content_parameter_does_not_block_the_supported_parameters() -> None:
    result = solve([param("id", "path"), optional("filter", content=_content()), param("q", "query")])

    assert [item.name for item in result.parameters] == ["id", "q"]
    assert [(item.name, item.location, item.code) for item in result.unsupported] == [
        ("filter", "query", "parameter_content_unsupported")
    ]


def test_a_required_content_parameter_fails_explicitly() -> None:
    error = failure([param("id", "path"), content_param("filter", required=True)])

    assert error.code == "parameter_content_unsupported"
    assert "'filter' in query" in error.message


def test_an_unsupported_optional_parameter_is_never_represented_as_resolved_metadata() -> None:
    result = solve([param("q"), optional("filter", content=_content()), optional("tags", schema=Schema(raw={"type": "array"}))])

    assert {item.name for item in result.parameters} == {"q"}
    assert all(isinstance(item, ResolvedParameter) for item in result.parameters)
    assert [item.name for item in result.unsupported] == ["filter", "tags"]
    assert all(isinstance(item, UnsupportedParameter) for item in result.unsupported)
    assert not {item.key for item in result.parameters} & {item.key for item in result.unsupported}


def test_an_unsupported_parameter_is_found_by_identity_so_a_case_that_holds_it_can_be_refused() -> None:
    result = solve([param("q"), optional("Filter", content=_content()), optional("X-Skip", "header", style="form")])

    found = result.find("query", "Filter")
    assert isinstance(found, UnsupportedParameter)
    assert (found.code, "Filter" in found.message) == ("parameter_content_unsupported", True)
    header = result.find("header", "x-skip")  # header names compare case-insensitively
    assert isinstance(header, UnsupportedParameter) and header.code == "parameter_style_invalid"
    assert isinstance(result.find("query", "q"), ResolvedParameter)
    assert result.find("query", "filter") is None  # a query name is case sensitive
    assert result.find("cookie", "q") is None


@pytest.mark.parametrize(
    ("entry", "code"),
    [
        (lambda: optional("p", "header", style="form"), "parameter_style_invalid"),
        (lambda: optional("p", "query", style="deepObject"), "parameter_style_schema_incompatible"),
        (lambda: optional("p", "query", allow_reserved=True, schema=Schema(raw={"type": "array"})), "parameter_schema_unsupported"),
        (lambda: optional("p", "cookie", allow_reserved=True), "parameter_allow_reserved_not_applicable"),
        (lambda: optional("p", schema=None), "parameter_schema_unsupported"),
    ],
)
def test_every_kind_of_unsupported_optional_parameter_is_listed_not_raised(entry: Any, code: str) -> None:
    assert only_unsupported([entry()]).code == code


def test_a_required_parameter_with_the_same_problem_raises_instead() -> None:
    assert failure([param("p", "header", style="form")]).code == "parameter_style_invalid"
    assert failure([param("p", "query", style="deepObject")]).code == "parameter_style_schema_incompatible"
    assert failure([param("p", schema=Schema(raw={"type": "array"}))]).code == "parameter_schema_unsupported"


def test_reference_failures_and_duplicates_still_raise_for_optional_parameters() -> None:
    assert failure([ref("#/components/parameters/Missing")]).code == "parameter_reference_unresolved"
    assert failure([optional("a"), optional("a")]).code == "parameter_duplicate"
    assert failure([optional("a"), ref("#/components/parameters/B")], {"B": content_param("a", required=False)}).code == "parameter_duplicate"


# Style and schema compatibility ----------------------------------------------------------


@pytest.mark.parametrize("style", ["deepObject", "spaceDelimited", "pipeDelimited"])
@pytest.mark.parametrize("raw", [{"type": "string"}, {"type": "integer"}, {"type": "boolean"}, {"type": "number", "minimum": 1}])
def test_array_and_object_query_styles_are_rejected_for_primitive_schemas(style: str, raw: dict[str, Any]) -> None:
    error = failure([param("p", "query", style=style, schema=Schema(raw=raw))])

    assert error.code == "parameter_style_schema_incompatible"
    assert repr(style) in error.message
    assert "primitive" in error.message
    assert "'p' in query" in error.message
    assert "GET /items/{id}" in error.message


@pytest.mark.parametrize("style", ["deepObject", "spaceDelimited", "pipeDelimited"])
def test_the_rejected_query_styles_are_listed_for_an_optional_primitive_parameter(style: str) -> None:
    item = only_unsupported([optional("p", "query", style=style)])

    assert item.code == "parameter_style_schema_incompatible"
    assert repr(style) in item.message


@pytest.mark.parametrize("style", ["deepObject", "spaceDelimited", "pipeDelimited"])
def test_the_rejected_query_styles_are_rejected_even_when_explode_is_explicit(style: str) -> None:
    assert failure([param("p", "query", style=style, explode=True)]).code == "parameter_style_schema_incompatible"


@pytest.mark.parametrize(
    "raw",
    [
        {"type": "string"},
        {"type": "integer", "minimum": 1},
        {"type": ["string", "null"]},
        {"type": ["null"]},
        {"$ref": "#/components/schemas/Alias"},
        {"$ref": "#/components/schemas/Alias", "description": "d", "x-note": 1},
        {"$ref": "#/components/schemas/Chain"},
    ],
)
def test_direct_and_referenced_primitive_schemas_are_supported(raw: dict[str, Any]) -> None:
    schemas = {"Alias": {"type": "integer"}, "Chain": {"$ref": "#/components/schemas/Alias"}}

    [item] = resolve([param("p", schema=Schema(raw=raw))], schemas=schemas)

    assert fields(item) == ("p", "query", "form", True, False)


@pytest.mark.parametrize(
    "raw",
    [
        {"type": "array", "items": {"type": "string"}},
        {"type": "object"},
        {"type": ["string", "array"]},
        {"type": ["string", "integer"]},
        {"type": []},
        {"type": "bogus"},
        {"type": 5},
        {},
        {"enum": ["a"]},
        {"oneOf": [{"type": "string"}]},
        {"$ref": "#/components/schemas/List"},
        {"$ref": "#/components/schemas/Missing"},
        {"$ref": "#/components/schemas/Alias", "minimum": 1},
        {"$ref": "#/components/schemas/Loop"},
        {"$ref": "https://example.test/schema.json"},
        {"$ref": "#/components/schemas/a/b"},
        {"$ref": "#/components/schemas/"},
        True,
    ],
)
def test_other_schemas_are_unsupported(raw: Any) -> None:
    schemas = {
        "Alias": {"type": "integer"},
        "List": {"type": "array", "items": {}},
        "Loop": {"$ref": "#/components/schemas/Loop"},
    }

    error = failure([param("p", schema=Schema(raw=raw))], schemas=schemas)

    assert error.code == "parameter_schema_unsupported"
    assert "direct primitive schema" in error.message
    assert only_unsupported([optional("p", schema=Schema(raw=raw))], schemas=schemas).code == "parameter_schema_unsupported"


def test_the_null_type_follows_the_openapi_version() -> None:
    assert resolve([param(schema=Schema(raw={"type": ["string", "null"]}))], version="3.1.0")
    assert failure([param(schema=Schema(raw={"type": ["string", "null"]}))], version="3.0.3").code == "parameter_schema_unsupported"
    assert failure([param(schema=Schema(raw={"type": "null"}))], version="3.0.3").code == "parameter_schema_unsupported"


# Agreement with the test generator -------------------------------------------------------

_AGREEMENT_SCHEMAS = {
    "string": {"type": "string"},
    "integer": {"type": "integer", "minimum": 1},
    "boolean": {"type": "boolean"},
    "nullable": {"type": ["string", "null"]},
    "alias": {"$ref": "#/components/schemas/Alias"},
    "alias-annotated": {"$ref": "#/components/schemas/Alias", "description": "d"},
    "array": {"type": "array", "items": {"type": "string"}},
    "object": {"type": "object", "properties": {"a": {"type": "string"}}},
    "union": {"type": ["string", "integer"]},
    "untyped": {"enum": ["a"]},
    "empty": {},
    "ref-to-array": {"$ref": "#/components/schemas/List"},
    "ref-with-siblings": {"$ref": "#/components/schemas/Alias", "minimum": 1},
    "missing-ref": {"$ref": "#/components/schemas/Missing"},
}


def _agreement_document(raw: dict[str, Any], *, required: bool) -> dict[str, Any]:
    return {
        "openapi": "3.1.0",
        "info": {"title": "T", "version": "1"},
        "paths": {
            "/items": {
                "get": {
                    "parameters": [{"name": "p", "in": "query", "required": required, "schema": raw}],
                    "responses": {"200": {"description": "ok"}},
                }
            }
        },
        "components": {"schemas": {"Alias": {"type": "integer"}, "List": {"type": "array", "items": {"type": "string"}}}},
    }


@pytest.mark.parametrize("required", [True, False])
@pytest.mark.parametrize("name", sorted(_AGREEMENT_SCHEMAS))
def test_the_resolver_supports_a_parameter_exactly_when_the_generator_emits_it(name: str, required: bool) -> None:
    result = normalize_openapi_document(_agreement_document(_AGREEMENT_SCHEMAS[name], required=required))
    [endpoint] = result.api.endpoints

    suite = generate_test_suite(result)
    emitted = any(item.name == "p" for case in suite.cases for item in case.parameters)
    try:
        resolution = resolve_parameter_serialization(result.api, endpoint)
    except ParameterResolutionError:
        # Only a required parameter raises; the generator then emits no case for the endpoint.
        assert required
        supported = False
    else:
        supported = bool(resolution.parameters)
        assert supported != bool(resolution.unsupported)

    assert supported == emitted


# Generator behavior for optional parameters with an unsupported serialization ------------
#
# The generator does not validate style, explode or allowReserved. It includes an optional
# primitive parameter in a positive case (the Step 8.53 inclusion case) whatever they say,
# so the resolver's `unsupported` entry is the only thing that tells the later stage not to
# send it. These tests run the real `generate_test_suite()`.


def _single_parameter_document(parameter: dict[str, Any]) -> dict[str, Any]:
    return {
        "openapi": "3.1.0",
        "info": {"title": "T", "version": "1"},
        "paths": {"/items": {"get": {"parameters": [parameter], "responses": {"200": {"description": "ok"}}}}},
    }


def _generated(parameter: dict[str, Any]) -> tuple[Any, Any, EndpointParameterSerialization]:
    result = normalize_openapi_document(_single_parameter_document(parameter))
    return generate_test_suite(result), result, resolve_parameter_serialization(result.api, result.api.endpoints[0])


def _cases_with(suite: Any, name: str) -> list[Any]:
    return [case for case in suite.cases if any(item.name == name for item in case.parameters)]


_OPTIONAL_UNSUPPORTED = [
    pytest.param("query", {"style": "deepObject"}, "parameter_style_schema_incompatible", id="query-deepObject"),
    pytest.param("query", {"style": "spaceDelimited"}, "parameter_style_schema_incompatible", id="query-spaceDelimited"),
    pytest.param("query", {"style": "pipeDelimited"}, "parameter_style_schema_incompatible", id="query-pipeDelimited"),
    pytest.param("query", {"style": "bogus"}, "parameter_style_invalid", id="query-unknown-style"),
    pytest.param("header", {"style": "form"}, "parameter_style_invalid", id="header-form"),
    pytest.param("cookie", {"style": "simple"}, "parameter_style_invalid", id="cookie-simple"),
    pytest.param("header", {"allowReserved": True}, "parameter_allow_reserved_not_applicable", id="header-allowReserved"),
    pytest.param("cookie", {"allowReserved": True}, "parameter_allow_reserved_not_applicable", id="cookie-allowReserved"),
]


@pytest.mark.parametrize(("location", "extra", "code"), _OPTIONAL_UNSUPPORTED)
def test_the_generator_includes_an_optional_primitive_parameter_the_resolver_reports_as_unsupported(
    location: str, extra: dict[str, Any], code: str
) -> None:
    suite, _, resolution = _generated({"name": "p", "in": location, "schema": {"type": "string"}, **extra})

    # The generator: no diagnostic, and exactly one case holds the parameter, the inclusion case.
    assert suite.diagnostics == ()
    [case] = _cases_with(suite, "p")
    assert case.category == "positive"
    assert f"optional_parameter_included:{location}:p" in case.provenance
    assert [item.name for item in case.parameters] == ["p"]
    # The resolver: unsupported, and never resolved.
    assert resolution.parameters == ()
    [entry] = resolution.unsupported
    assert (entry.name, entry.location, entry.code) == ("p", location, code)
    assert isinstance(resolution.find(location, "p"), UnsupportedParameter)  # type: ignore[arg-type]


@pytest.mark.parametrize(("location", "extra", "code"), _OPTIONAL_UNSUPPORTED)
def test_checking_every_case_parameter_against_the_resolution_refuses_exactly_the_unsupported_one(
    location: str, extra: dict[str, Any], code: str
) -> None:
    suite, _, resolution = _generated({"name": "p", "in": location, "schema": {"type": "string"}, **extra})

    refused = [
        (case.case_id, item.name, entry.code)
        for case in suite.cases
        for item in case.parameters
        if isinstance(entry := resolution.find(item.location, item.name), UnsupportedParameter)
    ]

    assert [(name, found) for _, name, found in refused] == [("p", code)]
    assert len(refused) == len(_cases_with(suite, "p")) == 1


@pytest.mark.parametrize(("location", "extra", "code"), _OPTIONAL_UNSUPPORTED)
def test_a_required_parameter_with_the_same_serialization_is_in_every_case_and_fails_resolution(
    location: str, extra: dict[str, Any], code: str
) -> None:
    parameter = {"name": "p", "in": location, "required": True, "schema": {"type": "string"}, **extra}
    result = normalize_openapi_document(_single_parameter_document(parameter))

    suite = generate_test_suite(result)

    positives = [case for case in suite.cases if case.category == "positive"]
    assert positives and all(any(item.name == "p" for item in case.parameters) for case in positives)
    with pytest.raises(ParameterResolutionError) as caught:
        resolve_parameter_serialization(result.api, result.api.endpoints[0])
    assert caught.value.code == code


def test_every_parameter_of_every_generated_case_has_a_resolver_entry() -> None:
    document = {
        "openapi": "3.1.0",
        "info": {"title": "T", "version": "1"},
        "paths": {
            "/items/{id}": {
                "get": {
                    "parameters": [
                        {"name": "id", "in": "path", "required": True, "schema": {"type": "integer", "minimum": 1}},
                        {"name": "limit", "in": "query", "required": True, "schema": {"type": "integer", "maximum": 5}},
                        {"name": "X-Trace", "in": "header", "schema": {"type": "string"}},
                        {"name": "sort", "in": "query", "style": "deepObject", "schema": {"type": "string"}},
                        {"name": "mode", "in": "cookie", "allowReserved": True, "schema": {"type": "string"}},
                        {"name": "tags", "in": "query", "schema": {"type": "array", "items": {"type": "string"}}},
                        {"name": "filter", "in": "query", "content": {"application/json": {"schema": {"type": "object"}}}},
                    ],
                    "responses": {"200": {"description": "ok"}},
                }
            }
        },
    }
    result = normalize_openapi_document(document)
    suite = generate_test_suite(result)
    resolution = resolve_parameter_serialization(result.api, result.api.endpoints[0])

    in_cases = {(item.location, item.name) for case in suite.cases for item in case.parameters}
    assert in_cases >= {("path", "id"), ("query", "limit"), ("header", "X-Trace"), ("query", "sort"), ("cookie", "mode")}
    assert not {("query", "tags"), ("query", "filter")} & in_cases  # the generator omits these
    assert all(resolution.find(location, name) is not None for location, name in in_cases)  # type: ignore[arg-type]
    assert {item.name for item in resolution.parameters} == {"id", "limit", "X-Trace"}
    assert {item.name: item.code for item in resolution.unsupported} == {
        "sort": "parameter_style_schema_incompatible",
        "mode": "parameter_allow_reserved_not_applicable",
        "tags": "parameter_schema_unsupported",
        "filter": "parameter_content_unsupported",
    }
    # An unsupported parameter is present in a case exactly when the generator included it.
    refused = {
        (item.location, item.name)
        for case in suite.cases
        for item in case.parameters
        if isinstance(resolution.find(item.location, item.name), UnsupportedParameter)
    }
    assert refused == {("query", "sort"), ("cookie", "mode")}


# Endpoint identity -------------------------------------------------------------------------


def _endpoint(path: str, method: str, entries: list[Any] | None = None) -> tuple[ApiModel, Endpoint]:
    api, endpoint = model(entries or [])
    endpoint = Endpoint(
        path=path, method=method, parameters=tuple(entries or []), responses={"200": Response(description="ok")}
    )
    return api.model_copy(update={"endpoints": (endpoint,)}), endpoint


@pytest.mark.parametrize(
    "path",
    ["/", "/items", "/items/{id}", "/a/{x}/b/{y}.json", "/items/", "/Ünï/{id}", "/a%20b", "/Items/{ID}"],
)
def test_the_resolver_copies_the_exact_endpoint_path(path: str) -> None:
    api, endpoint = _endpoint(path, "get")

    result = resolve_parameter_serialization(api, endpoint)

    assert result.path == path
    assert result.path == endpoint.path


@pytest.mark.parametrize("method", ["get", "put", "post", "delete", "options", "head", "patch", "trace"])
def test_the_resolver_copies_the_exact_endpoint_method(method: str) -> None:
    api, endpoint = _endpoint("/items", method)

    result = resolve_parameter_serialization(api, endpoint)

    assert result.method == method == endpoint.method
    assert result.method != method.upper()  # never re-cased


def test_the_identity_is_copied_even_when_the_endpoint_has_no_parameters_or_unsupported_ones() -> None:
    api, endpoint = _endpoint("/x/{id}", "patch", [param("id", "path"), optional("f", "query", style="deepObject")])

    result = resolve_parameter_serialization(api, endpoint)

    assert (result.path, result.method) == ("/x/{id}", "patch")
    assert [item.name for item in result.parameters] == ["id"]
    assert [item.name for item in result.unsupported] == ["f"]
    empty_api, empty_endpoint = _endpoint("/y", "get")
    assert resolve_parameter_serialization(empty_api, empty_endpoint).parameters == ()


def test_the_identity_fields_are_required_and_have_no_defaults() -> None:
    assert EndpointParameterSerialization.model_fields["path"].is_required()
    assert EndpointParameterSerialization.model_fields["method"].is_required()
    with pytest.raises(ValidationError):
        EndpointParameterSerialization()  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        EndpointParameterSerialization(path="/items")  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        EndpointParameterSerialization(method="get")  # type: ignore[call-arg]
    assert EndpointParameterSerialization(path="/items", method="get").parameters == ()


def test_the_identity_fields_are_strict_and_frozen() -> None:
    result = solve([param()])

    for bad in (dict(path=1, method="get"), dict(path="/a", method=None), dict(path=b"/a", method="get")):
        with pytest.raises(ValidationError):
            EndpointParameterSerialization(**bad)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        result.path = "/other"  # type: ignore[misc]
    with pytest.raises(ValidationError):
        result.method = "post"  # type: ignore[misc]
    with pytest.raises(ValidationError):
        EndpointParameterSerialization(path="/a", method="get", extra=1)  # type: ignore[call-arg]


def test_identity_does_not_change_the_order_or_split_of_the_entries() -> None:
    api, endpoint = _endpoint(
        "/items/{id}",
        "get",
        [param("b"), optional("deep", style="deepObject"), param("a", "header", style="simple"), optional("c")],
    )

    result = resolve_parameter_serialization(api, endpoint)

    assert [item.name for item in result.parameters] == ["b", "a", "c"]
    assert [item.name for item in result.unsupported] == ["deep"]
    assert isinstance(result.find("query", "deep"), UnsupportedParameter)
    assert result.find("header", "A") is result.parameters[1]


def test_the_identity_matches_the_generated_cases_of_the_endpoint() -> None:
    document = {
        "openapi": "3.1.0",
        "info": {"title": "T", "version": "1"},
        "paths": {
            "/items/{id}": {
                "post": {
                    "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}],
                    "responses": {"200": {"description": "ok"}},
                },
            },
            "/items": {"get": {"responses": {"200": {"description": "ok"}}}},
        },
    }
    result = normalize_openapi_document(document)
    suite = generate_test_suite(result)
    assert suite.diagnostics == ()

    for endpoint in result.api.endpoints:
        identity = resolve_parameter_serialization(result.api, endpoint)
        cases = [case for case in suite.cases if (case.path, case.method) == (identity.path, identity.method)]
        assert cases
        assert {(case.path, case.method) for case in cases} == {(endpoint.path, endpoint.method)}
    assert {(case.path, case.method) for case in suite.cases} == {("/items/{id}", "post"), ("/items", "get")}
