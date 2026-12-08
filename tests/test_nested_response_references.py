"""Tests for the nested references of resolved response schemas (Step 8.42).

The traversal only indexes nested `$ref` values; it never copies a target and never
validates a response. These tests cover the deterministic traversal, the work, size,
cache and ledger limits, the four output states and the JSON cost estimator.
"""

from __future__ import annotations

import ast
import json
import pathlib
import random
from copy import deepcopy
from typing import Any, get_args

import pytest
from pydantic import ValidationError
from pydantic_core import PydanticSerializationError

import app.services.test_generation.generator as g
from app.services.openapi import normalize_openapi_document
from app.services.test_generation import (
    GeneratedTestSuite,
    NestedResponseReference,
    NestedResponseReferences,
    NestedResponseStop,
    ResolvedResponseSchema,
    generate_test_suite,
)
from app.services.openapi.models import Schema

JSON = "application/json"
ROOT_URI = "#/components/schemas/Root"
TAG_URI = "#/components/schemas/Tag"
ROOT_POINTER = "/components/schemas/Root"
TAG_POINTER = "/components/schemas/Tag"
CODE_UNRESOLVED = "unsupported_response_schema_reference"
CODE_INCOMPLETE = "nested_response_schema_resolution_incomplete"
STRING = {"type": "string"}


def ref(name: str) -> dict[str, str]:
    return {"$ref": f"#/components/schemas/{name}"}


def response_for(root: str) -> dict[str, Any]:
    return {
        "description": "OK",
        "content": {JSON: {"schema": {"$ref": f"#/components/schemas/{root}"}}},
    }


def document(
    schemas: dict[str, Any],
    *,
    paths: dict[str, Any] | None = None,
    version: str = "3.0.3",
    root: str = "Root",
) -> dict[str, Any]:
    return {
        "openapi": version,
        "info": {"title": "T", "version": "1"},
        "paths": paths
        or {"/items": {"get": {"responses": {"200": response_for(root)}}}},
        "components": {"schemas": schemas},
    }


def run(schemas: dict[str, Any], **kwargs: Any) -> GeneratedTestSuite:
    return generate_test_suite(normalize_openapi_document(document(schemas, **kwargs)))


def snapshots_of(suite: GeneratedTestSuite, case: int = 0) -> list[ResolvedResponseSchema]:
    return [
        snapshot
        for expectation in suite.cases[case].response_expectations
        for snapshot in expectation.resolved_schemas_by_media_type.values()
    ]


def nested_of(suite: GeneratedTestSuite) -> NestedResponseReferences | None:
    return snapshots_of(suite)[0].nested_references


def entries_of(suite: GeneratedTestSuite) -> list[tuple[str, str, bool]]:
    nested = nested_of(suite)
    assert nested is not None
    return [(e.source_pointer, e.target_pointer, e.recursive) for e in nested.references]


def codes(suite: GeneratedTestSuite) -> list[str]:
    return [item.code for item in suite.diagnostics]


def root_with_tag(**extra: Any) -> dict[str, Any]:
    return {
        "Root": {"type": "object", "properties": {"a": ref("Tag")}},
        "Tag": STRING,
        **extra,
    }


def tag_entry_cost() -> int:
    return g._nested_entry_cost(
        f"{ROOT_POINTER}/properties/a", TAG_URI, (TAG_URI,), TAG_POINTER
    )


# ---------------------------------------------------------------------------
# Traversal


def test_every_structural_keyword_is_traversed_in_the_fixed_order() -> None:
    schemas = {
        "Root": {
            "not": ref("N"),
            "oneOf": [ref("O0"), {"type": "string"}, ref("O1")],
            "anyOf": [ref("A0")],
            "allOf": [ref("L0"), ref("L1")],
            "additionalProperties": ref("AP"),
            "items": ref("I"),
            "properties": {"b": ref("PB"), "a": ref("PA")},
        },
        **{
            name: STRING
            for name in ("N", "O0", "O1", "A0", "L0", "L1", "AP", "I", "PA", "PB")
        },
    }

    suite = run(schemas)

    assert entries_of(suite) == [
        (f"{ROOT_POINTER}/properties/a", "/components/schemas/PA", False),
        (f"{ROOT_POINTER}/properties/b", "/components/schemas/PB", False),
        (f"{ROOT_POINTER}/items", "/components/schemas/I", False),
        (f"{ROOT_POINTER}/additionalProperties", "/components/schemas/AP", False),
        (f"{ROOT_POINTER}/allOf/0", "/components/schemas/L0", False),
        (f"{ROOT_POINTER}/allOf/1", "/components/schemas/L1", False),
        (f"{ROOT_POINTER}/anyOf/0", "/components/schemas/A0", False),
        (f"{ROOT_POINTER}/oneOf/0", "/components/schemas/O0", False),
        (f"{ROOT_POINTER}/oneOf/2", "/components/schemas/O1", False),
        (f"{ROOT_POINTER}/not", "/components/schemas/N", False),
    ]
    assert nested_of(suite).complete is True  # type: ignore[union-attr]
    assert suite.diagnostics == ()


def test_traversal_goes_into_a_target_before_the_next_sibling() -> None:
    schemas = {
        "Root": {"properties": {"a": ref("A"), "b": ref("B")}},
        "A": {"properties": {"x": ref("Leaf")}},
        "B": STRING,
        "Leaf": STRING,
    }

    assert entries_of(run(schemas)) == [
        (f"{ROOT_POINTER}/properties/a", "/components/schemas/A", False),
        ("/components/schemas/A/properties/x", "/components/schemas/Leaf", False),
        (f"{ROOT_POINTER}/properties/b", "/components/schemas/B", False),
    ]


def test_traversal_order_does_not_depend_on_property_insertion_order() -> None:
    names = ["zeta", "alpha", "mid", "Beta", "_x"]
    forward = {"Root": {"properties": {n: ref("Tag") for n in names}}, "Tag": STRING}
    backward = {
        "Root": {"properties": {n: ref("Tag") for n in reversed(names)}},
        "Tag": STRING,
    }

    one, two = run(forward), run(backward)

    assert entries_of(one) == entries_of(two)
    assert [e[0].rsplit("/", 1)[1] for e in entries_of(one)] == sorted(names)
    assert nested_of(one) == nested_of(two)


def test_pointers_are_rfc_6901_escaped_including_empty_property_names() -> None:
    schemas = {
        "Root": {
            "properties": {
                "": ref("Tag"),
                "a/b": ref("Tag"),
                "a~b": ref("Tag"),
                "~1": ref("Tag"),
            }
        },
        "Tag": STRING,
    }

    sources = [e[0] for e in entries_of(run(schemas))]

    # Names are sorted before they are escaped: "" < "a/b" < "a~b" < "~1".
    assert sources == [
        f"{ROOT_POINTER}/properties/",
        f"{ROOT_POINTER}/properties/a~1b",
        f"{ROOT_POINTER}/properties/a~0b",
        f"{ROOT_POINTER}/properties/~01",
    ]


def test_target_pointers_escape_component_names_and_keep_the_uri_as_written() -> None:
    schemas = {
        "Root": {"properties": {"x": {"$ref": "#/components/schemas/a~1b~0c"}}},
        "a/b~c": STRING,
    }

    nested = nested_of(run(schemas))

    assert nested is not None
    entry = nested.references[0]
    assert entry.reference_uri == "#/components/schemas/a~1b~0c"
    assert entry.reference_chain == ("#/components/schemas/a~1b~0c",)
    assert entry.target_pointer == "/components/schemas/a~1b~0c"


def test_a_nested_reference_inside_a_target_with_an_escaped_name_keeps_valid_pointers() -> None:
    schemas = {
        "Root": {"properties": {"x": {"$ref": "#/components/schemas/a~1b"}}},
        "a/b": {"properties": {"": ref("Tag")}},
        "Tag": STRING,
    }

    assert [e[0] for e in entries_of(run(schemas))] == [
        f"{ROOT_POINTER}/properties/x",
        "/components/schemas/a~1b/properties/",
    ]


def test_alias_chains_record_every_hop() -> None:
    schemas = {
        "Root": {"properties": {"x": ref("A")}},
        "A": ref("B"),
        "B": ref("Tag"),
        "Tag": STRING,
    }

    nested = nested_of(run(schemas))

    assert nested is not None
    assert nested.references[0].reference_chain == (
        "#/components/schemas/A",
        "#/components/schemas/B",
        TAG_URI,
    )
    assert nested.references[0].reference_uri == "#/components/schemas/A"
    assert nested.references[0].target_pointer == TAG_POINTER


def test_self_reference_is_structural_recursion_not_an_error() -> None:
    suite = run({"Root": {"properties": {"next": ref("Root")}}})

    assert entries_of(suite) == [(f"{ROOT_POINTER}/properties/next", ROOT_POINTER, True)]
    nested = nested_of(suite)
    assert nested is not None and nested.unresolved == 0 and nested.complete
    assert suite.diagnostics == ()


def test_mutual_recursion_is_traversed_once_per_target() -> None:
    schemas = {
        "Root": {"properties": {"b": ref("B")}},
        "B": {"properties": {"back": ref("Root"), "self": ref("B")}},
    }

    assert entries_of(run(schemas)) == [
        (f"{ROOT_POINTER}/properties/b", "/components/schemas/B", False),
        ("/components/schemas/B/properties/back", ROOT_POINTER, True),
        ("/components/schemas/B/properties/self", "/components/schemas/B", True),
    ]


def test_recursion_through_an_alias_targets_the_final_schema() -> None:
    schemas = {
        "Root": {"properties": {"again": ref("Alias")}},
        "Alias": ref("Root"),
    }

    nested = nested_of(run(schemas))

    assert nested is not None
    assert nested.references[0].recursive is True
    assert nested.references[0].target_pointer == ROOT_POINTER
    assert nested.references[0].reference_chain == (
        "#/components/schemas/Alias",
        ROOT_URI,
    )


def test_a_pure_alias_cycle_is_an_unresolved_reference_not_recursion() -> None:
    schemas = {
        "Root": {"properties": {"x": ref("A")}},
        "A": ref("B"),
        "B": ref("A"),
    }

    suite = run(schemas)

    nested = nested_of(suite)
    assert nested is not None
    assert nested.references == () and nested.unresolved == 1 and nested.complete
    [diagnostic] = suite.diagnostics
    assert diagnostic.code == CODE_UNRESOLVED
    # The existing resolver reports the node that repeats the reference (B -> A).
    assert diagnostic.source_pointer == "/components/schemas/B"
    assert diagnostic.reference_uri == "#/components/schemas/A"
    assert diagnostic.message == (
        "Response schema reference was not resolved (unsupported_schema_reference): "
        "Schema reference cycle."
    )
    assert diagnostic.endpoint_path == "/items" and diagnostic.endpoint_method == "get"


@pytest.mark.parametrize(
    ("nested_raw", "pointer_suffix", "uri", "reason"),
    [
        (ref("Nope"), "", "#/components/schemas/Nope", "Schema reference target was not found."),
        (
            {"$ref": "https://example.com/schema.json"},
            "",
            "https://example.com/schema.json",
            "Only #/components/schemas/<name> references are supported.",
        ),
        (
            {"$ref": "#/components/parameters/P"},
            "",
            "#/components/parameters/P",
            "Only #/components/schemas/<name> references are supported.",
        ),
        (
            {"$ref": "#/components/schemas/Tag/properties/x"},
            "",
            "#/components/schemas/Tag/properties/x",
            "Only #/components/schemas/<name> references are supported.",
        ),
        (
            {"$ref": TAG_URI, "type": "string"},
            "/type",
            TAG_URI,
            "Only description, title, summary and x- keywords are supported next to $ref.",
        ),
    ],
)
@pytest.mark.parametrize("version", ["3.0.3", "3.1.1"])
def test_unresolvable_nested_references_are_counted_and_reported(
    nested_raw: dict[str, Any], pointer_suffix: str, uri: str, reason: str, version: str
) -> None:
    schemas = {"Root": {"properties": {"x": nested_raw}}, "Tag": STRING}

    suite = run(schemas, version=version)

    nested = nested_of(suite)
    assert nested is not None
    assert nested.references == () and nested.unresolved == 1 and nested.complete
    [diagnostic] = suite.diagnostics
    assert diagnostic.code == CODE_UNRESOLVED
    assert diagnostic.source_pointer == f"{ROOT_POINTER}/properties/x{pointer_suffix}"
    assert diagnostic.reference_uri == uri
    assert diagnostic.message.endswith(reason)


@pytest.mark.parametrize("version", ["3.0.3", "3.1.1"])
@pytest.mark.parametrize(
    ("property_name", "sibling_key", "expected_suffix"),
    [
        ("", "type", "/properties//type"),  # the empty segment must survive
        ("x", "type", "/properties/x/type"),  # an ordinary name is unchanged
        ("a/b", "type", "/properties/a~1b/type"),
        ("a~b", "type", "/properties/a~0b/type"),
        ("", "a/b", "/properties//a~1b"),  # the sibling key is escaped too
        ("", "a~b", "/properties//a~0b"),
    ],
)
def test_sibling_diagnostic_pointer_is_rfc_6901_for_every_property_name(
    version: str, property_name: str, sibling_key: str, expected_suffix: str
) -> None:
    schemas = {
        "Root": {"properties": {property_name: {"$ref": TAG_URI, sibling_key: "string"}}},
        "Tag": STRING,
    }

    suite = run(schemas, version=version)

    [diagnostic] = suite.diagnostics
    assert diagnostic.code == CODE_UNRESOLVED
    assert diagnostic.source_pointer == f"{ROOT_POINTER}{expected_suffix}"
    assert diagnostic.reference_uri == TAG_URI
    assert diagnostic.message.endswith(
        "Only description, title, summary and x- keywords are supported next to $ref."
    )
    nested = nested_of(suite)
    assert nested is not None and nested.unresolved == 1 and nested.references == ()


@pytest.mark.parametrize("version", ["3.0.3", "3.1.1"])
def test_sibling_inside_an_alias_target_of_an_empty_named_property_keeps_the_pointer(
    version: str,
) -> None:
    schemas = {
        "Root": {"properties": {"": ref("Alias")}},
        "Alias": {"$ref": TAG_URI, "type": "string"},
        "Tag": STRING,
    }

    suite = run(schemas, version=version)

    [diagnostic] = suite.diagnostics
    assert diagnostic.source_pointer == "/components/schemas/Alias/type"
    assert diagnostic.reference_uri == TAG_URI


def test_the_pointer_callback_only_changes_nested_resolution() -> None:
    holder = {"$ref": TAG_URI, "type": "string"}
    token = g._SCHEMA_COMPONENTS.set({})
    try:
        with pytest.raises(g._UnsupportedOperation) as default:
            g._follow_schema_reference(holder, "/p/properties/")
        with pytest.raises(g._UnsupportedOperation) as nested:
            g._follow_schema_reference(
                holder, "/p/properties/", child_pointer=g._nested_child_pointer
            )
    finally:
        g._SCHEMA_COMPONENTS.reset(token)

    # Without the callback the helper behaves exactly as before (`_child` strips the
    # trailing slash); request-side and top-level resolution never pass the callback.
    assert default.value.pointer == "/p/properties/type"
    assert nested.value.pointer == "/p/properties//type"
    assert g._child("/p/properties/", "type") == "/p/properties/type"
    assert g._child("/p/properties", "type") == "/p/properties/type"
    assert g._nested_child_pointer("/p/properties/", "type") == "/p/properties//type"
    assert g._nested_child_pointer("/p", "a/b") == "/p/a~1b"


@pytest.mark.parametrize("version", ["3.0.3", "3.1.1"])
def test_request_side_sibling_diagnostic_pointers_are_unchanged(version: str) -> None:
    # These are the pointers 551f4ea produced for this document. The request side
    # still builds them with `_child`, which strips the trailing slash of the
    # empty-named property; this step deliberately leaves that behavior alone.
    schema_pointer = "/paths/~1items/post/requestBody/content/application~1json/schema"
    paths = {
        "/items": {
            "post": {
                "requestBody": {
                    "required": True,
                    "content": {
                        JSON: {
                            "schema": {
                                "type": "object",
                                "properties": {
                                    "x": {"$ref": TAG_URI, "maxLength": 2},
                                    "": {"$ref": TAG_URI, "maxLength": 2},
                                },
                            }
                        }
                    },
                },
                "responses": {"200": response_for("Tag")},
            }
        }
    }

    suite = run({"Tag": STRING}, paths=paths, version=version)

    assert len(suite.cases) == 2
    assert [(d.code, d.source_pointer, d.reference_uri) for d in suite.diagnostics] == [
        (
            "unsupported_schema_reference_siblings",
            f"{schema_pointer}/properties/maxLength",
            TAG_URI,
        ),
        (
            "unsupported_schema_reference_siblings",
            f"{schema_pointer}/properties/x/maxLength",
            TAG_URI,
        ),
    ]


def test_top_level_response_sibling_diagnostic_is_unchanged() -> None:
    paths = {
        "/items": {
            "get": {
                "responses": {
                    "200": {
                        "description": "OK",
                        "content": {JSON: {"schema": {"$ref": TAG_URI, "type": "string"}}},
                    }
                }
            }
        }
    }

    suite = run({"Tag": STRING}, paths=paths)

    [diagnostic] = suite.diagnostics
    assert diagnostic.code == CODE_UNRESOLVED
    assert diagnostic.source_pointer == (
        "/paths/~1items/get/responses/200/content/application~1json/schema/type"
    )
    assert snapshots_of(suite) == []


def test_annotation_siblings_next_to_a_nested_reference_are_allowed() -> None:
    schemas = {
        "Root": {
            "properties": {
                "x": {"$ref": TAG_URI, "description": "d", "title": "t", "summary": "s", "x-a": 1}
            }
        },
        "Tag": STRING,
    }

    suite = run(schemas)

    assert entries_of(suite) == [(f"{ROOT_POINTER}/properties/x", TAG_POINTER, False)]
    assert suite.diagnostics == ()


def test_a_non_string_ref_is_not_a_reference() -> None:
    schemas = {
        "Root": {
            "$ref": 5,
            "properties": {
                "$ref": ref("Tag"),
                "bad": {"$ref": ["x"]},
                "ok": ref("Tag"),
            },
        },
        "Tag": STRING,
    }

    suite = run(schemas)

    nested = nested_of(suite)
    assert nested is not None and nested.unresolved == 0
    assert [e.source_pointer for e in nested.references] == [
        f"{ROOT_POINTER}/properties/$ref",
        f"{ROOT_POINTER}/properties/ok",
    ]
    assert suite.diagnostics == ()


def test_a_non_string_ref_costs_no_resolution_attempt(monkeypatch: pytest.MonkeyPatch) -> None:
    # Root node (1 + 1 slot) + the child node (1): no attempt is charged for `$ref: 5`.
    monkeypatch.setattr(g, "_NESTED_CLOSURE_WORK", 3)
    schemas = {"Root": {"properties": {"x": {"$ref": 5}}}}

    nested = nested_of(run(schemas))

    assert nested == NestedResponseReferences()


def test_repeated_references_and_shared_targets() -> None:
    schemas = {
        "Root": {"properties": {"a": ref("Shared"), "b": ref("Shared"), "c": ref("Gone")}},
        "Shared": {"properties": {"x": ref("Leaf"), "y": ref("Gone")}},
        "Leaf": STRING,
    }

    suite = run(schemas)

    nested = nested_of(suite)
    assert nested is not None
    assert [(e.source_pointer, e.recursive) for e in nested.references] == [
        (f"{ROOT_POINTER}/properties/a", False),
        ("/components/schemas/Shared/properties/x", False),
        (f"{ROOT_POINTER}/properties/b", False),
    ]
    # Shared is traversed once, so its missing reference counts once; the two
    # distinct holders of Gone count separately.
    assert nested.unresolved == 2
    assert sorted(d.source_pointer for d in suite.diagnostics) == [  # type: ignore[type-var]
        f"{ROOT_POINTER}/properties/c",
        "/components/schemas/Shared/properties/y",
    ]


def test_original_schemas_and_the_resolved_copy_are_unchanged() -> None:
    schemas = root_with_tag()
    normalized = normalize_openapi_document(document(schemas))
    before = normalized.model_dump_json()
    raw_before = deepcopy(normalized.api.components.schemas["Root"].raw)

    suite = generate_test_suite(normalized)

    assert normalized.model_dump_json() == before
    snapshot = snapshots_of(suite)[0]
    assert snapshot.resolved.raw == raw_before
    assert snapshot.resolved.raw["properties"]["a"] == ref("Tag")  # type: ignore[index]
    assert snapshot.resolved.raw is not normalized.api.components.schemas["Root"].raw
    assert snapshot.reference_chain == (ROOT_URI,)
    assert snapshot.pointer == ROOT_POINTER


def test_non_object_children_are_skipped() -> None:
    schemas = {
        "Root": {
            "properties": {"a": True, "b": ref("Tag"), "c": [1]},
            "items": True,
            "allOf": [True, ref("Tag")],
            "not": "x",
        },
        "Tag": STRING,
    }

    assert [e[0] for e in entries_of(run(schemas))] == [
        f"{ROOT_POINTER}/properties/b",
        f"{ROOT_POINTER}/allOf/1",
    ]


# ---------------------------------------------------------------------------
# Work limits


@pytest.mark.parametrize(
    ("limit", "stop_pointer", "stop_uri", "entries"),
    [
        (5, None, None, 1),
        (4, TAG_POINTER, None, 1),  # the target node needs 1 more unit
        (3, f"{ROOT_POINTER}/properties/a", TAG_URI, 0),  # the resolution attempt
        (2, f"{ROOT_POINTER}/properties/a", TAG_URI, 0),  # the holder node
        (1, ROOT_POINTER, None, 0),  # the root needs 1 + 1 slot
    ],
)
def test_closure_work_boundaries_are_exact(
    monkeypatch: pytest.MonkeyPatch,
    limit: int,
    stop_pointer: str | None,
    stop_uri: str | None,
    entries: int,
) -> None:
    # Root (1 + 1 slot) + holder (1) + attempt (1) + Tag (1 + 0 slots) = 5 units.
    monkeypatch.setattr(g, "_NESTED_CLOSURE_WORK", limit)

    suite = run(root_with_tag())

    nested = nested_of(suite)
    assert nested is not None
    assert len(nested.references) == entries
    if stop_pointer is None:
        assert nested.complete and nested.stop is None
        assert suite.diagnostics == ()
        return
    assert nested.stop == NestedResponseStop(
        reason="closure_work", source_pointer=stop_pointer, reference_uri=stop_uri
    )
    assert not nested.complete
    [diagnostic] = suite.diagnostics
    assert diagnostic.code == CODE_INCOMPLETE
    assert diagnostic.source_pointer == stop_pointer


@pytest.mark.parametrize(("limit", "complete"), [(7, True), (6, False)])
def test_structural_traversal_without_references_consumes_work(
    monkeypatch: pytest.MonkeyPatch, limit: int, complete: bool
) -> None:
    # Root (1 + 3 slots) + three property nodes (1 each) = 7 units, no `$ref` at all.
    monkeypatch.setattr(g, "_NESTED_CLOSURE_WORK", limit)
    schemas = {"Root": {"properties": {"x": STRING, "y": STRING, "z": STRING}}}

    nested = nested_of(run(schemas))

    assert nested is not None and nested.complete is complete
    if not complete:
        assert nested.stop == NestedResponseStop(
            reason="closure_work",
            source_pointer=f"{ROOT_POINTER}/properties/z",
            reference_uri=None,
        )


def test_a_wide_node_is_charged_for_its_children_before_they_are_listed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(g, "_NESTED_CLOSURE_WORK", 50)
    schemas = {"Root": {"properties": {f"p{i}": STRING for i in range(100)}}}

    nested = nested_of(run(schemas))

    assert nested is not None
    assert nested.stop == NestedResponseStop(
        reason="closure_work", source_pointer=ROOT_POINTER, reference_uri=None
    )


@pytest.mark.parametrize(
    ("schemas", "total"),
    [
        # Root (2) + holder (1) + 3 attempts (A, B, A again) = 6
        (
            {
                "Root": {"properties": {"x": ref("A")}},
                "A": ref("B"),
                "B": ref("A"),
            },
            6,
        ),
        # Root (2) + holder (1) + 1 failed lookup = 4
        ({"Root": {"properties": {"x": ref("Gone")}}}, 4),
        # Root (2) + holder (1) + 1 rejected external reference = 4
        ({"Root": {"properties": {"x": {"$ref": "http://x/y"}}}}, 4),
        # Root (2) + holder (1) + 1 sibling rejection = 4
        ({"Root": {"properties": {"x": {"$ref": TAG_URI, "type": "string"}}}, "Tag": STRING}, 4),
    ],
)
def test_failed_lookups_and_alias_cycles_consume_work(
    monkeypatch: pytest.MonkeyPatch, schemas: dict[str, Any], total: int
) -> None:
    monkeypatch.setattr(g, "_NESTED_CLOSURE_WORK", total)
    complete = nested_of(run(schemas))
    monkeypatch.setattr(g, "_NESTED_CLOSURE_WORK", total - 1)
    cut = nested_of(run(schemas))

    assert complete is not None and complete.complete and complete.unresolved == 1
    assert cut is not None and not cut.complete
    # The refused attempt is not counted as an unresolved reference.
    assert cut.unresolved == 0
    assert cut.stop is not None and cut.stop.source_pointer == f"{ROOT_POINTER}/properties/x"


def test_work_exhaustion_inside_a_nested_subtree_keeps_what_was_done(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    schemas = {
        "Root": {"properties": {"a": ref("Mid"), "z": ref("Tag")}},
        "Mid": {"properties": {"b": ref("Tag"), "c": ref("Tag")}},
        "Tag": STRING,
    }
    # Root 3, a-holder 2, Mid 3, b-holder 2, Tag 1 = 11; the c-holder needs 2 more.
    monkeypatch.setattr(g, "_NESTED_CLOSURE_WORK", 11)

    nested = nested_of(run(schemas))

    assert nested is not None
    assert [e.source_pointer for e in nested.references] == [
        f"{ROOT_POINTER}/properties/a",
        "/components/schemas/Mid/properties/b",
    ]
    assert nested.stop == NestedResponseStop(
        reason="closure_work",
        source_pointer="/components/schemas/Mid/properties/c",
        reference_uri=TAG_URI,
    )


def two_endpoint_paths() -> dict[str, Any]:
    return {
        "/a": {"get": {"responses": {"200": response_for("Root")}}},
        "/b": {"get": {"responses": {"200": response_for("Root")}}},
    }


def spy_compute(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []
    original = g._compute_nested_closure

    def spy(root_raw: Any, root_pointer: str, state: Any) -> Any:
        calls.append(root_pointer)
        return original(root_raw, root_pointer, state)

    monkeypatch.setattr(g, "_compute_nested_closure", spy)
    return calls


def case_snapshots(suite: GeneratedTestSuite, path: str) -> list[ResolvedResponseSchema]:
    case = next(c for c in suite.cases if c.path == path)
    return [
        s for e in case.response_expectations for s in e.resolved_schemas_by_media_type.values()
    ]


def test_suite_work_boundary_is_exact_and_cache_hits_cost_no_work(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = spy_compute(monkeypatch)
    monkeypatch.setattr(g, "_NESTED_SUITE_WORK", 5)  # exactly one computation of Root

    suite = run(root_with_tag(), paths=two_endpoint_paths())

    assert calls == [ROOT_POINTER]
    for path in ("/a", "/b"):
        nested = case_snapshots(suite, path)[0].nested_references
        assert nested is not None and nested.complete and len(nested.references) == 1
    assert suite.diagnostics == ()


def test_a_rejected_cache_admission_repeats_the_work(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = spy_compute(monkeypatch)
    monkeypatch.setattr(g, "_NESTED_SUITE_WORK", 5)
    monkeypatch.setattr(g, "_NESTED_CACHE_BYTES", 0)

    suite = run(root_with_tag(), paths=two_endpoint_paths())

    assert calls == [ROOT_POINTER, ROOT_POINTER]
    first = case_snapshots(suite, "/a")[0].nested_references
    second = case_snapshots(suite, "/b")[0].nested_references
    assert first is not None and first.complete
    assert second is not None and second.stop == NestedResponseStop(
        reason="suite_work", source_pointer=ROOT_POINTER, reference_uri=None
    )
    assert [d.code for d in suite.diagnostics] == [CODE_INCOMPLETE]
    assert suite.diagnostics[0].endpoint_path == "/b"


def test_a_closure_cut_by_the_suite_work_limit_is_not_cached(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = spy_compute(monkeypatch)
    monkeypatch.setattr(g, "_NESTED_SUITE_WORK", 4)  # Tag's node is refused

    suite = run(root_with_tag(), paths=two_endpoint_paths())

    assert calls == [ROOT_POINTER, ROOT_POINTER]
    first = case_snapshots(suite, "/a")[0].nested_references
    assert first is not None and first.stop is not None
    assert first.stop.reason == "suite_work"
    assert first.stop.source_pointer == TAG_POINTER
    assert len(first.references) == 1


def test_a_closure_cut_by_the_closure_work_limit_is_cached(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = spy_compute(monkeypatch)
    monkeypatch.setattr(g, "_NESTED_CLOSURE_WORK", 4)

    suite = run(root_with_tag(), paths=two_endpoint_paths())

    assert calls == [ROOT_POINTER]
    for path in ("/a", "/b"):
        nested = case_snapshots(suite, path)[0].nested_references
        assert nested is not None and nested.stop is not None
        assert nested.stop.reason == "closure_work"


# ---------------------------------------------------------------------------
# Closure size, cache


def closure_for(schemas: dict[str, Any], root: str = "Root") -> g._NestedClosure:
    normalized = normalize_openapi_document(document(schemas, root=root))
    token = g._SCHEMA_COMPONENTS.set(normalized.api.components.schemas)
    try:
        return g._compute_nested_closure(
            normalized.api.components.schemas[root].raw,
            f"/components/schemas/{root}",
            g._NestedState(),
        )
    finally:
        g._SCHEMA_COMPONENTS.reset(token)


def test_closure_size_boundary_is_exact(monkeypatch: pytest.MonkeyPatch) -> None:
    schemas = {"Root": {"properties": {"a": ref("Tag"), "b": ref("Tag")}}, "Tag": STRING}
    cost_a = g._nested_entry_cost(f"{ROOT_POINTER}/properties/a", TAG_URI, (TAG_URI,), TAG_POINTER)
    cost_b = g._nested_entry_cost(f"{ROOT_POINTER}/properties/b", TAG_URI, (TAG_URI,), TAG_POINTER)

    monkeypatch.setattr(g, "_NESTED_CLOSURE_BYTES", cost_a + cost_b + g._NESTED_STOP_COST)
    full = nested_of(run(schemas))
    monkeypatch.setattr(g, "_NESTED_CLOSURE_BYTES", cost_a + cost_b + g._NESTED_STOP_COST - 1)
    cut = nested_of(run(schemas))

    assert full is not None and full.complete and len(full.references) == 2
    assert cut is not None and len(cut.references) == 1
    assert cut.stop == NestedResponseStop(
        reason="closure_size",
        source_pointer=f"{ROOT_POINTER}/properties/b",
        reference_uri=TAG_URI,
    )


def test_stop_detail_is_dropped_when_it_does_not_fit_the_closure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    schemas = {"Root": {"properties": {"a": ref("Tag"), "b": ref("Tag")}}, "Tag": STRING}
    cost_a = g._nested_entry_cost(f"{ROOT_POINTER}/properties/a", TAG_URI, (TAG_URI,), TAG_POINTER)
    detail = g._nested_stop_cost(f"{ROOT_POINTER}/properties/b", TAG_URI)

    monkeypatch.setattr(g, "_NESTED_CLOSURE_BYTES", cost_a + detail)
    kept = nested_of(run(schemas))
    monkeypatch.setattr(g, "_NESTED_CLOSURE_BYTES", cost_a + detail - 1)
    dropped = nested_of(run(schemas))

    assert kept is not None and kept.stop is not None and kept.stop.source_pointer is not None
    assert dropped is not None and dropped.stop == NestedResponseStop(reason="closure_size")
    assert len(dropped.references) == 1


def test_an_unresolved_issue_that_does_not_fit_stops_the_closure_without_counting_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    schemas = {"Root": {"properties": {"a": ref("Gone"), "b": ref("Gone")}}}
    closure = closure_for(schemas)
    assert closure.unresolved == 2
    issue_cost = closure.cost - g._NESTED_CLOSURE_OVERHEAD - g._json_string_cost(ROOT_POINTER)
    one_issue = issue_cost // 2
    detail = g._nested_stop_cost(f"{ROOT_POINTER}/properties/b", "#/components/schemas/Gone")

    monkeypatch.setattr(g, "_NESTED_CLOSURE_BYTES", one_issue + detail)
    nested = nested_of(run(schemas))

    assert nested is not None and nested.unresolved == 1
    assert nested.stop is not None and nested.stop.reason == "closure_size"
    assert nested.stop.source_pointer == f"{ROOT_POINTER}/properties/b"


def test_closure_cost_formula_is_exact() -> None:
    schemas = {
        "Root": {"properties": {"a": ref("Tag"), "b": ref("Gone")}},
        "Tag": STRING,
    }

    closure = closure_for(schemas)

    entry = g._nested_entry_cost(f"{ROOT_POINTER}/properties/a", TAG_URI, (TAG_URI,), TAG_POINTER)
    issue = (
        g._NESTED_ISSUE_COST
        + g._json_string_cost(f"{ROOT_POINTER}/properties/b")
        + g._json_string_cost("#/components/schemas/Gone")
        + g._json_string_cost("unsupported_schema_reference")
        + g._json_string_cost("Schema reference target was not found.")
    )
    assert closure.cost == (
        g._NESTED_CLOSURE_OVERHEAD + g._json_string_cost(ROOT_POINTER) + entry + issue
    )
    assert closure.unresolved == 1 and closure.reusable and closure.stop is None


def test_cache_admission_boundary_is_exact(monkeypatch: pytest.MonkeyPatch) -> None:
    cost = closure_for(root_with_tag()).cost
    calls = spy_compute(monkeypatch)

    monkeypatch.setattr(g, "_NESTED_CACHE_BYTES", cost)
    admitted = run(root_with_tag(), paths=two_endpoint_paths())
    admitted_calls = len(calls)
    monkeypatch.setattr(g, "_NESTED_CACHE_BYTES", cost - 1)
    rejected = run(root_with_tag(), paths=two_endpoint_paths())

    assert admitted_calls == 1
    assert len(calls) - admitted_calls == 2
    # Whether the closure was cached does not change the output.
    assert admitted.model_dump_json() == rejected.model_dump_json()


def test_the_cache_is_scoped_to_one_generation_call(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = spy_compute(monkeypatch)
    first = run(root_with_tag())
    changed = root_with_tag()
    changed["Root"] = {"type": "object", "properties": {"b": ref("Tag"), "c": ref("Tag")}}
    second = run(changed)
    again = run(root_with_tag())

    assert calls == [ROOT_POINTER] * 3
    assert len(nested_of(first).references) == 1  # type: ignore[union-attr]
    assert len(nested_of(second).references) == 2  # type: ignore[union-attr]
    assert first.model_dump_json() == again.model_dump_json()
    assert g._NESTED.get() is None


def test_state_is_reset_after_an_exception(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("boom")

    monkeypatch.setattr(g, "_compute_nested_closure", boom)
    with pytest.raises(RuntimeError):
        run(root_with_tag())

    assert g._NESTED.get() is None


def test_the_cache_stores_each_root_once_and_never_changes_a_stored_closure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Two snapshots of one endpoint share a root. The second is cut short by the
    # endpoint allowance; that must not change the closure the cache holds.
    calls = spy_compute(monkeypatch)
    cost = 64 + tag_entry_cost()
    monkeypatch.setattr(g, "_NESTED_ENDPOINT_ALLOWANCE", cost + 150)
    paths = {
        "/items": {
            "get": {"responses": {"200": response_for("Root"), "201": response_for("Root")}}
        }
    }

    suite = run(root_with_tag(), paths=paths)

    first, second = snapshots_of(suite)
    assert calls == [ROOT_POINTER]
    assert first.nested_references is not None and first.nested_references.complete
    assert len(first.nested_references.references) == 1
    assert second.nested_references is not None
    assert second.nested_references.stop == NestedResponseStop(reason="endpoint_size")
    assert second.nested_references.references == ()
    # unresolved describes the traversal, not the retained prefix
    assert second.nested_references.unresolved == 0


# ---------------------------------------------------------------------------
# Allowance, ledger and the four states


def test_endpoint_allowance_is_the_smaller_of_the_cap_and_the_ledger_share(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = g._NestedState()
    state.begin_endpoint()
    assert state.allowance == 65_536 and state.left == 65_536
    state.ledger_remaining = 3_999_999
    state.begin_endpoint()
    assert state.allowance == 3_999
    monkeypatch.setattr(g, "_MAX_ENDPOINT_CASES", 10)
    state.begin_endpoint()
    assert state.allowance == 65_536  # 399,999 is above the cap
    state.ledger_remaining = 99
    state.begin_endpoint()
    assert state.allowance == 9  # the divisor follows _MAX_ENDPOINT_CASES


def run_with_allowance(
    monkeypatch: pytest.MonkeyPatch, allowance: int, schemas: dict[str, Any] | None = None
) -> GeneratedTestSuite:
    monkeypatch.setattr(g, "_SUITE_RESPONSE_METADATA_BYTES", allowance * g._MAX_ENDPOINT_CASES)
    return run(schemas or root_with_tag())


def test_allowance_boundaries_for_one_snapshot_are_exact(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    complete_cost = 64 + tag_entry_cost()
    detail = g._nested_stop_cost(f"{ROOT_POINTER}/properties/a", TAG_URI) - g._NESTED_STOP_COST
    stop_only = 64 + g._NESTED_STOP_COST
    cases = {
        complete_cost: ("complete", 1),
        complete_cost - 1: ("stop with detail", 0),
        stop_only + detail: ("stop with detail", 0),
        stop_only + detail - 1: ("stop without detail", 0),
        stop_only: ("stop without detail", 0),
        stop_only - 1: ("not inspected", 0),
    }
    for allowance, (label, kept) in cases.items():
        nested = nested_of(run_with_allowance(monkeypatch, allowance))
        if label == "complete":
            assert nested is not None and nested.complete and len(nested.references) == kept
        elif label == "not inspected":
            assert nested is None, allowance
        else:
            assert nested is not None and not nested.complete, allowance
            assert nested.stop is not None and nested.stop.reason == "suite_size"
            assert (nested.stop.source_pointer is not None) == label.endswith("with detail")
            assert len(nested.references) == kept


def test_every_non_null_object_costs_at_most_the_allowance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    schemas = {
        "Root": {"properties": {f"p{i}": ref("Tag") for i in range(6)}},
        "Tag": STRING,
    }
    for allowance in range(0, 64 + 6 * tag_entry_cost() + 300, 7):
        nested = nested_of(run_with_allowance(monkeypatch, allowance, schemas))
        if nested is None:
            assert allowance < 64 + g._NESTED_STOP_COST
            continue
        cost = g._nested_object_cost(
            sum(
                g._nested_entry_cost(
                    e.source_pointer, e.reference_uri, e.reference_chain, e.target_pointer
                )
                for e in nested.references
            ),
            nested.unresolved,
            0
            if nested.stop is None
            else g._nested_stop_cost(nested.stop.source_pointer, nested.stop.reference_uri),
        )
        assert cost <= allowance
        assert len(nested.references) == 6 or not nested.complete


def test_the_endpoint_cap_names_its_own_stop_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(g, "_NESTED_ENDPOINT_ALLOWANCE", 64 + tag_entry_cost() - 1)

    nested = nested_of(run(root_with_tag()))

    assert nested is not None and nested.stop is not None
    assert nested.stop.reason == "endpoint_size"


def test_the_four_snapshot_states(monkeypatch: pytest.MonkeyPatch) -> None:
    complete_empty = nested_of(run({"Root": STRING}))
    unresolved_only = nested_of(run({"Root": {"properties": {"a": ref("Gone")}}}))
    indexed = nested_of(run(root_with_tag()))
    monkeypatch.setattr(g, "_NESTED_CLOSURE_WORK", 1)
    incomplete = nested_of(run(root_with_tag()))
    monkeypatch.setattr(g, "_SUITE_RESPONSE_METADATA_BYTES", 0)
    not_inspected = nested_of(run(root_with_tag()))

    assert complete_empty == NestedResponseReferences()
    assert unresolved_only == NestedResponseReferences(unresolved=1)
    assert indexed is not None and len(indexed.references) == 1 and indexed.complete
    assert incomplete is not None and not incomplete.complete and incomplete.stop is not None
    assert not_inspected is None


def test_a_snapshot_that_was_inspected_is_never_reported_as_not_inspected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Even when the stop detail would be huge, an inspected snapshot keeps its object.
    long_name = "p" * 5000
    schemas = {"Root": {"properties": {long_name: ref("Tag")}}, "Tag": STRING}
    monkeypatch.setattr(g, "_NESTED_ENDPOINT_ALLOWANCE", 300)

    nested = nested_of(run(schemas))

    assert nested is not None and nested.stop is not None
    assert nested.stop.reason == "endpoint_size"
    assert nested.stop.source_pointer is None and nested.references == ()


def test_models_validate_the_state_rules() -> None:
    with pytest.raises(ValidationError):
        NestedResponseReferences(complete=False)
    with pytest.raises(ValidationError):
        NestedResponseReferences(stop=NestedResponseStop(reason="suite_size"))
    with pytest.raises(ValidationError):
        NestedResponseStop(reason="suite_size", reference_uri="#/x")
    with pytest.raises(ValidationError):
        NestedResponseStop(reason="steps", source_pointer="/x")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        NestedResponseReferences(unresolved=-1)
    with pytest.raises(ValidationError):
        NestedResponseReferences(unresolved=True)
    with pytest.raises(ValidationError):
        NestedResponseReferences(unresolved="1")  # type: ignore[arg-type]
    NestedResponseStop(reason="suite_size", source_pointer="/x")
    NestedResponseStop(reason="closure_work", source_pointer="/x", reference_uri="#/x")
    NestedResponseReferences(complete=False, stop=NestedResponseStop(reason="suite_work"))


def test_models_are_strict_frozen_and_round_trip() -> None:
    nested = NestedResponseReferences(
        references=(
            NestedResponseReference(
                source_pointer="/a", reference_uri="#/b", reference_chain=("#/b",),
                target_pointer="/c", recursive=True,
            ),
        ),
        unresolved=2,
        complete=False,
        stop=NestedResponseStop(reason="endpoint_size", source_pointer="/d"),
    )
    snapshot = ResolvedResponseSchema(
        reference_chain=("#/x",), pointer="/x", resolved=Schema(raw={}), nested_references=nested
    )

    restored = ResolvedResponseSchema.model_validate_json(snapshot.model_dump_json())

    assert restored == snapshot
    with pytest.raises(ValidationError):
        NestedResponseReference(
            source_pointer="/a", reference_uri="#/b", reference_chain=("#/b",),
            target_pointer="/c", extra=1,  # type: ignore[call-arg]
        )
    with pytest.raises(ValidationError, match="frozen"):
        nested.unresolved = 3  # type: ignore[misc]


def test_data_without_the_field_validates_as_not_inspected() -> None:
    old = '{"reference_chain": ["#/x"], "pointer": "/x", "resolved": {"raw": {}}}'

    assert ResolvedResponseSchema.model_validate_json(old).nested_references is None


# ---------------------------------------------------------------------------
# Ledger across endpoints, case accounting


def many_endpoint_paths(count: int) -> dict[str, Any]:
    return {
        f"/e{index:02d}": {"get": {"responses": {"200": response_for("Root")}}}
        for index in range(count)
    }


def record_settlements(monkeypatch: pytest.MonkeyPatch) -> list[tuple[int, int, int, int]]:
    log: list[tuple[int, int, int, int]] = []
    original = g._NestedState.settle_endpoint

    def settle(self: g._NestedState, cases_added: int) -> None:
        allowance, kept = self.allowance, self.allowance - self.left
        original(self, cases_added)
        log.append((allowance, kept, cases_added, self.ledger_remaining))

    monkeypatch.setattr(g._NestedState, "settle_endpoint", settle)
    return log


def test_the_ledger_is_shared_by_the_endpoints_in_order_and_never_goes_negative(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log = record_settlements(monkeypatch)
    monkeypatch.setattr(g, "_MAX_ENDPOINT_CASES", 2)
    monkeypatch.setattr(g, "_SUITE_RESPONSE_METADATA_BYTES", 1000)

    suite = run(root_with_tag(), paths=many_endpoint_paths(6))

    remaining = 1000
    for allowance, kept, cases_added, after in log:
        assert allowance == min(65_536, remaining // 2)
        assert kept <= allowance
        assert cases_added == 1
        remaining -= cases_added * kept
        assert after == remaining >= 0
    states = [case_snapshots(suite, p)[0].nested_references for p in sorted(many_endpoint_paths(6))]
    assert states[0] is not None and states[0].complete
    assert states[1] is not None and states[1].complete
    assert states[2] is not None and not states[2].complete
    assert states[3] is None and states[4] is None and states[5] is None
    assert log[3][1] == log[4][1] == log[5][1] == 0
    # Nothing is dropped: every endpoint and case is still there.
    assert len(suite.cases) == 6


def test_the_ledger_never_exceeds_the_limit_across_a_sweep(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log = record_settlements(monkeypatch)
    monkeypatch.setattr(g, "_MAX_ENDPOINT_CASES", 3)
    for limit in range(0, 2000, 97):
        log.clear()
        monkeypatch.setattr(g, "_SUITE_RESPONSE_METADATA_BYTES", limit)
        run(root_with_tag(), paths=many_endpoint_paths(8))
        spent = sum(cases * kept for _, kept, cases, _ in log)
        assert spent <= limit
        assert all(after >= 0 for *_, after in log)


def test_cases_added_is_the_number_of_retained_cases(monkeypatch: pytest.MonkeyPatch) -> None:
    log = record_settlements(monkeypatch)
    paths = {
        "/post": {
            "post": {
                "requestBody": {
                    "required": True,
                    "content": {
                        JSON: {
                            "schema": {
                                "type": "object",
                                "required": ["a", "b", "c", "d"],
                                "properties": {k: STRING for k in "abcd"},
                            }
                        }
                    },
                },
                "responses": {"200": response_for("Root")},
            }
        },
        "/zz": {"get": {"responses": {"200": response_for("Root")}}},
    }
    for limit in (1_000, 5, 3):
        log.clear()
        monkeypatch.setattr(g, "_MAX_ENDPOINT_CASES", limit)
        suite = run(root_with_tag(), paths=paths)
        per_endpoint = [
            sum(1 for c in suite.cases if c.path == path) for path in ("/post", "/zz")
        ]
        assert [entry[2] for entry in log] == per_endpoint[: len(log)]
        assert all(count <= limit for count in per_endpoint)
        # A rolled-back step leaves no cases behind and is not charged.
        assert len(suite.cases) == sum(entry[2] for entry in log)


def test_every_retained_snapshot_copy_is_charged_exactly_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log = record_settlements(monkeypatch)
    paths = many_endpoint_paths(3)
    paths["/e00"]["get"]["parameters"] = [
        {"name": "q", "in": "query", "required": True, "schema": STRING}
    ]

    suite = run(root_with_tag(), paths=paths)

    occurrences = suite.model_dump_json().count('"nested_references":')
    snapshots = sum(len(snapshots_of(suite, index)) for index in range(len(suite.cases)))
    assert occurrences == snapshots == len(suite.cases)
    assert len(suite.cases) > 3  # the query parameter adds negative cases
    charged = sum(cases * kept for _, kept, cases, _ in log)
    expected = 0
    for case in suite.cases:
        nested = case.response_expectations[0].resolved_schemas_by_media_type[JSON].nested_references
        assert nested is not None
        expected += g._nested_object_cost(
            sum(
                g._nested_entry_cost(
                    e.source_pointer, e.reference_uri, e.reference_chain, e.target_pointer
                )
                for e in nested.references
            ),
            nested.unresolved,
            0,
        )
    assert charged == expected


def test_a_suite_case_limit_stops_later_endpoints_and_leaves_the_ledger_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log = record_settlements(monkeypatch)
    monkeypatch.setattr(g, "_MAX_SUITE_CASES", 1)

    suite = run(root_with_tag(), paths=many_endpoint_paths(3))

    assert len(suite.cases) == 1
    assert [entry[2] for entry in log] == [1, 0]  # the second baseline was refused
    assert log[1][1] >= 0 and log[1][3] == log[0][3]


def test_generated_test_case_is_only_constructed_by_the_counted_case_helper() -> None:
    source = pathlib.Path(g.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    holders: list[str] = []

    class Finder(ast.NodeVisitor):
        def __init__(self) -> None:
            self.stack: list[str] = []

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            self.stack.append(node.name)
            self.generic_visit(node)
            self.stack.pop()

        def visit_Call(self, node: ast.Call) -> None:
            if isinstance(node.func, ast.Name) and node.func.id == "GeneratedTestCase":
                holders.append(self.stack[-1] if self.stack else "<module>")
            self.generic_visit(node)

    Finder().visit(tree)

    assert holders == ["_counted_case"]


# ---------------------------------------------------------------------------
# Diagnostics


def test_incomplete_diagnostic_is_reported_once_per_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(g, "_SUITE_RESPONSE_METADATA_BYTES", 0)
    paths = {
        "/items": {
            "get": {
                "responses": {
                    "200": response_for("Root"),
                    "201": response_for("Root"),
                    "202": response_for("Tag"),
                }
            }
        },
        "/other": {"get": {"responses": {"200": response_for("Root")}}},
    }

    suite = run(root_with_tag(), paths=paths)

    assert [(d.code, d.endpoint_path) for d in suite.diagnostics] == [
        (CODE_INCOMPLETE, "/items"),
        (CODE_INCOMPLETE, "/other"),
    ]
    first = suite.diagnostics[0]
    assert first.source_pointer == ROOT_POINTER and first.reference_uri == ROOT_URI
    assert "not_inspected" in first.message
    assert all(s.nested_references is None for s in snapshots_of(suite))


def test_unresolved_count_survives_diagnostic_suppression(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(g, "_MAX_ENDPOINT_DIAGNOSTICS", 0)
    schemas = {"Root": {"properties": {"a": ref("Gone"), "b": ref("Gone2")}}}

    suite = run(schemas)

    nested = nested_of(suite)
    assert nested is not None and nested.unresolved == 2
    assert CODE_UNRESOLVED not in codes(suite)
    assert codes(suite) == [g._DIAGNOSTIC_BUDGET_CODE]


def test_unresolved_diagnostics_do_not_depend_on_the_retained_allowance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    schemas = {"Root": {"properties": {"a": ref("Gone"), "b": ref("Tag")}}, "Tag": STRING}
    monkeypatch.setattr(g, "_NESTED_ENDPOINT_ALLOWANCE", 64 + g._NESTED_STOP_COST)

    suite = run(schemas)

    assert CODE_UNRESOLVED in codes(suite) and CODE_INCOMPLETE in codes(suite)
    nested = nested_of(suite)
    assert nested is not None and nested.unresolved == 1 and nested.references == ()


def test_output_truncation_reports_the_first_entry_that_was_not_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    schemas = {"Root": {"properties": {"a": ref("Tag"), "b": ref("Tag")}}, "Tag": STRING}
    detail = g._nested_stop_cost(f"{ROOT_POINTER}/properties/b", TAG_URI) - g._NESTED_STOP_COST
    base = 64 + tag_entry_cost() + g._NESTED_STOP_COST
    monkeypatch.setattr(g, "_NESTED_ENDPOINT_ALLOWANCE", base + detail - 1)
    shortened = run(schemas)
    monkeypatch.setattr(g, "_NESTED_ENDPOINT_ALLOWANCE", base + detail)

    suite = run(schemas)

    # One unit less drops the stop detail from the data; the diagnostic still has it.
    short = nested_of(shortened)
    assert short is not None and short.stop == NestedResponseStop(reason="endpoint_size")
    assert shortened.diagnostics[0].source_pointer == f"{ROOT_POINTER}/properties/b"
    nested = nested_of(suite)
    assert nested is not None and len(nested.references) == 1
    assert nested.stop is not None and nested.stop.reason == "endpoint_size"
    assert nested.stop.source_pointer == f"{ROOT_POINTER}/properties/b"
    assert nested.stop.reference_uri == TAG_URI
    [diagnostic] = suite.diagnostics
    assert diagnostic.code == CODE_INCOMPLETE
    assert diagnostic.source_pointer == f"{ROOT_POINTER}/properties/b"
    assert diagnostic.reference_uri == TAG_URI


# ---------------------------------------------------------------------------
# Unchanged generation


CASE_FIELDS = ("case_id", "category", "path", "method", "parameters", "request_body", "provenance")


def case_signature(suite: GeneratedTestSuite) -> list[Any]:
    return [
        [getattr(case, name) for name in CASE_FIELDS]
        + [case.expected_outcome, case.security]
        for case in suite.cases
    ]


def rich_paths() -> dict[str, Any]:
    return {
        "/items/{id}": {
            "post": {
                "parameters": [
                    {"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}},
                    {"name": "q", "in": "query", "required": True, "schema": STRING},
                ],
                "requestBody": {
                    "required": True,
                    "content": {
                        JSON: {
                            "schema": {
                                "type": "object",
                                "required": ["name"],
                                "properties": {"name": {"type": "string", "minLength": 2}},
                            }
                        }
                    },
                },
                "responses": {"200": response_for("Root"), "404": response_for("Tag")},
            }
        },
        "/other": {"get": {"responses": {"200": response_for("Root")}}},
    }


def test_generation_is_identical_with_huge_tiny_and_no_nested_limits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    schemas = root_with_tag()
    normalized = normalize_openapi_document(document(schemas, paths=rich_paths()))
    default = generate_test_suite(normalized)
    with monkeypatch.context() as tiny:
        tiny.setattr(g, "_SUITE_RESPONSE_METADATA_BYTES", 0)
        tiny.setattr(g, "_NESTED_CLOSURE_WORK", 1)
        none_inspected = generate_test_suite(normalized)
    with monkeypatch.context() as small:
        small.setattr(g, "_NESTED_SUITE_WORK", 3)
        small.setattr(g, "_NESTED_CACHE_BYTES", 0)
        small.setattr(g, "_NESTED_ENDPOINT_ALLOWANCE", 140)
        cut = generate_test_suite(normalized)
    with monkeypatch.context() as disabled:
        disabled.setattr(g, "_nested_references_for", lambda *args: (None, None, None))
        without = generate_test_suite(normalized)

    assert len(default.cases) > 4
    assert case_signature(default) == case_signature(none_inspected)
    assert case_signature(default) == case_signature(cut)
    assert case_signature(default) == case_signature(without)
    for suite in (default, none_inspected, cut, without):
        assert [(c.case_id, c.category) for c in suite.cases] == [
            (c.case_id, c.category) for c in default.cases
        ]
    # Declared and resolved schemas are the same in every run.
    for left, right in ((default, without), (none_inspected, without), (cut, without)):
        for a, b in zip(left.cases, right.cases, strict=True):
            for x, y in zip(a.response_expectations, b.response_expectations, strict=True):
                assert x.schemas_by_media_type == y.schemas_by_media_type
                assert {k: v.resolved for k, v in x.resolved_schemas_by_media_type.items()} == {
                    k: v.resolved for k, v in y.resolved_schemas_by_media_type.items()
                }
    assert all(s.nested_references is None for c in without.cases for e in c.response_expectations
               for s in e.resolved_schemas_by_media_type.values())


def test_nested_resolution_does_not_use_the_expansion_budget() -> None:
    def count(schemas: dict[str, Any]) -> int:
        counter = {"count": 0}
        original = g._GenerationBudget.charge_expansion

        def counting(self: Any, pointer: str, reference_uri: str) -> None:
            counter["count"] += 1
            original(self, pointer, reference_uri)

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(g._GenerationBudget, "charge_expansion", counting)
            run(schemas)
        return counter["count"]

    plain = count({"Root": {"properties": {"a": STRING}}})
    nested = count(root_with_tag(Deep={"properties": {"x": ref("Tag"), "y": ref("Root")}}))

    assert plain == nested == 1


def test_the_output_is_stable_and_independent_of_document_key_order() -> None:
    schemas = {
        "Root": {"properties": {"b": ref("Tag"), "a": ref("Tag")}},
        "Tag": {"properties": {"back": ref("Root")}},
    }
    paths = many_endpoint_paths(3)
    forward = document(schemas, paths=paths)
    reverse = document(
        {name: schemas[name] for name in reversed(list(schemas))},
        paths={path: paths[path] for path in reversed(list(paths))},
    )

    outputs = {
        generate_test_suite(normalize_openapi_document(doc)).model_dump_json()
        for doc in (forward, reverse, forward)
    }

    assert len(outputs) == 1


# ---------------------------------------------------------------------------
# JSON cost estimator (verified against the installed Pydantic)


ESCAPE_CLASSES = (
    [chr(i) for i in range(0x20)]
    + ['"', "\\", "\x7f", "/", "<", "é", "ࠀ", " ", "￿", "\U0001f600", "\U0010ffff"]
    + ["a", "~", " "]
)


def stop_extra(value: str) -> int:
    """Serialized bytes a string adds to a stop's source_pointer, over the empty string."""
    empty = NestedResponseStop(reason="suite_size", source_pointer="")
    full = NestedResponseStop(reason="suite_size", source_pointer=value)
    return len(full.model_dump_json().encode()) - len(empty.model_dump_json().encode())


def test_json_string_cost_is_an_upper_bound_for_every_unicode_scalar_value() -> None:
    violations = [
        cp
        for cp in range(0x110000)
        if not 0xD800 <= cp <= 0xDFFF and stop_extra(chr(cp)) > g._json_string_cost(chr(cp))
    ]

    assert violations == []


def test_pydantic_serialization_of_special_characters_is_pinned() -> None:
    assert stop_extra("\x7f") == 1  # DEL is not escaped
    assert stop_extra('"') == stop_extra("\\") == 2
    assert [stop_extra(c) for c in "\b\t\n\f\r"] == [2] * 5
    assert all(stop_extra(chr(i)) == 6 for i in range(0x20) if chr(i) not in "\b\t\n\f\r")
    assert stop_extra("é") == 2 and stop_extra(" ") == 3 and stop_extra("\U0001f600") == 4
    assert g._json_string_cost("") == 0


def test_json_string_cost_holds_for_ordered_pairs_and_is_additive() -> None:
    for first in ESCAPE_CLASSES:
        for second in ESCAPE_CLASSES:
            pair = first + second
            assert stop_extra(pair) <= g._json_string_cost(pair)
            assert stop_extra(pair) == stop_extra(first) + stop_extra(second)


def test_json_string_cost_holds_for_random_strings() -> None:
    generator = random.Random(842)
    for _ in range(3000):
        text = "".join(
            generator.choice(ESCAPE_CLASSES) for _ in range(generator.randrange(0, 40))
        )
        assert stop_extra(text) <= g._json_string_cost(text)


@pytest.mark.parametrize(
    "char", ["\x01", "\n", '"', "\\", "\x7f", "a", "é", " ", "\U0001f600"]
)
def test_json_string_cost_holds_for_long_strings(char: str) -> None:
    text = char * 200_000

    assert stop_extra(text) <= g._json_string_cost(text)


def test_json_string_cost_does_not_fail_for_a_string_that_cannot_be_serialized() -> None:
    lone = "a\ud800"

    assert g._json_string_cost(lone) == 4
    with pytest.raises(PydanticSerializationError):
        NestedResponseStop(reason="suite_size", source_pointer=lone).model_dump_json()


def snapshot_with(nested: NestedResponseReferences | None) -> ResolvedResponseSchema:
    return ResolvedResponseSchema(
        reference_chain=(TAG_URI,),
        pointer=TAG_POINTER,
        resolved=Schema(raw={"type": "string"}),
        nested_references=nested,
    )


def extra_over_null(nested: NestedResponseReferences) -> int:
    return len(snapshot_with(nested).model_dump_json().encode()) - len(
        snapshot_with(None).model_dump_json().encode()
    )


def object_cost(nested: NestedResponseReferences) -> int:
    return g._nested_object_cost(
        sum(
            g._nested_entry_cost(
                e.source_pointer, e.reference_uri, e.reference_chain, e.target_pointer
            )
            for e in nested.references
        ),
        nested.unresolved,
        0
        if nested.stop is None
        else g._nested_stop_cost(nested.stop.source_pointer, nested.stop.reference_uri),
    )


HARD = '"\\\x00\x1f\x7fé \U0001f600/~'
REASONS = ("closure_work", "closure_size", "suite_work", "endpoint_size", "suite_size")


def entry_with(**overrides: Any) -> NestedResponseReference:
    fields: dict[str, Any] = {
        "source_pointer": "", "reference_uri": "", "reference_chain": ("",), "target_pointer": "",
    }
    fields.update(overrides)
    return NestedResponseReference(**fields)


@pytest.mark.parametrize("value", ["", "x", HARD, HARD * 50, "\x01" * 3000])
@pytest.mark.parametrize(
    "field", ["source_pointer", "reference_uri", "target_pointer", "chain_first", "chain_third"]
)
def test_every_string_bearing_entry_field_is_covered_by_the_cost(field: str, value: str) -> None:
    overrides: dict[str, Any] = {"reference_chain": ("a", "b", "c")}
    if field == "chain_first":
        overrides["reference_chain"] = (value, "b", "c")
    elif field == "chain_third":
        overrides["reference_chain"] = ("a", "b", value)
    else:
        overrides[field] = value
    nested = NestedResponseReferences(references=(entry_with(**overrides), entry_with()))

    assert extra_over_null(nested) <= object_cost(nested)


@pytest.mark.parametrize("value", ["", "x", HARD, HARD * 50])
@pytest.mark.parametrize("reason", REASONS)
@pytest.mark.parametrize("shape", ["none", "pointer", "both", "empty"])
def test_every_stop_shape_is_covered_by_the_cost(reason: str, shape: str, value: str) -> None:
    stop = {
        "none": NestedResponseStop(reason=reason),  # type: ignore[arg-type]
        "pointer": NestedResponseStop(reason=reason, source_pointer=value),  # type: ignore[arg-type]
        "both": NestedResponseStop(  # type: ignore[arg-type]
            reason=reason, source_pointer=value, reference_uri=value
        ),
        "empty": NestedResponseStop(reason=reason, source_pointer="", reference_uri=""),  # type: ignore[arg-type]
    }[shape]
    nested = NestedResponseReferences(
        references=(entry_with(source_pointer=value),), unresolved=7, complete=False, stop=stop
    )

    assert extra_over_null(nested) <= object_cost(nested)


@pytest.mark.parametrize("unresolved", [0, 1, 9, 10, 99, 100, 383, 999, 1000, 10**6])
def test_the_integer_digits_beyond_three_are_charged(unresolved: int) -> None:
    nested = NestedResponseReferences(unresolved=unresolved)

    assert extra_over_null(nested) <= object_cost(nested)
    assert object_cost(nested) == 64 + max(0, len(str(unresolved)) - 3)


def test_the_four_output_states_are_covered_by_the_cost() -> None:
    states = [
        NestedResponseReferences(),
        NestedResponseReferences(unresolved=7),
        NestedResponseReferences(references=(entry_with(source_pointer="/a/b"),)),
        NestedResponseReferences(
            references=(entry_with(reference_chain=("a", HARD, "c")),),
            unresolved=12,
            complete=False,
            stop=NestedResponseStop(
                reason="endpoint_size", source_pointer=HARD, reference_uri=HARD
            ),
        ),
    ]

    for nested in states:
        assert extra_over_null(nested) <= object_cost(nested)


def test_the_fixed_costs_cover_the_measured_json_syntax() -> None:
    empty = NestedResponseReferences()
    worst_stop = NestedResponseReferences(
        unresolved=999, complete=False, stop=NestedResponseStop(reason="endpoint_size")
    )

    assert extra_over_null(empty) == 56 <= g._NESTED_OBJECT_COST
    first = extra_over_null(NestedResponseReferences(references=(entry_with(),)))
    assert first - 56 == 101 <= g._NESTED_ENTRY_COST + 3
    assert extra_over_null(worst_stop) == 124 <= g._NESTED_OBJECT_COST + g._NESTED_STOP_COST
    assert g._NESTED_OBJECT_COST == 64 and g._NESTED_ENTRY_COST == 128
    assert g._NESTED_STOP_COST == 72
    assert g._NESTED_OBJECT_COST + g._NESTED_STOP_COST == 136


def test_each_additional_entry_and_chain_element_is_covered() -> None:
    one = NestedResponseReferences(references=(entry_with(),))
    two = NestedResponseReferences(references=(entry_with(), entry_with()))
    longer = NestedResponseReferences(references=(entry_with(reference_chain=("", "", "")),))

    assert extra_over_null(two) - extra_over_null(one) == 102  # separator included
    assert extra_over_null(longer) - extra_over_null(one) == 6  # 3 per element
    for nested in (one, two, longer):
        assert extra_over_null(nested) <= object_cost(nested)


def test_none_is_serialized_as_null_with_a_fixed_unbudgeted_overhead() -> None:
    snapshot = snapshot_with(None)

    text = snapshot.model_dump_json()
    without_field = snapshot.model_dump_json(exclude={"nested_references"})

    assert text.endswith(',"nested_references":null}')
    assert len(text.encode()) - len(without_field.encode()) == 25
    assert snapshot.model_dump()["nested_references"] is None
    assert json.loads(text)["nested_references"] is None
    assert ResolvedResponseSchema.model_validate_json(without_field) == snapshot


def test_serialization_keeps_explicit_nulls_of_other_fields() -> None:
    suite = run(root_with_tag())
    encoded = json.loads(suite.model_dump_json())

    expectation = encoded["cases"][0]["response_expectations"][0]
    assert expectation["response_reference_uri"] is None
    assert encoded["cases"][0]["request_body"] is None


def test_estimated_cost_covers_a_whole_generated_suite_serialization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log = record_settlements(monkeypatch)
    schemas = {
        "Root": {"properties": {f"p{i}": ref("Tag") for i in range(5)} | {"bad": ref("Gone")}},
        "Tag": {"properties": {"back": ref("Root")}},
    }
    monkeypatch.setattr(g, "_NESTED_ENDPOINT_ALLOWANCE", 700)

    suite = run(schemas, paths=many_endpoint_paths(2))

    charged = sum(cases * kept for _, kept, cases, _ in log)
    extra = 0
    for case in suite.cases:
        for snapshot in (
            s for e in case.response_expectations for s in e.resolved_schemas_by_media_type.values()
        ):
            if snapshot.nested_references is not None:
                extra += extra_over_null(snapshot.nested_references)
    assert 0 < extra <= charged
    nulls = suite.model_dump_json().count('"nested_references":null')
    assert nulls == 0


def test_the_documented_overhead_of_a_null_applies_per_retained_snapshot_copy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(g, "_SUITE_RESPONSE_METADATA_BYTES", 0)
    paths = many_endpoint_paths(2)
    paths["/e00"]["get"]["parameters"] = [
        {"name": "q", "in": "query", "required": True, "schema": STRING}
    ]

    suite = run(root_with_tag(), paths=paths)

    text = suite.model_dump_json()
    assert text.count('"nested_references":null') == len(suite.cases) > 2
    assert len(text.encode()) - len(
        suite.model_dump_json(exclude={"cases": {"__all__": {"response_expectations": {
            "__all__": {"resolved_schemas_by_media_type": {"__all__": {"nested_references"}}}
        }}}}).encode()
    ) == 25 * len(suite.cases)


# ---------------------------------------------------------------------------
# Additional schema keywords (Step 8.48)

# The exact traversal set, in the fixed child order. The first seven are the Step 8.42
# keywords and keep their order; the others were added in Step 8.48.
TRAVERSED_POSITIONS = (
    ("map", "properties"),
    ("single", "items"),
    ("single", "additionalProperties"),
    ("list", "allOf"),
    ("list", "anyOf"),
    ("list", "oneOf"),
    ("single", "not"),
    ("list", "prefixItems"),
    ("map", "patternProperties"),
    ("map", "dependentSchemas"),
    ("map", "$defs"),
    ("single", "contains"),
    ("single", "propertyNames"),
    ("single", "if"),
    ("single", "then"),
    ("single", "else"),
    ("single", "unevaluatedProperties"),
    ("single", "unevaluatedItems"),
    ("single", "contentSchema"),
)
ADDED_POSITIONS = TRAVERSED_POSITIONS[7:]
NOT_TRAVERSED = ("definitions", "additionalItems", "dependencies", "dependentRequired")
DATA_KEYWORDS = ("example", "examples", "default", "const", "enum", "x-extension", "externalDocs", "xml")
MISSING_URI = "#/components/schemas/Gone"
EXTERNAL_URI = "http://example.com/schema.json#/x"


def at(kind: str, keyword: str, child: Any, name: str = "k") -> dict[str, Any]:
    """A schema holding `child` at the schema position (kind, keyword)."""
    if kind == "map":
        return {keyword: {name: child}}
    if kind == "list":
        return {keyword: [child]}
    return {keyword: child}


def suffix(kind: str, keyword: str, name: str = "k") -> str:
    return {"map": f"/{keyword}/{name}", "list": f"/{keyword}/0", "single": f"/{keyword}"}[kind]


def position_ids(positions: tuple[tuple[str, str], ...]) -> list[str]:
    return [keyword for _, keyword in positions]


def test_the_traversed_keyword_set_is_exact_and_ordered() -> None:
    assert g._NESTED_SCHEMA_POSITIONS == TRAVERSED_POSITIONS
    assert len({keyword for _, keyword in TRAVERSED_POSITIONS}) == len(TRAVERSED_POSITIONS)
    for keyword in NOT_TRAVERSED:
        assert keyword not in {name for _, name in g._NESTED_SCHEMA_POSITIONS}


@pytest.mark.parametrize(("kind", "keyword"), TRAVERSED_POSITIONS, ids=position_ids(TRAVERSED_POSITIONS))
def test_every_traversed_position_indexes_a_reference_at_its_exact_pointer(
    kind: str, keyword: str
) -> None:
    suite = run({"Root": at(kind, keyword, ref("Tag")), "Tag": STRING})

    assert entries_of(suite) == [
        (f"{ROOT_POINTER}{suffix(kind, keyword)}", TAG_POINTER, False)
    ]
    nested = nested_of(suite)
    assert nested is not None and nested.complete and nested.unresolved == 0
    assert suite.diagnostics == ()


@pytest.mark.parametrize("keyword", NOT_TRAVERSED)
@pytest.mark.parametrize("shape", ["schema", "map", "list"])
def test_known_untraversed_keywords_are_not_searched(keyword: str, shape: str) -> None:
    value = {
        "schema": ref("Tag"),
        "map": {"k": ref("Tag")},
        "list": [ref("Tag")],
    }[shape]

    suite = run({"Root": {keyword: value}, "Tag": STRING})

    nested = nested_of(suite)
    assert nested is not None
    assert nested.references == () and nested.unresolved == 0 and nested.complete
    assert suite.diagnostics == ()


def test_added_keywords_follow_the_first_seven_in_the_fixed_order() -> None:
    schemas: dict[str, Any] = {"Root": {}, "Tag": STRING}
    expected: list[tuple[str, str, bool]] = []
    # Built in reverse so the document order is the opposite of the traversal order.
    for kind, keyword in reversed(TRAVERSED_POSITIONS):
        schemas["Root"].update(at(kind, keyword, ref("Tag")))
    for kind, keyword in TRAVERSED_POSITIONS:
        expected.append((f"{ROOT_POINTER}{suffix(kind, keyword)}", TAG_POINTER, False))

    suite = run(schemas)

    assert entries_of(suite) == expected
    assert nested_of(suite).complete is True  # type: ignore[union-attr]


@pytest.mark.parametrize("keyword", ["patternProperties", "dependentSchemas", "$defs"])
def test_map_names_are_sorted_escaped_and_independent_of_insertion_order(keyword: str) -> None:
    names = ["", "a/b", "a~b", "~1", "zeta", "Beta", "^x-.*$"]
    forward = {"Root": {keyword: {n: ref("Tag") for n in names}}, "Tag": STRING}
    backward = {"Root": {keyword: {n: ref("Tag") for n in reversed(names)}}, "Tag": STRING}

    one, two = run(forward), run(backward)

    escaped = lambda name: name.replace("~", "~0").replace("/", "~1")  # noqa: E731
    assert [e[0] for e in entries_of(one)] == [
        f"{ROOT_POINTER}/{keyword}/{escaped(name)}" for name in sorted(names)
    ]
    assert entries_of(one) == entries_of(two)
    assert nested_of(one) == nested_of(two)


def test_prefix_items_use_stable_list_indexes_and_skip_non_objects() -> None:
    schemas = {
        "Root": {"prefixItems": [True, ref("Tag"), "x", None, ref("Tag"), [1], 3]},
        "Tag": STRING,
    }

    assert [e[0] for e in entries_of(run(schemas))] == [
        f"{ROOT_POINTER}/prefixItems/1",
        f"{ROOT_POINTER}/prefixItems/4",
    ]


@pytest.mark.parametrize("keyword", ["patternProperties", "dependentSchemas", "$defs"])
def test_map_values_that_are_not_objects_are_skipped(keyword: str) -> None:
    schemas = {
        "Root": {keyword: {"a": True, "b": ref("Tag"), "c": [1], "d": "x", "e": None}},
        "Tag": STRING,
    }

    assert [e[0] for e in entries_of(run(schemas))] == [f"{ROOT_POINTER}/{keyword}/b"]


@pytest.mark.parametrize(("kind", "keyword"), ADDED_POSITIONS, ids=position_ids(ADDED_POSITIONS))
def test_a_value_of_the_wrong_shape_is_skipped(kind: str, keyword: str) -> None:
    scalars: list[Any] = [True, False, "x", 3, None]
    wrong = {
        "map": [*scalars, [ref("Tag")]],
        "list": [*scalars, {"k": ref("Tag")}],
        "single": [*scalars, [ref("Tag")]],
    }[kind]

    for value in wrong:
        nested = nested_of(run({"Root": {keyword: value}, "Tag": STRING}))

        assert nested is not None, value
        assert nested.references == () and nested.unresolved == 0 and nested.complete, value


@pytest.mark.parametrize("keyword", ["patternProperties", "dependentSchemas", "$defs"])
def test_a_map_name_is_a_name_not_a_reference(keyword: str) -> None:
    schemas = {
        "Root": {keyword: {"$ref": ref("Tag"), "k": STRING}},
        "Tag": STRING,
    }

    suite = run(schemas)

    # The value stored under the name "$ref" is a schema, its own `$ref` is the holder.
    assert entries_of(suite) == [(f"{ROOT_POINTER}/{keyword}/$ref", TAG_POINTER, False)]
    assert nested_of(suite).unresolved == 0  # type: ignore[union-attr]


def test_dependent_required_is_not_a_schema_position() -> None:
    suite = run({"Root": {"dependentRequired": {"a": ["$ref"], "b": []}}})

    nested = nested_of(suite)
    assert nested is not None and nested.references == () and nested.unresolved == 0


def data_value(data: str, target: str) -> Any:
    """The value of the data keyword `data`, holding a `$ref`-shaped object."""
    payload: Any = {"$ref": target}
    return {
        "example": payload,
        "examples": [payload],
        "default": payload,
        "const": payload,
        "enum": [payload],
        "x-extension": {"$ref": target, "properties": {"a": {"$ref": target}}},
        "externalDocs": {"url": "https://example.com", "$ref": target},
        "xml": {"name": "n", "$ref": target},
    }[data]


@pytest.mark.parametrize("data", DATA_KEYWORDS)
@pytest.mark.parametrize("target", [TAG_URI, MISSING_URI, EXTERNAL_URI])
def test_reference_shaped_data_is_not_a_schema_reference(data: str, target: str) -> None:
    suite = run({"Root": {"type": "object", data: data_value(data, target)}, "Tag": STRING})

    nested = nested_of(suite)
    assert nested is not None
    assert nested.references == () and nested.unresolved == 0 and nested.complete
    assert suite.diagnostics == ()


@pytest.mark.parametrize(("kind", "keyword"), TRAVERSED_POSITIONS, ids=position_ids(TRAVERSED_POSITIONS))
@pytest.mark.parametrize("data", DATA_KEYWORDS)
@pytest.mark.parametrize("target", [TAG_URI, MISSING_URI, EXTERNAL_URI])
def test_reference_shaped_data_inside_a_traversed_schema_is_not_a_reference(
    kind: str, keyword: str, data: str, target: str
) -> None:
    inner = {"type": "string", data: data_value(data, target)}

    suite = run({"Root": at(kind, keyword, inner), "Tag": STRING})

    nested = nested_of(suite)
    assert nested is not None
    assert nested.references == () and nested.unresolved == 0 and nested.complete
    assert suite.diagnostics == ()


@pytest.mark.parametrize(("kind", "keyword"), ADDED_POSITIONS, ids=position_ids(ADDED_POSITIONS))
def test_traversal_continues_below_an_added_position(kind: str, keyword: str) -> None:
    inner = {"properties": {"a": ref("Tag")}, "items": ref("Tag")}

    suite = run({"Root": at(kind, keyword, inner), "Tag": STRING})

    base = f"{ROOT_POINTER}{suffix(kind, keyword)}"
    assert [e[0] for e in entries_of(suite)] == [f"{base}/properties/a", f"{base}/items"]


@pytest.mark.parametrize(("kind", "keyword"), ADDED_POSITIONS, ids=position_ids(ADDED_POSITIONS))
def test_recursion_through_an_added_position_is_structural(kind: str, keyword: str) -> None:
    suite = run({"Root": at(kind, keyword, ref("Root"))})

    assert entries_of(suite) == [(f"{ROOT_POINTER}{suffix(kind, keyword)}", ROOT_POINTER, True)]
    assert nested_of(suite).unresolved == 0  # type: ignore[union-attr]
    assert suite.diagnostics == ()


@pytest.mark.parametrize(("kind", "keyword"), ADDED_POSITIONS, ids=position_ids(ADDED_POSITIONS))
@pytest.mark.parametrize("target", [MISSING_URI, EXTERNAL_URI])
def test_an_unresolvable_reference_under_an_added_position_is_unresolved(
    kind: str, keyword: str, target: str
) -> None:
    suite = run({"Root": at(kind, keyword, {"$ref": target})})

    nested = nested_of(suite)
    assert nested is not None
    assert nested.references == () and nested.unresolved == 1 and nested.complete
    [diagnostic] = suite.diagnostics
    assert diagnostic.code == CODE_UNRESOLVED
    assert diagnostic.source_pointer == f"{ROOT_POINTER}{suffix(kind, keyword)}"


@pytest.mark.parametrize(("kind", "keyword"), ADDED_POSITIONS, ids=position_ids(ADDED_POSITIONS))
def test_a_sibling_of_a_nested_reference_is_still_a_failure(kind: str, keyword: str) -> None:
    holder = {"$ref": TAG_URI, "if": {"type": "string"}}

    suite = run({"Root": at(kind, keyword, holder), "Tag": STRING})

    nested = nested_of(suite)
    assert nested is not None and nested.references == () and nested.unresolved == 1
    [diagnostic] = suite.diagnostics
    assert diagnostic.code == CODE_UNRESOLVED


def test_an_alias_chain_under_an_added_position_records_every_hop() -> None:
    schemas = {"Root": {"if": ref("A")}, "A": ref("B"), "B": STRING}

    [entry] = nested_of(run(schemas)).references  # type: ignore[union-attr]

    assert entry.source_pointer == f"{ROOT_POINTER}/if"
    assert entry.reference_chain == ("#/components/schemas/A", "#/components/schemas/B")
    assert entry.target_pointer == "/components/schemas/B"


def test_the_declared_and_the_resolved_schema_are_unchanged_by_the_new_positions() -> None:
    root = {
        "$defs": {"d": ref("Tag")},
        "patternProperties": {"^a": ref("Tag")},
        "if": ref("Tag"),
        "example": {"$ref": TAG_URI},
    }
    before = deepcopy(root)

    suite = run({"Root": root, "Tag": STRING})

    [snapshot] = snapshots_of(suite)
    assert snapshot.resolved.raw == before
    assert root == before


# --- exact slot and work accounting -----------------------------------------


@pytest.mark.parametrize(
    ("raw", "slots"),
    [
        ({}, 0),
        ({"patternProperties": {"a": STRING, "b": True, "c": 1}}, 3),
        ({"dependentSchemas": {"a": STRING}}, 1),
        ({"$defs": {"a": STRING, "b": STRING}}, 2),
        ({"prefixItems": [STRING, True, "x", None]}, 4),
        *[({keyword: STRING}, 1) for _, keyword in TRAVERSED_POSITIONS if _ == "single"],
        *[({keyword: True}, 0) for _, keyword in TRAVERSED_POSITIONS if _ == "single"],
        # A value of the wrong shape adds nothing.
        ({"patternProperties": [STRING], "prefixItems": {"a": STRING}, "if": [STRING]}, 0),
        # Data keywords are never slots.
        ({"example": {"a": STRING}, "default": [STRING], "enum": [STRING], "x-a": STRING}, 0),
        (
            {
                "properties": {"a": STRING},
                "items": STRING,
                "allOf": [STRING, STRING],
                "if": STRING,
                "$defs": {"d": STRING},
                "prefixItems": [STRING],
            },
            7,
        ),
    ],
)
def test_slots_are_counted_exactly_per_position(raw: dict[str, Any], slots: int) -> None:
    assert g._nested_slots(raw) == slots


@pytest.mark.parametrize(("kind", "keyword"), ADDED_POSITIONS, ids=position_ids(ADDED_POSITIONS))
def test_closure_work_boundary_for_a_reference_under_an_added_position_is_exact(
    monkeypatch: pytest.MonkeyPatch, kind: str, keyword: str
) -> None:
    # Root (1 + 1 slot) + holder (1) + attempt (1) + Tag (1 + 0 slots) = 5 units.
    schemas = {"Root": at(kind, keyword, ref("Tag")), "Tag": STRING}
    monkeypatch.setattr(g, "_NESTED_CLOSURE_WORK", 5)
    complete = nested_of(run(schemas))
    monkeypatch.setattr(g, "_NESTED_CLOSURE_WORK", 4)
    cut = nested_of(run(schemas))

    assert complete is not None and complete.complete and len(complete.references) == 1
    assert cut is not None and not cut.complete and len(cut.references) == 1
    assert cut.stop == NestedResponseStop(
        reason="closure_work", source_pointer=TAG_POINTER, reference_uri=None
    )


@pytest.mark.parametrize(("kind", "keyword"), ADDED_POSITIONS, ids=position_ids(ADDED_POSITIONS))
def test_closure_work_boundary_without_a_reference_is_exact(
    monkeypatch: pytest.MonkeyPatch, kind: str, keyword: str
) -> None:
    # Root (1 + 1 slot) + the child (1) = 3 units, no `$ref` at all.
    schemas = {"Root": at(kind, keyword, STRING)}
    monkeypatch.setattr(g, "_NESTED_CLOSURE_WORK", 3)
    complete = nested_of(run(schemas))
    monkeypatch.setattr(g, "_NESTED_CLOSURE_WORK", 2)
    cut = nested_of(run(schemas))

    assert complete is not None and complete.complete
    assert cut is not None and not cut.complete
    assert cut.stop == NestedResponseStop(
        reason="closure_work",
        source_pointer=f"{ROOT_POINTER}{suffix(kind, keyword)}",
        reference_uri=None,
    )


@pytest.mark.parametrize("keyword", ["patternProperties", "dependentSchemas", "$defs"])
def test_a_wide_added_map_is_charged_before_its_children_are_listed(
    monkeypatch: pytest.MonkeyPatch, keyword: str
) -> None:
    monkeypatch.setattr(g, "_NESTED_CLOSURE_WORK", 50)
    schemas = {"Root": {keyword: {f"p{i}": STRING for i in range(100)}}}

    nested = nested_of(run(schemas))

    assert nested is not None
    assert nested.stop == NestedResponseStop(
        reason="closure_work", source_pointer=ROOT_POINTER, reference_uri=None
    )


@pytest.mark.parametrize("keyword", ["patternProperties", "dependentSchemas", "$defs"])
@pytest.mark.parametrize(("limit", "complete"), [(7, True), (6, False)])
def test_added_map_work_is_exact_and_stops_at_the_last_sorted_name(
    monkeypatch: pytest.MonkeyPatch, keyword: str, limit: int, complete: bool
) -> None:
    # Root (1 + 3 slots) + three nodes (1 each) = 7 units.
    monkeypatch.setattr(g, "_NESTED_CLOSURE_WORK", limit)
    schemas = {"Root": {keyword: {"z": STRING, "x": STRING, "y": STRING}}}

    nested = nested_of(run(schemas))

    assert nested is not None and nested.complete is complete
    if not complete:
        assert nested.stop == NestedResponseStop(
            reason="closure_work",
            source_pointer=f"{ROOT_POINTER}/{keyword}/z",
            reference_uri=None,
        )


@pytest.mark.parametrize(("limit", "complete"), [(7, True), (6, False)])
def test_prefix_items_work_is_exact_and_stops_at_the_last_index(
    monkeypatch: pytest.MonkeyPatch, limit: int, complete: bool
) -> None:
    monkeypatch.setattr(g, "_NESTED_CLOSURE_WORK", limit)

    nested = nested_of(run({"Root": {"prefixItems": [STRING, STRING, STRING]}}))

    assert nested is not None and nested.complete is complete
    if not complete:
        assert nested.stop == NestedResponseStop(
            reason="closure_work", source_pointer=f"{ROOT_POINTER}/prefixItems/2", reference_uri=None
        )


def test_a_schema_without_the_new_keywords_costs_the_same_work_as_before(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The 8.42 boundary: Root (1 + 7 slots) + seven nodes (1 each) = 15 units.
    schemas = {
        "Root": {
            "properties": {"a": STRING},
            "items": STRING,
            "additionalProperties": STRING,
            "allOf": [STRING],
            "anyOf": [STRING],
            "oneOf": [STRING],
            "not": STRING,
        }
    }
    monkeypatch.setattr(g, "_NESTED_CLOSURE_WORK", 15)
    complete = nested_of(run(schemas))
    monkeypatch.setattr(g, "_NESTED_CLOSURE_WORK", 14)
    cut = nested_of(run(schemas))

    assert complete is not None and complete.complete
    assert cut is not None and not cut.complete
    assert cut.stop is not None and cut.stop.source_pointer == f"{ROOT_POINTER}/not"


def test_suite_work_counts_the_added_positions(monkeypatch: pytest.MonkeyPatch) -> None:
    schemas = {"Root": {"if": STRING}}  # 1 + 1 slot + 1 node = 3 units
    monkeypatch.setattr(g, "_NESTED_SUITE_WORK", 3)
    complete = nested_of(run(schemas))
    monkeypatch.setattr(g, "_NESTED_SUITE_WORK", 2)
    cut = nested_of(run(schemas))

    assert complete is not None and complete.complete
    assert cut is not None and not cut.complete
    assert cut.stop is not None and cut.stop.reason == "suite_work"


def test_unresolved_is_a_lower_bound_when_the_index_is_incomplete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    schemas = {"Root": {"properties": {"a": ref("Gone"), "b": ref("Gone2")}}}
    # Root (1 + 2 slots) + a: holder + failed lookup (2) + b: holder (1) = 6 units;
    # the lookup of `b` is refused, so one of the two failures is counted.
    monkeypatch.setattr(g, "_NESTED_CLOSURE_WORK", 6)
    cut = nested_of(run(schemas))
    monkeypatch.setattr(g, "_NESTED_CLOSURE_WORK", 7)
    complete = nested_of(run(schemas))

    assert cut is not None and not cut.complete and cut.unresolved == 1
    assert complete is not None and complete.complete and complete.unresolved == 2


# --- stop reasons and serialization are unchanged ---------------------------


def test_the_stop_reasons_are_unchanged() -> None:
    reasons = NestedResponseStop.model_fields["reason"].annotation
    assert get_args(reasons) == REASONS


def test_a_nested_index_with_the_new_positions_round_trips_through_json() -> None:
    schemas = {
        "Root": {
            "if": ref("Tag"),
            "$defs": {"d": ref("Tag")},
            "prefixItems": [ref("Gone")],
        },
        "Tag": STRING,
    }
    suite = run(schemas)

    again = GeneratedTestSuite.model_validate_json(suite.model_dump_json())

    assert again == suite
    assert nested_of(again) == nested_of(suite)
    assert nested_of(suite).unresolved == 1  # type: ignore[union-attr]


def test_the_added_positions_do_not_depend_on_document_key_order() -> None:
    keys = [keyword for _, keyword in ADDED_POSITIONS]
    forward = {"Root": {}, "Tag": STRING}
    backward = {"Root": {}, "Tag": STRING}
    for kind, keyword in ADDED_POSITIONS:
        forward["Root"].update(at(kind, keyword, ref("Tag"), "k"))
    for kind, keyword in reversed(ADDED_POSITIONS):
        backward["Root"].update(at(kind, keyword, ref("Tag"), "k"))
    assert list(forward["Root"]) != list(backward["Root"]) and len(keys) == len(forward["Root"])

    one, two = run(forward), run(backward)

    assert entries_of(one) == entries_of(two)
    assert nested_of(one) == nested_of(two)
    # The index is serialized identically; only the declared schema keeps document order.
    assert snapshots_of(one)[0].nested_references.model_dump_json() == (  # type: ignore[union-attr]
        snapshots_of(two)[0].nested_references.model_dump_json()  # type: ignore[union-attr]
    )
