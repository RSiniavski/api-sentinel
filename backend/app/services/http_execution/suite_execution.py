"""Sequential execution of a generated test suite.

`execute_suite` runs every case of a GeneratedTestSuite, one after the other, in suite order:

1. The endpoint of a case is looked up by the exact tuple `(case.path, case.method)`. Neither the
   path template nor the method casing is normalized. A case without an endpoint becomes a
   `PreparationFailure` with source `endpoint_lookup`.
2. The parameter serialization of an endpoint is resolved when a case first needs it, and the
   outcome (the result or the ParameterResolutionError) is reused for every later case of that
   endpoint. So the resolver runs at most once per endpoint.
3. `prepare_case` builds the request. A RequestPreparationError becomes a `PreparationFailure`
   with source `request_preparation`.
4. `execute_prepared_case` sends the request. Its ExecutionResult, including a transport
   failure, is kept unchanged.

A preparation failure holds only stable codes, never an exception message or a request value.
Only ParameterResolutionError and RequestPreparationError are converted. Any other exception
(a programming error, a TypeError, a ValidationError) propagates and no partial result is
returned; requests that were already sent stay sent.

The runner sends each request exactly as prepared, for every HTTP method, with no retries, no
concurrency, no rate limit, and no overall timeout or cancellation. It does not validate
responses or decide PASS/FAIL. The caller is responsible for choosing the target
deliberately: SSRF protection and target authorization are NOT implemented here and are
required before execution is exposed through an API or UI.
"""

from __future__ import annotations

from app.services.http_execution.authentication import (
    AuthenticationCredentials,
    AuthenticationFailure,
    apply_authentication,
    resolve_authentication,
    validate_credentials,
)
from app.services.http_execution.config import ExecutionConfig
from app.services.http_execution.executor import execute_prepared_case
from app.services.http_execution.run_models import (
    ENDPOINT_NOT_FOUND_CODE,
    CaseRunResult,
    PreparationFailure,
    SuiteRunResult,
)
from app.services.openapi.models import ApiModel, Endpoint
from app.services.openapi.parameter_serialization import (
    EndpointParameterSerialization,
    ParameterResolutionError,
    resolve_parameter_serialization,
)
from app.services.request_preparation import RequestPreparationError, prepare_case
from app.services.test_generation.models import GeneratedTestCase, GeneratedTestSuite

MAX_SUITE_CASES = 50_000

_EndpointKey = tuple[str, str]


def execute_suite(
    suite: GeneratedTestSuite,
    api: ApiModel,
    base_url: str,
    config: ExecutionConfig | None = None,
    credentials: AuthenticationCredentials | None = None,
) -> SuiteRunResult:
    """Run every case of `suite` against `base_url`, in order, and report each outcome.

    Raises TypeError for an argument of the wrong type, and ValueError for a suite of more than
    50,000 cases or an `api` that declares the same (path, method) twice; both happen before
    any request is prepared or sent. `config` is passed unchanged to every request. The
    result holds one CaseRunResult per case, with `index` equal to its position and `case` the
    original object.

    `credentials` are applied as described in `authentication.py`; they are separate from
    `config`. A structurally invalid `credentials` raises before anything is prepared or sent
    (TypeError for a wrong type, CredentialConfigurationError otherwise). Whether the credentials
    fit the security of a case is decided per case: an authentication failure is a
    `PreparationFailure` with source `authentication`, nothing is sent for that case, and the
    other cases still run.
    """
    if not isinstance(suite, GeneratedTestSuite):
        raise TypeError("suite must be a GeneratedTestSuite")
    if not isinstance(api, ApiModel):
        raise TypeError("api must be an ApiModel")
    if not isinstance(base_url, str):
        raise TypeError("base_url must be a str")
    if config is not None and not isinstance(config, ExecutionConfig):
        raise TypeError("config must be an ExecutionConfig")
    if credentials is not None:
        validate_credentials(credentials)
    if len(suite.cases) > MAX_SUITE_CASES:
        raise ValueError(f"a suite run is limited to {MAX_SUITE_CASES} cases")
    endpoints = _endpoint_index(api)

    resolved: dict[_EndpointKey, EndpointParameterSerialization | PreparationFailure] = {}
    results: list[CaseRunResult] = []
    for index, case in enumerate(suite.cases):
        results.append(_run_case(index, case, api, endpoints, resolved, base_url, config, credentials))
    return SuiteRunResult(
        api_title=suite.api_title,
        api_version=suite.api_version,
        openapi_version=suite.openapi_version,
        base_url=base_url,
        results=tuple(results),
    )


def _endpoint_index(api: ApiModel) -> dict[_EndpointKey, Endpoint]:
    index: dict[_EndpointKey, Endpoint] = {}
    for endpoint in api.endpoints:
        key = (endpoint.path, endpoint.method)
        if key in index:
            raise ValueError("the api declares the same endpoint (path and method) more than once")
        index[key] = endpoint
    return index


def _run_case(
    index: int,
    case: GeneratedTestCase,
    api: ApiModel,
    endpoints: dict[_EndpointKey, Endpoint],
    resolved: dict[_EndpointKey, EndpointParameterSerialization | PreparationFailure],
    base_url: str,
    config: ExecutionConfig | None,
    credentials: AuthenticationCredentials | None = None,
) -> CaseRunResult:
    key = (case.path, case.method)
    endpoint = endpoints.get(key)
    if endpoint is None:
        failure = PreparationFailure(source="endpoint_lookup", code=ENDPOINT_NOT_FOUND_CODE)
        return CaseRunResult(index=index, case=case, preparation_failure=failure)

    if key not in resolved:
        try:
            resolved[key] = resolve_parameter_serialization(api, endpoint)
        except ParameterResolutionError as error:
            resolved[key] = PreparationFailure(source="parameter_resolution", code=error.code)
    serialization = resolved[key]
    if isinstance(serialization, PreparationFailure):
        return CaseRunResult(index=index, case=case, preparation_failure=serialization)

    try:
        prepared = prepare_case(case, serialization, base_url)
    except RequestPreparationError as error:
        failure = PreparationFailure(
            source="request_preparation",
            code=error.code,
            location=error.location,
            name=error.name,
            resolver_code=error.resolver_code,
        )
        return CaseRunResult(index=index, case=case, preparation_failure=failure)

    selection = resolve_authentication(case.security, api.components.security_schemes, credentials)
    if selection is None:
        # No authentication is involved: the call is exactly the one made before authentication existed.
        return CaseRunResult(index=index, case=case, execution=execute_prepared_case(prepared, config))
    wire = apply_authentication(prepared.request, selection) if not isinstance(selection, AuthenticationFailure) else selection
    if isinstance(wire, AuthenticationFailure):
        failure = PreparationFailure(source="authentication", code=wire.code, location=wire.location, name=wire.name)
        return CaseRunResult(index=index, case=case, preparation_failure=failure)
    return CaseRunResult(index=index, case=case, execution=execute_prepared_case(prepared, config, authentication=wire))
