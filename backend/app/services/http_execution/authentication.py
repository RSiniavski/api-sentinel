"""Authentication for the executor: credentials, resolution against OpenAPI security, wire data.

Flow (see `suite_execution._run_case`): `prepare_case` -> `resolve_authentication` ->
`apply_authentication` -> `execute_prepared_case(..., authentication=wire)`.

* Credentials are supplied by the caller at execution time as `AuthenticationCredentials`, keyed
  by the name of an OpenAPI security scheme. They are never part of `ExecutionConfig`, the API
  model, a generated case, a `PreparedCase`, a diagnostic or a result. Secret values are
  `SecretStr`: `repr`, `str` and JSON serialization are masked.
* `resolve_authentication` uses `GeneratedTestCase.security`, which already is the effective
  security of the operation (inheritance and explicit disablement were applied by the Generator),
  and the scheme definitions of the API model. It never reads credentials from, or writes them
  to, any of those models.
* `apply_authentication` checks conflicts with the prepared request and builds
  `WireAuthentication`: the only object that carries secret values to the executor. Its `plan`
  is the non-secret record that is stored in `ExecutionResult.authentication`.

Selection of an alternative (OpenAPI: alternatives are OR, schemes inside one are AND):

1. A supplied credential that is invalid for a supported scheme of any non-anonymous alternative
   fails the case (`authentication_credentials_invalid`). It is never skipped in favour of
   another alternative.
2. Otherwise the first alternative, in declared order, whose every scheme is supported and has a
   valid credential is selected. An AND is applied completely or not at all.
3. Otherwise an anonymous alternative (an empty requirement object) is used, if one is declared.
4. Otherwise the case fails and nothing is sent. With a single alternative the failure names the
   first scheme with a problem (unsupported or missing credentials); with several it is
   `authentication_no_usable_alternative`.

No alternative is ever tried after an HTTP response, and no credential is converted to another
kind. Supported: apiKey in header, query or cookie; http bearer; http basic (UTF-8). Everything
else (oauth2, openIdConnect, mutualTLS, other http schemes, undeclared or unresolvable scheme
names, apiKey locations or header names that cannot be used) is `authentication_scheme_unsupported`.

Credentials for scheme names that no case references are ignored and never sent.
"""

from __future__ import annotations

import base64
from collections.abc import Callable
from typing import Annotated, Any, Literal, Self, TypeVar
from urllib.parse import unquote, urlsplit

from pydantic import ConfigDict, Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_core import PydanticCustomError

from app.services.openapi.models import LocalReference, Model, SecurityRequirement, SecurityScheme
from app.services.request_preparation.header_cookie_preparation import (
    _COOKIE_VALUE,
    _MANAGED_HEADERS,
    _TOKEN,
    _TRANSPORT_HEADERS,
)
from app.services.request_preparation.models import PreparedRequest

AUTHENTICATION_FAILURE_CODES = (
    "authentication_credentials_missing",
    "authentication_credentials_invalid",
    "authentication_scheme_unsupported",
    "authentication_no_usable_alternative",
    "authentication_conflict",
)
AuthenticationFailureCode = Literal[
    "authentication_credentials_missing",
    "authentication_credentials_invalid",
    "authentication_scheme_unsupported",
    "authentication_no_usable_alternative",
    "authentication_conflict",
]
MechanismKind = Literal["api_key", "bearer", "basic"]
MechanismLocation = Literal["header", "query", "cookie"]

_T = TypeVar("_T")
_SCHEME_REFERENCE_PREFIX = "#/components/securitySchemes/"
_AUTHORIZATION = "Authorization"


class CredentialConfigurationError(ValueError):
    """A run-level, structural error in the supplied credentials.

    The message lists only the field path and the error type of each problem, never a value.
    The validation error that caused it is not kept (neither as cause nor as context), because
    pydantic keeps the rejected input in it.
    """


# Credential models ---------------------------------------------------------------------------


_NESTED_PREFIX = "Value error, Invalid credential configuration ("


def _describe(error: ValidationError) -> str:
    """Field paths and error types only. A nested credential error is reported with its own types."""
    parts = []
    for item in error.errors(include_input=False, include_url=False, include_context=False):
        path = ".".join(str(part) for part in item["loc"])
        message = item["msg"]
        if item["type"] == "value_error" and message.startswith(_NESTED_PREFIX) and message.endswith(")."):
            # The message of a nested CredentialConfigurationError: it holds paths and types only.
            for inner in message[len(_NESTED_PREFIX) : -2].split("; "):
                parts.append(f"{path}.{inner}" if path else inner)
            continue
        parts.append(f"{path or 'credentials'}: {item['type']}")
    return "Invalid credential configuration (" + "; ".join(parts) + ")."


def _guarded(call: Callable[[], _T]) -> _T:
    """Run a validation; turn a pydantic error (it holds the rejected input) into a safe one."""
    message: str | None = None
    try:
        return call()
    except ValidationError as error:
        message = _describe(error)
    # Raised outside the except block, so the validation error is not attached as context.
    raise CredentialConfigurationError(message)


def _has_control(value: str) -> bool:
    return any(ord(char) < 0x20 or 0x7F <= ord(char) <= 0x9F for char in value)


def _check_secret(secret: SecretStr, *, required: bool = True) -> SecretStr:
    value = secret.get_secret_value()
    if required and not value:
        raise PydanticCustomError("secret_empty", "A required credential value is empty.")
    if _has_control(value):
        raise PydanticCustomError("secret_control_character", "A credential value has a control character.")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise PydanticCustomError("secret_not_utf8", "A credential value cannot be encoded as UTF-8.") from None
    return secret


class _CredentialModel(Model):
    """Base of the credential models: every public validation path hides the rejected input."""

    model_config = ConfigDict(hide_input_in_errors=True)

    def __init__(self, /, **data: Any) -> None:
        _guarded(lambda: super(_CredentialModel, self).__init__(**data))

    @classmethod
    def model_validate(cls, *args: Any, **kwargs: Any) -> Self:
        return _guarded(lambda: super(_CredentialModel, cls).model_validate(*args, **kwargs))

    @classmethod
    def model_validate_json(cls, *args: Any, **kwargs: Any) -> Self:
        return _guarded(lambda: super(_CredentialModel, cls).model_validate_json(*args, **kwargs))

    @classmethod
    def model_validate_strings(cls, *args: Any, **kwargs: Any) -> Self:
        return _guarded(lambda: super(_CredentialModel, cls).model_validate_strings(*args, **kwargs))


class ApiKeyCredential(_CredentialModel):
    """The value of an `apiKey` security scheme. Its location comes from the scheme."""

    kind: Literal["api_key"] = "api_key"
    value: SecretStr

    @field_validator("value")
    @classmethod
    def _value(cls, value: SecretStr) -> SecretStr:
        return _check_secret(value)


class BearerCredential(_CredentialModel):
    """The token of an `http` `bearer` security scheme."""

    kind: Literal["bearer"] = "bearer"
    token: SecretStr

    @field_validator("token")
    @classmethod
    def _token(cls, value: SecretStr) -> SecretStr:
        _check_secret(value)
        text = value.get_secret_value()
        if text[0] in " \t" or text[-1] in " \t":
            raise PydanticCustomError("secret_whitespace", "A bearer token starts or ends with whitespace.")
        return value


class BasicCredential(_CredentialModel):
    """The user name and password of an `http` `basic` security scheme.

    The user name must not be empty and must not contain a colon. The password may be empty.
    """

    kind: Literal["basic"] = "basic"
    username: SecretStr
    password: SecretStr

    @field_validator("username")
    @classmethod
    def _username(cls, value: SecretStr) -> SecretStr:
        _check_secret(value)
        if ":" in value.get_secret_value():
            raise PydanticCustomError("basic_username_colon", "A basic user name must not contain a colon.")
        return value

    @field_validator("password")
    @classmethod
    def _password(cls, value: SecretStr) -> SecretStr:
        return _check_secret(value, required=False)


SchemeCredential = Annotated[ApiKeyCredential | BearerCredential | BasicCredential, Field(discriminator="kind")]


class NamedCredential(_CredentialModel):
    """A credential for the security scheme `scheme_name` (a key of `components.securitySchemes`)."""

    scheme_name: str
    credential: SchemeCredential

    @field_validator("scheme_name")
    @classmethod
    def _scheme_name(cls, value: str) -> str:
        if not value:
            raise PydanticCustomError("scheme_name_empty", "A scheme name must not be empty.")
        return value


class AuthenticationCredentials(_CredentialModel):
    """All credentials of a run, with unique scheme names. Immutable."""

    credentials: tuple[NamedCredential, ...] = ()

    @model_validator(mode="after")
    def _unique_names(self) -> AuthenticationCredentials:
        names = [item.scheme_name for item in self.credentials]
        if len(set(names)) != len(names):
            raise PydanticCustomError("duplicate_scheme_name", "A scheme name appears more than once.")
        return self


def validate_credentials(credentials: AuthenticationCredentials) -> None:
    """Run-level check of an existing object (it catches an instance made by `model_construct`).

    Raises TypeError for a wrong type and CredentialConfigurationError for a structural problem.
    """
    if not isinstance(credentials, AuthenticationCredentials):
        raise TypeError("credentials must be an AuthenticationCredentials")
    AuthenticationCredentials.model_validate(credentials.model_dump())


# Results of resolution ----------------------------------------------------------------------


class AppliedScheme(Model):
    """One applied scheme, without any value. `name` is the header, query or cookie name."""

    scheme_name: str
    kind: MechanismKind
    location: MechanismLocation
    name: str


class AuthenticationPlan(Model):
    """What was applied to a request, without credential values.

    `alternative_index` is the position of the selected requirement object, or None when the
    request is anonymous (an empty requirement object was chosen). `applied` lists the applied
    schemes in the order they were applied.
    """

    alternative_index: int | None = Field(default=None, ge=0)
    applied: tuple[AppliedScheme, ...] = ()


class AuthenticationFailure(Model):
    """Why authentication could not be resolved. A code and at most a spec-controlled name.

    `name` is the scheme name, or for a conflict the header, query or cookie name; `location` is
    set only for a conflict. Never a credential value.
    """

    code: AuthenticationFailureCode
    location: MechanismLocation | None = None
    name: str | None = None


class SelectedScheme(Model):
    """A scheme chosen for a request, with its credential (secret-bearing, internal)."""

    scheme_name: str
    kind: MechanismKind
    location: MechanismLocation
    name: str
    credential: SchemeCredential


class AuthenticationSelection(Model):
    """The selected alternative (secret-bearing, internal). No schemes means anonymous."""

    alternative_index: int | None = Field(default=None, ge=0)
    schemes: tuple[SelectedScheme, ...] = ()


class WireAuthentication(Model):
    """The values the executor adds to the outgoing request. Never stored in a result."""

    headers: tuple[tuple[str, SecretStr], ...] = ()
    query: tuple[tuple[str, SecretStr], ...] = ()
    cookies: tuple[tuple[str, SecretStr], ...] = ()
    plan: AuthenticationPlan = AuthenticationPlan()


# Resolution ---------------------------------------------------------------------------------


def resolve_authentication(
    requirements: tuple[SecurityRequirement, ...] | None,
    schemes: dict[str, SecurityScheme | LocalReference],
    credentials: AuthenticationCredentials | None,
) -> AuthenticationSelection | AuthenticationFailure | None:
    """Choose the alternative to apply, or the failure; None when no authentication is involved.

    `requirements` is `GeneratedTestCase.security`: None and an empty tuple both mean that the
    operation requires no authentication (they stay distinct in the case, not here), so nothing
    is applied and None is returned. Nothing passed in is modified.
    """
    if not requirements:
        return None
    supplied = {item.scheme_name: item.credential for item in credentials.credentials} if credentials else {}

    anonymous = False
    chosen: AuthenticationSelection | None = None
    problems: list[AuthenticationFailure | None] = []  # per alternative, its first problem
    for index, requirement in enumerate(requirements):
        if not requirement.schemes:
            anonymous = True
            problems.append(None)
            continue
        selected: list[SelectedScheme] = []
        first_problem: AuthenticationFailure | None = None
        for name in sorted(requirement.schemes):
            outcome = _evaluate_scheme(name, schemes, supplied.get(name))
            if isinstance(outcome, SelectedScheme):
                selected.append(outcome)
                continue
            if outcome.code == "authentication_credentials_invalid":
                return outcome  # fail closed: never skipped in favour of another alternative
            if first_problem is None:
                first_problem = outcome
        if first_problem is None and chosen is None:
            chosen = AuthenticationSelection(alternative_index=index, schemes=tuple(selected))
        problems.append(first_problem)

    if chosen is not None:
        return chosen
    if anonymous:
        return AuthenticationSelection(alternative_index=None, schemes=())
    if len(requirements) == 1:
        problem = problems[0]
        assert problem is not None
        return problem
    return AuthenticationFailure(code="authentication_no_usable_alternative")


def _evaluate_scheme(
    name: str, schemes: dict[str, SecurityScheme | LocalReference], credential: SchemeCredential | None
) -> SelectedScheme | AuthenticationFailure:
    unsupported = AuthenticationFailure(code="authentication_scheme_unsupported", name=name)
    scheme = _resolve_scheme(name, schemes)
    mechanism = _mechanism(scheme) if scheme is not None else None
    if mechanism is None:
        return unsupported
    kind, location, wire_name = mechanism
    if credential is None:
        return AuthenticationFailure(code="authentication_credentials_missing", name=name)
    invalid = AuthenticationFailure(code="authentication_credentials_invalid", name=name)
    if credential.kind != kind or not _valid_for_location(credential, kind, location):
        return invalid
    return SelectedScheme(scheme_name=name, kind=kind, location=location, name=wire_name, credential=credential)


def _resolve_scheme(name: str, schemes: dict[str, SecurityScheme | LocalReference]) -> SecurityScheme | None:
    """The scheme named `name`, following local alias references; None when it cannot be resolved."""
    current = schemes.get(name)
    followed: set[str] = set()
    while isinstance(current, LocalReference):
        uri = current.uri
        segment = uri[len(_SCHEME_REFERENCE_PREFIX) :]
        if uri in followed or not uri.startswith(_SCHEME_REFERENCE_PREFIX) or not segment or "/" in segment:
            return None
        followed.add(uri)
        current = schemes.get(unquote(segment).replace("~1", "/").replace("~0", "~"))
    return current if isinstance(current, SecurityScheme) else None


def _mechanism(scheme: SecurityScheme) -> tuple[MechanismKind, MechanismLocation, str] | None:
    """(kind, location, wire name) of a supported scheme, else None."""
    if scheme.type == "http":
        http_scheme = (scheme.scheme or "").lower()
        if http_scheme == "bearer":
            return "bearer", "header", _AUTHORIZATION
        if http_scheme == "basic":
            return "basic", "header", _AUTHORIZATION
        return None
    if scheme.type != "apiKey" or not scheme.name or scheme.location is None:
        return None
    if scheme.location == "header":
        folded = scheme.name.lower()
        if not _TOKEN.fullmatch(scheme.name) or folded in _TRANSPORT_HEADERS:
            return None
        if folded in _MANAGED_HEADERS and folded != "authorization":
            return None
        return "api_key", "header", scheme.name
    if scheme.location == "cookie":
        return ("api_key", "cookie", scheme.name) if _TOKEN.fullmatch(scheme.name) else None
    return "api_key", "query", scheme.name


def _valid_for_location(credential: SchemeCredential, kind: MechanismKind, location: MechanismLocation) -> bool:
    """Location-specific rules for an API key value (bearer and basic are checked on creation)."""
    if kind != "api_key" or not isinstance(credential, ApiKeyCredential):
        return True
    value = credential.value.get_secret_value()
    if location == "header":
        return value[0] not in " \t" and value[-1] not in " \t"
    if location == "cookie":
        return _COOKIE_VALUE.fullmatch(value) is not None
    return True


# Application --------------------------------------------------------------------------------


def apply_authentication(
    request: PreparedRequest, selection: AuthenticationSelection
) -> WireAuthentication | AuthenticationFailure:
    """Build the wire values of `selection` and reject every conflict; nothing is overwritten.

    A value conflicts when its header name (case-insensitive), its query name (exact, after
    decoding the prepared query string) or its cookie name (exact) is already used by the
    prepared request or by another scheme of the selection.
    """
    headers_used = {name.lower() for name, _ in request.headers}
    cookies_used = {name for name, _ in request.cookies}
    query_used = _query_names(request.url)
    headers: list[tuple[str, SecretStr]] = []
    query: list[tuple[str, SecretStr]] = []
    cookies: list[tuple[str, SecretStr]] = []
    applied: list[AppliedScheme] = []

    for item in selection.schemes:
        value = _wire_value(item)
        if item.location == "header":
            if item.name.lower() in headers_used:
                return AuthenticationFailure(code="authentication_conflict", location="header", name=item.name)
            headers_used.add(item.name.lower())
            headers.append((item.name, value))
        elif item.location == "cookie":
            if item.name in cookies_used:
                return AuthenticationFailure(code="authentication_conflict", location="cookie", name=item.name)
            cookies_used.add(item.name)
            cookies.append((item.name, value))
        else:
            if item.name in query_used:
                return AuthenticationFailure(code="authentication_conflict", location="query", name=item.name)
            query_used.add(item.name)
            query.append((item.name, value))
        applied.append(AppliedScheme(scheme_name=item.scheme_name, kind=item.kind, location=item.location, name=item.name))

    plan = AuthenticationPlan(alternative_index=selection.alternative_index, applied=tuple(applied))
    return WireAuthentication(headers=tuple(headers), query=tuple(query), cookies=tuple(cookies), plan=plan)


def _query_names(url: str) -> set[str]:
    names: set[str] = set()
    for part in urlsplit(url).query.split("&"):
        if part:
            names.add(unquote(part.partition("=")[0]))
    return names


def _wire_value(item: SelectedScheme) -> SecretStr:
    credential = item.credential
    if isinstance(credential, BearerCredential):
        return SecretStr("Bearer " + credential.token.get_secret_value())
    if isinstance(credential, BasicCredential):
        raw = f"{credential.username.get_secret_value()}:{credential.password.get_secret_value()}"
        return SecretStr("Basic " + base64.b64encode(raw.encode("utf-8")).decode("ascii"))
    assert isinstance(credential, ApiKeyCredential)
    return credential.value
