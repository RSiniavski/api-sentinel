# Technical Debt Register

This file lists consciously deferred technical debt: known limits, compromises and postponed work that the project has decided to accept for now. It is not a task list and not a roadmap (see `docs/ROADMAP.md`).

## Rules

- Add an item only when the decision to defer is documented (in this repository or by the product owner). Do not register every `TODO`/`FIXME`.
- Priority is `Low`, `Medium` or `High`, or `Not assigned` when no decision exists.
- Do not delete resolved items. Set `Status: Resolved`, and add the commit or step that resolved it.
- Statuses: `Deferred`, `Accepted limitation` (no plan to change unless the stated condition occurs), `Resolved`.

## Register

### TD-001 — Explicit Null Handling in Parameter Test Generation

- **Status:** Deferred
- **Priority:** Low
- **Area:** Test Generation / Parameter Serialization
- **Description:** Review how `null` is interpreted during parameter test generation. Distinguish an actual null value from the literal string `"null"`. Account for HTTP serialization differences across path, query, header and cookie parameters, as well as OpenAPI 3.0 and 3.1 nullability semantics.
- **Reason for deferral:** Confirmed by the product owner as low priority and outside the scope of the scalar parameter negative cases (Step 8.51).
- **Acceptance criteria:**
  - Actual null and the literal string `"null"` are treated as distinct values.
  - Parameter serialization behavior is explicitly considered.
  - Both variants are tested where technically representable.
  - No misleading negative test cases are generated.
- **Related files/components:** `backend/app/services/test_generation/generator.py` (parameter generation), `tests/test_parameter_negative_cases.py`.

### TD-002 — OpenAPI 3.1 `$anchor` references rejected by the installed validator

- **Status:** Deferred
- **Priority:** Not assigned
- **Area:** Parser / OpenAPI validation
- **Description:** The installed `openapi-spec-validator` raises `Unresolvable` for a valid-looking OpenAPI 3.1 component `$anchor` reference, although the local reference syntax filter accepts it. Anchors are therefore not supported end to end. The Generator also lists anchors as unsupported references.
- **Reason for deferral:** The product decision about supporting `$anchor` has not yet been made. `docs/API_MODEL_CONTRACT.md` §10 (item 5) leaves open whether anchors stay unsupported or validator support is added as separate Parser work. Until then the current behavior is kept.
- **Acceptance criteria:**
  - The product decision (anchors unsupported, or supported) is recorded.
  - Validator support is implemented only if support is approved. In that case a document with a referenced 3.1 `$anchor` passes the Parser, and the test that records the limitation is updated.
- **Related files/components:** `tests/test_openapi_parser.py` (`test_real_validator_does_not_support_openapi_31_local_anchor`), `docs/API_MODEL_CONTRACT.md` §10, `docs/API_MODEL_NORMALIZER_PROPOSAL.md`.

### TD-003 — Documented limits of Array Bounds Generation

- **Status:** Accepted limitation
- **Priority:** Not assigned
- **Area:** Test Generation / Array bounds
- **Description:** The feature is implemented and the following limits are documented:
  - Only element index 0 of an array is traversed.
  - Exactly one element is inserted into an initially empty array.
  - An absent optional parent with `const` or `enum` is not created.
  - For `uniqueItems`, `minItems`/`maxItems` violations that need more than one item are not generated, because distinct valid item values are not synthesized.
  - Positive generation does not synthesize new integer or string sequences for a `uniqueItems` array, so too few distinct candidates give `no_positive_schema_value` and skip the endpoint.
- **Reason for deferral:** `docs/ROADMAP.md` describes these as documented limits, not missing core functionality.
- **Acceptance criteria (accepted behavior):**
  - Within these limits the generator stays deterministic and produces no case that could be misleading: when no safe candidate exists, it reports `array_bound_no_safe_candidate` (or `no_positive_schema_value` for the positive case) instead of an unsafe case.
  - The limits stay documented in `AGENTS.md` and `docs/ROADMAP.md`.
  - Expanding any of these capabilities requires an explicit scope decision and appropriate tests.
- **Related files/components:** `backend/app/services/test_generation/generator.py`, `AGENTS.md` ("Known limitations of implemented features"), `docs/ROADMAP.md`.

### TD-004 — Ancestor literal validation covers only visited schemas

- **Status:** Accepted limitation
- **Priority:** Not assigned
- **Area:** Test Generation / Negative cases
- **Description:** Validation of ancestor `const`/`enum` literals is intentionally limited to the schemas visited by the existing traversal (root, ancestors, local `$ref` targets). A literal that is not on the visited path is not checked.
- **Reason for deferral:** Documented as a limit of Ancestor literal validation (Step 8.37).
- **Acceptance criteria (accepted behavior):**
  - Validation stays limited to the currently visited schemas.
  - Blocked candidates are not generated and are reported as `negative_case_ancestor_literal_conflict` (or `array_bound_no_safe_candidate` where documented). They do not consume case budgets, and the diagnostics use the existing diagnostic limits.
  - Expanding the traversal requires an explicit scope decision and appropriate tests.
- **Related files/components:** `backend/app/services/test_generation/generator.py`, `AGENTS.md`, `docs/ROADMAP.md` (Ancestor literal validation).

### TD-005 — `Schema.raw` is only shallowly immutable

- **Status:** Accepted limitation
- **Priority:** Not assigned
- **Area:** API Model
- **Description:** The API Model keeps `Schema.raw` as regular JSON-compatible dictionaries and lists. Input is deep-copied on construction and stored values are treated as read-only by convention, and `copy_raw()` gives a mutable copy. Direct nested mutation is still technically possible, because a frozen Pydantic model is only shallowly frozen.
- **Reason for deferral:** `docs/API_MODEL_CONTRACT.md` §10 (item 1): revisit only if consumers need enforced deep immutability.
- **Acceptance criteria:**
  - Deep immutability is enforced (or an immutable representation is used) without changing the serialized form.
  - Existing model and serialization tests still pass.
- **Related files/components:** `backend/app/services/openapi/models.py`, `docs/API_MODEL_CONTRACT.md` §10, `docs/API_MODEL_NORMALIZER_PROPOSAL.md` §3.
