"""Unit tests for the isolated OpenAPI parser."""

import json

import pytest

from app.services.openapi import validator as validator_module
from app.services.openapi import (
    OpenAPIParseError,
    OpenAPIValidationError,
    UnsupportedOpenAPIVersionError,
    parse_openapi_document,
)


def openapi_document(version: str = "3.0.3") -> dict:
    return {
        "openapi": version,
        "info": {"title": "Example API", "version": "1.0.0"},
        "paths": {"/ping": {"get": {"responses": {"200": {"description": "OK"}}}}},
    }


@pytest.mark.parametrize("version", ["3.0.3", "3.1.1"])
def test_parse_json_openapi(version: str) -> None:
    document = openapi_document(version)

    result = parse_openapi_document(json.dumps(document), "api.json")

    assert result == document
    assert result["openapi"] == version


@pytest.mark.parametrize("version", ["3.0.3", "3.1.1"])
def test_parse_yaml_openapi(version: str) -> None:
    content = f'''openapi: "{version}"
info:
  title: Example API
  version: 1.0.0
paths:
  /ping:
    get:
      responses:
        "200":
          description: OK
'''

    result = parse_openapi_document(content, "api.yaml")

    assert result["openapi"] == version
    assert result["info"]["title"] == "Example API"
    assert result["paths"]["/ping"]["get"]["responses"]["200"]["description"] == "OK"


def test_malformed_json_raises_parse_error() -> None:
    with pytest.raises(OpenAPIParseError, match="Invalid JSON syntax"):
        parse_openapi_document('{"openapi":', "api.json")


def test_malformed_yaml_raises_parse_error() -> None:
    with pytest.raises(OpenAPIParseError, match="Invalid YAML syntax"):
        parse_openapi_document("openapi: [unclosed", "api.yaml")


def test_empty_document_raises_parse_error() -> None:
    with pytest.raises(OpenAPIParseError, match="empty"):
        parse_openapi_document("  \n", "api.yaml")


@pytest.mark.parametrize("document", [{}, {"openapi": "3.0.3"}])
def test_missing_mandatory_fields_raise_validation_error(document: dict) -> None:
    with pytest.raises(OpenAPIValidationError):
        parse_openapi_document(json.dumps(document), "api.json")


def test_unsupported_version_is_distinct() -> None:
    document = openapi_document("2.0")

    with pytest.raises(UnsupportedOpenAPIVersionError):
        parse_openapi_document(json.dumps(document), "api.json")


@pytest.mark.parametrize("version", ["3.0.abc", "3.1.whatever", "3.0.", "v3.0.3"])
def test_malformed_version_is_validation_error(version: str) -> None:
    document = openapi_document(version)

    with pytest.raises(OpenAPIValidationError, match="numeric major.minor.patch"):
        parse_openapi_document(json.dumps(document), "api.json")


@pytest.mark.parametrize("version", ["2.0.0", "3.2.0", "4.0.1"])
def test_well_formed_unsupported_version_is_distinct(version: str) -> None:
    document = openapi_document(version)

    with pytest.raises(UnsupportedOpenAPIVersionError):
        parse_openapi_document(json.dumps(document), "api.json")


def test_invalid_openapi_structure_raises_validation_error() -> None:
    document = openapi_document()
    document["paths"]["/ping"]["get"]["responses"] = {}

    with pytest.raises(OpenAPIValidationError, match="not a valid OpenAPI"):
        parse_openapi_document(json.dumps(document), "api.json")


def test_non_object_root_raises_validation_error() -> None:
    with pytest.raises(OpenAPIValidationError, match="root must be an object"):
        parse_openapi_document("[]", "api.json")


@pytest.mark.parametrize("filename", ["api.txt", "api", "api.json.bak", ""])
def test_invalid_filename_extension_is_rejected(filename: str) -> None:
    with pytest.raises(OpenAPIParseError, match="filename|extension"):
        parse_openapi_document("{}", filename)


def test_unsafe_yaml_tag_is_rejected_without_execution(tmp_path) -> None:
    marker = tmp_path / "executed.txt"
    payload = f'''!!python/object/apply:builtins.open
- {marker.as_posix()}
- w
'''

    with pytest.raises(OpenAPIParseError):
        parse_openapi_document(payload, "api.yaml")
    assert not marker.exists()


def test_yaml_aliases_are_rejected() -> None:
    with pytest.raises(OpenAPIParseError, match="Invalid YAML syntax"):
        parse_openapi_document("node: &node [*node]", "api.yaml")


@pytest.mark.parametrize("reference", [
    "https://example.invalid/response.json",
    "../schemas/response.yaml",
    "file:///tmp/response.json",
])
def test_external_reference_is_rejected_before_validator(monkeypatch, reference: str) -> None:
    import app.services.openapi.validator as validator_module

    def fail_if_called(_document):
        pytest.fail("OpenAPI validation must not resolve external references")

    monkeypatch.setattr(validator_module, "validate", fail_if_called)
    document = openapi_document()
    document["paths"]["/ping"]["get"]["responses"]["200"]["$ref"] = reference

    with pytest.raises(OpenAPIValidationError, match=r"Invalid or external \$ref"):
        parse_openapi_document(json.dumps(document), "api.json")


@pytest.mark.parametrize(
    "reference",
    ["", None, 42, "#bad~2pointer", "#bad%ZZ", "#bad anchor", "#bad[char]", "#café"],
)
def test_malformed_reference_is_rejected(reference) -> None:
    document = openapi_document()
    document["paths"]["/ping"]["get"]["responses"]["200"]["$ref"] = reference

    with pytest.raises(OpenAPIValidationError, match=r"Invalid or external \$ref"):
        parse_openapi_document(json.dumps(document), "api.json")


@pytest.mark.parametrize("reference", [
    "#/components/schemas/Pet",
    "#/components/schemas/A~1B",
    "#PetAnchor",
])
def test_valid_local_references_are_preserved(monkeypatch, reference: str) -> None:
    import app.services.openapi.validator as validator_module

    monkeypatch.setattr(validator_module, "validate", lambda _document: None)
    document = openapi_document("3.1.1")
    target = "Pet"
    schema = {"type": "object"}
    if "A~1B" in reference:
        schema["properties"] = {"A/B": {"type": "string"}}
    if reference == "#PetAnchor":
        schema["$anchor"] = "PetAnchor"
        schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    document["components"] = {"schemas": {target: schema}}
    if "A~1B" in reference:
        reference = "#/components/schemas/Pet/properties/A~1B"
    document["paths"]["/ping"]["get"]["responses"]["200"]["content"] = {
        "application/json": {"schema": {"$ref": reference}}
    }

    result = parse_openapi_document(json.dumps(document), "api.json")

    assert result["paths"]["/ping"]["get"]["responses"]["200"]["content"][
        "application/json"
    ]["schema"]["$ref"] == reference


def test_valid_json_pointer_reference_passes_real_openapi_validation() -> None:
    document = openapi_document("3.1.1")
    document["components"] = {"schemas": {"Pet": {"type": "object"}}}
    reference = "#/components/schemas/Pet"
    document["paths"]["/ping"]["get"]["responses"]["200"]["content"] = {
        "application/json": {"schema": {"$ref": reference}}
    }

    result = parse_openapi_document(json.dumps(document), "api.json")

    assert result["paths"]["/ping"]["get"]["responses"]["200"]["content"][
        "application/json"
    ]["schema"]["$ref"] == reference


def test_real_validator_does_not_support_openapi_31_local_anchor() -> None:
    from openapi_spec_validator import validate
    from referencing.exceptions import Unresolvable

    document = openapi_document("3.1.1")
    document["components"] = {
        "schemas": {"Pet": {"type": "object", "$anchor": "PetAnchor"}}
    }
    document["paths"]["/ping"]["get"]["responses"]["200"]["content"] = {
        "application/json": {"schema": {"$ref": "#PetAnchor"}}
    }

    # The anchor is valid under JSON Schema 2020-12, but this installed validator
    # fails to index component schema anchors while validating an OpenAPI document.
    with pytest.raises(Unresolvable):
        validate(document)
    with pytest.raises(OpenAPIValidationError):
        parse_openapi_document(json.dumps(document), "api.json")


def test_deep_reference_traversal_is_iterative() -> None:
    from app.services.openapi.validator import _reject_external_refs

    nested: dict = {"$ref": "#/components/schemas/Pet"}
    for _ in range(2000):
        nested = {"nested": nested}

    _reject_external_refs(nested)


def test_invalid_unicode_surrogate_raises_parse_error() -> None:
    with pytest.raises(OpenAPIParseError, match="valid UTF-8"):
        parse_openapi_document('{"name":"\ud800"}', "api.json")


def test_oversized_document_is_rejected() -> None:
    content = " " * (5 * 1024 * 1024 + 1)

    with pytest.raises(OpenAPIParseError, match="5 MiB"):
        parse_openapi_document(content, "api.json")


SECURITY_SCHEME_DEFINITIONS = {
    "apiKey": {"type": "apiKey", "name": "X-Key", "in": "header"},
    "http": {"type": "http", "scheme": "bearer"},
    "oauth2": {
        "type": "oauth2",
        "flows": {
            "clientCredentials": {"tokenUrl": "https://auth.example.test/token", "scopes": {}}
        },
    },
    "openIdConnect": {
        "type": "openIdConnect",
        "openIdConnectUrl": "https://auth.example.test/.well-known/openid-configuration",
    },
}


def security_scheme_document(version: str, scheme: dict) -> str:
    document = openapi_document(version)
    document["components"] = {"securitySchemes": {"scheme": scheme}}
    return json.dumps(document)


@pytest.mark.parametrize("version", ["3.0.3", "3.1.1"])
@pytest.mark.parametrize("scheme_type", sorted(SECURITY_SCHEME_DEFINITIONS))
def test_complete_security_schemes_pass_real_openapi_validation(
    version: str, scheme_type: str
) -> None:
    scheme = SECURITY_SCHEME_DEFINITIONS[scheme_type]

    result = parse_openapi_document(security_scheme_document(version, scheme), "api.json")

    assert result["components"]["securitySchemes"]["scheme"] == scheme


@pytest.mark.parametrize(
    ("scheme_type", "missing_field"),
    [
        ("apiKey", "name"),
        ("apiKey", "in"),
        ("http", "scheme"),
        ("oauth2", "flows"),
        ("openIdConnect", "openIdConnectUrl"),
    ],
)
def test_openapi_30_rejects_security_scheme_missing_required_field(
    scheme_type: str, missing_field: str
) -> None:
    scheme = {
        key: value
        for key, value in SECURITY_SCHEME_DEFINITIONS[scheme_type].items()
        if key != missing_field
    }

    with pytest.raises(OpenAPIValidationError):
        parse_openapi_document(security_scheme_document("3.0.3", scheme), "api.json")


@pytest.mark.parametrize("version", ["3.0.3", "3.1.1"])
def test_parser_accepts_an_undeclared_oauth2_scope_in_a_security_requirement(version: str) -> None:
    # Records what the real openapi-spec-validator does with an undeclared scope, which is
    # why the Generator (not the Parser) reports `unsupported_security_scope`.
    document = openapi_document(version)
    document["components"] = {
        "securitySchemes": {"oauth": SECURITY_SCHEME_DEFINITIONS["oauth2"]}
    }
    document["security"] = [{"oauth": ["not-declared-by-any-flow"]}]

    result = parse_openapi_document(json.dumps(document), "api.json")

    assert result["security"] == [{"oauth": ["not-declared-by-any-flow"]}]


def test_openapi_30_rejects_mutual_tls_security_scheme() -> None:
    with pytest.raises(OpenAPIValidationError):
        parse_openapi_document(
            security_scheme_document("3.0.3", {"type": "mutualTLS"}), "api.json"
        )


def test_openapi_31_accepts_mutual_tls_security_scheme() -> None:
    scheme = {"type": "mutualTLS"}

    result = parse_openapi_document(security_scheme_document("3.1.1", scheme), "api.json")

    assert result["components"]["securitySchemes"]["scheme"] == scheme


# --- Annotation metadata boundary: what the real validator checks (Step 8.43.2) ---------
# These tests use the real openapi-spec-validator. They record which constraints the
# Parser enforces; the Generator checks the rest (see tests/test_test_generation.py).

import importlib.util  # noqa: E402


def require_real_validator() -> None:
    """Fail when openapi-spec-validator is missing or a stub that accepts anything."""
    try:
        parse_openapi_document(
            json.dumps({"openapi": "3.0.3", "info": {"title": "x"}, "paths": {}}), "api.json"
        )
    except OpenAPIValidationError:
        return
    pytest.fail("openapi-spec-validator accepted an invalid document: it is a stub, not the real one")


URI_FORMAT_CHECKERS_INSTALLED = any(
    importlib.util.find_spec(name) for name in ("rfc3987", "rfc3986_validator")
)


def annotated_schema_document(version: str, schema: dict) -> dict:
    document = openapi_document(version)
    document["paths"]["/ping"]["post"] = {
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {
                    "schema": {"type": "object", "properties": {"v": schema}}
                }
            },
        },
        "responses": {"200": {"description": "OK"}},
    }
    return document


def parse_annotated(version: str, schema: dict) -> dict:
    return parse_openapi_document(
        json.dumps(annotated_schema_document(version, schema)), "api.json"
    )


@pytest.mark.parametrize("version", ["3.0.3", "3.1.1"])
def test_real_validator_accepts_valid_xml_and_external_docs_objects(version: str) -> None:
    require_real_validator()
    schemas = [
        {"type": "string", "xml": {"name": "v", "namespace": "https://example.com/ns", "prefix": "ex", "attribute": False}},
        {"type": "array", "items": {"type": "string", "xml": {"name": "tag"}}, "xml": {"wrapped": True}},
        {"type": "string", "externalDocs": {"url": "https://example.com/docs", "description": "Docs"}},
        {"type": "string", "externalDocs": {"url": "docs/page.html"}},
    ]

    for schema in schemas:
        document = annotated_schema_document(version, schema)
        assert parse_annotated(version, schema) == document


@pytest.mark.skipif(
    URI_FORMAT_CHECKERS_INSTALLED,
    reason="rfc3987 or rfc3986_validator is installed, so the validator may check URI formats",
)
@pytest.mark.parametrize("version", ["3.0.3", "3.1.1"])
@pytest.mark.parametrize(
    "schema",
    [
        {"type": "string", "xml": {"namespace": "ns/relative"}},
        {"type": "string", "xml": {"namespace": "not a uri"}},
        {"type": "string", "xml": {"namespace": ""}},
        {"type": "string", "externalDocs": {"url": "not a url"}},
        {"type": "string", "externalDocs": {"url": "http://[bad"}},
        {"type": "string", "externalDocs": {"url": ""}},
        {"type": "string", "externalDocs": {"url": "https://example.com/[bad]"}},
        {"type": "string", "externalDocs": {"url": "http://host:99999/"}},
    ],
)
def test_real_validator_does_not_enforce_the_uri_formats_of_xml_and_external_docs(
    version: str, schema: dict
) -> None:
    require_real_validator()

    # The meta-schemas declare format uri and uri-reference, but without an optional
    # URI format checker package the validator does not assert them. The Generator does.
    assert parse_annotated(version, schema)["paths"]["/ping"]["post"]


@pytest.mark.parametrize("version", ["3.0.3", "3.1.1"])
@pytest.mark.parametrize(
    "schema",
    [
        {"type": "string", "xml": {"wrapped": True}},
        {"type": "integer", "xml": {"wrapped": False}},
        {"type": "array", "items": {"type": "string", "xml": {"wrapped": True}}},
    ],
)
def test_real_validator_does_not_check_where_xml_wrapped_is_used(
    version: str, schema: dict
) -> None:
    require_real_validator()

    assert parse_annotated(version, schema)["paths"]["/ping"]["post"]


MALFORMED_ANNOTATION_OBJECTS = [
    {"type": "string", "xml": {"foo": 1}},
    {"type": "string", "xml": {"attribute": "true"}},
    {"type": "string", "xml": {"namespace": 5}},
    {"type": "string", "externalDocs": {"description": "d"}},
    {"type": "string", "externalDocs": {"url": 5}},
    {"type": "string", "externalDocs": {"url": "https://e.test", "foo": 1}},
]


@pytest.mark.parametrize("schema", MALFORMED_ANNOTATION_OBJECTS)
def test_openapi_30_validator_rejects_malformed_xml_and_external_docs_objects(
    schema: dict,
) -> None:
    require_real_validator()

    with pytest.raises(OpenAPIValidationError):
        parse_annotated("3.0.3", schema)


@pytest.mark.parametrize("schema", MALFORMED_ANNOTATION_OBJECTS)
def test_openapi_31_validator_accepts_malformed_xml_and_external_docs_objects(
    schema: dict,
) -> None:
    require_real_validator()

    # Recorded behavior: for OpenAPI 3.1 these Schema Object fields are not checked,
    # so the Generator checks their form itself.
    assert parse_annotated("3.1.1", schema)["paths"]["/ping"]["post"]


NESTING_DEPTH = 20_000
OVERSIZED_DIGITS = 5_000  # above CPython's default limit of 4,300 digits for int/str conversion


def nested_json_document() -> str:
    return (
        '{"openapi": "3.1.1", "info": {"title": "t", "version": "1"}, "paths": {}, "x-deep": '
        + "[" * NESTING_DEPTH
        + "]" * NESTING_DEPTH
        + "}"
    )


def nested_yaml_document() -> str:
    return (
        "openapi: 3.1.1\ninfo: {title: t, version: '1'}\npaths: {}\nx-deep: "
        + "[" * NESTING_DEPTH
        + "]" * NESTING_DEPTH
        + "\n"
    )


@pytest.mark.parametrize(
    ("content", "filename"),
    [
        pytest.param(nested_json_document(), "deep.json", id="json"),
        pytest.param(nested_yaml_document(), "deep.yaml", id="yaml"),
    ],
)
def test_excessive_nesting_raises_a_typed_parse_error(content: str, filename: str) -> None:
    with pytest.raises(OpenAPIParseError, match="nested too deeply") as caught:
        parse_openapi_document(content, filename)

    assert isinstance(caught.value.__cause__, RecursionError)


def deeply_nested_schema_document(depth: int, version: str = "3.0.3") -> dict:
    schema: dict = {"type": "string"}
    for _ in range(depth):
        schema = {"type": "object", "properties": {"c": schema}}
    document = openapi_document(version)
    document["paths"] = {
        "/ping": {
            "post": {
                "requestBody": {"content": {"application/json": {"schema": schema}}},
                "responses": {"200": {"description": "OK"}},
            }
        }
    }
    return document


def test_real_validator_recursion_failure_is_a_typed_parse_error_for_json() -> None:
    # No monkeypatching. The JSON decoder loads this document; the jsonschema walk
    # inside openapi_spec_validator (OpenAPI 3.0 schema meta-validation, which
    # recurses through $ref, oneOf and properties) then exceeds the recursion limit.
    content = json.dumps(deeply_nested_schema_document(400))
    assert json.loads(content)  # the decoder accepts it

    with pytest.raises(OpenAPIValidationError) as direct:
        validator_module.validate_openapi_document(json.loads(content))
    assert isinstance(direct.value.__cause__, RecursionError)  # the real chain

    with pytest.raises(OpenAPIParseError, match="nested too deeply to be validated") as caught:
        parse_openapi_document(content, "deep.json")

    assert isinstance(caught.value.__cause__, RecursionError)


def test_real_validator_recursion_failure_is_a_typed_parse_error_for_yaml() -> None:
    # JSON text is valid YAML; this depth is low enough for the YAML loader.
    content = json.dumps(deeply_nested_schema_document(150))

    with pytest.raises(OpenAPIParseError, match="nested too deeply") as caught:
        parse_openapi_document(content, "deep.yaml")

    assert isinstance(caught.value.__cause__, RecursionError)


def test_an_ordinary_validator_error_is_not_converted_by_the_recursion_handling() -> None:
    document = openapi_document("3.0.3")
    del document["info"]["version"]

    with pytest.raises(OpenAPIValidationError) as caught:
        parse_openapi_document(json.dumps(document), "invalid.json")

    assert not isinstance(caught.value, OpenAPIParseError)
    assert not isinstance(caught.value.__cause__, RecursionError)


def test_a_deep_document_that_the_validator_accepts_is_not_rejected() -> None:
    # OpenAPI 3.1 documents of this depth validate; nesting alone is not an error.
    document = deeply_nested_schema_document(400, "3.1.1")

    assert parse_openapi_document(json.dumps(document), "deep.json") == document


def test_nesting_that_only_the_validator_cannot_traverse_is_also_a_typed_parse_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Whether a very deep document fails in the decoder or later in the specification
    # validator depends on the interpreter; both must give the same typed error. The
    # decoder accepts this document, and the validator is made to run out of recursion.
    def exhausted(document: object) -> None:
        raise RecursionError("maximum recursion depth exceeded")

    monkeypatch.setattr(validator_module, "validate", exhausted)

    with pytest.raises(OpenAPIParseError, match="nested too deeply") as caught:
        parse_openapi_document(json.dumps(openapi_document("3.1.1")), "doc.json")

    assert isinstance(caught.value.__cause__, RecursionError)


def test_a_validator_failure_that_is_not_recursion_stays_a_validation_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def failing(document: object) -> None:
        raise ValueError("bad")

    monkeypatch.setattr(validator_module, "validate", failing)

    with pytest.raises(OpenAPIValidationError):
        parse_openapi_document(json.dumps(openapi_document("3.1.1")), "doc.json")


def test_the_validator_itself_still_reports_recursion_as_a_validation_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def exhausted(document: object) -> None:
        raise RecursionError

    monkeypatch.setattr(validator_module, "validate", exhausted)

    with pytest.raises(OpenAPIValidationError):
        validator_module.validate_openapi_document(openapi_document("3.1.1"))


def test_a_moderately_nested_document_is_still_accepted() -> None:
    document = openapi_document("3.1.1")
    nested: object = 1
    for _ in range(50):
        nested = [nested]
    document["x-nested"] = nested

    assert parse_openapi_document(json.dumps(document), "nested.json") == document


@pytest.mark.parametrize(
    ("template", "filename"),
    [
        pytest.param(
            '{"openapi": "3.1.1", "info": {"title": "t", "version": "1"}, "paths": {}, '
            '"x-number": %s}',
            "big.json",
            id="json",
        ),
        pytest.param(
            "openapi: 3.1.1\ninfo: {title: t, version: '1'}\npaths: {}\nx-number: %s\n",
            "big.yaml",
            id="yaml",
        ),
    ],
)
def test_an_oversized_integer_literal_raises_a_typed_parse_error(
    template: str, filename: str
) -> None:
    content = template % ("1" + "0" * OVERSIZED_DIGITS)

    with pytest.raises(OpenAPIParseError, match="cannot be loaded") as caught:
        parse_openapi_document(content, filename)

    assert isinstance(caught.value.__cause__, ValueError)
    assert not isinstance(caught.value.__cause__, json.JSONDecodeError)


def test_an_integer_literal_below_the_digit_limit_is_still_accepted() -> None:
    document = openapi_document("3.1.1")
    document["x-number"] = 10**4000

    assert parse_openapi_document(json.dumps(document), "big.json")["x-number"] == 10**4000


def test_a_yaml_value_that_cannot_be_built_raises_a_typed_parse_error() -> None:
    content = "openapi: 3.1.1\ninfo: {title: t, version: '1'}\npaths: {}\nx-date: 2001-13-45\n"

    with pytest.raises(OpenAPIParseError, match="cannot be loaded"):
        parse_openapi_document(content, "date.yaml")


def test_syntax_errors_keep_their_own_message_after_the_new_handlers() -> None:
    with pytest.raises(OpenAPIParseError, match="Invalid JSON syntax"):
        parse_openapi_document('{"openapi": ', "broken.json")
    with pytest.raises(OpenAPIParseError, match="Invalid YAML syntax"):
        parse_openapi_document("openapi: [unclosed", "broken.yaml")
