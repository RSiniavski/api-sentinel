"""Tests for API-level OpenAPI normalization."""

from __future__ import annotations

import json
from copy import deepcopy

import pytest

from app.services.openapi import OpenAPINormalizationError, normalize_openapi_document
from app.services.openapi.models import (
    LocalReference,
    MediaType,
    Parameter,
    ParameterReference,
    RequestBody,
    Response,
    Schema,
    SecurityRequirement,
    SecurityScheme,
    Server,
)
from app.services.openapi.parser import parse_openapi_document


def openapi_document(
    version: str = "3.1.1", *, include_reference_extensions: bool = True
) -> dict[str, object]:
    """Return a valid-shaped document exercising API-level data and components."""
    is_31 = version.startswith("3.1.")
    info: dict[str, object] = {
        "title": "Inventory API",
        "version": "2.4.0",
        "description": "API description",
        "termsOfService": "https://example.test/terms",
        "contact": {"name": "API Support", "email": "support@example.test"},
        "license": {"name": "MIT", "url": "https://example.test/license"},
        "x-info-extension": {"team": "platform"},
    }
    if is_31:
        info["summary"] = "Manage inventory"
    schemas: dict[str, object] = {
        "Base": {"type": "object"},
        "Envelope": {
            "type": "object",
            "properties": {"data": {"$ref": "#/components/schemas/Item"}},
            "allOf": [{"$ref": "#/components/schemas/Base"}],
            "oneOf": [{"type": "string"}],
            "anyOf": [{"type": "integer"}],
            "x-schema-extension": "retained",
        },
        "Item": {"type": "object"},
    }
    if is_31:
        schemas["Envelope"]["not"] = {"enum": ["forbidden"]}  # type: ignore[index]

    parameters: dict[str, object] = {
        "Filter": {"name": "filter", "in": "query", "schema": {"type": "string"}},
        "FilterContent": {
            "name": "filter_content",
            "in": "query",
            "content": {"application/json": {"schema": {"type": "string"}}},
        },
        "SharedId": {"$ref": "#/components/parameters/Filter"},
    }
    if is_31:
        parameters["SharedId"] = {
            "$ref": "#/components/parameters/Filter",
            "description": "Reusable",
            "summary": "Shared filter",
            **(
                {"x-reference-source": "component-library"}
                if include_reference_extensions
                else {}
            ),
        }

    components: dict[str, object] = {
        "schemas": schemas,
        "parameters": parameters,
        "requestBodies": {
            "CreateItem": {
                "description": "New item",
                "required": True,
                "content": {
                    "application/json": {
                        "schema": {"$ref": "#/components/schemas/Item"},
                        "example": {"id": 7, "name": "widget"},
                    },
                    "application/xml": {
                        "schema": {"$ref": "#/components/schemas/Item"},
                        "examples": {
                            "sample": {"summary": "Sample", "value": {"id": 7}},
                            "shared": {
                                "$ref": "#/components/examples/Sample",
                                **(
                                    {"x-example-reference": "shared"}
                                    if is_31 and include_reference_extensions
                                    else {}
                                ),
                            },
                        },
                        "encoding": {
                            "name": {
                                "contentType": "text/plain",
                                "style": "form",
                                "explode": True,
                            }
                        },
                    }
                },
                "x-body-extension": "preserved",
            },
            "SharedBody": {"$ref": "#/components/requestBodies/CreateItem"},
        },
        "responses": {
            "Success": {
                "description": "Created",
                "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Item"}}},
            },
            "SharedResponse": {"$ref": "#/components/responses/Success"},
        },
        "securitySchemes": {
            "apiKey": {"type": "apiKey", "name": "X-Key", "in": "header"},
            "oauth": {
                "type": "oauth2",
                "flows": {
                    "authorizationCode": {
                        "authorizationUrl": "https://auth.example.test/authorize",
                        "tokenUrl": "https://auth.example.test/token",
                        "refreshUrl": "https://auth.example.test/refresh",
                        "scopes": {"read:items": "Read items", "write:items": "Write items"},
                    }
                },
            },
            "bearer": {
                "$ref": "#/components/securitySchemes/apiKey",
                **(
                    {"x-scheme-reference": "shared"}
                    if is_31 and include_reference_extensions
                    else {}
                ),
            },
        },
        "examples": {
            "Sample": {"summary": "Sample item", "value": {"id": 7}},
            "SharedExample": {"$ref": "#/components/examples/Sample"},
        },
        "headers": {"RateLimit": {"description": "Remaining", "schema": {"type": "integer"}}},
        "links": {"ItemLink": {"operationId": "getItem"}},
        "callbacks": {
            "Event": {
                "{$request.body#/callbackUrl}": {
                    "post": {"responses": {"204": {"description": "No content"}}}
                }
            }
        },
    }
    if is_31:
        components["pathItems"] = {
            "SharedPath": {"get": {"responses": {"200": {"description": "OK"}}}}
        }

    return {
        "openapi": version,
        "info": info,
        "servers": [
            {
                "url": "https://{region}.example.test/v1",
                "description": "Regional endpoint",
                "variables": {"region": {"default": "us", "enum": ["us", "eu"]}},
                "x-server-extension": True,
            },
            {"url": "https://backup.example.test"},
        ],
        "security": [
            {"apiKey": [], "oauth": ["read:items", "write:items"]},
            {"bearer": []},
            {},
        ],
        "paths": {"/items": {"get": {"responses": {"200": {"description": "OK"}}}}},
        "components": components,
        "x-root-extension": ["preserved", 1],
    }


def operation(**overrides: object) -> dict[str, object]:
    """Create a minimal Operation Object and apply requested fields."""
    result: dict[str, object] = {"responses": {"200": {"description": "OK"}}}
    result.update(overrides)
    return result


@pytest.mark.parametrize("version", ["3.0.3", "3.1.1"])
def test_normalizes_api_metadata_and_path_endpoint(version: str) -> None:
    result = normalize_openapi_document(openapi_document(version))

    assert result.api.openapi_version == version
    assert result.api.info.title == "Inventory API"
    assert result.api.info.version == "2.4.0"
    assert result.api.info.summary == ("Manage inventory" if version == "3.1.1" else None)
    assert result.api.info.description == "API description"
    assert result.api.info.terms_of_service == "https://example.test/terms"
    assert result.api.info.contact == {"name": "API Support", "email": "support@example.test"}
    assert result.api.info.license == {"name": "MIT", "url": "https://example.test/license"}
    assert result.api.info.extensions == {"x-info-extension": {"team": "platform"}}
    assert len(result.api.endpoints) == 1
    assert (result.api.endpoints[0].path, result.api.endpoints[0].method) == ("/items", "get")
    assert result.diagnostics == ()
    assert result.api.extensions == {"x-root-extension": ["preserved", 1]}


@pytest.mark.parametrize("version", ["3.0.3", "3.1.1"])
def test_version_fixtures_pass_the_existing_openapi_parser(version: str) -> None:
    # openapi-spec-validator 0.9.0 currently rejects 3.1.1 Reference Object x- fields.
    document = openapi_document(version, include_reference_extensions=False)

    parsed = parse_openapi_document(json.dumps(document), "normalizer-fixture.json")

    assert parsed == document
    assert ("summary" in parsed["info"]) is (version == "3.1.1")
    assert ("pathItems" in parsed["components"]) is (version == "3.1.1")
    reference = parsed["components"]["parameters"]["SharedId"]
    assert ("summary" in reference or "description" in reference) is (version == "3.1.1")
    assert "x-reference-source" not in reference


def test_openapi_30_reference_metadata_remains_empty() -> None:
    components = normalize_openapi_document(openapi_document("3.0.3")).api.components

    parameter_ref = components.parameters["SharedId"]
    example_ref = components.request_bodies["CreateItem"].content[  # type: ignore[union-attr]
        "application/xml"
    ].examples["shared"]  # type: ignore[union-attr]
    assert isinstance(parameter_ref, ParameterReference)
    assert parameter_ref.reference.summary is None
    assert parameter_ref.reference.description is None
    assert parameter_ref.reference.extensions == {}
    assert isinstance(example_ref, LocalReference)
    assert example_ref.extensions == {}


def test_normalizes_root_servers_preserving_order_variables_and_extensions() -> None:
    api = normalize_openapi_document(openapi_document()).api

    assert api.servers == (
        Server(
            url="https://{region}.example.test/v1",
            description="Regional endpoint",
            variables={"region": {"default": "us", "enum": ["us", "eu"]}},
            extensions={"x-server-extension": True},
        ),
        Server(url="https://backup.example.test"),
    )


@pytest.mark.parametrize(
    ("servers", "expected"),
    [(None, None), ([], ())],
)
def test_root_servers_preserve_absent_and_empty_states(
    servers: list[object] | None, expected: tuple[Server, ...] | None
) -> None:
    document = openapi_document()
    if servers is None:
        del document["servers"]
    else:
        document["servers"] = servers

    assert normalize_openapi_document(document).api.servers == expected


def test_global_security_preserves_alternatives_combined_schemes_and_scope_order() -> None:
    security = normalize_openapi_document(openapi_document()).api.security

    assert security == (
        SecurityRequirement(schemes={"apiKey": (), "oauth": ("read:items", "write:items")}),
        SecurityRequirement(schemes={"bearer": ()}),
        SecurityRequirement(schemes={}),
    )
    assert security[0].schemes["oauth"] == ("read:items", "write:items")


@pytest.mark.parametrize(
    ("security", "expected"),
    [(None, None), ([], ()), ([{}], (SecurityRequirement(schemes={}),))],
)
def test_global_security_preserves_absent_empty_and_anonymous_states(
    security: list[object] | None, expected: tuple[SecurityRequirement, ...] | None
) -> None:
    document = openapi_document()
    if security is None:
        del document["security"]
    else:
        document["security"] = security

    assert normalize_openapi_document(document).api.security == expected


def test_component_registries_preserve_typed_entries_and_local_reference_edges() -> None:
    components = normalize_openapi_document(openapi_document()).api.components

    assert isinstance(components.schemas["Envelope"], Schema)
    assert components.schemas["Envelope"].raw["allOf"] == [
        {"$ref": "#/components/schemas/Base"}
    ]
    assert components.schemas["Envelope"].raw["oneOf"] == [{"type": "string"}]
    assert components.schemas["Envelope"].raw["anyOf"] == [{"type": "integer"}]
    if "not" in components.schemas["Envelope"].raw:
        assert components.schemas["Envelope"].raw["not"] == {"enum": ["forbidden"]}
    assert components.schemas["Envelope"].raw["x-schema-extension"] == "retained"

    assert isinstance(components.parameters["Filter"], Parameter)
    assert components.parameters["Filter"].source_scope == "component"  # type: ignore[union-attr]
    parameter_ref = components.parameters["SharedId"]
    assert isinstance(parameter_ref, ParameterReference)
    assert parameter_ref.reference.uri == "#/components/parameters/Filter"
    if parameter_ref.reference.description is not None:
        assert parameter_ref.reference.description == "Reusable"
        assert parameter_ref.reference.summary == "Shared filter"
        assert parameter_ref.reference.extensions == {
            "x-reference-source": "component-library"
        }
    else:
        assert parameter_ref.reference.extensions == {}
    assert parameter_ref.source_scope == "component"

    assert isinstance(components.request_bodies["CreateItem"], RequestBody)
    assert components.request_bodies["CreateItem"].required is True  # type: ignore[union-attr]
    assert isinstance(components.request_bodies["SharedBody"], LocalReference)
    assert components.request_bodies["SharedBody"].uri == "#/components/requestBodies/CreateItem"  # type: ignore[union-attr]
    assert isinstance(components.responses["Success"], Response)
    assert isinstance(components.responses["SharedResponse"], LocalReference)
    assert isinstance(components.security_schemes["apiKey"], SecurityScheme)
    assert components.security_schemes["apiKey"].location == "header"  # type: ignore[union-attr]
    assert isinstance(components.security_schemes["bearer"], LocalReference)
    assert components.security_schemes["bearer"].uri == "#/components/securitySchemes/apiKey"  # type: ignore[union-attr]
    assert components.security_schemes["bearer"].extensions == {  # type: ignore[union-attr]
        "x-scheme-reference": "shared"
    }


def test_media_type_example_examples_and_encoding_are_preserved() -> None:
    request_body = normalize_openapi_document(openapi_document()).api.components.request_bodies[
        "CreateItem"
    ]
    assert isinstance(request_body, RequestBody)
    example_media_type = request_body.content["application/json"]
    examples_media_type = request_body.content["application/xml"]

    assert isinstance(example_media_type, MediaType)
    assert example_media_type.example == {"id": 7, "name": "widget"}
    assert examples_media_type.example is None
    assert examples_media_type.examples["sample"] == {
        "summary": "Sample",
        "value": {"id": 7},
    }
    assert isinstance(examples_media_type.examples["shared"], LocalReference)
    assert examples_media_type.examples["shared"].uri == "#/components/examples/Sample"  # type: ignore[union-attr]
    assert examples_media_type.examples["shared"].extensions == {  # type: ignore[union-attr]
        "x-example-reference": "shared"
    }
    assert examples_media_type.encoding == {
        "name": {"contentType": "text/plain", "style": "form", "explode": True}
    }


def test_parameter_content_is_preserved_without_a_schema_field() -> None:
    parameter = normalize_openapi_document(openapi_document()).api.components.parameters[
        "FilterContent"
    ]

    assert isinstance(parameter, Parameter)
    assert parameter.schema is None
    assert parameter.content == {
        "application/json": MediaType(schema=Schema(raw={"type": "string"}))
    }


def test_oauth2_security_scheme_preserves_complete_flows() -> None:
    scheme = normalize_openapi_document(openapi_document()).api.components.security_schemes[
        "oauth"
    ]

    assert isinstance(scheme, SecurityScheme)
    assert scheme.type == "oauth2"
    assert scheme.flows == {
        "authorizationCode": {
            "authorizationUrl": "https://auth.example.test/authorize",
            "tokenUrl": "https://auth.example.test/token",
            "refreshUrl": "https://auth.example.test/refresh",
            "scopes": {"read:items": "Read items", "write:items": "Write items"},
        }
    }


def test_normalization_does_not_mutate_input_document() -> None:
    document = openapi_document()
    original = deepcopy(document)

    normalize_openapi_document(document)

    assert document == original


def test_reference_extensions_survive_api_model_json_round_trip() -> None:
    api = normalize_openapi_document(openapi_document()).api

    restored = type(api).model_validate_json(api.model_dump_json())

    parameter_ref = restored.components.parameters["SharedId"]
    example_ref = restored.components.request_bodies["CreateItem"].content[  # type: ignore[union-attr]
        "application/xml"
    ].examples["shared"]  # type: ignore[union-attr]
    scheme_ref = restored.components.security_schemes["bearer"]
    assert isinstance(parameter_ref, ParameterReference)
    assert parameter_ref.reference.extensions == {"x-reference-source": "component-library"}
    assert isinstance(example_ref, LocalReference)
    assert example_ref.extensions == {"x-example-reference": "shared"}
    assert isinstance(scheme_ref, LocalReference)
    assert scheme_ref.extensions == {"x-scheme-reference": "shared"}


def test_opaque_component_categories_preserve_objects_and_reference_edges() -> None:
    other = normalize_openapi_document(openapi_document()).api.components.other

    assert set(other) == {"examples", "headers", "links", "callbacks", "pathItems"}
    assert other["examples"]["Sample"] == {
        "summary": "Sample item",
        "value": {"id": 7},
    }
    assert isinstance(other["examples"]["SharedExample"], LocalReference)
    assert other["examples"]["SharedExample"].uri == "#/components/examples/Sample"  # type: ignore[union-attr]
    assert other["headers"]["RateLimit"]["schema"]["type"] == "integer"  # type: ignore[index]
    assert other["links"]["ItemLink"]["operationId"] == "getItem"  # type: ignore[index]
    assert "{$request.body#/callbackUrl}" in other["callbacks"]["Event"]  # type: ignore[operator]
    assert other["pathItems"]["SharedPath"]["get"]["responses"]["200"]["description"] == "OK"  # type: ignore[index]


def test_component_registries_have_deterministic_key_order() -> None:
    first = openapi_document()
    second = deepcopy(first)
    first_components = first["components"]
    second_components = second["components"]
    assert isinstance(first_components, dict) and isinstance(second_components, dict)
    first_components["schemas"] = {"Z": {"type": "string"}, "A": {"type": "integer"}}
    second_components["schemas"] = {"A": {"type": "integer"}, "Z": {"type": "string"}}

    normalized_first = normalize_openapi_document(first).api
    normalized_second = normalize_openapi_document(second).api

    assert normalized_first == normalized_second
    assert list(normalized_first.components.schemas) == ["A", "Z"]


def test_extracts_multiple_paths_and_all_standard_http_methods_deterministically() -> None:
    document = openapi_document()
    document["paths"] = {
        "/z": {"trace": operation(), "get": operation()},
        "/a": {
            "post": operation(),
            "patch": operation(),
            "delete": operation(),
            "put": operation(),
            "options": operation(),
            "head": operation(),
        },
    }

    endpoints = normalize_openapi_document(document).api.endpoints

    assert [(endpoint.path, endpoint.method) for endpoint in endpoints] == [
        ("/a", "post"),
        ("/a", "put"),
        ("/a", "patch"),
        ("/a", "delete"),
        ("/a", "options"),
        ("/a", "head"),
        ("/z", "get"),
        ("/z", "trace"),
    ]


def test_path_item_metadata_is_kept_separate_from_operation_metadata() -> None:
    document = openapi_document()
    document["paths"] = {
        "/metadata": {
            "summary": "Path summary",
            "description": "Path description",
            "servers": [{"url": "https://path.example.test"}],
            "parameters": [{"name": "q", "in": "query", "schema": {"type": "string"}}],
            "get": operation(
                operationId="readMetadata",
                summary="Operation summary",
                description="Operation description",
                tags=["items", "metadata"],
                deprecated=True,
                **{"x-operation": {"flag": True}},
            ),
        }
    }

    endpoint = normalize_openapi_document(document).api.endpoints[0]

    assert endpoint.path == "/metadata"
    assert endpoint.method == "get"
    assert endpoint.operation_id == "readMetadata"
    assert endpoint.summary == "Operation summary"
    assert endpoint.description == "Operation description"
    assert endpoint.tags == ("items", "metadata")
    assert endpoint.deprecated is True
    assert endpoint.path_summary == "Path summary"
    assert endpoint.path_description == "Path description"
    assert endpoint.extensions == {"x-operation": {"flag": True}}
    assert "summary" not in endpoint.extensions


def test_path_and_operation_parameters_merge_by_name_and_location() -> None:
    document = openapi_document()
    document["components"]["parameters"]["ItemId"] = {  # type: ignore[index]
        "name": "id",
        "in": "path",
        "required": True,
        "schema": {"type": "string"},
    }
    document["paths"] = {
        "/items/{id}": {
            "parameters": [
                {"$ref": "#/components/parameters/ItemId"},
                {"name": "tag", "in": "query", "schema": {"type": "string", "description": "path query"}},
                {"name": "tag", "in": "header", "schema": {"type": "string"}},
                {"name": "page", "in": "query", "schema": {"type": "integer"}},
            ],
            "get": operation(
                parameters=[
                    {"name": "id", "in": "path", "required": True, "description": "operation path", "schema": {"type": "string"}},
                    {"name": "tag", "in": "query", "description": "operation query", "schema": {"type": "string"}},
                    {"name": "tag", "in": "cookie", "schema": {"type": "string"}},
                ]
            ),
        }
    }

    result = normalize_openapi_document(document)
    endpoint = result.api.endpoints[0]

    assert [(parameter.name, parameter.location, parameter.source_scope) for parameter in endpoint.parameters if isinstance(parameter, Parameter)] == [
        ("id", "path", "operation"),
        ("tag", "query", "operation"),
        ("tag", "header", "path"),
        ("page", "query", "path"),
        ("tag", "cookie", "operation"),
    ]
    assert endpoint.parameters[0].description == "operation path"  # type: ignore[union-attr]
    assert endpoint.parameters[1].description == "operation query"  # type: ignore[union-attr]
    assert len(result.diagnostics) == 2
    assert [
        (diagnostic.parameter_name, diagnostic.parameter_location)
        for diagnostic in result.diagnostics
    ] == [("id", "path"), ("tag", "query")]
    assert all(diagnostic.original_source_scope == "path" for diagnostic in result.diagnostics)
    assert all(diagnostic.overriding_source_scope == "operation" for diagnostic in result.diagnostics)
    assert result.diagnostics[0].original_reference_uri == "#/components/parameters/ItemId"
    assert result.diagnostics[0].overriding_reference_uri is None


def test_parameter_reference_chain_is_retained_with_scope_and_diagnostic_provenance() -> None:
    document = openapi_document()
    document["components"]["parameters"].update(  # type: ignore[index]
        {
            "ItemId": {"name": "id", "in": "path", "required": True, "schema": {"type": "string"}},
            "ItemIdAlias": {"$ref": "#/components/parameters/ItemId"},
            "ItemIdAlias2": {"$ref": "#/components/parameters/ItemIdAlias"},
            "Query": {"name": "q", "in": "query", "schema": {"type": "string"}},
        }
    )
    document["paths"] = {
        "/items/{id}": {
            "parameters": [{"$ref": "#/components/parameters/ItemIdAlias2"}],
            "get": operation(
                parameters=[{"$ref": "#/components/parameters/Query"}]
            ),
        }
    }

    endpoint = normalize_openapi_document(document).api.endpoints[0]

    assert len(endpoint.parameters) == 2
    assert isinstance(endpoint.parameters[0], ParameterReference)
    assert endpoint.parameters[0].reference.uri == "#/components/parameters/ItemIdAlias2"
    assert endpoint.parameters[0].source_scope == "path"
    assert isinstance(endpoint.parameters[1], ParameterReference)
    assert endpoint.parameters[1].reference.uri == "#/components/parameters/Query"
    assert endpoint.parameters[1].source_scope == "operation"


def test_parameter_override_diagnostic_records_reference_uris() -> None:
    document = openapi_document()
    document["components"]["parameters"]["ItemId"] = {  # type: ignore[index]
        "name": "id",
        "in": "path",
        "required": True,
        "schema": {"type": "string"},
    }
    document["paths"] = {
        "/items/{id}": {
            "parameters": [{"$ref": "#/components/parameters/ItemId"}],
            "get": operation(parameters=[{
                "$ref": "#/components/parameters/ItemId",
                "description": "operation-level ref",
            }]),
        }
    }

    result = normalize_openapi_document(document)
    diagnostic = result.diagnostics[0]

    assert diagnostic.path == "/items/{id}"
    assert diagnostic.parameter_name == "id"
    assert diagnostic.parameter_location == "path"
    assert diagnostic.original_reference_uri == "#/components/parameters/ItemId"
    assert diagnostic.overriding_reference_uri == "#/components/parameters/ItemId"
    effective = result.api.endpoints[0].parameters[0]
    assert isinstance(effective, ParameterReference)
    assert effective.source_scope == "operation"


def test_multilevel_parameter_reference_identity_allows_operation_override() -> None:
    document = openapi_document()
    document["components"]["parameters"].update(  # type: ignore[index]
        {
            "ItemId": {
                "name": "id",
                "in": "path",
                "required": True,
                "schema": {"type": "string"},
            },
            "ItemIdAlias": {"$ref": "#/components/parameters/ItemId"},
            "ItemIdAlias2": {"$ref": "#/components/parameters/ItemIdAlias"},
        }
    )
    document["paths"] = {
        "/items/{id}": {
            "parameters": [{"$ref": "#/components/parameters/ItemIdAlias2"}],
            "get": operation(
                parameters=[
                    {
                        "name": "id",
                        "in": "path",
                        "required": True,
                        "description": "operation override",
                        "schema": {"type": "integer"},
                    }
                ]
            ),
        }
    }

    result = normalize_openapi_document(document)
    endpoint = result.api.endpoints[0]

    assert len(endpoint.parameters) == 1
    effective = endpoint.parameters[0]
    assert isinstance(effective, Parameter)
    assert effective.name == "id"
    assert effective.location == "path"
    assert effective.source_scope == "operation"
    assert effective.description == "operation override"
    assert len(result.diagnostics) == 1
    diagnostic = result.diagnostics[0]
    assert (diagnostic.parameter_name, diagnostic.parameter_location) == ("id", "path")
    assert diagnostic.original_reference_uri == "#/components/parameters/ItemIdAlias2"
    assert diagnostic.overriding_reference_uri is None


@pytest.mark.parametrize(
    ("component_name", "reference_uri", "location"),
    [
        ("Slash/Key", "#/components/parameters/Slash~1Key", "query"),
        ("Tilde~Key", "#/components/parameters/Tilde~0Key", "header"),
        (
            "Slash/Key",
            "#%2Fcomponents%2Fparameters%2FSlash%7E1Key",
            "query",
        ),
        (
            "Tilde~Key",
            "#%2Fcomponents%2Fparameters%2FTilde%7E0Key",
            "header",
        ),
    ],
)
def test_parameter_reference_identity_decodes_json_pointer_and_uri_escaping(
    component_name: str, reference_uri: str, location: str
) -> None:
    document = openapi_document()
    document["components"]["parameters"][component_name] = {  # type: ignore[index]
        "name": "shared",
        "in": location,
        **({"required": True} if location == "path" else {}),
        "schema": {"type": "string"},
    }
    document["paths"] = {
        "/encoded": {
            "parameters": [{"$ref": reference_uri}],
            "get": operation(
                parameters=[
                    {
                        "name": "shared",
                        "in": location,
                        **({"required": True} if location == "path" else {}),
                        "description": "operation override",
                        "schema": {"type": "integer"},
                    }
                ]
            ),
        }
    }

    result = normalize_openapi_document(document)
    endpoint = result.api.endpoints[0]

    assert len(endpoint.parameters) == 1
    effective = endpoint.parameters[0]
    assert isinstance(effective, Parameter)
    assert (effective.name, effective.location) == ("shared", location)
    assert effective.source_scope == "operation"
    assert result.diagnostics[0].original_reference_uri == reference_uri


@pytest.mark.parametrize(
    ("parameters", "message"),
    [
        (
            {
                "A": {"$ref": "#/components/parameters/B"},
                "B": {"$ref": "#/components/parameters/A"},
            },
            "Cyclic parameter reference chain",
        ),
        (
            {},
            "has no component target",
        ),
        (
            {"User": {"name": "id", "in": "path", "required": True, "schema": {"type": "string"}}},
            "Cannot determine parameter identity from local reference",
        ),
    ],
)
def test_invalid_parameter_reference_chains_raise_normalization_error(
    parameters: dict[str, object], message: str
) -> None:
    document = openapi_document()
    document["components"]["parameters"].update(parameters)  # type: ignore[index]
    reference_uri = {
        "Cyclic parameter reference chain": "#/components/parameters/A",
        "has no component target": "#/components/parameters/Missing",
        "Cannot determine parameter identity from local reference": "#/components/schemas/User",
    }[message]
    document["paths"] = {
        "/invalid": {
            "parameters": [{"$ref": reference_uri}],
            "get": operation(),
        }
    }

    with pytest.raises(OpenAPINormalizationError, match=message):
        normalize_openapi_document(document)


@pytest.mark.parametrize(
    ("scope", "parameters", "message"),
    [
        (
            "Path Item",
            [
                {"name": "filter", "in": "query", "schema": {"type": "string"}},
                {"name": "filter", "in": "query", "schema": {"type": "integer"}},
            ],
            "Duplicate Path Item parameter",
        ),
        (
            "Operation",
            [
                {"name": "filter", "in": "query", "schema": {"type": "string"}},
                {"name": "filter", "in": "query", "schema": {"type": "integer"}},
            ],
            "Duplicate Operation parameter",
        ),
    ],
)
def test_duplicate_parameter_identities_are_rejected_within_each_scope(
    scope: str, parameters: list[dict[str, object]], message: str
) -> None:
    document = openapi_document()
    path_item: dict[str, object] = {"get": operation()}
    if scope == "Path Item":
        path_item["parameters"] = parameters
    else:
        path_item["get"] = operation(parameters=parameters)
    document["paths"] = {"/duplicates": path_item}

    with pytest.raises(OpenAPINormalizationError, match=message):
        normalize_openapi_document(document)


def test_request_body_response_and_status_key_normalization() -> None:
    document = openapi_document()
    document["paths"] = {
        "/create": {
            "post": operation(
                requestBody={
                    "required": True,
                    "content": {"application/json": {"schema": {"type": "object"}}},
                },
                responses={
                    "200": {"description": "OK"},
                    "2XX": {"$ref": "#/components/responses/Success"},
                    "default": {"description": "Unexpected"},
                },
            )
        },
        "/read": {"get": operation()},
    }

    endpoints = normalize_openapi_document(document).api.endpoints
    create = next(endpoint for endpoint in endpoints if endpoint.path == "/create")
    read = next(endpoint for endpoint in endpoints if endpoint.path == "/read")

    assert isinstance(create.request_body, RequestBody)
    assert create.request_body.required is True
    assert isinstance(create.responses["200"], Response)
    assert isinstance(create.responses["2XX"], LocalReference)
    assert isinstance(create.responses["default"], Response)
    assert set(create.responses) == {"200", "2XX", "default"}
    assert read.request_body is None


def test_operation_security_preserves_inherit_empty_and_anonymous_states() -> None:
    document = openapi_document()
    document["paths"] = {
        "/inherit": {"get": operation()},
        "/disable": {"get": operation(security=[])},
        "/anonymous": {"get": operation(security=[{}])},
    }

    endpoints = {endpoint.path: endpoint for endpoint in normalize_openapi_document(document).api.endpoints}

    assert endpoints["/inherit"].security is None
    assert endpoints["/disable"].security == ()
    assert endpoints["/anonymous"].security == (SecurityRequirement(schemes={}),)


def test_path_and_operation_servers_remain_separate_and_preserve_empty_values() -> None:
    document = openapi_document()
    document["paths"] = {
        "/path-empty": {
            "servers": [],
            "get": operation(),
        },
        "/operation-empty": {
            "get": operation(servers=[]),
        },
        "/both": {
            "servers": [{"url": "https://path.example.test"}],
            "get": operation(servers=[{"url": "https://operation.example.test"}]),
        },
    }

    endpoints = {endpoint.path: endpoint for endpoint in normalize_openapi_document(document).api.endpoints}

    assert endpoints["/path-empty"].path_servers == ()
    assert endpoints["/path-empty"].operation_servers is None
    assert endpoints["/operation-empty"].path_servers is None
    assert endpoints["/operation-empty"].operation_servers == ()
    assert endpoints["/both"].path_servers == (Server(url="https://path.example.test"),)
    assert endpoints["/both"].operation_servers == (Server(url="https://operation.example.test"),)


def test_rejects_path_item_references_with_clear_error_code_and_pointer() -> None:
    document = openapi_document()
    document["paths"] = {"/items/{id}": {"$ref": "#/components/pathItems/Item"}}

    with pytest.raises(
        OpenAPINormalizationError,
        match=r"unsupported_path_item_reference at /paths/~1items~1\{id\}/\$ref",
    ):
        normalize_openapi_document(document)


@pytest.mark.parametrize(
    ("path_item", "message"),
    [
        (None, "must be an object"),
        ({"unknown": "field"}, "Malformed Path Item"),
        ({"get": []}, "must be an object"),
        ({"get": {"summary": "missing responses"}}, "missing required field 'responses'"),
        ({"get": operation(responses={})}, "Invalid operation GET /invalid"),
        ({"get": operation(tags="not-an-array")}, "tags must be an array"),
    ],
)
def test_rejects_malformed_path_items_and_operations(
    path_item: object, message: str
) -> None:
    document = openapi_document()
    document["paths"] = {"/invalid": path_item}

    with pytest.raises(OpenAPINormalizationError, match=message):
        normalize_openapi_document(document)


def test_endpoint_extraction_is_deterministic_and_does_not_mutate_input() -> None:
    document = openapi_document()
    document["paths"] = {
        "/z": {"post": operation(), "get": operation()},
        "/a": {"trace": operation(), "delete": operation()},
    }
    original = deepcopy(document)

    first = normalize_openapi_document(document)
    second = normalize_openapi_document(deepcopy(document))

    assert first == second
    assert [(endpoint.path, endpoint.method) for endpoint in first.api.endpoints] == [
        ("/a", "delete"),
        ("/a", "trace"),
        ("/z", "get"),
        ("/z", "post"),
    ]
    assert document == original


@pytest.mark.parametrize(
    "document",
    [
        {},
        {"openapi": "3.1.1"},
        {"openapi": "3.1.1", "info": {"title": "Missing version"}},
        {"openapi": "3.1.1", "info": {"title": "Bad", "version": "1"}, "servers": "not-list"},
        {"openapi": "3.1.1", "info": {"title": "Bad", "version": "1"}, "security": [{"oauth": "read"}]},
        {"openapi": "3.1.1", "info": {"title": "Bad", "version": "1"}, "components": {"unsupported": {}}},
        {
            "openapi": "3.1.1",
            "info": {"title": "Bad", "version": "1"},
            "components": {"requestBodies": {"Bad": {"description": "missing content"}}},
        },
        {
            "openapi": "3.1.1",
            "info": {"title": "Bad", "version": "1"},
            "components": {"responses": {"Bad": {"$ref": "https://example.test/response"}}},
        },
        {
            "openapi": "3.1.1",
            "info": {"title": "Bad", "version": "1"},
            "components": {
                "responses": {
                    "Bad": {
                        "$ref": "#/components/responses/Ok",
                        "unsupported": "field",
                    }
                }
            },
        },
    ],
)
def test_invalid_or_unrepresentable_input_raises_normalization_error(
    document: dict[str, object],
) -> None:
    with pytest.raises(OpenAPINormalizationError):
        normalize_openapi_document(document)


def test_normalization_error_is_exported_and_distinct_from_validation_errors() -> None:
    from app.services.openapi.exceptions import OpenAPIValidationError

    assert OpenAPINormalizationError is not OpenAPIValidationError


# --- Step 8.9: path parameters must be used by the path template ---


def path_parameter(name: str, **extra: object) -> dict[str, object]:
    return {"name": name, "in": "path", "required": True, "schema": {"type": "string"}, **extra}


def path_document(
    path: str,
    *,
    operation_parameters: list[dict[str, object]] | None = None,
    path_parameters: list[dict[str, object]] | None = None,
    components: dict[str, dict[str, object]] | None = None,
) -> dict[str, object]:
    document = openapi_document()
    document["components"]["parameters"] = components or {}  # type: ignore[index]
    item: dict[str, object] = {"get": operation(parameters=operation_parameters or [])}
    if path_parameters is not None:
        item["parameters"] = path_parameters
    document["paths"] = {path: item}
    return document


def test_valid_single_and_multiple_path_parameters_are_accepted() -> None:
    single = path_document("/items/{id}", operation_parameters=[path_parameter("id")])
    multiple = path_document(
        "/orgs/{org}/items/{id}/{id}",
        operation_parameters=[path_parameter("org"), path_parameter("id")],
    )

    assert [p.name for p in normalize_openapi_document(single).api.endpoints[0].parameters] == ["id"]  # type: ignore[union-attr]
    assert [p.name for p in normalize_openapi_document(multiple).api.endpoints[0].parameters] == ["org", "id"]  # type: ignore[union-attr]


def test_declared_path_parameter_absent_from_the_template_is_rejected() -> None:
    document = path_document("/items", operation_parameters=[path_parameter("id")])

    with pytest.raises(OpenAPINormalizationError) as error:
        normalize_openapi_document(document)

    assert str(error.value) == (
        "Path parameters not used by the path template at operation GET /items: 'id'."
    )


def test_every_unused_path_parameter_is_listed_in_declaration_order() -> None:
    document = path_document(
        "/items/{used}",
        operation_parameters=[path_parameter("zeta"), path_parameter("used"), path_parameter("alpha")],
    )

    with pytest.raises(OpenAPINormalizationError) as error:
        normalize_openapi_document(document)

    assert str(error.value).endswith("operation GET /items/{used}: 'zeta', 'alpha'.")


@pytest.mark.parametrize(
    ("path", "name"),
    [("/items/{item_id}", "id"), ("/items/{id}", "item_id"), ("/items/{Id}", "id"), ("/a/{x}/b", "x}")],
)
def test_a_partial_or_different_case_name_does_not_match_a_placeholder(path: str, name: str) -> None:
    document = path_document(path, operation_parameters=[path_parameter(name)])

    with pytest.raises(OpenAPINormalizationError, match="Path parameters not used by the path template"):
        normalize_openapi_document(document)


def test_unused_path_level_parameter_is_rejected_and_an_override_is_checked_as_effective() -> None:
    unused_at_path_level = path_document("/items", path_parameters=[path_parameter("id")])
    # The operation parameter overrides the path-level one, so only the effective list counts.
    overridden = path_document(
        "/items/{id}",
        path_parameters=[path_parameter("id")],
        operation_parameters=[path_parameter("id", description="operation")],
    )

    with pytest.raises(OpenAPINormalizationError, match="operation GET /items: 'id'"):
        normalize_openapi_document(unused_at_path_level)
    assert normalize_openapi_document(overridden).api.endpoints[0].parameters[0].description == "operation"  # type: ignore[union-attr]


def test_path_and_operation_level_parameters_cover_different_expressions() -> None:
    document = path_document(
        "/orgs/{org}/items/{id}",
        path_parameters=[path_parameter("org")],
        operation_parameters=[path_parameter("id")],
    )

    endpoint = normalize_openapi_document(document).api.endpoints[0]

    assert [(p.name, p.source_scope) for p in endpoint.parameters] == [("org", "path"), ("id", "operation")]  # type: ignore[union-attr]


def test_referenced_path_parameters_are_checked_by_their_component_name_and_location() -> None:
    components = {"ItemId": path_parameter("id")}
    valid = path_document(
        "/items/{id}", operation_parameters=[{"$ref": "#/components/parameters/ItemId"}], components=components
    )
    invalid = path_document(
        "/items", operation_parameters=[{"$ref": "#/components/parameters/ItemId"}], components=components
    )
    query_reference = path_document(
        "/items",
        operation_parameters=[{"$ref": "#/components/parameters/Q"}],
        components={"Q": {"name": "id", "in": "query", "schema": {"type": "string"}}},
    )

    assert normalize_openapi_document(valid).api.endpoints[0].parameters
    with pytest.raises(OpenAPINormalizationError, match="operation GET /items: 'id'"):
        normalize_openapi_document(invalid)
    assert normalize_openapi_document(query_reference).api.endpoints[0].parameters


def test_non_path_parameters_are_not_checked_against_the_template() -> None:
    document = path_document(
        "/items",
        operation_parameters=[
            {"name": "id", "in": "query", "schema": {"type": "string"}},
            {"name": "id", "in": "header", "schema": {"type": "string"}},
        ],
    )

    assert len(normalize_openapi_document(document).api.endpoints[0].parameters) == 2


def test_template_expression_without_a_parameter_is_still_left_to_the_generator() -> None:
    from app.services.test_generation.generator import generate_test_suite

    result = normalize_openapi_document(path_document("/items/{id}"))

    suite = generate_test_suite(result)

    assert suite.cases == ()
    assert [item.code for item in suite.diagnostics] == ["missing_path_parameter"]


def test_malformed_templates_are_left_to_the_generator() -> None:
    from app.services.test_generation.generator import generate_test_suite

    result = normalize_openapi_document(
        path_document("/items/{id", operation_parameters=[path_parameter("id")])
    )

    assert [item.code for item in generate_test_suite(result).diagnostics] == ["invalid_path_template"]


def test_path_parameter_error_is_deterministic_and_does_not_mutate_the_input() -> None:
    document = path_document(
        "/items", operation_parameters=[path_parameter("b"), path_parameter("a")]
    )
    before = json.dumps(document, sort_keys=True)
    messages = []

    for _ in range(3):
        with pytest.raises(OpenAPINormalizationError) as error:
            normalize_openapi_document(document)
        messages.append(str(error.value))

    assert len(set(messages)) == 1
    assert messages[0].endswith("operation GET /items: 'b', 'a'.")
    assert json.dumps(document, sort_keys=True) == before


# --- Step 8.11: header parameter names are case-insensitive for identity ---


def header_parameter(name: str, **extra: object) -> dict[str, object]:
    return {"name": name, "in": "header", "required": True, "schema": {"type": "string"}, **extra}


def effective_parameters(document: dict[str, object]) -> list[tuple[str, str, str]]:
    endpoint = normalize_openapi_document(document).api.endpoints[0]
    return [(p.name, p.location, p.source_scope) for p in endpoint.parameters]  # type: ignore[union-attr]


@pytest.mark.parametrize("scope", ["path", "operation"])
@pytest.mark.parametrize(("first", "second"), [("X-Token", "x-token"), ("x-token", "X-TOKEN")])
def test_case_differing_header_duplicates_are_rejected_in_each_scope(
    scope: str, first: str, second: str
) -> None:
    parameters = [header_parameter(first), header_parameter(second)]
    document = path_document(
        "/items",
        path_parameters=parameters if scope == "path" else None,
        operation_parameters=parameters if scope == "operation" else None,
    )

    with pytest.raises(OpenAPINormalizationError) as error:
        normalize_openapi_document(document)

    assert str(error.value) == (
        f"Duplicate header parameters '{first}' and '{second}' at operation GET /items."
    )


def test_case_differing_header_duplicates_through_references_report_the_declared_names() -> None:
    document = path_document(
        "/items",
        operation_parameters=[
            {"$ref": "#/components/parameters/Alias"},
            header_parameter("x-token"),
        ],
        components={
            "Alias": {"$ref": "#/components/parameters/Token"},
            "Token": header_parameter("X-Token"),
        },
    )

    with pytest.raises(OpenAPINormalizationError, match="Duplicate header parameters 'X-Token' and 'x-token' at operation GET /items."):
        normalize_openapi_document(document)


def test_identical_header_duplicates_keep_the_existing_message() -> None:
    document = path_document(
        "/items", operation_parameters=[header_parameter("X-Token"), header_parameter("X-Token")]
    )

    with pytest.raises(OpenAPINormalizationError) as error:
        normalize_openapi_document(document)

    assert str(error.value) == "Duplicate Operation parameter ('X-Token', 'header') at operation GET /items."


@pytest.mark.parametrize(("path_name", "operation_name"), [("X-Token", "x-token"), ("x-token", "X-Token")])
def test_case_differing_operation_header_overrides_the_path_level_one(
    path_name: str, operation_name: str
) -> None:
    document = path_document(
        "/items",
        path_parameters=[header_parameter(path_name, schema={"type": "string"}, example="path")],
        operation_parameters=[
            header_parameter(
                operation_name, required=False, schema={"type": "integer"}, example=7,
                description="operation wins",
            )
        ],
    )

    result = normalize_openapi_document(document)

    [parameter] = result.api.endpoints[0].parameters
    assert isinstance(parameter, Parameter)
    assert (parameter.name, parameter.source_scope) == (operation_name, "operation")
    assert (parameter.required, parameter.schema.raw, parameter.example, parameter.description) == (  # type: ignore[union-attr]
        False, {"type": "integer"}, 7, "operation wins",
    )
    [diagnostic] = result.diagnostics
    assert diagnostic.code == "parameter_overridden"
    assert (diagnostic.path, diagnostic.parameter_name, diagnostic.parameter_location) == ("/items", path_name, "header")
    assert (diagnostic.original_source_scope, diagnostic.overriding_source_scope) == ("path", "operation")


@pytest.mark.parametrize(("path_required", "operation_required"), [(True, False), (False, True)])
def test_header_override_replaces_the_required_flag_in_both_directions(
    path_required: bool, operation_required: bool
) -> None:
    document = path_document(
        "/items",
        path_parameters=[header_parameter("X-Token", required=path_required)],
        operation_parameters=[header_parameter("x-token", required=operation_required)],
    )

    [parameter] = normalize_openapi_document(document).api.endpoints[0].parameters

    assert parameter.required is operation_required  # type: ignore[union-attr]


def test_header_override_keeps_the_path_level_position() -> None:
    document = path_document(
        "/items",
        path_parameters=[
            {"name": "first", "in": "query", "schema": {"type": "string"}},
            header_parameter("X-Token"),
            {"name": "last", "in": "cookie", "schema": {"type": "string"}},
        ],
        operation_parameters=[
            header_parameter("x-token"),
            {"name": "extra", "in": "query", "schema": {"type": "string"}},
        ],
    )

    assert effective_parameters(document) == [
        ("first", "query", "path"), ("x-token", "header", "operation"),
        ("last", "cookie", "path"), ("extra", "query", "operation"),
    ]
    assert len(normalize_openapi_document(document).diagnostics) == 1


def test_header_override_with_references_on_either_side_records_reference_uris() -> None:
    components = {
        "Token": header_parameter("X-Token"),
        "Alias": {"$ref": "#/components/parameters/Token"},
        "Alias2": {"$ref": "#/components/parameters/Alias"},
        "Lower": header_parameter("x-token", required=False),
    }
    cases = {
        "inline path, reference operation": (
            [header_parameter("x-token")], [{"$ref": "#/components/parameters/Token"}], None,
            "#/components/parameters/Token",
        ),
        "reference path, inline operation": (
            [{"$ref": "#/components/parameters/Alias2"}], [header_parameter("x-token")],
            "#/components/parameters/Alias2", None,
        ),
        "reference both": (
            [{"$ref": "#/components/parameters/Token"}], [{"$ref": "#/components/parameters/Lower"}],
            "#/components/parameters/Token", "#/components/parameters/Lower",
        ),
    }

    for label, (path_level, operation_level, original, overriding) in cases.items():
        document = path_document(
            "/items", path_parameters=path_level, operation_parameters=operation_level,
            components=components,
        )
        result = normalize_openapi_document(document)
        assert len(result.api.endpoints[0].parameters) == 1, label
        [diagnostic] = result.diagnostics
        assert (diagnostic.original_reference_uri, diagnostic.overriding_reference_uri) == (original, overriding), label
        assert diagnostic.parameter_name in {"X-Token", "x-token"}, label


def test_reference_override_reports_the_path_level_declared_spelling() -> None:
    document = path_document(
        "/items",
        path_parameters=[{"$ref": "#/components/parameters/Token"}],
        operation_parameters=[header_parameter("x-token")],
        components={"Token": header_parameter("X-Token")},
    )

    [diagnostic] = normalize_openapi_document(document).diagnostics

    assert diagnostic.parameter_name == "X-Token"


@pytest.mark.parametrize("location", ["query", "cookie"])
def test_query_and_cookie_names_stay_case_sensitive(location: str) -> None:
    parameters = [
        {"name": "q", "in": location, "schema": {"type": "string"}},
        {"name": "Q", "in": location, "schema": {"type": "string"}},
    ]
    same_level = path_document("/items", operation_parameters=parameters)
    across_levels = path_document(
        "/items", path_parameters=parameters[:1], operation_parameters=parameters[1:]
    )

    assert [name for name, _, _ in effective_parameters(same_level)] == ["q", "Q"]
    assert [name for name, _, _ in effective_parameters(across_levels)] == ["q", "Q"]
    assert normalize_openapi_document(across_levels).diagnostics == ()


def test_path_parameter_names_stay_case_sensitive() -> None:
    document = path_document(
        "/items/{id}/{ID}",
        path_parameters=[path_parameter("id")],
        operation_parameters=[path_parameter("ID")],
    )

    result = normalize_openapi_document(document)

    assert [(p.name, p.source_scope) for p in result.api.endpoints[0].parameters] == [  # type: ignore[union-attr]
        ("id", "path"), ("ID", "operation")
    ]
    assert result.diagnostics == ()


def test_same_name_in_different_locations_stays_distinct() -> None:
    document = path_document(
        "/items",
        path_parameters=[header_parameter("X-Token")],
        operation_parameters=[
            {"name": "x-token", "in": "query", "schema": {"type": "string"}},
            {"name": "X-Token", "in": "cookie", "schema": {"type": "string"}},
        ],
    )

    assert [(n, l) for n, l, _ in effective_parameters(document)] == [
        ("X-Token", "header"), ("x-token", "query"), ("X-Token", "cookie")
    ]
    assert normalize_openapi_document(document).diagnostics == ()


@pytest.mark.parametrize(
    ("path_name", "operation_name"),
    [("Accept", "accept"), ("authorization", "AUTHORIZATION"), ("Content-Type", "content-TYPE")],
)
def test_reserved_headers_overridden_across_casing_are_still_ignored_by_generation(
    path_name: str, operation_name: str
) -> None:
    from app.services.test_generation.generator import generate_test_suite

    document = path_document(
        "/items",
        path_parameters=[header_parameter(path_name)],
        operation_parameters=[
            header_parameter(operation_name, schema={"type": "array", "items": {}}),
            {"name": "id", "in": "query", "required": True, "schema": {"type": "string"}},
        ],
    )

    result = normalize_openapi_document(document)
    suite = generate_test_suite(result)

    assert len(result.api.endpoints[0].parameters) == 2
    assert [(case.category, [(p.name, p.location) for p in case.parameters]) for case in suite.cases] == [
        ("positive", [("id", "query")]), ("negative", []),
    ]
    assert [item.code for item in suite.diagnostics] == ["reserved_header_parameter_ignored"]


def test_header_identity_results_and_errors_are_deterministic_and_do_not_mutate_the_input() -> None:
    valid = path_document(
        "/items",
        path_parameters=[header_parameter("X-Token")],
        operation_parameters=[header_parameter("x-token", required=False)],
    )
    invalid = path_document(
        "/items", operation_parameters=[header_parameter("a-b"), header_parameter("A-B")]
    )
    snapshots = (json.dumps(valid, sort_keys=True), json.dumps(invalid, sort_keys=True))

    outputs = {normalize_openapi_document(valid).model_dump_json() for _ in range(3)}
    messages = set()
    for _ in range(3):
        with pytest.raises(OpenAPINormalizationError) as error:
            normalize_openapi_document(invalid)
        messages.add(str(error.value))

    assert len(outputs) == 1
    assert messages == {"Duplicate header parameters 'a-b' and 'A-B' at operation GET /items."}
    assert (json.dumps(valid, sort_keys=True), json.dumps(invalid, sort_keys=True)) == snapshots


def document_with_inline_body_schema(depth: int) -> dict[str, object]:
    schema: dict[str, object] = {"type": "string"}
    for _ in range(depth):
        schema = {"type": "object", "properties": {"c": schema}}
    document = openapi_document("3.1.1")
    document["paths"] = {
        "/items": {
            "post": {
                "requestBody": {"content": {"application/json": {"schema": schema}}},
                "responses": {"200": {"description": "OK"}},
            }
        }
    }
    return document


@pytest.mark.parametrize("depth", [300, 2_000])
def test_a_schema_nested_beyond_the_recursion_limit_raises_a_typed_error(depth: int) -> None:
    with pytest.raises(OpenAPINormalizationError, match="nested too deeply") as caught:
        normalize_openapi_document(document_with_inline_body_schema(depth))

    assert isinstance(caught.value.__cause__, RecursionError)


@pytest.mark.parametrize("depth", [127, 128, 200])
def test_nesting_is_not_limited_by_the_recursion_guard_of_model_validation(depth: int) -> None:
    # Pydantic's own guard rejects a recursive JSON value after a fixed number of
    # validation levels (error type `recursion_loop`); how many schema levels that is
    # depends on the Pydantic version. The Schema model must not depend on it.
    result = normalize_openapi_document(document_with_inline_body_schema(depth))

    body = result.api.endpoints[0].request_body
    assert isinstance(body, RequestBody)
    raw = body.content["application/json"].schema.raw
    levels = 0
    while "properties" in raw:
        raw = raw["properties"]["c"]
        levels += 1
    assert levels == depth


def test_a_deeply_nested_schema_with_an_invalid_value_is_still_rejected() -> None:
    document = document_with_inline_body_schema(200)
    schema = document["paths"]["/items"]["post"]["requestBody"]["content"]["application/json"]["schema"]
    while "properties" in schema["properties"]["c"]:
        schema = schema["properties"]["c"]
    schema["properties"]["c"] = {"type": "string", "default": object()}

    with pytest.raises(OpenAPINormalizationError):
        normalize_openapi_document(document)


def test_a_moderately_nested_inline_schema_is_still_normalized() -> None:
    result = normalize_openapi_document(document_with_inline_body_schema(50))

    body = result.api.endpoints[0].request_body
    assert isinstance(body, RequestBody)
    raw = body.content["application/json"].schema.raw
    depth = 0
    while "properties" in raw:
        raw = raw["properties"]["c"]
        depth += 1
    assert depth == 50 and raw == {"type": "string"}
