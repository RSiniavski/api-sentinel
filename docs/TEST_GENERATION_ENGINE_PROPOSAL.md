# Phase 4 — Deterministic Test Generation Engine Proposal

**Status:** Original architecture proposal, kept as design rationale. The Deterministic Test Generation Engine is **partially implemented**: `generate_test_suite()` and its output models are in `backend/app/services/test_generation/`, covered by `tests/test_test_generation.py`. The current implementation status is maintained in `AGENTS.md` §12 and `docs/ROADMAP.md`.

**Status labels used in this document:** *Implemented* (verified in code and tests), *Partial* (implemented for a narrower subset than proposed), *Planned* (not implemented, still intended), *Unsupported* (not implemented; reported with a diagnostic or the endpoint is skipped). Text without a label is the original proposal.

## 1. Purpose and responsibilities

The Deterministic Test Generation Engine converts the existing normalized API representation into repeatable, declarative test cases. It should help find contract violations by deriving request inputs and response expectations from the OpenAPI model without AI, random behavior, or network access.

The engine owns:

- selecting operations and supported request media types from `NormalizationResult.api`;
- resolving supported local reference edges lazily against the existing component registries;
- producing deterministic valid and intentionally invalid input values for an explicitly supported schema subset;
- representing response expectations and unsupported-generation diagnostics;
- assigning stable ordering and identifiers to generated cases.

The engine does not parse JSON/YAML, revalidate the OpenAPI document, issue HTTP requests, choose credentials, schedule runs, inspect a live API, or claim that unsupported schema semantics have been tested. Execution and result collection remain a later, separate service. Server URLs and security scheme definitions are descriptive inputs, not permission to access a target or credentials.

## 2. Repository findings: current pipeline and actual state

The implemented pipeline is:

```text
JSON/YAML text
    -> parse_openapi_document(content, filename)
    -> validated source dictionary
    -> normalize_openapi_document(document)
    -> NormalizationResult(ApiModel, diagnostics)
    -> generate_test_suite(result)   [implemented, partial]
    -> declarative generated test cases
    -> future, separate execution engine
```

### Implemented capabilities

- The Parser accepts JSON and YAML, applies a 5 MiB input limit, rejects unsupported extensions and YAML aliases, uses a safe YAML loader, checks OpenAPI version syntax/support, rejects invalid/external `$ref` strings, and invokes `openapi-spec-validator` for specification validation. The supported version families are OpenAPI 3.0.x and 3.1.x.
- The API Model is implemented with strict, frozen Pydantic v2 models. `Schema.raw` preserves JSON-compatible schema objects, including unknown keywords, boolean schemas, compositions and references; construction detaches the input via deep copy. The model does not turn each schema keyword into a typed field.
- The Normalizer is implemented. It extracts API metadata, root servers and security, component registries, and endpoints. It retains references as edges, merges path and operation parameters by `(name, in)`, records override diagnostics, and preserves operation security and server scopes. It rejects unsupported Path Item `$ref` usage rather than resolving it.
- The Normalizer sorts dictionary-backed registries and endpoint paths/methods deterministically while preserving meaningful array order such as security alternatives, tags, and OAuth scopes.
- Existing tests cover parser behavior, API Model invariants and serialization, normalization of metadata/components/endpoints/parameters/security/servers, health endpoints, and the Generator (`tests/test_test_generation.py`: output models, positive baselines, negative cases, local reference resolution, generation budgets and diagnostics).
- The Generator is *partially implemented*: `generate_test_suite()` in `backend/app/services/test_generation/generator.py`, with output models in `models.py`. The status of each proposed feature is marked in the sections below.

### What the model already exposes to a generator

| Input area | Current representation | Generator implication |
|---|---|---|
| Operation | `Endpoint(path, method, operation_id, summary, description, tags, deprecated, ...)` | Method and exact path template are ready for case attribution. Endpoint order is deterministic. |
| Parameters | Ordered `Endpoint.parameters: tuple[ParameterEntry, ...]`; concrete parameters retain `name`, `location`, `required`, `schema` or `content`, `style`, `explode`, `allow_reserved`, examples and `source_scope`. | The generator has effective path/operation declarations. `ParameterReference` values must be looked up in `Components.parameters` before their schema or requiredness is known. |
| Request bodies | `Endpoint.request_body` is absent (`None`), a typed `RequestBody` with `required` and media-type map, or a `LocalReference`. | Omission, optional body and required body are distinguishable. A body reference needs lazy lookup. |
| Media types | `MediaType` preserves `schema`, `example`, named `examples`, `encoding`, and extensions. | Multiple declared types are available. Choosing an encoding and serializing it into HTTP bytes is not part of generation’s first stage. |
| Responses | `Endpoint.responses` maps string keys (`200`, `2XX`, `default`) to `Response` or `LocalReference`; response content maps media types to `MediaType`. | Status keys and response contracts can be retained as expectations; referenced responses need lookup. No observed response exists until execution. |
| Reusable schemas | `Components.schemas: dict[str, Schema]`; each schema holds raw JSON-compatible data. | The generator must interpret supported schema keywords from `Schema.raw` and follow references lazily. Unknown keywords are preserved but not thereby supported for generation. |
| Other components | Typed parameter/request-body/response/security-scheme registries, plus opaque JSON-compatible `Components.other`. | Only typed registries are generation inputs in the MVP. Opaque categories must not be mistaken for fully modeled semantics. |
| Authentication | `ApiModel.security` and `Endpoint.security` are `tuple[SecurityRequirement, ...] | None`; security schemes are typed definitions or references. | `None`, empty tuple and anonymous requirement are distinct. Requirements are alternatives; schemes inside one requirement are cumulative. Credentials are absent by design. |
| Servers | Root `ApiModel.servers`; path and operation declarations on Endpoint are separate optional tuples. | Scope and absent-vs-empty states are retained. Effective base URL selection belongs to target configuration/execution, not to generated test data. |
| Schema distinctions | Raw content retains `nullable`, null types, `required`, `readOnly`, `writeOnly`, enum/const, primitive constraints, and compositions without normalization. | Semantics are available as source information. There is no typed schema API; the Generator interprets a small keyword subset with private helpers in `generator.py` (`_check_schema`, `_matches`, `_select_value`; *Partial*, see §6). Dialect must be taken from `ApiModel.openapi_version`. |

### Documentation discrepancy

`docs/API_MODEL_CONTRACT.md` and the current implementation status are synchronized: the Normalizer is implemented and covered by endpoint-normalization tests. `docs/API_MODEL_NORMALIZER_PROPOSAL.md` is an earlier, pre-implementation design proposal; retain it as historical context, not as a description of current implementation. This proposal uses the source and tests as current evidence.

## 3. Proposed architecture and processing pipeline

Use a small pure service that consumes the already normalized model. No API route or execution dependency is needed.

```text
NormalizationResult
  ├─ validate generator preconditions and select endpoints
  ├─ build read-only indexes over typed component registries
  ├─ generate deterministic request candidates for supported operations
  ├─ attach effective security metadata and response expectations
  ├─ record unsupported constructs rather than silently approximating them
  └─ return ordered GeneratedTestSuite
```

Each stage should be deterministic and local. A generation policy/configuration may later select categories or limits, but the Basic Edition MVP should use explicit code defaults rather than random seeds or an extensible plugin system. The output should not contain a resolved target URL or secret.

### Reference strategy

Use the existing hybrid representation: component registries remain canonical, and endpoint/schema references remain edges. The engine builds lookup indexes once per generation call and follows a reference only when a case needs that data. Do not inline the entire schema graph into endpoints.

- Resolve only valid local references already accepted by `LocalReference` and supported by a documented pointer subset.
- For parameter aliases, follow `ParameterReference` entries through `Components.parameters` until a concrete `Parameter` is found. Keep the original endpoint entry and its scope as case provenance.
- For request body and response references, follow their typed component registries to a concrete model as needed.
- For schema references inside raw schema data, look up `Components.schemas`; retain `$ref` siblings according to the document dialect/context rather than replacing the schema object blindly.
- Track visited canonical reference URIs. A repeated URI is a cycle; report a generation diagnostic for that case and do not recurse indefinitely. Apply explicit maximum traversal depth and generated-value count limits.
- Do not fetch, resolve, or accept external references. Do not imply that the Parser validator never resolves local references internally; the generator’s policy applies after normalization.
- The Parser’s real-validator test documents that a valid-looking OpenAPI 3.1 `$anchor` reference is currently unsupported by the installed validator. The initial generator should support JSON Pointer component references and report anchors/other unsupported reference forms unless a separate end-to-end test establishes support.

**Implementation status (reference strategy):** *Implemented, partial.* The Generator follows references lazily, but it does not use a separate resolver or a prebuilt index. Private `_resolve_parameter`, `_resolve_request_body`, `_resolve_response` and `_follow_schema_reference` in `generator.py` look targets up directly in the component registries (schemas through a per-call context variable). Supported forms are only `#/components/parameters/<name>`, `#/components/requestBodies/<name>`, `#/components/responses/<name>`, `#/components/schemas/<name>` (schema references on the request side only, see below) and `#/components/securitySchemes/<name>` (scheme aliases reached from security requirements), with percent-decoding, `~0`/`~1` decoding and alias chains. Missing targets, cycles and other forms (external references, `$defs`, anchors) produce a diagnostic with the source pointer and reference URI, and no case is built from them. Schema nesting is limited by `schema_depth_limit` (32 levels). Only `description`, `title`, `summary` and `x-` keywords may sit next to a schema `$ref`; any other sibling gives `unsupported_schema_reference_siblings`. Each resolved reference hop is charged to the generation budgets (§5). Schema reference resolution is used for request-side generation only: parameter schemas, request body schemas and the properties reached from them (including the nested numeric, string-length and array-size cases). Response schemas are preserved as declared in `ResponseExpectation`; `$ref`s inside them are not resolved, recursively expanded or evaluated (*Planned*). Top-level response references (`#/components/responses/<name>`) are resolved.

This approach preserves recursion and source fidelity while allowing the generator to obtain effective parameter or body schemas locally. Full expansion would duplicate large graphs, complicate cycles, and risk changing JSON Schema composition and `$ref` sibling semantics.

## 4. Proposed input and output contracts

### Input

```python
def generate_test_suite(
    result: NormalizationResult,
) -> GeneratedTestSuite:
    """Generate deterministic, declarative test cases from a normalized API."""
```

`NormalizationResult` is the single input contract. The engine consumes `result.api`; existing `result.diagnostics` may be copied to a generation report or ignored by case generation, but must not be conflated with generation diagnostics. The engine must not re-parse or mutate the source document.

### Output

*Implemented* in `backend/app/services/test_generation/models.py`: a generator-owned output contract rather than added fields on `ApiModel`. The code block below is the original proposal; the differences from the implementation are listed after it.

```python
from typing import Literal

from app.services.openapi.models import JsonValue, Schema, SecurityRequirement


class GeneratedTestSuite:
    api_title: str
    api_version: str
    openapi_version: str
    cases: tuple[GeneratedTestCase, ...]
    diagnostics: tuple[GenerationDiagnostic, ...]

class GeneratedTestCase:
    case_id: str                 # stable from category + endpoint + variant
    category: str                # implemented values: "positive" or "negative"
    path: str
    method: str
    parameters: tuple[GeneratedParameterValue, ...]
    request_body: GeneratedBody | None
    security: tuple[SecurityRequirement, ...] | None
    response_expectations: tuple[ResponseExpectation, ...]
    provenance: tuple[str, ...]  # stable OpenAPI pointers/references for review
    # Implemented but not in the original proposal:
    expected_outcome: str        # "response_contract_unasserted" or "request_rejection_status_unspecified"
    violated_constraint: str | None
    affected_property: str | None  # JSON Pointer relative to the request body

class GeneratedParameterValue:
    name: str
    location: Literal["path", "query", "header", "cookie"]
    value: JsonValue
    provenance: tuple[str, ...]  # source JSON Pointer, then any reference URIs followed

class GeneratedBody:
    media_type: str
    value: JsonValue

class ResponseExpectation:
    status_key: str
    media_types: tuple[str, ...]
    schemas_by_media_type: dict[str, Schema | None]
    response_reference_uri: str | None
    resolved_schemas_by_media_type: dict[str, ResolvedResponseSchema]  # defaults to {}
    headers: tuple[ResponseHeaderExpectation, ...]                      # defaults to ()
    links: tuple[ResponseLinkExpectation, ...]                          # defaults to ()

class GenerationDiagnostic:
    code: str                    # stable machine-readable code
    message: str
    endpoint_path: str | None
    endpoint_method: str | None
    source_pointer: str | None
    reference_uri: str | None
```

The types above are implemented as strict, frozen Pydantic v2 models with `extra="forbid"` (`GeneratedTestSuite`, `GeneratedTestCase`, `GeneratedParameterValue`, `GeneratedBody`, `ResponseExpectation`, `ResolvedResponseSchema`, `ResponseHeaderExpectation`, `ResponseLinkExpectation`, `LinkRequestBody`, `GenerationDiagnostic`). They are exported from `app.services.test_generation` together with `generate_test_suite` and `build_case_id`. Differences from the proposal: `GeneratedTestCase` has three additional fields. `expected_outcome` is `response_contract_unasserted` for positive cases and `request_rejection_status_unspecified` for negative cases (negative cases do not assert an HTTP status). `violated_constraint` is `None` for positive cases; for negative cases it names the violated rule (for example `required_parameter`, `required_property`, `required_request_body`, `type`, or the violated schema keyword such as `minimum`, `enum` or `minItems`). `affected_property` is a JSON Pointer relative to the request body for property-level negative cases. `category` is only `positive` or `negative`; the kind of violation is in `violated_constraint` and is also part of the variant that feeds `case_id`. `case_id` is `case-` plus a SHA-256 digest of the length-prefixed category, path, method and variant. Keep request values JSON-compatible and represent parameter location separately; do not serialize query/header/path values into a URL in the generator.

`GeneratedParameterValue.provenance` contains stable source JSON Pointers and, for referenced declarations, the local reference URIs followed. The tuple order is deterministic and describes where a value came from without duplicating the original parameter model. A generator diagnostic carries a stable `code`, endpoint path/method when known, and the most specific source pointer/reference available; its message is explanatory rather than an identifier.

`GeneratedBody | None` distinguishes no body from a present body whose JSON value is `null`: `None` means the generated request has no body, while `GeneratedBody(media_type="application/json", value=None)` means an explicit JSON `null` body. The latter is a positive candidate only when the selected media/schema contract permits null.

`ResponseExpectation` preserves the declared status key and media-type/schema contract, not an assertion that a particular response will occur. `schemas_by_media_type` maps each response media type to its `Schema` when present, retaining raw schema keywords and nested reference edges; `None` means that media type declares no schema. `response_reference_uri` preserves a top-level response edge when the expectation came from a referenced Response Object. A later execution engine matches the observed status against exact, class (`2XX`), or `default` response definitions and evaluates the matching contract.

**Implementation status (`ResponseExpectation`):** *Implemented* for status keys (sorted as strings), media types, schemas as declared, `response_reference_uri` (the first reference followed), resolved top-level response schema references (`resolved_schemas_by_media_type`, only for media types whose reference chain was resolved), headers and links. The new fields have defaults, so existing constructors and serialized data stay valid. Response schema references, headers and links (Step 8.41.2): the top-level `#/components/schemas/` `$ref` chain of a response media-type schema is resolved into `ResponseExpectation.resolved_schemas_by_media_type` (reference chain, pointer of the final declaration and a detached copy of the target; nested references stay unresolved), while `schemas_by_media_type` keeps the declared schema unchanged. The same conservative `$ref` sibling policy applies to OpenAPI 3.0 and 3.1: only `description`, `title`, `summary` and `x-` siblings are accepted, and any other sibling is reported without a resolved snapshot. Response headers (inline or `#/components/headers/` references, `Content-Type` ignored) are kept as `ResponseHeaderExpectation` (description, required, deprecated, schema as declared, a single `content` media type schema, `style`/`explode` only when declared, and `x-` extensions) and response links (inline or `#/components/links/` references) as `ResponseLinkExpectation` (`operationId` or `operationRef`, description, parameters and `requestBody` with runtime expressions kept literal, `server`, and `x-` extensions), both sorted by name. A header must declare exactly one of `schema` or `content` (the content map holds one media type with only a `schema`), `style` must be `simple`, and a link must declare exactly one of `operationId` or `operationRef`; link targets are not resolved. Fields the output cannot retain (`example`, `examples`, `allowEmptyValue`, `allowReserved`, any unknown field, and extensions inside a header media type) are reported, not dropped. Link server and server variable objects are shape-checked (`default` string, `enum` array of strings), in OpenAPI 3.1 an `enum` must also be non-empty and contain `default` (OpenAPI 3.0 only recommends this, so it is not enforced), and a model validation error becomes a link diagnostic. A Reference Object `description` overrides the target's description for headers and links in OpenAPI 3.1 only (the outermost reference with a description wins); a `summary` has no effect because neither object has one, and OpenAPI 3.0 ignores Reference Object siblings. Links are passive metadata: nothing is evaluated or executed and no target operation is checked. An unusable schema reference, header or link gives `unsupported_response_schema_reference`, `unsupported_response_header` or `unsupported_response_link` at the most precise pointer, is left out of the resolved data, and does not skip the endpoint or the other response expectations; diagnostics are ordered by status, then media types, headers and links, and deduplicated per endpoint by code, pointer and reference URI. Each resolved hop is charged to the endpoint expansion budget, and an exhausted budget is never converted into these diagnostics.

The suite should preserve operation and variant order deterministically. `case_id` must be derived from stable input values and variant identifiers, never process hash values or random numbers. Duplicate `operationId` values must not collide; path plus method is the canonical endpoint identity.

## 5. Initial deterministic test categories for MVP

1. **Positive request contract cases:** one valid baseline for each supported operation and selected request media type, with required parameters/body fields populated.
2. **Required parameter cases:** omit one required query/header/cookie parameter at a time. Path parameters cannot be omitted from a concrete request template; a missing path placeholder is instead a generation error/diagnostic.
3. **Required request body/property cases:** omit a required body entirely when applicable; for object payloads, omit one required writable property at a time.
4. **Primitive type cases:** where schema shape is directly supported, generate one deterministic wrong-type value for string, number, integer, boolean, array, and object constraints. `null` is not “wrong type” if allowed by dialect/schema.
5. **Enum/const cases:** generate valid enum/const examples and a deterministic out-of-set value when it can be chosen without collision with allowed values.
6. **Boundary cases:** minimum and maximum plus adjacent invalid values for supported numeric and length/item-count limits. Avoid duplicate cases when bounds coincide or types cannot represent an adjacent value. *Partial:* the Generator creates only invalid boundary violations (a value just outside a limit: `minimum`/`maximum` and exclusive bounds, `minLength`/`maxLength`, `minItems - 1` / `maxItems + 1`). Valid boundary-edge cases (at or just inside a limit) are *Implemented* separately as positive cases (see the category status below) for numeric bounds and string lengths only.
7. **Response contract expectations:** preserve every response status key and media-type/schema expectation in each case’s expected-contract metadata. Generating a request does not imply that all response alternatives can be forced. *Implemented*, without response headers and links (not implemented).

**Implementation status (categories):**

1. Positive cases: *Partial.* One baseline for each eligible operation whose positive inputs are supported, followed by one additional positive case without the body when the operation declares a supported optional request body (see §7), and, after all negative cases, by valid boundary-edge positive cases for numeric bounds and string lengths (variants `numeric-valid-edge:…` and `string-valid-edge:…`, provenance ending in `valid_boundary_edge:<constraint>:<property pointer>`; `valid_boundary_no_safe_candidate` for a numeric edge without a safe value; details in `AGENTS.md` §12); only `application/json` request bodies and direct primitive parameter schemas are supported.
2. Required parameter cases: *Implemented* (one omission case per required query/header/cookie parameter, including referenced parameters). A missing path placeholder gives `missing_path_parameter` and no case.
3. Required body/property cases: *Implemented* for a required request body and for required writable object properties. An optional request body gets no negative omission case; instead the generator adds a positive case without the body (variant `request-body-omitted`) after the baseline, and an unsupported optional body is reported while the endpoint keeps a baseline without a body.
4. Primitive type cases: *Implemented* (`violated_constraint` is `type`).
5. Enum/const cases: *Implemented*.
6. Boundary cases: *Partial* (invalid violations, plus the valid numeric and string edge cases of item 1): numeric bounds, string length and array size (`minItems`/`maxItems`), plus `uniqueItems` duplicates (one case with an array of equal independent copies of one valid item; no distinct item values are generated). Array cases cover a root-level request body array and array properties of request body objects, either present in the positive body or optional, writable (not `readOnly`) and absent from it while their parent object is present; arrays inside element 0 of a present array (objects and nested arrays) are covered; arrays below absent optional parent objects are covered by creating the parent in the negative body only (a parent with `const`/`enum` is blocked with `array_bound_no_safe_candidate`); arrays below the items of present empty arrays (including a root body `[]`) are covered by creating one element in the negative body only, and in every phase `const`/`enum` along the visited schema lineage are checked against the final negative body (a literal that accepts that body does not block the case; a literal on an object root or object ancestor gives `negative_case_ancestor_literal_conflict`, a literal on an array schema or an `items` schema keeps `array_bound_no_safe_candidate`). The same final-body check on the root and strict ancestors applies to the required property, wrong type, enum/const, string length and numeric boundary cases; a blocked candidate is not generated, does not consume a case budget and is reported with `negative_case_ancestor_literal_conflict` (details in `AGENTS.md` and `docs/ROADMAP.md`). Array elements other than index 0, more than one inserted element, and synthesis of absent optional parents constrained by `const`/`enum` are not implemented; they are documented known limitations (see `AGENTS.md` §12 and `docs/ROADMAP.md`), not part of the implemented behavior described here.
7. Response expectations: *Partial* (top-level response schema references, headers and links are retained; nested references, header schema references and `$defs`/anchors are not resolved).

For the MVP, one baseline and a bounded, explicit set of negative variants are preferable to a Cartesian product of every parameter, property, enum value, auth alternative, body media type and boundary. A documented cap prevents combinatorial growth. Any cap is deterministic, with a stable truncation diagnostic.

**Implementation status (limits):** *Implemented* as private constants in `generator.py`, counting work only (no time or memory limits): 10,000 resolved `$ref` expansions per endpoint and 100,000 per suite; 1,000 cases per endpoint and 50,000 per suite; 100 diagnostics per endpoint and 5,000 per suite; pattern budgets (2,000 evaluations and 500,000 work units per endpoint, 20,000 and 4,000,000 per suite); and validation budgets for the valid-edge steps (600,000 validation work units per endpoint and 4,800,000 per suite; one unit is one entry into `_matches` or `_check_schema`). Each generation step is all-or-nothing: when an expansion, case, pattern or validation budget is exhausted, the running step is dropped as a whole (none of its cases are kept, and they are not counted), and processing stops according to the budget scope: the rest of the endpoint for an endpoint budget, all remaining endpoints for a suite budget. The stop is reported with `generation_expansion_budget_exceeded`, `generation_case_budget_exceeded`, `generation_pattern_budget_exceeded` or `generation_validation_budget_exceeded` (spent pattern evaluations and validation units are not refunded; see `AGENTS.md` §12). A step is never truncated partially. Diagnostics above the endpoint or suite limit are replaced by one `generation_diagnostic_budget_exceeded` summary. An unsupported schema in one negative step is reported and the later negative steps still run; a failing positive baseline skips the endpoint.

## 6. Rules for deterministic valid and invalid data

### Determinism

- Use fixed, documented baseline values (for example a fixed string, integer, boolean, array, and object) and canonical ordering of schema properties and component maps.
- Preserve declared array order where OpenAPI gives it meaning: enum order, composition branch order, security alternatives, and scope tuples.
- Do not depend on Python’s randomized hash ordering, wall-clock time, UUID generation, environment variables, network responses, or random libraries.
- Use the following candidate precedence for a positive baseline, stopping at the first candidate that passes the supported schema-subset checks: (1) schema `const`; (2) schema `enum` values in declaration order; (3) a contextual example, if present; (4) schema `example`, then schema `examples` in array order; (5) schema `default`; (6) a canonical constructed fallback. `const` and `enum` jointly constrain eligibility: a `const` candidate must also satisfy `enum`, and every enumerated candidate must equal `const` when one is declared. A conflicting example/default is skipped.
- For a Parameter, contextual examples are ordered as parameter-level `example`, then parameter-level `examples` by sorted example name. For a request/response Media Type, use media-level `example`, then named media `examples` by sorted name. When the candidate source is an Example Object, use its `value`; a reference must first be resolved locally under the reference policy. A candidate with no directly available value is skipped with a diagnostic if no later candidate succeeds. Treat an explicit JSON `null` as a candidate only when source presence is distinguishable from absence.
- **Implementation status (example candidates):** *Implemented in code, partial (Example Object references and `externalValue` are unsupported).* Parameter and Media Type examples are collected in the order above (`example`, then named `examples` by sorted name, using the Example Object `value`) ahead of schema `example`, `examples` and `default`, and a candidate that does not satisfy the supported schema subset is skipped. An unsupported or unusable individual example, for both Parameters and request Media Types, is skipped: an Example *reference* (`unsupported_example_reference`) or an inline Example Object without a usable `value` (`unsupported_example_value`), such as one with only `externalValue`. Candidate processing continues in the same deterministic order, and later valid examples, schema `example`/`examples`/`default` and the existing fixed fallbacks remain eligible. A skipped example produces no diagnostic when another candidate succeeds. If no candidate can be selected, the positive generation step fails as before and the diagnostic of the first unusable example (smallest sorted example name) is reported; without an unusable example the existing `no_positive_schema_value` diagnostic is kept. Local Example Object `$ref` resolution and `externalValue` retrieval remain unsupported, and no network request is made to obtain example values. *Test coverage:* these behaviors are asserted by dedicated tests.
- If both a Parameter and its schema provide candidates, apply the Parameter candidates before schema `example`/`examples`/`default`, but after the schema’s `const`/`enum` restrictions. If both a Media Type and its schema provide candidates, apply Media Type candidates at the same contextual-example position. Do not merge candidate sets implicitly.
- Validate every selected candidate against all constraints in the supported schema subset before using it as a positive value. Examples and defaults are annotations and are not presumed valid. If an unevaluated assertion keyword could change validity, do not label the candidate schema-valid; emit an unsupported-schema diagnostic or generate only a clearly scoped case.
- For invalid cases, alter exactly one property/constraint from a valid baseline where possible, so the intended failure is attributable.

**Current presence limitation:** `Parameter.example` and `MediaType.example` are typed as `JsonValue | None`, and the API Model contract expects field-set information to distinguish absent from explicit JSON `null`. However, the current Normalizer passes `source.get("example")` for both absent and present fields, so both arrive as explicitly set `None`. Before the generator relies on this distinction, the Normalizer must preserve source presence (for example, pass the field only when the key exists) or the contract must choose a different representation. Until then, treat these `None` values as absent; explicit-null candidates remain available in raw `Schema` and named Example Object `value` fields where their presence can be preserved.

### MVP-supported schema subset

Begin with boolean schemas and direct primitive/object/array schemas where the relevant keywords are understood: `type`, `properties`, `required`, `items`, `enum`, `const`, numeric bounds and `multipleOf`, string `minLength`/`maxLength`, array `minItems`/`maxItems`, `uniqueItems`, and direction-specific `readOnly`/`writeOnly`. Preserve but do not claim generation support for all other keywords.

**Implementation status (supported subset):** *Implemented, partial.* The Generator accepts `type`, `nullable` (OpenAPI 3.0 only), `enum`, `const`, `example`, `examples`, `default`, `minimum`, `maximum`, `exclusiveMinimum`, `exclusiveMaximum`, `multipleOf`, `minLength`, `maxLength`, `minItems`, `maxItems`, `uniqueItems`, `properties`, `required`, `items`, `additionalProperties` (see below), `readOnly`, `writeOnly` (accepted and type-checked as a boolean only; no response-side semantics), `title`, `description`, `deprecated`, the annotation objects `xml` and `externalDocs` (see below) and `x-` keywords. Any other keyword gives `unsupported_schema_keyword` at its pointer, and `allOf`/`oneOf`/`anyOf`/`not` give `unsupported_schema_composition`. Boolean schemas follow the document version (not accepted for 3.0; `true` accepts any value and `false` has no positive value). Parameters accept direct primitive schemas only.

- Treat `required` as belonging to the containing object, not as a property constraint. Required fields need deterministic values recursively.
- Keep optional properties omitted in the baseline unless selected for an optional-property variant.
- Unsupported keywords in omitted locations. *Status: implemented (Phase 4, Step 1/8).* Composition and `contains` inside optional properties, `items` without a required minimum, and the `additionalProperties` schema are reported with the existing unsupported-schema codes, a keyword pointer and a message saying no case covers the location. Local `$ref` is followed without spending the expansion budget, under a separate limit of 10,000 resolved references per scan (each distinct reference is resolved once); when it is reached, `omitted_schema_scan_incomplete` states that the scan was partial; request `readOnly` properties are skipped; each (code, pointer) is reported once per endpoint, after the negative steps. Baseline generation is unchanged.
- Contradictory constraints versus generator limits. *Status: implemented (Phase 4, Step 1/8).* `contradictory_schema_constraints` means no value can satisfy the schema; `schema_generation_limit_exceeded` means a valid schema needs more than 100 characters or items; `numeric_value_too_large` means an integer keyword of more than 4,300 decimal digits (exactly 4,300 is accepted). Checks apply only to a schema with one non-null `type`; optional properties are not checked for contradictions.
- `additionalProperties` (request schemas). *Status: implemented, partial.* It is accepted as a boolean or a schema object (anything else gives `unsupported_schema_form` at `/additionalProperties`) and is enforced only when a candidate value (an example, `default`, `enum` or `const` member) is validated: `false` rejects undeclared properties, `true` or an absent keyword accepts them, and a schema object (including a local `$ref`) must be satisfied by every undeclared property value, recursively. The schema is inspected only when a candidate has undeclared properties. If it is unsupported or unresolvable, only the candidate being validated is rejected, without a diagnostic of its own, wherever object candidates are validated (positive selection, distinct array items, array bound candidates); the usual diagnostic follows when no other candidate remains, and budget exhaustion is not suppressed. Existing candidate values may contain undeclared properties if they satisfy `additionalProperties`; values the Generator synthesizes itself contain declared properties only, with no invented map keys (a required map property is `{}`). A required name without a property schema is still generated as `null` with `required_property_schema_missing`, unless `additionalProperties` is `false` or a schema that rejects `null`, which leaves no positive value (`no_positive_schema_value`, endpoint skipped). No negative cases target additional properties; `patternProperties`, `minProperties` and `maxProperties` stay unsupported.
- For `readOnly: true`, do not generate that property in request bodies; for `writeOnly: true`, do not expect it in response schemas. Apply requiredness with the OpenAPI direction rules and report cases where the model’s raw schema lacks enough context for a safe interpretation. *Status:* the `readOnly` request-body rule is *implemented* (read-only properties are not generated and get no negative cases). The `writeOnly` response rule is *not implemented*: response schemas are kept as declared and are not evaluated, and `writeOnly` is only type-checked.
- Respect OpenAPI version: in 3.0, interpret `nullable: true` in its allowed `type` context; in 3.1, recognize `type: ["…", "null"]` or composition permitting null. Do not equate the source forms or erase dialect. *Status: implemented.* `nullable` is accepted only for 3.0; a `nullable` keyword in 3.1, or a `null` type in 3.0, is unsupported. Only one non-null type per `type` list is supported.
- `xml` and `externalDocs` (annotation objects). *Status: implemented.* They are checked for form and never change a generated value. Allowed fields: `xml`: `name`, `namespace`, `prefix`, `attribute`, `wrapped`; `externalDocs`: `url`, `description`; `x-` extensions are allowed inside both objects. `xml.wrapped` needs `type: array` on the same schema (a 3.1 type list that includes `array` counts), `xml.namespace` must be an absolute URI, and `externalDocs.url` an absolute URL or a relative URI reference (RFC 3986 syntax: ASCII only, port at most 65535). Beside `$ref` they give `unsupported_schema_reference_siblings` at the annotation field. An unknown field or wrong field type gives `unsupported_schema_form` at that field pointer; an empty or malformed URI in `xml.namespace` or `externalDocs.url` gives it at the URI field pointer; a missing `externalDocs.url` gives it at the `externalDocs` object pointer; `xml.wrapped` on a schema that is not an array gives it at the `xml.wrapped` pointer. The Generator checks them itself (an exception to not revalidating the document) because `openapi-spec-validator` enforces no URI formats in either version, checks `xml`/`externalDocs` structure differently in OpenAPI 3.0 (checked) and 3.1 (not checked), and does not check where `wrapped` is used. An unknown field, a wrong field type or a missing `externalDocs.url` therefore already fails in the Parser for 3.0, so that Generator diagnostic is reachable only in 3.1; details in `AGENTS.md` §12.
- Preserve `format`, `pattern`, and all unknown keywords. The initial generator should only produce format/pattern cases for a small declared deterministic support table. Unsupported formats or regex patterns receive diagnostics rather than guessed values. Regex validity checking should not be invented from string generation alone. *Status:* *Implemented, partial.* `format` has a closed support table (`int32`, `int64`, `float`, `double`, `date`, `date-time`, `uuid`, `email`), each tied to one schema type (a mismatch or a non-string `format` gives `unsupported_schema_form` at `/format`; other format strings keep `unsupported_schema_keyword`). `format: password` is additionally accepted as a string-only annotation: it changes no value and creates no case, and the same mismatch rule applies. `_matches` enforces the formats: inclusive integer ranges, finite `float` within 3.4028234663852886e38 (binary32 representability is not checked), finite `double`, a real `YYYY-MM-DD` date, a restricted RFC 3339 date-time profile (offset required, `T`/`Z` in either case, fractional seconds allowed, no leap seconds, no year 0000), canonical UUID text (version and variant bits not checked) and a restricted ASCII email profile (dotted ASCII domain labels of letters, digits and inner hyphens, a numeric last label such as `127.0.0.1` accepted, bracketed IP literals rejected; not full RFC validation). Positive generation keeps the candidate order and adds fixed string fallbacks; invalid enum, const, example and default values are rejected. The integer and float ranges are implicit numeric constraints, so a numeric boundary case that would also leave the format range is skipped. Wrong-format negative cases are *not implemented*, and string-length or enum-violation cases that cannot be built as valid formatted strings are skipped with their existing diagnostics. `pattern` is supported as a bounded subset (next item).
- `pattern` (string schemas). *Status: implemented, bounded subset.* A pattern only validates candidate values that already exist (an example, `default`, `enum` or `const` member, a fixed fallback, a boundary candidate, an array item); no value is ever synthesized from a pattern, and no negative case targets a pattern violation. It is enforced for string candidates only, in the same places as the other schema constraints, including local `$ref` schemas, array items and together with `format`. The Generator checks the subset itself, because Parser validation does not guarantee Generator support. In the end-to-end tests (real JSON and YAML through the Parser, OpenAPI 3.0.3 and 3.1.1) the Parser accepted `(?i)a`, `a{,3}`, `(unclosed`, `\p{L}+` and `(?<n>a)` alike, so the Parser must not be assumed to reject invalid or non-ECMA patterns. Every pattern the Generator does not support gets `unsupported_schema_keyword`. Supported: an optional leading `^` and trailing `$` (anywhere else they are rejected), literal printable ASCII characters other than `\ ^ $ . * + ? ( ) [ ] { } |`, the escapes `\d` and `\w` (ASCII only), a backslash before one of `\ ^ $ . * + ? ( ) [ ] { } | /`, non-negated character classes (single characters, `\d`, `\w`, escaped syntax characters and ranges such as `a-z`), and the quantifiers `*`, `+`, `?`, `{n}`, `{n,}` and `{n,m}` on one atom each. Inside a character class: no negation (`[^`) and no empty class. Each item is one printable ASCII character other than `\ [ ] ^ - & | ~` (all other printable characters, including `. * + ? ( ) { } $`, are literal), or `\d`, `\w`, or a backslash plus one of `\ ^ $ . * + ? ( ) [ ] { } | /`; that is how `[`, `]`, `^`, `|` and `\` are written literally. An unescaped `-` is literal only as the first or last item (`[-a]`, `[a-]`; never doubled or between items). `\-` is a literal hyphen that works as a single item but not as a range end. A range is two single characters (not `\d`, `\w` or `\-`) in ascending order, such as `a-z`. Outside a class, `]` and `}` must be escaped (`\]`, `\}`), and `\-` is unsupported (write `-` plainly). Everything else is unsupported, for example groups, alternation, `.`, negated classes, lookarounds, backreferences, inline flags, named groups, `\p{..}`, `\b`, `\n`, non-ASCII or control characters, `{,m}`, lazy or stacked quantifiers, and quantifiers without an atom. A non-string `pattern` gives `unsupported_schema_form`; an unsupported pattern gives `unsupported_schema_keyword` at `<schema>/pattern`, with the usual consequences for the property, parameter or endpoint. Limits: a pattern has at most 128 characters; quantifier bounds are at most 128; a pattern has at most 2 variable-width terms (`*`, `+`, `?`, `{n,}`, `{n,m}` with n < m) if it starts with `^` and at most 1 otherwise (fixed `{n}` terms do not count); a candidate longer than 128 code points is rejected without evaluation. Semantics: the pattern is compiled with Python `re` and `re.ASCII`; a leading `^` becomes `\A` and a trailing `$` becomes `\Z` (so `$` does not match before a trailing newline), and an unanchored pattern uses search semantics. An empty pattern matches every candidate within the length limit. Evaluation budget: each distinct (pattern, candidate) pair is evaluated and charged once per generation run (the results are memoized on the run's budget; nothing is cached across runs), before the pattern is compiled or searched. A pair is charged one evaluation and a deterministic work estimate that depends only on the two lengths: with `m` pattern characters and `n` candidate characters, `32 + ceil(m / 2)` for compilation plus `ceil((n + 1)^2 * (m + 32) / 512)` for the search (for example 35 for `^a$` against `a`, and 5,297 for 128 against 128 characters). The cost model is deterministic and depends only on the two lengths; no timing is used at run time. Its calibration is empirical: it follows the measured worst-case growth of Python `re` for this subset (roughly quadratic in the candidate length). The measurements were taken on CPython 3.13 on one development machine; for the slowest patterns found, a cold compile plus a failed search took about 0.1 to 0.4 of the estimate (median and 95th percentile of repeated runs), and no wider benchmark measurement was above about 0.65, with work units being deterministic accounting units of a nominal microsecond scale (not a conversion to execution time), and the first call in a fresh process costs relatively more for very small pairs. These ratios are not a proven upper bound, and the work-unit budget is not a hard wall-clock execution-time guarantee: other Python versions, CPUs or loads can differ. The limits are 2,000 evaluations and 500,000 work units per endpoint, and 20,000 evaluations and 4,000,000 work units per suite. Exhausting any of them drops the running step as a whole and stops the endpoint or suite with `generation_pattern_budget_exceeded`; the message names the exhausted unit (pattern evaluations or pattern work units), and the work of a dropped step is not refunded. Compiled patterns are not cached by the Generator beyond Python's own `re` cache. Pattern scanning is a pure function behind a bounded cache (256 entries) that affects speed only.
- Validate generated candidates against only the explicitly implemented subset. Do not add a second complete JSON Schema/OpenAPI validator under the guise of generation.
- Do not flatten `allOf`, `oneOf`, `anyOf`, or `not`. Until a dialect-aware composition evaluator is implemented and tested, report composed schemas as unsupported for body-value generation (or support only a separately specified safe subset). In particular, `oneOf` requires proving exactly one branch matches; choosing an arbitrary branch is insufficient. *Status: unsupported* (`unsupported_schema_composition`, no cases).

## 7. Required and optional inputs

### Parameters

Use the effective ordered `Endpoint.parameters` list. For a `ParameterReference`, resolve a concrete component parameter only on demand; preserve the reference URI and `source_scope` in provenance. References are already considered during normalization’s `(name, in)` merging, but their schemas and requiredness are not copied onto the endpoint model.

- `path` parameters are required by OpenAPI. Extract each `{name}` path template placeholder and require a matching effective parameter; report an unsupported/malformed operation if it is absent. Do not silently leave braces in a generated path value.
- Required query/header/cookie parameters are present in positive cases. Optional ones are omitted by default; optional-included variants can be deferred to avoid case explosion. *Implemented:* an optional parameter with an unsupported schema is omitted and reported with the `optional_parameter_unsupported_schema` diagnostic, and the endpoint is still generated; a required parameter with an unsupported schema, or an unresolved Parameter Object reference, still skips the endpoint. *Implemented:* header parameters named `Accept`, `Content-Type` or `Authorization` (case-insensitive) are ignored per the OpenAPI specification, with the `reserved_header_parameter_ignored` diagnostic, no generated header and no omission case.
- Negative required-parameter cases omit one required non-path parameter at a time. For path parameters, a future request serializer may represent missing/invalid path substitution as a dedicated invalid-request case, but the MVP should not emit an invalid URL string accidentally.
- Preserve `style`, `explode`, `allow_reserved`, and the distinction between schema-based and content-based parameters. The output initially stores logical parameter values; wire serialization is an execution/serialization layer responsibility. Restrict generation to styles whose rules have dedicated tests and issue diagnostics for unsupported serialization combinations. *Status:* storing logical values only is *implemented*. `style`, `explode` and `allow_reserved` are not inspected, and diagnostics for unsupported serialization combinations are *not implemented*. Only direct primitive parameter schemas are accepted, so no complex serialization is generated; a required or path parameter with `content` or a non-primitive schema gives `unsupported_parameter_schema` and the endpoint is skipped, while an optional parameter with `content`, no schema or an unsupported schema is omitted and reported with `optional_parameter_unsupported_schema` and the endpoint is still generated.

### Request bodies

- `request_body is None`: no request-body declaration. *Status: implemented:* one positive baseline without a body and no body-related case or diagnostic.
- `required=False` (also when `required` is omitted, which OpenAPI defaults to false; for a referenced body `required` is read from the resolved target): a body is declared but may be omitted. *Status: implemented:* for a supported body the baseline keeps the generated body (its case ID and payload are unchanged) and one additional positive case with variant `request-body-omitted` and `request_body=None` follows it directly, before all negative cases; it copies the baseline's parameters, security and response expectations, and no negative omission case is generated for an optional body. An optional body that raises an unsupported-operation diagnostic (schema, media type, encoding, or reference) no longer skips the endpoint: the baseline is generated without a body, the original diagnostic is kept, and no `request-body-omitted` case is added. An unresolved or cyclic request-body reference is handled through the optional-body fallback: the endpoint retains a body-less positive baseline and the original diagnostic. This does not establish the actual `required` value of the referenced Request Body. An exhausted expansion or pattern budget is never converted into such a diagnostic.
- `required=True`: the positive request includes a body value for one supported declared media type; missing-body negative cases can be generated. *Status: implemented:* the baseline with the body plus one negative omission case (`required-request-body`, `request_body=None`). A required body that cannot be generated still skips the endpoint.
- Preserve all declared media types. Generate one bounded baseline per selected supported media type rather than silently choosing JSON. Opaque multipart, form, XML, and binary encodings remain unsupported until their serialization rules are implemented. *Status: partial.* One declared request media type is selected per body: plain `application/json`, otherwise `application/json; charset=utf-8` (case-insensitive, spaces and tabs around `;` and `=` ignored, quoted `utf-8` accepted, no other parameter or charset), using that declaration's own schema; `GeneratedBody.media_type` is the declared key. Every other declaration of the body is reported with `request_media_type_ignored` and does not skip the endpoint. Several keys of the winning priority give `ambiguous_request_media_type` and nothing is selected. With no supported key, `unsupported_request_media_type` applies: a required body skips the endpoint and an optional body keeps a body-less baseline. Media Type `encoding` on the selected declaration gives `unsupported_request_encoding`. All other media types (`+json`, XML, form, multipart, wildcards) are *unsupported*, and cases are generated for the selected declaration only; details in `AGENTS.md` §12.
- Follow a local Request Body component reference on demand with cycle detection. A missing target, unsupported chain or cycle yields an explicit diagnostic. For an unsupported request-body reference, the optional-body fallback retains the endpoint with a body-less positive baseline; this does not establish the referenced body's actual `required` value. *Status: implemented* (`unsupported_request_body_reference`, alias chains included).
- In a JSON body, generate required writable properties, omit optional fields in the baseline, and create one-property omission variants where supported.

## 8. Response expectations

The generation engine has no observed response and must not claim that it has tested a response. It should attach the operation’s declared response contract to each request case or produce separately addressable response-contract cases.

- Keep status keys as strings. At execution time, match an exact status first, then the corresponding `NXX` range, then `default`.
- Preserve every response definition, media type, schema edge, headers, links, and response references in output/provenance where modeled. *Status: partial.* Status keys, media types, schemas as declared, the top-level response reference URI, resolved top-level schema references, response headers and response links are kept (see the implementation status in §5). Nested schema references and header schema references stay as declared.
- For a local response reference, follow `Components.responses` lazily, with the same cycle/missing-target policy. Do not expand unrelated responses. *Status: implemented* (alias chains included; each resolved hop is charged to the expansion budget). A response reference that is missing, cyclic or outside `#/components/responses/` gives `unsupported_response_reference` and skips the entire endpoint (no positive or negative case for it); other endpoints are unaffected.
- Response schema validation is a future execution assertion. The generator may define expected structural constraints now, but it cannot confirm a live response without execution.
- Preserve the difference between a concrete response with no content and a response reference that has not yet been inspected.

## 9. Security and server handling

The model preserves security meaning but contains no credentials. Resolve effective requirements as follows: operation `security is None` inherits root `ApiModel.security`; an explicit operation `()` disables inherited requirements; an empty requirement object represents an anonymous alternative; different requirement objects are OR alternatives and schemes within one object are jointly required. A missing global declaration means no declared security requirement. The generated case should carry scheme names/scopes only. Actual tokens, passwords, certificates and API keys are supplied later by an execution configuration outside the suite/model.

For security scheme references, follow `Components.security_schemes` only to inspect the declared mechanism. If unresolved or cyclic, report it. Do not fabricate a credential or claim authentication was exercised without execution credentials. *Status:* *Implemented, partial.* For every scheme named by the effective requirements the Generator looks the name up in `Components.security_schemes`, follows `#/components/securitySchemes/<name>` alias chains (cycle detection, one expansion budget unit per hop) and checks the concrete type (`apiKey`, `http`, `oauth2`, `openIdConnect`; `mutualTLS` only for OpenAPI 3.1). A missing name or an invalid, missing or cyclic reference gives `unsupported_security_scheme_reference`; an unsupported type gives `unsupported_security_scheme`. All failures of the endpoint are reported together, in requirement order and then sorted name order (identical pointer and reference URI once), and the whole endpoint is skipped (no alternative is dropped). An exhausted expansion budget is not such a failure and keeps its own `generation_expansion_budget_exceeded` diagnostic. Anonymous requirements and an explicitly empty `security` look nothing up. Type-specific required fields (`apiKey` `name` and `in`, `http` `scheme`, `oauth2` `flows`, `openIdConnect` `openIdConnectUrl`) and the OpenAPI 3.1-only `mutualTLS` type are validated by the OpenAPI Parser through `openapi-spec-validator`, covered by real-validator tests in `tests/test_openapi_parser.py`; the Generator intentionally does not repeat those checks, and its responsibility is reference resolution, supported scheme type validation and OAuth2 scope validation. OAuth2 scopes are validated against the union of the scopes of all declared flows (a requirement names no flow); an undeclared scope gives `unsupported_security_scope` at the scope item and skips the endpoint, and missing or malformed flow metadata of a resolved `oauth2` scheme fails closed with `unsupported_security_scheme`. Scopes of other scheme types are not validated. Cases still carry only the effective requirements (names and scopes): resolved scheme metadata is used for validation only and is not stored in cases. Effective requirement inheritance is *implemented*.

Root, Path Item and Operation server declarations remain separate in `ApiModel`/`Endpoint`. Generation should not turn spec server URLs into network targets. Selecting a configured base URL, applying server-variable values, environment overrides, SSRF protection and request allowlists belong to execution/configuration. Explicitly empty and absent server tuples must remain distinguishable until the target policy is applied.

## 10. Unsupported OpenAPI features and explicit boundaries

Initial implementation should explicitly report or skip with a diagnostic, never silently approximate:

- external references, JSON Schema `$dynamicRef`/`$dynamicAnchor`, unsupported anchors, unresolved local references and reference cycles;
- `allOf`, `oneOf`, `anyOf`, `not`, or nested composition forms until matching and value construction preserve their actual semantics;
- unsupported custom JSON Schema dialects/vocabularies and unknown keywords for which no generation rule exists;
- `pattern` values outside the supported subset, and `format` values outside the supported set, without a tested deterministic generator/validator rule;
- multipart, form-urlencoded, XML, binary, streaming, file upload and complex `encoding` serialization;
- unsupported parameter `style`/`explode` combinations;
- callbacks, webhooks, links as executable flows, and `Components.other` categories as generation instructions;
- server selection and variable substitution, target credentials, cookies managed by an auth session, and live network behavior;
- stateful workflows, cross-operation data dependencies, retries, load/performance tests, fuzzing, property-based random exploration and AI-derived cases.

Boolean schemas are represented by the model and may be handled directly: `true` permits any JSON value (still subject to limits); `false` has no positive value and can only support an intentionally unsatisfiable/negative case with an explicit diagnostic. Parser validation and OpenAPI version determine whether a boolean schema is legal in the source document.

## 11. Proposed module structure

Keep generation separate from OpenAPI parsing/normalization but within the existing services layer:

```text
backend/app/services/
├── openapi/
│   ├── models.py                 # existing normalized API contract
│   ├── parser.py                 # existing parse + specification validation
│   └── normalizer.py             # existing validated dict -> NormalizationResult
└── test_generation/
    ├── __init__.py               # public generation function [exists]
    ├── models.py                 # generated suite/case/request/expectation/diagnostic types [exists]
    ├── generator.py              # [exists] orchestration, case IDs, value construction, reference lookup, budgets
    ├── values.py                 # [proposed, NOT created] deterministic supported-schema value construction
    └── references.py             # [proposed, NOT created] cycle-aware local lookup over existing components
```

Start with only `generator.py`, `models.py` and focused private helpers if the implementation remains small. Split `values.py` and `references.py` when those responsibilities become independently testable; do not introduce a generic plugin, rule registry, serializer or framework prematurely. A distinct `GenerationError` may be useful for invalid generator input, while unsupported-but-reportable constructs belong in output diagnostics.

**Implementation status (modules):** Only `__init__.py`, `models.py` and `generator.py` exist. `values.py` and `references.py` have not been created and remain part of the proposed architecture; the corresponding behavior (deterministic value construction and lazy local reference lookup) is currently located in `generator.py`. `GenerationError` has not been introduced: unsupported constructs are reported as generation diagnostics, and an input that is not a `NormalizationResult` raises `TypeError`.

## 12. Testing strategy

Tests should be offline, deterministic, and use constructed `NormalizationResult`/`ApiModel` fixtures. Parser tests remain responsible for parsing/validator behavior; generator tests must not rerun full OpenAPI validation.

Cover at least:

- same normalized model yields byte-for-byte equivalent serialized suite, case IDs and ordering across repeated calls;
- equivalent dictionary insertion orders yield equivalent output where map order is not semantically meaningful;
- endpoint attribution for each method/path and stable case identity even with duplicate `operationId` values;
- root/path/operation parameter scope and effective override use, parameter references, alias chains, cycles, missing references and same-name/different-location parameters;
- required versus optional parameters, path placeholders, absent/optional/required request body states, required/optional object properties, read/write direction;
- multiple request media types and explicit unsupported encoding/style behavior;
- primitive valid values, nullability by OpenAPI version, enum/const, string/numeric/array boundaries, wrong types, and no duplicate boundary cases;
- schema component lookup, recursive schemas, `$ref` siblings, missing targets, composition diagnostics and boolean schemas;
- reference and global/operation security distinctions, alternatives, multiple schemes and anonymous cases, with no credential fields in generated models;
- response exact/range/default keys, referenced responses and multiple response content types;
- output limits and deterministic truncation diagnostics;
- input-model immutability and safe behavior on deeply nested/cyclic reference graphs (model JSON data itself is acyclic; schema references can form logical cycles).

Every supported generation rule needs positive and negative examples. Unsupported cases need assertions that the engine emits a clear diagnostic and does not emit a plausible but invalid case. Keep expected fixtures small and assert meaningful payloads, not only case counts.

## 13. Implementation stages

1. **Freeze the boundary/output contract:** choose the generated suite/case fields, diagnostic policy, case identity, and limits. Do not modify the API Model for generator-only metadata. *Implemented.*
2. **Introduce output models and empty orchestration:** accept `NormalizationResult`, return a deterministic empty/diagnostic suite for unsupported inputs, and test serialization and stable identifiers. *Implemented.*
3. **Generate one positive case per simple operation:** support concrete inline primitive parameters and simple JSON bodies; skip/report unresolved references and unsupported schemas. *Implemented* (selected `application/json` or `application/json; charset=utf-8` bodies and direct primitive parameters only).
4. **Add local component lookup:** support parameter/request-body/response/schema pointer references on demand, cycle/missing-target diagnostics, and provenance. *Implemented* for parameters, request bodies, responses, schemas and security schemes.
5. **Add requiredness and negative cases:** omit required non-path parameters, bodies and object properties one at a time; retain optional fields’ omission behavior. *Implemented* (required parameter, required body and required property omission; an optional body gets a positive omission case rather than a negative omission case).
6. **Add enums, const and boundaries:** implement only the explicitly tested scalar/array constraints and a hard deterministic case cap. *Implemented* for enum/const, numeric, string-length, array-size and `uniqueItems` violations, with deterministic budgets in place of a single cap, and for valid numeric and string-length boundary-edge positive cases.
7. **Add security and response expectation metadata:** preserve inheritance/anonymous semantics and response matching rules without credentials or execution. *Partial:* effective security inheritance, security scheme validation (Generator: type, local references and OAuth2 scopes; Parser: required fields) and response expectations (status keys, media types, schemas, response reference URI, resolved top-level schema references, headers and links) are implemented; resolved scheme metadata in cases is not.
8. **Expand dialect/serialization support:** add only tested 3.0/3.1 null behavior, formats, patterns, media encodings and parameter serialization styles; report the rest as unsupported. *Partial:* a closed set of eight `format` values is implemented (positive generation and numeric-range integration), plus `format: password` as a string annotation only; a bounded `pattern` subset is implemented (existing candidates are validated, nothing is synthesized); other formats, patterns outside the subset, other media types and `style`/`explode` handling are currently unsupported.
9. **Integrate later with execution:** a separate task defines target selection, credential injection, request serialization, network safety, response assertion execution and result collection. *Planned* (not started; belongs to the Test Execution Engine, Phase 5).

Each stage should have isolated tests and preserve the same input contract. Do not claim coverage for a feature until both its generation rule and its invalid/unsupported behavior are tested.

## 14. Main gaps and decisions before implementation

- `Schema.raw` preserves semantics but supplies no typed schema traversal/evaluation API; generator-owned helpers must interpret a small subset without altering the API Model.
- Effective endpoint parameters intentionally retain reference edges. The generator must resolve referenced parameter definitions to obtain `required`, schema/content and serialization fields while preserving the endpoint edge and provenance.
- `LocalReference` validates local URI fragment syntax, but generator lookup support and anchor semantics are not established by the model. Define a supported URI-to-registry subset; the installed parser validator currently has a tested limitation for OpenAPI 3.1 anchor resolution.
- Compositions are preserved but not evaluated. Supporting `oneOf` correctly requires proving exactly one branch, not simply choosing a branch.
- `format` has a small explicit support table (see the schema section above); `pattern` has a bounded supported subset (see above), and patterns outside it and other formats are preserved but unsupported.
- Response definitions represent possible contracts, not guaranteed status outcomes. The execution layer must match actual status to exact/range/default keys and perform assertions.
- Target server selection and credential provisioning are intentionally absent. The generator should emit logical cases independent of environment and target secrets.
- `API_MODEL_NORMALIZER_PROPOSAL.md` records the historical pre-implementation design; current implementation facts are in the Normalizer source, API Model contract, and tests.

**Status of these gaps (current implementation):**

- Typed schema interpretation: resolved for a small keyword subset by private helpers in `generator.py`; the API Model is unchanged.
- Referenced parameter definitions: resolved on demand, with the original endpoint entry kept as provenance.
- Local reference support: the supported `#/components/...` forms are defined in §3; anchors remain unsupported. Schema references are resolved on the request side; for responses only the top-level `#/components/schemas/` chain of a media-type schema is resolved (into a separate field, with the declared schema kept), and nested references are not.
- Compositions: still unsupported.
- Patterns outside the bounded subset and formats outside the closed set (other than the `password` annotation): still unsupported.
- Response contracts, target server selection and credentials: unchanged (execution layer / not generated).

Stages 1–6 above are implemented, so the earlier recommendation to approve and implement them no longer applies. Any further work should be taken from the items labelled *Planned* or *Unsupported* in this document and in `docs/ROADMAP.md`.
