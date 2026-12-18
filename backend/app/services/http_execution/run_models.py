"""Result models of executing a whole generated suite.

A case ends in exactly one of two ways: its request could not be prepared (a
`PreparationFailure`), or it was prepared and sent (an `ExecutionResult`, which holds either
a response or a transport failure). The suite result lists one `CaseRunResult` per generated
case, in suite order. The list position (`index`) is the only identity of a case in a run:
`case_id` is not unique and is never used as a key.

No message, exception, request value, URL or credential is stored in a `PreparationFailure`,
because preparation error messages can contain request values. No PASS/FAIL, timestamp, run
id, count or configuration is stored here. Unexpected Python exceptions are not modelled; they
stay visible to the caller.
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import ConfigDict, Field, field_validator, model_validator

from app.services.http_execution.authentication import AUTHENTICATION_FAILURE_CODES
from app.services.http_execution.models import ExecutionResult
from app.services.openapi.models import Model
from app.services.test_generation.models import GeneratedTestCase

# The code of a case whose (path, method) has no endpoint in the API model.
ENDPOINT_NOT_FOUND_CODE = "endpoint_not_found"

_CODE = re.compile(r"[a-z][a-z0-9_]*")

PreparationFailureSource = Literal["endpoint_lookup", "parameter_resolution", "request_preparation", "authentication"]


class PreparationFailure(Model):
    """Why the request of one case could not be prepared, as stable codes only.

    `source` says which step failed. `code` is the stable code of that step: the code of the
    parameter resolution error, the code of the request preparation error, or
    `ENDPOINT_NOT_FOUND_CODE` when no endpoint matches the case, or one of the `authentication_*`
    codes when the source is `authentication` (no request is sent in that case). `location` and
    `name` are the parameter location and the parameter or header name when the failure belongs
    to one (for an authentication failure: the scheme name, or for a conflict the header, query
    or cookie name), never a value. `resolver_code` is the resolver's code when preparation failed because of it; it is allowed only
    when `source` is `request_preparation`.
    """

    # A rejected value is kept out of the rendered validation error text (not out of errors()).
    model_config = ConfigDict(hide_input_in_errors=True)

    source: PreparationFailureSource
    code: str
    location: str | None = None
    name: str | None = None
    resolver_code: str | None = None

    @field_validator("code", "resolver_code")
    @classmethod
    def _stable_code(cls, value: str | None) -> str | None:
        if value is not None and _CODE.fullmatch(value) is None:
            raise ValueError("a code must be a stable lower-case identifier")
        return value

    @model_validator(mode="after")
    def _endpoint_lookup_code(self) -> PreparationFailure:
        if self.source == "endpoint_lookup" and self.code != ENDPOINT_NOT_FOUND_CODE:
            raise ValueError("an endpoint lookup failure has the endpoint_not_found code")
        if self.resolver_code is not None and self.source != "request_preparation":
            raise ValueError("resolver_code is allowed only for a request_preparation failure")
        if self.source == "authentication" and self.code not in AUTHENTICATION_FAILURE_CODES:
            raise ValueError("an authentication failure has an authentication_* code")
        return self


class CaseRunResult(Model):
    """The outcome of one generated case: a preparation failure or an execution result.

    `case` is the original GeneratedTestCase instance (not a copy). When `execution` is set, its
    prepared case must be that same object.
    """

    index: int = Field(ge=0)
    case: GeneratedTestCase
    preparation_failure: PreparationFailure | None = None
    execution: ExecutionResult | None = None

    @model_validator(mode="after")
    def _one_outcome_for_this_case(self) -> CaseRunResult:
        if (self.preparation_failure is None) == (self.execution is None):
            raise ValueError("exactly one of preparation_failure and execution is required")
        if self.execution is not None and self.execution.prepared.case is not self.case:
            raise ValueError("the executed case must be the same object as the case")
        return self


class SuiteRunResult(Model):
    """The ordered results of running one generated suite against one base URL."""

    api_title: str
    api_version: str
    openapi_version: str
    base_url: str
    results: tuple[CaseRunResult, ...]

    @model_validator(mode="after")
    def _results_follow_suite_order(self) -> SuiteRunResult:
        for position, result in enumerate(self.results):
            if result.index != position:
                raise ValueError("results must be in suite order with index equal to position")
        return self
