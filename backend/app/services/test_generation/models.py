"""Strict output models produced by the deterministic test generator."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.services.openapi.models import (
    JsonValue,
    Schema,
    SecurityRequirement,
    Server,
)


class GeneratedModel(BaseModel):
    """Shared strict, frozen configuration for generated output values."""

    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)


class GeneratedParameterValue(GeneratedModel):
    """A logical parameter value with stable source provenance."""

    name: str
    location: Literal["path", "query", "header", "cookie"]
    value: JsonValue
    provenance: tuple[str, ...]


class GeneratedBody(GeneratedModel):
    """A present request body encoded for one declared media type."""

    media_type: str
    value: JsonValue


class NestedResponseReference(GeneratedModel):
    """One local `$ref` found inside a resolved response schema.

    Only an index entry: the nested reference stays unchanged in
    `ResolvedResponseSchema.resolved.raw` and no target schema is copied.
    """

    # JSON Pointer (RFC 6901) of the schema node that holds the `$ref`.
    source_pointer: str
    reference_uri: str
    # Every reference followed from `reference_uri` to the final target, in order.
    reference_chain: tuple[str, ...]
    # JSON Pointer of the declaration of the final, non-reference target.
    target_pointer: str
    # True when the final target is already being traversed (structural recursion).
    recursive: bool = False


class NestedResponseStop(GeneratedModel):
    """Why the nested-reference index of one snapshot is incomplete.

    `source_pointer` is the first schema node that was not processed and
    `reference_uri` the `$ref` of that node, if it has one. Both are left out
    when they did not fit the retained-metadata allowance; the reason is always kept.
    """

    reason: Literal["closure_work", "closure_size", "suite_work", "endpoint_size", "suite_size"]
    source_pointer: str | None = None
    reference_uri: str | None = None

    @model_validator(mode="after")
    def _uri_needs_pointer(self) -> NestedResponseStop:
        if self.reference_uri is not None and self.source_pointer is None:
            raise ValueError("reference_uri requires source_pointer")
        return self


class NestedResponseReferences(GeneratedModel):
    """The deterministic, bounded index of nested local references of one snapshot.

    `complete` is true exactly when `stop` is None. `unresolved` counts the
    schema nodes whose `$ref` was reached by the traversal and could not be
    resolved; it is independent of how many entries were retained.
    """

    references: tuple[NestedResponseReference, ...] = ()
    unresolved: int = Field(default=0, ge=0)
    complete: bool = True
    stop: NestedResponseStop | None = None

    @model_validator(mode="after")
    def _complete_matches_stop(self) -> NestedResponseReferences:
        if self.complete != (self.stop is None):
            raise ValueError("complete must be true exactly when stop is None")
        return self


class ResolvedResponseSchema(GeneratedModel):
    """A response or response header schema whose top-level local reference chain
    was followed.

    `resolved` is a detached copy of the final component schema; references
    nested inside it are not resolved and stay unchanged. `nested_references`
    indexes them: None means the nested references were not inspected (no
    metadata allowance was left); otherwise it is an object (see
    NestedResponseReferences). A None value is serialized as an explicit
    `null` (25 bytes in compact JSON); that cost is not part of any budget.
    A response header schema snapshot never indexes its nested references (Step
    8.44), so its `nested_references` is always None.
    """

    reference_chain: tuple[str, ...]
    # JSON Pointer of the declaration of the final, non-reference schema.
    pointer: str
    resolved: Schema
    nested_references: NestedResponseReferences | None = None


class ResponseHeaderExpectation(GeneratedModel):
    """A declared response header, kept as passive metadata.

    Only the fields listed here are retained. `style` and `explode` are kept
    only when declared; no default is applied and no serialization is implied.

    `header_schema` and `content_schemas` are always the schemas as declared,
    including any `$ref`. The two `resolved_*` fields (Step 8.44) are separate
    snapshots, present only for a schema whose top-level local `#/components/schemas/`
    reference chain was followed successfully; references nested inside a snapshot
    stay unresolved and are not indexed. They are declared last so that the order
    of the existing serialized fields is unchanged.
    """

    name: str
    reference_chain: tuple[str, ...] = ()
    description: str | None = None
    required: bool = False
    deprecated: bool = False
    header_schema: Schema | None = None
    # Media type to schema for a header declared with `content`.
    content_schemas: dict[str, Schema | None] | None = None
    style: str | None = None
    explode: bool | None = None
    extensions: dict[str, JsonValue] = Field(default_factory=dict)
    # Snapshot of `header_schema` when its top-level `$ref` chain was resolved.
    resolved_header_schema: ResolvedResponseSchema | None = None
    # Media type to snapshot of `content_schemas`, only for resolved references.
    resolved_content_schemas: dict[str, ResolvedResponseSchema] = Field(default_factory=dict)


class LinkRequestBody(GeneratedModel):
    """A declared Link Object `requestBody`, so that an explicit null is kept."""

    value: JsonValue


class ResponseLinkExpectation(GeneratedModel):
    """A declared response link, kept as passive metadata and never executed.

    Runtime expressions inside `parameters` and `request_body` stay literal.
    """

    name: str
    reference_chain: tuple[str, ...] = ()
    operation_id: str | None = None
    operation_ref: str | None = None
    description: str | None = None
    parameters: dict[str, JsonValue] = Field(default_factory=dict)
    request_body: LinkRequestBody | None = None
    server: Server | None = None
    extensions: dict[str, JsonValue] = Field(default_factory=dict)


class ResponseExpectation(GeneratedModel):
    """A declared response contract retained for later execution checks."""

    status_key: str
    media_types: tuple[str, ...]
    schemas_by_media_type: dict[str, Schema | None]
    response_reference_uri: str | None
    # Only media types whose top-level schema `$ref` chain was resolved.
    resolved_schemas_by_media_type: dict[str, ResolvedResponseSchema] = Field(
        default_factory=dict
    )
    headers: tuple[ResponseHeaderExpectation, ...] = ()
    links: tuple[ResponseLinkExpectation, ...] = ()


class GenerationDiagnostic(GeneratedModel):
    """A stable, contextual diagnostic produced during case generation."""

    code: str
    message: str
    endpoint_path: str | None
    endpoint_method: str | None
    source_pointer: str | None
    reference_uri: str | None


class GeneratedTestCase(GeneratedModel):
    """One declarative generated test case."""

    case_id: str
    category: str
    path: str
    method: str
    parameters: tuple[GeneratedParameterValue, ...]
    request_body: GeneratedBody | None
    security: tuple[SecurityRequirement, ...] | None
    response_expectations: tuple[ResponseExpectation, ...]
    provenance: tuple[str, ...]
    expected_outcome: Literal[
        "response_contract_unasserted", "request_rejection_status_unspecified"
    ] = (
        "response_contract_unasserted"
    )
    violated_constraint: str | None = None
    # JSON Pointer relative to the request body, for negative property cases.
    affected_property: str | None = None


class GeneratedTestSuite(GeneratedModel):
    """Generated cases and generation diagnostics for one API."""

    api_title: str
    api_version: str
    openapi_version: str
    cases: tuple[GeneratedTestCase, ...]
    diagnostics: tuple[GenerationDiagnostic, ...]
