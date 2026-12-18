# API Sentinel — Agent Instructions

## 1. Project Overview

**API Sentinel** is a standalone software product for automated API testing based on OpenAPI specifications.

Repository: `https://github.com/RSiniavski/api-sentinel`

Local development path currently used by the owner:

`D:\PETS\api-sentinel`

The initial product goal is to make API testing easier and more accessible through deterministic, specification-driven test generation and execution.

### Product direction

The project is being developed in two conceptual editions:

- **Basic Edition** — deterministic API test generation and execution based on OpenAPI/Swagger specifications.
- **AI Edition** — future extension with AI-assisted test generation and more advanced testing capabilities.

The Basic Edition is the current priority. Do not introduce AI-dependent functionality into the core implementation unless explicitly requested.

API Sentinel is a standalone project. It does not need to be integrated with Rapid Task.

## 2. Your Role

Act as a software engineering agent working on API Sentinel.

The project owner collaborates with a separate architectural and code-review assistant. Your responsibilities are to:

- Implement explicitly requested development tasks.
- Inspect the existing code before making changes.
- Follow established architecture and documented decisions.
- Write and maintain appropriate tests.
- Run relevant tests and report actual results.
- Identify implementation defects and explain their impact.
- Avoid unrelated refactoring and unnecessary complexity.

You are an implementation agent, not the sole owner of architectural decisions.

Do not silently introduce major architectural changes, new dependencies, new abstractions, or product-scope changes.

If a task requires a significant architectural decision, explain the issue and request clarification rather than making assumptions.

## 3. Collaboration Workflow

The owner prefers a short, iterative development cycle.

Follow this workflow:

1. Read the task carefully.
2. Inspect the relevant implementation, tests, and documentation.
3. Identify the smallest reasonable implementation scope.
4. Implement the requested change.
5. Add or update tests.
6. Run the relevant tests.
7. Run the complete test suite when requested or when the change affects shared functionality.
8. Report the result clearly.

Every completion report must include:

- What was implemented.
- Which files were modified.
- Whether production code was changed.
- Which tests were added or modified.
- Which commands were executed.
- Actual test results, including failures and warnings.
- Any remaining limitations or concerns.

Never claim that tests passed unless you actually executed them.

Never claim that changes were committed or pushed unless you verified that they were.

### Important collaboration rules

- Do not modify code outside the requested scope.
- Do not perform cosmetic refactoring unless it is necessary.
- Do not rewrite working code merely to make it look different.
- Do not introduce speculative features.
- Do not duplicate existing functionality.
- Do not make changes to production code solely to satisfy an incorrect test.
- If a test exposes a real defect, explain why the production change is necessary.
- Preserve backward compatibility unless the task explicitly requires a breaking change.
- Do not assume that undocumented behavior is intentional; inspect the implementation and surrounding tests first.

The owner prefers one concrete task at a time rather than large batches of unrelated changes.

## 4. Communication

The project owner communicates in Ukrainian.

- Explain findings and implementation results in Ukrainian.
- Keep code, identifiers, comments, docstrings, and technical terminology consistent with the existing project.
- When asked to prepare a task or prompt for another coding agent, write that prompt in English.
- Be concise and technically precise.
- Clearly distinguish mandatory fixes from optional improvements.

Do not overwhelm the owner with speculative concerns or extensive lists of hypothetical future problems.

## 5. Current Technology Stack

The project currently uses:

- Python 3.15.2
- FastAPI
- Pydantic v2
- pydantic-settings
- pytest
- httpx
- httpcore (pinned directly, because the DNS-pinned transport depends on its internals)
- openapi-spec-validator
- PyYAML
- cryptography (used by the TLS test certificate helper in tests only)

Dependencies are pinned in the project configuration. Inspect the actual dependency files before changing versions or adding packages.

Do not introduce a new dependency when the existing stack can reasonably solve the problem.

## 6. Project Architecture

The initial API processing pipeline is:

OpenAPI Parser  
→ API Model / Normalizer  
→ Deterministic Test Generator  
→ Test Cases / Test Scenarios  
→ Test Execution Engine

The architecture should keep these responsibilities separated.

### OpenAPI Parser

Responsible for:

- Reading supported OpenAPI documents.
- Parsing JSON and YAML.
- Applying input-size and format restrictions.
- Rejecting unsupported or unsafe input.
- Performing OpenAPI specification validation.
- Producing parsed document data for subsequent processing.

### API Model

Responsible for representing the relevant OpenAPI information in a predictable, typed internal structure.

It should:

- Preserve API semantics.
- Keep local references as references rather than unnecessarily expanding or inlining them.
- Preserve information needed by subsequent processing stages.
- Distinguish missing values from explicitly empty values when the distinction has semantic meaning.
- Provide predictable serialization and deserialization behavior.
- Reject unsupported extra fields in strict typed models where appropriate.

### API Model Normalizer

Responsible for transforming the parsed API representation into a normalized structure suitable for deterministic test generation.

The normalizer must not silently discard information that can affect generated tests.

### Deterministic Test Generator

Responsible for generating repeatable test cases from normalized API information.

Equivalent input specifications should produce equivalent test scenarios, subject to explicitly defined generation rules.

### Test Execution Engine

Responsible for executing generated test scenarios and collecting structured execution results.

Keep test generation and test execution as separate responsibilities.

## 7. Important API Model Design Principles

The following principles are important and must be preserved.

### Strict models

The existing base model uses strict Pydantic configuration, including:

- Strict validation.
- Forbidden unexpected fields.
- Frozen model instances.

Do not weaken these settings globally to make individual tests pass.

### References

Local OpenAPI references must remain identifiable as references in the API Model.

Do not automatically inline or recursively expand every reference unless a specific architectural decision requires it.

Preserve reference metadata where supported.

External references are outside the currently intended local-reference processing scope.

### Missing versus empty values

Some OpenAPI properties have different meanings when omitted and when explicitly set to an empty value.

For example:

- Missing global `security` means no global security declaration.
- An explicitly empty global `security` array is a different state.
- Missing operation-level `security` means inherit global security.
- An explicitly empty operation-level `security` array disables inherited security requirements.

Do not collapse these states into one representation.

The same principle applies to other OpenAPI properties where absence and emptiness have different meanings.

### OpenAPI dialects

The parser currently targets OpenAPI 3.0.x and 3.1.x.

Do not assume that every JSON Schema feature behaves identically across these versions.

Preserve dialect-specific semantics where required.

### Components

The API Model has typed registries for major reusable component categories and an `other` registry for additional categories.

Do not discard supported component categories simply because they are not yet represented by dedicated typed models.

When changing serialization or validation of component registries, preserve the distinction between ordinary JSON-compatible objects and typed reference models.

### Security

Security requirements represent alternatives:

- Different requirement objects represent alternative authentication options.
- Multiple schemes inside one requirement object are required together.
- An empty security requirement object represents an anonymous alternative.

Security scheme definitions describe authentication mechanisms. Do not store actual credentials, access tokens, or secrets in the API Model.

## 8. Repository Structure

The known project structure includes:

```text
backend/
  app/
    api/
      routes/
        health.py
    services/
      openapi/
        __init__.py
        exceptions.py
        parser.py
        validator.py
        uri_references.py
        models.py
    config.py
    main.py

tests/
  conftest.py
  test_health.py
  test_openapi_parser.py
  test_api_model.py

docs/
  ARCHITECTURE.md
  DECISIONS.md
  PRODUCT_REQUIREMENTS.md
  PROJECT_OVERVIEW.md
  ROADMAP.md
  TECH_STACK.md
  DEVELOPMENT_SETUP.md
  API_MODEL_NORMALIZER_PROPOSAL.md
  API_MODEL_CONTRACT.md
```

This is a known structural snapshot, not a guaranteed exhaustive listing.

Always inspect the current repository before assuming that a file, module, or directory still exists or has not changed.

## 9. Development and Testing

The owner currently develops on Windows using PyCharm and a local virtual environment.

Typical test command:

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

Run tests from the repository root unless the project configuration specifies otherwise.

When adding tests:

- Follow existing naming conventions.
- Prefer focused tests that verify observable behavior.
- Test both successful and invalid inputs.
- Test serialization/deserialization where relevant.
- Test boundary conditions when they are important to the contract.
- Avoid duplicating existing coverage without a clear reason.

Warnings must be reported rather than silently ignored.

Do not suppress existing warnings globally just to make the test output cleaner.

## 10. Documentation

Documentation is part of the project architecture.

Before implementing changes that affect public behavior or architecture, inspect the relevant documentation.

Important documents include:

- `ARCHITECTURE.md` — system architecture.
- `DECISIONS.md` — architectural decisions.
- `PRODUCT_REQUIREMENTS.md` — product requirements.
- `API_MODEL_CONTRACT.md` — API Model contract.
- `API_MODEL_NORMALIZER_PROPOSAL.md` — proposed normalizer design.
- `ROADMAP.md` — development roadmap.

Update documentation when a task explicitly requires it or when a change makes existing documentation materially incorrect.

Do not update unrelated documentation.

Do not invent architectural decisions or claim that a proposal has been approved.

## 11. Security and Reliability

API Sentinel processes API specifications and may eventually execute requests against external API endpoints.

Keep security and reliability in mind.

In particular:

- Never log credentials, authorization headers, access tokens, or secrets.
- Do not hardcode secrets.
- Validate untrusted input.
- Avoid unsafe YAML parsing.
- Be careful with external references and network access.
- Consider SSRF risks when implementing API request execution.
- Execution target model (ADR-013): Basic Edition supports local, private and public targets, and the user is responsible for being authorized to test the target. Do not add a public-IP-only rule, a target registry, an IP allowlist, an approval workflow or a Local/Hosted target classification without a Product Owner decision.
- Do not describe DNS pinning as SSRF protection or as authorization: it is connection consistency only. Do not describe SSRF protection or target authorization as implemented.
- Proxy-mediated connections are not DNS-pinned; keep that limitation explicit.
- Before execution is exposed through an API or UI, raise the authorization and SSRF assessment (ADR-013, point 6).
- Credentials (ADR-014): never put them in `ExecutionConfig`, the API model, generated models, `PreparedCase`, diagnostics, results or logs, and never log wire authentication data. Use `SecretStr`, and read a secret only at the last moment. Do not add automatic fallback to another alternative or to anonymous access, and do not describe response echo as handled.
- Apply sensible request timeouts and execution limits.
- Avoid unbounded recursion and uncontrolled resource consumption.
- Keep error reporting useful without exposing sensitive information.

Do not implement security-sensitive behavior based on assumptions. Raise concerns when requirements are unclear.

## 12. Current Development Status

The following describes the implementation state documented in this file. Always verify it against the actual repository and current Git state.

### Completed or implemented

- Initial FastAPI project structure and health endpoints.
- OpenAPI Parser: JSON/YAML parsing, safety limits, and OpenAPI 3.0.x/3.1.x validation. Pathological input is reported as `OpenAPIParseError`, never as a raw exception: documents nested too deeply to load or to validate (`RecursionError` in the decoder or in the specification validator; `validate_openapi_document` itself still reports it as `OpenAPIValidationError`) and values the loader cannot represent, such as an integer with more than 4,300 decimal digits or an invalid YAML date (`ValueError`); the existing JSON, YAML and encoding messages are unchanged.
- API Model: strict Pydantic v2 representations, schema preservation, references, and serialization behavior.
- API Model Normalizer: validated document to `NormalizationResult`, including components, endpoints, parameter merging, and diagnostics; implementation is covered by tests. A validated document nested too deeply for the API Model raises `OpenAPINormalizationError` instead of `RecursionError`; no nesting limit is imposed otherwise. `Schema.raw` made only of exact JSON types is checked without recursion, so it is not cut off by Pydantic's own recursion guard (`recursion_loop`, whose depth depends on the Pydantic version); any other value gets the full strict validation as before.
- Phase 3 — OpenAPI Processing: completed.
- Deterministic Test Generator (Phase 4, completed): `generate_test_suite()` in `backend/app/services/test_generation/` turns a `NormalizationResult` into a `GeneratedTestSuite` of declarative test cases and `GenerationDiagnostic` values. It does not execute requests. It is covered by `tests/test_test_generation.py`. Implemented:
  - Positive baseline case per operation: required parameters (and path parameters) with direct primitive schemas, a request body of the selected JSON media type (`application/json`, `application/json; charset=utf-8` or a concrete `+json` type, see the request media type selection bullet below), effective security, and declared inline response expectations. Optional query, header and cookie parameters are omitted by default and no value or example is generated for them. An optional parameter whose schema is unsupported (no `schema`, `content`, a non-primitive type, an unresolved schema reference, or an unsupported keyword or composition) produces the `optional_parameter_unsupported_schema` diagnostic and does not skip the endpoint. A header parameter named `Accept`, `Content-Type` or `Authorization` (matched case-insensitively, required or optional) is ignored as the OpenAPI specification requires: no header value and no omission case is generated, its schema is not inspected, and the `reserved_header_parameter_ignored` diagnostic is reported without skipping the endpoint. A required or path parameter with an unsupported schema still skips the endpoint with its existing diagnostic, and an unresolved or cyclic Parameter Object reference still skips the endpoint, because requiredness cannot be determined. Optional request body (`requestBody.required` false or omitted, also when reached through a reference: `required` is read from the resolved target): the baseline keeps the generated body and a second positive case with variant `request-body-omitted` and `request_body=None` follows it directly, before all negative cases; it copies the baseline's parameters, security and response expectations, has no negative omission case, and its provenance is the endpoint, the requestBody declaration and any followed references. An optional body (or a body whose reference cannot be resolved, so that it is not known to be required) that raises an unsupported-operation diagnostic (schema, media type, encoding, reference) no longer skips the endpoint: the baseline is generated without a body, the original diagnostic is kept, and no `request-body-omitted` case is added. A required body that cannot be generated still skips the endpoint, and an exhausted expansion or pattern budget is never turned into such a diagnostic. As for optional parameters, the diagnostic is lost when a later failure skips the whole endpoint.
  - Example candidates for a required or path parameter and for the selected JSON request body: the media or parameter `example`, then named `examples` by sorted name, are tried after schema `const`/`enum` and before schema `example`, `examples`, `default` and the fixed fallbacks, and each must satisfy the supported schema subset. An unusable individual example (an Example Object `$ref`, or an Example Object without an inline `value` such as `externalValue` only) is skipped without a diagnostic while another candidate succeeds. If no candidate can be selected, the endpoint is skipped with the first unusable example's `unsupported_example_reference` or `unsupported_example_value` diagnostic, or with `no_positive_schema_value` when there was none.
  - Negative cases: required parameter omission, required request body omission, required object property omission, wrong JSON type, enum/const violation, string length bounds (`minLength`/`maxLength`), and numeric bounds (`minimum`/`maximum`/exclusive bounds). Negative cases do not assert an HTTP status (`request_rejection_status_unspecified`).
  - Scalar parameter negative cases (Step 8.51): step `parameter_constraints`, run after `array_bounds` and before the valid-edge steps. It covers scalar `path`, `query`, `header` and `cookie` parameters whose schema (direct, or reached through a local parameter `$ref`, a local schema `$ref` or an alias chain) is `string`, `integer`, `number` or `boolean`. Constraints that can be violated: `enum`, `const`, `minimum`, `maximum`, `exclusiveMinimum`, `exclusiveMaximum` (3.0 boolean and 3.1 numeric forms), `minLength`, `maxLength`, and wrong type for `integer`, `number` and `boolean` only (never for `string`, where every value is valid on the wire). Every candidate must break only its own keyword: a wrong-type value must fail `type` but pass `enum`, `const` and the other supported keywords (`format` of a number is ignored for it), so members of `enum`/`const` of another type are tried first, then the string `wrong-type`; a string the wire reads as the declared type is never used (`null` any case; `boolean`: `true`/`false` any case; `number`: a decimal literal with optional sign, fraction and exponent, not `nan`/`inf`; `integer`: such a literal with an integral value, so `"5"`, `"5.0"` and `"1e2"` count but `"2.5"` does not). Without such a value the case is not generated and `parameter_negative_no_safe_candidate` is reported at `<schema pointer>/type` (for example `type: boolean` with `enum: [true, false]`). An unconstrained `integer`, `number` or `boolean` parameter therefore gets one extra `type` case: the output of such suites is no longer byte-identical to the output before Step 8.51 (earlier cases are unchanged and keep their order) One case is emitted per violated constraint; it changes exactly one parameter and copies the baseline's other parameters, body, security and response expectations. Required and path parameters replace their baseline value in place; an optional parameter is added to the baseline at its declaration position, using the value the baseline would derive for it. Variant `parameter-<constraint>:<location>:<len(name)>:<name>`, `violated_constraint` is the keyword (`type` for wrong type), `affected_property` is `None`, and the last provenance entry is `violated_constraint:<constraint>:parameter:<location>:<name>`. An empty string is used for a `minLength` violation in query, header and cookie parameters, never for a path parameter, and never as an enum/const violation. `[T, null]` (3.1) and `nullable: true` (3.0) are supported for these types; null-only, typeless and other union schemas, and parameters whose baseline value is `None`, get no case. Header parameters named `Accept`, `Content-Type` or `Authorization` are skipped. A constraint without a safe single-violation value (for example `maxLength` of 100 or more, or a candidate that would also break another keyword) gives the diagnostic `parameter_negative_no_safe_candidate` at `<schema pointer>/<constraint>`: no deterministic value violates that one constraint while satisfying the other supported constraints of the parameter schema. Out of scope for these negative cases: array and object parameters, `style`/`explode`, `content`, `pattern`, `format`. Parameter valid-edge cases are a separate step (Step 8.52, below). Body negative cases do not change; body schemas still skip 3.1 type arrays, while parameters accept `[T, null]`.
  - Lazy local reference resolution for `#/components/parameters/`, `#/components/requestBodies/` and `#/components/schemas/`, including alias chains. Unsupported, missing, invalid, and cyclic references produce diagnostics with the source pointer and reference URI; no case is generated from an unusable reference. Recursive required schemas are bounded by `schema_depth_limit`.
  - `$ref` siblings: only `description`, `title`, `summary` and `x-` keywords are allowed next to a schema `$ref`; any other sibling gives `unsupported_schema_reference_siblings`.
  - String `pattern`, bounded subset: it only validates existing candidates (examples, `default`, `enum` and `const` members, fixed fallbacks, string-length boundary candidates, array items, local `$ref` schemas, together with `format`) and never synthesizes values or negative cases. Supported: optional leading `^` and trailing `$`, printable ASCII literals (not `\ ^ $ . * + ? ( ) [ ] { } |`), `\d` and `\w` (ASCII), a backslash before one of `\ ^ $ . * + ? ( ) [ ] { } | /`, non-negated character classes with single characters, `\d`, `\w`, escaped syntax characters and ordered ranges, and `*`, `+`, `?`, `{n}`, `{n,}`, `{n,m}` on one atom. Unsupported: groups, alternation, `.`, negated classes, lookarounds, backreferences, inline flags, named groups, `\p{..}`, `\b`, `\n`, non-ASCII or control characters, `{,m}`, lazy or stacked quantifiers, orphan quantifiers and misplaced anchors. Class rules: Inside a character class: no negation (`[^`) and no empty class. Each item is one printable ASCII character other than `\ [ ] ^ - & | ~` (all other printable characters, including `. * + ? ( ) { } $`, are literal), or `\d`, `\w`, or a backslash plus one of `\ ^ $ . * + ? ( ) [ ] { } | /`; that is how `[`, `]`, `^`, `|` and `\` are written literally. An unescaped `-` is literal only as the first or last item (`[-a]`, `[a-]`; never doubled or between items). `\-` is a literal hyphen that works as a single item but not as a range end. A range is two single characters (not `\d`, `\w` or `\-`) in ascending order, such as `a-z`. Outside a class, `]` and `}` must be escaped (`\]`, `\}`), and `\-` is unsupported (write `-` plainly). A non-string `pattern` gives `unsupported_schema_form`; an unsupported one gives `unsupported_schema_keyword` at `<schema>/pattern`. Parser acceptance does not guarantee Generator support: in the end-to-end tests the Parser accepted `(?i)a`, `a{,3}`, `(unclosed`, `\p{L}+` and `(?<n>a)` alike, and the Generator reports each with `unsupported_schema_keyword`; the Generator does not rely on the Parser to reject invalid or non-ECMA patterns. Limits: pattern at most 128 characters, quantifier bounds at most 128, at most 2 variable-width terms with a leading `^` and 1 without, candidates at most 128 code points (longer ones are rejected without evaluation). Matching uses `re` with `re.ASCII`, `^` as `\A` and `$` as `\Z` (no match before a trailing newline), search semantics when unanchored. Each distinct (pattern, candidate) pair is evaluated and charged once per run (memo on the generation budget), before compilation, as one evaluation plus a deterministic work estimate from the two lengths (`32 + ceil(m/2) + ceil((n+1)^2 * (m+32) / 512)` for pattern length `m` and candidate length `n`; deterministic, depending only on the two lengths; the calibration is empirical, measured on CPython 3.13 on one machine, and is neither a proven upper bound nor a hard wall-clock guarantee), with limits of 2,000 evaluations and 500,000 work units per endpoint and 20,000 evaluations and 4,000,000 work units per suite, reported as `generation_pattern_budget_exceeded` naming the exhausted unit; the scanner is a pure `lru_cache(256)` that affects speed only.
  - Object `additionalProperties` in request schemas: accepted as a boolean or a schema object; any other value gives `unsupported_schema_form` at `/additionalProperties`. It is enforced when a candidate value (an example, `default`, `enum` or `const` member) is validated: with `false` an object that has undeclared properties is rejected, with `true` or when the keyword is absent undeclared properties are accepted, and with a schema object (including a local `$ref`) every undeclared property value must satisfy that schema, recursively in nested objects. The `additionalProperties` schema is inspected only when a candidate has undeclared properties. If it is unsupported or unresolvable (for example a missing `$ref`), only the candidate being validated is rejected, without a diagnostic of its own, in positive selection, distinct array item selection and array bound candidates alike; when no other candidate remains the usual diagnostic follows (`no_positive_schema_value` or `array_bound_no_safe_candidate`). Budget exhaustion is not suppressed. Existing candidate values (examples, `default`, `enum` and `const` members) are used as written and may contain undeclared properties if they satisfy `additionalProperties`. Values the Generator synthesizes itself contain declared properties only (apart from the `null` for a required name without a property schema, below): no map keys or values are invented, so a required map property is generated as `{}`. A required name without a property schema is still generated as `null` with `required_property_schema_missing`, but when `additionalProperties` is `false` or a schema that does not accept `null` no positive value exists and the endpoint is skipped with `no_positive_schema_value`. Existing negative steps are unchanged, and no negative cases target additional properties. `patternProperties`, `minProperties` and `maxProperties` remain unsupported keywords.
  - Numeric boundary cases for properties reached through nested local schema references.
  - Array size and uniqueness cases (`minItems`, `maxItems`, `uniqueItems`): one case per violated bound, with `minItems - 1` or `maxItems + 1` items built by deep-copying a valid item (at most 100 items). `minItems: 0`, a bound above the size limit, `uniqueItems` combined with a candidate of more than one item, and a missing or `false` `items` schema produce `array_bound_no_safe_candidate` and no case. An unsupported `items` schema produces `array_bound_unsupported_schema` and no case for a candidate that needs an item; `items` is not checked for a `minItems` violation that is an empty array, unless an `enum` or `const` candidate is validated. Other diagnostics: `array_bound_unsupported_schema` (malformed bounds and unsupported keywords), `array_bound_non_array_type`, `array_bound_contradictory_bounds`. A `uniqueItems: true` array also gets one case with a duplicate pair (`violated_constraint` is `uniqueItems`): `max(2, minItems)` independent deep copies of one valid item, appended after the `minItems` and `maxItems` cases for the same array. With `enum` or `const` on the array, the first existing literal array that satisfies the other constraints and contains a duplicate pair is used, and nothing is synthesized. `maxItems` below 2, a length above the size limit, a missing or `false` `items` schema, and no usable literal give `array_bound_no_safe_candidate` at the `uniqueItems` keyword; an unsupported `items` schema gives `array_bound_unsupported_schema`, reported once. The diagnostics of `minItems`, `maxItems` and `uniqueItems` are independent. `uniqueItems: false` or an absent keyword gives no case. The targeted arrays are a root-level request body array (`affected_property` is the empty JSON Pointer `""`, and the negative body is the array itself) and array properties of request body objects (for example `affected_property` `/tags`), either present in the positive request body or optional and absent from it. An optional array absent from the positive body is covered only when its parent object is present in that body (the root object or a present nested object): the negative body is a deep copy of the positive body with only that array added, and the positive body is not changed. When the parent object is absent, the parent is created in the negative body only (see below). An optional array with `readOnly: true` is excluded, also when `readOnly` is declared in a locally referenced property schema, and `writeOnly: true` arrays stay eligible. Candidates, diagnostics and budgets are the same as for arrays present in the positive body, and an absent optional property whose schema reference cannot be followed produces no diagnostic. Element 0 of each present non-empty array is also visited, through its `items` schema (a local `$ref` is followed and charged): an array inside an object element, or an element that is itself an array, gets the same cases at `affected_property` `/rows/0/tags` or `/rows/0`. Other elements are not visited, so a target that exists only in a later element of a heterogeneous literal is not covered. Absent optional object properties whose subtree (through `properties`, `items` and local `$ref`) contains array bounds are materialized last, with the same value selection as positive generation (`example`, `default`, required properties), at any nesting depth and also inside element 0; the positive body is unchanged and each case gets its own copy of the created parent. A `readOnly` parent is not created. A parent with `const` or `enum` is not created and gives `array_bound_no_safe_candidate` at the literal keyword (no enum member is selected). A parent whose value cannot be built (for example an unsupported required sibling) gives one `array_bound_unsupported_schema`; an optional object with no array bounds in its subtree gives no case and no diagnostic. A schema that repeats on the creation path (recursion) is not entered again. These cases come after all other array cases, so existing case IDs and order do not change. This phase is isolated: if it exhausts the endpoint or suite case limit, or an expansion or pattern limit, all its cases are dropped, case counters are restored, the other array cases are kept, and one budget diagnostic says that optional-parent array-bound cases were skipped. Expansion and pattern counters are not restored, so those charges stay counted for later work (deterministic). After a dropped group, later endpoints continue with the remaining suite budget and get the normal suite diagnostic only when they reach the limit. Element cases are appended after all other array cases, so existing case IDs and their order do not change. When the enclosing array, or its `items` schema, declares `enum` or `const`, no element case is generated, because the changed element would also violate that literal; each such case is reported as `array_bound_no_safe_candidate` at the keyword that would have been violated, naming the literal. Literals on an object root and on object ancestors are checked on the final negative body in every phase (see the ancestor literal validation below): a candidate that would also violate such a literal is not generated and is reported as `negative_case_ancestor_literal_conflict`. Literals on an enclosing array, a root array or an `items` schema keep `array_bound_no_safe_candidate` in all phases. A present empty array (also a root body `[]`, and one inside a created parent or element) is handled last, in a fourth phase: one element is selected with the same value selection as positive generation and created in the negative body only, and the usual traversal runs on it, so an array bound below its `items` gets the same cases (for example `/rows/0/tags`). This includes optional arrays that are absent from the created element, also inside absent optional object parents of that element (for example `/rows/0/meta/tags`), for `minItems`, `maxItems` and `uniqueItems`, with local `$ref` followed, `readOnly` arrays and parents excluded and `writeOnly` arrays eligible, exactly as in the earlier phases. The phase needs an array bound in the `items` subtree; otherwise nothing is created and nothing is reported. Discovery alternates between empty arrays and absent optional parents created inside the new elements, in first-in first-out order, until no unprocessed entry is left; each entry is processed once, and a schema that repeats on its creation path is not entered again. With `maxItems: 0` no element is created and `array_bound_no_safe_candidate` is reported at `maxItems` when the `items` subtree has array bounds; an element that cannot be built (for example an unsupported required sibling) gives one `array_bound_unsupported_schema`. In this phase `const` and `enum` are checked on the final negative body, along every visited schema from the body root to the target (object ancestors, enclosing arrays, `items`, the root, and local `$ref` targets): a literal blocks a case only if it rejects that body, and a literal that accepts it (for example an `enum` member equal to the body) does not block it; a blocked case is reported at the literal keyword as `negative_case_ancestor_literal_conflict` when the rejecting literal is on an object ancestor or an object root, and as `array_bound_no_safe_candidate` when it is on an array schema (also a root array) or on an `items` schema. Phases 1-3 use the same check on their final bodies, through the same recorded lineage of visited schemas, with the target's own array node included as in phase 4; the parent a phase 3 creates keeps its own `const`/`enum` rule (not created, `array_bound_no_safe_candidate`). Phase 4 is isolated like phase 3: a case, expansion or pattern limit reached in it drops all its cases and diagnostics, restores the case counters, keeps the earlier cases, and reports one budget diagnostic that says that cases for elements of present empty arrays were skipped; expansion and pattern counters are not restored. A created parent that has its own `const`/`enum` is still not created (as in phase 3). Positive generation respects `minItems` and `maxItems`; a `uniqueItems` array with `minItems` above 1 uses distinct valid item values taken only from existing candidates (item `const`/`enum` members, `example`, `examples`, `default` and the fixed fallback values), compared with JSON Schema equality, so `1` and `1.0` are duplicates and `1` and `true` are distinct.
  - Referenced responses: `#/components/responses/<name>` references (including alias chains) are resolved lazily into `ResponseExpectation`, with the operation-level reference URI kept in `response_reference_uri`. A response reference that is missing, cyclic, or outside `#/components/responses/` skips the whole endpoint with `unsupported_response_reference`; other endpoints are unaffected. Each resolved hop counts against the expansion budget.
  - Response schema references, headers and links (Step 8.41.2): the top-level `#/components/schemas/` `$ref` chain of a response media-type schema is resolved into `ResponseExpectation.resolved_schemas_by_media_type` (reference chain, pointer of the final declaration and a detached copy of the target; nested references stay unchanged and are only indexed, see the next item), while `schemas_by_media_type` keeps the declared schema unchanged. The same conservative `$ref` sibling policy applies to OpenAPI 3.0 and 3.1: only `description`, `title`, `summary` and `x-` siblings are accepted, and any other sibling is reported without a resolved snapshot. Response headers (inline or `#/components/headers/` references, `Content-Type` ignored) are kept as `ResponseHeaderExpectation` (description, required, deprecated, schema as declared, a single `content` media type schema, `style`/`explode` only when declared, and `x-` extensions) and response links (inline or `#/components/links/` references) as `ResponseLinkExpectation` (`operationId` or `operationRef`, description, parameters and `requestBody` with runtime expressions kept literal, `server`, and `x-` extensions), both sorted by name. A header must declare exactly one of `schema` or `content` (the content map holds one media type with only a `schema`), `style` must be `simple`, and a link must declare exactly one of `operationId` or `operationRef`; link targets are not resolved. Fields the output cannot retain (`example`, `examples`, `allowEmptyValue`, `allowReserved`, any unknown field, and extensions inside a header media type) are reported, not dropped. Link server and server variable objects are shape-checked (`default` string, `enum` array of strings), in OpenAPI 3.1 an `enum` must also be non-empty and contain `default` (OpenAPI 3.0 only recommends this, so it is not enforced), and a model validation error becomes a link diagnostic. A Reference Object `description` overrides the target's description for headers and links in OpenAPI 3.1 only (the outermost reference with a description wins); a `summary` has no effect because neither object has one, and OpenAPI 3.0 ignores Reference Object siblings. Links are passive metadata: nothing is evaluated or executed and no target operation is checked. An unusable schema reference, header or link gives `unsupported_response_schema_reference`, `unsupported_response_header` or `unsupported_response_link` at the most precise pointer, is left out of the resolved data, and does not skip the endpoint or the other response expectations; diagnostics are ordered by status, then media types, headers and links, and deduplicated per endpoint by code, pointer and reference URI. Each resolved hop is charged to the endpoint expansion budget, and an exhausted budget is never converted into these diagnostics.
  - Response header schema references (Step 8.44): the top-level `#/components/schemas/` `$ref` chain of a Header Object `schema` and of the schema of its single `content` media type is resolved with the same resolver as response media-type schemas (same alias chains, reference forms and `$ref` sibling policy for OpenAPI 3.0 and 3.1). Three things are kept apart. Declared header schemas: `ResponseHeaderExpectation.header_schema` and `content_schemas` always hold the schema as declared, including any `$ref`. Resolved top-level snapshots: `resolved_header_schema` and `resolved_content_schemas` reuse `ResolvedResponseSchema` (reference chain, pointer of the final declaration and a detached copy of the target) and exist only for a successfully resolved reference, never for an inline schema. Nested references: they stay unchanged inside a snapshot, are not resolved and are not indexed (`nested_references` is always `None` for a header snapshot). The new fields are declared after the existing ones and have defaults, so existing constructors, serialized data and field order stay valid. An unusable reference (missing target, unsupported reference form, cycle or unsupported sibling) gives `unsupported_response_schema_reference` with a message starting `Response header schema reference was not resolved`, at the pointer of the offending node (`<header declaration>/schema`, `<header declaration>/content/<media type>/schema` or a component schema pointer); the header with its declared schema, the response expectation and the endpoint are kept. Diagnostics follow the existing order (status, media types, headers by name) and are deduplicated by code, pointer and reference URI. Every followed hop is charged to the endpoint and suite expansion budgets; an exhausted budget is not converted into that diagnostic and keeps the existing behavior of skipping the endpoint with `generation_expansion_budget_exceeded`. Only headers that were parsed successfully are resolved.
  - Nested response-reference metadata (Step 8.42): each resolved response schema snapshot also carries `ResolvedResponseSchema.nested_references`, a deterministic index of the local `#/components/schemas/` references nested inside the resolved schema. It is an index only: `resolved.raw` and the declared schema are unchanged, nested `$ref` values stay in place, no target schema is copied and no response is validated. The traversal is an explicit-stack depth-first walk from the final target of the top-level chain, in a fixed child order over an explicit set of schema positions: `properties` by sorted name, `items`, `additionalProperties`, `allOf`, `anyOf`, `oneOf`, `not`, and (added in Step 8.48) `prefixItems`, `patternProperties`, `dependentSchemas` and `$defs` (maps by sorted name; a map key is a name, never a schema node), `contains`, `propertyNames`, `if`, `then`, `else`, `unevaluatedProperties`, `unevaluatedItems` and `contentSchema`. Only object values at these positions are schema nodes, so `$ref`-shaped data in `example`, `examples`, `default`, `const`, `enum`, `x-` extensions and other arbitrary JSON payloads is not interpreted as a schema reference, and children that are not objects are skipped. Schema-bearing keywords outside this set, such as `definitions`, `additionalItems` and `dependencies`, are not currently traversed or indexed; a real schema reference under one of them is not data, it is only not indexed. A `$ref` below `$defs` is indexed where it is written, although no supported reference can target a `$defs` member. A target is traversed once per closure. Each entry (`NestedResponseReference`) holds the RFC 6901 pointer of the node that holds the `$ref`, the reference URI, every URI followed, the pointer of the final target and `recursive` (the target is already being traversed; a pure alias cycle is a failure, not recursion). A `$ref` that is not a string is not a reference. A reference that cannot be resolved (missing or non-local target, unsupported form, sibling keywords other than annotations, alias cycle) creates no entry: it adds one to `unresolved` (once per holder node reached) and reports `unsupported_response_schema_reference` at the holder pointer (the sibling pointer for siblings), deduplicated per endpoint by code, pointer and reference URI. States: `nested_references` is None when the snapshot was not inspected (the endpoint's metadata allowance was below the reserve of 136 cost units, so no traversal started); otherwise it is an object that is complete (`complete=True`, `stop=None`; no entries and `unresolved=0` means nothing nested, no entries and `unresolved>0` means only unresolved references) or incomplete (`complete=False` with a `stop` whose `reason` is `closure_work`, `closure_size`, `suite_work`, `endpoint_size` or `suite_size` and, when it fits, the pointer of the first unprocessed node and its `$ref`). `complete=True` means the traversal finished over the supported schema positions listed above; it does not guarantee that every `$ref` that every JSON Schema dialect permits was found. When `complete=False`, `unresolved` is a lower bound: it counts only the failures reached before the stop. The data never depends on diagnostics, which the diagnostic admission limits can suppress; an incomplete or uninspected snapshot also gives one `nested_response_schema_resolution_incomplete` diagnostic per endpoint (the first affected snapshot). Limits (deterministic counts, never time or memory): work units (a node expansion costs 1 plus its child slots; every reference resolution attempt costs 1, including failed lookups, rejected forms and alias-cycle checks; a refused operation is not executed) are limited to 4,096 per closure and 4,194,304 per suite; a closure holds at most 48 KiB of cost units; the closure cache holds at most 8 MiB of cost units, admits a closure only if it fits and never evicts (closures cut by the closure limits are cached, closures cut by the suite work limit are not, a cache hit costs no work and a rejected admission repeats the work); the output ledger holds 134,217,728 cost units shared by the endpoints in order, each endpoint receives `min(65,536, remaining // 1,000)` (1,000 is the per-endpoint case limit) and the metadata copied into the cases it really retained is charged after the endpoint. One cost unit is a UTF-8 byte of a string (plus 5 for each quote, backslash or C0 control character, which JSON escapes) or a fixed amount for the syntax around it (object 64, entry 128 plus 3 per chain element, stop 72, one more per digit of `unresolved` beyond three); the reserve is 136. Scope of the guarantee: the cost units of all non-null `nested_references` over all retained cases never exceed 134,217,728 and the ledger never goes negative, and for compact `model_dump_json()` output the cost units are an upper bound of the additional bytes compared with `"nested_references":null` (checked by tests against the installed Pydantic). This does not bound Python memory, the total JSON size of a suite, the declared and resolved schema copies that every case already holds, the closure cache (its own limit) or the work (its own limits). A snapshot without metadata is serialized as `"nested_references":null`, 25 bytes in compact JSON for every retained snapshot copy; that overhead is not budgeted, and the project uses neither `exclude_none` nor a custom serializer for it.
  - Supported `format` values (a closed set; positive generation only): `int32`, `int64` (integer, inclusive 32/64-bit ranges), `float` (number, finite, magnitude at most 3.4028234663852886e38; exact binary32 representability is not checked), `double` (number, finite), `date` (string, `YYYY-MM-DD`, real calendar date, year 0000 rejected), `date-time` (string, restricted RFC 3339 profile: full date and time, `Z` or `±HH:MM` offset, `T`/`Z` in either case, fractional seconds of one or more digits, no leap seconds, year 0000 rejected), `uuid` (string, canonical 8-4-4-4-12 hex in either case; version and variant bits are not checked), `email` (string, restricted ASCII profile: local part of letters, digits and `._%+-` without a leading, trailing or doubled dot; at least two dot-separated domain labels of letters, digits and inner hyphens (a numeric last label such as `127.0.0.1` is accepted); bracketed IP literals, quoted parts, whitespace and international names are rejected; this is not full RFC email validation) and `ipv4` (string; the value must be accepted by Python's `ipaddress.IPv4Address` and equal its canonical text, that is four decimal octets 0–255 without leading zeros, so `0.0.0.0` and `255.255.255.255` are valid; out-of-range octets, IPv6, prefixes, ports, whitespace, non-ASCII digits, integers and other non-string values are rejected, and a value is never normalized or repaired). A supported format needs its own type (a 3.1 type array uses its non-null type); a missing or different type, or a non-string `format`, gives `unsupported_schema_form` at `/format`; any other format string keeps `unsupported_schema_keyword`; `format` beside `$ref` stays unsupported. `format: password` is accepted as an annotation only, on a string schema (a 3.1 type array uses its non-null type): it never restricts or changes a value and no wrong-format case is generated, and it is not one of the nine value formats above; a missing or non-string type, or a non-string `format`, gives `unsupported_schema_form` at `/format`, and `binary` and other format strings keep `unsupported_schema_keyword`. Fixed string fallbacks are used when no `const`, `enum`, example or default is valid (`2000-01-01`, `2000-01-01T00:00:00Z` then `2000-01-01T00:00:00.000Z`, `00000000-0000-4000-8000-000000000000`, `user@example.com`, `192.0.2.1`); invalid candidates are rejected, never replaced. Integer and float ranges act as implicit numeric constraints, so a numeric boundary case that would also leave the format range is skipped with `numeric_boundary_no_safe_candidate`. Wrong-format negative cases are not generated, and string-length or enum-violation cases that cannot be built as valid formatted strings are skipped with their existing diagnostics.
  - Security scheme validation: for every scheme named by the effective security requirements (the operation `security` if it is not `None`, otherwise the API-level `security`), the scheme is looked up in `Components.security_schemes`, `#/components/securitySchemes/<name>` alias chains are followed (one path segment, percent-decoding then `~1`/`~0`, cycle detection, one expansion budget unit per followed hop), and the concrete type must be `apiKey`, `http`, `oauth2` or `openIdConnect` (`mutualTLS` only for OpenAPI 3.1). Anonymous requirements and an explicitly empty `security` look nothing up. A missing name, or an invalid, missing or cyclic reference, gives `unsupported_security_scheme_reference` at the requirement (`/security/{index}/{name}` or `/paths/{path}/{method}/security/{index}/{name}`); an unsupported type, including `mutualTLS` in OpenAPI 3.0, gives `unsupported_security_scheme` at `/components/securitySchemes/{name}`. All failures of one endpoint are collected, in requirement order and then sorted scheme name order (identical pointer and reference URI reported once), and reported together; the whole endpoint is skipped, and no alternative or scheme is dropped. An exhausted expansion budget is not such a failure: it stops the check and gives only the existing `generation_expansion_budget_exceeded` diagnostic. Responsibility boundary: the OpenAPI Parser (`openapi-spec-validator`) rejects Security Scheme Objects with missing type-specific required fields (`apiKey` `name` and `in`, `http` `scheme`, `oauth2` `flows`, `openIdConnect` `openIdConnectUrl`) and `mutualTLS` in OpenAPI 3.0; it accepts `mutualTLS` in 3.1. This is covered by real-validator tests in `tests/test_openapi_parser.py`. The Generator relies on the validated Parser → Normalizer pipeline and intentionally does not repeat these checks; it resolves references, validates the supported scheme type and validates OAuth2 scopes. OAuth2 scope validation: for a resolved `oauth2` scheme every requested scope (exact, case-sensitive match) must be declared in the `scopes` of at least one known flow (`implicit`, `password`, `clientCredentials`, `authorizationCode`; a requirement names no flow, so the union of all flows is used; other flow keys such as extensions are ignored). An undeclared scope gives `unsupported_security_scope` at the scope item (`/security/{index}/{name}/{scopeIndex}` or `/paths/{path}/{method}/security/{index}/{name}/{scopeIndex}`), with no reference URI; every invalid scope is reported in requirement, sorted scheme name and scope order, and the whole endpoint is skipped. If a directly constructed or otherwise invalid model gives a resolved `oauth2` scheme with missing or malformed flow metadata (`flows` not an object, no known flow, or a known flow that is not an object with an object `scopes`), validation fails closed with the existing `unsupported_security_scheme` code at `/components/securitySchemes/{name}` (alias target; the last followed reference is the reference URI) and the endpoint is skipped, whether or not scopes are requested. Scopes of `apiKey`, `http`, `openIdConnect` and `mutualTLS` schemes are not validated. A real-validator test in `tests/test_openapi_parser.py` records how the Parser treats an undeclared scope; the Generator does not rely on the Parser for this check. The resolved scheme is used for validation only. `GeneratedTestCase.security` still holds only scheme names and scopes: scheme definitions, credentials and secrets are not copied into cases or diagnostics.
  - Annotation objects `xml` and `externalDocs` in request schemas: checked for form only, on every schema the Generator checks, and never used to build or change a value. Allowed fields: `xml`: `name`, `namespace`, `prefix`, `attribute`, `wrapped`; `externalDocs`: `url`, `description`; `x-` extensions are allowed inside both objects. `xml.wrapped` needs `type: array` on the same schema (a 3.1 type list that includes `array` counts), `xml.namespace` must be an absolute URI, and `externalDocs.url` an absolute URL or a relative URI reference (RFC 3986 syntax: ASCII only, port at most 65535). `xml` or `externalDocs` beside `$ref` gives `unsupported_schema_reference_siblings` at the annotation field. An unknown field or wrong field type gives `unsupported_schema_form` at that field pointer; an empty or malformed URI in `xml.namespace` or `externalDocs.url` gives it at the URI field pointer; a missing `externalDocs.url` gives it at the `externalDocs` object pointer; `xml.wrapped` on a schema that is not an array gives it at the `xml.wrapped` pointer. The Generator performs these checks itself because `openapi-spec-validator` enforces no URI formats in either version, checks the structure of `xml` and `externalDocs` differently in OpenAPI 3.0 (checked) and 3.1 (not checked), and does not check where `wrapped` is used (recorded in `tests/test_openapi_parser.py`). Because of that difference, an unknown field, a wrong field type or a missing `externalDocs.url` already fails in the Parser for 3.0 documents, so the Generator diagnostic for these is reachable only in 3.1; the URI, `wrapped` and `$ref` sibling diagnostics apply to both versions.
  - Request media type selection (request bodies): `application/json`, `application/json; charset=utf-8` and concrete JSON structured syntax suffix types (Step 8.43) are supported. A `+json` type is `type/subtype` where both names are non-empty ASCII tokens (the full RFC 7230 `tchar` set, so no spaces, `/` inside a name or non-ASCII characters; a type or a name before `+json` that is exactly `*` is a wildcard and is rejected, while `*` inside a longer name such as `application/vnd.x*y+json` is an ordinary token character) and the subtype is a non-empty name followed by `+json` (for example `application/vnd.api+json`, `application/problem+json`, `application/hal+json`); the top-level type is not restricted to `application`. The type, subtype and parameter name are case-insensitive, spaces and tabs around `;` and `=` are ignored, and the `utf-8` value may be quoted; the only accepted parameter is a single `charset=utf-8`, for `+json` types as well. XML, `text/plain`, form and multipart types, `*/*`, `application/*`, `*/*+json`, `application/*+json`, `+json` types with another parameter or charset, and empty or malformed keys are unsupported. One declaration is selected per body by priority: (1) a single plain `application/json` key, otherwise (2) a single `application/json; charset=utf-8` key, otherwise (3) a single `+json` key without parameters, otherwise (4) a single `+json` key with `charset=utf-8`. Several keys of the winning priority (for example `application/json` and `Application/JSON`, or `application/vnd.api+json` and `application/problem+json`) are ambiguous: nothing is selected and `ambiguous_request_media_type` is reported at the body `content` pointer. The selection depends only on the declared keys, never on their order, and the baseline and every negative and valid-edge step use it, so they all use the selected declaration's own schema and pointers, and `GeneratedBody.media_type` is the declared key verbatim. Every other declaration of the body is reported with `request_media_type_ignored` at `<body>/content/<key>` (in sorted key order, before a diagnostic about a selected optional body) and never skips the endpoint. If a later failure skips the endpoint after a media type was selected (a failing required body, an unresolvable response reference or a security scheme failure, all of the security issues included), the ignored declarations are still reported, before the failure; no other baseline diagnostic is carried, and an exhausted budget still discards the baseline step together with them; `encoding` is checked on the selected declaration only. With no supported key the existing `unsupported_request_media_type` (at `<body>/content`) applies: a required body skips the endpoint and an optional body keeps a body-less baseline. Case IDs do not contain the media type.
  - Valid boundary-edge cases (positive, request bodies): after all negative cases of an endpoint, the numeric and string valid-edge steps add one `positive` case per distinct valid edge, built from the baseline body with one property replaced and checked against the whole request body schema. Numeric: the value at or just inside `minimum`, `maximum`, `exclusiveMinimum` or `exclusiveMaximum` (the nearest valid value inside the bound, honouring `multipleOf`, whole numbers for integers and the bound's decimal precision, using Decimal arithmetic); if no safe value exists, or the changed body is not valid, `valid_boundary_no_safe_candidate` is reported at the bound keyword. String: `"x" * n` for `minLength` or `maxLength` (n at most 100); a target that cannot produce a valid body is skipped without a diagnostic. `const`/`enum` schemas and values equal to the baseline are skipped. Variants are `numeric-valid-edge:<property pointer>:<constraint>:<value key>` and `string-valid-edge:<property pointer>:<constraint>:<length>`; provenance ends with `valid_boundary_edge:<constraint>:<property pointer>`. The body steps and the scalar parameter step below are the only ones that use the validation budget below.
  - Optional scalar parameter positive cases (Step 8.53): step `optional_parameter_inclusion`, the last step of an endpoint (after `parameter_valid_edge`, so every earlier case keeps its ID, position and priority under the case limits). The baseline still omits optional parameters. For each optional `query`, `header` or `cookie` parameter that the baseline did not report as unsupported (a direct schema, or one reached through a local parameter `$ref`, a schema `$ref` or an alias chain, accepted by the same schema check as the baseline), one `positive` case is the baseline plus that one parameter, inserted at its declaration position among the baseline parameters. Its value is chosen by the baseline's own logic (`_parameter_examples` and `_select_value`: valid example, `const`/`enum` member, `default`, then the deterministic fallback), so it satisfies the whole supported schema. The case copies the baseline's other parameters, body, security and response expectations, and `violated_constraint` and `affected_property` are `None`. Variant `optional-parameter:<location>:<len(name)>:<name>`; provenance is the baseline provenance, then the parameter, schema, reference and candidate pointers (as for the baseline value) and `optional_parameter_included:<location>:<name>`. Cases come in declaration order, one parameter each, never combinations. Skipped without a new diagnostic: optional parameters with an unsupported schema (already reported by the baseline with `optional_parameter_unsupported_schema`), reserved headers, and a parameter whose value would be `null` (TD-001). A supported schema for which no value can be built is reported with the code of the failure and gives no case. Path parameters are always required, so none is included. The step runs only on the baseline: the body-omitted case gets no inclusion variants. Following a local Parameter Object or schema `$ref` costs expansions as everywhere else (the optional-parameter schema check follows the schema reference chain once, and the step reuses that result for the value selection and the provenance, so the step pays one expansion per schema hop), and the step is all-or-nothing under the case, expansion and diagnostic limits. Out of scope: combinations of optional parameters, array/object parameters, `style`/`explode`, `content`, new schema keywords or formats.
  - Scalar parameter valid boundary-edge cases (Step 8.52): step `parameter_valid_edge` (after `numeric_valid_edge` and `string_valid_edge`; the optional-parameter step `optional_parameter_inclusion` of Step 8.53 runs after it, so the order is `parameter_valid_edge` → `optional_parameter_inclusion`). It covers the scalar `path`, `query`, `header` and `cookie` parameters that the baseline holds, that is required and path parameters (never an optional parameter: no inclusion variants), with a direct schema or one reached through a local parameter `$ref`, a schema `$ref` or an alias chain, of type `integer`, `number` or `string` (`[T, null]` and 3.0 `nullable` included). One `positive` case replaces the value of exactly one parameter in place and copies the other parameters, the body, the security and the response expectations. Numeric: the value at or just inside `minimum`, `maximum`, `exclusiveMinimum` or `exclusiveMaximum`, with the body rules (3.0 boolean and 3.1 numeric exclusive forms; only the keyword that owns the effective bound of its side, so a weaker bound gives no case; `multipleOf`, whole numbers for integers, the nearest float for numbers, the numeric `format` ranges); if no safe value exists, or the value does not satisfy the whole parameter schema, `valid_boundary_no_safe_candidate` is reported at `<resolved schema pointer>/<constraint>`. String: `"x" * n` for `minLength` or `maxLength` (n at most 100); an edge that does not satisfy the whole schema (for example because of `pattern`) is skipped without a diagnostic. An empty string (`minLength: 0`) is generated for header and cookie parameters, for a query parameter only when its resolved Parameter Object (also a referenced one) has `allowEmptyValue: true` (absent or `false` gives no empty edge), and never for a path parameter, whatever `allowEmptyValue` says. A value equal to the baseline value, a `const`/`enum` schema and a reserved header are skipped. Variants are `parameter-numeric-valid-edge:<location>:<len(name)>:<name>:<constraint>:<value key>` and `parameter-string-valid-edge:<location>:<len(name)>:<name>:<constraint>:<length>`; provenance is the baseline provenance, the parameter and schema pointers (as for the Step 8.51 cases) and `valid_boundary_edge:<constraint>:parameter:<location>:<name>`. Limits: no array or object parameters, `style`/`explode`, `content`, optional-parameter inclusion variants, `enum`/`const` edges, boolean parameters and no new formats; null handling is tracked by TD-001. The step uses the case, expansion and validation budgets like the other valid-edge steps. Following a local Parameter Object `$ref` costs one expansion per hop in the shared parameter resolver (charged after the target is found, as for schema references; a cycle, a missing target or an unsupported form is reported without a charge for the failed hop), so the baseline and every step that resolves the parameter pay for each hop again, and exhausting the budget drops the running step as a whole without refunding the charges. Since the baseline already holds one end of the range for many schemas, often only one edge case is added.
  - Deterministic generation budgets (private constants in `generator.py`, counted work only, no time or memory limits): 10,000 resolved `$ref` expansions per endpoint and 100,000 per suite; 1,000 cases per endpoint and 50,000 per suite; 100 diagnostics per endpoint and 5,000 per suite; 2,000 pattern evaluations and 500,000 weighted pattern work units per endpoint and 20,000 evaluations and 4,000,000 work units per suite (each distinct pattern and candidate pair is charged once per run); 600,000 validation work units per endpoint and 4,800,000 per suite. One validation work unit is one entry into `_matches` or `_check_schema` made by a valid-edge step (body or scalar parameter) (a followed `$ref` also costs one expansion). Exhausting an expansion, case, pattern or validation budget drops the running generation step as a whole (evaluations and units are not refunded) and stops the endpoint (or the suite) with `generation_expansion_budget_exceeded`, `generation_case_budget_exceeded`, `generation_pattern_budget_exceeded` or `generation_validation_budget_exceeded`; an endpoint limit lets the next endpoint continue, a suite limit stops all later endpoints. Excess ordinary diagnostics are replaced by one `generation_diagnostic_budget_exceeded` summary.
  - Failure isolation: each generation step is all-or-nothing. An unsupported schema in one negative step is reported as a diagnostic and the next negative steps for the endpoint still run. A failing positive baseline skips the endpoint.

### Current work

Phase 4 — Deterministic Test Generation Engine is completed; it was closed with the approval of the Product Owner after Step 8.53. It implements a bounded subset of the original proposal (see above), and the items below keep their status as planned, deferred or accepted limitations (see `TECHNICAL_DEBT.md`). Phase 5 — Test Execution Engine is the next planned phase and has not started. The architecture proposal is in `docs/TEST_GENERATION_ENGINE_PROPOSAL.md`. Keep it separate from parsing, normalization, execution, scheduling, and AI functionality.

Planned, not yet implemented in the generator:

- Copying or validating the targets of references nested inside a resolved response schema (they are only indexed, within the limits above), and resolving or indexing references nested inside a resolved response header schema snapshot (the top-level header schema references are resolved, Step 8.44).
- Schema keywords outside the supported set (for example any `format` other than the closed set and `password` above, `patternProperties`, and `pattern` values outside the supported subset) and composition keywords (`allOf`, `oneOf`, `anyOf`, `not`); they produce diagnostics and no cases.
- Request media types other than `application/json`, `application/json; charset=utf-8` and concrete `+json` types, media type `encoding` on the selected declaration, non-primitive parameter schemas, and parameter `content`. For an optional parameter these are reported with `optional_parameter_unsupported_schema` and the parameter is omitted. The baseline itself checks only the schema form and keywords of an omitted optional parameter. The optional parameter inclusion step (Step 8.53, below) additionally builds a value for each supported optional parameter, so a supported optional parameter whose value constraints cannot be satisfied is reported there with the code of the failure (for example `contradictory_schema_constraints` or `no_positive_schema_value`); invalid examples are ignored and the deterministic value is used.
- References outside `#/components/{parameters,requestBodies,responses,schemas,securitySchemes}/` (external references, `$defs`, anchors).
- Resolving Example Object references (`#/components/examples/`) and retrieving `externalValue`; such examples are skipped as candidates and no network request is made to obtain example values.
- Type-specific required fields (for example `apiKey` `name` and `in`) are not planned Generator work: the OpenAPI Parser already enforces them (see the security scheme responsibility boundary above). Authentication itself belongs to the later Test Execution Engine.
- Contract validation of responses, which belongs to the later Test Execution Engine.

### Phase 5 — Test Execution Engine (in progress)

Phase 5 is not complete (see `docs/ROADMAP.md`). Implemented and verified in the code:

- `backend/app/services/request_preparation/`: `prepare_case` returns a `PreparedCase` or raises `RequestPreparationError`; nothing is partially prepared.
- `backend/app/services/http_execution/`: `ExecutionConfig`, `execute_prepared_case` (`executor.py`), `execute_suite` and the run models (`suite_execution.py`, `run_models.py`), and `pinned_transport.py`. Fixed policies: no redirects, no retries, no environment variables, HTTP/1.1. A result never says whether a test passed. Failure results keep a fixed message and the exception class name only.
- `execute_suite` takes an explicit `base_url`, runs cases one by one in suite order, sends every HTTP method as prepared, and is limited to 50,000 cases. Only `ParameterResolutionError` and `RequestPreparationError` are converted to a `PreparationFailure`; other exceptions propagate.
- DNS pinning (ADR-013): `PinnedNetworkBackend` resolves with `getaddrinfo` once per new connection, connects in resolver order with fallback and keeps the full socket address (an IPv6 scope id too). `PinnedTransport` is used only when no proxy is configured; with `proxy_url` the client uses httpx's own proxy transport and nothing is pinned. The URL is unchanged, so `Host`, TLS SNI and hostname verification keep the original name. No address range is refused.
- The pinned transport depends on two internals, both isolated in `pinned_transport.py` and guarded by contract tests in `tests/test_http_execution_pinning.py`: `httpx.HTTPTransport._pool` and `httpcore._backends.sync.SyncStream`. They were checked with httpx 0.28.1 and httpcore 1.0.9, so `httpcore` is pinned in `requirements.txt`. Change these versions only after re-checking them.
- Connection failures are classified in `executor._classify`, for example `dns_resolution_failed`, `connection_failed`, `connect_timeout`, `tls_certificate_invalid`. A `UnicodeError` from an invalid host name raised before a response counts as `dns_resolution_failed` in the `connect` phase.
- The TLS tests create their certificate with `tests/tls_certificates.py` (the `cryptography` package), not with an external `openssl` program.

- Authentication (ADR-014, `http_execution/authentication.py`): `AuthenticationCredentials` (`ApiKeyCredential`, `BearerCredential`, `BasicCredential`, keyed by scheme name) is the separate `credentials` argument of `execute_suite`. `_run_case` calls `resolve_authentication` (uses `case.security` and `api.components.security_schemes`; returns `None` when no authentication is involved) and `apply_authentication` (conflicts, builds `WireAuthentication`) after `prepare_case`, then `execute_prepared_case(prepared, config, authentication=wire)`; without authentication the old call is made unchanged. The executor adds the wire values to the request only (headers after prepared headers, cookies after prepared cookies, query after the prepared query), checks fidelity against them, records `AuthenticationPlan` in `ExecutionResult.authentication`, and sets `HttpResponse.url` to the prepared URL. Failures use `PreparationFailure(source="authentication")` with the five `authentication_*` codes. Run-level structural errors raise `CredentialConfigurationError`; everything that depends on the case is per case. The helper names `_TOKEN`, `_COOKIE_VALUE`, `_MANAGED_HEADERS` and `_TRANSPORT_HEADERS` are imported from request preparation so that the header and cookie rules stay in one place.

Not implemented: response validation, run-level controls, result storage, authentication for OAuth2, OpenID Connect, mutualTLS and other HTTP schemes, SSRF protection and target authorization.

### Known limitations of implemented features

Array Bounds Generation is implemented (see above). Its documented limits, also listed in `docs/ROADMAP.md`:

- Only element index 0 of an array is traversed.
- Exactly one element is inserted into an initially empty array.
- An absent optional parent with `const` or `enum` is not created (no enum member is selected).
- For a `uniqueItems` array, `minItems`/`maxItems` violations that need more than one item are not generated, because distinct valid item values are not synthesized (details in the array-bound description above).
- Positive generation does not synthesize new integer or string sequences for a `uniqueItems` array, so too few distinct candidates (for example `minItems: 3` for strings or booleans, a one-value `enum`, `const`, object or array items, `items: true`, a `uuid` without examples) give `no_positive_schema_value` and skip the endpoint.
- Ancestor literal validation checks only the schemas visited by the generator's existing traversal (root, ancestors, local `$ref` targets); a literal that is not on the visited path is not checked.
- Phase 4, Step 1/8 (schema generation safety). Diagnostics added, all with stable codes and a JSON Pointer to the keyword:
  - `numeric_value_too_large`: an integer `minimum`, `maximum`, `exclusiveMinimum`, `exclusiveMaximum` or `multipleOf` of more than 4,300 decimal digits (exactly 4,300 digits is accepted). The generator keeps exact `Decimal`/`Fraction` arithmetic and never converts such a value to text, so no raw `ValueError`/`OverflowError` can escape.
  - `contradictory_schema_constraints`: the schema itself cannot be satisfied (`minimum` above `maximum`, an equal pair with an exclusive bound, `minLength` above `maxLength`, `minItems` above `maxItems`, an integer range with no integer, or a `multipleOf` with no multiple in the range). Reported only for a schema with one non-null `type`, on the positive path.
  - `schema_generation_limit_exceeded`: the schema is satisfiable, but `minLength` or `minItems` is above the generator limit of 100 characters or items. This is a generator limit, not a schema error.
  - Unsupported keywords in parts of a request schema that generated requests omit (optional properties, `items` when `minItems` is missing or 0, the `additionalProperties` schema, also through local `$ref`) are reported with the usual `unsupported_schema_composition` / `unsupported_schema_keyword` codes, with the pointer of the keyword and a message that says no test case covers it. Request `readOnly` properties are skipped; unusable references and schemas deeper than 32 levels are ignored silently here. These diagnostics follow the negative steps and never repeat a (code, pointer) pair already reported for the endpoint. Scanning does not use the reference expansion budget; it has its own limit of 10,000 resolved schema references per endpoint, and each distinct reference (including a cyclic or missing one) is resolved once per scan and reused. If the limit is reached, the issues already found are kept and `omitted_schema_scan_incomplete` is reported at the request schema pointer, last, to say that the rest of the omitted parts was not inspected; generated cases are not affected. Baseline generation, case IDs and case order do not change.
  - Not supported by this step: contradiction checks for optional properties, `pattern` or `format` contradictions, and any composition (`allOf`, `oneOf`, `anyOf`, `not`) or `contains` evaluation.

### Ancestor literal conflict validation (all object-oriented negative steps)
- Applies to required property, wrong type, string boundary, numeric boundary, enum/const and Array Bounds phases 1-4. For each candidate, the `const`/`enum` of the root and of every strict ancestor object on the path (present or absent optional ancestors, resolved `$ref` targets, enclosing arrays and `items`) is checked against the final negative body with the same equality as positive validation. A literal that accepts the changed body does not block the candidate.
- The target schema itself is excluded for wrong type and enum/const, because violating its own constraint is the purpose of the case. Array Bounds phases 1-4 also include the target array's own node, as phase 4 always did; for phases 1-3 the array's own literal is already honored when the candidate is chosen, so it yields `array_bound_no_safe_candidate` at the bound keyword and the lineage check on that node is a consistency guard.
- A blocked candidate produces no case. The object-oriented steps, and Array Bounds blocks caused by an object root or object ancestor, report `negative_case_ancestor_literal_conflict` (source pointer: the literal keyword; message names the constraint and the property). Array Bounds blocks caused by an array schema, a root array or an `items` schema keep `array_bound_no_safe_candidate`. Blocked candidates do not consume the endpoint or suite case budget: the required-property step filters them before pre-charging, and the other steps validate the body before the case is counted.
- The diagnostics use the normal per-endpoint and per-suite diagnostic limits and the `generation_diagnostic_budget_exceeded` summary; cases are never affected.
- The lineage is captured while the existing traversal runs; no schema is traversed or `$ref` resolved again, so expansion counters are unchanged. IDs and order of retained cases, and schemas without literals on the path, are unchanged.

## 13. Git and Change Management

Before starting work:

```powershell
git status --short
git branch --show-current
git log -5 --oneline
```

Before modifying a file, inspect its current contents and relevant tests.

After implementation:

```powershell
git diff --check
git diff --stat
git diff
```

Do not reset, discard, overwrite, or revert the owner's existing uncommitted changes.

Never assume that all local changes belong to your task.

Do not commit or push unless explicitly requested.

When reporting changes, distinguish between:

- Modified working-tree files.
- Committed changes.
- Pushed changes.

## 14. General Engineering Principles

Prioritize:

1. Correctness.
2. Predictable behavior.
3. Clear separation of responsibilities.
4. Testability.
5. Maintainability.
6. Simplicity.

Avoid premature abstraction and overengineering.

The goal is a working, reliable product, not an unnecessarily complicated framework.

When choosing between a small understandable implementation and a complex generalized solution, prefer the simpler solution unless the requirements justify the complexity.

**Most important rule: implement what the product needs now, preserve the architecture needed for its next stages, and do not spend excessive time solving hypothetical future problems.**
