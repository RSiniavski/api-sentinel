"""Deterministic positive-baseline generation orchestration."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from contextvars import ContextVar
from copy import deepcopy
import ipaddress
import math
import re
from datetime import date
from decimal import Decimal, InvalidOperation, localcontext
from fractions import Fraction
from functools import lru_cache
from hashlib import sha256
from types import MappingProxyType
from typing import Any, NamedTuple
from urllib.parse import unquote

from pydantic import ValidationError

from app.services.openapi.uri_references import _is_valid_absolute_uri, _is_valid_uri_reference
from app.services.openapi.models import (
    ApiModel,
    Endpoint,
    LocalReference,
    MediaType,
    NormalizationResult,
    Parameter,
    ParameterReference,
    RequestBody,
    Response,
    Schema,
    SecurityRequirement,
    SecurityScheme,
    Server,
)
from app.services.test_generation.models import (
    GeneratedBody,
    GeneratedParameterValue,
    GeneratedTestCase,
    GeneratedTestSuite,
    GenerationDiagnostic,
    LinkRequestBody,
    NestedResponseReference,
    NestedResponseReferences,
    NestedResponseStop,
    ResolvedResponseSchema,
    ResponseExpectation,
    ResponseHeaderExpectation,
    ResponseLinkExpectation,
)

_PRIMITIVE_TYPES = {"string", "integer", "number", "boolean", "null"}
_JSON_TYPES = _PRIMITIVE_TYPES | {"object", "array"}
_SCHEMA_KEYS = {
    "type", "nullable", "enum", "const", "example", "examples", "default",
    "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf",
    "minLength", "maxLength", "minItems", "maxItems", "uniqueItems",
    "properties", "required", "items", "readOnly", "writeOnly", "title",
    "description", "deprecated", "format", "additionalProperties", "pattern",
    "xml", "externalDocs",
}
# Annotation-only Schema Object fields (OpenAPI 3.0 and 3.1). They are checked
# for form and never affect a generated value, case ID, order or provenance. Each
# maps the allowed field names to their JSON type; `x-` extensions are allowed.
_XML_FIELDS = {
    "name": str, "namespace": str, "prefix": str, "attribute": bool, "wrapped": bool,
}
_EXTERNAL_DOCS_FIELDS = {"url": str, "description": str}
# Fields that must also be URIs: the XML namespace is an absolute URI, and the
# documentation URL is a URL or a relative reference (the OpenAPI meta-schemas use
# `format: uri` and `format: uri-reference`). The OpenAPI validator does not enforce
# either format, so the generator checks the syntax itself.
_XML_URI_FIELDS = {"namespace": (_is_valid_absolute_uri, "an absolute URI")}
_EXTERNAL_DOCS_URI_FIELDS = {
    "url": (_is_valid_uri_reference, "a URL or a relative URL reference")
}
_COMPOSITIONS = {"allOf", "oneOf", "anyOf", "not"}

# The closed set of supported `format` values and the one schema type each
# requires. Any other format string stays an unsupported schema keyword.
_FORMAT_TYPES = {
    "int32": "integer",
    "int64": "integer",
    "float": "number",
    "double": "number",
    "date": "string",
    "date-time": "string",
    "uuid": "string",
    "email": "string",
    "ipv4": "string",
}
# `password` is a UI hint in both supported OpenAPI versions, not a constraint.
# It is accepted on string schemas only and does not restrict or change a value.
_ANNOTATION_FORMATS = {"password": "string"}
_FLOAT_MAX = 3.4028234663852886e38
# Inclusive implicit numeric ranges. `double` only requires a finite value.
_FORMAT_RANGES = {
    "int32": (Decimal(-(2**31)), Decimal(2**31 - 1)),
    "int64": (Decimal(-(2**63)), Decimal(2**63 - 1)),
    "float": (Decimal(-_FLOAT_MAX), Decimal(_FLOAT_MAX)),
}
# Fixed string fallbacks, tried in order; the first that passes _matches wins.
_FORMAT_FALLBACKS = {
    "date": ("2000-01-01",),
    "date-time": ("2000-01-01T00:00:00Z", "2000-01-01T00:00:00.000Z"),
    "uuid": ("00000000-0000-4000-8000-000000000000",),
    "email": ("user@example.com",),
    "ipv4": ("192.0.2.1",),
}
_DATE_PATTERN = re.compile(r"([0-9]{4})-([0-9]{2})-([0-9]{2})")
_DATE_TIME_PATTERN = re.compile(
    r"([0-9]{4})-([0-9]{2})-([0-9]{2})[Tt]([0-9]{2}):([0-9]{2}):([0-9]{2})"
    r"(?:\.[0-9]+)?(?:[Zz]|[+-]([0-9]{2}):([0-9]{2}))"
)
_UUID_PATTERN = re.compile(
    r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}"
)
_EMAIL_LOCAL_PATTERN = re.compile(r"[A-Za-z0-9._%+-]+")
_EMAIL_LABEL_PATTERN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?")
_MAX_DEPTH = 32
_MAX_COLLECTION_SIZE = 100
# CPython refuses to convert an integer with more than 4,300 decimal digits to text
# (and back) by default, so a larger integer cannot be serialized or reported. A
# numeric schema keyword above this size is diagnosed instead of being processed.
_MAX_INTEGER_DIGITS = 4300
_INTEGER_LIMIT = 10**_MAX_INTEGER_DIGITS
_SCHEMA_REFERENCE_PREFIX = "#/components/schemas/"
_SCHEMA_REFERENCE_ANNOTATIONS = {"description", "title", "summary"}
# Component schemas for the generation call in progress. Set by
# generate_test_suite so the private schema helpers can follow local references
# lazily without changing their signatures.
_SCHEMA_COMPONENTS: ContextVar[Mapping[str, Schema]] = ContextVar(
    "_SCHEMA_COMPONENTS", default=MappingProxyType({})
)


# Deterministic resource limits. They count work, never time or memory, so the
# same input always produces the same output. Expansions are resolved local
# schema references, which are the only way a small document can describe an
# exponentially large schema graph.
_MAX_ENDPOINT_EXPANSIONS = 10_000
_MAX_SUITE_EXPANSIONS = 100_000
# The scan for unsupported schemas in omitted locations (_omitted_schema_issues) has its
# own limit, so it never uses the expansion budget above. It counts the references that
# one scan of one request schema resolves; every distinct reference is resolved once.
_MAX_OMITTED_SCAN_REFERENCE_STEPS = 10_000
_MAX_ENDPOINT_CASES = 1_000
_MAX_SUITE_CASES = 50_000
_MAX_ENDPOINT_DIAGNOSTICS = 100
_MAX_SUITE_DIAGNOSTICS = 5_000
# Pattern evaluations are regular-expression searches of a distinct
# (pattern, candidate) pair. Each one is charged once per generation run, both
# as one evaluation and as a weighted amount of work (see _pattern_work).
_MAX_ENDPOINT_PATTERN_EVALUATIONS = 2_000
_MAX_SUITE_PATTERN_EVALUATIONS = 20_000
# Work units are deterministic accounting units of a nominal microsecond scale,
# not a conversion to execution time. The calibration is empirical (CPython
# 3.13, one machine, see _pattern_work); the limits are not a hard wall-clock
# guarantee.
_MAX_ENDPOINT_PATTERN_WORK = 500_000
_MAX_SUITE_PATTERN_WORK = 4_000_000
_PATTERN_WORK_UNIT = "pattern work units"
# Validation work is the schema traversal that the valid-edge steps do to prove a
# candidate body is valid. One unit is one entry into _matches (one value node
# checked) or one entry into _check_schema (one schema node checked) made on
# behalf of such a step; see _ValidationMeter. The limits are enforced only on
# these deterministic counts, never on time. The limits were chosen from one
# measurement in one environment (CPython 3.13, one machine, roughly 5
# microseconds per unit). That figure is not a runtime guarantee or a
# performance SLA. The suite limit is eight times the endpoint limit, the same
# ratio as the pattern work limits.
_MAX_ENDPOINT_VALIDATION_UNITS = 600_000
_MAX_SUITE_VALIDATION_UNITS = 4_800_000
_VALIDATION_UNIT = "validation work units"
_EXPANSION_BUDGET_CODE = "generation_expansion_budget_exceeded"
_CASE_BUDGET_CODE = "generation_case_budget_exceeded"
_DIAGNOSTIC_BUDGET_CODE = "generation_diagnostic_budget_exceeded"
_PATTERN_BUDGET_CODE = "generation_pattern_budget_exceeded"
_VALIDATION_BUDGET_CODE = "generation_validation_budget_exceeded"
_ANCESTOR_LITERAL_CODE = "negative_case_ancestor_literal_conflict"
_VALID_EDGE_CODE = "valid_boundary_no_safe_candidate"
_STRING_EDGE_CONSTRAINTS = ("minLength", "maxLength")
_NUMERIC_EDGE_CONSTRAINTS = ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum")


class _GenerationBudget:
    """Mutable counters for exactly one generate_test_suite call."""

    def __init__(self) -> None:
        self.suite_expansions = 0
        self.suite_cases = 0
        self.suite_diagnostics = 0
        self.suite_suppressed = 0
        self.suite_pattern_evaluations = 0
        self.suite_pattern_work = 0
        self.suite_validation_units = 0
        # Results of the (pattern, candidate) pairs already evaluated in this
        # run. It lives on the budget, never at module level, so charges cannot
        # depend on an earlier generation call.
        self.pattern_memo: dict[tuple[str, str], bool] = {}
        # Outcomes of the URI checks of xml.namespace and externalDocs.url, keyed by the
        # check function (the validation kind) and the exact string. The same schema is
        # checked again on every visit of a valid-edge validation; this keeps a long URI
        # from being scanned each time. Only booleans are stored, never diagnostics, and
        # the keys are the document's own strings, so it is bounded by the document size.
        self.uri_memo: dict[tuple[Callable[[str], bool], str], bool] = {}
        self.begin_endpoint()

    def begin_endpoint(self) -> None:
        self.endpoint_expansions = 0
        self.endpoint_cases = 0
        self.endpoint_diagnostics = 0
        self.endpoint_suppressed = 0
        self.endpoint_pattern_evaluations = 0
        self.endpoint_pattern_work = 0
        self.endpoint_validation_units = 0

    def charge_validation(self, pointer: str | None) -> None:
        """Charge one validation work unit; only a _ValidationMeter calls this."""
        self.endpoint_validation_units += 1
        self.suite_validation_units += 1
        if self.endpoint_validation_units > _MAX_ENDPOINT_VALIDATION_UNITS:
            raise _BudgetExhausted(
                _VALIDATION_BUDGET_CODE, "endpoint", _MAX_ENDPOINT_VALIDATION_UNITS,
                pointer, None, _VALIDATION_UNIT,
            )
        if self.suite_validation_units > _MAX_SUITE_VALIDATION_UNITS:
            raise _BudgetExhausted(
                _VALIDATION_BUDGET_CODE, "suite", _MAX_SUITE_VALIDATION_UNITS,
                pointer, None, _VALIDATION_UNIT,
            )

    def charge_expansion(self, pointer: str, reference_uri: str) -> None:
        self.endpoint_expansions += 1
        self.suite_expansions += 1
        if self.endpoint_expansions > _MAX_ENDPOINT_EXPANSIONS:
            raise _BudgetExhausted(
                _EXPANSION_BUDGET_CODE, "endpoint", _MAX_ENDPOINT_EXPANSIONS,
                pointer, reference_uri,
            )
        if self.suite_expansions > _MAX_SUITE_EXPANSIONS:
            raise _BudgetExhausted(
                _EXPANSION_BUDGET_CODE, "suite", _MAX_SUITE_EXPANSIONS,
                pointer, reference_uri,
            )

    def charge_pattern_evaluation(self, pointer: str | None, work: int) -> None:
        self.endpoint_pattern_evaluations += 1
        self.suite_pattern_evaluations += 1
        self.endpoint_pattern_work += work
        self.suite_pattern_work += work
        if self.endpoint_pattern_evaluations > _MAX_ENDPOINT_PATTERN_EVALUATIONS:
            raise _BudgetExhausted(
                _PATTERN_BUDGET_CODE, "endpoint", _MAX_ENDPOINT_PATTERN_EVALUATIONS,
                pointer, None,
            )
        if self.endpoint_pattern_work > _MAX_ENDPOINT_PATTERN_WORK:
            raise _BudgetExhausted(
                _PATTERN_BUDGET_CODE, "endpoint", _MAX_ENDPOINT_PATTERN_WORK,
                pointer, None, _PATTERN_WORK_UNIT,
            )
        if self.suite_pattern_evaluations > _MAX_SUITE_PATTERN_EVALUATIONS:
            raise _BudgetExhausted(
                _PATTERN_BUDGET_CODE, "suite", _MAX_SUITE_PATTERN_EVALUATIONS,
                pointer, None,
            )
        if self.suite_pattern_work > _MAX_SUITE_PATTERN_WORK:
            raise _BudgetExhausted(
                _PATTERN_BUDGET_CODE, "suite", _MAX_SUITE_PATTERN_WORK,
                pointer, None, _PATTERN_WORK_UNIT,
            )

    def charge_case(self) -> None:
        self.endpoint_cases += 1
        self.suite_cases += 1
        if self.endpoint_cases > _MAX_ENDPOINT_CASES:
            raise _BudgetExhausted(
                _CASE_BUDGET_CODE, "endpoint", _MAX_ENDPOINT_CASES, None, None
            )
        if self.suite_cases > _MAX_SUITE_CASES:
            raise _BudgetExhausted(
                _CASE_BUDGET_CODE, "suite", _MAX_SUITE_CASES, None, None
            )

    def case_counts(self) -> tuple[int, int]:
        return self.endpoint_cases, self.suite_cases

    def restore_case_counts(self, counts: tuple[int, int]) -> None:
        """Give back the cases of a discarded step; expansion work stays counted."""
        self.endpoint_cases, self.suite_cases = counts

    def admit(self, diagnostics: Any) -> list[GenerationDiagnostic]:
        """Keep ordinary diagnostics up to the limits and count the rest."""
        admitted: list[GenerationDiagnostic] = []
        for diagnostic in diagnostics:
            if self.endpoint_diagnostics >= _MAX_ENDPOINT_DIAGNOSTICS:
                self.endpoint_suppressed += 1
            elif self.suite_diagnostics >= _MAX_SUITE_DIAGNOSTICS:
                self.suite_suppressed += 1
            else:
                self.endpoint_diagnostics += 1
                self.suite_diagnostics += 1
                admitted.append(diagnostic)
        return admitted


class _BudgetExhausted(Exception):
    """A deterministic resource limit was reached; the running step is dropped."""

    def __init__(
        self,
        code: str,
        scope: str,
        limit: int,
        pointer: str | None,
        reference_uri: str | None,
        unit: str | None = None,
    ) -> None:
        super().__init__(code)
        self.code = code
        self.scope = scope
        self.limit = limit
        self.pointer = pointer
        self.reference_uri = reference_uri
        self.unit = unit


# Budget of the generate_test_suite call in progress. None outside such a call,
# so the private helpers stay usable on their own without any limit.
_BUDGET: ContextVar[_GenerationBudget | None] = ContextVar("_BUDGET", default=None)


def _charge_expansion(pointer: str, reference_uri: str) -> None:
    budget = _BUDGET.get()
    if budget is not None:
        budget.charge_expansion(pointer, reference_uri)


def _counted_case(**fields: Any) -> GeneratedTestCase:
    """Build a test case after charging the case budget."""
    budget = _BUDGET.get()
    if budget is not None:
        budget.charge_case()
    return GeneratedTestCase(**fields)


class _ValidationMeter:
    """Counts the validation work of one valid-edge step against the budget.

    A meter is created by a step and passed explicitly, as the last argument, to
    the _matches and _check_schema calls that step makes. Each entry into one of
    them calls tick(), which charges one validation work unit. Callers that pass
    no meter (every other step) are not metered and not limited.
    """

    __slots__ = ("_budget", "_pointer")

    def __init__(self, budget: _GenerationBudget, pointer: str) -> None:
        self._budget = budget
        self._pointer = pointer

    def tick(self) -> None:
        self._budget.charge_validation(self._pointer)


def _validation_meter(pointer: str) -> _ValidationMeter | None:
    """A meter for the generation call in progress, or None outside one."""
    budget = _BUDGET.get()
    return _ValidationMeter(budget, pointer) if budget is not None else None


class _UnsupportedOperation(Exception):
    """An operation cannot safely produce a positive baseline in this stage."""

    def __init__(
        self, code: str, message: str, pointer: str, reference_uri: str | None = None
    ) -> None:
        super().__init__(message)
        self.code = code
        self.pointer = pointer
        self.reference_uri = reference_uri
        # Diagnostics to report before this one when the endpoint is skipped.
        self.preceding: tuple[GenerationDiagnostic, ...] = ()


class _SecurityIssues(_UnsupportedOperation):
    """Every ordinary security validation failure of one endpoint, in order.

    It is an _UnsupportedOperation (the first failure), so existing handlers
    skip the endpoint; the endpoint-level handler reports all of `issues`.
    """

    def __init__(self, issues: list[_UnsupportedOperation]) -> None:
        first = issues[0]
        super().__init__(first.code, str(first), first.pointer, first.reference_uri)
        self.issues = tuple(issues)


def build_case_id(category: str, endpoint_path: str, method: str, variant_id: str) -> str:
    """Build a stable SHA-256 ID from length-prefixed UTF-8 input fields."""
    fields = (category, endpoint_path, method, variant_id)
    payload = b"".join(
        len(encoded).to_bytes(8, "big") + encoded
        for encoded in (field.encode("utf-8") for field in fields)
    )
    return f"case-{sha256(payload).hexdigest()}"


def generate_test_suite(result: NormalizationResult) -> GeneratedTestSuite:
    """Generate deterministic positive baselines and supported negative cases."""
    if not isinstance(result, NormalizationResult):
        raise TypeError("result must be a NormalizationResult")

    components_token = _SCHEMA_COMPONENTS.set(result.api.components.schemas)
    try:
        budget = _GenerationBudget()
        budget_token = _BUDGET.set(budget)
        nested_token = _NESTED.set(_NestedState())
        try:
            return _generate_suite(result, budget)
        finally:
            _NESTED.reset(nested_token)
            _BUDGET.reset(budget_token)
    finally:
        _SCHEMA_COMPONENTS.reset(components_token)


def _run_step(
    budget: _GenerationBudget, step: Callable[[], Any]
) -> tuple[Any, _BudgetExhausted | None]:
    """Run one generation step all-or-nothing.

    A step returns its whole result at once. If a limit is reached, or the step
    fails, nothing it built is kept and its cases are not counted.
    """
    counts = budget.case_counts()
    try:
        return step(), None
    except _BudgetExhausted as exhausted:
        budget.restore_case_counts(counts)
        return None, exhausted
    except _UnsupportedOperation:
        budget.restore_case_counts(counts)
        raise


def _negative_steps(
    endpoint: Endpoint, positive: GeneratedTestCase, api: ApiModel
) -> tuple[tuple[str, Callable[[], Any]], ...]:
    """The negative generation steps in their fixed order."""

    def required_request_body() -> tuple[tuple[GeneratedTestCase, ...], tuple[()]]:
        case = _required_request_body_negative_case(endpoint, positive, api)
        return ((case,) if case is not None else ()), ()

    def optional_request_body_omitted() -> tuple[tuple[GeneratedTestCase, ...], tuple[()]]:
        case = _optional_request_body_omitted_case(endpoint, positive, api)
        return ((case,) if case is not None else ()), ()

    return (
        # A positive case: it directly follows the baseline, before every negative case.
        ("optional_request_body_omitted", optional_request_body_omitted),
        ("required_property", lambda: _required_property_negative_cases(endpoint, positive, api)),
        ("numeric_boundary", lambda: _numeric_boundary_negative_cases(endpoint, positive, api)),
        ("wrong_type", lambda: _wrong_type_negative_cases(endpoint, positive, api)),
        ("string_boundary", lambda: _string_boundary_negative_cases(endpoint, positive, api)),
        (
            "required_parameter",
            lambda: (_required_parameter_negative_cases(endpoint, positive, api), ()),
        ),
        ("required_request_body", required_request_body),
        ("enum_const", lambda: _enum_const_negative_cases(endpoint, positive, api)),
        ("array_bounds", lambda: _array_bound_negative_cases(endpoint, positive, api)),
        (
            "parameter_constraints",
            lambda: _parameter_constraint_negative_cases(endpoint, positive, api),
        ),
        # Positive valid-edge cases come last, so every negative case keeps its
        # priority under the case limits.
        ("numeric_valid_edge", lambda: _numeric_valid_edge_cases(endpoint, positive, api)),
        ("string_valid_edge", lambda: _string_valid_edge_cases(endpoint, positive, api)),
        (
            "parameter_valid_edge",
            lambda: _parameter_valid_edge_cases(endpoint, positive, api),
        ),
        # The last positive step: one case per optional parameter, so that every
        # earlier case keeps its position and its priority under the case limits.
        (
            "optional_parameter_inclusion",
            lambda: _optional_parameter_positive_cases(endpoint, positive, api),
        ),
    )


def _generate_suite(result: NormalizationResult, budget: _GenerationBudget) -> GeneratedTestSuite:
    cases: list[GeneratedTestCase] = []
    diagnostics: list[GenerationDiagnostic] = []
    endpoints = result.api.endpoints
    nested = _NESTED.get()
    for index, endpoint in enumerate(endpoints):
        budget.begin_endpoint()
        if nested is not None:
            nested.begin_endpoint()
        first_case = len(cases)
        first_diagnostic = len(diagnostics)
        step_name = "positive_baseline"
        exhausted: _BudgetExhausted | None = None
        try:
            positive, exhausted = _run_step(
                budget, lambda: _generate_endpoint(endpoint, result.api)
            )
            if exhausted is None:
                positive, parameter_diagnostics, omitted_schema = positive
                cases.append(positive)
                diagnostics.extend(budget.admit(parameter_diagnostics))
                for step_name, step in _negative_steps(endpoint, positive, result.api):
                    try:
                        step_result, exhausted = _run_step(budget, step)
                    except _UnsupportedOperation as issue:
                        # The step is dropped as a whole; independent steps go on.
                        diagnostics.extend(
                            budget.admit([_unsupported_diagnostic(issue, endpoint)])
                        )
                        continue
                    if exhausted is not None:
                        break
                    step_cases, step_diagnostics = step_result
                    cases.extend(step_cases)
                    diagnostics.extend(budget.admit(step_diagnostics))
                if exhausted is None:
                    reported = {
                        (item.code, item.source_pointer) for item in diagnostics[first_diagnostic:]
                    }
                    diagnostics.extend(
                        budget.admit(
                            item
                            for item in omitted_schema
                            if (item.code, item.source_pointer) not in reported
                        )
                    )
        except _UnsupportedOperation as issue:
            # Only the positive baseline can fail here: the endpoint is skipped.
            diagnostics.extend(
                budget.admit(
                    [
                        *issue.preceding,
                        *(
                            _unsupported_diagnostic(item, endpoint)
                            for item in (
                                issue.issues if isinstance(issue, _SecurityIssues) else (issue,)
                            )
                        ),
                    ]
                )
            )
        if nested is not None:
            # The metadata was copied into every case the endpoint really retained.
            nested.settle_endpoint(len(cases) - first_case)
        if exhausted is not None:
            diagnostics.append(
                _budget_diagnostic(
                    exhausted, step_name, endpoint, len(endpoints) - index - 1
                )
            )
        if budget.endpoint_suppressed:
            diagnostics.append(
                GenerationDiagnostic(
                    code=_DIAGNOSTIC_BUDGET_CODE,
                    message=(
                        f"The per-endpoint limit of {_MAX_ENDPOINT_DIAGNOSTICS} "
                        f"diagnostics was reached; {budget.endpoint_suppressed} "
                        "further diagnostics were not reported."
                    ),
                    endpoint_path=endpoint.path,
                    endpoint_method=endpoint.method,
                    source_pointer=_endpoint_pointer(endpoint),
                    reference_uri=None,
                )
            )
        if exhausted is not None and exhausted.scope == "suite":
            break

    if budget.suite_suppressed:
        diagnostics.append(
            GenerationDiagnostic(
                code=_DIAGNOSTIC_BUDGET_CODE,
                message=(
                    f"The per-suite limit of {_MAX_SUITE_DIAGNOSTICS} diagnostics "
                    f"was reached; {budget.suite_suppressed} further diagnostics "
                    "were not reported."
                ),
                endpoint_path=None,
                endpoint_method=None,
                source_pointer=None,
                reference_uri=None,
            )
        )

    return GeneratedTestSuite(
        api_title=result.api.info.title,
        api_version=result.api.info.version,
        openapi_version=result.api.openapi_version,
        cases=tuple(cases),
        diagnostics=tuple(diagnostics),
    )


def _unsupported_diagnostic(
    issue: _UnsupportedOperation, endpoint: Endpoint
) -> GenerationDiagnostic:
    return GenerationDiagnostic(
        code=issue.code,
        message=str(issue),
        endpoint_path=endpoint.path,
        endpoint_method=endpoint.method,
        source_pointer=issue.pointer,
        reference_uri=issue.reference_uri,
    )


def _budget_diagnostic(
    exhausted: _BudgetExhausted, step: str, endpoint: Endpoint, remaining: int
) -> GenerationDiagnostic:
    what = exhausted.unit or {
        _EXPANSION_BUDGET_CODE: "schema reference expansions",
        _PATTERN_BUDGET_CODE: "pattern evaluations",
    }.get(exhausted.code, "generated test cases")
    if exhausted.scope == "endpoint":
        message = (
            f"The per-endpoint limit of {exhausted.limit} {what} was reached during "
            f"the '{step}' step. That step produced no cases and the remaining "
            "steps for this endpoint were skipped."
        )
    else:
        message = (
            f"The per-suite limit of {exhausted.limit} {what} was reached during "
            f"the '{step}' step of this endpoint. That step produced no cases; the "
            f"remaining steps of this endpoint and {remaining} following "
            "endpoint(s) were not generated."
        )
    return GenerationDiagnostic(
        code=exhausted.code,
        message=message,
        endpoint_path=endpoint.path,
        endpoint_method=endpoint.method,
        source_pointer=exhausted.pointer or _endpoint_pointer(endpoint),
        reference_uri=exhausted.reference_uri,
    )


def _resolved_request_body(
    endpoint: Endpoint, api: ApiModel
) -> tuple[RequestBody, str] | None:
    """Resolve the endpoint request body for negative-case generation.

    Returns the RequestBody and the pointer of its declaration, or None when
    the endpoint has no body or it cannot be resolved. The positive baseline
    has already reported any resolution problem.
    """
    entry = endpoint.request_body
    if entry is None:
        return None
    pointer = _child(_endpoint_pointer(endpoint), "requestBody")
    try:
        resolved, declaration, _ = _resolve_request_body(entry, api, pointer)
    except _UnsupportedOperation:
        return None
    return resolved, declaration


def _required_parameter_negative_cases(
    endpoint: Endpoint, positive: GeneratedTestCase, api: ApiModel
) -> tuple[GeneratedTestCase, ...]:
    """Omit each generated required non-path parameter once, in declaration order."""
    root = _endpoint_pointer(endpoint)
    cases: list[GeneratedTestCase] = []
    for index, endpoint_entry in enumerate(endpoint.parameters):
        pointer = _child(root, "parameters", str(index))
        # The positive baseline already resolved every entry successfully.
        entry, _, followed = _resolve_parameter(endpoint_entry, api, pointer)
        if not entry.required or entry.location not in {"query", "header", "cookie"}:
            continue

        # Only omit a parameter that was represented in the positive baseline.
        # Matching both fields preserves distinct parameters sharing a name.
        matches = [
            value
            for value in positive.parameters
            if value.name == entry.name and value.location == entry.location
        ]
        if len(matches) != 1:
            continue

        remaining = tuple(
            deepcopy(value)
            for value in positive.parameters
            if value is not matches[0]
        )
        variant = f"required-parameter:{entry.location}:{len(entry.name)}:{entry.name}"
        cases.append(
            _counted_case(
                case_id=build_case_id("negative", endpoint.path, endpoint.method, variant),
                category="negative",
                path=positive.path,
                method=positive.method,
                parameters=remaining,
                request_body=deepcopy(positive.request_body),
                security=deepcopy(positive.security),
                response_expectations=deepcopy(positive.response_expectations),
                provenance=(
                    *positive.provenance,
                    pointer,
                    *followed,
                    f"violated_constraint:required_parameter:{entry.location}:{entry.name}",
                ),
                expected_outcome="request_rejection_status_unspecified",
                violated_constraint="required_parameter",
            )
        )
    return tuple(cases)


_PARAMETER_CONSTRAINT_CODE = "parameter_negative_no_safe_candidate"
_PARAMETER_NUMERIC_CONSTRAINTS = ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum")
_PARAMETER_SCALAR_TYPES = ("string", "integer", "number", "boolean")


def _parameter_scalar_type(
    raw: Any, version: str, pointer: str
) -> tuple[str, tuple[str, ...]] | None:
    """The single non-null scalar type of a parameter schema, with its type set.

    A 3.1 `["T", "null"]` list gives T. A null-only schema, a typeless schema, a
    schema of an unsupported type form or union, and object or array schemas give
    None: the baseline reports what it can, and no negative case is generated.
    """
    if not isinstance(raw, dict) or "type" not in raw:
        return None
    try:
        types = _types(raw["type"], version, _child(pointer, "type"))
    except _UnsupportedOperation:
        return None
    base = [item for item in types if item != "null"]
    if len(base) != 1 or base[0] not in _PARAMETER_SCALAR_TYPES:
        return None
    return base[0], types


def _parameter_wrong_type_candidate(
    schema: dict[str, Any], kind: str, version: str
) -> Any | None:
    """Return a value that breaks only ``type`` of a scalar parameter schema.

    The value must fail the full schema and pass the schema without ``type`` (and
    the 3.0 ``nullable`` flag), so ``enum``, ``const`` and every other supported
    keyword still hold. Members of ``const``/``enum`` of another type are the only
    values that can satisfy them, so they come first. A string that the wire would
    read as a value of the declared type (``"5"``, ``"true"``, ``"null"``) is no
    violation and is never used.
    """
    # `format` of an integer or number (`int32`, `float`, ...) only describes numbers,
    # so it does not apply to a value of another type; it is not a real constraint here.
    ignored = ("type", "nullable", "format") if kind in ("integer", "number") else ("type", "nullable")
    others = {key: item for key, item in schema.items() if key not in ignored}
    pool: list[Any] = []
    if "const" in schema:
        pool.append(schema["const"])
    if isinstance(schema.get("enum"), list):
        pool.extend(schema["enum"])
    pool.append("wrong-type")
    for candidate in pool:
        if type(candidate) not in (str, int, float, bool):
            continue
        if isinstance(candidate, str) and _reads_as_type(candidate, kind):
            continue
        try:
            if _matches(schema, candidate, version, "request", 0):
                continue
            if _matches(others, candidate, version, "request", 0):
                return candidate
        except _UnsupportedOperation:
            return None
    return None


_WIRE_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


def _reads_as_type(text: str, kind: str) -> bool:
    """Whether a parameter string is a wire spelling of the declared scalar type.

    ``null`` (any case) always is. ``boolean``: ``true`` or ``false`` (any case).
    ``number``: a decimal literal, optional sign, digits with an optional fraction
    or only a fraction, and an optional exponent (``5``, ``2.5``, ``.5``, ``1e3``);
    ``nan`` and ``inf`` are not numbers. ``integer``: such a literal whose value
    is integral (``5``, ``-3``, ``5.0``, ``1e2``), so ``2.5`` is not an integer.
    """
    text = text.strip()
    if text.lower() == "null":
        return True
    if kind == "boolean":
        return text.lower() in {"true", "false"}
    if _WIRE_NUMBER.fullmatch(text) is None:
        return False
    if kind == "integer":
        value = Decimal(text)
        return value == value.to_integral_value()
    return True


def _parameter_constraint_negative_cases(
    endpoint: Endpoint, positive: GeneratedTestCase, api: ApiModel
) -> tuple[tuple[GeneratedTestCase, ...], tuple[GenerationDiagnostic, ...]]:
    """Violate one constraint of one scalar parameter per case, in declaration order.

    A required or path parameter has a value in the baseline, which the case
    replaces. An optional parameter is omitted from the baseline, so the case
    adds its invalid value at the parameter's declaration position. Every other
    parameter, the body, the security and the response expectations are copied.
    Parameters the baseline did not support or already diagnosed (a reserved
    header, an unsupported schema, a union) are skipped without a diagnostic of
    their own. Wrong-type cases are limited to integer, number and boolean: every
    JSON value of another type has a string form that is a valid string.
    """
    version = api.openapi_version
    root = _endpoint_pointer(endpoint)
    cases: list[GeneratedTestCase] = []
    diagnostics: list[GenerationDiagnostic] = []
    baseline_before = 0  # declared parameters, so far, that the baseline holds

    for index, endpoint_entry in enumerate(endpoint.parameters):
        pointer = _child(root, "parameters", str(index))
        if not isinstance(endpoint_entry, (Parameter, ParameterReference)):
            continue
        try:
            entry, declaration, followed = _resolve_parameter(endpoint_entry, api, pointer)
        except _UnsupportedOperation:
            continue
        matches = [
            position
            for position, value in enumerate(positive.parameters)
            if value.name == entry.name and value.location == entry.location
        ]
        insert_at = baseline_before
        if matches:
            baseline_before += 1
        if entry.location == "header" and entry.name.lower() in _RESERVED_HEADER_NAMES:
            continue
        optional = not entry.required and entry.location != "path"
        if (optional and matches) or (not optional and len(matches) != 1):
            continue
        if entry.schema is None or entry.content is not None:
            continue

        schema_pointer = _child(declaration, "schema")
        try:
            raw, resolved_pointer, schema_followed = _follow_schema_reference(
                entry.schema.raw, schema_pointer
            )
            scalar = _parameter_scalar_type(raw, version, resolved_pointer)
            if scalar is None:
                continue
            _check_schema(raw, version, resolved_pointer, "request", 0)
        except _UnsupportedOperation:
            continue
        kind, allowed_types = scalar

        targets: list[tuple[str, Any]] = []

        def add_target(constraint: str, candidate: Any) -> None:
            if candidate is None:
                diagnostics.append(
                    GenerationDiagnostic(
                        code=_PARAMETER_CONSTRAINT_CODE,
                        message=(
                            f"No deterministic value safely violates '{constraint}' of "
                            f"the {entry.location} parameter '{entry.name}' while "
                            "satisfying the other supported constraints."
                        ),
                        endpoint_path=endpoint.path,
                        endpoint_method=endpoint.method,
                        source_pointer=_child(resolved_pointer, constraint),
                        reference_uri=None,
                    )
                )
            else:
                targets.append((constraint, candidate))

        for keyword in ("enum", "const"):
            if keyword not in raw:
                continue
            if not optional:
                original = positive.parameters[matches[0]].value
            else:
                examples, unusable = _parameter_examples(entry, declaration)
                try:
                    original, _ = _select_value(
                        raw,
                        version,
                        examples,
                        resolved_pointer,
                        direction="request",
                        unusable=unusable,
                    )
                except _UnsupportedOperation:
                    continue
            if type(original) not in (str, int, float, bool):
                continue
            candidate_schema = raw
            if kind == "string":
                # An empty string is a wire-ambiguous enum/const violation. The
                # constraint is added to a copy; the declared schema is not changed.
                length = raw.get("minLength")
                candidate_schema = {
                    **raw,
                    "minLength": length if isinstance(length, int) and length >= 1 else 1,
                }
            add_target(
                keyword,
                _enum_const_candidate(candidate_schema, original, keyword, version, resolved_pointer),
            )

        if kind in ("integer", "number"):
            numeric_schema = raw if isinstance(raw["type"], str) else {**raw, "type": kind}
            for constraint in _PARAMETER_NUMERIC_CONSTRAINTS:
                # The rule of the body targets: an exclusive flag replaces its bound.
                if (constraint == "minimum" and raw.get("exclusiveMinimum") is True) or (
                    constraint == "maximum" and raw.get("exclusiveMaximum") is True
                ):
                    continue
                if constraint not in raw or (
                    constraint in ("exclusiveMinimum", "exclusiveMaximum")
                    and raw[constraint] is False
                ):
                    continue
                result = _numeric_boundary_candidate(numeric_schema, constraint, version)
                add_target(constraint, None if result is None else result[0])

        if kind == "string":
            for constraint in ("minLength", "maxLength"):
                if constraint not in raw:
                    continue
                candidate = _string_boundary_candidate(raw, constraint, version)
                if candidate == "" and entry.location == "path":
                    candidate = None  # an empty path segment names no resource
                add_target(constraint, candidate)

        if kind in ("integer", "number", "boolean"):
            add_target("type", _parameter_wrong_type_candidate(raw, kind, version))

        for constraint, candidate in targets:
            keyword_pointer = _child(resolved_pointer, constraint)
            changed = GeneratedParameterValue(
                name=entry.name,
                location=entry.location,
                value=deepcopy(candidate),
                provenance=tuple(
                    dict.fromkeys(
                        (
                            pointer,
                            *followed,
                            schema_pointer,
                            *schema_followed,
                            resolved_pointer,
                            keyword_pointer,
                        )
                    )
                ),
            )
            values = [deepcopy(value) for value in positive.parameters]
            if optional:
                values.insert(insert_at, changed)
            else:
                values[matches[0]] = changed
            variant = f"parameter-{constraint}:{entry.location}:{len(entry.name)}:{entry.name}"
            cases.append(
                _counted_case(
                    case_id=build_case_id("negative", endpoint.path, endpoint.method, variant),
                    category="negative",
                    path=positive.path,
                    method=positive.method,
                    parameters=tuple(values),
                    request_body=deepcopy(positive.request_body),
                    security=deepcopy(positive.security),
                    response_expectations=deepcopy(positive.response_expectations),
                    provenance=(
                        *positive.provenance,
                        *dict.fromkeys(
                            (
                                pointer,
                                *followed,
                                schema_pointer,
                                *schema_followed,
                                resolved_pointer,
                                keyword_pointer,
                            )
                        ),
                        f"violated_constraint:{constraint}:parameter:{entry.location}:{entry.name}",
                    ),
                    expected_outcome="request_rejection_status_unspecified",
                    violated_constraint=constraint,
                )
            )
    return tuple(cases), tuple(diagnostics)


def _request_body_is_required(endpoint: Endpoint, api: ApiModel) -> bool:
    """Whether the endpoint's request body resolves to a body with `required: true`.

    A body that cannot be resolved is not known to be required.
    """
    resolved = _resolved_request_body(endpoint, api)
    return resolved is not None and resolved[0].required


def _optional_request_body_omitted_case(
    endpoint: Endpoint, positive: GeneratedTestCase, api: ApiModel
) -> GeneratedTestCase | None:
    """The positive case without the body, when the baseline carries an optional body."""
    if positive.request_body is None or endpoint.request_body is None:
        return None
    if _request_body_is_required(endpoint, api):
        return None

    body_pointer = _child(_endpoint_pointer(endpoint), "requestBody")
    # The baseline already resolved the body successfully.
    _, declaration, followed = _resolve_request_body(endpoint.request_body, api, body_pointer)
    return _counted_case(
        case_id=build_case_id("positive", endpoint.path, endpoint.method, "request-body-omitted"),
        category="positive",
        path=positive.path,
        method=positive.method,
        parameters=tuple(deepcopy(value) for value in positive.parameters),
        request_body=None,
        security=deepcopy(positive.security),
        response_expectations=deepcopy(positive.response_expectations),
        provenance=(
            positive.provenance[0],
            *dict.fromkeys((body_pointer, *followed, declaration)),
        ),
    )


def _required_request_body_negative_case(
    endpoint: Endpoint, positive: GeneratedTestCase, api: ApiModel
) -> GeneratedTestCase | None:
    """Omit a required request body when the positive baseline generated one."""
    resolved = _resolved_request_body(endpoint, api)
    if resolved is None or not resolved[0].required or positive.request_body is None:
        return None

    pointer = resolved[1]
    return _counted_case(
        case_id=build_case_id(
            "negative", endpoint.path, endpoint.method, "required-request-body"
        ),
        category="negative",
        path=positive.path,
        method=positive.method,
        parameters=tuple(deepcopy(value) for value in positive.parameters),
        request_body=None,
        security=deepcopy(positive.security),
        response_expectations=deepcopy(positive.response_expectations),
        provenance=(
            *positive.provenance,
            pointer,
            "violated_constraint:required_request_body",
        ),
        expected_outcome="request_rejection_status_unspecified",
        violated_constraint="required_request_body",
    )


def _without_property(value: Any, path: tuple[str, ...]) -> Any:
    """Copy `value` without the property at `path`, copying only the objects on it.

    Every other subtree is shared with `value`. That is safe here because the
    result is passed to `GeneratedBody`, whose validation builds an independent
    copy; the shared parts never reach a generated case.
    """
    result = dict(value)
    if len(path) == 1:
        del result[path[0]]
    else:
        result[path[0]] = _without_property(value[path[0]], path[1:])
    return result


def _required_property_negative_cases(
    endpoint: Endpoint, positive: GeneratedTestCase, api: ApiModel
) -> tuple[tuple[GeneratedTestCase, ...], tuple[GenerationDiagnostic, ...]]:
    """Omit each required writable object property from its positive body."""
    resolved = _resolved_request_body(endpoint, api)
    if resolved is None:
        return (), ()
    request_body, body_pointer = resolved
    selection = _select_request_media_type(request_body, body_pointer)
    if selection.media is None:
        return (), ()
    media = selection.media
    if media.schema is None or not isinstance(media.schema.raw, dict):
        return (), ()
    if positive.request_body is None:
        return (), ()

    raw_schema = media.schema.raw
    schema_pointer = _child(selection.pointer, "schema")
    property_paths, undeclared_required = _required_writable_property_paths(
        raw_schema, positive.request_body.value, schema_pointer=schema_pointer
    )
    if not property_paths and not undeclared_required:
        return (), ()

    # An omission whose body would leave a const or enum on a root or ancestor
    # object is blocked before anything is charged. Only paths below such a
    # literal are copied here; the copy is reused by the loop below.
    kept: list[tuple[tuple[str, ...], str, _Lineage]] = []
    blocked: list[tuple[tuple[str, ...], str]] = []
    omitted_bodies: dict[tuple[str, ...], Any] = {}
    for entry in property_paths:
        entry_path, _, entry_lineage = entry
        if _lineage_has_literal(entry_lineage):
            omitted = _without_property(positive.request_body.value, entry_path)
            keyword = _literal_conflict(entry_lineage, omitted)
            if keyword is not None:
                blocked.append((entry_path, keyword))
                continue
            omitted_bodies[entry_path] = omitted
        kept.append(entry)

    # This step is all-or-nothing. If its cases cannot all fit, fail now with the
    # exhaustion the loop below would raise, before any body is copied or
    # validated. Charging and restoring touches only the two case counters.
    budget = _BUDGET.get()
    if budget is not None:
        counts = budget.case_counts()
        try:
            for _ in kept:
                budget.charge_case()
        finally:
            budget.restore_case_counts(counts)

    root = _endpoint_pointer(endpoint)
    cases: list[GeneratedTestCase] = []
    for property_path, property_schema_pointer, _ in kept:
        body_value = omitted_bodies.get(property_path)
        if body_value is None:
            body_value = _without_property(positive.request_body.value, property_path)

        property_reference = _json_pointer(property_path)
        cases.append(
            _counted_case(
                case_id=build_case_id(
                    "negative",
                    endpoint.path,
                    endpoint.method,
                    f"required-property:{property_reference}",
                ),
                category="negative",
                path=positive.path,
                method=positive.method,
                parameters=positive.parameters,
                request_body=GeneratedBody(
                    media_type=selection.key, value=body_value
                ),
                security=deepcopy(positive.security),
                response_expectations=deepcopy(positive.response_expectations),
                provenance=(
                    *positive.provenance,
                    property_schema_pointer,
                    f"violated_constraint:required_property:{property_reference}",
                ),
                expected_outcome="request_rejection_status_unspecified",
                violated_constraint="required_property",
                affected_property=property_reference,
            )
        )

    diagnostics: list[GenerationDiagnostic] = [
        GenerationDiagnostic(
            code="required_property_schema_missing",
            message=(
                f"Required property '{name}' has no declared property schema; "
                "no negative omission case was generated for it."
            ),
            endpoint_path=endpoint.path,
            endpoint_method=endpoint.method,
            source_pointer=pointer,
            reference_uri=None,
        )
        for name, pointer in undeclared_required
    ]
    diagnostics.extend(
        _ancestor_literal_diagnostic(
            endpoint, "required_property", _json_pointer(blocked_path), keyword
        )
        for blocked_path, keyword in blocked
    )
    if not any(_declares_client_error(status) for status in endpoint.responses):
        diagnostics.append(
            GenerationDiagnostic(
                code="negative_response_contract_unavailable",
                message=(
                    "The request is expected to be rejected, but the operation "
                    "declares no 4xx response; no HTTP status is inferred."
                ),
                endpoint_path=endpoint.path,
                endpoint_method=endpoint.method,
                source_pointer=_child(root, "responses"),
                reference_uri=None,
            )
        )
    return tuple(cases), tuple(diagnostics)


def _wrong_type_negative_cases(
    endpoint: Endpoint, positive: GeneratedTestCase, api: ApiModel
) -> tuple[tuple[GeneratedTestCase, ...], tuple[GenerationDiagnostic, ...]]:
    """Replace one present body property with a deterministic incompatible type."""
    version = api.openapi_version
    resolved = _resolved_request_body(endpoint, api)
    if resolved is None or positive.request_body is None:
        return (), ()
    request_body, body_pointer = resolved
    selection = _select_request_media_type(request_body, body_pointer)
    if selection.media is None:
        return (), ()
    media = selection.media
    if media.schema is None or not isinstance(media.schema.raw, dict):
        return (), ()

    root_pointer = _child(selection.pointer, "schema")
    raw_schema = media.schema.raw
    body_value = positive.request_body.value
    targets: list[tuple[tuple[str, ...], tuple[str, ...], Any, str, _Lineage]] = []
    diagnostics: list[GenerationDiagnostic] = []

    def report_issue(issue: _UnsupportedOperation) -> None:
        diagnostics.append(
            GenerationDiagnostic(
                code="wrong_type_unsupported_schema",
                message=str(issue),
                endpoint_path=endpoint.path,
                endpoint_method=endpoint.method,
                source_pointer=issue.pointer,
                reference_uri=issue.reference_uri,
            )
        )

    def visit(
        schema: Any,
        value: Any,
        path: tuple[str, ...],
        pointer: str,
        lineage: _Lineage = (),
    ) -> None:
        followed = _follow_property_schema(schema, pointer, report_issue)
        if followed is None:
            return
        schema, pointer = followed
        if not isinstance(schema, dict) or not isinstance(value, dict):
            return
        properties = schema.get("properties")
        if not isinstance(properties, dict):
            return
        # The target's own schema is not on its lineage: its type is violated on purpose.
        here: _Lineage = (*lineage, (schema, pointer, path))
        for name in sorted(properties):
            if name not in value:
                continue
            child_pointer = _child(pointer, "properties", name)
            followed_child = _follow_property_schema(
                properties[name], child_pointer, report_issue
            )
            if followed_child is None:
                continue
            child_schema, child_pointer = followed_child
            child_path = (*path, name)
            if not isinstance(child_schema, dict):
                continue

            if "type" not in child_schema:
                diagnostics.append(
                    GenerationDiagnostic(
                        code="wrong_type_schema_missing_type",
                        message=(
                            "The property schema does not declare a type; no safe "
                            "wrong-type case was generated."
                        ),
                        endpoint_path=endpoint.path,
                        endpoint_method=endpoint.method,
                        source_pointer=child_pointer,
                        reference_uri=None,
                    )
                )
            else:
                try:
                    allowed_types = _types(
                        child_schema["type"], version, _child(child_pointer, "type")
                    )
                except _UnsupportedOperation as issue:
                    diagnostics.append(
                        GenerationDiagnostic(
                            code="wrong_type_unsupported_schema",
                            message=str(issue),
                            endpoint_path=endpoint.path,
                            endpoint_method=endpoint.method,
                            source_pointer=issue.pointer,
                            reference_uri=issue.reference_uri,
                        )
                    )
                else:
                    candidate = _wrong_type_candidate(allowed_types)
                    if candidate is None:
                        diagnostics.append(
                            GenerationDiagnostic(
                                code="wrong_type_unsupported_schema",
                                message=(
                                    "No deterministic incompatible JSON type candidate "
                                    "is available for this property schema."
                                ),
                                endpoint_path=endpoint.path,
                                endpoint_method=endpoint.method,
                                source_pointer=_child(child_pointer, "type"),
                                reference_uri=None,
                            )
                        )
                    else:
                        candidate_type = _json_value_type(candidate)
                        if candidate_type not in allowed_types:
                            targets.append(
                                (child_path, allowed_types, candidate, child_pointer, here)
                            )

            visit(child_schema, value[name], child_path, child_pointer, here)

    visit(raw_schema, body_value, (), root_pointer)

    cases: list[GeneratedTestCase] = []
    for path, _, candidate, schema_pointer, lineage in targets:
        generated_value = deepcopy(body_value)
        parent = generated_value
        for name in path[:-1]:
            parent = parent[name]
        parent[path[-1]] = candidate

        property_pointer = _json_pointer(path)
        if _lineage_has_literal(lineage):
            keyword = _literal_conflict(lineage, generated_value)
            if keyword is not None:
                diagnostics.append(
                    _ancestor_literal_diagnostic(endpoint, "type", property_pointer, keyword)
                )
                continue
        type_pointer = _child(schema_pointer, "type")
        cases.append(
            _counted_case(
                case_id=build_case_id(
                    "negative", endpoint.path, endpoint.method, f"wrong-type:{property_pointer}"
                ),
                category="negative",
                path=positive.path,
                method=positive.method,
                parameters=deepcopy(positive.parameters),
                request_body=GeneratedBody(
                    media_type=selection.key, value=generated_value
                ),
                security=deepcopy(positive.security),
                response_expectations=deepcopy(positive.response_expectations),
                provenance=(
                    *positive.provenance,
                    schema_pointer,
                    type_pointer,
                    f"violated_constraint:type:{property_pointer}",
                ),
                expected_outcome="request_rejection_status_unspecified",
                violated_constraint="type",
                affected_property=property_pointer,
            )
        )

    return tuple(cases), tuple(diagnostics)


def _enum_const_negative_cases(
    endpoint: Endpoint, positive: GeneratedTestCase, api: ApiModel
) -> tuple[tuple[GeneratedTestCase, ...], tuple[GenerationDiagnostic, ...]]:
    """Violate enum/const on present primitive request-body properties."""
    version = api.openapi_version
    resolved = _resolved_request_body(endpoint, api)
    if resolved is None or positive.request_body is None:
        return (), ()
    request_body, body_pointer = resolved
    selection = _select_request_media_type(request_body, body_pointer)
    if selection.media is None:
        return (), ()
    media = selection.media
    if media.schema is None or not isinstance(media.schema.raw, dict):
        return (), ()

    body_schema_pointer = _child(selection.pointer, "schema")
    body_value = positive.request_body.value
    targets: list[tuple[tuple[str, ...], str, str, Any, _Lineage]] = []
    diagnostics: list[GenerationDiagnostic] = []

    def add_diagnostic(
        code: str, message: str, pointer: str, reference_uri: str | None = None
    ) -> None:
        diagnostics.append(
            GenerationDiagnostic(
                code=code,
                message=message,
                endpoint_path=endpoint.path,
                endpoint_method=endpoint.method,
                source_pointer=pointer,
                reference_uri=reference_uri,
            )
        )

    def report_issue(issue: _UnsupportedOperation) -> None:
        add_diagnostic(
            "enum_const_unsupported_schema",
            str(issue),
            issue.pointer,
            issue.reference_uri,
        )

    def visit(
        schema: Any,
        value: Any,
        path: tuple[str, ...],
        pointer: str,
        depth: int,
        lineage: _Lineage = (),
    ) -> None:
        followed = _follow_property_schema(schema, pointer, report_issue)
        if followed is None:
            return
        schema, pointer = followed
        if not isinstance(schema, dict) or not isinstance(value, dict):
            return
        if depth > _MAX_DEPTH:
            add_diagnostic(
                "enum_const_unsupported_schema",
                "Schema nesting exceeds the supported depth; enum/const cases were skipped.",
                pointer,
            )
            return
        properties = schema.get("properties")
        if not isinstance(properties, dict):
            return

        # The target's own schema is not on its lineage: its literal is violated on purpose.
        here: _Lineage = (*lineage, (schema, pointer, path))
        for name in sorted(properties):
            if name not in value:
                continue
            child_value = value[name]
            child_pointer = _child(pointer, "properties", name)
            followed_child = _follow_property_schema(
                properties[name], child_pointer, report_issue
            )
            if followed_child is None:
                continue
            child_schema, child_pointer = followed_child
            child_path = (*path, name)
            if not isinstance(child_schema, dict):
                continue
            if child_schema.get("readOnly") is True:
                continue

            constraints = tuple(
                keyword for keyword in ("enum", "const") if keyword in child_schema
            )
            if constraints:
                try:
                    checked_schema = _check_schema(
                        child_schema, version, child_pointer, "request", depth + 1
                    )
                except _UnsupportedOperation as issue:
                    add_diagnostic(
                        "enum_const_unsupported_schema",
                        str(issue),
                        issue.pointer,
                        issue.reference_uri,
                    )
                else:
                    if not _is_json_primitive_value(child_value):
                        for keyword in constraints:
                            add_diagnostic(
                                "enum_const_unsupported_value",
                                "Only primitive property values are supported for enum/const negative cases.",
                                _child(child_pointer, keyword),
                            )
                    elif isinstance(checked_schema, dict):
                        for keyword in constraints:
                            candidate = _enum_const_candidate(
                                checked_schema,
                                child_value,
                                keyword,
                                version,
                                child_pointer,
                            )
                            if candidate is None:
                                add_diagnostic(
                                    "enum_const_candidate_unavailable",
                                    f"No candidate was found in the deterministic same-type candidate set that violates {keyword} while satisfying the other supported constraints.",
                                    _child(child_pointer, keyword),
                                )
                            else:
                                targets.append(
                                    (child_path, child_pointer, keyword, candidate, here)
                                )

            if isinstance(child_value, dict):
                visit(
                    child_schema, child_value, child_path, child_pointer, depth + 1, here
                )

    visit(media.schema.raw, body_value, (), body_schema_pointer, 0)

    cases: list[GeneratedTestCase] = []
    for path, schema_pointer, keyword, candidate, lineage in targets:
        generated_value = deepcopy(body_value)
        parent = generated_value
        for name in path[:-1]:
            parent = parent[name]
        parent[path[-1]] = candidate

        property_pointer = _json_pointer(path)
        if _lineage_has_literal(lineage):
            conflict = _literal_conflict(lineage, generated_value)
            if conflict is not None:
                diagnostics.append(
                    _ancestor_literal_diagnostic(endpoint, keyword, property_pointer, conflict)
                )
                continue
        keyword_pointer = _child(schema_pointer, keyword)
        cases.append(
            _counted_case(
                case_id=build_case_id(
                    "negative",
                    endpoint.path,
                    endpoint.method,
                    f"{keyword}-violation:{property_pointer}",
                ),
                category="negative",
                path=positive.path,
                method=positive.method,
                parameters=deepcopy(positive.parameters),
                request_body=GeneratedBody(
                    media_type=selection.key,
                    value=generated_value,
                ),
                security=deepcopy(positive.security),
                response_expectations=deepcopy(positive.response_expectations),
                provenance=(
                    *positive.provenance,
                    schema_pointer,
                    keyword_pointer,
                    f"violated_constraint:{keyword}:{property_pointer}",
                ),
                expected_outcome="request_rejection_status_unspecified",
                violated_constraint=keyword,
                affected_property=property_pointer,
            )
        )

    return tuple(cases), tuple(diagnostics)


def _is_json_primitive_value(value: Any) -> bool:
    """Whether value is a JSON scalar, excluding Python-only numeric types."""
    return value is None or type(value) in {str, bool, int, float}


def _enum_const_candidate(
    schema: dict[str, Any],
    original: Any,
    keyword: str,
    version: str,
    pointer: str,
) -> Any | None:
    """Find a bounded deterministic same-type candidate violating one keyword."""
    candidate_schema = dict(schema)
    candidate_schema.pop(keyword, None)

    if keyword == "const" and isinstance(schema.get("enum"), list):
        # Every candidate below is sourced directly from enum, so membership is
        # already established; avoid _matches() rescanning the enum each time.
        candidate_schema.pop("enum", None)
        candidates = schema["enum"]
    else:
        candidates = _same_type_candidates(original)

    targeted_values = schema.get("enum") if keyword == "enum" else schema.get("const")
    for candidate in candidates:
        if type(candidate) is not type(original):
            continue
        if keyword == "enum" and isinstance(targeted_values, list) and any(
            _equal(candidate, item) for item in targeted_values
        ):
            continue
        if keyword == "const" and _equal(candidate, targeted_values):
            continue
        try:
            if _matches(candidate_schema, candidate, version, "request", 0):
                return candidate
        except _UnsupportedOperation:
            return None
    return None


def _same_type_candidates(value: Any) -> tuple[Any, ...]:
    """Return a small stable candidate set with the exact Python JSON type."""
    if type(value) is str:
        return ("", "sentinel", "negative", "enum-negative", value + "x", value + "_negative")
    if type(value) is bool:
        return (not value,)
    if type(value) is int:
        return (0, 1, -1, 2, -2, value + 1, value - 1)
    if type(value) is float:
        return (0.0, 1.0, -1.0, 0.5, -0.5, value + 1.0, value - 1.0)
    return ()


def _wrong_type_candidate(allowed_types: tuple[str, ...]) -> Any | None:
    """Return a stable JSON value outside a supported declared type set."""
    base_type = next((item for item in allowed_types if item != "null"), None)
    if base_type == "string":
        return 0
    if base_type in {"integer", "number", "boolean", "array", "object"}:
        return "wrong-type"
    if base_type is None and allowed_types == ("null",):
        return "wrong-type"
    return None


def _json_value_type(value: Any) -> str:
    """Return the JSON type for a deterministic candidate value."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    return "object"


def _string_boundary_negative_cases(
    endpoint: Endpoint, positive: GeneratedTestCase, api: ApiModel
) -> tuple[tuple[GeneratedTestCase, ...], tuple[GenerationDiagnostic, ...]]:
    """Generate safe minLength and maxLength violations for present properties."""
    version = api.openapi_version
    resolved = _resolved_request_body(endpoint, api)
    if resolved is None or positive.request_body is None:
        return (), ()
    request_body, body_pointer = resolved
    selection = _select_request_media_type(request_body, body_pointer)
    if selection.media is None:
        return (), ()
    media = selection.media
    if media.schema is None or not isinstance(media.schema.raw, dict):
        return (), ()

    root_pointer = _child(selection.pointer, "schema")
    targets: list[tuple[tuple[str, ...], str, str, str, _Lineage]] = []
    diagnostics: list[GenerationDiagnostic] = []

    def report_issue(issue: _UnsupportedOperation) -> None:
        diagnostics.append(
            _string_boundary_diagnostic(
                endpoint,
                "string_boundary_unsupported_schema",
                str(issue),
                issue.pointer,
                issue.reference_uri,
            )
        )

    def visit(
        schema: Any,
        value: Any,
        path: tuple[str, ...],
        pointer: str,
        lineage: _Lineage = (),
    ) -> None:
        followed = _follow_property_schema(schema, pointer, report_issue)
        if followed is None:
            return
        schema, pointer = followed
        if not isinstance(schema, dict) or not isinstance(value, dict):
            return
        properties = schema.get("properties")
        if not isinstance(properties, dict):
            return
        here: _Lineage = (*lineage, (schema, pointer, path))
        for name in sorted(properties):
            if name not in value:
                continue
            child_pointer = _child(pointer, "properties", name)
            followed_child = _follow_property_schema(
                properties[name], child_pointer, report_issue
            )
            if followed_child is None:
                continue
            child_schema, child_pointer = followed_child
            child_path = (*path, name)
            if not isinstance(child_schema, dict):
                continue

            constraints = tuple(
                key for key in ("minLength", "maxLength") if key in child_schema
            )
            if constraints:
                if "type" not in child_schema:
                    for constraint in constraints:
                        diagnostics.append(
                            _string_boundary_diagnostic(
                                endpoint,
                                "string_boundary_type_missing",
                                "The property schema has no declared type; no string-length case was generated.",
                                _child(child_pointer, constraint),
                            )
                        )
                else:
                    try:
                        _check_schema(child_schema, version, child_pointer, "request", 0)
                        allowed_types = _types(
                            child_schema["type"], version, _child(child_pointer, "type")
                        )
                    except _UnsupportedOperation as issue:
                        for _constraint in constraints:
                            diagnostics.append(
                                _string_boundary_diagnostic(
                                    endpoint,
                                    "string_boundary_unsupported_schema",
                                    str(issue),
                                    issue.pointer,
                                    issue.reference_uri,
                                )
                            )
                    else:
                        if "string" not in allowed_types:
                            for constraint in constraints:
                                diagnostics.append(
                                    _string_boundary_diagnostic(
                                        endpoint,
                                        "string_boundary_non_string_type",
                                        "String-length constraints do not apply to this property's declared type.",
                                        _child(child_pointer, constraint),
                                    )
                                )
                        else:
                            for constraint in constraints:
                                candidate = _string_boundary_candidate(
                                    child_schema, constraint, version
                                )
                                if candidate is None:
                                    diagnostics.append(
                                        _string_boundary_diagnostic(
                                            endpoint,
                                            "string_boundary_no_safe_candidate",
                                            f"No deterministic value safely violates '{constraint}' while satisfying the other supported constraints.",
                                            _child(child_pointer, constraint),
                                        )
                                    )
                                else:
                                    targets.append(
                                        (
                                            child_path,
                                            constraint,
                                            candidate,
                                            child_pointer,
                                            here,
                                        )
                                    )

            visit(child_schema, value[name], child_path, child_pointer, here)

    visit(media.schema.raw, positive.request_body.value, (), root_pointer)

    cases: list[GeneratedTestCase] = []
    for path, constraint, candidate, schema_pointer, lineage in targets:
        generated_value = deepcopy(positive.request_body.value)
        parent = generated_value
        for name in path[:-1]:
            parent = parent[name]
        parent[path[-1]] = candidate

        property_pointer = _json_pointer(path)
        if _lineage_has_literal(lineage):
            keyword = _literal_conflict(lineage, generated_value)
            if keyword is not None:
                diagnostics.append(
                    _ancestor_literal_diagnostic(
                        endpoint, constraint, property_pointer, keyword
                    )
                )
                continue
        constraint_pointer = _child(schema_pointer, constraint)
        cases.append(
            _counted_case(
                case_id=build_case_id(
                    "negative",
                    endpoint.path,
                    endpoint.method,
                    f"string-boundary:{property_pointer}:{constraint}:{len(candidate)}",
                ),
                category="negative",
                path=positive.path,
                method=positive.method,
                parameters=deepcopy(positive.parameters),
                request_body=GeneratedBody(
                    media_type=selection.key, value=generated_value
                ),
                security=deepcopy(positive.security),
                response_expectations=deepcopy(positive.response_expectations),
                provenance=(
                    *positive.provenance,
                    schema_pointer,
                    constraint_pointer,
                    f"violated_constraint:{constraint}:{property_pointer}",
                ),
                expected_outcome="request_rejection_status_unspecified",
                violated_constraint=constraint,
                affected_property=property_pointer,
            )
        )

    return tuple(cases), tuple(diagnostics)


def _string_boundary_candidate(
    schema: dict[str, Any], constraint: str, version: str
) -> str | None:
    """Return the first deterministic string violating one length bound only."""
    if constraint == "minLength":
        boundary = schema[constraint]
        if boundary == 0:
            return None
        candidate_length = boundary - 1
    elif constraint == "maxLength":
        boundary = schema[constraint]
        candidate_length = boundary + 1
    else:
        return None

    if "const" in schema:
        candidates = [schema["const"]]
    elif "enum" in schema:
        candidates = schema["enum"]
    else:
        if candidate_length > _MAX_COLLECTION_SIZE:
            return None
        candidates = ["x" * candidate_length]

    other_constraints_schema = {
        key: value for key, value in schema.items() if key != constraint
    }
    for candidate in candidates:
        if not isinstance(candidate, str):
            continue
        if constraint == "minLength" and len(candidate) >= boundary:
            continue
        if constraint == "maxLength" and len(candidate) <= boundary:
            continue
        try:
            if _matches(other_constraints_schema, candidate, version, "request", 0):
                return candidate
        except _UnsupportedOperation:
            continue
    return None


def _string_boundary_diagnostic(
    endpoint: Endpoint,
    code: str,
    message: str,
    pointer: str,
    reference_uri: str | None = None,
) -> GenerationDiagnostic:
    return GenerationDiagnostic(
        code=code,
        message=message,
        endpoint_path=endpoint.path,
        endpoint_method=endpoint.method,
        source_pointer=pointer,
        reference_uri=reference_uri,
    )


class _ArrayItemUnavailable(Exception):
    """The array schema gives no deterministic valid item to build an array."""


def _array_bound_negative_cases(
    endpoint: Endpoint, positive: GeneratedTestCase, api: ApiModel
) -> tuple[tuple[GeneratedTestCase, ...], tuple[GenerationDiagnostic, ...]]:
    """Generate minItems, maxItems and uniqueItems violations for body arrays.

    Targets are a root array, array properties present in the positive request
    body, and optional (writable) array properties that are absent from it when
    their parent object is present. After these, only element 0 of each present non-empty array is visited, through
    its items schema: an element that is an object contributes the same
    targets as any object, and an element that is an array is a target itself.
    A case below an array or items schema with ``enum`` or ``const`` is not
    generated, because the changed element would also violate that literal.

    A third phase handles absent optional (writable) object properties whose
    subtree holds an array-bound target. Such a parent is created with
    ``_select_value`` in the negative body only, never in the positive one, and
    the normal traversal runs on it. A parent with ``const`` or ``enum`` is not
    created (``array_bound_no_safe_candidate``), and one that cannot be built
    gives ``array_bound_unsupported_schema``. The phase is isolated: if it
    exhausts a budget, its cases and diagnostics are dropped, case counters are
    restored, and one budget diagnostic is reported; earlier cases are kept.

    A fourth phase handles present empty arrays whose ``items`` subtree holds an
    array-bound target: one element is created with ``_select_value`` in the
    negative body only (also at the root), discovery alternates between empty
    arrays and absent parents until nothing new is left, and ``const``/``enum``
    along the visited schemas are checked on the final body. It is isolated in
    the same way as phase 3.
    """
    version = api.openapi_version
    resolved = _resolved_request_body(endpoint, api)
    if resolved is None or positive.request_body is None:
        return (), ()
    request_body, body_pointer = resolved
    selection = _select_request_media_type(request_body, body_pointer)
    if selection.media is None:
        return (), ()
    media = selection.media
    if media.schema is None or not isinstance(media.schema.raw, dict):
        return (), ()

    root_pointer = _child(selection.pointer, "schema")
    # (path, constraint, candidate, schema pointer, parents created for it)
    targets: list[tuple[tuple[str, ...], str, list[Any], str, _Insertions]] = []
    diagnostics: list[GenerationDiagnostic] = []
    # Present non-empty arrays whose element 0 is visited after all other
    # targets, and the keyword pointer of an enclosing enum/const, if any.
    pending: list[
        tuple[dict[str, Any], list[Any], tuple[str, ...], str, str | None, _Insertions, tuple[str, ...]]
    ] = []
    blocker: list[str | None] = [None]
    # Absent optional object properties, visited last (see the phase 3 below),
    # with the parents already created above them and the schema pointers
    # already entered, which ends recursive optional schemas.
    absent_parents: list[
        tuple[dict[str, Any], str, tuple[str, ...], str | None, _Insertions, tuple[str, ...]]
    ] = []
    insertions: list[_Insertions] = [()]
    entered: list[tuple[str, ...]] = [()]
    # Present empty arrays, visited by phase 4 (see below), with the parents and
    # elements already created above them and the schema pointers already entered.
    empty_arrays: list[
        tuple[dict[str, Any], str, tuple[str, ...], _Insertions, tuple[str, ...]]
    ] = []
    # The followed schema and its resolved pointer of every visited value path.
    visited: dict[tuple[str, ...], tuple[dict[str, Any], str]] = {}
    # Phase 4 decides literals on the final body, so the earlier per-target
    # enum/const blocker is switched off while it runs.
    final_body_mode: list[bool] = [False]

    def report(
        code: str, message: str, pointer: str, reference_uri: str | None = None
    ) -> None:
        diagnostics.append(
            _array_bound_diagnostic(endpoint, code, message, pointer, reference_uri)
        )

    def report_issue(issue: _UnsupportedOperation) -> None:
        report(
            "array_bound_unsupported_schema",
            str(issue),
            issue.pointer,
            issue.reference_uri,
        )

    def array_candidates(
        schema: dict[str, Any],
        pointer: str,
        path: tuple[str, ...],
        constraints: tuple[str, ...],
    ) -> None:
        """Collect one candidate per constraint, or explain why there is none."""
        if "minItems" in schema and "maxItems" in schema and schema["minItems"] > schema["maxItems"]:
            report(
                "array_bound_contradictory_bounds",
                "minItems is greater than maxItems; no array-length case was generated.",
                pointer,
            )
            return
        item_state: list[Any] = []
        reported_issues: list[tuple[str, str | None, str]] = []

        def select_item() -> Any:
            if "items" not in schema:
                raise _ArrayItemUnavailable("The array schema declares no items schema.")
            items_pointer = _child(pointer, "items")
            item_schema = _check_schema(schema["items"], version, items_pointer, "request", 1)
            if item_schema is False:
                raise _ArrayItemUnavailable("The items schema accepts no value.")
            if item_schema is True:
                return None
            value, _ = _select_value(
                item_schema, version, [], items_pointer, direction="request"
            )
            return value

        def item() -> Any:
            # Selected at most once per property, and only when a candidate needs
            # an item. An unsupported items schema is remembered, so one root
            # cause is reported once even when both bounds need an item.
            if not item_state:
                try:
                    item_state.append(select_item())
                except _UnsupportedOperation as issue:
                    item_state.append(issue)
            if isinstance(item_state[0], _UnsupportedOperation):
                raise item_state[0]
            return item_state[0]

        for constraint in constraints:
            constraint_pointer = _child(pointer, constraint)
            if constraint == "uniqueItems":
                if schema.get("maxItems", 2) < 2:
                    report(
                        "array_bound_no_safe_candidate",
                        f"uniqueItems cannot be violated: maxItems is {schema['maxItems']}, so no array has two items.",
                        constraint_pointer,
                    )
                    continue
                # Two equal items are the smallest violation; minItems may need more.
                length = max(2, schema.get("minItems", 0))
            elif constraint == "minItems":
                if schema["minItems"] == 0:
                    report(
                        "array_bound_no_safe_candidate",
                        "minItems is 0, so no array can have fewer items.",
                        constraint_pointer,
                    )
                    continue
                length = schema["minItems"] - 1
            else:
                length = schema["maxItems"] + 1
            if length > _MAX_COLLECTION_SIZE:
                report(
                    "array_bound_no_safe_candidate",
                    f"A violating array would need {_integer_text(length)} items, above the limit of {_MAX_COLLECTION_SIZE}.",
                    constraint_pointer,
                )
                continue
            if constraint != "uniqueItems" and schema.get("uniqueItems") is True and length > 1:
                report(
                    "array_bound_no_safe_candidate",
                    f"No deterministic array of {length} items violates '{constraint}' without also violating uniqueItems.",
                    constraint_pointer,
                )
                continue
            try:
                candidate = _array_candidate(
                    schema, constraint, length, item, version, pointer
                )
            except _ArrayItemUnavailable as issue:
                report("array_bound_no_safe_candidate", str(issue), constraint_pointer)
                continue
            except _UnsupportedOperation as issue:
                issue_key = (issue.pointer, issue.reference_uri, str(issue))
                if issue_key not in reported_issues:
                    reported_issues.append(issue_key)
                    report(
                        "array_bound_unsupported_schema",
                        str(issue),
                        issue.pointer,
                        issue.reference_uri,
                    )
                continue
            if candidate is None:
                report(
                    "array_bound_no_safe_candidate",
                    f"No deterministic array safely violates '{constraint}' while satisfying the other supported constraints.",
                    constraint_pointer,
                )
            elif blocker[0] is not None:
                # Changing this element would also break an enclosing literal.
                report(
                    "array_bound_no_safe_candidate",
                    (
                        f"The '{constraint}' case for an array element would also "
                        f"violate the enclosing literal at {blocker[0]}; no case was generated."
                    ),
                    constraint_pointer,
                )
            else:
                targets.append((path, constraint, candidate, pointer, insertions[0]))

    def target_array(
        child_schema: dict[str, Any], child_pointer: str, child_path: tuple[str, ...]
    ) -> None:
        """Validate the array keywords of one schema and collect its candidates."""
        constraints = tuple(
            key for key in ("minItems", "maxItems") if key in child_schema
        )
        if child_schema.get("uniqueItems") is True:
            constraints = (*constraints, "uniqueItems")
        if constraints:
            try:
                # Bounds and type are validated here. The items schema is
                # validated only when a candidate actually needs an item.
                _check_schema(
                    {k: v for k, v in child_schema.items() if k != "items"},
                    version,
                    child_pointer,
                    "request",
                    0,
                )
                allowed_types = (
                    _types(child_schema["type"], version, _child(child_pointer, "type"))
                    if "type" in child_schema
                    else None
                )
            except _UnsupportedOperation as issue:
                report_issue(issue)
            else:
                if allowed_types is not None and "array" not in allowed_types:
                    for constraint in constraints:
                        report(
                            "array_bound_non_array_type",
                            (
                                "uniqueItems does not apply to this property's declared type."
                                if constraint == "uniqueItems"
                                else "Array-size constraints do not apply to this property's declared type."
                            ),
                            _child(child_pointer, constraint),
                        )
                else:
                    array_candidates(child_schema, child_pointer, child_path, constraints)

    def visit(schema: Any, value: Any, path: tuple[str, ...], pointer: str) -> None:
        followed = _follow_property_schema(schema, pointer, report_issue)
        if followed is None:
            return
        schema, pointer = followed
        if isinstance(schema, dict):
            visited[path] = (schema, pointer)
        if not path and isinstance(schema, dict):
            # A root-level array body.
            target_array(schema, pointer, path)
        if isinstance(schema, dict) and isinstance(value, list) and value:
            # Elements are visited after every other target was collected.
            pending.append(
                (schema, value, path, pointer, blocker[0], insertions[0], entered[0])
            )
        elif (
            isinstance(schema, dict)
            and isinstance(value, list)
            and schema.get("readOnly") is not True
        ):
            empty_arrays.append((schema, pointer, path, insertions[0], entered[0]))
        if not isinstance(schema, dict) or not isinstance(value, dict):
            return
        properties = schema.get("properties")
        if not isinstance(properties, dict):
            return
        for name in sorted(properties):
            child_pointer = _child(pointer, "properties", name)
            if name not in value:
                # An optional property absent from the positive body: its parent
                # is present, so the array can be added. Reference problems are
                # not reported here, because the property is not known to be an
                # array. Nothing below an absent property is traversed.
                absent = _follow_property_schema(
                    properties[name], child_pointer, lambda issue: None
                )
                if (
                    absent is not None
                    and isinstance(absent[0], dict)
                    and absent[0].get("readOnly") is not True
                ):
                    target_array(absent[0], absent[1], (*path, name))
                    if _is_object_with_properties(absent[0]):
                        absent_parents.append(
                            (
                                absent[0],
                                absent[1],
                                (*path, name),
                                blocker[0],
                                insertions[0],
                                entered[0],
                            )
                        )
                continue
            followed_child = _follow_property_schema(
                properties[name], child_pointer, report_issue
            )
            if followed_child is None:
                continue
            child_schema, child_pointer = followed_child
            child_path = (*path, name)
            if not isinstance(child_schema, dict):
                continue

            target_array(child_schema, child_pointer, child_path)

            visit(child_schema, value[name], child_path, child_pointer)

    def visit_element(
        schema: dict[str, Any],
        value: list[Any],
        path: tuple[str, ...],
        pointer: str,
        inherited: str | None,
    ) -> None:
        """Visit element 0 of one present array through its items schema."""
        if "items" not in schema:
            return
        followed = _follow_property_schema(
            schema["items"], _child(pointer, "items"), report_issue
        )
        if followed is None or not isinstance(followed[0], dict):
            return
        item_schema, item_pointer = followed
        element_path = (*path, "0")
        # A literal on this array or on its items schema fixes every element
        # value, so a changed element would also violate it.
        outer = inherited or _literal_pointer(schema, pointer)
        element = value[0]
        if isinstance(element, list):
            blocker[0] = None if final_body_mode[0] else outer
            target_array(item_schema, item_pointer, element_path)
        blocker[0] = (
            None
            if final_body_mode[0]
            else outer or _literal_pointer(item_schema, item_pointer)
        )
        if isinstance(element, (dict, list)):
            visit(item_schema, element, element_path, item_pointer)

    def drain_pending(start: int) -> None:
        """Visit the elements queued from index start; the queue grows meanwhile."""
        index = start
        while index < len(pending):
            schema, value, path, pointer, inherited, created, chain = pending[index]
            blocker[0], insertions[0], entered[0] = inherited, created, chain
            visit_element(schema, value, path, pointer, inherited)
            index += 1
        blocker[0], insertions[0], entered[0] = None, (), ()

    visit(media.schema.raw, positive.request_body.value, (), root_pointer)
    drain_pending(0)

    def assemble(
        target: tuple[tuple[str, ...], str, list[Any], str, _Insertions]
    ) -> Any:
        """The negative body of one target: its created values, then its candidate."""
        path, _, candidate, _, created = target
        if path:
            generated_value = deepcopy(positive.request_body.value)
            for created_path, created_value in created:
                if created_path:
                    _assign_at(generated_value, created_path, deepcopy(created_value))
                else:
                    # A created element of an empty root array replaces the body.
                    generated_value = deepcopy(created_value)
            _assign_at(generated_value, path, candidate)
        else:
            # A root-level array replaces the whole body.
            generated_value = candidate
        return generated_value

    def build_case(
        target: tuple[tuple[str, ...], str, list[Any], str, _Insertions]
    ) -> GeneratedTestCase:
        path, constraint, candidate, schema_pointer, _ = target
        generated_value = assemble(target)

        # The empty JSON Pointer addresses the body root itself.
        property_pointer = _json_pointer(path) if path else ""
        constraint_pointer = _child(schema_pointer, constraint)
        return _counted_case(
            case_id=build_case_id(
                "negative",
                endpoint.path,
                endpoint.method,
                f"array-bound:{property_pointer}:{constraint}:{len(candidate)}",
            ),
            category="negative",
            path=positive.path,
            method=positive.method,
            parameters=deepcopy(positive.parameters),
            request_body=GeneratedBody(
                media_type=selection.key, value=generated_value
            ),
            security=deepcopy(positive.security),
            response_expectations=deepcopy(positive.response_expectations),
            provenance=(
                *positive.provenance,
                schema_pointer,
                constraint_pointer,
                f"violated_constraint:{constraint}:{property_pointer}",
            ),
            expected_outcome="request_rejection_status_unspecified",
            violated_constraint=constraint,
            affected_property=property_pointer,
        )

    def literal_block(
        target: tuple[tuple[str, ...], str, list[Any], str, _Insertions]
    ) -> tuple[str, bool] | None:
        """The first visited literal that rejects the final body, and whether it is an array's.

        The lineage is the already-recorded ``visited`` chain of the target's path,
        including the target's own node; no schema is traversed or resolved again.
        A literal on an array node (also a root array) or on an ``items`` schema (an
        element of an array) is array-specific; object ancestors and an object root are not.
        """
        path = target[0]
        lineage: _Lineage = tuple(
            (*visited[path[:length]], path[:length])
            for length in range(len(path) + 1)
            if path[:length] in visited
        )
        if not _lineage_has_literal(lineage):
            return None
        final_body = assemble(target)
        index = _literal_conflict_index(lineage, final_body)
        if index is None:
            return None
        schema, pointer, node_path = lineage[index]
        keyword = _literal_pointer(schema, pointer)
        assert keyword is not None
        # The role comes from the final value: an array node holds a list, and an
        # ``items`` schema describes an element of a list. A schema's own keywords
        # (an inapplicable ``items`` on an object) do not matter.
        array_specific = _is_array_value_at(final_body, node_path) or (
            bool(node_path) and _is_array_value_at(final_body, node_path[:-1])
        )
        return keyword, array_specific

    def report_literal_block(
        target: tuple[tuple[str, ...], str, list[Any], str, _Insertions],
        blocked: tuple[str, bool],
    ) -> None:
        keyword, array_specific = blocked
        property_pointer = _json_pointer(target[0])
        if array_specific:
            report(
                "array_bound_no_safe_candidate",
                _ancestor_literal_message(target[1], property_pointer, keyword),
                keyword,
            )
        else:
            diagnostics.append(
                _ancestor_literal_diagnostic(endpoint, target[1], property_pointer, keyword)
            )

    def build_unblocked(
        start: int,
    ) -> list[GeneratedTestCase]:
        """Cases of ``targets[start:]``; literal-blocked ones are reported, not built."""
        built: list[GeneratedTestCase] = []
        for target in targets[start:]:
            blocked = literal_block(target)
            if blocked is not None:
                report_literal_block(target, blocked)
                continue
            built.append(build_case(target))
        return built

    cases = build_unblocked(0)

    # Phase 3: array bounds below absent optional object properties. The parent
    # is created in the negative body only; the positive body is not changed.
    # The whole phase is isolated, so a limit reached here drops only its own
    # cases and diagnostics and never the cases built above.
    scan_results: dict[str, bool] = {}

    def has_array_bounds(schema: dict[str, Any], pointer: str) -> bool:
        """Whether a schema subtree declares array bounds, so a parent is worth creating."""
        if pointer in scan_results:
            return scan_results[pointer]
        seen: set[str] = set()

        def scan(node: Any, node_pointer: str, depth: int, top: bool) -> bool:
            followed = _follow_property_schema(node, node_pointer, _skip_issue)
            if followed is None or depth > _MAX_DEPTH:
                return False
            node, node_pointer = followed
            if not isinstance(node, dict) or node_pointer in seen:
                return False
            seen.add(node_pointer)
            if not top and node.get("readOnly") is True:
                return False
            if "minItems" in node or "maxItems" in node or node.get("uniqueItems") is True:
                return True
            properties = node.get("properties")
            if isinstance(properties, dict):
                for name in sorted(properties):
                    if scan(properties[name], _child(node_pointer, "properties", name), depth + 1, False):
                        return True
            return "items" in node and scan(
                node["items"], _child(node_pointer, "items"), depth + 1, False
            )

        scan_results[pointer] = scan(schema, pointer, 0, True)
        return scan_results[pointer]

    def create_absent_parents(start: int = 0) -> int:
        """Create the parents queued from index start; returns the next unprocessed index."""
        index = start
        while index < len(absent_parents):  # grows while parents are created
            schema, pointer, path, inherited, created, chain = absent_parents[index]
            index += 1
            if pointer in chain or not has_array_bounds(schema, pointer):
                continue
            literal = inherited or _literal_pointer(schema, pointer)
            if literal is not None:
                report(
                    "array_bound_no_safe_candidate",
                    (
                        f"Array-bound cases below the absent optional property "
                        f"'{_json_pointer(path)}' were not generated: creating it would "
                        f"also violate the literal at {literal}."
                    ),
                    literal,
                )
                continue
            try:
                value, _ = _select_value(schema, version, [], pointer, direction="request")
            except _UnsupportedOperation as issue:
                report_issue(issue)
                continue
            if not isinstance(value, dict):
                continue
            insertions[0] = (*created, (path, value))
            entered[0] = (*chain, pointer)
            mark = len(pending)
            visit(schema, value, path, pointer)
            drain_pending(mark)
        return index

    budget = _BUDGET.get()
    counts = budget.case_counts() if budget is not None else None
    target_mark, diagnostic_mark = len(targets), len(diagnostics)
    empty_mark = len(empty_arrays)
    try:
        create_absent_parents()
        cases.extend(build_unblocked(target_mark))
    except _BudgetExhausted as exhausted:
        if budget is not None and counts is not None:
            budget.restore_case_counts(counts)
        del targets[target_mark:]
        del diagnostics[diagnostic_mark:]
        # Empty arrays registered inside the dropped parents must not reach phase 4.
        del empty_arrays[empty_mark:]
        blocker[0], insertions[0], entered[0] = None, (), ()
        what = exhausted.unit or {
            _EXPANSION_BUDGET_CODE: "schema reference expansions",
            _PATTERN_BUDGET_CODE: "pattern evaluations",
        }.get(exhausted.code, "generated test cases")
        report(
            exhausted.code,
            (
                f"The per-{exhausted.scope} limit of {exhausted.limit} {what} was reached "
                "while generating array-bound cases for absent optional parent objects. "
                "Those cases were skipped; the other array-bound cases of this endpoint "
                "were kept."
            ),
            exhausted.pointer or _endpoint_pointer(endpoint),
            exhausted.reference_uri,
        )

    # Phase 4: array bounds below the items of present empty arrays. One element is
    # created in the negative body only, and discovery alternates between empty
    # arrays and absent parents until no unprocessed entry is left. Entries stay in
    # their lists and each is processed once through a growing index, so the loop
    # ends: a value only gets deeper by creating a parent or element, and an entry
    # whose schema pointer was already entered on its path is skipped. Like phase 3,
    # the phase is isolated. Entries still queued from a rolled-back phase 3 are
    # left behind by taking the start indexes here.
    def process_empty(
        entry: tuple[dict[str, Any], str, tuple[str, ...], _Insertions, tuple[str, ...]]
    ) -> None:
        schema, pointer, path, created, chain = entry
        if pointer in chain or "items" not in schema:
            return
        items_pointer = _child(pointer, "items")
        followed = _follow_property_schema(schema["items"], items_pointer, _skip_issue)
        if (
            followed is None
            or not isinstance(followed[0], dict)
            or not has_array_bounds(followed[0], followed[1])
        ):
            return
        maximum = schema.get("maxItems")
        if _bounded_int(maximum) and maximum < 1:
            report(
                "array_bound_no_safe_candidate",
                (
                    f"Array-bound cases below the items of the empty array "
                    f"'{_json_pointer(path) if path else '/'}' were not generated: "
                    "maxItems is 0, so an element cannot be added."
                ),
                _child(pointer, "maxItems"),
            )
            return
        try:
            element, _ = _select_value(
                schema["items"], version, [], items_pointer, direction="request"
            )
        except _UnsupportedOperation as issue:
            report_issue(issue)
            return
        if not isinstance(element, (dict, list)):
            return
        insertions[0] = (*created, (path, [element]))
        entered[0] = (*chain, pointer)
        mark = len(pending)
        visit_element(schema, [element], path, pointer, None)
        drain_pending(mark)

    def run_worklist(absent_start: int) -> None:
        empties_done, absents_done = 0, absent_start
        while empties_done < len(empty_arrays) or absents_done < len(absent_parents):
            while empties_done < len(empty_arrays):
                process_empty(empty_arrays[empties_done])
                empties_done += 1
            absents_done = create_absent_parents(absents_done)

    counts4 = budget.case_counts() if budget is not None else None
    target_mark4, diagnostic_mark4 = len(targets), len(diagnostics)
    final_body_mode[0] = True
    try:
        run_worklist(len(absent_parents))
        accepted = []
        seen_cases: set[tuple[tuple[str, ...], str, int]] = set()
        for target in targets[target_mark4:]:
            blocked = literal_block(target)
            if blocked is not None:
                report_literal_block(target, blocked)
                continue
            case_key = (target[0], target[1], len(target[2]))
            if case_key not in seen_cases:
                seen_cases.add(case_key)
                accepted.append(target)
        cases.extend([build_case(target) for target in accepted])
    except _BudgetExhausted as exhausted:
        if budget is not None and counts4 is not None:
            budget.restore_case_counts(counts4)
        del targets[target_mark4:]
        del diagnostics[diagnostic_mark4:]
        blocker[0], insertions[0], entered[0] = None, (), ()
        what = exhausted.unit or {
            _EXPANSION_BUDGET_CODE: "schema reference expansions",
            _PATTERN_BUDGET_CODE: "pattern evaluations",
        }.get(exhausted.code, "generated test cases")
        report(
            exhausted.code,
            (
                f"The per-{exhausted.scope} limit of {exhausted.limit} {what} was reached "
                "while generating array-bound cases for elements of present empty arrays. "
                "Those cases were skipped; the other array-bound cases of this endpoint "
                "were kept."
            ),
            exhausted.pointer or _endpoint_pointer(endpoint),
            exhausted.reference_uri,
        )
    finally:
        final_body_mode[0] = False

    return tuple(cases), tuple(diagnostics)


_Insertions = tuple[tuple[tuple[str, ...], Any], ...]


def _assign_at(root: Any, path: tuple[str, ...], value: Any) -> None:
    """Set the value at a body path whose steps are keys or list indexes."""
    parent = root
    for name in path[:-1]:
        parent = parent[int(name)] if isinstance(parent, list) else parent[name]
    parent[int(path[-1]) if isinstance(parent, list) else path[-1]] = value


def _value_at(root: Any, path: tuple[str, ...]) -> Any:
    """The value at a body path whose steps are keys or list indexes."""
    value = root
    for name in path:
        value = value[int(name)] if isinstance(value, list) else value[name]
    return value


def _literal_accepts(schema: dict[str, Any], value: Any) -> bool:
    """Whether the const and enum of a schema accept a value (JSON Schema equality)."""
    if "const" in schema and not _equal(value, schema["const"]):
        return False
    members = schema.get("enum")
    return not isinstance(members, list) or any(_equal(value, member) for member in members)


def _is_object_with_properties(schema: dict[str, Any]) -> bool:
    declared = schema.get("type")
    object_type = declared is None or declared == "object" or (
        isinstance(declared, list) and "object" in declared
    )
    return object_type and isinstance(schema.get("properties"), dict)


def _array_candidate(
    schema: dict[str, Any],
    constraint: str,
    length: int,
    item: Callable[[], Any],
    version: str,
    pointer: str,
) -> list[Any] | None:
    """Return a deterministic array violating one supported array constraint."""
    if "const" in schema or "enum" in schema:
        candidates = [schema["const"]] if "const" in schema else schema["enum"]
        other_constraints_schema = {
            key: value for key, value in schema.items() if key != constraint
        }
        items_checked = False
        for candidate in candidates:
            if not isinstance(candidate, list):
                continue
            if constraint == "minItems" and len(candidate) >= schema[constraint]:
                continue
            if constraint == "maxItems" and len(candidate) <= schema[constraint]:
                continue
            if constraint == "uniqueItems" and not _has_duplicate_items(candidate):
                continue
            if "items" in schema and not items_checked:
                # _matches checks items with a generic pointer. Check it first
                # so an unsupported items schema is reported at its real
                # location; the error reaches the caller, not a silent skip.
                _check_schema(
                    schema["items"], version, _child(pointer, "items"), "request", 1
                )
                items_checked = True
            if _matches(other_constraints_schema, candidate, version, "request", 0, pointer):
                return deepcopy(candidate)
        return None
    if length == 0:
        return []
    candidate = [deepcopy(item()) for _ in range(length)]
    if constraint == "uniqueItems" and not _has_duplicate_items(candidate):
        return None
    return candidate


def _literal_pointer(schema: dict[str, Any], pointer: str) -> str | None:
    """Pointer of a ``const`` or ``enum`` keyword in a schema, if it has one."""
    for keyword in ("const", "enum"):
        if keyword in schema:
            return _child(pointer, keyword)
    return None


# The strict ancestors of a negative target, root first: each is the followed
# schema, its pointer and its path in the body. Steps build it from the schemas
# they already follow, so checking it needs no further traversal or $ref work.
_Lineage = tuple[tuple[dict[str, Any], str, tuple[str, ...]], ...]


def _lineage_has_literal(lineage: _Lineage) -> bool:
    """Whether any schema on a lineage has a const or enum."""
    return any("const" in schema or "enum" in schema for schema, _, _ in lineage)


def _literal_conflict_index(lineage: _Lineage, final_body: Any) -> int | None:
    """Index of the first lineage node, root first, whose const/enum rejects a final body.

    A node that is absent from the final body has no value to validate.
    """
    for index, (schema, pointer, path) in enumerate(lineage):
        if _literal_pointer(schema, pointer) is None:
            continue
        try:
            value = _value_at(final_body, path)
        except (KeyError, IndexError, TypeError, ValueError):
            continue
        if not _literal_accepts(schema, value):
            return index
    return None


def _literal_conflict(lineage: _Lineage, final_body: Any) -> str | None:
    """Keyword pointer of the first const/enum, root first, that rejects a final body."""
    index = _literal_conflict_index(lineage, final_body)
    if index is None:
        return None
    schema, pointer, _ = lineage[index]
    return _literal_pointer(schema, pointer)


def _is_array_value_at(body: Any, path: tuple[str, ...]) -> bool:
    """Whether the final body holds an array at a path (an absent path holds none)."""
    try:
        return isinstance(_value_at(body, path), list)
    except (KeyError, IndexError, TypeError, ValueError):
        return False


def _ancestor_literal_message(constraint: str, property_pointer: str, keyword: str) -> str:
    return (
        f"The {constraint} case for '{property_pointer}' was not generated: the "
        f"changed body would also violate the literal at {keyword}."
    )


def _ancestor_literal_diagnostic(
    endpoint: Endpoint, constraint: str, property_pointer: str, keyword: str
) -> GenerationDiagnostic:
    return GenerationDiagnostic(
        code=_ANCESTOR_LITERAL_CODE,
        message=_ancestor_literal_message(constraint, property_pointer, keyword),
        endpoint_path=endpoint.path,
        endpoint_method=endpoint.method,
        source_pointer=keyword,
        reference_uri=None,
    )


def _has_duplicate_items(items: list[Any]) -> bool:
    """Whether two items are equal under the JSON Schema equality of _equal."""
    return any(
        _equal(items[i], items[j])
        for i in range(len(items))
        for j in range(i + 1, len(items))
    )


def _array_bound_diagnostic(
    endpoint: Endpoint,
    code: str,
    message: str,
    pointer: str,
    reference_uri: str | None = None,
) -> GenerationDiagnostic:
    return GenerationDiagnostic(
        code=code,
        message=message,
        endpoint_path=endpoint.path,
        endpoint_method=endpoint.method,
        source_pointer=pointer,
        reference_uri=reference_uri,
    )


def _numeric_boundary_negative_cases(
    endpoint: Endpoint, positive: GeneratedTestCase, api: ApiModel
) -> tuple[tuple[GeneratedTestCase, ...], tuple[GenerationDiagnostic, ...]]:
    """Generate one negative body candidate per safely targetable numeric bound."""
    version = api.openapi_version
    resolved = _resolved_request_body(endpoint, api)
    if resolved is None or positive.request_body is None:
        return (), ()
    request_body, body_pointer = resolved
    selection = _select_request_media_type(request_body, body_pointer)
    if selection.media is None:
        return (), ()
    media = selection.media
    if media.schema is None or not isinstance(media.schema.raw, (dict, bool)):
        return (), ()

    schema = media.schema.raw
    root_pointer = _child(selection.pointer, "schema")
    body_value = positive.request_body.value
    targets: list[tuple[tuple[str, ...], dict[str, Any], str, str, _Lineage]] = []
    issues: list[_UnsupportedOperation] = []
    _collect_numeric_targets(schema, (), root_pointer, targets, issues)

    cases: list[GeneratedTestCase] = []
    diagnostics: list[GenerationDiagnostic] = [
        GenerationDiagnostic(
            code=issue.code,
            message=str(issue),
            endpoint_path=endpoint.path,
            endpoint_method=endpoint.method,
            source_pointer=issue.pointer,
            reference_uri=issue.reference_uri,
        )
        for issue in issues
    ]
    for path, target_schema, schema_pointer, constraint, lineage in targets:
        keyword_pointer = _child(schema_pointer, constraint)
        try:
            _check_schema(target_schema, version, schema_pointer, "request", 0)
        except _UnsupportedOperation as issue:
            diagnostics.append(
                GenerationDiagnostic(
                    code=issue.code,
                    message=str(issue),
                    endpoint_path=endpoint.path,
                    endpoint_method=endpoint.method,
                    source_pointer=issue.pointer,
                    reference_uri=issue.reference_uri,
                )
            )
            continue
        candidate = _numeric_boundary_candidate(
            target_schema, constraint, version
        )
        if candidate is None:
            diagnostics.append(
                GenerationDiagnostic(
                    code="numeric_boundary_no_safe_candidate",
                    message=(
                        f"No deterministic numeric value was found that violates "
                        f"'{constraint}' while satisfying the other supported constraints."
                    ),
                    endpoint_path=endpoint.path,
                    endpoint_method=endpoint.method,
                    source_pointer=keyword_pointer,
                    reference_uri=None,
                )
            )
            continue

        value, candidate_key = candidate
        generated_value = deepcopy(body_value)
        parent = generated_value
        current_schema = schema
        current_schema_pointer = root_pointer
        parent_issue: _UnsupportedOperation | None = None
        for name in path[:-1]:
            try:
                current_schema, current_schema_pointer, _ = _follow_schema_reference(
                    current_schema, current_schema_pointer
                )
                properties = (
                    current_schema.get("properties")
                    if isinstance(current_schema, dict)
                    else None
                )
                child_schema, child_pointer, _ = _follow_schema_reference(
                    properties.get(name) if isinstance(properties, dict) else None,
                    _child(current_schema_pointer, "properties", name),
                )
            except _UnsupportedOperation as issue:
                parent_issue = issue
                parent = None
                break
            if not isinstance(child_schema, dict) or not isinstance(parent, dict):
                parent = None
                break
            if name not in parent:
                try:
                    child_value, _ = _select_value(
                        child_schema,
                        version,
                        [],
                        child_pointer,
                        direction="request",
                    )
                except _UnsupportedOperation as issue:
                    parent_issue = issue
                    parent = None
                    break
                if not isinstance(child_value, dict):
                    parent = None
                    break
                parent[name] = deepcopy(child_value)
            if not isinstance(parent[name], dict):
                parent = None
                break
            parent = parent[name]
            current_schema = child_schema
            current_schema_pointer = child_pointer
        if path and parent is None:
            if parent_issue is not None:
                diagnostics.append(
                    GenerationDiagnostic(
                        code=parent_issue.code,
                        message=str(parent_issue),
                        endpoint_path=endpoint.path,
                        endpoint_method=endpoint.method,
                        source_pointer=parent_issue.pointer,
                        reference_uri=parent_issue.reference_uri,
                    )
                )
                continue
            diagnostics.append(
                GenerationDiagnostic(
                    code="numeric_boundary_parent_not_generated",
                    message=(
                        "The numeric property's ancestor object could not be safely "
                        "generated; no boundary case was generated."
                    ),
                    endpoint_path=endpoint.path,
                    endpoint_method=endpoint.method,
                    source_pointer=schema_pointer,
                    reference_uri=None,
                )
            )
            continue
        if path:
            parent[path[-1]] = value
        else:
            generated_value = value

        property_pointer = _json_pointer(path) if path else ""
        if _lineage_has_literal(lineage):
            keyword = _literal_conflict(lineage, generated_value)
            if keyword is not None:
                diagnostics.append(
                    _ancestor_literal_diagnostic(
                        endpoint, constraint, property_pointer, keyword
                    )
                )
                continue
        cases.append(
            _counted_case(
                case_id=build_case_id(
                    "negative",
                    endpoint.path,
                    endpoint.method,
                    f"numeric-boundary:{property_pointer}:{constraint}:{candidate_key}",
                ),
                category="negative",
                path=positive.path,
                method=positive.method,
                parameters=deepcopy(positive.parameters),
                request_body=GeneratedBody(
                    media_type=selection.key, value=generated_value
                ),
                security=deepcopy(positive.security),
                response_expectations=deepcopy(positive.response_expectations),
                provenance=(
                    *positive.provenance,
                    schema_pointer,
                    keyword_pointer,
                    f"violated_constraint:{constraint}:{property_pointer}",
                ),
                expected_outcome="request_rejection_status_unspecified",
                violated_constraint=constraint,
                affected_property=property_pointer,
            )
        )

    return tuple(cases), tuple(diagnostics)


def _collect_numeric_targets(
    schema: Any,
    path: tuple[str, ...],
    pointer: str,
    targets: list[tuple[tuple[str, ...], dict[str, Any], str, str, _Lineage]],
    issues: list[_UnsupportedOperation],
    active: tuple[str, ...] = (),
    lineage: _Lineage = (),
) -> None:
    """Walk object schemas in stable property order and collect numeric bounds.

    Unusable references are appended to issues. A schema already being expanded
    (a recursive reference) is not expanded again. Each target carries the
    lineage of its strict ancestors, taken from the schemas this walk follows.
    """
    followed = _follow_property_schema(schema, pointer, issues.append)
    if followed is None:
        return
    schema, pointer = followed
    if not isinstance(schema, dict) or pointer in active:
        return
    schema_type = schema.get("type")
    if schema_type in ("integer", "number"):
        for constraint in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"):
            if (
                constraint == "minimum" and schema.get("exclusiveMinimum") is True
            ) or (constraint == "maximum" and schema.get("exclusiveMaximum") is True):
                continue
            if constraint in schema and not (
                constraint in ("exclusiveMinimum", "exclusiveMaximum")
                and isinstance(schema[constraint], bool)
                and schema[constraint] is False
            ):
                targets.append((path, schema, pointer, constraint, lineage))
        return

    properties = schema.get("properties")
    if not isinstance(properties, dict):
        return
    here: _Lineage = (*lineage, (schema, pointer, path))
    for name in sorted(properties):
        child_pointer = _child(pointer, "properties", name)
        followed_child = _follow_property_schema(properties[name], child_pointer, issues.append)
        if followed_child is None:
            continue
        child, child_pointer = followed_child
        if not isinstance(child, dict):
            continue
        if child.get("readOnly") is True:
            continue
        child_path = (*path, name)
        if child.get("type") in ("integer", "number"):
            if child.get("readOnly") is True:
                continue
            for constraint in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"):
                if (
                    constraint == "minimum" and child.get("exclusiveMinimum") is True
                ) or (constraint == "maximum" and child.get("exclusiveMaximum") is True):
                    continue
                if constraint in child and not (
                    constraint in ("exclusiveMinimum", "exclusiveMaximum")
                    and isinstance(child[constraint], bool)
                    and child[constraint] is False
                ):
                    targets.append((child_path, child, child_pointer, constraint, here))
        elif isinstance(child.get("properties"), dict):
            _collect_numeric_targets(
                child,
                child_path,
                child_pointer,
                targets,
                issues,
                (*active, pointer),
                here,
            )


def _numeric_boundary_candidate(
    schema: dict[str, Any], constraint: str, version: str
) -> tuple[int | float, str] | None:
    """Find a decimal-lattice value violating one bound and respecting the rest."""
    try:
        kind = schema.get("type")
        boundary = _active_numeric_bound(schema, constraint, version)
        if boundary is None:
            return None

        restricted_candidates: list[Any] = []
        if "const" in schema:
            restricted_candidates.append(schema["const"])
        elif "enum" in schema:
            restricted_candidates.extend(schema["enum"])
        if restricted_candidates:
            for raw_candidate in restricted_candidates:
                restricted = _as_decimal(raw_candidate)
                if restricted is None:
                    continue
                if not _violates_numeric_constraint(schema, constraint, restricted, version):
                    continue
                if not _numeric_schema_constraints_match(schema, restricted, version, constraint):
                    continue
                converted = _decimal_to_json_number(restricted, kind)
                if converted is not None:
                    return converted, _decimal_key(restricted)
            return None

        lower: tuple[Decimal, bool] | None = None
        upper: tuple[Decimal, bool] | None = None

        def add_lower(bound: Decimal, inclusive: bool) -> None:
            nonlocal lower
            if lower is None or bound > lower[0] or (bound == lower[0] and not inclusive):
                lower = (bound, inclusive)
            elif bound == lower[0] and not inclusive:
                lower = (bound, False)

        def add_upper(bound: Decimal, inclusive: bool) -> None:
            nonlocal upper
            if upper is None or bound < upper[0] or (bound == upper[0] and not inclusive):
                upper = (bound, inclusive)
            elif bound == upper[0] and not inclusive:
                upper = (bound, False)

        for key, side, strict in _effective_numeric_bounds(schema, version):
            if key == constraint:
                continue
            bound = _numeric_bound_value(schema, key, version)
            if bound is None:
                continue
            (add_lower if side == "lower" else add_upper)(bound, not strict)

        # Implicit format ranges are enforced as an "other constraint" by
        # _numeric_schema_constraints_match. The nearest violating lattice value
        # is the only candidate, so a range check on it is sufficient.
        if constraint in ("minimum", "exclusiveMinimum"):
            add_upper(boundary, inclusive=constraint == "exclusiveMinimum")
        else:
            add_lower(boundary, inclusive=constraint == "exclusiveMaximum")

        if lower is not None and upper is not None:
            if lower[0] > upper[0] or (
                lower[0] == upper[0] and not (lower[1] and upper[1])
            ):
                return None

        multiple = _as_decimal(schema.get("multipleOf"))
        if multiple is not None and multiple <= 0:
            return None
        if multiple is None:
            if kind == "integer":
                step = Decimal(1)
            else:
                precision = max(
                    (
                        _decimal_places(bound[0])
                        for bound in (lower, upper)
                        if bound is not None
                    ),
                    default=0,
                )
                step = Decimal(1).scaleb(-precision) if precision else Decimal(1)
        else:
            if kind == "integer":
                # Integer values that are multiples of p/q are spaced by p
                # when p/q is in reduced form (e.g. multiples of 0.5 include
                # every integer, while multiples of 1.5 include every 3rd).
                numerator, _ = multiple.as_integer_ratio()
                step = Decimal(abs(numerator))
            else:
                step = multiple

        # When supported constraints bound the candidate to a narrow interval,
        # its midpoint is a deterministic interior candidate. This avoids
        # choosing a precision-derived step that jumps over that interval.
        if kind == "number" and multiple is None and lower is not None and upper is not None:
            midpoint_precision = (
                len(lower[0].as_tuple().digits)
                + len(upper[0].as_tuple().digits)
                + abs(lower[0].as_tuple().exponent)
                + abs(upper[0].as_tuple().exponent)
                + 4
            )
            with localcontext() as context:
                context.prec = max(context.prec, midpoint_precision)
                value = (lower[0] + upper[0]) / 2
        elif constraint in ("minimum", "exclusiveMinimum"):
            if upper is None:
                anchor = boundary
                inclusive = constraint == "exclusiveMinimum"
            else:
                anchor, inclusive = upper
            units = _decimal_floor_units(anchor, step)
            value = _decimal_product(units, step)
            if not inclusive and value == anchor:
                value -= step

        else:
            if lower is None:
                anchor = boundary
                inclusive = constraint == "exclusiveMaximum"
            else:
                anchor, inclusive = lower
            units = _decimal_ceil_units(anchor, step)
            value = _decimal_product(units, step)
            if not inclusive and value == anchor:
                value += step

        if kind == "integer" and value != value.to_integral_value():
            return None
        if lower is not None and (value < lower[0] or (value == lower[0] and not lower[1])):
            return None
        if upper is not None and (value > upper[0] or (value == upper[0] and not upper[1])):
            return None
        if not _violates_numeric_constraint(schema, constraint, value, version):
            return None
        if not _numeric_schema_constraints_match(schema, value, version, constraint):
            return None
        converted = _decimal_to_json_number(value, kind)
        if converted is not None:
            return converted, _decimal_key(value)
        if kind == "number":
            return _float_boundary_fallback(schema, constraint, version, boundary)
        return None
    except (InvalidOperation, OverflowError, ValueError):
        return None


def _float_boundary_fallback(
    schema: dict[str, Any], constraint: str, version: str, boundary: Decimal
) -> tuple[float, str] | None:
    """Try adjacent JSON float values when the decimal lattice is not representable."""
    try:
        rounded = float(boundary)
    except (OverflowError, ValueError):
        return None
    if not math.isfinite(rounded):
        return None
    direction = -math.inf if constraint in ("minimum", "exclusiveMinimum") else math.inf
    adjacent = math.nextafter(rounded, direction)
    values = sorted(
        {rounded, adjacent}, key=lambda item: abs(Decimal(str(item)) - boundary)
    )
    for candidate in values:
        exact_value = Decimal(str(candidate))
        if not _violates_numeric_constraint(schema, constraint, exact_value, version):
            continue
        if not _numeric_schema_constraints_match(schema, exact_value, version, constraint):
            continue
        return candidate, _decimal_key(exact_value)
    return None


def _collect_valid_edge_targets(
    schema: Any,
    value: Any,
    path: tuple[str, ...],
    pointer: str,
    targets: list[tuple[tuple[str, ...], dict[str, Any], str, str]],
) -> None:
    """Collect numeric schemas that have a value in the baseline body.

    The walk follows the baseline value, so only properties and array elements
    that the baseline already holds are targeted. Of an array, only the first
    element is targeted. Unusable references are skipped without a diagnostic:
    the baseline and the negative steps already report them.
    """
    followed = _follow_property_schema(schema, pointer, _skip_issue)
    if followed is None:
        return
    schema, pointer = followed
    if not isinstance(schema, dict) or schema.get("readOnly") is True:
        return
    kind = schema.get("type")
    if kind in ("integer", "number"):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return
        targets.extend(
            (path, schema, pointer, constraint) for constraint in _NUMERIC_EDGE_CONSTRAINTS
        )
    elif kind in (None, "object") and isinstance(value, dict):
        properties = schema.get("properties")
        if not isinstance(properties, dict):
            return
        for name in sorted(properties):
            if name in value:
                _collect_valid_edge_targets(
                    properties[name],
                    value[name],
                    (*path, name),
                    _child(pointer, "properties", name),
                    targets,
                )
    elif kind == "array" and isinstance(value, list) and value and "items" in schema:
        _collect_valid_edge_targets(
            schema["items"], value[0], (*path, "0"), _child(pointer, "items"), targets
        )


def _numeric_edge_candidate(
    schema: dict[str, Any], constraint: str, version: str
) -> tuple[int | float, str] | None:
    """The nearest valid lattice value at or just inside one declared bound.

    An inclusive bound gives the bound itself when it is a valid value. Otherwise
    the nearest value of the schema's lattice (``multipleOf``, whole numbers for
    integers, or the bound's own decimal precision) inside the bound is used. The
    value must satisfy every supported numeric constraint. All arithmetic is
    Decimal arithmetic. None means that no safe value exists.
    """
    try:
        kind = schema.get("type")
        boundary = _active_numeric_bound(schema, constraint, version)
        if boundary is None:
            return None
        multiple = _as_decimal(schema.get("multipleOf"))
        if "multipleOf" in schema and (multiple is None or multiple <= 0):
            return None
        if kind == "number" and multiple is None:
            return _nearest_float_edge_candidate(schema, constraint, version)
        if multiple is None:
            step = (
                Decimal(1)
                if kind == "integer"
                else Decimal(1).scaleb(-_decimal_places(boundary))
            )
        elif kind == "integer":
            # Integer multiples of p/q (in lowest terms) are spaced by p.
            step = Decimal(abs(multiple.as_integer_ratio()[0]))
        else:
            step = multiple

        if constraint in ("minimum", "exclusiveMinimum"):
            units = _decimal_ceil_units(boundary, step)
            if constraint == "exclusiveMinimum" and _decimal_product(units, step) == boundary:
                units += 1
        else:
            units = _decimal_floor_units(boundary, step)
            if constraint == "exclusiveMaximum" and _decimal_product(units, step) == boundary:
                units -= 1
        value = _decimal_product(units, step)
        if not _numeric_schema_constraints_match(schema, value, version, ""):
            return None
        converted = _decimal_to_json_number(value, kind)
        if converted is None:
            return None
        return converted, _decimal_key(value)
    except (InvalidOperation, OverflowError, ValueError):
        return None


def _nearest_float_edge_candidate(
    schema: dict[str, Any], constraint: str, version: str
) -> tuple[int | float, str] | None:
    """The nearest JSON number inside the targeted side of a ``number`` schema.

    The side's effective bound is the strictest of every active bound on that
    side (and the format range). The result is the smallest (lower side) or
    largest (upper side) float whose JSON text satisfies it. No valid value
    lies nearer, so if that value breaks another constraint, none exists.
    Floats only locate candidates; every comparison uses Decimal values.
    """
    lower: tuple[Decimal, bool] | None = None
    upper: tuple[Decimal, bool] | None = None
    for key, side, strict in _effective_numeric_bounds(schema, version):
        bound = _numeric_bound_value(schema, key, version)
        if bound is None:
            continue
        if side == "lower":
            if lower is None or bound > lower[0] or (bound == lower[0] and strict):
                lower = (bound, strict)
        elif upper is None or bound < upper[0] or (bound == upper[0] and strict):
            upper = (bound, strict)
    format_range = _FORMAT_RANGES.get(schema.get("format"))
    if format_range is not None:
        if lower is None or format_range[0] > lower[0]:
            lower = (format_range[0], False)
        if upper is None or format_range[1] < upper[0]:
            upper = (format_range[1], False)

    is_lower = constraint in ("minimum", "exclusiveMinimum")
    side_bound = lower if is_lower else upper
    if side_bound is None:
        return None
    bound, strict = side_bound
    toward = math.inf if is_lower else -math.inf

    def valid(candidate: float) -> bool:
        if not math.isfinite(candidate):
            return False
        value = Decimal(str(candidate))
        if is_lower:
            return value > bound or (value == bound and not strict)
        return value < bound or (value == bound and not strict)

    start = float(bound)
    if math.isinf(start):
        # Outside the finite float range: a bound on the far side of the range
        # admits no finite value; on the near side the extreme finite float is
        # the nearest one, and the checks below still apply to it.
        if (start > 0) == is_lower:
            return None
        start = math.nextafter(start, 0.0)
    current = start
    if valid(current):
        # The rounded float may sit past the bound; a nearer valid float may exist.
        while valid(previous := math.nextafter(current, -toward)):
            current = previous
    else:
        while not valid(current):
            current = math.nextafter(current, toward)
            if not math.isfinite(current):
                return None
    value = Decimal(str(current))
    if not _numeric_schema_constraints_match(schema, value, version, ""):
        return None
    converted = _decimal_to_json_number(value, "number")
    if converted is None:
        return None
    return converted, _decimal_key(value)


def _edge_bound_owners(schema: dict[str, Any], version: str) -> frozenset[str]:
    """The keywords that define the effective lower and upper numeric boundaries.

    On each side the strictest bound owns the boundary. Of equal bounds the
    exclusive one owns it, and a tie of equal strictness goes to the keyword
    that comes first. An implicit format range stricter than every declared
    bound is owned by no keyword.
    """
    best: dict[str, tuple[Decimal, bool, str | None]] = {}
    for key, side, strict in _effective_numeric_bounds(schema, version):
        bound = _numeric_bound_value(schema, key, version)
        if bound is None:
            continue
        current = best.get(side)
        if (
            current is None
            or (bound > current[0] if side == "lower" else bound < current[0])
            or (bound == current[0] and strict and not current[1])
        ):
            best[side] = (bound, strict, key)
    format_range = _FORMAT_RANGES.get(schema.get("format"))
    if format_range is not None:
        for side, limit in (("lower", format_range[0]), ("upper", format_range[1])):
            current = best.get(side)
            if current is not None and (
                limit > current[0] if side == "lower" else limit < current[0]
            ):
                best[side] = (limit, False, None)
    return frozenset(owner for _, _, owner in best.values() if owner is not None)


def _numeric_valid_edge_cases(
    endpoint: Endpoint, positive: GeneratedTestCase, api: ApiModel
) -> tuple[tuple[GeneratedTestCase, ...], tuple[GenerationDiagnostic, ...]]:
    """Generate one positive body per distinct valid numeric boundary value.

    Each case is the baseline body with one numeric property replaced by the
    value at or just inside one of its declared bounds. The whole body must
    still satisfy the request body schema.
    """
    version = api.openapi_version
    resolved = _resolved_request_body(endpoint, api)
    if resolved is None or positive.request_body is None:
        return (), ()
    request_body, body_pointer = resolved
    selection = _select_request_media_type(request_body, body_pointer)
    if selection.media is None:
        return (), ()
    media = selection.media
    if media.schema is None or not isinstance(media.schema.raw, (dict, bool)):
        return (), ()

    root_pointer = _child(selection.pointer, "schema")
    baseline_value = positive.request_body.value
    targets: list[tuple[tuple[str, ...], dict[str, Any], str, str]] = []
    _collect_valid_edge_targets(media.schema.raw, baseline_value, (), root_pointer, targets)
    if not targets:
        return (), ()
    # Every schema check and candidate validation of this step is metered.
    meter = _validation_meter(root_pointer)
    try:
        root, root_schema_pointer, _ = _follow_schema_reference(media.schema.raw, root_pointer)
        root_checked = _check_schema(root, version, root_schema_pointer, "request", 0, meter)
    except _UnsupportedOperation:
        # The baseline and the negative steps already report an unusable schema.
        return (), ()
    if not isinstance(root_checked, dict):
        return (), ()

    def diagnostic(message: str, pointer: str) -> GenerationDiagnostic:
        return GenerationDiagnostic(
            code=_VALID_EDGE_CODE,
            message=message,
            endpoint_path=endpoint.path,
            endpoint_method=endpoint.method,
            source_pointer=pointer,
            reference_uri=None,
        )

    cases: list[GeneratedTestCase] = []
    diagnostics: list[GenerationDiagnostic] = []
    seen: set[tuple[str, str]] = set()
    for path, target_schema, schema_pointer, constraint in targets:
        # A baseline value is already a valid value of a const or enum schema.
        if "const" in target_schema or "enum" in target_schema:
            continue
        if _active_numeric_bound(target_schema, constraint, version) is None:
            continue
        # A weaker bound on the same side defines no edge of its own.
        if constraint not in _edge_bound_owners(target_schema, version):
            continue
        keyword_pointer = _child(schema_pointer, constraint)
        property_pointer = _json_pointer(path) if path else ""
        candidate = _numeric_edge_candidate(target_schema, constraint, version)
        if candidate is None:
            diagnostics.append(
                diagnostic(
                    f"No deterministic numeric value at or just inside '{constraint}' "
                    "satisfies the other supported constraints; no valid boundary "
                    "case was generated.",
                    keyword_pointer,
                )
            )
            continue
        value, candidate_key = candidate
        if _equal(value, _value_at(baseline_value, path)):
            continue
        if (property_pointer, candidate_key) in seen:
            continue

        generated_value = deepcopy(baseline_value)
        if path:
            parent = _value_at(generated_value, path[:-1])
            if isinstance(parent, list):
                parent[int(path[-1])] = value
            else:
                parent[path[-1]] = value
        else:
            generated_value = value
        try:
            body_valid = _matches(
                root_checked, generated_value, version, "request", 0, root_schema_pointer, meter
            )
        except _UnsupportedOperation:
            continue
        if not body_valid:
            diagnostics.append(
                diagnostic(
                    f"The valid boundary case for '{constraint}' at "
                    f"'{property_pointer}' was not generated: the changed body "
                    "does not satisfy the request body schema.",
                    keyword_pointer,
                )
            )
            continue

        seen.add((property_pointer, candidate_key))
        cases.append(
            _counted_case(
                case_id=build_case_id(
                    "positive",
                    endpoint.path,
                    endpoint.method,
                    f"numeric-valid-edge:{property_pointer}:{constraint}:{candidate_key}",
                ),
                category="positive",
                path=positive.path,
                method=positive.method,
                parameters=tuple(deepcopy(item) for item in positive.parameters),
                request_body=GeneratedBody(
                    media_type=selection.key, value=generated_value
                ),
                security=deepcopy(positive.security),
                response_expectations=deepcopy(positive.response_expectations),
                provenance=(
                    *positive.provenance,
                    schema_pointer,
                    keyword_pointer,
                    f"valid_boundary_edge:{constraint}:{property_pointer}",
                ),
            )
        )
    return tuple(cases), tuple(diagnostics)


def _collect_string_edge_targets(
    schema: Any,
    value: Any,
    path: tuple[str, ...],
    pointer: str,
    targets: list[tuple[tuple[str, ...], dict[str, Any], str, str]],
) -> None:
    """Collect string schemas with declared length bounds that the baseline holds.

    The walk follows the baseline value, like the numeric collector: present
    object properties in sorted order, the first array element, references,
    and no ``readOnly`` schema. Unusable references are skipped without a
    diagnostic because the baseline and the negative steps already report them.
    """
    followed = _follow_property_schema(schema, pointer, _skip_issue)
    if followed is None:
        return
    schema, pointer = followed
    if not isinstance(schema, dict) or schema.get("readOnly") is True:
        return
    kind = schema.get("type")
    if isinstance(value, str):
        if kind == "string" or (isinstance(kind, list) and "string" in kind):
            targets.extend(
                (path, schema, pointer, constraint)
                for constraint in _STRING_EDGE_CONSTRAINTS
                if constraint in schema
            )
    elif kind in (None, "object") and isinstance(value, dict):
        properties = schema.get("properties")
        if not isinstance(properties, dict):
            return
        for name in sorted(properties):
            if name in value:
                _collect_string_edge_targets(
                    properties[name],
                    value[name],
                    (*path, name),
                    _child(pointer, "properties", name),
                    targets,
                )
    elif kind == "array" and isinstance(value, list) and value and "items" in schema:
        _collect_string_edge_targets(
            schema["items"], value[0], (*path, "0"), _child(pointer, "items"), targets
        )


def _string_valid_edge_cases(
    endpoint: Endpoint, positive: GeneratedTestCase, api: ApiModel
) -> tuple[tuple[GeneratedTestCase, ...], tuple[GenerationDiagnostic, ...]]:
    """Generate one positive body per distinct valid string length boundary.

    Each case is the baseline body with one string property replaced by
    ``"x" * n``, where ``n`` is a declared ``minLength`` or ``maxLength``. A
    target is skipped, without a diagnostic, when the baseline already has that
    length or when the value does not satisfy its schema and the whole body.
    """
    version = api.openapi_version
    resolved = _resolved_request_body(endpoint, api)
    if resolved is None or positive.request_body is None:
        return (), ()
    request_body, body_pointer = resolved
    selection = _select_request_media_type(request_body, body_pointer)
    if selection.media is None:
        return (), ()
    media = selection.media
    if media.schema is None or not isinstance(media.schema.raw, (dict, bool)):
        return (), ()

    root_pointer = _child(selection.pointer, "schema")
    baseline_value = positive.request_body.value
    targets: list[tuple[tuple[str, ...], dict[str, Any], str, str]] = []
    _collect_string_edge_targets(media.schema.raw, baseline_value, (), root_pointer, targets)
    if not targets:
        return (), ()
    # Every schema check and candidate validation of this step is metered.
    meter = _validation_meter(root_pointer)
    try:
        root, root_schema_pointer, _ = _follow_schema_reference(media.schema.raw, root_pointer)
        root_checked = _check_schema(root, version, root_schema_pointer, "request", 0, meter)
    except _UnsupportedOperation:
        # The baseline and the negative steps already report an unusable schema.
        return (), ()
    if not isinstance(root_checked, dict):
        return (), ()

    cases: list[GeneratedTestCase] = []
    seen: set[tuple[str, int]] = set()
    for path, target_schema, schema_pointer, constraint in targets:
        # A baseline value is already a valid value of a const or enum schema.
        if "const" in target_schema or "enum" in target_schema:
            continue
        length = target_schema[constraint]
        if not _bounded_int(length) or length > _MAX_COLLECTION_SIZE:
            continue
        property_pointer = _json_pointer(path) if path else ""
        if len(_value_at(baseline_value, path)) == length:
            continue
        if (property_pointer, length) in seen:
            continue
        candidate = "x" * length
        try:
            target_checked = _check_schema(
                target_schema, version, schema_pointer, "request", 0, meter
            )
            if not _matches(
                target_checked, candidate, version, "request", 0, schema_pointer, meter
            ):
                continue
            generated_value = deepcopy(baseline_value)
            if path:
                parent = _value_at(generated_value, path[:-1])
                if isinstance(parent, list):
                    parent[int(path[-1])] = candidate
                else:
                    parent[path[-1]] = candidate
            else:
                generated_value = candidate
            if not _matches(
                root_checked, generated_value, version, "request", 0, root_schema_pointer, meter
            ):
                continue
        except _UnsupportedOperation:
            continue

        seen.add((property_pointer, length))
        cases.append(
            _counted_case(
                case_id=build_case_id(
                    "positive",
                    endpoint.path,
                    endpoint.method,
                    f"string-valid-edge:{property_pointer}:{constraint}:{length}",
                ),
                category="positive",
                path=positive.path,
                method=positive.method,
                parameters=tuple(deepcopy(item) for item in positive.parameters),
                request_body=GeneratedBody(
                    media_type=selection.key, value=generated_value
                ),
                security=deepcopy(positive.security),
                response_expectations=deepcopy(positive.response_expectations),
                provenance=(
                    *positive.provenance,
                    schema_pointer,
                    _child(schema_pointer, constraint),
                    f"valid_boundary_edge:{constraint}:{property_pointer}",
                ),
            )
        )
    return tuple(cases), ()


def _parameter_valid_edge_cases(
    endpoint: Endpoint, positive: GeneratedTestCase, api: ApiModel
) -> tuple[tuple[GeneratedTestCase, ...], tuple[GenerationDiagnostic, ...]]:
    """One positive case per distinct valid boundary value of a scalar parameter.

    Only parameters that the baseline holds (required and path parameters) are
    eligible. Each case replaces the value of one parameter, in place, with the
    value at or just inside one of its declared bounds (integer and number:
    ``minimum``, ``maximum`` and the exclusive bounds; string: ``minLength`` and
    ``maxLength``). The value must satisfy the whole parameter schema. Every other
    parameter, the body, the security and the response expectations are copied.
    Numeric edges reuse the body logic (effective-bound ownership, lattice
    candidates, ``valid_boundary_no_safe_candidate``); a string edge that cannot
    be built is skipped without a diagnostic, as for bodies. A path parameter
    never gets an empty string, and a query parameter only when its resolved
    Parameter Object has ``allowEmptyValue: true``.
    """
    version = api.openapi_version
    root = _endpoint_pointer(endpoint)
    cases: list[GeneratedTestCase] = []
    diagnostics: list[GenerationDiagnostic] = []

    for index, endpoint_entry in enumerate(endpoint.parameters):
        pointer = _child(root, "parameters", str(index))
        if not isinstance(endpoint_entry, (Parameter, ParameterReference)):
            continue
        try:
            entry, declaration, followed = _resolve_parameter(endpoint_entry, api, pointer)
        except _UnsupportedOperation:
            continue
        if entry.location == "header" and entry.name.lower() in _RESERVED_HEADER_NAMES:
            continue
        matches = [
            position
            for position, value in enumerate(positive.parameters)
            if value.name == entry.name and value.location == entry.location
        ]
        if len(matches) != 1 or (not entry.required and entry.location != "path"):
            continue
        if entry.schema is None or entry.content is not None:
            continue

        schema_pointer = _child(declaration, "schema")
        meter = _validation_meter(schema_pointer)
        try:
            raw, resolved_pointer, schema_followed = _follow_schema_reference(
                entry.schema.raw, schema_pointer
            )
            scalar = _parameter_scalar_type(raw, version, resolved_pointer)
            if scalar is None or scalar[0] not in ("integer", "number", "string"):
                continue
            checked = _check_schema(raw, version, resolved_pointer, "request", 0, meter)
        except _UnsupportedOperation:
            continue
        if not isinstance(checked, dict):
            continue
        kind = scalar[0]
        # A baseline value is already a valid value of a const or enum schema.
        if "const" in raw or "enum" in raw:
            continue
        original = positive.parameters[matches[0]].value
        if kind == "string":
            if not isinstance(original, str):
                continue
            constraints: tuple[str, ...] = tuple(
                item for item in _STRING_EDGE_CONSTRAINTS if item in raw
            )
        else:
            if isinstance(original, bool) or not isinstance(original, (int, float)):
                continue
            constraints = _NUMERIC_EDGE_CONSTRAINTS
        numeric_schema = raw if isinstance(raw["type"], str) else {**raw, "type": kind}

        seen: set[str] = set()
        for constraint in constraints:
            keyword_pointer = _child(resolved_pointer, constraint)
            if kind == "string":
                length = raw[constraint]
                if not _bounded_int(length) or length > _MAX_COLLECTION_SIZE:
                    continue
                if length == 0 and (
                    entry.location == "path"  # an empty path segment names no resource
                    # An empty query value is only valid where allowEmptyValue is true.
                    or (entry.location == "query" and entry.allow_empty_value is not True)
                ):
                    continue
                if len(original) == length:
                    continue
                candidate: Any = "x" * length
                candidate_key = str(length)
                variant_kind = "string"
            else:
                if _active_numeric_bound(numeric_schema, constraint, version) is None:
                    continue
                # A weaker bound on the same side defines no edge of its own.
                if constraint not in _edge_bound_owners(numeric_schema, version):
                    continue
                result = _numeric_edge_candidate(numeric_schema, constraint, version)
                if result is None:
                    diagnostics.append(
                        GenerationDiagnostic(
                            code=_VALID_EDGE_CODE,
                            message=(
                                f"No deterministic numeric value at or just inside "
                                f"'{constraint}' of the {entry.location} parameter "
                                f"'{entry.name}' satisfies the other supported "
                                "constraints; no valid boundary case was generated."
                            ),
                            endpoint_path=endpoint.path,
                            endpoint_method=endpoint.method,
                            source_pointer=keyword_pointer,
                            reference_uri=None,
                        )
                    )
                    continue
                candidate, candidate_key = result
                if _equal(candidate, original):
                    continue
                variant_kind = "numeric"
            if candidate_key in seen:
                continue
            try:
                valid = _matches(
                    checked, candidate, version, "request", 0, resolved_pointer, meter
                )
            except _UnsupportedOperation:
                continue
            if not valid:
                if kind != "string":
                    diagnostics.append(
                        GenerationDiagnostic(
                            code=_VALID_EDGE_CODE,
                            message=(
                                f"The valid boundary case for '{constraint}' of the "
                                f"{entry.location} parameter '{entry.name}' was not "
                                "generated: the value does not satisfy the parameter "
                                "schema."
                            ),
                            endpoint_path=endpoint.path,
                            endpoint_method=endpoint.method,
                            source_pointer=keyword_pointer,
                            reference_uri=None,
                        )
                    )
                continue

            seen.add(candidate_key)
            changed = GeneratedParameterValue(
                name=entry.name,
                location=entry.location,
                value=candidate,
                provenance=tuple(
                    dict.fromkeys(
                        (
                            pointer,
                            *followed,
                            schema_pointer,
                            *schema_followed,
                            resolved_pointer,
                            keyword_pointer,
                        )
                    )
                ),
            )
            values = [deepcopy(value) for value in positive.parameters]
            values[matches[0]] = changed
            variant = (
                f"parameter-{variant_kind}-valid-edge:{entry.location}:"
                f"{len(entry.name)}:{entry.name}:{constraint}:{candidate_key}"
            )
            cases.append(
                _counted_case(
                    case_id=build_case_id("positive", endpoint.path, endpoint.method, variant),
                    category="positive",
                    path=positive.path,
                    method=positive.method,
                    parameters=tuple(values),
                    request_body=deepcopy(positive.request_body),
                    security=deepcopy(positive.security),
                    response_expectations=deepcopy(positive.response_expectations),
                    provenance=(
                        *positive.provenance,
                        *changed.provenance,
                        f"valid_boundary_edge:{constraint}:parameter:"
                        f"{entry.location}:{entry.name}",
                    ),
                )
            )
    return tuple(cases), tuple(diagnostics)


def _optional_parameter_positive_cases(
    endpoint: Endpoint, positive: GeneratedTestCase, api: ApiModel
) -> tuple[tuple[GeneratedTestCase, ...], tuple[GenerationDiagnostic, ...]]:
    """One positive case per supported optional query, header or cookie parameter.

    The baseline omits optional parameters. Each case here is a copy of the
    baseline with exactly one optional parameter added, at its declaration
    position, with the value the baseline logic would choose for a required
    parameter (the same example, enum, const, default and fallback selection).
    Optional parameters whose schema the baseline already reported as unsupported,
    reserved headers and parameters whose value is null are skipped without a
    diagnostic of their own. A supported schema for which no value can be built
    is reported with the code of the failure, never dropped silently.
    """
    version = api.openapi_version
    root = _endpoint_pointer(endpoint)
    cases: list[GeneratedTestCase] = []
    diagnostics: list[GenerationDiagnostic] = []
    baseline_before = 0  # declared parameters, so far, that the baseline holds
    included: set[tuple[str, str]] = set()

    for index, endpoint_entry in enumerate(endpoint.parameters):
        pointer = _child(root, "parameters", str(index))
        if not isinstance(endpoint_entry, (Parameter, ParameterReference)):
            continue
        try:
            entry, declaration, followed = _resolve_parameter(endpoint_entry, api, pointer)
        except _UnsupportedOperation:
            continue
        held = any(
            value.name == entry.name and value.location == entry.location
            for value in positive.parameters
        )
        insert_at = baseline_before
        if held:
            baseline_before += 1
        if entry.location == "header" and entry.name.lower() in _RESERVED_HEADER_NAMES:
            continue
        if entry.required or entry.location == "path" or held:
            continue
        identity = (entry.location, entry.name)
        if identity in included:
            continue
        # An unsupported schema is already reported by the baseline. The check also
        # follows the schema reference chain; its result is reused below, so the
        # chain is followed and charged once.
        resolution, _ = _optional_parameter_resolution(entry, declaration, api)
        if resolution is None:
            continue
        raw, resolved_pointer, schema_followed = resolution

        schema_pointer = _child(declaration, "schema")
        try:
            examples, unusable = _parameter_examples(entry, declaration)
            value, candidate_pointer = _select_value(
                raw,
                version,
                examples,
                resolved_pointer,
                direction="request",
                unusable=unusable,
            )
        except _UnsupportedOperation as issue:
            diagnostics.append(
                GenerationDiagnostic(
                    code=issue.code,
                    message=(
                        f"No positive case includes the optional {entry.location} "
                        f"parameter '{entry.name}': {issue}"
                    ),
                    endpoint_path=endpoint.path,
                    endpoint_method=endpoint.method,
                    source_pointer=issue.pointer,
                    reference_uri=issue.reference_uri,
                )
            )
            continue
        if value is None:
            continue  # a null value has no unambiguous wire form (TD-001)

        included.add(identity)
        added = GeneratedParameterValue(
            name=entry.name,
            location=entry.location,
            value=deepcopy(value),
            provenance=tuple(
                dict.fromkeys(
                    (
                        pointer,
                        *followed,
                        schema_pointer,
                        *schema_followed,
                        resolved_pointer,
                        candidate_pointer,
                    )
                )
            ),
        )
        values = [deepcopy(item) for item in positive.parameters]
        values.insert(insert_at, added)
        variant = f"optional-parameter:{entry.location}:{len(entry.name)}:{entry.name}"
        cases.append(
            _counted_case(
                case_id=build_case_id("positive", endpoint.path, endpoint.method, variant),
                category="positive",
                path=positive.path,
                method=positive.method,
                parameters=tuple(values),
                request_body=deepcopy(positive.request_body),
                security=deepcopy(positive.security),
                response_expectations=deepcopy(positive.response_expectations),
                provenance=(
                    *positive.provenance,
                    *added.provenance,
                    f"optional_parameter_included:{entry.location}:{entry.name}",
                ),
            )
        )
    return tuple(cases), tuple(diagnostics)


def _active_numeric_bound(
    schema: dict[str, Any], constraint: str, version: str
) -> Decimal | None:
    """Return the active boundary for a specific dialect-aware keyword."""
    if version.startswith("3.0."):
        base = "minimum" if constraint == "exclusiveMinimum" else (
            "maximum" if constraint == "exclusiveMaximum" else constraint
        )
        if constraint.startswith("exclusive"):
            if schema.get(constraint) is not True or base not in schema:
                return None
            return _as_decimal(schema[base])
        if base not in schema or schema.get("exclusive" + constraint.title()) is True:
            return None
        return _as_decimal(schema[base])
    bound = _as_decimal(schema.get(constraint) if constraint.startswith("exclusive") else schema.get(constraint))
    if bound is None:
        return None
    return bound


def _effective_numeric_bounds(
    schema: dict[str, Any], version: str
) -> tuple[tuple[str, str, bool], ...]:
    bounds: list[tuple[str, str, bool]] = []
    if version.startswith("3.0."):
        if "minimum" in schema:
            bounds.append(("minimum", "lower", False))
            if schema.get("exclusiveMinimum") is True:
                bounds.append(("exclusiveMinimum", "lower", True))
        if "maximum" in schema:
            bounds.append(("maximum", "upper", False))
            if schema.get("exclusiveMaximum") is True:
                bounds.append(("exclusiveMaximum", "upper", True))
    else:
        if "minimum" in schema:
            bounds.append(("minimum", "lower", False))
        if "maximum" in schema:
            bounds.append(("maximum", "upper", False))
        if "exclusiveMinimum" in schema:
            bounds.append(("exclusiveMinimum", "lower", True))
        if "exclusiveMaximum" in schema:
            bounds.append(("exclusiveMaximum", "upper", True))
    return tuple(bounds)


def _numeric_schema_constraints_match(
    schema: dict[str, Any], value: Decimal, version: str, ignored: str
) -> bool:
    kind = schema.get("type")
    if kind == "integer" and value != value.to_integral_value():
        return False
    for key, side, strict in _effective_numeric_bounds(schema, version):
        if key == ignored:
            continue
        bound = _numeric_bound_value(schema, key, version)
        if bound is None:
            continue
        if side == "lower" and (value < bound or (strict and value == bound)):
            return False
        if side == "upper" and (value > bound or (strict and value == bound)):
            return False
    multiple = _as_decimal(schema.get("multipleOf"))
    if multiple is not None and (multiple <= 0 or not _decimal_is_multiple(value, multiple)):
        return False
    format_range = _FORMAT_RANGES.get(schema.get("format"))
    if format_range is not None and not format_range[0] <= value <= format_range[1]:
        return False
    if "const" in schema:
        const = _as_decimal(schema["const"])
        if const is None or value != const:
            return False
    if "enum" in schema:
        allowed = [_as_decimal(item) for item in schema["enum"]]
        if not any(item is not None and value == item for item in allowed):
            return False
    if kind not in ("integer", "number"):
        return False
    return True


def _violates_numeric_constraint(
    schema: dict[str, Any], constraint: str, value: Decimal, version: str
) -> bool:
    bound = _active_numeric_bound(schema, constraint, version)
    if bound is None:
        return False
    if constraint == "minimum":
        return value < bound
    if constraint == "exclusiveMinimum":
        return value <= bound
    if constraint == "maximum":
        return value > bound
    return value >= bound


def _numeric_bound_value(schema: dict[str, Any], key: str, version: str) -> Decimal | None:
    if version.startswith("3.0.") and key in ("exclusiveMinimum", "exclusiveMaximum"):
        key = "minimum" if key == "exclusiveMinimum" else "maximum"
    return _as_decimal(schema.get(key))


def _as_decimal(value: Any) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return None
    try:
        # An integer converts exactly without a text round trip, which CPython limits.
        result = Decimal(value) if isinstance(value, int) else Decimal(str(value))
    except InvalidOperation:
        return None
    return result if result.is_finite() else None


def _decimal_places(value: Decimal) -> int:
    return max(0, -value.as_tuple().exponent)


def _decimal_floor_units(value: Decimal, step: Decimal) -> int:
    value_numerator, value_denominator = value.as_integer_ratio()
    step_numerator, step_denominator = step.as_integer_ratio()
    return (value_numerator * step_denominator) // (value_denominator * step_numerator)


def _decimal_ceil_units(value: Decimal, step: Decimal) -> int:
    value_numerator, value_denominator = value.as_integer_ratio()
    step_numerator, step_denominator = step.as_integer_ratio()
    numerator = value_numerator * step_denominator
    denominator = value_denominator * step_numerator
    return -((-numerator) // denominator)


def _decimal_product(units: int, step: Decimal) -> Decimal:
    # Size precision from both factors so Decimal's default context cannot round.
    # An integer has at most bit_length * log10(2) + 1 digits; no text conversion is needed.
    precision = int(abs(units).bit_length() * 0.30103) + 2 + len(step.as_tuple().digits) + 4
    with localcontext() as context:
        context.prec = max(context.prec, precision)
        return Decimal(units) * step


def _decimal_is_multiple(value: Decimal, step: Decimal) -> bool:
    value_numerator, value_denominator = value.as_integer_ratio()
    step_numerator, step_denominator = step.as_integer_ratio()
    numerator = value_numerator * step_denominator
    denominator = value_denominator * step_numerator
    return denominator != 0 and numerator % denominator == 0


def _decimal_key(value: Decimal) -> str:
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def _decimal_to_json_number(value: Decimal, kind: Any) -> int | float | None:
    if kind == "integer":
        return int(value) if value == value.to_integral_value() else None
    if value == value.to_integral_value():
        return int(value)
    try:
        converted = float(value)
    except (OverflowError, ValueError):
        return None
    if not math.isfinite(converted) or Decimal(str(converted)) != value:
        return None
    return converted


def _required_writable_property_paths(
    schema: Any,
    value: Any,
    path: tuple[str, ...] = (),
    *,
    schema_pointer: str,
    lineage: _Lineage = (),
) -> tuple[
    tuple[tuple[tuple[str, ...], str, _Lineage], ...],
    tuple[tuple[str, str], ...],
]:
    """Return supported omissions and required names lacking property schemas.

    Each omission carries the lineage of its strict ancestors, taken from the
    schemas this walk already follows.
    """
    followed_root = _follow_property_schema(schema, schema_pointer, _skip_issue)
    if followed_root is None:
        return (), ()
    schema, schema_pointer = followed_root
    if not isinstance(schema, dict):
        return (), ()
    properties = schema.get("properties", {})
    if not isinstance(properties, dict):
        return (), ()

    here: _Lineage = (*lineage, (schema, schema_pointer, path))
    found: list[tuple[tuple[str, ...], str, _Lineage]] = []
    undeclared: list[tuple[str, str]] = []
    for name in sorted(set(schema.get("required", []))):
        if name not in properties:
            required_index = schema["required"].index(name)
            undeclared.append(
                (name, _child(schema_pointer, "required", str(required_index)))
            )
            continue
        property_schema_pointer = _child(schema_pointer, "properties", name)
        followed_child = _follow_property_schema(
            properties[name], property_schema_pointer, _skip_issue
        )
        if followed_child is None:
            continue
        child_schema, child_schema_pointer = followed_child
        if isinstance(child_schema, dict) and child_schema.get("readOnly") is True:
            continue
        if not isinstance(value, dict) or name not in value:
            continue
        property_path = (*path, name)
        found.append((property_path, property_schema_pointer, here))
        child_value = value[name]
        if isinstance(child_schema, dict) and isinstance(child_value, dict):
            nested_found, nested_undeclared = _required_writable_property_paths(
                child_schema,
                child_value,
                property_path,
                schema_pointer=child_schema_pointer,
                lineage=here,
            )
            found.extend(nested_found)
            undeclared.extend(nested_undeclared)
    return tuple(found), tuple(undeclared)


def _json_pointer(path: tuple[str, ...]) -> str:
    """Format a property path as a JSON Pointer relative to the body value."""
    return "/" + "/".join(name.replace("~", "~0").replace("/", "~1") for name in path)


def _declares_client_error(status: str) -> bool:
    """Whether an operation declares an exact or ranged 4xx response."""
    return status == "4XX" or (
        len(status) == 3 and status[0] == "4" and status[1:].isdigit()
    )


_PARAMETER_REFERENCE_PREFIX = "#/components/parameters/"


def _resolve_parameter(
    entry: Parameter | ParameterReference, api: ApiModel, pointer: str
) -> tuple[Parameter, str, tuple[str, ...]]:
    """Follow local component parameter references to a concrete Parameter.

    Returns the Parameter, the pointer of its declaration (the endpoint entry
    for an inline parameter, the component for a referenced one) and the
    reference URIs followed, in order.
    Each followed reference is charged to the expansion budget (one unit per hop,
    after the target is found); an exhausted budget raises _BudgetExhausted.
    """
    if isinstance(entry, Parameter):
        return entry, pointer, ()

    followed: list[str] = []
    declaration = pointer
    current: Parameter | ParameterReference = entry
    while isinstance(current, ParameterReference):
        uri = current.reference.uri
        if uri in followed:
            raise _UnsupportedOperation(
                "unsupported_parameter_reference",
                "Parameter reference cycle.",
                pointer,
                uri,
            )
        followed.append(uri)
        segment = uri[len(_PARAMETER_REFERENCE_PREFIX) :]
        if (
            not uri.startswith(_PARAMETER_REFERENCE_PREFIX)
            or not segment
            or "/" in segment
        ):
            raise _UnsupportedOperation(
                "unsupported_parameter_reference",
                "Only #/components/parameters/<name> references are supported.",
                pointer,
                uri,
            )
        name = unquote(segment).replace("~1", "/").replace("~0", "~")
        target = api.components.parameters.get(name)
        if target is None:
            raise _UnsupportedOperation(
                "unsupported_parameter_reference",
                "Parameter reference target was not found.",
                pointer,
                uri,
            )
        # Each followed hop is one reference expansion, like a schema reference hop.
        _charge_expansion(declaration, uri)
        declaration = _pointer("components", "parameters", name)
        current = target
    return current, declaration, tuple(followed)


def _optional_parameter_issue(
    entry: Parameter, declaration: str, api: ApiModel
) -> _UnsupportedOperation | None:
    """Why an omitted optional parameter's schema is unsupported, or None.

    Only the schema form and keywords are inspected. No value or example is
    generated, because the parameter is omitted from every generated request.
    """
    return _optional_parameter_resolution(entry, declaration, api)[1]


def _optional_parameter_resolution(
    entry: Parameter, declaration: str, api: ApiModel
) -> tuple[tuple[Any, str, tuple[str, ...]] | None, _UnsupportedOperation | None]:
    """Check an optional parameter's schema and keep the reference resolution.

    Returns `(resolution, None)` for a supported schema, where `resolution` is what
    `_follow_schema_reference` returned: the schema, its pointer and the reference
    URIs followed. Otherwise returns `(None, issue)`. The reference chain is
    followed, and charged to the expansion budget, exactly once.
    """
    try:
        if entry.schema is None or entry.content is not None:
            raise _UnsupportedOperation(
                "unsupported_parameter_schema",
                "A direct primitive parameter schema is required.",
                declaration,
            )
        raw, resolved_pointer, followed = _follow_schema_reference(
            entry.schema.raw, _child(declaration, "schema")
        )
        if not _is_primitive_schema(raw, api.openapi_version, resolved_pointer):
            raise _UnsupportedOperation(
                "unsupported_parameter_schema",
                "This stage supports direct primitive parameter schemas only.",
                resolved_pointer,
                _reference_uri(raw),
            )
        _check_schema(raw, api.openapi_version, resolved_pointer, "request", 0)
    except _UnsupportedOperation as issue:
        return None, issue
    return (raw, resolved_pointer, followed), None


def _optional_parameter_diagnostic(
    entry: Parameter, issue: _UnsupportedOperation, endpoint: Endpoint
) -> GenerationDiagnostic:
    return GenerationDiagnostic(
        code="optional_parameter_unsupported_schema",
        message=(
            f"Optional {entry.location} parameter '{entry.name}' was omitted because "
            f"its schema is unsupported: {issue} Endpoint generation continued."
        ),
        endpoint_path=endpoint.path,
        endpoint_method=endpoint.method,
        source_pointer=issue.pointer,
        reference_uri=issue.reference_uri,
    )


_RESERVED_HEADER_NAMES = frozenset({"accept", "content-type", "authorization"})


def _reserved_header_diagnostic(
    entry: Parameter, pointer: str, followed: tuple[str, ...], endpoint: Endpoint
) -> GenerationDiagnostic:
    return GenerationDiagnostic(
        code="reserved_header_parameter_ignored",
        message=(
            f"Header parameter '{entry.name}' was ignored because OpenAPI ignores header "
            "parameters named Accept, Content-Type or Authorization; no header value or "
            "omission case was generated."
        ),
        endpoint_path=endpoint.path,
        endpoint_method=endpoint.method,
        source_pointer=pointer,
        reference_uri=followed[0] if followed else None,
    )


def _generate_endpoint(
    endpoint: Endpoint, api: ApiModel
) -> tuple[
    GeneratedTestCase, tuple[GenerationDiagnostic, ...], tuple[GenerationDiagnostic, ...]
]:
    """Return the baseline case, its diagnostics and the endpoint's omitted-schema
    diagnostics. The last group belongs to this call only; the caller reports it
    after the negative steps."""
    root = _endpoint_pointer(endpoint)
    omitted_schema: list[GenerationDiagnostic] = []
    parameters: list[GeneratedParameterValue] = []
    parameter_diagnostics: list[GenerationDiagnostic] = []
    path_names: set[str] = set()

    for index, endpoint_entry in enumerate(endpoint.parameters):
        pointer = _child(root, "parameters", str(index))
        if not isinstance(endpoint_entry, (Parameter, ParameterReference)):
            raise _UnsupportedOperation(
                "unsupported_parameter", "Unsupported parameter entry.", pointer
            )
        entry, declaration, followed = _resolve_parameter(endpoint_entry, api, pointer)
        if entry.location == "header" and entry.name.lower() in _RESERVED_HEADER_NAMES:
            # The specification says such a definition SHALL be ignored.
            parameter_diagnostics.append(
                _reserved_header_diagnostic(entry, pointer, followed, endpoint)
            )
            continue
        if not entry.required and entry.location != "path":
            # Omitted by default: report an unsupported schema, but do not skip.
            issue = _optional_parameter_issue(entry, declaration, api)
            if issue is not None:
                parameter_diagnostics.append(_optional_parameter_diagnostic(entry, issue, endpoint))
            continue
        if entry.schema is None or entry.content is not None:
            raise _UnsupportedOperation(
                "unsupported_parameter_schema",
                "A direct primitive parameter schema is required.",
                pointer,
            )

        schema_pointer = _child(declaration, "schema")
        raw, resolved_pointer, schema_followed = _follow_schema_reference(
            entry.schema.raw, schema_pointer
        )
        if not _is_primitive_schema(raw, api.openapi_version, resolved_pointer):
            raise _UnsupportedOperation(
                "unsupported_parameter_schema",
                "This stage supports direct primitive parameter schemas only.",
                resolved_pointer,
                _reference_uri(raw),
            )
        examples, unusable_examples = _parameter_examples(entry, declaration)
        value, candidate_pointer = _select_value(
            raw,
            api.openapi_version,
            examples,
            resolved_pointer,
            direction="request",
            unusable=unusable_examples,
        )
        parameters.append(
            GeneratedParameterValue(
                name=entry.name,
                location=entry.location,
                value=deepcopy(value),
                provenance=tuple(
                    dict.fromkeys(
                        (
                            pointer,
                            *followed,
                            schema_pointer,
                            *schema_followed,
                            resolved_pointer,
                            candidate_pointer,
                        )
                    )
                ),
            )
        )
        if entry.location == "path":
            path_names.add(entry.name)

    _check_path_placeholders(endpoint.path, path_names, _child(root, "parameters"))
    body: GeneratedBody | None = None
    body_provenance: tuple[str, ...] = ()
    ignored_media_types: list[GenerationDiagnostic] = []
    try:
        body, body_provenance = _generate_body(
            endpoint, api, root, ignored_media_types, omitted_schema
        )
    except _UnsupportedOperation as issue:
        # An optional (or not known to be required) body that this stage cannot
        # generate is reported, and the baseline simply has no body. Only this
        # exception is caught: an exhausted budget still propagates, and charges
        # already made are not refunded.
        if _request_body_is_required(endpoint, api):
            # The skip diagnostic is built from the exception alone, so the ignored
            # media types travel with it and are reported just before it.
            issue.preceding = tuple(ignored_media_types)
            raise
        parameter_diagnostics.extend(ignored_media_types)
        parameter_diagnostics.append(_unsupported_diagnostic(issue, endpoint))
    else:
        parameter_diagnostics.extend(ignored_media_types)
    try:
        expectations, response_diagnostics = _response_expectations(endpoint, root, api)
        parameter_diagnostics.extend(response_diagnostics)
        security = endpoint.security if endpoint.security is not None else api.security
        _check_security_schemes(endpoint, api, root)
    except _UnsupportedOperation as issue:
        # The endpoint is skipped, as for a required body that fails: the ignored
        # media types are reported just before the failure. No other baseline
        # diagnostic travels with it, and an exhausted budget is not caught here,
        # so it still discards the whole baseline step.
        issue.preceding = tuple(ignored_media_types)
        raise

    case = _counted_case(
        case_id=build_case_id("positive", endpoint.path, endpoint.method, "baseline"),
        category="positive",
        path=endpoint.path,
        method=endpoint.method,
        parameters=tuple(parameters),
        request_body=body,
        security=deepcopy(security),
        response_expectations=expectations,
        provenance=(root, *body_provenance),
    )
    return case, tuple(parameter_diagnostics), tuple(omitted_schema)


_REQUEST_BODY_REFERENCE_PREFIX = "#/components/requestBodies/"


def _resolve_request_body(
    entry: RequestBody | LocalReference, api: ApiModel, pointer: str
) -> tuple[RequestBody, str, tuple[str, ...]]:
    """Follow local component request body references to a concrete RequestBody.

    Returns the RequestBody, the pointer of its declaration and the reference
    URIs followed, in order.
    """
    if isinstance(entry, RequestBody):
        return entry, pointer, ()

    followed: list[str] = []
    declaration = pointer
    current: RequestBody | LocalReference = entry
    while isinstance(current, LocalReference):
        uri = current.uri
        if uri in followed:
            raise _UnsupportedOperation(
                "unsupported_request_body_reference",
                "Request body reference cycle.",
                pointer,
                uri,
            )
        followed.append(uri)
        segment = uri[len(_REQUEST_BODY_REFERENCE_PREFIX) :]
        if (
            not uri.startswith(_REQUEST_BODY_REFERENCE_PREFIX)
            or not segment
            or "/" in segment
        ):
            raise _UnsupportedOperation(
                "unsupported_request_body_reference",
                "Only #/components/requestBodies/<name> references are supported.",
                pointer,
                uri,
            )
        name = unquote(segment).replace("~1", "/").replace("~0", "~")
        target = api.components.request_bodies.get(name)
        if target is None:
            raise _UnsupportedOperation(
                "unsupported_request_body_reference",
                "Request body reference target was not found.",
                pointer,
                uri,
            )
        declaration = _pointer("components", "requestBodies", name)
        current = target
    return current, declaration, tuple(followed)


_PLAIN_JSON_MEDIA_TYPE = "application/json"
_CHARSET_JSON_MEDIA_TYPE = "application/json; charset=utf-8"


class _RequestMediaSelection(NamedTuple):
    """The outcome of choosing the request media type of one request body.

    `media` is None when nothing is selected: `ambiguous` then lists the equally
    ranked candidates, and it is empty when no supported type is declared.
    """

    key: str | None
    media: MediaType | None
    pointer: str
    content_pointer: str
    ignored: tuple[str, ...]
    ambiguous: tuple[str, ...]


_MEDIA_TYPE_TOKEN_CHARACTERS = frozenset(
    "abcdefghijklmnopqrstuvwxyz0123456789!#$%&'*+-.^_`|~"
)
_JSON_SUFFIX = "+json"


def _is_json_suffix_media_type(essence: str) -> bool:
    """True for a concrete `type/subtype+json` essence (already lower-cased).

    Both names must be non-empty RFC 7230 tokens (the full `tchar` set, which
    includes `*`), so a second `/`, a space or any non-ASCII character is
    rejected, and the subtype needs a non-empty name before the final `+json`.
    Plain `json` has no suffix. A wildcard range is not concrete: a type that is
    exactly `*` (`*/*+json`) or a name before `+json` that is exactly `*`
    (`application/*+json`) is rejected. A `*` inside a longer name
    (`application/vnd.x*y+json`) is an ordinary token character.
    """
    media_type, separator, subtype = essence.partition("/")
    return (
        bool(separator)
        and bool(media_type)
        and len(subtype) > len(_JSON_SUFFIX)
        and subtype.endswith(_JSON_SUFFIX)
        and media_type != "*"
        and subtype[: -len(_JSON_SUFFIX)] != "*"
        and set(media_type) <= _MEDIA_TYPE_TOKEN_CHARACTERS
        and set(subtype) <= _MEDIA_TYPE_TOKEN_CHARACTERS
    )


def _json_media_type_rank(key: str) -> int | None:
    """The priority of a supported JSON request media type key (lower wins).

    0 plain `application/json`, 1 `application/json; charset=utf-8`, 2 a
    concrete `+json` type without parameters, 3 a `+json` type with
    `charset=utf-8`.

    Type, subtype, parameter name and value are case-insensitive, spaces and
    tabs around `;` and `=` are ignored and the value may be quoted. Any other
    parameter, charset, wildcard, non-JSON type, or malformed key is not
    supported (None).
    """
    essence, *parameters = key.split(";")
    stripped = essence.strip(" \t")
    essence = stripped.lower()
    if essence == _PLAIN_JSON_MEDIA_TYPE:
        rank = 0
    elif stripped.isascii() and _is_json_suffix_media_type(essence):
        rank = 2
    else:
        return None
    if not parameters:
        return rank
    if len(parameters) != 1:
        return None
    name, separator, value = parameters[0].partition("=")
    if not separator or name.strip(" \t").lower() != "charset":
        return None
    value = value.strip(" \t")
    if len(value) >= 2 and value[0] == value[-1] == '"':
        value = value[1:-1]
    return rank + 1 if value.lower() == "utf-8" else None


def _select_request_media_type(
    request_body: RequestBody, body_pointer: str
) -> _RequestMediaSelection:
    """Select the one request media type every generation step works on.

    A single plain `application/json` declaration wins; otherwise a single
    `application/json; charset=utf-8` one, otherwise a single `+json` one without
    parameters, otherwise a single `+json` one with `charset=utf-8`. Several
    candidates of the winning priority are ambiguous and nothing is selected. The
    result depends only on the declared keys, never on their order.
    """
    content_pointer = _child(body_pointer, "content")
    keys = sorted(request_body.content)
    ranked: dict[int, list[str]] = {0: [], 1: [], 2: [], 3: []}
    for key in keys:
        rank = _json_media_type_rank(key)
        if rank is not None:
            ranked[rank].append(key)
    candidates = ranked[0] or ranked[1] or ranked[2] or ranked[3]
    if len(candidates) != 1:
        return _RequestMediaSelection(
            None, None, content_pointer, content_pointer, (), tuple(candidates)
        )
    key = candidates[0]
    return _RequestMediaSelection(
        key,
        request_body.content[key],
        _child(content_pointer, key),
        content_pointer,
        tuple(other for other in keys if other != key),
        (),
    )


def _generate_body(
    endpoint: Endpoint,
    api: ApiModel,
    endpoint_pointer: str,
    ignored: list[GenerationDiagnostic],
    omitted: list[GenerationDiagnostic],
) -> tuple[GeneratedBody | None, tuple[str, ...]]:
    """Generate the baseline body; declarations that were not selected are
    appended to `ignored` as soon as the selection is made, and unsupported schemas
    in omitted locations to `omitted`."""
    version = api.openapi_version
    endpoint_entry = endpoint.request_body
    if endpoint_entry is None:
        return None, ()
    endpoint_body_pointer = _child(endpoint_pointer, "requestBody")
    if not isinstance(endpoint_entry, (RequestBody, LocalReference)):
        raise _UnsupportedOperation(
            "unsupported_request_body", "Unsupported request body entry.", endpoint_body_pointer
        )
    entry, pointer, followed = _resolve_request_body(
        endpoint_entry, api, endpoint_body_pointer
    )
    selection = _select_request_media_type(entry, pointer)
    if selection.media is None:
        if selection.ambiguous:
            raise _UnsupportedOperation(
                "ambiguous_request_media_type",
                "Several supported request media types have the same priority and none "
                f"is selected: {', '.join(repr(key) for key in selection.ambiguous)}.",
                selection.content_pointer,
            )
        raise _UnsupportedOperation(
            "unsupported_request_media_type",
            "No supported request media type is declared; this stage supports "
            f"{_PLAIN_JSON_MEDIA_TYPE!r}, {_CHARSET_JSON_MEDIA_TYPE!r} and concrete "
            f"'{_JSON_SUFFIX}' media types.",
            selection.content_pointer,
        )
    for ignored_key in selection.ignored:
        ignored.append(
            GenerationDiagnostic(
                code="request_media_type_ignored",
                message=(
                    f"Request media type {ignored_key!r} was ignored; "
                    f"{selection.key!r} is generated."
                ),
                endpoint_path=endpoint.path,
                endpoint_method=endpoint.method,
                source_pointer=_child(selection.content_pointer, ignored_key),
                reference_uri=None,
            )
        )

    media = selection.media
    media_pointer = selection.pointer
    if media.encoding:
        raise _UnsupportedOperation(
            "unsupported_request_encoding",
            "Media Type encoding is not supported in this stage.",
            _child(media_pointer, "encoding"),
        )
    schema_pointer = _child(media_pointer, "schema")
    raw = media.schema.raw if media.schema is not None else {}
    raw, resolved_pointer, schema_followed = _follow_schema_reference(raw, schema_pointer)
    examples, unusable_examples = _media_examples(media, media_pointer)
    value, candidate_pointer = _select_value(
        raw,
        version,
        examples,
        resolved_pointer,
        direction="request",
        unusable=unusable_examples,
    )
    scan_issues, scan_incomplete = _omitted_schema_issues(
        raw, version, resolved_pointer, "request"
    )
    for issue in scan_issues:
        omitted.append(
            _unsupported_diagnostic(
                _UnsupportedOperation(
                    issue.code,
                    f"{issue} It lies in a part of the schema that generated "
                    "requests omit, so no test case covers it.",
                    issue.pointer,
                    issue.reference_uri,
                ),
                endpoint,
            )
        )
    if scan_incomplete:
        omitted.append(
            _unsupported_diagnostic(
                _UnsupportedOperation(
                    "omitted_schema_scan_incomplete",
                    "The scan of the parts of this schema that generated requests omit "
                    f"stopped after {_MAX_OMITTED_SCAN_REFERENCE_STEPS} resolved schema "
                    "references. Unsupported keywords in the rest of those parts may be "
                    "unreported. Generated test cases are not affected.",
                    resolved_pointer,
                ),
                endpoint,
            )
        )
    return (
        GeneratedBody(media_type=selection.key, value=deepcopy(value)),
        tuple(
            dict.fromkeys(
                (
                    endpoint_body_pointer,
                    *followed,
                    pointer,
                    schema_pointer,
                    *schema_followed,
                    resolved_pointer,
                    candidate_pointer,
                )
            )
        ),
    )


_RESPONSE_REFERENCE_PREFIX = "#/components/responses/"


def _resolve_response(
    entry: Response | LocalReference, api: ApiModel, pointer: str
) -> tuple[Response, tuple[str, ...]]:
    """Follow local component response references to a concrete Response.

    Returns the Response and the reference URIs followed, in order. Every
    resolved hop is charged to the expansion budget.
    """
    if isinstance(entry, Response):
        return entry, ()

    followed: list[str] = []
    current: Response | LocalReference = entry
    while isinstance(current, LocalReference):
        uri = current.uri
        if uri in followed:
            raise _UnsupportedOperation(
                "unsupported_response_reference",
                "Response reference cycle.",
                pointer,
                uri,
            )
        followed.append(uri)
        segment = uri[len(_RESPONSE_REFERENCE_PREFIX) :]
        if (
            not uri.startswith(_RESPONSE_REFERENCE_PREFIX)
            or not segment
            or "/" in segment
        ):
            raise _UnsupportedOperation(
                "unsupported_response_reference",
                "Only #/components/responses/<name> references are supported.",
                pointer,
                uri,
            )
        name = unquote(segment).replace("~1", "/").replace("~0", "~")
        target = api.components.responses.get(name)
        if target is None:
            raise _UnsupportedOperation(
                "unsupported_response_reference",
                "Response reference target was not found.",
                pointer,
                uri,
            )
        _charge_expansion(pointer, uri)
        current = target
    if not isinstance(current, Response):
        raise _UnsupportedOperation(
            "unsupported_response", "Unsupported response entry.", pointer
        )
    return current, tuple(followed)


_RESPONSE_SCHEMA_CODE = "unsupported_response_schema_reference"
_RESPONSE_HEADER_CODE = "unsupported_response_header"
_RESPONSE_LINK_CODE = "unsupported_response_link"
_HEADER_REFERENCE_PREFIX = "#/components/headers/"
_LINK_REFERENCE_PREFIX = "#/components/links/"


def _decode_reference_segment(segment: str) -> str:
    return unquote(segment).replace("~1", "/").replace("~0", "~")


def _response_declaration_pointer(pointer: str, followed: tuple[str, ...]) -> str:
    """Pointer of the Response Object that was actually declared.

    For a referenced response this is its component, not the operation entry.
    """
    if not followed:
        return pointer
    name = _decode_reference_segment(followed[-1][len(_RESPONSE_REFERENCE_PREFIX) :])
    return _pointer("components", "responses", name)


def _is_openapi_3_1(version: str) -> bool:
    """True for OpenAPI 3.1.x; major and minor are compared exactly (not 3.10)."""
    parts = version.split(".")
    return len(parts) >= 2 and parts[0] == "3" and parts[1] == "1"


def _resolve_metadata_entry(
    entry: Any,
    api: ApiModel,
    pointer: str,
    *,
    category: str,
    prefix: str,
    code: str,
    noun: str,
) -> tuple[dict[str, Any], str, tuple[str, ...], str | None]:
    """Follow local `#/components/<category>/` references to an object.

    Headers and links are opaque components (`Components.other`), so this is a
    separate adapter from the schema resolver. It returns the object, the
    pointer of its declaration, the reference URIs followed in order, and the
    description override. Every resolved hop is charged to the expansion budget.

    A Reference Object `description` overrides the target's description only in
    OpenAPI 3.1; OpenAPI 3.0 ignores Reference Object siblings. The outermost
    reference that declares a description wins. A Reference Object `summary`
    has no effect because Header and Link Objects have no summary.
    """
    overrides_apply = _is_openapi_3_1(api.openapi_version)
    override: str | None = None
    followed: list[str] = []
    declaration = pointer
    current = entry
    while isinstance(current, LocalReference):
        uri = current.uri
        if uri in followed:
            raise _UnsupportedOperation(code, f"{noun} reference cycle.", declaration, uri)
        followed.append(uri)
        segment = uri[len(prefix) :]
        if not uri.startswith(prefix) or not segment or "/" in segment:
            raise _UnsupportedOperation(
                code,
                f"Only {prefix}<name> references are supported.",
                declaration,
                uri,
            )
        name = _decode_reference_segment(segment)
        target = api.components.other.get(category, {}).get(name)
        if target is None:
            raise _UnsupportedOperation(
                code, f"{noun} reference target was not found.", declaration, uri
            )
        _charge_expansion(declaration, uri)
        if overrides_apply and override is None and current.description is not None:
            override = current.description
        current = target
        declaration = _pointer("components", category, name)
    if not isinstance(current, dict):
        raise _UnsupportedOperation(code, f"{noun} must be an object.", declaration)
    return current, declaration, tuple(followed), override


def _typed_field(
    raw: dict[str, Any], key: str, kind: type, label: str, declaration: str, code: str
) -> Any:
    """Return an optional field of the exact JSON type, or None when absent."""
    if key not in raw:
        return None
    value = raw[key]
    if not isinstance(value, kind):
        raise _UnsupportedOperation(
            code, f"'{key}' must be {label}.", _child(declaration, key)
        )
    return value


def _reject_unsupported_fields(
    raw: dict[str, Any],
    supported: frozenset[str],
    declaration: str,
    code: str,
    noun: str,
    *,
    extensions_supported: bool,
) -> None:
    """Report the first (in key order) field the output model cannot retain."""
    for key in sorted(raw):
        if key in supported:
            continue
        if key.startswith("x-"):
            if extensions_supported:
                continue
            message = f"{noun} extension '{key}' cannot be represented."
        else:
            message = f"{noun} field '{key}' is not supported."
        raise _UnsupportedOperation(code, message, _child(declaration, key))


def _extensions(raw: dict[str, Any]) -> dict[str, Any]:
    return {key: deepcopy(raw[key]) for key in sorted(raw) if key.startswith("x-")}


def _schema_value(value: Any, pointer: str, code: str) -> Schema:
    if not isinstance(value, (dict, bool)):
        raise _UnsupportedOperation(
            code, "A schema must be an object or a boolean.", pointer
        )
    return Schema(raw=value)


_HEADER_FIELDS = frozenset(
    {"description", "required", "deprecated", "schema", "content", "style", "explode"}
)
_LINK_FIELDS = frozenset(
    {"operationId", "operationRef", "parameters", "requestBody", "description", "server"}
)


def _parse_response_header(
    name: str,
    raw: dict[str, Any],
    declaration: str,
    chain: tuple[str, ...],
    description_override: str | None,
) -> ResponseHeaderExpectation:
    code = _RESPONSE_HEADER_CODE
    for forbidden in ("name", "in"):
        if forbidden in raw:
            raise _UnsupportedOperation(
                code,
                f"A Header Object must not define '{forbidden}'.",
                _child(declaration, forbidden),
            )
    # Fields such as example, examples, allowEmptyValue and allowReserved are
    # not part of the retained subset; they are reported, never dropped.
    _reject_unsupported_fields(
        raw, _HEADER_FIELDS, declaration, code, "Header", extensions_supported=True
    )
    if "schema" in raw and "content" in raw:
        raise _UnsupportedOperation(
            code, "A Header Object cannot define both schema and content.", declaration
        )
    if "schema" not in raw and "content" not in raw:
        raise _UnsupportedOperation(
            code, "A Header Object requires exactly one of schema or content.", declaration
        )
    header_schema: Schema | None = None
    if "schema" in raw:
        header_schema = _schema_value(raw["schema"], _child(declaration, "schema"), code)
    content_schemas: dict[str, Schema | None] | None = None
    if "content" in raw:
        content = raw["content"]
        content_pointer = _child(declaration, "content")
        if not isinstance(content, dict) or len(content) != 1:
            raise _UnsupportedOperation(
                code,
                "Header content must be an object with exactly one media type.",
                content_pointer,
            )
        media_type, media = next(iter(content.items()))
        media_pointer = _child(content_pointer, media_type)
        if not isinstance(media, dict):
            raise _UnsupportedOperation(
                code, "A header media type must be an object.", media_pointer
            )
        _reject_unsupported_fields(
            media,
            frozenset({"schema"}),
            media_pointer,
            code,
            "Header media type",
            extensions_supported=False,
        )
        content_schemas = {
            media_type: _schema_value(
                media["schema"], _child(media_pointer, "schema"), code
            )
            if "schema" in media
            else None
        }
    description = _typed_field(raw, "description", str, "a string", declaration, code)
    required = _typed_field(raw, "required", bool, "a boolean", declaration, code)
    deprecated = _typed_field(raw, "deprecated", bool, "a boolean", declaration, code)
    style = _typed_field(raw, "style", str, "a string", declaration, code)
    if style is not None and style != "simple":
        raise _UnsupportedOperation(
            code, "A header 'style' must be 'simple'.", _child(declaration, "style")
        )
    explode = _typed_field(raw, "explode", bool, "a boolean", declaration, code)
    return ResponseHeaderExpectation(
        name=name,
        reference_chain=chain,
        description=description_override if description_override is not None else description,
        required=bool(required),
        deprecated=bool(deprecated),
        header_schema=header_schema,
        content_schemas=content_schemas,
        style=style,
        explode=explode,
        extensions=_extensions(raw),
    )


def _resolve_header_schema_snapshot(
    schema: Schema | None,
    pointer: str,
    report: Callable[[str, _UnsupportedOperation, str], None],
) -> ResolvedResponseSchema | None:
    """Resolve the top-level local reference chain of one declared header schema.

    Returns None for a missing schema, a schema that is not a reference, and a
    reference that cannot be used; the last case is reported with the response
    schema reference code at the pointer of the offending node, and the declared
    schema is left unchanged either way. Every followed hop is charged to the
    expansion budget, and an exhausted budget is not caught here: it propagates
    like it does for a response body schema. References nested inside the
    resolved schema are neither resolved nor indexed.
    """
    if schema is None or _reference_uri(schema.raw) is None:
        return None
    try:
        raw, final_pointer, chain = _follow_schema_reference(schema.raw, pointer)
    except _UnsupportedOperation as issue:
        report(
            _RESPONSE_SCHEMA_CODE,
            issue,
            f"Response header schema reference was not resolved ({issue.code}): {issue}",
        )
        return None
    # Schema detaches a copy of the component data on construction.
    return ResolvedResponseSchema(
        reference_chain=chain, pointer=final_pointer, resolved=Schema(raw=raw)
    )


def _with_header_schema_snapshots(
    header: ResponseHeaderExpectation,
    declaration: str,
    report: Callable[[str, _UnsupportedOperation, str], None],
) -> ResponseHeaderExpectation:
    """Return the header with its resolved top-level schema snapshots, if any."""
    resolved_header_schema = _resolve_header_schema_snapshot(
        header.header_schema, _child(declaration, "schema"), report
    )
    resolved_content: dict[str, ResolvedResponseSchema] = {}
    for media_type, schema in (header.content_schemas or {}).items():
        snapshot = _resolve_header_schema_snapshot(
            schema, _child(declaration, "content", media_type, "schema"), report
        )
        if snapshot is not None:
            resolved_content[media_type] = snapshot
    if resolved_header_schema is None and not resolved_content:
        return header
    return header.model_copy(
        update={
            "resolved_header_schema": resolved_header_schema,
            "resolved_content_schemas": resolved_content,
        }
    )


def _check_server_variable(value: Any, pointer: str, *, enforce_enum_rules: bool) -> None:
    """Check a server variable's shape.

    `enforce_enum_rules` is true for OpenAPI 3.1 only: there an `enum` must not
    be empty and must contain `default`. OpenAPI 3.0 only recommends this
    (SHOULD), so 3.0 documents keep being accepted.
    """
    code = _RESPONSE_LINK_CODE
    if not isinstance(value, dict):
        raise _UnsupportedOperation(code, "A server variable must be an object.", pointer)
    _reject_unsupported_fields(
        value,
        frozenset({"enum", "default", "description"}),
        pointer,
        code,
        "Server variable",
        extensions_supported=True,
    )
    if "default" not in value:
        raise _UnsupportedOperation(
            code, "A server variable requires a 'default'.", _child(pointer, "default")
        )
    _typed_field(value, "default", str, "a string", pointer, code)
    _typed_field(value, "description", str, "a string", pointer, code)
    enum = _typed_field(value, "enum", list, "an array of strings", pointer, code)
    if enum is not None and any(not isinstance(item, str) for item in enum):
        raise _UnsupportedOperation(
            code, "'enum' must be an array of strings.", _child(pointer, "enum")
        )
    if enum is not None and enforce_enum_rules:
        if not enum:
            raise _UnsupportedOperation(
                code, "A server variable 'enum' must not be empty.", _child(pointer, "enum")
            )
        if value["default"] not in enum:
            raise _UnsupportedOperation(
                code,
                "A server variable 'default' must be one of its 'enum' values.",
                _child(pointer, "default"),
            )


def _server_validation_issue(error: ValidationError, pointer: str) -> _UnsupportedOperation:
    """Map the first model validation error to a pointer inside the server."""
    first = error.errors()[0]
    location = [str(part) for part in first["loc"]]
    if location and location[0] == "extensions":
        location = location[1:]  # extensions sit directly in the server object
    target = _child(pointer, *location) if location else pointer
    return _UnsupportedOperation(
        _RESPONSE_LINK_CODE, f"Invalid link server: {first['msg']}.", target
    )


def _parse_link_server(raw: Any, pointer: str, *, enforce_enum_rules: bool) -> Server:
    code = _RESPONSE_LINK_CODE
    if not isinstance(raw, dict):
        raise _UnsupportedOperation(code, "A link server must be an object.", pointer)
    _reject_unsupported_fields(
        raw,
        frozenset({"url", "description", "variables"}),
        pointer,
        code,
        "Link server",
        extensions_supported=True,
    )
    url = _typed_field(raw, "url", str, "a string", pointer, code)
    if url is None:
        raise _UnsupportedOperation(
            code, "A link server requires a 'url'.", _child(pointer, "url")
        )
    description = _typed_field(raw, "description", str, "a string", pointer, code)
    variables = raw.get("variables", {})
    variables_pointer = _child(pointer, "variables")
    if not isinstance(variables, dict):
        raise _UnsupportedOperation(
            code, "Server variables must be an object.", variables_pointer
        )
    for variable_name in sorted(variables):
        _check_server_variable(
            variables[variable_name],
            _child(variables_pointer, variable_name),
            enforce_enum_rules=enforce_enum_rules,
        )
    try:
        return Server(
            url=url,
            description=description,
            variables={key: deepcopy(variables[key]) for key in sorted(variables)},
            extensions=_extensions(raw),
        )
    except ValidationError as error:
        raise _server_validation_issue(error, pointer) from error


def _parse_response_link(
    name: str,
    raw: dict[str, Any],
    declaration: str,
    chain: tuple[str, ...],
    description_override: str | None,
    *,
    enforce_enum_rules: bool,
) -> ResponseLinkExpectation:
    code = _RESPONSE_LINK_CODE
    _reject_unsupported_fields(
        raw, _LINK_FIELDS, declaration, code, "Link", extensions_supported=True
    )
    operation_id = _typed_field(raw, "operationId", str, "a string", declaration, code)
    operation_ref = _typed_field(raw, "operationRef", str, "a string", declaration, code)
    if operation_id is not None and operation_ref is not None:
        raise _UnsupportedOperation(
            code, "operationRef and operationId are mutually exclusive.", declaration
        )
    if operation_id is None and operation_ref is None:
        raise _UnsupportedOperation(
            code, "A Link Object requires exactly one of operationId or operationRef.", declaration
        )
    description = _typed_field(raw, "description", str, "a string", declaration, code)
    parameters = raw.get("parameters", {})
    if not isinstance(parameters, dict):
        raise _UnsupportedOperation(
            code, "Link parameters must be an object.", _child(declaration, "parameters")
        )
    request_body = (
        LinkRequestBody(value=deepcopy(raw["requestBody"])) if "requestBody" in raw else None
    )
    server = (
        _parse_link_server(
            raw["server"], _child(declaration, "server"), enforce_enum_rules=enforce_enum_rules
        )
        if "server" in raw
        else None
    )
    return ResponseLinkExpectation(
        name=name,
        reference_chain=chain,
        operation_id=operation_id,
        operation_ref=operation_ref,
        description=description_override if description_override is not None else description,
        # Runtime expressions stay literal strings; nothing is evaluated.
        parameters={key: deepcopy(parameters[key]) for key in sorted(parameters)},
        request_body=request_body,
        server=server,
        extensions=_extensions(raw),
    )


# ---------------------------------------------------------------------------
# Nested references of resolved response schemas (Step 8.42).
#
# A resolved response schema keeps its nested `$ref` values unchanged. The
# traversal below only indexes them (ResolvedResponseSchema.nested_references);
# it never copies a target schema and never validates a response. Every limit
# counts deterministic units, never time or memory:
#   * work units (a node expansion costs 1 + its child slots, every reference
#     resolution attempt costs 1): _NESTED_CLOSURE_WORK per closure and
#     _NESTED_SUITE_WORK per suite;
#   * cost units of the retained metadata. One unit is one UTF-8 byte of a
#     JSON-escaped string, or a fixed amount for the syntax around it, chosen so
#     that the units are an upper bound of the additional bytes of compact
#     `model_dump_json()` output compared with `"nested_references":null`.
# The 128 MiB ledger bounds those cost units over all retained cases. It does not
# bound Python memory, the total JSON size of a suite, the existing resolved or
# declared schema copies, or the 25 bytes of the explicit `null` that every
# snapshot copy without metadata serializes (that overhead is not budgeted).
# ---------------------------------------------------------------------------
_NESTED_INCOMPLETE_CODE = "nested_response_schema_resolution_incomplete"
_NESTED_CLOSURE_WORK = 4_096
_NESTED_SUITE_WORK = 4_194_304
_NESTED_CLOSURE_BYTES = 48 * 1024
_NESTED_CLOSURE_OVERHEAD = 256
_NESTED_CACHE_BYTES = 8 * 1024 * 1024
_NESTED_ENDPOINT_ALLOWANCE = 64 * 1024
_SUITE_RESPONSE_METADATA_BYTES = 128 * 1024 * 1024
_NESTED_OBJECT_COST = 64
_NESTED_ENTRY_COST = 128
_NESTED_STOP_COST = 72
_NESTED_ISSUE_COST = 128
# Characters that Pydantic's JSON serializer may escape: quote, backslash and the
# C0 controls (verified: DEL and everything above U+007F is written unescaped).
_JSON_ESCAPED = dict.fromkeys((0x22, 0x5C, *range(0x20)))
_NESTED_ACTIVE = 1
_NESTED_DONE = 2


def _json_string_cost(value: str) -> int:
    """Upper bound of the additional compact-JSON bytes of one string value.

    The UTF-8 length plus 5 for every character that may be escaped (an escaped
    control character takes at most 6 bytes). Lone surrogates cannot be
    serialized at all; they are counted as 3 bytes so the function never raises.
    """
    escaped = len(value) - len(value.translate(_JSON_ESCAPED))
    return len(value.encode("utf-8", "surrogatepass")) + 5 * escaped


def _nested_entry_cost(
    source_pointer: str,
    reference_uri: str,
    reference_chain: tuple[str, ...],
    target_pointer: str,
) -> int:
    return (
        _NESTED_ENTRY_COST
        + _json_string_cost(source_pointer)
        + _json_string_cost(reference_uri)
        + _json_string_cost(target_pointer)
        + sum(_json_string_cost(uri) + 3 for uri in reference_chain)
    )


def _nested_stop_cost(source_pointer: str | None, reference_uri: str | None) -> int:
    cost = _NESTED_STOP_COST
    if source_pointer is not None:
        cost += _json_string_cost(source_pointer)
    if reference_uri is not None:
        cost += _json_string_cost(reference_uri)
    return cost


def _nested_object_cost(entry_costs: int, unresolved: int, stop_cost: int) -> int:
    """Cost of one retained NestedResponseReferences object.

    `unresolved` is at most a few hundred (every counted failure also stores an
    issue of at least _NESTED_ISSUE_COST units in a 48 KiB closure), so the three
    digits covered by the fixed cost are never exceeded in practice; the term
    keeps the bound true for any value.
    """
    return (
        _NESTED_OBJECT_COST
        + max(0, len(str(unresolved)) - 3)
        + entry_costs
        + stop_cost
    )


class _NestedEntry(NamedTuple):
    source_pointer: str
    reference_uri: str
    reference_chain: tuple[str, ...]
    target_pointer: str
    recursive: bool
    cost: int


class _NestedIssue(NamedTuple):
    code: str
    message: str
    pointer: str
    reference_uri: str | None


class _NestedStopInfo(NamedTuple):
    reason: str
    source_pointer: str | None
    reference_uri: str | None
    cost: int


class _NestedClosure(NamedTuple):
    """Everything one root target contributes. It holds no endpoint data."""

    entries: tuple[_NestedEntry, ...]
    issues: tuple[_NestedIssue, ...]
    stop: _NestedStopInfo | None
    unresolved: int
    cost: int  # cache cost units
    reusable: bool  # false for a result cut by the suite work limit


class _NestedRefused(Exception):
    """A work or size limit refused the next operation; it was not executed."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class _NestedState:
    """Suite-scoped state of the nested response references, one per generation call.

    It holds the closure cache (admit-only, never evicted), the remaining suite
    work, the remaining output ledger and the allowance of the endpoint in
    progress. It never holds endpoint data or diagnostics.
    """

    def __init__(self) -> None:
        self.cache: dict[str, _NestedClosure] = {}
        self.cache_remaining = _NESTED_CACHE_BYTES
        self.suite_work_left = _NESTED_SUITE_WORK
        self.ledger_remaining = _SUITE_RESPONSE_METADATA_BYTES
        self.allowance = 0
        self.left = 0

    def begin_endpoint(self) -> None:
        # Cases are not known yet; the divisor is the largest possible number, so
        # cases x kept bytes can never exceed the remaining ledger.
        self.allowance = min(
            _NESTED_ENDPOINT_ALLOWANCE, self.ledger_remaining // _MAX_ENDPOINT_CASES
        )
        self.left = self.allowance

    def settle_endpoint(self, cases_added: int) -> None:
        """Charge the metadata copied into the cases the endpoint really retained."""
        self.ledger_remaining -= cases_added * (self.allowance - self.left)
        self.allowance = 0
        self.left = 0


_NESTED: ContextVar[_NestedState | None] = ContextVar("_NESTED", default=None)


def _nested_pointer(base: str, path: Any) -> str:
    """RFC 6901 pointer of a node: `base` plus the linked path (parent, part)."""
    parts: list[str] = []
    while path is not None:
        path, part = path
        parts.append(part)
    return base + "".join(
        "/" + part.replace("~", "~0").replace("/", "~1") for part in reversed(parts)
    )


def _nested_child_pointer(base: str, part: str) -> str:
    """Pointer of a keyword of the node at `base`; unlike `_child` it never strips a
    trailing slash, which is the empty last segment of an empty-named property."""
    return base + _pointer(part)


# The schema positions the nested traversal enters, in the fixed child order.
# Values at these positions are schema nodes. Arbitrary JSON payload keywords
# such as `example`, `examples`, `default`, `const`, `enum` and `x-` extensions
# are not searched for `$ref`. Other schema-bearing keywords outside this
# explicit set (currently `definitions`, `additionalItems` and `dependencies`)
# are intentionally not traversed.
# "map": an object of name -> schema (names are sorted); "list": an array of
# schemas (stable list indexes); "single": one schema. Non-object values are
# skipped. The keywords after `not` were added in Step 8.48; the first seven
# keep their order.
_NESTED_SCHEMA_POSITIONS: tuple[tuple[str, str], ...] = (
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


def _nested_slots(raw: dict[str, Any]) -> int:
    slots = 0
    for kind, keyword in _NESTED_SCHEMA_POSITIONS:
        value = raw.get(keyword)
        if kind == "map":
            if isinstance(value, dict):
                slots += len(value)
        elif kind == "list":
            if isinstance(value, list):
                slots += len(value)
        elif isinstance(value, dict):
            slots += 1
    return slots


def _nested_children(raw: dict[str, Any], base: str, path: Any) -> list[tuple[Any, ...]]:
    """Child schema nodes in the fixed order of `_NESTED_SCHEMA_POSITIONS`: properties
    (sorted by name), items, additionalProperties, allOf, anyOf, oneOf, not, then the
    keywords added in Step 8.48. Non-object children are kept out of the stack; they
    cost nothing beyond the slots already charged."""
    children: list[tuple[Any, ...]] = []
    for kind, keyword in _NESTED_SCHEMA_POSITIONS:
        value = raw.get(keyword)
        if kind == "map":
            if isinstance(value, dict):
                parent = (path, keyword)
                for name in sorted(key for key in value if isinstance(key, str)):
                    if isinstance(value[name], dict):
                        children.append(("node", value[name], base, (parent, name)))
        elif kind == "list":
            if isinstance(value, list):
                parent = (path, keyword)
                for index, item in enumerate(value):
                    if isinstance(item, dict):
                        children.append(("node", item, base, (parent, str(index))))
        elif isinstance(value, dict):
            children.append(("node", value, base, (path, keyword)))
    return children


def _compute_nested_closure(
    root_raw: Any, root_pointer: str, state: _NestedState
) -> _NestedClosure:
    """Index the local references reachable from one root target.

    An explicit-stack depth-first walk, in the fixed child order. A target is
    traversed once per closure: a reference to a target that is still being
    traversed is a recursive entry, one to a finished target an ordinary entry.
    The result depends only on the root and the component schemas, except when
    the suite work limit cut it (`reusable` is false then).
    """
    closure_left = _NESTED_CLOSURE_WORK
    limit = _NESTED_CLOSURE_BYTES - _NESTED_STOP_COST  # room kept for a stop
    entries: list[_NestedEntry] = []
    issues: list[_NestedIssue] = []
    issue_costs = 0
    entry_costs = 0
    stop: _NestedStopInfo | None = None

    def charge(units: int) -> None:
        # Check first, then charge: a refused operation is never executed.
        nonlocal closure_left
        if units > closure_left:
            raise _NestedRefused("closure_work")
        if units > state.suite_work_left:
            raise _NestedRefused("suite_work")
        closure_left -= units
        state.suite_work_left -= units

    states: dict[str, int] = {root_pointer: _NESTED_ACTIVE}
    stack: list[tuple[Any, ...]] = [("node", root_raw, root_pointer, None)]
    while stack:
        frame = stack.pop()
        if frame[0] == "done":
            states[frame[1]] = _NESTED_DONE
            continue
        _, raw, base, path = frame
        if not isinstance(raw, dict):
            continue
        holder_uri = _reference_uri(raw)
        try:
            if holder_uri is None:
                charge(1 + _nested_slots(raw))
                stack.extend(reversed(_nested_children(raw, base, path)))
                continue
            charge(1)
            holder_pointer = _nested_pointer(base, path)
            try:
                target_raw, final_pointer, chain = _follow_schema_reference(
                    raw,
                    holder_pointer,
                    charge=False,
                    on_attempt=lambda: charge(1),
                    child_pointer=_nested_child_pointer,
                )
            except _UnsupportedOperation as issue:
                cost = (
                    _NESTED_ISSUE_COST
                    + _json_string_cost(issue.pointer)
                    + (_json_string_cost(issue.reference_uri) if issue.reference_uri else 0)
                    + _json_string_cost(issue.code)
                    + _json_string_cost(str(issue))
                )
                if entry_costs + issue_costs + cost > limit:
                    raise _NestedRefused("closure_size") from None
                issues.append(
                    _NestedIssue(issue.code, str(issue), issue.pointer, issue.reference_uri)
                )
                issue_costs += cost
                continue
            cost = _nested_entry_cost(holder_pointer, holder_uri, chain, final_pointer)
            if entry_costs + issue_costs + cost > limit:
                raise _NestedRefused("closure_size")
            entries.append(
                _NestedEntry(
                    holder_pointer,
                    holder_uri,
                    chain,
                    final_pointer,
                    states.get(final_pointer) == _NESTED_ACTIVE,
                    cost,
                )
            )
            entry_costs += cost
            if final_pointer not in states:
                states[final_pointer] = _NESTED_ACTIVE
                stack.append(("done", final_pointer))
                stack.append(("node", target_raw, final_pointer, None))
        except _NestedRefused as refused:
            # The first node that was not processed: the refused node itself, or the
            # holder whose resolution was refused. Its pointer and `$ref` are kept
            # only if they fit the room left in the closure.
            stop_pointer = _nested_pointer(base, path)
            detail_cost = _nested_stop_cost(stop_pointer, holder_uri)
            content = entry_costs + issue_costs
            if content + detail_cost <= _NESTED_CLOSURE_BYTES:
                stop = _NestedStopInfo(refused.reason, stop_pointer, holder_uri, detail_cost)
            else:
                stop = _NestedStopInfo(
                    refused.reason, None, None, _nested_stop_cost(None, None)
                )
            break
    content = entry_costs + issue_costs + (stop.cost if stop is not None else 0)
    return _NestedClosure(
        entries=tuple(entries),
        issues=tuple(issues),
        stop=stop,
        unresolved=len(issues),
        cost=_NESTED_CLOSURE_OVERHEAD + _json_string_cost(root_pointer) + content,
        reusable=stop is None or stop.reason != "suite_work",
    )


def _nested_closure(
    state: _NestedState, root_raw: Any, root_pointer: str
) -> _NestedClosure:
    """The closure of a root: from the cache (no work), or computed and admitted.

    Admission is all or nothing and nothing is ever evicted, so a stored closure
    never changes. A closure that does not fit is used once and computed again,
    with its work charged again, when it is needed again.
    """
    closure = state.cache.get(root_pointer)
    if closure is None:
        closure = _compute_nested_closure(root_raw, root_pointer, state)
        if closure.reusable and closure.cost <= state.cache_remaining:
            state.cache[root_pointer] = closure
            state.cache_remaining -= closure.cost
    return closure


def _nested_references_for(
    state: _NestedState, root_raw: Any, root_pointer: str, chain: tuple[str, ...]
) -> tuple[
    NestedResponseReferences | None,
    _NestedClosure | None,
    tuple[str, str, str | None] | None,
]:
    """Build the retained metadata of one snapshot within the endpoint allowance.

    Returns the metadata (None if the minimum object does not fit, in which case
    nothing is traversed), the closure used for diagnostics, and the note for the
    incomplete-index diagnostic: (reason, pointer, reference URI).
    """
    if state.left < _NESTED_OBJECT_COST + _NESTED_STOP_COST:
        return None, None, ("not_inspected", root_pointer, chain[-1])
    closure = _nested_closure(state, root_raw, root_pointer)
    left = state.left
    entries = closure.entries
    fixed = _nested_object_cost(0, closure.unresolved, 0)
    total = sum(entry.cost for entry in entries)
    if closure.stop is None and fixed + total <= left:
        state.left -= fixed + total
        return (
            NestedResponseReferences(
                references=tuple(_nested_reference(entry) for entry in entries),
                unresolved=closure.unresolved,
            ),
            closure,
            None,
        )
    # Incomplete: keep the longest prefix that still leaves room for a stop.
    kept = 0
    running = 0
    for entry in entries:
        if fixed + running + entry.cost + _NESTED_STOP_COST > left:
            break
        running += entry.cost
        kept += 1
    if kept == len(entries) and closure.stop is not None:
        reason = closure.stop.reason
        stop_pointer, stop_uri = closure.stop.source_pointer, closure.stop.reference_uri
    else:
        reason = (
            "endpoint_size" if state.allowance == _NESTED_ENDPOINT_ALLOWANCE else "suite_size"
        )
        stop_pointer = entries[kept].source_pointer
        stop_uri = entries[kept].reference_uri
    note = (reason, stop_pointer or root_pointer, stop_uri if stop_pointer else chain[-1])
    cost = fixed + running + _NESTED_STOP_COST
    if stop_pointer is not None:
        detail_cost = _nested_stop_cost(stop_pointer, stop_uri) - _NESTED_STOP_COST
        if cost + detail_cost > left:
            stop_pointer = stop_uri = None  # the reason alone is always kept
        else:
            cost += detail_cost
    state.left -= cost
    return (
        NestedResponseReferences(
            references=tuple(_nested_reference(entry) for entry in entries[:kept]),
            unresolved=closure.unresolved,
            complete=False,
            stop=NestedResponseStop(
                reason=reason,  # type: ignore[arg-type]
                source_pointer=stop_pointer,
                reference_uri=stop_uri,
            ),
        ),
        closure,
        note,
    )


def _nested_reference(entry: _NestedEntry) -> NestedResponseReference:
    return NestedResponseReference(
        source_pointer=entry.source_pointer,
        reference_uri=entry.reference_uri,
        reference_chain=entry.reference_chain,
        target_pointer=entry.target_pointer,
        recursive=entry.recursive,
    )


def _response_expectations(
    endpoint: Endpoint, endpoint_pointer: str, api: ApiModel
) -> tuple[tuple[ResponseExpectation, ...], list[GenerationDiagnostic]]:
    """Build the response expectations and their non-fatal diagnostics.

    A response that cannot be resolved still skips the endpoint. A schema
    reference, header or link that cannot be used is reported and left out of
    the resolved data; the response and the endpoint are kept. Only
    _UnsupportedOperation is handled here, so an exhausted budget propagates.
    """
    expectations: list[ResponseExpectation] = []
    diagnostics: list[GenerationDiagnostic] = []
    reported: set[tuple[str, str, str | None]] = set()
    nested = _NESTED.get()
    nested_incomplete_reported = False

    def report(code: str, issue: _UnsupportedOperation, message: str) -> None:
        key = (code, issue.pointer, issue.reference_uri)
        if key in reported:
            return
        reported.add(key)
        diagnostics.append(
            GenerationDiagnostic(
                code=code,
                message=message,
                endpoint_path=endpoint.path,
                endpoint_method=endpoint.method,
                source_pointer=issue.pointer,
                reference_uri=issue.reference_uri,
            )
        )

    for status in sorted(endpoint.responses):
        pointer = _child(endpoint_pointer, "responses", status)
        entry = endpoint.responses[status]
        if not isinstance(entry, (Response, LocalReference)):
            raise _UnsupportedOperation("unsupported_response", "Unsupported response entry.", pointer)
        response, followed = _resolve_response(entry, api, pointer)
        declaration = _response_declaration_pointer(pointer, followed)
        media_types = tuple(sorted(response.content))

        # Only a top-level reference is resolved. The same conservative
        # `$ref` sibling policy applies to OpenAPI 3.0 and 3.1: annotation
        # siblings are accepted, any other sibling is reported and no resolved
        # snapshot is made (the declared schema is always kept unchanged).
        resolved_schemas: dict[str, ResolvedResponseSchema] = {}
        for media_type in media_types:
            schema = response.content[media_type].schema
            if schema is None or _reference_uri(schema.raw) is None:
                continue
            try:
                raw, final_pointer, chain = _follow_schema_reference(
                    schema.raw, _child(declaration, "content", media_type, "schema")
                )
            except _UnsupportedOperation as issue:
                report(
                    _RESPONSE_SCHEMA_CODE,
                    issue,
                    f"Response schema reference was not resolved ({issue.code}): {issue}",
                )
                continue
            nested_references = None
            if nested is not None:
                nested_references, closure, note = _nested_references_for(
                    nested, raw, final_pointer, chain
                )
                if closure is not None:
                    # Every failure the traversal reached is reported, whatever the
                    # retained metadata allowance was.
                    for failure in closure.issues:
                        report(
                            _RESPONSE_SCHEMA_CODE,
                            _UnsupportedOperation(
                                failure.code,
                                failure.message,
                                failure.pointer,
                                failure.reference_uri,
                            ),
                            "Response schema reference was not resolved "
                            f"({failure.code}): {failure.message}",
                        )
                if note is not None and not nested_incomplete_reported:
                    # One diagnostic per endpoint: the first incomplete snapshot.
                    nested_incomplete_reported = True
                    reason, note_pointer, note_uri = note
                    report(
                        _NESTED_INCOMPLETE_CODE,
                        _UnsupportedOperation(
                            _NESTED_INCOMPLETE_CODE, "", note_pointer, note_uri
                        ),
                        "Nested response schema references were not fully indexed "
                        f"({reason}); the declared and the resolved schema are unchanged.",
                    )
            # Schema detaches a copy of the component data on construction.
            resolved_schemas[media_type] = ResolvedResponseSchema(
                reference_chain=chain,
                pointer=final_pointer,
                resolved=Schema(raw=raw),
                nested_references=nested_references,
            )

        headers: list[ResponseHeaderExpectation] = []
        for name in sorted(response.headers):
            if name.lower() == "content-type":
                continue  # The specification says this response header is ignored.
            try:
                raw_header, header_declaration, chain, override = _resolve_metadata_entry(
                    response.headers[name],
                    api,
                    _child(declaration, "headers", name),
                    category="headers",
                    prefix=_HEADER_REFERENCE_PREFIX,
                    code=_RESPONSE_HEADER_CODE,
                    noun="Response header",
                )
            except _UnsupportedOperation as issue:
                report(_RESPONSE_HEADER_CODE, issue, str(issue))
                continue
            try:
                parsed = _parse_response_header(
                    name, raw_header, header_declaration, chain, override
                )
            except _UnsupportedOperation as issue:
                if issue.reference_uri is None and chain:
                    issue.reference_uri = chain[-1]  # the reference to the bad target
                report(_RESPONSE_HEADER_CODE, issue, str(issue))
                continue
            # A schema reference that cannot be resolved is reported inside; the
            # header, its declared schema, the response and the endpoint stay.
            headers.append(_with_header_schema_snapshots(parsed, header_declaration, report))

        links: list[ResponseLinkExpectation] = []
        for name in sorted(response.links):
            try:
                raw_link, link_declaration, chain, override = _resolve_metadata_entry(
                    response.links[name],
                    api,
                    _child(declaration, "links", name),
                    category="links",
                    prefix=_LINK_REFERENCE_PREFIX,
                    code=_RESPONSE_LINK_CODE,
                    noun="Response link",
                )
            except _UnsupportedOperation as issue:
                report(_RESPONSE_LINK_CODE, issue, str(issue))
                continue
            try:
                links.append(
                    _parse_response_link(
                        name,
                        raw_link,
                        link_declaration,
                        chain,
                        override,
                        enforce_enum_rules=_is_openapi_3_1(api.openapi_version),
                    )
                )
            except _UnsupportedOperation as issue:
                if issue.reference_uri is None and chain:
                    issue.reference_uri = chain[-1]  # the reference to the bad target
                report(_RESPONSE_LINK_CODE, issue, str(issue))

        expectations.append(
            ResponseExpectation(
                status_key=status,
                media_types=media_types,
                schemas_by_media_type={
                    media_type: deepcopy(response.content[media_type].schema)
                    for media_type in media_types
                },
                response_reference_uri=followed[0] if followed else None,
                resolved_schemas_by_media_type=resolved_schemas,
                headers=tuple(headers),
                links=tuple(links),
            )
        )
    return tuple(expectations), diagnostics


_SECURITY_SCHEME_REFERENCE_PREFIX = "#/components/securitySchemes/"
_SECURITY_SCHEME_TYPES = frozenset({"apiKey", "http", "oauth2", "openIdConnect"})
_OAUTH_FLOW_NAMES = ("implicit", "password", "clientCredentials", "authorizationCode")


def _check_security_schemes(endpoint: Endpoint, api: ApiModel, endpoint_pointer: str) -> None:
    """Validate every scheme named by the effective security requirements.

    The effective requirements are the operation's own `security` if it is not
    None, otherwise the API-level `security`. Anonymous requirements and an
    explicitly empty list name no scheme, so nothing is looked up. Every
    ordinary failure, in requirement order and then sorted name order (a
    scheme's undeclared OAuth2 scopes in scope order), is collected (identical
    pointer and reference URI once) and fails the whole endpoint together; no
    alternative or scheme is dropped. An exhausted
    expansion budget is not an ordinary failure: it propagates and stops the
    check.
    """
    if endpoint.security is not None:
        requirements: tuple[SecurityRequirement, ...] = endpoint.security
        base = _child(endpoint_pointer, "security")
    elif api.security is not None:
        requirements = api.security
        base = _pointer("security")
    else:
        return
    issues: list[_UnsupportedOperation] = []
    seen: set[tuple[str, str | None]] = set()
    for index, requirement in enumerate(requirements):
        for name in sorted(requirement.schemes):
            try:
                _resolve_security_scheme(
                    name, api, _child(base, str(index), name), requirement.schemes[name]
                )
            except _UnsupportedOperation as raised:
                for issue in raised.issues if isinstance(raised, _SecurityIssues) else (raised,):
                    key = (issue.pointer, issue.reference_uri)
                    if key not in seen:
                        seen.add(key)
                        issues.append(issue)
    if issues:
        raise _SecurityIssues(issues)


def _resolve_security_scheme(
    name: str, api: ApiModel, pointer: str, scopes: tuple[str, ...] = ()
) -> SecurityScheme:
    """Look up a security scheme by name and follow local references to it.

    The scheme's type is validated and, for `oauth2`, the requested scopes
    (see _check_oauth2_scopes). The resolved scheme is used for validation
    only. Every successfully followed reference hop is charged to the
    expansion budget.
    """
    entry = api.components.security_schemes.get(name)
    if entry is None:
        raise _UnsupportedOperation(
            "unsupported_security_scheme_reference",
            "Security scheme is not declared in components.securitySchemes.",
            pointer,
        )

    followed: list[str] = []
    declaration = _pointer("components", "securitySchemes", name)
    current = entry
    while isinstance(current, LocalReference):
        uri = current.uri
        if uri in followed:
            raise _UnsupportedOperation(
                "unsupported_security_scheme_reference",
                "Security scheme reference cycle.",
                pointer,
                uri,
            )
        followed.append(uri)
        segment = uri[len(_SECURITY_SCHEME_REFERENCE_PREFIX) :]
        if (
            not uri.startswith(_SECURITY_SCHEME_REFERENCE_PREFIX)
            or not segment
            or "/" in segment
        ):
            raise _UnsupportedOperation(
                "unsupported_security_scheme_reference",
                "Only #/components/securitySchemes/<name> references are supported.",
                pointer,
                uri,
            )
        target_name = unquote(segment).replace("~1", "/").replace("~0", "~")
        target = api.components.security_schemes.get(target_name)
        if target is None:
            raise _UnsupportedOperation(
                "unsupported_security_scheme_reference",
                "Security scheme reference target was not found.",
                pointer,
                uri,
            )
        _charge_expansion(pointer, uri)
        declaration = _pointer("components", "securitySchemes", target_name)
        current = target

    if not isinstance(current, SecurityScheme):
        raise _UnsupportedOperation(
            "unsupported_security_scheme",
            "Unsupported security scheme entry.",
            declaration,
            followed[-1] if followed else None,
        )
    mutual_tls = current.type == "mutualTLS"
    if current.type in _SECURITY_SCHEME_TYPES or (
        mutual_tls and api.openapi_version.startswith("3.1.")
    ):
        if current.type == "oauth2":
            _check_oauth2_scopes(
                current, name, scopes, pointer, declaration, followed[-1] if followed else None
            )
        return current
    raise _UnsupportedOperation(
        "unsupported_security_scheme",
        (
            "The mutualTLS security scheme type requires OpenAPI 3.1."
            if mutual_tls
            else f"Security scheme type '{current.type}' is not supported."
        ),
        declaration,
        followed[-1] if followed else None,
    )


def _check_oauth2_scopes(
    scheme: SecurityScheme,
    name: str,
    scopes: tuple[str, ...],
    pointer: str,
    declaration: str,
    reference_uri: str | None,
) -> None:
    """Check requested scopes against the union of the scopes of all declared flows.

    A requirement names no flow, so a scope is valid when at least one flow
    declares it (exact, case-sensitive match). The Parser validates the
    OpenAPI structure; this only fails closed, with the existing
    `unsupported_security_scheme` code at the scheme declaration, when a
    directly constructed or otherwise invalid model has no usable flow
    metadata: `flows` that is not an object, no known flow, or a known flow
    that is not an object with an object `scopes`. Unknown flow keys, such as
    extensions, are ignored.
    """
    flows = scheme.flows
    declared: set[str] = set()
    usable = isinstance(flows, dict)
    if usable:
        present = [flow for flow in _OAUTH_FLOW_NAMES if flow in flows]
        usable = bool(present)
        for flow in present:
            flow_scopes = flows[flow].get("scopes") if isinstance(flows[flow], dict) else None
            if not isinstance(flow_scopes, dict):
                usable = False
                break
            declared.update(flow_scopes)
    if not usable:
        raise _UnsupportedOperation(
            "unsupported_security_scheme",
            f"OAuth2 security scheme '{name}' has missing or malformed flows metadata.",
            declaration,
            reference_uri,
        )
    undeclared = [
        _UnsupportedOperation(
            "unsupported_security_scope",
            f"Scope '{scope}' is not declared by any flow of OAuth2 security scheme '{name}'.",
            _child(pointer, str(index)),
        )
        for index, scope in enumerate(scopes)
        if scope not in declared
    ]
    if undeclared:
        raise _SecurityIssues(undeclared)


def _parameter_examples(
    parameter: Parameter, pointer: str
) -> tuple[list[tuple[Any, str]], list[_UnsupportedOperation]]:
    candidates: list[tuple[Any, str]] = []
    # The current Normalizer collapses absent and explicit-null example fields.
    if parameter.example is not None:
        candidates.append((parameter.example, _child(pointer, "example")))
    unusable = _named_example_candidates(parameter.examples, pointer, candidates)
    return candidates, unusable


def _media_examples(
    media: MediaType, pointer: str
) -> tuple[list[tuple[Any, str]], list[_UnsupportedOperation]]:
    candidates: list[tuple[Any, str]] = []
    if media.example is not None:
        candidates.append((media.example, _child(pointer, "example")))
    unusable = _named_example_candidates(media.examples, pointer, candidates)
    return candidates, unusable


def _named_example_candidates(
    examples: dict[str, Any], pointer: str, candidates: list[tuple[Any, str]]
) -> list[_UnsupportedOperation]:
    """Append the usable named examples, by sorted name, and return the unusable ones.

    An unusable example (an unresolved reference or no inline value) is skipped so
    that later candidates are still considered; `_select_value` reports the first
    one only when no candidate at all can be used.
    """
    unusable: list[_UnsupportedOperation] = []
    for name, example in sorted(examples.items()):
        try:
            candidates.append(_example_value(example, _child(pointer, "examples", name)))
        except _UnsupportedOperation as issue:
            unusable.append(issue)
    return unusable


def _example_value(example: Any, pointer: str) -> tuple[Any, str]:
    if isinstance(example, LocalReference):
        raise _UnsupportedOperation(
            "unsupported_example_reference",
            "Example references are not resolved in this stage.",
            pointer,
            example.uri,
        )
    if not isinstance(example, dict) or "value" not in example:
        raise _UnsupportedOperation(
            "unsupported_example_value",
            "Only inline Example Objects containing value are supported.",
            pointer,
        )
    return example["value"], _child(pointer, "value")


def _follow_schema_reference(
    raw: Any,
    pointer: str,
    *,
    charge: bool = True,
    on_hop: Callable[[], None] | None = None,
    on_attempt: Callable[[], None] | None = None,
    child_pointer: Callable[[str, str], str] | None = None,
) -> tuple[Any, str, tuple[str, ...]]:
    """Follow local #/components/schemas references to a non-reference schema.

    Returns the schema, the pointer of its declaration and the reference URIs
    followed, in order. A schema without $ref is returned unchanged. Only
    annotation keywords may sit next to $ref. Each hop is charged to the expansion
    budget unless `charge` is false; `on_hop`, when given, is called once for every
    target that is found. `on_attempt`, when given, is called first in every
    iteration, before any check or lookup, so failed lookups and cycle checks are
    counted too; it may raise to refuse the attempt. `child_pointer`, when given,
    builds the pointer of a sibling keyword from the pointer of its holder; the
    default is `_child`, which strips a trailing slash (nested response resolution
    passes an RFC 6901 builder that keeps empty property names).
    """
    followed: list[str] = []
    components = _SCHEMA_COMPONENTS.get()
    current_pointer = pointer
    while (uri := _reference_uri(raw)) is not None:
        if on_attempt is not None:
            on_attempt()
        if uri in followed:
            raise _UnsupportedOperation(
                "unsupported_schema_reference", "Schema reference cycle.", current_pointer, uri
            )
        followed.append(uri)
        siblings = sorted(
            key
            for key in raw
            if key != "$ref"
            and key not in _SCHEMA_REFERENCE_ANNOTATIONS
            and not key.startswith("x-")
        )
        if siblings:
            raise _UnsupportedOperation(
                "unsupported_schema_reference_siblings",
                "Only description, title, summary and x- keywords are supported next to $ref.",
                (child_pointer or _child)(current_pointer, siblings[0]),
                uri,
            )
        segment = uri[len(_SCHEMA_REFERENCE_PREFIX) :]
        if not uri.startswith(_SCHEMA_REFERENCE_PREFIX) or not segment or "/" in segment:
            raise _UnsupportedOperation(
                "unsupported_schema_reference",
                "Only #/components/schemas/<name> references are supported.",
                current_pointer,
                uri,
            )
        name = unquote(segment).replace("~1", "/").replace("~0", "~")
        target = components.get(name)
        if target is None:
            raise _UnsupportedOperation(
                "unsupported_schema_reference",
                "Schema reference target was not found.",
                current_pointer,
                uri,
            )
        if charge:
            _charge_expansion(current_pointer, uri)
        if on_hop is not None:
            on_hop()
        raw = target.raw
        current_pointer = _pointer("components", "schemas", name)
    return raw, current_pointer, tuple(followed)


def _is_request_read_only(child: Any, direction: str, pointer: str) -> bool:
    """Report whether a property schema, after following $ref, is readOnly in a request."""
    if direction != "request":
        return False
    resolved, _, _ = _follow_schema_reference(child, pointer)
    return isinstance(resolved, dict) and resolved.get("readOnly") is True


def _follow_property_schema(
    schema: Any, pointer: str, report: Callable[[_UnsupportedOperation], None]
) -> tuple[Any, str] | None:
    """Follow $ref for a negative-case walker.

    An unusable reference is passed to report and the node is skipped, so one
    bad reference does not stop the other negative cases of the endpoint.
    """
    try:
        resolved, resolved_pointer, _ = _follow_schema_reference(schema, pointer)
    except _UnsupportedOperation as issue:
        report(issue)
        return None
    return resolved, resolved_pointer


def _skip_issue(issue: _UnsupportedOperation) -> None:
    """Ignore an unusable reference where no diagnostic channel exists."""


def _select_value(
    raw: Any,
    version: str,
    contextual: list[tuple[Any, str]],
    pointer: str,
    *,
    direction: str,
    unusable: Sequence[_UnsupportedOperation] = (),
) -> tuple[Any, str]:
    raw, pointer, _ = _follow_schema_reference(raw, pointer)
    schema = _check_schema(raw, version, pointer, direction, 0)
    if schema is True:
        return None, pointer
    if schema is False:
        raise _UnsupportedOperation("no_positive_schema_value", "False schema admits no value.", pointer)

    candidates: list[tuple[Any, str]] = []
    if "const" in schema:
        candidates.append((schema["const"], _child(pointer, "const")))
    elif "enum" in schema:
        candidates.extend(
            (value, _child(pointer, "enum", str(index)))
            for index, value in enumerate(schema["enum"])
        )
    candidates.extend(contextual)
    if "example" in schema:
        candidates.append((schema["example"], _child(pointer, "example")))
    candidates.extend(
        (value, _child(pointer, "examples", str(index)))
        for index, value in enumerate(schema.get("examples", []))
    )
    if "default" in schema:
        candidates.append((schema["default"], _child(pointer, "default")))

    for value, candidate_pointer in candidates:
        try:
            valid = _matches(schema, value, version, direction, 0, pointer)
        except _UnsupportedOperation:
            valid = False
        if valid:
            return value, candidate_pointer
        if "const" in schema:
            break

    if unusable and ("const" in schema or "enum" in schema):
        raise unusable[0]
    if "const" in schema or "enum" in schema:
        raise _UnsupportedOperation(
            "no_positive_schema_value",
            "No const or enum candidate satisfies the supported schema constraints.",
            pointer,
        )
    for value in _fallback_values(schema, version, pointer, direction):
        if _matches(schema, value, version, direction, 0, pointer):
            return value, pointer
    if unusable:
        raise unusable[0]
    if (issue := _constraint_issue(schema, version, pointer)) is not None:
        raise issue
    raise _UnsupportedOperation(
        "no_positive_schema_value",
        "No deterministic fallback satisfies the supported schema constraints.",
        pointer,
    )


def _constraint_issue(
    schema: dict[str, Any], version: str, pointer: str
) -> _UnsupportedOperation | None:
    """Say why no value exists or can be generated, when the constraints show it.

    Called only after every candidate failed. `contradictory_schema_constraints` means
    that no value of the declared type can satisfy the keywords together, so any
    generator would fail. `schema_generation_limit_exceeded` means that values exist
    but need more than the generator builds. Anything else returns None and keeps
    the generic diagnostic. A contradiction is claimed only for a schema with a single
    declared non-null type that does not admit null, because other values would
    still be valid for any other schema.
    """
    if "type" not in schema:
        return None
    types = _types(schema["type"], version, _child(pointer, "type"))
    if "null" in types or (version.startswith("3.0.") and schema.get("nullable") is True):
        return None
    kind = types[0]

    def contradiction(message: str, keyword: str) -> _UnsupportedOperation:
        return _UnsupportedOperation(
            "contradictory_schema_constraints", message, _child(pointer, keyword)
        )

    if kind in ("string", "array"):
        low_key, high_key, unit = (
            ("minLength", "maxLength", "characters") if kind == "string" else ("minItems", "maxItems", "items")
        )
        low = schema.get(low_key, 0)
        if high_key in schema and low > schema[high_key]:
            return contradiction(
                f"{low_key} ({_integer_text(low)}) is greater than {high_key} "
                f"({_integer_text(schema[high_key])}), so no {kind} satisfies both.",
                high_key,
            )
        if low > _MAX_COLLECTION_SIZE:
            return _UnsupportedOperation(
                "schema_generation_limit_exceeded",
                f"{low_key} is {_integer_text(low)}; the generator builds at most "
                f"{_MAX_COLLECTION_SIZE} {unit}. The schema itself is satisfiable.",
                _child(pointer, low_key),
            )
        return None
    if kind not in ("integer", "number"):
        return None

    lower = _tightest_bound(schema, version, "minimum", "exclusiveMinimum")
    upper = _tightest_bound(schema, version, "maximum", "exclusiveMaximum")
    if lower is not None and upper is not None:
        (low, low_strict, low_key), (high, high_strict, high_key) = lower, upper
        if low > high or (low == high and (low_strict or high_strict)):
            relation = (
                "is greater than"
                if low > high
                else "equals, with at least one of them exclusive,"
            )
            return contradiction(
                f"{low_key} ({_decimal_key(low)}) {relation} {high_key} "
                f"({_decimal_key(high)}), so no number satisfies both.",
                high_key,
            )
    multiple = _as_decimal(schema.get("multipleOf"))
    if multiple is not None and multiple <= 0:
        return None
    # An integer must also lie on the lattice of its steps: the multiples of p for
    # multipleOf p/q in lowest terms, or every integer without multipleOf.
    step = Fraction(abs(multiple.as_integer_ratio()[0])) if multiple is not None and kind == "integer" else (
        Fraction(multiple) if multiple is not None else (Fraction(1) if kind == "integer" else None)
    )
    if step is None or lower is None or upper is None:
        return None
    (low, low_strict, _), (high, high_strict, high_key) = lower, upper
    units = math.ceil(Fraction(low) / step)
    if low_strict and units * step == Fraction(low):
        units += 1
    candidate = units * step
    if candidate > Fraction(high) or (candidate == Fraction(high) and high_strict):
        what = "integer" if kind == "integer" else "number"
        if multiple is not None:
            return contradiction(
                f"No {what} that is a multiple of {_decimal_key(multiple)} lies in the range "
                f"allowed by {lower[2]} and {high_key}.",
                "multipleOf",
            )
        return contradiction(
            f"No integer lies in the range allowed by {lower[2]} and {high_key}.", high_key
        )
    return None


def _tightest_bound(
    schema: dict[str, Any], version: str, inclusive_key: str, exclusive_key: str
) -> tuple[Decimal, bool, str] | None:
    """The strictest lower or upper bound as (value, is_exclusive, keyword), or None."""
    found: list[tuple[Decimal, bool, str]] = []
    value = _as_decimal(schema.get(inclusive_key))
    if value is not None:
        # In OpenAPI 3.0 a boolean exclusiveMinimum/Maximum makes the bound exclusive.
        exclusive = version.startswith("3.0.") and schema.get(exclusive_key) is True
        found.append((value, exclusive, exclusive_key if exclusive else inclusive_key))
    if not version.startswith("3.0."):
        value = _as_decimal(schema.get(exclusive_key))
        if value is not None:
            found.append((value, True, exclusive_key))
    if not found:
        return None
    lower = inclusive_key == "minimum"
    return max(found, key=lambda b: (b[0] if lower else -b[0], b[1]))


def _distinct_item_values(
    raw: Any, version: str, pointer: str, direction: str, count: int
) -> list[Any]:
    """Return `count` distinct valid values for an item schema, or [] if fewer exist.

    Candidates follow the _select_value order (const/enum, example, examples,
    default, then the existing fallbacks), are validated with _matches and
    de-duplicated with _equal. No new values are invented.
    """
    raw, pointer, _ = _follow_schema_reference(raw, pointer)
    schema = _check_schema(raw, version, pointer, direction, 0)
    if schema is True or schema is False:
        return []

    candidates: list[Any] = []
    if "const" in schema:
        candidates.append(schema["const"])
    elif "enum" in schema:
        candidates.extend(schema["enum"])
    if "example" in schema:
        candidates.append(schema["example"])
    candidates.extend(schema.get("examples", []))
    if "default" in schema:
        candidates.append(schema["default"])

    values: list[Any] = []

    def add(value: Any) -> None:
        if not any(_equal(value, known) for known in values):
            values.append(value)

    for value in candidates:
        try:
            valid = _matches(schema, value, version, direction, 0, pointer)
        except _UnsupportedOperation:
            valid = False
        if valid:
            add(value)
        if len(values) >= count or "const" in schema:
            break
    if len(values) < count and "const" not in schema and "enum" not in schema:
        for value in _fallback_values(schema, version, pointer, direction):
            if _matches(schema, value, version, direction, 0, pointer):
                add(value)
            if len(values) >= count:
                break
    return values if len(values) >= count else []


def _keyword_issue(raw: dict[str, Any], version: str, pointer: str) -> _UnsupportedOperation | None:
    """The first unsupported composition or keyword of one schema node, if any."""
    composition = _COMPOSITIONS.intersection(raw)
    if composition:
        key = sorted(composition)[0]
        return _UnsupportedOperation(
            "unsupported_schema_composition", f"Schema composition '{key}' is unsupported.", _child(pointer, key)
        )
    unsupported = sorted(
        key for key in raw if key not in _SCHEMA_KEYS and not key.startswith("x-")
    )
    if unsupported:
        key = unsupported[0]
        return _UnsupportedOperation(
            "unsupported_schema_keyword",
            f"Schema keyword '{key}' is outside the supported subset.",
            _child(pointer, key),
        )
    if "nullable" in raw and not version.startswith("3.0."):
        return _UnsupportedOperation(
            "unsupported_schema_keyword", "nullable is interpreted only for OpenAPI 3.0.",
            _child(pointer, "nullable")
        )
    return None


class _OmittedScanLimit(Exception):
    """The reference step limit of one omitted-schema scan was reached."""


def _omitted_schema_issues(
    raw: Any, version: str, pointer: str, direction: str
) -> tuple[list[_UnsupportedOperation], bool]:
    """Unsupported keywords in schemas that generated requests leave out.

    _check_schema looks only at required properties and at `items` when minItems is
    positive, so an unsupported keyword anywhere else would go unreported. This walks
    the remaining locations (optional properties, `items` without a required
    minimum and the `additionalProperties` schema) and reports each unsupported
    composition or keyword once, at its own pointer. It visits every schema location
    once, so a recursive or shared schema is neither repeated nor reported twice. It
    runs only for a schema that _check_schema accepted. An unusable reference or a
    nesting beyond the depth limit is left unreported here, as before.

    The scan does not use the expansion budget. Its own limit is
    _MAX_OMITTED_SCAN_REFERENCE_STEPS resolved references; each distinct reference is
    resolved once and the result, including a failure, is reused within the scan.
    Returns the issues found and whether the scan was incomplete because the limit
    was reached.
    """
    issues: list[_UnsupportedOperation] = []
    visited: set[tuple[str, bool]] = set()
    reported: set[tuple[str, str]] = set()
    resolved_references: dict[str, tuple[Any, str] | None] = {}
    steps = 0

    def count_step() -> None:
        nonlocal steps
        # Called when a reference target is found, before it is used: the target
        # that would be number N + 1 is refused, so at most N are ever processed.
        if steps >= _MAX_OMITTED_SCAN_REFERENCE_STEPS:
            raise _OmittedScanLimit
        steps += 1

    def resolve(node: Any, node_pointer: str) -> tuple[Any, str] | None:
        if not isinstance(node, dict):
            return None
        uri = _reference_uri(node)
        if uri is None:
            return node, node_pointer
        if any(
            key != "$ref"
            and key not in _SCHEMA_REFERENCE_ANNOTATIONS
            and not key.startswith("x-")
            for key in node
        ):
            return None
        if uri not in resolved_references:
            try:
                target, target_pointer, _ = _follow_schema_reference(
                    {"$ref": uri}, node_pointer, charge=False, on_hop=count_step
                )
                resolved_references[uri] = (target, target_pointer)
            except _UnsupportedOperation:
                resolved_references[uri] = None
        return resolved_references[uri]

    def visit(node: Any, node_pointer: str, depth: int, omitted: bool) -> None:
        if depth > _MAX_DEPTH:
            return
        resolved = resolve(node, node_pointer)
        if resolved is None:
            return
        target, target_pointer = resolved
        if not isinstance(target, dict) or (target_pointer, omitted) in visited:
            return
        visited.add((target_pointer, omitted))
        if omitted and (issue := _keyword_issue(target, version, target_pointer)) is not None:
            if (issue.code, issue.pointer) not in reported:
                reported.add((issue.code, issue.pointer))
                issues.append(issue)
        properties = target.get("properties")
        required = target.get("required")
        required_names = set(required) if isinstance(required, list) else set()
        if isinstance(properties, dict):
            for name in sorted(properties):
                child_pointer = _child(target_pointer, "properties", name)
                child = resolve(properties[name], child_pointer)
                if child is None:
                    continue  # an unusable reference is left unreported here
                if (
                    direction == "request"
                    and isinstance(child[0], dict)
                    and child[0].get("readOnly") is True
                ):
                    continue
                visit(properties[name], child_pointer, depth + 1, omitted or name not in required_names)
        if "items" in target:
            minimum = target.get("minItems", 0)
            visit(
                target["items"],
                _child(target_pointer, "items"),
                depth + 1,
                omitted or not (isinstance(minimum, int) and minimum > 0),
            )
        if isinstance(target.get("additionalProperties"), dict):
            visit(
                target["additionalProperties"],
                _child(target_pointer, "additionalProperties"),
                depth + 1,
                True,
            )

    try:
        visit(raw, pointer, 0, False)
    except _OmittedScanLimit:
        return issues, True
    return issues, False


def _check_schema(
    raw: Any,
    version: str,
    pointer: str,
    direction: str,
    depth: int,
    meter: _ValidationMeter | None = None,
) -> bool | dict[str, Any]:
    if meter is not None:
        meter.tick()
    if depth > _MAX_DEPTH:
        raise _UnsupportedOperation("schema_depth_limit", "Schema nesting is too deep.", pointer)
    if isinstance(raw, bool):
        if version.startswith("3.0."):
            raise _UnsupportedOperation(
                "unsupported_schema_form", "Boolean schemas are not supported by OpenAPI 3.0.", pointer
            )
        return raw
    if not isinstance(raw, dict):
        raise _UnsupportedOperation("unsupported_schema_form", "Schema must be an object or boolean.", pointer)
    if _reference_uri(raw):
        target, target_pointer, _ = _follow_schema_reference(raw, pointer)
        return _check_schema(target, version, target_pointer, direction, depth + 1, meter)
    if (keyword_issue := _keyword_issue(raw, version, pointer)) is not None:
        raise keyword_issue
    for key in ("nullable", "readOnly", "writeOnly", "uniqueItems"):
        if key in raw and not isinstance(raw[key], bool):
            raise _UnsupportedOperation(
                "unsupported_schema_form", f"Schema {key} must be boolean.", _child(pointer, key)
            )
    if "xml" in raw:
        _check_annotation_object(raw, "xml", _XML_FIELDS, (), _XML_URI_FIELDS, pointer)
        if "wrapped" in raw["xml"]:
            # `wrapped` takes effect only next to `type: array`; on any other schema,
            # including the schema of an array's items, it is not array-wrapper metadata.
            declared = _types(raw["type"], version, _child(pointer, "type")) if "type" in raw else ()
            if "array" not in declared:
                raise _UnsupportedOperation(
                    "unsupported_schema_form",
                    "Schema xml.wrapped applies only to an array schema.",
                    _child(pointer, "xml", "wrapped"),
                )
    if "externalDocs" in raw:
        _check_annotation_object(
            raw, "externalDocs", _EXTERNAL_DOCS_FIELDS, ("url",), _EXTERNAL_DOCS_URI_FIELDS, pointer
        )
    for key in ("minimum", "maximum", "multipleOf"):
        value = raw.get(key)
        if key in raw and (not isinstance(value, (int, float)) or isinstance(value, bool)):
            raise _UnsupportedOperation(
                "unsupported_schema_form", f"Schema {key} must be numeric.", _child(pointer, key)
            )
        if key == "multipleOf" and key in raw and value <= 0:
            raise _UnsupportedOperation(
                "unsupported_schema_form", "Schema multipleOf must be positive.", _child(pointer, key)
            )
    for key in ("minimum", "maximum", "multipleOf", "exclusiveMinimum", "exclusiveMaximum"):
        value = raw.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and abs(value) >= _INTEGER_LIMIT:
            raise _UnsupportedOperation(
                "numeric_value_too_large",
                f"Schema {key} has more than {_MAX_INTEGER_DIGITS} digits, which is above the "
                "supported size of a numeric keyword.",
                _child(pointer, key),
            )
    for key in ("minLength", "maxLength", "minItems", "maxItems"):
        if key in raw and not _bounded_int(raw[key]):
            raise _UnsupportedOperation(
                "unsupported_schema_form", f"Schema {key} must be a non-negative integer.", _child(pointer, key)
            )
    for key in ("exclusiveMinimum", "exclusiveMaximum"):
        if key not in raw:
            continue
        value = raw[key]
        valid = isinstance(value, bool) if version.startswith("3.0.") else (
            isinstance(value, (int, float)) and not isinstance(value, bool)
        )
        if not valid:
            raise _UnsupportedOperation(
                "unsupported_schema_form",
                f"Schema {key} has an invalid value for OpenAPI {version}.",
                _child(pointer, key),
            )
    if "type" in raw:
        _types(raw["type"], version, _child(pointer, "type"))
    if "pattern" in raw:
        _check_pattern(raw["pattern"], _child(pointer, "pattern"))
    if "format" in raw:
        _check_format(raw, version, pointer)
    for key in ("enum", "examples"):
        if key in raw and not isinstance(raw[key], list):
            raise _UnsupportedOperation("unsupported_schema_form", f"Schema {key} must be an array.", _child(pointer, key))
    if "additionalProperties" in raw and not isinstance(raw["additionalProperties"], (bool, dict)):
        raise _UnsupportedOperation(
            "unsupported_schema_form",
            "additionalProperties must be a boolean or a schema object.",
            _child(pointer, "additionalProperties"),
        )
    properties = raw.get("properties", {})
    required = raw.get("required", [])
    if not isinstance(properties, dict):
        raise _UnsupportedOperation("unsupported_schema_form", "properties must be an object.", _child(pointer, "properties"))
    if not isinstance(required, list) or any(not isinstance(name, str) for name in required):
        raise _UnsupportedOperation("unsupported_schema_form", "required must be an array of names.", _child(pointer, "required"))
    for name in sorted(set(required)):
        if name not in properties:
            # JSON Schema allows a required name without a sibling property schema.
            # It is present-but-unconstrained, so keep it in positive data and
            # report that no targeted omission case can be derived for it.
            continue
        child = properties[name]
        if _is_request_read_only(child, direction, _child(pointer, "properties", name)):
            continue
        _check_schema(child, version, _child(pointer, "properties", name), direction, depth + 1, meter)
    if "items" in raw and raw.get("minItems", 0) > 0:
        _check_schema(raw["items"], version, _child(pointer, "items"), direction, depth + 1, meter)
    return raw


def _uri_rule_holds(check: Callable[[str], bool], value: str) -> bool:
    """Run a URI check, once per distinct (check, string) in a generation run."""
    budget = _BUDGET.get()
    if budget is None:
        return check(value)
    key = (check, value)
    result = budget.uri_memo.get(key)
    if result is None:
        result = budget.uri_memo[key] = check(value)
    return result


def _check_annotation_object(
    raw: dict[str, Any],
    key: str,
    fields: dict[str, type],
    required: tuple[str, ...],
    uri_fields: dict[str, tuple[Callable[[str], bool], str]],
    pointer: str,
) -> None:
    """Validate the form of an annotation-only Schema Object field.

    The value must be an object whose fields are the known ones with the right
    JSON type, plus `x-` extensions, and it must carry every required field. A field
    named in `uri_fields` must also pass its URI syntax check.
    """
    key_pointer = _child(pointer, key)
    value = raw[key]
    if not isinstance(value, dict):
        raise _UnsupportedOperation(
            "unsupported_schema_form", f"Schema {key} must be an object.", key_pointer
        )
    for name in sorted(value):
        if name.startswith("x-"):
            continue
        field_pointer = _child(key_pointer, name)
        expected = fields.get(name)
        if expected is None:
            raise _UnsupportedOperation(
                "unsupported_schema_form",
                f"Schema {key} has the unsupported field '{name}'.",
                field_pointer,
            )
        if not isinstance(value[name], expected):
            kind = "boolean" if expected is bool else "string"
            raise _UnsupportedOperation(
                "unsupported_schema_form", f"Schema {key}.{name} must be a {kind}.", field_pointer
            )
        uri_rule = uri_fields.get(name)
        if uri_rule is not None and not _uri_rule_holds(uri_rule[0], value[name]):
            raise _UnsupportedOperation(
                "unsupported_schema_form",
                f"Schema {key}.{name} must be {uri_rule[1]}.",
                field_pointer,
            )
    for name in required:
        if name not in value:
            raise _UnsupportedOperation(
                "unsupported_schema_form", f"Schema {key} requires '{name}'.", key_pointer
            )


def _check_format(raw: dict[str, Any], version: str, pointer: str) -> None:
    """Validate a `format` keyword: a supported string format on its own type."""
    format_pointer = _child(pointer, "format")
    name = raw["format"]
    if not isinstance(name, str):
        raise _UnsupportedOperation(
            "unsupported_schema_form", "Schema format must be a string.", format_pointer
        )
    expected = _FORMAT_TYPES.get(name) or _ANNOTATION_FORMATS.get(name)
    if expected is None:
        raise _UnsupportedOperation(
            "unsupported_schema_keyword",
            "Schema keyword 'format' is outside the supported subset.",
            format_pointer,
        )
    declared = (
        next((item for item in _types(raw["type"], version, _child(pointer, "type")) if item != "null"), None)
        if "type" in raw
        else None
    )
    if declared != expected:
        raise _UnsupportedOperation(
            "unsupported_schema_form",
            f"Schema format '{name}' requires the {expected} type.",
            format_pointer,
        )


def _types(value: Any, version: str, pointer: str) -> tuple[str, ...]:
    if isinstance(value, str):
        values = (value,)
    elif isinstance(value, list) and version.startswith("3.1.") and all(isinstance(item, str) for item in value):
        values = tuple(value)
    else:
        raise _UnsupportedOperation("unsupported_schema_form", "Unsupported schema type declaration.", pointer)
    if not values or any(item not in _JSON_TYPES for item in values):
        raise _UnsupportedOperation("unsupported_schema_type", "Unsupported schema JSON type.", pointer)
    if version.startswith("3.0.") and "null" in values:
        raise _UnsupportedOperation(
            "unsupported_schema_type", "The null type is not supported by OpenAPI 3.0.", pointer
        )
    if sum(item != "null" for item in values) > 1:
        raise _UnsupportedOperation("unsupported_schema_type_union", "Only one non-null type is supported.", pointer)
    return values


def _is_primitive_schema(raw: Any, version: str, pointer: str) -> bool:
    if not isinstance(raw, dict) or "type" not in raw:
        return False
    return all(item in _PRIMITIVE_TYPES for item in _types(raw["type"], version, _child(pointer, "type")))


def _matches(
    schema: dict[str, Any],
    value: Any,
    version: str,
    direction: str,
    depth: int,
    pointer: str = "",
    meter: _ValidationMeter | None = None,
) -> bool:
    # The meter is always passed on positionally, as the last argument.
    if meter is not None:
        meter.tick()
    if depth > _MAX_DEPTH:
        return False
    if isinstance(value, float) and not math.isfinite(value):
        return False
    types = _types(schema["type"], version, "/type") if "type" in schema else ()
    if value is None:
        return not types or "null" in types or (version.startswith("3.0.") and schema.get("nullable") is True)
    base_type = next((item for item in types if item != "null"), None)
    if base_type and not _has_type(value, base_type):
        return False
    if types and base_type is None:
        # A schema whose only type is "null" admits no non-null value.
        return False
    if "const" in schema and not _equal(value, schema["const"]):
        return False
    if "enum" in schema and not any(_equal(value, item) for item in schema["enum"]):
        return False
    if "format" in schema and not _format_matches(schema["format"], value):
        return False

    if isinstance(value, str):
        if len(value) < schema.get("minLength", 0) or len(value) > schema.get("maxLength", math.inf):
            return False
        if "pattern" in schema and not _pattern_accepts(
            schema["pattern"], value, _child(pointer, "pattern") if pointer else None
        ):
            return False
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if not _number_matches(schema, value, version):
            return False
    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0) or len(value) > schema.get("maxItems", math.inf):
            return False
        if schema.get("uniqueItems") is True and any(
            _equal(value[i], value[j]) for i in range(len(value)) for j in range(i + 1, len(value))
        ):
            return False
        # An empty array has no item to check, so an unsupported `items` schema
        # must not reject it (_check_schema also skips `items` when minItems is 0).
        if "items" in schema and value:
            item_schema = _check_schema(schema["items"], version, "/items", direction, depth + 1, meter)
            for item in value:
                if item_schema is False or (isinstance(item_schema, dict) and not _matches(item_schema, item, version, direction, depth + 1, _child(pointer, "items"), meter)):
                    return False
    if isinstance(value, dict):
        properties = schema.get("properties", {})
        required = schema.get("required", [])
        for name in required:
            child = properties.get(name)
            if _is_request_read_only(child, direction, f"/properties/{name}"):
                continue
            if name not in value:
                return False
        additional = schema.get("additionalProperties", True)
        for name, child_value in value.items():
            if name not in properties:
                # Undeclared property: `additionalProperties` decides (absent means true).
                if additional is False:
                    return False
                if isinstance(additional, dict):
                    additional_pointer = _child(pointer, "additionalProperties")
                    try:
                        additional_schema = _check_schema(
                            additional, version, additional_pointer, direction, depth + 1, meter
                        )
                        if additional_schema is False or (
                            isinstance(additional_schema, dict)
                            and not _matches(
                                additional_schema, child_value, version, direction,
                                depth + 1, additional_pointer, meter,
                            )
                        ):
                            return False
                    except _UnsupportedOperation:
                        # An unusable additionalProperties schema rejects only this
                        # candidate. Budget exhaustion is a different exception and
                        # still propagates.
                        return False
                continue
            child = properties.get(name)
            if child is None:
                continue
            if _is_request_read_only(child, direction, f"/properties/{name}"):
                return False
            child_schema = _check_schema(child, version, f"/properties/{name}", direction, depth + 1, meter)
            if child_schema is False or (isinstance(child_schema, dict) and not _matches(child_schema, child_value, version, direction, depth + 1, _child(pointer, "properties", name), meter)):
                return False
    return True


# ---------------------------------------------------------------------------
# String `pattern` support.
#
# Only a small, deterministic regular-expression subset is supported. It is
# validated here and not by the Parser, which accepts anything Python's `re`
# can compile. Patterns are only used to check candidate values that already
# exist; no value is ever synthesized from a pattern.
# ---------------------------------------------------------------------------
_PATTERN_MAX_LENGTH = 128
_PATTERN_MAX_CANDIDATE_LENGTH = 128
_PATTERN_MAX_BOUND = 128
_PATTERN_MAX_VARIABLE_TERMS_ANCHORED = 2
_PATTERN_MAX_VARIABLE_TERMS_UNANCHORED = 1
_PATTERN_SYNTAX = "\\^$.*+?()[]{}|"
_PATTERN_ESCAPABLE = _PATTERN_SYNTAX + "/"
_PATTERN_CLASS_FORBIDDEN = "[]^-&|~"
_PATTERN_BRACE = re.compile(r"\{(0|[1-9][0-9]*)(,(0|[1-9][0-9]*)?)?\}")


class _PatternRejected(Exception):
    """Internal to the scanner: the pattern is outside the supported subset."""


def _pattern_printable(char: str) -> bool:
    return " " <= char <= "~"


@lru_cache(maxsize=256)
def _scan_pattern(pattern: str) -> tuple[str | None, str]:
    """Scan one pattern in a single pass.

    Returns ``(regex_source, "")`` for a supported pattern or ``(None, reason)``
    for an unsupported one. It is pure and never raises, so the bounded cache
    only affects speed, never results.
    """
    try:
        return _scan_pattern_source(pattern), ""
    except _PatternRejected as rejected:
        return None, str(rejected)


def _pattern_source(pattern: Any) -> tuple[str | None, str]:
    """Scan any value; anything but a string is rejected before the cache."""
    if type(pattern) is not str:
        return None, "the pattern is not a string"
    return _scan_pattern(pattern)


def _scan_pattern_source(pattern: str) -> str:
    length = len(pattern)
    if length > _PATTERN_MAX_LENGTH:
        raise _PatternRejected(f"the pattern is longer than {_PATTERN_MAX_LENGTH} characters")

    def at(index: int) -> str:
        # Bounds-safe lookahead: "" past the end. Callers always compare with
        # "" first because `"" in "*+?"` is True.
        return pattern[index] if 0 <= index < length else ""

    anchored = at(0) == "^"
    index = 1 if anchored else 0
    parts = ["\\A"] if anchored else []
    variable_terms = 0
    end_anchored = False
    while index < length:
        char = pattern[index]
        if char == "$":
            if index != length - 1:
                raise _PatternRejected("'$' is only supported at the end of the pattern")
            end_anchored = True
            break
        if char == "[":
            atom, index = _scan_pattern_class(pattern, index)
        elif char == "\\":
            escaped = at(index + 1)
            if escaped == "":
                raise _PatternRejected("the pattern ends with a dangling backslash")
            if escaped not in "dw" and escaped not in _PATTERN_ESCAPABLE:
                raise _PatternRejected("an unsupported escape sequence")
            atom = pattern[index:index + 2]
            index += 2
        elif _pattern_printable(char) and char not in _PATTERN_SYNTAX:
            atom = char
            index += 1
        else:
            raise _PatternRejected("an unsupported character or construct")

        quantifier = ""
        following = at(index)
        if following != "" and following in "*+?":
            quantifier = following
            index += 1
            variable_terms += 1
        elif following == "{":
            match = _PATTERN_BRACE.match(pattern, index)
            if match is None:
                raise _PatternRejected("a malformed or unsupported quantifier")
            low = int(match.group(1))
            if match.group(2) is None:
                high: int | None = low
            elif match.group(3) is None:
                high = None
            else:
                high = int(match.group(3))
            if low > _PATTERN_MAX_BOUND or (high is not None and high > _PATTERN_MAX_BOUND):
                raise _PatternRejected(
                    f"a quantifier bound is larger than {_PATTERN_MAX_BOUND}"
                )
            if high is not None and high < low:
                raise _PatternRejected("a quantifier range is reversed")
            if high is None or high > low:
                variable_terms += 1
            quantifier = match.group(0)
            index = match.end()
        following = at(index)
        if following != "" and following in "*+?{":
            raise _PatternRejected("stacked or lazy quantifiers are unsupported")
        parts.append(atom + quantifier)

    limit = (
        _PATTERN_MAX_VARIABLE_TERMS_ANCHORED
        if anchored
        else _PATTERN_MAX_VARIABLE_TERMS_UNANCHORED
    )
    if variable_terms > limit:
        raise _PatternRejected(
            f"more than {limit} variable-width term(s) in a "
            f"{'start-anchored' if anchored else 'non-anchored'} pattern"
        )
    if end_anchored:
        parts.append("\\Z")
    return "".join(parts)


def _scan_pattern_class(pattern: str, start: int) -> tuple[str, int]:
    """Scan the character class beginning at `start`; return it and its end."""
    length = len(pattern)

    def at(index: int) -> str:
        return pattern[index] if 0 <= index < length else ""

    def class_atom(index: int) -> tuple[str, int]:
        char = at(index)
        if char == "":
            raise _PatternRejected("an unterminated character class")
        if char == "\\":
            escaped = at(index + 1)
            if escaped == "":
                raise _PatternRejected("the pattern ends with a dangling backslash")
            if escaped in "dw":
                return "class", index + 2
            if escaped == "-":
                return "hyphen", index + 2
            if escaped in _PATTERN_ESCAPABLE:
                return escaped, index + 2
            raise _PatternRejected("an unsupported escape sequence")
        if char in _PATTERN_CLASS_FORBIDDEN or not _pattern_printable(char):
            raise _PatternRejected("an unsupported character in a character class")
        return char, index + 1

    index = start + 1
    items = 0
    if at(index) == "-":
        if at(index + 1) == "-":
            raise _PatternRejected("an unsupported hyphen in a character class")
        index += 1
        items += 1
    while True:
        char = at(index)
        if char == "":
            raise _PatternRejected("an unterminated character class")
        if char == "]":
            break
        if char == "-":
            if at(index + 1) == "]":
                items += 1
                index += 1
                break
            raise _PatternRejected("an unsupported hyphen in a character class")
        first, index = class_atom(index)
        if at(index) == "-" and at(index + 1) not in ("", "]"):
            last, index = class_atom(index + 1)
            if (
                first in ("class", "hyphen")
                or last in ("class", "hyphen")
                or ord(last) < ord(first)
            ):
                raise _PatternRejected("an invalid character range")
        items += 1
    if items == 0:
        raise _PatternRejected("an empty character class")
    return pattern[start:index + 1], index + 1


def _check_pattern(value: Any, pointer: str) -> None:
    if not isinstance(value, str):
        raise _UnsupportedOperation(
            "unsupported_schema_form", "Schema pattern must be a string.", pointer
        )
    source, reason = _scan_pattern(value)
    if source is None:
        raise _UnsupportedOperation(
            "unsupported_schema_keyword",
            f"Schema keyword 'pattern' is outside the supported subset: {reason}.",
            pointer,
        )


def _pattern_work(pattern: str, value: str) -> int:
    """Work estimate of one (pattern, candidate) evaluation.

    Deterministic: it depends only on the two lengths, never on timing or the
    environment. It is ``32 + ceil(m / 2)`` for compiling a pattern of ``m``
    characters, plus ``ceil((n + 1)**2 * (m + 32) / 512)`` for searching a
    candidate of ``n`` characters. The subset has no groups, alternation or
    nested quantifiers, so the backtracking cost grows about quadratically with
    ``n`` and linearly in the work done per attempt.

    The calibration is empirical. On CPython 3.13 on one development machine,
    the slowest patterns found took (a cold compile plus a failed search,
    median and 95th percentile of repeated runs) about 0.1 to 0.4 of the
    estimate, and no wider benchmark measurement was above about 0.65; the first
    call in a fresh process costs relatively more for very small pairs. Work
    units are deterministic accounting units of a nominal microsecond scale, not
    a conversion to execution time. These ratios are measurements, not a proven
    upper bound, and the work-unit budget is not a hard wall-clock guarantee:
    other Python versions, CPUs or loads can differ.
    Both lengths are already limited to 128 when this is called.
    """
    pattern_length = len(pattern)
    candidate_length = len(value)
    compile_work = 32 + (pattern_length + 1) // 2
    search_work = ((candidate_length + 1) ** 2 * (pattern_length + 32) + 511) // 512
    return compile_work + search_work


def _pattern_accepts(pattern: Any, value: str, pointer: str | None) -> bool:
    """Whether a string candidate satisfies a pattern; unsupported means no."""
    source, _ = _pattern_source(pattern)
    if source is None or len(value) > _PATTERN_MAX_CANDIDATE_LENGTH:
        return False
    budget = _BUDGET.get()
    if budget is None:
        return re.compile(source, re.ASCII).search(value) is not None
    key = (pattern, value)
    result = budget.pattern_memo.get(key)
    if result is None:
        # Charge before compiling, so a pair over the limit costs no compilation.
        budget.charge_pattern_evaluation(pointer, _pattern_work(pattern, value))
        result = re.compile(source, re.ASCII).search(value) is not None
        budget.pattern_memo[key] = result
    return result


def _format_matches(name: Any, value: Any) -> bool:
    """Check a non-null value against one supported format; others are annotations."""
    expected = _FORMAT_TYPES.get(name) if isinstance(name, str) else None
    if expected is None:
        return True
    if expected == "string":
        if not isinstance(value, str):
            return False
        if name == "date":
            return _valid_date(value)
        if name == "date-time":
            return _valid_date_time(value)
        if name == "uuid":
            return _UUID_PATTERN.fullmatch(value) is not None
        if name == "ipv4":
            return _valid_ipv4(value)
        return _valid_email(value)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    if name == "double":
        try:
            return math.isfinite(float(value))
        except OverflowError:
            return False
    if name == "float" and isinstance(value, float) and not math.isfinite(value):
        return False
    low, high = _FORMAT_RANGES[name]
    return low <= Decimal(value) <= high


def _valid_date(value: str) -> bool:
    match = _DATE_PATTERN.fullmatch(value)
    if match is None:
        return False
    try:
        date(*(int(part) for part in match.groups()))
    except ValueError:
        return False
    return True


def _valid_date_time(value: str) -> bool:
    match = _DATE_TIME_PATTERN.fullmatch(value)
    if match is None:
        return False
    year, month, day, hour, minute, second = (int(part) for part in match.groups()[:6])
    try:
        date(year, month, day)
    except ValueError:
        return False
    if hour > 23 or minute > 59 or second > 59:
        return False
    offset_hour, offset_minute = match.groups()[6:]
    return offset_hour is None or (int(offset_hour) <= 23 and int(offset_minute) <= 59)


def _valid_ipv4(value: str) -> bool:
    """A dotted-quad IPv4 address as accepted by `ipaddress.IPv4Address`.

    The value is only checked, never replaced. It must also equal the address's
    own canonical text, so the result does not depend on how a Python version
    treats leading zeros (`01.2.3.4`); IPv6, prefixes, scopes and anything that
    is not four decimal octets are rejected by the standard library.
    """
    try:
        return str(ipaddress.IPv4Address(value)) == value
    except ValueError:
        return False


def _valid_email(value: str) -> bool:
    local, separator, domain = value.partition("@")
    if not separator or "@" in domain:
        return False
    if _EMAIL_LOCAL_PATTERN.fullmatch(local) is None:
        return False
    if local.startswith(".") or local.endswith(".") or ".." in local:
        return False
    labels = domain.split(".")
    return len(labels) >= 2 and all(
        _EMAIL_LABEL_PATTERN.fullmatch(label) is not None for label in labels
    )


def _fallback_values(schema: dict[str, Any], version: str, pointer: str, direction: str) -> tuple[Any, ...]:
    types = _types(schema["type"], version, _child(pointer, "type")) if "type" in schema else ()
    kind = next((item for item in types if item != "null"), None)
    if kind is None:
        if "properties" in schema or "required" in schema:
            kind = "object"
        elif "items" in schema or "minItems" in schema:
            kind = "array"
        elif "minLength" in schema or "maxLength" in schema:
            kind = "string"
        elif any(k in schema for k in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf")):
            kind = "number"
    if kind == "string" and schema.get("format") in _FORMAT_FALLBACKS:
        return _FORMAT_FALLBACKS[schema["format"]]
    if kind == "string":
        minimum, maximum = schema.get("minLength", 0), schema.get("maxLength", 8)
        if not _bounded_int(minimum) or not _bounded_int(maximum) or minimum > maximum or minimum > _MAX_COLLECTION_SIZE:
            return ()
        preferred = "sentinel" if minimum <= 8 else "x" * minimum
        return (preferred[:maximum], "x" * minimum, "")
    if kind in {"integer", "number"}:
        candidates: list[int | float] = [0, 1, -1]
        for key in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"):
            bound = schema.get(key)
            if isinstance(bound, (int, float)) and not isinstance(bound, bool):
                candidates.extend((bound, bound - 1, bound + 1))
                if kind == "integer" and _is_finite_number(bound):
                    candidates.extend((math.floor(bound), math.ceil(bound)))
        multiple = schema.get("multipleOf")
        if isinstance(multiple, (int, float)) and not isinstance(multiple, bool) and multiple > 0:
            candidates.extend((multiple, -multiple, multiple * 2, -multiple * 2))
        if kind == "integer":
            if (
                isinstance(multiple, (int, float))
                and not isinstance(multiple, bool)
                and multiple > 0
                and _is_finite_number(multiple)
                and (multiple_decimal := _as_decimal(multiple)) is not None
            ):
                # Integer multiples of a reduced decimal p/q lie on the p-step
                # lattice. Include lattice points around each bound so the
                # fallback can find a valid value even when p itself is far
                # from the constrained interval.
                numerator, _ = multiple_decimal.as_integer_ratio()
                lattice_step = Decimal(abs(numerator))
                candidates.extend((int(lattice_step), -int(lattice_step)))
                for key in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"):
                    bound = _as_decimal(schema.get(key))
                    if bound is None:
                        continue
                    floor_units = _decimal_floor_units(bound, lattice_step)
                    ceil_units = _decimal_ceil_units(bound, lattice_step)
                    for units in sorted(
                        {
                            floor_units - 1,
                            floor_units,
                            floor_units + 1,
                            ceil_units - 1,
                            ceil_units,
                            ceil_units + 1,
                        }
                    ):
                        candidates.append(units * int(lattice_step))
            # An int is integral by definition. Converting it to float would
            # overflow for values beyond the float range.
            candidates = [
                int(value) for value in candidates if isinstance(value, int) or value.is_integer()
            ]
        return tuple(dict.fromkeys(candidates))
    if kind == "boolean":
        return (False, True)
    if kind == "null":
        return (None,)
    if kind == "array":
        minimum = schema.get("minItems", 0)
        maximum = schema.get("maxItems", max(minimum, 1))
        if not _bounded_int(minimum) or not _bounded_int(maximum) or minimum > maximum or minimum > _MAX_COLLECTION_SIZE:
            return ()
        if minimum == 0:
            return ([],)
        if "items" not in schema:
            return ()
        item_schema = _check_schema(schema["items"], version, _child(pointer, "items"), direction, 1)
        unique = minimum > 1 and schema.get("uniqueItems") is True
        if item_schema is True:
            if unique:
                return ()
            item = None
        elif item_schema is False:
            return ()
        elif unique:
            values = _distinct_item_values(
                item_schema, version, _child(pointer, "items"), direction, minimum
            )
            return (values,) if values else ()
        else:
            item, _ = _select_value(item_schema, version, [], _child(pointer, "items"), direction=direction)
        return ([item] * minimum,)
    if kind == "object":
        properties = schema.get("properties", {})
        value: dict[str, Any] = {}
        for name in sorted(set(schema.get("required", []))):
            if name not in properties:
                value[name] = None
                continue
            child = properties[name]
            if _is_request_read_only(child, direction, _child(pointer, "properties", name)):
                continue
            child_value, _ = _select_value(
                child, version, [], _child(pointer, "properties", name), direction=direction
            )
            value[name] = child_value
        return (value,)
    return (None, {}, [], False, 0, "")


def _is_finite_number(value: int | float) -> bool:
    # math.isfinite converts an int to float, which overflows for huge ints.
    return isinstance(value, int) or math.isfinite(value)


def _number_matches(schema: dict[str, Any], value: int | float, version: str) -> bool:
    if isinstance(value, bool):
        return False
    low, high = schema.get("minimum"), schema.get("maximum")
    ex_low, ex_high = schema.get("exclusiveMinimum"), schema.get("exclusiveMaximum")
    if isinstance(low, (int, float)) and (value < low or (version.startswith("3.0.") and ex_low is True and value == low)):
        return False
    if isinstance(high, (int, float)) and (value > high or (version.startswith("3.0.") and ex_high is True and value == high)):
        return False
    if not version.startswith("3.0."):
        if isinstance(ex_low, (int, float)) and not isinstance(ex_low, bool) and value <= ex_low:
            return False
        if isinstance(ex_high, (int, float)) and not isinstance(ex_high, bool) and value >= ex_high:
            return False
    multiple = schema.get("multipleOf")
    if multiple is not None:
        try:
            # Exact rational arithmetic: Decimal's remainder is limited by the
            # context precision and fails for large quotients.
            if not _decimal_is_multiple(Decimal(str(value)), Decimal(str(multiple))):
                return False
        except (InvalidOperation, OverflowError, ValueError):
            return False
    return True


def _has_type(value: Any, expected: str) -> bool:
    return {
        "string": lambda: isinstance(value, str),
        "integer": lambda: isinstance(value, int) and not isinstance(value, bool),
        "number": lambda: isinstance(value, (int, float)) and not isinstance(value, bool),
        "boolean": lambda: isinstance(value, bool),
        "object": lambda: isinstance(value, dict),
        "array": lambda: isinstance(value, list),
        "null": lambda: value is None,
    }[expected]()


def _equal(left: Any, right: Any) -> bool:
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return left == right
    if type(left) is not type(right):
        return False
    if isinstance(left, list):
        return len(left) == len(right) and all(_equal(a, b) for a, b in zip(left, right))
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(_equal(left[key], right[key]) for key in left)
    return left == right


def _integer_text(value: int) -> str:
    """Text of an integer for a message, without exceeding CPython's conversion limit."""
    if abs(value) >= _INTEGER_LIMIT:
        return f"a number with more than {_MAX_INTEGER_DIGITS} digits"
    return str(value)


def _bounded_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _check_path_placeholders(path: str, names: set[str], pointer: str) -> None:
    placeholders = _path_placeholders(path)
    if placeholders is None:
        raise _UnsupportedOperation("invalid_path_template", "Path template braces are malformed.", pointer)
    missing = sorted(set(placeholders) - names)
    if missing:
        raise _UnsupportedOperation(
            "missing_path_parameter",
            "Path placeholders have no generated required parameter: " + ", ".join(missing) + ".",
            pointer,
        )


def _path_placeholders(path: str) -> tuple[str, ...] | None:
    result: list[str] = []
    index = 0
    while index < len(path):
        opening = path.find("{", index)
        closing_before = path.find("}", index)
        if closing_before >= 0 and (opening < 0 or closing_before < opening):
            return None
        if opening < 0:
            break
        closing = path.find("}", opening + 1)
        if closing < 0 or "{" in path[opening + 1 : closing] or closing == opening + 1:
            return None
        result.append(path[opening + 1 : closing])
        index = closing + 1
    return tuple(result)


def _is_primitive_schema(raw: Any, version: str, pointer: str) -> bool:
    if not isinstance(raw, dict) or "type" not in raw:
        return False
    return all(
        item in _PRIMITIVE_TYPES
        for item in _types(raw["type"], version, _child(pointer, "type"))
    )


def _reference_uri(raw: Any) -> str | None:
    return raw.get("$ref") if isinstance(raw, dict) and isinstance(raw.get("$ref"), str) else None


def _endpoint_pointer(endpoint: Endpoint) -> str:
    return _pointer("paths", endpoint.path, endpoint.method)


def _pointer(*parts: str) -> str:
    return "/" + "/".join(part.replace("~", "~0").replace("/", "~1") for part in parts)


def _child(base: str, *parts: str) -> str:
    return base.rstrip("/") + _pointer(*parts)
