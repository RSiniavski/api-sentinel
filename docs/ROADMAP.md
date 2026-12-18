# API Sentinel — Development Roadmap

**Document status:** Initial proposal  
**Last updated:** 2026-12-08

## 1. Development Strategy

API Sentinel will be developed incrementally.

The primary objective is to deliver a functional and useful Basic Edition before investing in advanced AI capabilities.

Each development stage should produce a testable result.

The roadmap describes the intended direction and may evolve based on implementation experience and user feedback.

## 2. Phase 1 — Foundation

**Status:** In progress

Objectives:

- Establish the project repository.
- Prepare the development environment.
- Define product requirements.
- Document the initial architecture.
- Select the technology stack.
- Establish development conventions.

Tasks:

- [x] Create GitHub repository.
- [x] Clone repository locally.
- [x] Install Python.
- [x] Create virtual environment.
- [x] Configure PyCharm.
- [x] Create PROJECT_OVERVIEW.md.
- [x] Create PRODUCT_REQUIREMENTS.md.
- [x] Create ARCHITECTURE.md.
- [x] Create TECH_STACK.md.
- [x] Create DEVELOPMENT_SETUP.md.
- [ ] Create ROADMAP.md.
- [ ] Create DECISIONS.md.
- [ ] Establish initial repository structure.

Completion criteria:

- Project documentation is available in the repository.
- Development environment is reproducible.
- Initial architectural and technical decisions are recorded.

## 3. Phase 2 — Backend Foundation

Objectives:

- Establish the backend application.
- Implement the initial application structure.
- Configure FastAPI.
- Introduce configuration management.
- Establish logging.
- Add health-check endpoint.
- Configure initial automated tests.

Expected result:

A running API Sentinel backend with a clean modular structure and basic automated tests.

## 4. Phase 3 — OpenAPI Processing

Objectives:

- Implement specification upload.
- Support YAML and JSON.
- Validate OpenAPI documents.
- Parse API metadata.
- Discover endpoints and HTTP methods.
- Extract parameters, schemas, and authentication definitions.
- Normalize parsed specifications into an internal representation.

Expected result:

Users can upload an OpenAPI document and explore its API structure.

## 5. Phase 4 — Test Generation Engine

**Status:** Completed

Phase 4 was closed with the approval of the Product Owner after Step 8.53, once the documentation was synchronized and the full regression suite passed. Closing it does not change the status of the items listed below as still planned or as known limitations, or of any `Deferred` or `Accepted limitation` item in `TECHNICAL_DEBT.md`. Contract validation of responses remains a Phase 5 responsibility.

Objectives:

- Define internal test representation.
- Implement positive test generation.
- Implement negative test generation.
- Implement boundary test generation.
- Implement required-field validation.
- Implement data-type validation.
- Retain declared response expectations in generated cases. Contract validation of responses belongs to Phase 5 (Test Execution Engine) and is not a Phase 4 implementation objective.

Expected result:

API Sentinel can generate structured and reproducible API test definitions from an OpenAPI specification.

Implemented so far:

- Internal test representation: strict, frozen output models (`GeneratedTestSuite`, `GeneratedTestCase`, `GenerationDiagnostic`).
- Positive test generation: one baseline case for each eligible operation whose positive inputs are supported (supported schema subset), plus one additional positive case without the body (`request-body-omitted`) for a supported optional request body; an unsupported optional body keeps the endpoint with a body-less baseline and the original diagnostic.
- Deterministic request media type selection: `application/json`, `application/json; charset=utf-8` and concrete `+json` types such as `application/vnd.api+json` and `application/problem+json` (case-insensitive; priority plain, charset, `+json`, `+json` with charset), one selected declaration per body, other declarations reported with `request_media_type_ignored`, `ambiguous_request_media_type` for equally ranked candidates (details in `AGENTS.md` §12).
- Valid boundary-edge test generation: positive cases after all negative cases, for numeric bounds (`minimum`, `maximum`, exclusive bounds) and string lengths (`minLength`, `maxLength`) of request body properties, with `valid_boundary_no_safe_candidate` for a numeric edge without a safe value (details in `AGENTS.md` §12).
- Negative test generation: required parameter, request body and property omission; wrong JSON type; enum/const violation.
- Scalar parameter negative cases (Step 8.51): `enum`, `const`, numeric bounds, `minLength`/`maxLength` and wrong type (`integer`, `number`, `boolean` only) for scalar path, query, header and cookie parameters, including local `$ref` and alias chains, `[T, null]` and `nullable`; `parameter_negative_no_safe_candidate` when no safe value exists. Not yet: array/object parameters, `style`/`explode`, `content`, `pattern`, `format`.
- Scalar parameter valid boundary-edge cases (Step 8.52): positive cases, after the other valid-edge cases of an endpoint and before the Step 8.53 optional-parameter cases (order: `parameter_valid_edge` → `optional_parameter_inclusion`), with the value at or just inside `minimum`, `maximum`, the exclusive bounds, `minLength` or `maxLength` of a required or path `integer`, `number` or `string` parameter (also through local `$ref` chains, `[T, null]` and `nullable`), one parameter changed per case; an empty-string edge only for header, cookie and, with `allowEmptyValue: true`, query parameters (never path); each followed local Parameter Object `$ref` hop costs one expansion; `valid_boundary_no_safe_candidate` for a numeric edge without a safe value. Not in this step: optional-parameter inclusion variants (added by Step 8.53), array/object parameters, `style`/`explode`, `content`, `enum`/`const` edges, boolean parameters, null handling (TD-001).
- Optional scalar parameter positive cases (Step 8.53): after every other case of an endpoint, one positive case per supported optional query, header or cookie parameter (baseline plus that one parameter, in declaration position, with the value the baseline logic would choose; also through local `$ref` chains); an optional parameter with an unsupported schema keeps `optional_parameter_unsupported_schema` and gets no case, and a supported one without a value is reported with the failure code. Not yet: combinations of optional parameters, optional-parameter variants of the body-omitted case, array/object parameters, `style`/`explode`, `content`, null values (TD-001).
- Boundary test generation: string length bounds, numeric bounds (including properties reached through nested local `$ref`), array size bounds (`minItems`, `maxItems`) and `uniqueItems` duplicate cases for request body arrays (Array Bounds Generation, implemented): arrays present in the positive body, optional arrays absent from it, arrays below absent optional parent objects (created in the negative body only), arrays inside element 0 of a present array (objects and nested arrays), and arrays below the one element created in a present empty array (array-bound phase 4).
- Local reference resolution for parameters, request bodies and schemas, with diagnostics for unsupported, missing, invalid and cyclic references and the `$ref` sibling policy (annotations only).
- Deterministic resource budgets for reference expansions, generated cases, diagnostics, pattern work and valid-edge validation work, with stable budget diagnostics (limits in `AGENTS.md` §12).
- Referenced responses: local `#/components/responses/` references, including alias chains, resolved into `ResponseExpectation`.
- Response metadata (Step 8.41.2): the top-level `$ref` chain of a response schema is resolved into a separate field next to the declared schema; response headers and links are kept as passive metadata, with Header and Link Object requirements enforced (Step 8.41.3). Unusable references, headers and links are diagnosed without skipping the endpoint. The top-level local schema references of Header Object `schema` and `content` schemas are resolved into separate snapshots next to the declared header schemas (Step 8.44); nested references inside them are not resolved.
- Nested response references (Step 8.42): every resolved response schema snapshot carries a deterministic, bounded index of the local `$ref` values nested inside it (`nested_references`: entries with RFC 6901 pointers, an `unresolved` count, and a `complete` flag with a stop reason), without changing the declared or the resolved schema. The index covers an explicit set of schema positions (`properties`, `items`, `additionalProperties`, `allOf`, `anyOf`, `oneOf`, `not`, plus, since Step 8.48, `prefixItems`, `patternProperties`, `dependentSchemas`, `$defs`, `contains`, `propertyNames`, `if`, `then`, `else`, `unevaluatedProperties`, `unevaluatedItems` and `contentSchema`); `$ref`-shaped data in `example`, `examples`, `default`, `const`, `enum`, `x-` extensions and other arbitrary JSON payloads is not interpreted as a schema reference, while schema-bearing keywords outside the set, such as `definitions`, `additionalItems` and `dependencies`, are not currently traversed or indexed (a real reference under them is not data, it is only not indexed). `complete=True` means the traversal finished over those positions, not that every `$ref` any JSON Schema dialect permits was found, and `unresolved` is a lower bound when `complete=False`. Closure work (4,096 units), suite work (4,194,304 units), closure size (48 KiB), an admit-only closure cache (8 MiB) and a 128 MiB output ledger bound it in deterministic cost units. The ledger bounds those cost units only, not Python memory or the total JSON size, and a snapshot without metadata still serializes a 25-byte `null`. Unresolvable references are counted and diagnosed; incomplete or uninspected snapshots are marked in the data and diagnosed once per endpoint.
- Parser validation of Security Scheme Objects through `openapi-spec-validator`: type-specific required fields are enforced, and the supported types are accepted in OpenAPI 3.0.3 and 3.1.1 (`mutualTLS` only in 3.1). Covered by real-validator tests in `tests/test_openapi_parser.py`; the Generator does not repeat these checks.
- Generator security scheme validation: schemes named by the effective security requirements are looked up, local `#/components/securitySchemes/` alias chains are resolved, the scheme type is checked and, for `oauth2`, every requested scope must be declared in at least one flow of the resolved scheme (`unsupported_security_scope`); all failures of an endpoint are reported together and the endpoint is skipped.
- Schema `format` support for a closed set (`int32`, `int64`, `float`, `double`, `date`, `date-time`, `uuid`, `email`, `ipv4`): type compatibility rules, deterministic fixed values, restricted validation profiles for `date-time`, `uuid` and `email`, standard-library `ipaddress.IPv4Address` validation for `ipv4` (Step 8.45), `format: password` accepted as a string annotation only, and implicit numeric ranges in numeric boundary generation. Wrong-format negative cases are not generated; other request media types and `style`/`explode` remain unsupported.
- Annotation objects `xml` and `externalDocs` in request schemas: form checks only, with URI syntax checks done by the Generator; they never affect generated values (details in `AGENTS.md` §12).
- Failure isolation: an unsupported schema in one negative step does not stop the other negative steps of the endpoint.
- Phase 4, Step 1/8 (schema generation safety): typed Parser and Normalizer errors for pathological nesting and oversized numbers; no raw numeric exceptions in the Generator (`numeric_value_too_large`); diagnostics for unsupported keywords in optional locations; `contradictory_schema_constraints` and `schema_generation_limit_exceeded` replace `no_positive_schema_value` for those cases. Limits: no contradiction checks for optional properties, `pattern` or `format`; no composition or `contains` evaluation.
- Request schema `additionalProperties` (boolean or schema object): enforced when validating example, default, enum and const candidates, which may keep undeclared properties that satisfy it; synthesized values contain declared properties only (no invented map keys). An unsupported or unresolvable `additionalProperties` schema rejects only the candidate being validated. No negative cases target additional properties, and `patternProperties`, `minProperties` and `maxProperties` remain unsupported.
- String `pattern` (bounded subset): validates existing example, default, enum, const, fallback, boundary and array item candidates only (no synthesis, no pattern-violation cases); limits of 128 characters, 128 quantifier bounds, 128-code-point candidates, 2,000 / 20,000 evaluations and 500,000 / 4,000,000 weighted work units per endpoint / suite, with `generation_pattern_budget_exceeded`. Parser acceptance does not guarantee Generator support.

Known limitations of Array Bounds Generation (the feature is implemented; these are documented limits, not missing core functionality):

- Only element index 0 of an array is traversed for array-bound generation, so a target that exists only in a later element is not covered.
- When an initially empty array is given elements for negative cases, exactly one element is inserted.
- An absent optional parent object with `const` or `enum` is not created: no suitable enum member is selected, and `array_bound_no_safe_candidate` is reported at the literal keyword.
- For an array with `uniqueItems: true`, `minItems`/`maxItems` violations that need more than one item are not generated (`array_bound_no_safe_candidate`), because the generator does not synthesize distinct valid item values.

Ancestor literal validation (Step 8.37):

- Required property, wrong type, string and numeric boundaries and enum/const check `const`/`enum` on the root and on every strict ancestor against the final negative body. These steps exclude their own target schema where violating its constraint is intentional (wrong type, enum/const). Blocked candidates are not generated and are reported as `negative_case_ancestor_literal_conflict`; they do not consume case budgets, and the diagnostics use the existing diagnostic limits.
- Array Bounds phases 1-4 check the same lineage, and (as phase 4 always did) also include the target array's own node. A literal on an array schema (also a root array) or on an `items` schema keeps `array_bound_no_safe_candidate`; object roots and object ancestors use `negative_case_ancestor_literal_conflict`. For phases 1-3 the target array's own literal is already honored when the candidate is chosen, so such a literal yields `array_bound_no_safe_candidate` at the bound keyword and the lineage check on the target node is a consistency guard.
- Only literals on the schemas visited by the existing traversal are checked.

Optional request bodies (Step 8.39.1):

- An optional request body gets an additional positive case without the body (variant `request-body-omitted`) directly after the baseline; the baseline ID and payload are unchanged. An unsupported optional body no longer skips the endpoint: the baseline has no body and keeps the original diagnostic. Required bodies and endpoints without a body are unchanged, and budget exhaustion is never swallowed.

Still planned:

- Support for further schema keywords (formats other than the nine supported value formats and the supported `password` annotation, patterns beyond the bounded subset) and compositions.
- Request media types other than `application/json`, `application/json; charset=utf-8` and concrete `+json` types (including XML, form and multipart), and cases per media type.

## 6. Phase 5 — Test Execution Engine

**Status:** In progress. The phase is not complete: the items under "Not yet implemented" below are still open.

Objectives:

- Implement HTTP request execution.
- Configure authentication handling.
- Add request and response validation.
- Implement timeouts and execution limits.
- Measure response times.
- Classify execution outcomes.
- Store detailed execution results.

Expected result:

Generated tests can be executed against configured API environments with useful diagnostics.

Implemented so far (checked in `backend/app/services/request_preparation/` and `backend/app/services/http_execution/`):

- Request preparation: a generated test case becomes a `PreparedCase` (URL with path and query, headers, cookies and a JSON body) only when every part is prepared; otherwise a `RequestPreparationError` with a stable code is raised.
- Execution configuration and result models: `ExecutionConfig` (timeouts, response size limit, TLS verification, optional CA bundle, optional proxy, connection limits), `ExecutionResult`, `HttpResponse`, `TransportFailure`.
- A synchronous HTTP executor (`execute_prepared_case`, based on `httpx`): one request per prepared case, no redirects, no retries. The result is a response with status, headers, body (up to the size limit) and elapsed time, or a classified failure without sensitive text. It does not decide whether a test passed.
- Sequential suite execution (`execute_suite`) with an explicit `base_url`, returning a `SuiteRunResult` with one result for each case.
- A DNS-pinned transport for direct connections, and classification of invalid host-name encoding as a DNS resolution failure. Target access decisions are in ADR-013.
- Authentication (ADR-014): API key in header, query and cookie, HTTP Bearer and HTTP Basic, with OR/AND/anonymous semantics, conflict detection, authentication failures as preparation failures, and a non-secret authentication record in each result. Credentials are supplied per run, separately from `ExecutionConfig`.
- Execution is not exposed through any API route or UI yet.

Not yet implemented:

- Authentication for OAuth2, OpenID Connect, mutualTLS and other HTTP schemes (reported as unsupported), token acquisition or refresh, and storing credentials.
- Response validation, contract validation and PASS/FAIL results.
- Run-level controls (overall timeout, cancellation, rate limiting).
- Environment configuration for the base URL (it is passed to `execute_suite` explicitly).
- Storing execution results (results exist only as in-memory models).
- SSRF protection, any destination policy and target authorization. Basic Edition supports local, private and public targets and leaves target authorization to the user (ADR-013). These must be assessed before execution is exposed through an API or UI.

## 7. Phase 6 — Persistence and History

Objectives:

- Introduce PostgreSQL.
- Implement database models.
- Configure database migrations.
- Store specifications and environments.
- Store test suites and test definitions.
- Store execution runs and results.
- Implement execution history.

Expected result:

API Sentinel can persist project data and provide access to previous test executions.

## 8. Phase 7 — Frontend and User Experience

Objectives:

- Establish React and TypeScript frontend.
- Implement application navigation.
- Create API specification management interface.
- Create endpoint exploration interface.
- Implement environment configuration.
- Implement test suite management.
- Display execution results.
- Implement history and reporting views.

Expected result:

A usable web application for managing and executing API tests.

## 9. Phase 8 — Basic Edition Release

Objectives:

- Complete the MVP workflow.
- Improve usability.
- Perform integration testing.
- Validate security controls.
- Test against real-world APIs.
- Fix critical defects.
- Prepare installation and deployment documentation.
- Publish an initial release.

Completion criteria:

A user can upload an OpenAPI specification, configure an API environment, generate tests, execute them, and review results and execution history.

## 10. Phase 9 — Basic Edition Improvements

Potential capabilities:

- Scheduled test execution.
- Background processing.
- Advanced reporting.
- Test suite customization.
- Additional authentication methods.
- Improved coverage.
- API monitoring.
- Webhook-triggered test execution.

Priorities will be determined using feedback from real users.

## 11. Phase 10 — AI Edition

This phase begins after the Basic Edition is stable and validated.

Potential capabilities:

- Business documentation ingestion.
- Business-rule extraction.
- AI-assisted scenario generation.
- Multi-step API workflow generation.
- Endpoint dependency analysis.
- Intelligent failure analysis.
- Coverage recommendations.
- Test maintenance assistance.

AI-generated test definitions must be validated before execution.

## 12. Long-Term Vision

API Sentinel should evolve into a platform that combines:

- Specification-driven API testing.
- Automated test generation.
- API monitoring.
- Business-oriented testing.
- Intelligent quality analysis.

The long-term objective is to reduce repetitive QA work and help teams focus on product quality rather than manual test preparation.

---

**Document status:** Initial proposal  
**Last updated:** 2026-12-08