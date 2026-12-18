"""HTTP execution: authentication (credentials, resolution, conflicts, wire data, suite integration)."""

from __future__ import annotations

import base64
import copy
from typing import Any

import pytest
from pydantic import SecretStr, ValidationError

import app.services.http_execution.authentication as authentication
from app.services.http_execution import (
    ApiKeyCredential,
    AuthenticationCredentials,
    AuthenticationPlan,
    BasicCredential,
    BearerCredential,
    CredentialConfigurationError,
    ExecutionConfig,
    NamedCredential,
    PreparationFailure,
    execute_prepared_case,
    execute_suite,
)
from app.services.http_execution.authentication import (
    AuthenticationFailure,
    AuthenticationSelection,
    WireAuthentication,
    apply_authentication,
    resolve_authentication,
    validate_credentials,
)
from app.services.http_execution.executor import _is_faithful
from app.services.openapi import normalize_openapi_document
from app.services.openapi.models import ApiModel, SecurityRequirement
from app.services.request_preparation import PreparedCase, PreparedRequest
from app.services.test_generation import generate_test_suite
from app.services.test_generation.models import GeneratedTestCase, GeneratedTestSuite
from tests.test_http_execution_executor import RawServer, head_lines, header_pairs, reply

KEY = "S3CRET-KEY-VALUE"
QKEY = "S3CRET-QUERY-VALUE"
CKEY = "S3CRET-COOKIE-VALUE"
TOKEN = "S3CRET-BEARER-TOKEN"
USER = "S3CRET-USER"
PASSWORD = "S3CRET-PASSWORD"
ALL_SECRETS = (KEY, QKEY, CKEY, TOKEN, USER, PASSWORD, base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode())

SCHEMES: dict[str, Any] = {
    "Key": {"type": "apiKey", "in": "header", "name": "X-Api-Key"},
    "QKey": {"type": "apiKey", "in": "query", "name": "api_key"},
    "CKey": {"type": "apiKey", "in": "cookie", "name": "sid"},
    "Bearer": {"type": "http", "scheme": "bearer"},
    "Basic": {"type": "http", "scheme": "basic"},
    "Digest": {"type": "http", "scheme": "digest"},
    "OAuth": {
        "type": "oauth2",
        "flows": {"implicit": {"authorizationUrl": "https://auth.example.com/a", "scopes": {}}},
    },
    "OpenId": {"type": "openIdConnect", "openIdConnectUrl": "https://auth.example.com/.well-known/openid-configuration"},
    "AuthKey": {"type": "apiKey", "in": "header", "name": "Authorization"},
    "Alias": {"$ref": "#/components/securitySchemes/Key"},
}
CREDENTIALS = {
    "Key": ApiKeyCredential(value=KEY),
    "QKey": ApiKeyCredential(value=QKEY),
    "CKey": ApiKeyCredential(value=CKEY),
    "Bearer": BearerCredential(token=TOKEN),
    "Basic": BasicCredential(username=USER, password=PASSWORD),
    "AuthKey": ApiKeyCredential(value=KEY),
    "Alias": ApiKeyCredential(value=KEY),
}
_MISSING: Any = object()


def creds(*names: str, **overrides: Any) -> AuthenticationCredentials:
    chosen = {name: CREDENTIALS[name] for name in names}
    chosen.update(overrides)
    return AuthenticationCredentials(
        credentials=tuple(NamedCredential(scheme_name=name, credential=value) for name, value in chosen.items())
    )


def build_api(paths: dict[str, dict[str, Any]] | None = None, security: Any = _MISSING, schemes: Any = None) -> Any:
    operations = paths if paths is not None else {"/a": {}}
    document: dict[str, Any] = {
        "openapi": "3.1.0",
        "info": {"title": "Auth", "version": "1"},
        "paths": {
            path: {"get": {"responses": {"200": {"description": "ok"}}, **extra}} for path, extra in operations.items()
        },
        "components": {"securitySchemes": SCHEMES if schemes is None else schemes},
    }
    if security is not _MISSING:
        document["security"] = security
    return normalize_openapi_document(document)


def requirements(*alternatives: tuple[str, ...]) -> tuple[SecurityRequirement, ...]:
    return tuple(SecurityRequirement(schemes={name: () for name in alternative}) for alternative in alternatives)


def case(case_id: str = "c", path: str = "/a", security: Any = None, parameters: Any = ()) -> GeneratedTestCase:
    return GeneratedTestCase(
        case_id=case_id,
        category="positive",
        path=path,
        method="get",
        parameters=parameters,
        request_body=None,
        security=security,
        response_expectations=(),
        provenance=(),
    )


def suite_of(*cases: GeneratedTestCase) -> GeneratedTestSuite:
    return GeneratedTestSuite(
        api_title="Auth", api_version="1", openapi_version="3.1.0", cases=tuple(cases), diagnostics=()
    )


def request(url: str = "http://h.test/a", headers: Any = (), cookies: Any = ()) -> PreparedRequest:
    return PreparedRequest(method="GET", url=url, headers=headers, cookies=cookies, body=None)


def schemes_of(api: ApiModel) -> Any:
    return api.components.security_schemes


def select(alternatives: tuple[tuple[str, ...], ...], *names: str, api: Any = None, **overrides: Any) -> Any:
    model = api or build_api().api
    return resolve_authentication(requirements(*alternatives), schemes_of(model), creds(*names, **overrides))


def wire(alternatives: tuple[tuple[str, ...], ...], *names: str, url: str = "http://h.test/a", **kw: Any) -> Any:
    selection = select(alternatives, *names, **kw)
    assert isinstance(selection, AuthenticationSelection)
    return apply_authentication(request(url), selection)


def no_secret(*objects: object) -> None:
    text = "\n".join(repr(item) + str(item) for item in objects)
    for secret in ALL_SECRETS:
        assert secret not in text


def code_of(outcome: Any) -> str:
    assert isinstance(outcome, AuthenticationFailure)
    return outcome.code


# 1. Credential models ----------------------------------------------------------------------------


def test_credentials_are_masked_in_every_ordinary_representation() -> None:
    everything = creds("Key", "Bearer", "Basic")
    for item in (*CREDENTIALS.values(), everything):
        no_secret(item, item.model_dump_json(), item.model_dump(mode="json"), str(item.model_dump(mode="json")))
    assert "**********" in repr(everything)
    assert everything.credentials[0].credential.model_dump()["value"] != KEY  # a SecretStr, not text


def test_credentials_are_immutable() -> None:
    value = creds("Key")
    with pytest.raises(ValidationError):
        value.credentials = ()  # type: ignore[misc]
    with pytest.raises(ValidationError):
        value.credentials[0].credential.value = SecretStr("x")  # type: ignore[union-attr,misc]
    assert isinstance(value.credentials, tuple)
    assert hash(value.credentials[0].scheme_name) is not None


def test_a_run_may_have_no_credentials_and_empty_password_is_allowed() -> None:
    assert AuthenticationCredentials().credentials == ()
    assert BasicCredential(username="u", password="").password.get_secret_value() == ""


STRUCTURAL = {
    "duplicate-name": lambda: AuthenticationCredentials(
        credentials=(
            NamedCredential(scheme_name="Key", credential=ApiKeyCredential(value=KEY)),
            NamedCredential(scheme_name="Key", credential=ApiKeyCredential(value=QKEY)),
        )
    ),
    "missing-value": lambda: ApiKeyCredential(),
    "missing-token": lambda: BearerCredential(),
    "missing-password": lambda: BasicCredential(username=USER),
    "empty-value": lambda: ApiKeyCredential(value=""),
    "empty-token": lambda: BearerCredential(token=""),
    "empty-username": lambda: BasicCredential(username="", password=PASSWORD),
    "colon-username": lambda: BasicCredential(username=f"{USER}:x", password=PASSWORD),
    "newline-value": lambda: ApiKeyCredential(value=f"{KEY}\nX-Evil: 1"),
    "nul-value": lambda: ApiKeyCredential(value=f"{KEY}\x00"),
    "del-value": lambda: ApiKeyCredential(value=f"{KEY}\x7f"),
    "c1-value": lambda: ApiKeyCredential(value=f"{KEY}\x85"),
    "tab-token": lambda: BearerCredential(token=f"{TOKEN}\tx"),
    "lone-surrogate": lambda: ApiKeyCredential(value=f"{KEY}\ud800"),
    "token-edge-space": lambda: BearerCredential(token=f" {TOKEN}"),
    "token-trailing-space": lambda: BearerCredential(token=f"{TOKEN} "),
    "password-control": lambda: BasicCredential(username=USER, password=f"{PASSWORD}\r"),
    "empty-scheme-name": lambda: NamedCredential(scheme_name="", credential=ApiKeyCredential(value=KEY)),
    "bad-discriminator": lambda: NamedCredential(scheme_name="Key", credential={"kind": "token", "value": KEY}),  # type: ignore[arg-type]
    "no-discriminator-value": lambda: NamedCredential(scheme_name="Key", credential={"value": KEY}),  # type: ignore[arg-type]
    "not-a-credential": lambda: NamedCredential(scheme_name="Key", credential=KEY),  # type: ignore[arg-type]
    "extra-field": lambda: ApiKeyCredential(value=KEY, other=QKEY),  # type: ignore[call-arg]
    "wrong-kind": lambda: ApiKeyCredential(kind="bearer", value=KEY),  # type: ignore[arg-type]
    "bytes-value": lambda: ApiKeyCredential(value=KEY.encode()),  # type: ignore[arg-type]
    "int-value": lambda: ApiKeyCredential(value=5),  # type: ignore[arg-type]
    "list-instead-of-tuple": lambda: AuthenticationCredentials(credentials=[]),  # type: ignore[arg-type]
}


@pytest.mark.parametrize("make", list(STRUCTURAL.values()), ids=list(STRUCTURAL))
def test_a_structural_error_fails_at_creation_without_any_value(make: Any) -> None:
    with pytest.raises(CredentialConfigurationError) as info:
        make()
    error = info.value
    assert isinstance(error, ValueError) and not isinstance(error, ValidationError)
    assert error.__cause__ is None and error.__context__ is None
    text = repr(error) + str(error) + repr(error.args)
    for secret in (KEY, QKEY, USER, PASSWORD, TOKEN, "X-Evil"):
        assert secret not in text
    assert text.startswith("CredentialConfigurationError('Invalid credential configuration (")


LEAK = "LEAK-7f3a9c-VALUE"


def _entry_points(model: Any, data: dict[str, Any]) -> dict[str, Any]:
    """Every public way to validate `data` into `model`, as zero-argument callables."""
    import json

    text = json.dumps(data)
    return {
        "constructor": lambda: model(**data),
        "model_validate": lambda: model.model_validate(data),
        "model_validate_json": lambda: model.model_validate_json(text),
        "model_validate_strings": lambda: model.model_validate_strings(data),
        "model_validate_json_broken": lambda: model.model_validate_json(text[:-1]),
        "model_validate_non_mapping": lambda: model.model_validate(LEAK),
    }


INVALID_INPUTS: list[tuple[Any, dict[str, Any]]] = [
    (ApiKeyCredential, {"value": f"{LEAK}\x00"}),
    (ApiKeyCredential, {"value": f"{LEAK}", "other": LEAK}),
    (ApiKeyCredential, {"kind": LEAK, "value": LEAK}),
    (BearerCredential, {"token": f" {LEAK}"}),
    (BearerCredential, {"token": f"{LEAK}\x7f"}),
    (BasicCredential, {"username": f"{LEAK}:x", "password": LEAK}),
    (BasicCredential, {"username": LEAK, "password": f"{LEAK}\r"}),
    (NamedCredential, {"scheme_name": "", "credential": {"kind": "api_key", "value": LEAK}}),
    (NamedCredential, {"scheme_name": "A", "credential": {"kind": "api_key", "value": f"{LEAK}\x00"}}),
    (NamedCredential, {"scheme_name": "A", "credential": {"kind": LEAK, "value": LEAK}}),
    (
        AuthenticationCredentials,
        {"credentials": [{"scheme_name": "A", "credential": {"kind": "bearer", "token": f"{LEAK}\t"}}]},
    ),
    (
        AuthenticationCredentials,
        {
            "credentials": [
                {"scheme_name": "A", "credential": {"kind": "api_key", "value": LEAK}},
                {"scheme_name": "A", "credential": {"kind": "api_key", "value": LEAK}},
            ]
        },
    ),
]


@pytest.mark.parametrize(("model", "data"), INVALID_INPUTS)
def test_no_public_validation_path_exposes_an_invalid_credential_value(model: Any, data: dict[str, Any]) -> None:
    for label, call in _entry_points(model, data).items():
        with pytest.raises(CredentialConfigurationError) as info:
            call()
        error = info.value
        assert not isinstance(error, ValidationError), label
        assert error.__cause__ is None and error.__context__ is None, label
        assert error.__suppress_context__ or error.__context__ is None, label
        assert LEAK not in str(error) + repr(error) + repr(error.args), label
        assert str(error).startswith("Invalid credential configuration ("), label


def test_validation_errors_keep_field_paths_and_error_types() -> None:
    with pytest.raises(CredentialConfigurationError) as info:
        ApiKeyCredential.model_validate({"value": f"{LEAK}\x00"})
    assert str(info.value) == "Invalid credential configuration (value: secret_control_character)."
    with pytest.raises(CredentialConfigurationError) as info:
        BasicCredential.model_validate_json('{"username": "a:b", "password": "x"}')
    assert str(info.value) == "Invalid credential configuration (username: basic_username_colon)."
    nested = {"credentials": ({"scheme_name": "A", "credential": {"kind": "bearer", "token": f" {LEAK}"}},)}
    with pytest.raises(CredentialConfigurationError) as info:
        AuthenticationCredentials.model_validate(nested)
    message = str(info.value)
    assert "credentials.0.credential.bearer.token: secret_whitespace" in message and LEAK not in message


def test_the_validation_entry_points_still_accept_valid_input_and_stay_immutable() -> None:
    expected = ApiKeyCredential(value=KEY)
    for made in (
        ApiKeyCredential.model_validate({"value": KEY}),
        ApiKeyCredential.model_validate_json(f'{{"value": "{KEY}"}}'),
        ApiKeyCredential.model_validate_strings({"value": KEY}),
        ApiKeyCredential.model_validate(expected),
    ):
        assert made == expected and made.value.get_secret_value() == KEY
        assert KEY not in repr(made) + str(made) + made.model_dump_json()
        with pytest.raises(ValidationError):
            made.value = SecretStr("x")  # type: ignore[misc]
    named = AuthenticationCredentials.model_validate(
        {"credentials": ({"scheme_name": "Key", "credential": {"kind": "api_key", "value": KEY}},)}
    )
    assert named == creds("Key")
    validate_credentials(named)


def test_run_level_validation_still_rejects_a_broken_object_without_values() -> None:
    broken = ApiKeyCredential.model_construct(value=SecretStr(f"{LEAK}\x00"))
    named = NamedCredential.model_construct(scheme_name="Key", credential=broken)
    with pytest.raises(CredentialConfigurationError) as info:
        validate_credentials(AuthenticationCredentials.model_construct(credentials=(named,)))
    assert LEAK not in str(info.value) + repr(info.value) and info.value.__cause__ is None
    assert info.value.__context__ is None


def test_a_constructed_but_unvalidated_object_is_caught_at_run_level() -> None:
    broken = ApiKeyCredential.model_construct(value=SecretStr(""))
    named = NamedCredential.model_construct(scheme_name="Key", credential=broken)
    bad = AuthenticationCredentials.model_construct(credentials=(named,))
    with pytest.raises(CredentialConfigurationError):
        validate_credentials(bad)
    duplicate = AuthenticationCredentials.model_construct(credentials=(named, named))
    with pytest.raises(CredentialConfigurationError):
        validate_credentials(duplicate)
    validate_credentials(creds("Key", "Bearer", "Basic"))
    for wrong in (None, "x", {}, [], ApiKeyCredential(value=KEY)):
        with pytest.raises(TypeError, match="credentials"):
            validate_credentials(wrong)  # type: ignore[arg-type]


# 2. Resolution -----------------------------------------------------------------------------------


@pytest.mark.parametrize("empty", [None, ()])
def test_no_security_means_no_authentication_and_no_credentials_are_needed(empty: Any) -> None:
    api = build_api().api
    assert resolve_authentication(empty, schemes_of(api), None) is None
    assert resolve_authentication(empty, schemes_of(api), creds("Key")) is None


@pytest.mark.parametrize(
    ("scheme", "kind", "location", "name"),
    [
        ("Key", "api_key", "header", "X-Api-Key"),
        ("QKey", "api_key", "query", "api_key"),
        ("CKey", "api_key", "cookie", "sid"),
        ("Bearer", "bearer", "header", "Authorization"),
        ("Basic", "basic", "header", "Authorization"),
        ("AuthKey", "api_key", "header", "Authorization"),
        ("Alias", "api_key", "header", "X-Api-Key"),
    ],
)
def test_each_supported_scheme_is_selected(scheme: str, kind: str, location: str, name: str) -> None:
    selection = select(((scheme,),), scheme)
    assert isinstance(selection, AuthenticationSelection)
    (item,) = selection.schemes
    assert (selection.alternative_index, item.scheme_name, item.kind, item.location, item.name) == (
        0,
        scheme,
        kind,
        location,
        name,
    )


def test_the_http_scheme_name_is_case_insensitive() -> None:
    api = build_api(schemes={"B": {"type": "http", "scheme": "BEARER"}, "C": {"type": "http", "scheme": "Basic"}}).api
    for name, credential in (("B", CREDENTIALS["Bearer"]), ("C", CREDENTIALS["Basic"])):
        result = resolve_authentication(requirements((name,)), schemes_of(api), creds(**{}, Key=credential))
        assert code_of(result) == "authentication_credentials_missing"
        named = AuthenticationCredentials(credentials=(NamedCredential(scheme_name=name, credential=credential),))
        assert isinstance(resolve_authentication(requirements((name,)), schemes_of(api), named), AuthenticationSelection)


def test_an_and_requirement_applies_every_scheme_in_sorted_order() -> None:
    selection = select((("Key", "Bearer", "CKey"),), "Key", "Bearer", "CKey")
    assert isinstance(selection, AuthenticationSelection)
    assert [item.scheme_name for item in selection.schemes] == ["Bearer", "CKey", "Key"]


def test_an_and_requirement_is_all_or_nothing() -> None:
    result = select((("Key", "Bearer"),), "Key")
    assert code_of(result) == "authentication_credentials_missing" and result.name == "Bearer"
    # The credentials that exist are not applied: with a second alternative none of the AND is used.
    both = select((("Key", "Bearer"), ("QKey",)), "Key", "QKey")
    assert isinstance(both, AuthenticationSelection) and both.alternative_index == 1
    assert [item.scheme_name for item in both.schemes] == ["QKey"]


def test_alternatives_are_evaluated_in_declared_order() -> None:
    first = select((("Key",), ("Bearer",)), "Key", "Bearer")
    assert isinstance(first, AuthenticationSelection) and first.alternative_index == 0
    reverse = select((("Bearer",), ("Key",)), "Key", "Bearer")
    assert isinstance(reverse, AuthenticationSelection) and reverse.alternative_index == 0
    assert reverse.schemes[0].scheme_name == "Bearer"
    second = select((("Key",), ("Bearer",)), "Bearer")
    assert isinstance(second, AuthenticationSelection) and second.alternative_index == 1


def test_a_credentialed_alternative_is_preferred_over_an_anonymous_one() -> None:
    selection = select(((), ("Key",)), "Key")
    assert isinstance(selection, AuthenticationSelection) and selection.alternative_index == 1
    selection = select((("Key",), ()), "Key")
    assert isinstance(selection, AuthenticationSelection) and selection.alternative_index == 0


def test_an_anonymous_alternative_is_used_only_when_no_credentialed_one_is_usable() -> None:
    for alternatives in (((), ("Key",)), (("Key",), ())):
        selection = select(alternatives)
        assert isinstance(selection, AuthenticationSelection)
        assert selection.alternative_index is None and selection.schemes == ()
    # An unsupported scheme next to an anonymous alternative is allowed by the specification.
    selection = select((("OAuth",), ()))
    assert isinstance(selection, AuthenticationSelection) and selection.schemes == ()


def test_invalid_credentials_fail_closed_and_are_never_skipped() -> None:
    # A bearer credential for an apiKey scheme: not converted, not skipped, no anonymous fallback.
    result = select((("Key",), ()), Key=CREDENTIALS["Bearer"])
    assert code_of(result) == "authentication_credentials_invalid" and result.name == "Key"
    # Even when another alternative would be usable.
    result = select((("Key",), ("Bearer",)), "Bearer", Key=CREDENTIALS["Basic"])
    assert code_of(result) == "authentication_credentials_invalid"
    # Also when the invalid one is in a later alternative than the usable one.
    result = select((("Bearer",), ("Key",)), "Bearer", Key=CREDENTIALS["Basic"])
    assert code_of(result) == "authentication_credentials_invalid"


@pytest.mark.parametrize(
    ("scheme", "value"),
    [("Key", " lead"), ("Key", "trail "), ("CKey", "a b"), ("CKey", "a;b"), ("CKey", "a,b"),
     ("CKey", 'a"b'), ("CKey", "a\\b"), ("CKey", "ü")],
)
def test_an_api_key_value_is_validated_for_its_location(scheme: str, value: str) -> None:
    result = select(((scheme,),), **{scheme: ApiKeyCredential(value=value)})
    assert code_of(result) == "authentication_credentials_invalid"


@pytest.mark.parametrize("value", ["100%", "a%20b", "%", "%zz", "50%25", "a%b%c", "S3CRET%2Fvalue%"])
def test_a_cookie_api_key_may_contain_a_percent_sign(value: str) -> None:
    result = select((("CKey",),), CKey=ApiKeyCredential(value=value))
    assert isinstance(result, AuthenticationSelection)
    applied = apply_authentication(request(), result)
    assert isinstance(applied, WireAuthentication)
    assert [(name, secret.get_secret_value()) for name, secret in applied.cookies] == [("sid", value)]


@pytest.mark.parametrize("value", ["a b", "a;b", "a,b", 'a"b', "a\\b", "ü", "a\tb", "a\x7fb", "a\x00b", "a\r\nb"])
def test_other_invalid_cookie_characters_are_still_rejected_next_to_a_percent_sign(value: str) -> None:
    for text in (value, f"%{value}%"):
        try:
            credential = ApiKeyCredential(value=text)
        except CredentialConfigurationError:
            continue  # rejected already at creation (control characters)
        assert code_of(select((("CKey",),), CKey=credential)) == "authentication_credentials_invalid"


def test_a_percent_sign_in_a_cookie_api_key_is_sent_unchanged() -> None:
    value = "100%25%zz%"
    with RawServer(lambda raw: reply()) as server:
        url = server.url("/items")
        applied = with_wire(url, (("CKey",),), CKey=ApiKeyCredential(value=value))
        result = execute_prepared_case(prepared_case(url, cookies=(("p", "1"),)), None, applied)
    assert result.failure is None
    assert (b"Cookie", f"p=1; sid={value}".encode()) in header_pairs(server.requests[0])


@pytest.mark.parametrize("value", ["a b", "a;b", "100%", "ü€", "x" * 500, "=&?#"])
def test_a_query_api_key_may_contain_any_character_and_is_encoded_later(value: str) -> None:
    assert isinstance(select((("QKey",),), QKey=ApiKeyCredential(value=value)), AuthenticationSelection)


@pytest.mark.parametrize("scheme", ["Digest", "OAuth", "OpenId", "Missing"])
def test_an_unsupported_or_undeclared_scheme_is_reported_explicitly(scheme: str) -> None:
    result = select(((scheme,),), "Key")
    assert code_of(result) == "authentication_scheme_unsupported" and result.name == scheme


def test_unsupported_apikey_locations_and_names_are_unsupported() -> None:
    schemes = {
        "Ct": {"type": "apiKey", "in": "header", "name": "Content-Type"},
        "Cookie": {"type": "apiKey", "in": "header", "name": "Cookie"},
        "Accept": {"type": "apiKey", "in": "header", "name": "Accept"},
        "Host": {"type": "apiKey", "in": "header", "name": "Host"},
        "Len": {"type": "apiKey", "in": "header", "name": "Content-Length"},
        "Bad": {"type": "apiKey", "in": "header", "name": "X Bad"},
        "CookieBad": {"type": "apiKey", "in": "cookie", "name": "a b"},
    }
    api = build_api(schemes=schemes).api
    for name in schemes:
        result = resolve_authentication(
            requirements((name,)),
            schemes_of(api),
            AuthenticationCredentials(
                credentials=(NamedCredential(scheme_name=name, credential=ApiKeyCredential(value=KEY)),)
            ),
        )
        assert code_of(result) == "authentication_scheme_unsupported", name


def test_a_directly_built_incomplete_scheme_is_unsupported() -> None:
    from app.services.openapi.models import SecurityScheme

    for scheme in (
        SecurityScheme(type="apiKey", name="k"),
        SecurityScheme(type="apiKey", location="header"),
        SecurityScheme(type="http"),
        SecurityScheme(type="mutualTLS"),
    ):
        result = resolve_authentication(requirements(("X",)), {"X": scheme}, creds("Key", X=CREDENTIALS["Key"]))
        assert code_of(result) == "authentication_scheme_unsupported"


def test_scheme_aliases_are_followed_and_unresolvable_ones_are_unsupported() -> None:
    schemes = {
        "A": {"$ref": "#/components/securitySchemes/B"},
        "B": {"$ref": "#/components/securitySchemes/Key"},
        "Key": SCHEMES["Key"],
        "Loop1": {"$ref": "#/components/securitySchemes/Loop2"},
        "Loop2": {"$ref": "#/components/securitySchemes/Loop1"},
        "Gone": {"$ref": "#/components/securitySchemes/Nowhere"},
        "a/b": {"type": "http", "scheme": "bearer"},
        "ToSlash": {"$ref": "#/components/securitySchemes/a~1b"},
    }
    api = build_api(schemes=schemes).api
    def resolve(name: str, credential: Any) -> Any:
        named = AuthenticationCredentials(credentials=(NamedCredential(scheme_name=name, credential=credential),))
        return resolve_authentication(requirements((name,)), schemes_of(api), named)

    selected = resolve("A", ApiKeyCredential(value=KEY))
    assert isinstance(selected, AuthenticationSelection) and selected.schemes[0].name == "X-Api-Key"
    selected = resolve("ToSlash", BearerCredential(token=TOKEN))
    assert isinstance(selected, AuthenticationSelection) and selected.schemes[0].kind == "bearer"
    for bad in ("Loop1", "Gone"):
        assert code_of(resolve(bad, ApiKeyCredential(value=KEY))) == "authentication_scheme_unsupported"


def test_missing_credentials_and_the_choice_of_the_failure_code() -> None:
    assert code_of(select((("Key",),))) == "authentication_credentials_missing"
    assert select((("Key",),)).name == "Key"  # type: ignore[union-attr]
    # One alternative: the first problem in sorted scheme order is reported.
    result = select((("Digest", "Key"),), "Key")
    assert code_of(result) == "authentication_scheme_unsupported" and result.name == "Digest"
    # Several alternatives that all fail: no usable alternative, whatever the reasons.
    assert code_of(select((("Key",), ("Bearer",)))) == "authentication_no_usable_alternative"
    assert code_of(select((("Digest",), ("Key",)))) == "authentication_no_usable_alternative"
    assert select((("Key",), ("Bearer",))).name is None  # type: ignore[union-attr]


def test_credentials_for_unreferenced_schemes_are_ignored_and_not_selected() -> None:
    selection = select((("Key",),), "Key", "Bearer", "Basic", "QKey", "CKey")
    assert isinstance(selection, AuthenticationSelection)
    assert [item.scheme_name for item in selection.schemes] == ["Key"]
    assert code_of(select((("Key",),), "Bearer", "Basic")) == "authentication_credentials_missing"
    with_unknown = AuthenticationCredentials(
        credentials=(NamedCredential(scheme_name="NotInTheApi", credential=ApiKeyCredential(value=KEY)),)
    )
    assert resolve_authentication(None, {}, with_unknown) is None


def test_resolution_is_deterministic_and_does_not_modify_its_input() -> None:
    api = build_api().api
    alternatives = requirements(("Key", "Bearer"), ("QKey",), ())
    credentials = creds("Key", "Bearer", "QKey")
    before = (copy.deepcopy(api), copy.deepcopy(alternatives), credentials.model_dump())
    results = [resolve_authentication(alternatives, schemes_of(api), credentials) for _ in range(3)]
    assert results[0] == results[1] == results[2]
    assert (api, alternatives) == before[:2] and credentials.model_dump() == before[2]


# 3. Application and conflicts --------------------------------------------------------------------


def values(applied: WireAuthentication) -> dict[str, list[tuple[str, str]]]:
    return {
        "headers": [(n, v.get_secret_value()) for n, v in applied.headers],
        "query": [(n, v.get_secret_value()) for n, v in applied.query],
        "cookies": [(n, v.get_secret_value()) for n, v in applied.cookies],
    }


def test_wire_values_for_every_mechanism() -> None:
    applied = wire((("Key", "QKey", "CKey", "Bearer"),), "Key", "QKey", "CKey", "Bearer")
    assert isinstance(applied, WireAuthentication)
    assert values(applied) == {
        "headers": [("Authorization", f"Bearer {TOKEN}"), ("X-Api-Key", KEY)],
        "query": [("api_key", QKEY)],
        "cookies": [("sid", CKEY)],
    }
    assert applied.plan.alternative_index == 0
    assert [(a.scheme_name, a.kind, a.location, a.name) for a in applied.plan.applied] == [
        ("Bearer", "bearer", "header", "Authorization"),
        ("CKey", "api_key", "cookie", "sid"),
        ("Key", "api_key", "header", "X-Api-Key"),
        ("QKey", "api_key", "query", "api_key"),
    ]
    no_secret(applied.plan, applied.plan.model_dump_json(), applied, applied.model_dump_json())


@pytest.mark.parametrize("username", ["user", "üser€", "名前"])
@pytest.mark.parametrize("password", ["pass", "pässwörd", "p:a:s:s", ""])
def test_basic_uses_utf8_and_base64(username: str, password: str) -> None:
    named = AuthenticationCredentials(
        credentials=(NamedCredential(scheme_name="Basic", credential=BasicCredential(username=username, password=password)),)
    )
    selection = resolve_authentication(requirements(("Basic",)), schemes_of(build_api().api), named)
    assert isinstance(selection, AuthenticationSelection)
    applied = apply_authentication(request(), selection)
    assert isinstance(applied, WireAuthentication)
    expected = base64.b64encode(f"{username}:{password}".encode()).decode("ascii")
    assert values(applied)["headers"] == [("Authorization", f"Basic {expected}")]
    assert base64.b64decode(expected).decode("utf-8") == f"{username}:{password}"


def test_an_anonymous_selection_applies_nothing() -> None:
    applied = wire(((),))
    assert isinstance(applied, WireAuthentication)
    assert values(applied) == {"headers": [], "query": [], "cookies": []}
    assert applied.plan == AuthenticationPlan(alternative_index=None, applied=())


def test_an_api_key_header_that_matches_a_prepared_header_is_a_conflict_in_any_case() -> None:
    selection = select((("Key",),), "Key")
    for prepared_name in ("X-Api-Key", "x-api-key", "X-API-KEY"):
        outcome = apply_authentication(request(headers=((prepared_name, "other"),)), selection)
        assert isinstance(outcome, AuthenticationFailure)
        assert (outcome.code, outcome.location, outcome.name) == ("authentication_conflict", "header", "X-Api-Key")
    unrelated = apply_authentication(request(headers=(("X-Other", "1"),)), selection)
    assert isinstance(unrelated, WireAuthentication)


def test_a_query_name_is_compared_after_decoding_the_prepared_query() -> None:
    selection = select((("QKey",),), "QKey")
    for url in (
        "http://h.test/a?api_key=1",
        "http://h.test/a?x=1&api_key=",
        "http://h.test/a?api_key",
        "http://h.test/a?api%5Fkey=1",
        "http://h.test/a?x=1&api_%6Bey=2",
    ):
        outcome = apply_authentication(request(url=url), selection)
        assert isinstance(outcome, AuthenticationFailure), url
        assert (outcome.code, outcome.location, outcome.name) == ("authentication_conflict", "query", "api_key")
    for url in ("http://h.test/a", "http://h.test/a?API_KEY=1", "http://h.test/a?api_key2=1", "http://h.test/a?x=api_key"):
        assert isinstance(apply_authentication(request(url=url), selection), WireAuthentication), url


def test_a_query_name_with_encoded_characters_is_matched_exactly() -> None:
    api = build_api(schemes={"Q": {"type": "apiKey", "in": "query", "name": "a b&c"}}).api
    named = AuthenticationCredentials(credentials=(NamedCredential(scheme_name="Q", credential=ApiKeyCredential(value=KEY)),))
    selection = resolve_authentication(requirements(("Q",)), schemes_of(api), named)
    assert isinstance(selection, AuthenticationSelection)
    assert isinstance(apply_authentication(request(url="http://h.test/a?a%20b%26c=1"), selection), AuthenticationFailure)
    assert isinstance(apply_authentication(request(url="http://h.test/a?a%20b=1&c=2"), selection), WireAuthentication)


def test_a_cookie_name_is_compared_exactly() -> None:
    selection = select((("CKey",),), "CKey")
    outcome = apply_authentication(request(cookies=(("sid", "1"),)), selection)
    assert isinstance(outcome, AuthenticationFailure)
    assert (outcome.code, outcome.location, outcome.name) == ("authentication_conflict", "cookie", "sid")
    assert isinstance(apply_authentication(request(cookies=(("SID", "1"),)), selection), WireAuthentication)


def test_schemes_that_write_the_same_place_conflict_with_each_other() -> None:
    api = build_api(
        schemes={
            **SCHEMES,
            "Key2": {"type": "apiKey", "in": "header", "name": "x-api-key"},
            "QKey2": {"type": "apiKey", "in": "query", "name": "api_key"},
            "CKey2": {"type": "apiKey", "in": "cookie", "name": "sid"},
        }
    ).api
    extra = {name: ApiKeyCredential(value=KEY) for name in ("Key2", "QKey2", "CKey2")}
    cases = {
        ("Bearer", "AuthKey"): ("header", "Authorization"),
        ("Bearer", "Basic"): ("header", "Authorization"),
        ("Key", "Key2"): ("header", "x-api-key"),
        ("QKey", "QKey2"): ("query", "api_key"),
        ("CKey", "CKey2"): ("cookie", "sid"),
    }
    for names, (location, name) in cases.items():
        named = {**CREDENTIALS, **extra}
        credentials = AuthenticationCredentials(
            credentials=tuple(NamedCredential(scheme_name=n, credential=named[n]) for n in names)
        )
        selection = resolve_authentication(requirements(names), schemes_of(api), credentials)
        assert isinstance(selection, AuthenticationSelection), names
        outcome = apply_authentication(request(), selection)
        assert isinstance(outcome, AuthenticationFailure), names
        assert (outcome.code, outcome.location) == ("authentication_conflict", location), names
        assert outcome.name is not None and outcome.name.lower() == name.lower(), names


def test_a_conflict_in_the_selected_alternative_is_not_skipped_for_another() -> None:
    selection = select((("Key",), ("QKey",)), "Key", "QKey")
    outcome = apply_authentication(request(headers=(("X-Api-Key", "1"),)), selection)
    assert isinstance(outcome, AuthenticationFailure) and outcome.code == "authentication_conflict"


def test_application_is_deterministic_and_does_not_modify_the_request() -> None:
    selection = select((("Key", "QKey"),), "Key", "QKey")
    prepared = request(url="http://h.test/a?x=1", headers=(("X-A", "1"),), cookies=(("c", "1"),))
    before = prepared.model_copy(deep=True)
    first = apply_authentication(prepared, selection)
    assert first == apply_authentication(prepared, selection) and prepared == before


def test_failures_carry_only_codes_and_names() -> None:
    failure = AuthenticationFailure(code="authentication_conflict", location="header", name="X-Api-Key")
    no_secret(failure)
    with pytest.raises(ValidationError):
        AuthenticationFailure(code="boom")  # type: ignore[arg-type]
    assert set(authentication.AUTHENTICATION_FAILURE_CODES) == {
        "authentication_credentials_missing",
        "authentication_credentials_invalid",
        "authentication_scheme_unsupported",
        "authentication_no_usable_alternative",
        "authentication_conflict",
    }


def test_preparation_failures_accept_only_authentication_codes_for_that_source() -> None:
    value = PreparationFailure(source="authentication", code="authentication_conflict", location="header", name="X")
    assert value.source == "authentication"
    for code in ("endpoint_not_found", "header_conflict", "other"):
        with pytest.raises(ValidationError):
            PreparationFailure(source="authentication", code=code)
    with pytest.raises(ValidationError):
        PreparationFailure(source="authentication", code="authentication_conflict", resolver_code="x_y")


# 4. The executor ---------------------------------------------------------------------------------


def prepared_case(url: str, headers: Any = (), cookies: Any = ()) -> PreparedCase:
    from tests.test_http_execution_executor import make_prepared

    return make_prepared(url, headers=headers, cookies=cookies)


def with_wire(url: str, alternatives: tuple[tuple[str, ...], ...], *names: str, **kw: Any) -> WireAuthentication:
    selection = select(alternatives, *names, **kw)
    assert isinstance(selection, AuthenticationSelection)
    applied = apply_authentication(prepared_case(url).request, selection)
    assert isinstance(applied, WireAuthentication)
    return applied


def test_the_executor_sends_the_authentication_and_keeps_it_out_of_the_result() -> None:
    with RawServer(lambda raw: reply()) as server:
        url = server.url("/items?x=1")
        prepared = prepared_case(url, headers=(("X-Trace", "t"),), cookies=(("p", "1"),))
        applied = with_wire(url, (("Key", "QKey", "CKey", "Bearer"),), "Key", "QKey", "CKey", "Bearer")
        result = execute_prepared_case(prepared, ExecutionConfig(), applied)
    assert result.failure is None and result.response is not None
    (raw,) = server.requests
    lines = head_lines(raw)
    assert lines[0] == f"GET /items?x=1&api_key={QKEY} HTTP/1.1".encode()
    pairs = header_pairs(raw)
    assert (b"X-Trace", b"t") in pairs
    assert (b"Authorization", f"Bearer {TOKEN}".encode()) in pairs and (b"X-Api-Key", KEY.encode()) in pairs
    assert (b"Cookie", f"p=1; sid={CKEY}".encode()) in pairs
    names = [name for name, _ in pairs]
    assert names.index(b"X-Trace") < names.index(b"Authorization") < names.index(b"X-Api-Key") < names.index(b"Cookie")
    # Nothing of it is stored.
    assert result.prepared is prepared and result.prepared.request == prepared_case(url, (("X-Trace", "t"),), (("p", "1"),)).request
    assert result.authentication == applied.plan and result.authentication.alternative_index == 0  # type: ignore[union-attr]
    no_secret(result, result.model_dump_json(), result.model_dump(mode="json"), result.prepared)
    assert result.response.url == url


def test_the_response_url_does_not_expose_a_query_api_key() -> None:
    with RawServer(lambda raw: reply()) as server:
        url = server.url("/items")
        result = execute_prepared_case(prepared_case(url), None, with_wire(url, (("QKey",),), "QKey"))
    assert server.requests and f"api_key={QKEY}".encode() in head_lines(server.requests[0])[0]
    assert result.response is not None and result.response.url == url
    assert QKEY not in result.response.url and "api_key" not in result.response.url


def test_a_query_api_key_is_percent_encoded_like_a_prepared_value() -> None:
    value = "a b&c=d/ü€%"
    with RawServer(lambda raw: reply()) as server:
        url = server.url("/items")
        applied = with_wire(url, (("QKey",),), QKey=ApiKeyCredential(value=value))
        result = execute_prepared_case(prepared_case(url), None, applied)
    assert result.failure is None
    assert head_lines(server.requests[0])[0] == b"GET /items?api_key=a%20b%26c%3Dd%2F%C3%BC%E2%82%AC%25 HTTP/1.1"


def test_authentication_without_a_query_or_cookie_leaves_those_parts_alone() -> None:
    with RawServer(lambda raw: reply()) as server:
        url = server.url("/items?x=1")
        result = execute_prepared_case(prepared_case(url, cookies=(("p", "1"),)), None, with_wire(url, (("Bearer",),), "Bearer"))
    assert result.failure is None
    assert head_lines(server.requests[0])[0] == b"GET /items?x=1 HTTP/1.1"
    assert (b"Cookie", b"p=1") in header_pairs(server.requests[0])


def test_the_plan_is_recorded_on_a_failure_without_secrets() -> None:
    import socket

    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    url = f"http://127.0.0.1:{port}/items?x=1"
    result = execute_prepared_case(
        prepared_case(url), ExecutionConfig(connect_timeout=1.0), with_wire(url, (("QKey", "Bearer"),), "QKey", "Bearer")
    )
    assert result.failure is not None and result.response is None
    assert result.authentication is not None and len(result.authentication.applied) == 2
    no_secret(result, result.model_dump_json())


def test_without_authentication_the_result_has_no_plan() -> None:
    with RawServer(lambda raw: reply()) as server:
        result = execute_prepared_case(prepared_case(server.url("/items?x=1")))
    assert result.authentication is None and result.response is not None
    assert result.response.url == server.url("/items?x=1")


def test_the_executor_rejects_a_wrong_authentication_type() -> None:
    for bad in ("Bearer x", {}, creds("Key"), AuthenticationPlan()):
        with pytest.raises(TypeError, match="authentication"):
            execute_prepared_case(prepared_case("http://127.0.0.1:9/"), None, bad)  # type: ignore[arg-type]


def test_the_fidelity_check_accounts_for_the_authentication_query() -> None:
    import httpx

    prepared = prepared_case("http://h.test/a?b=1", headers=(("X-A", "1"),))
    headers = [("X-A", "1")]
    sent = httpx.Request("GET", "http://h.test/a?b=1&k=v", headers=headers)
    assert _is_faithful(sent, prepared, headers, "http://h.test/a?b=1&k=v") is True
    assert _is_faithful(sent, prepared, headers) is False
    assert _is_faithful(sent, prepared, headers, "http://h.test/a?b=1&k=w") is False


def test_the_client_is_still_built_without_auth_cookies_or_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx

    seen: list[dict[str, Any]] = []
    real = httpx.Client

    class Spy(real):  # type: ignore[misc,valid-type]
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            seen.append(kwargs)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", Spy)
    with RawServer(lambda raw: reply()) as server:
        url = server.url("/items")
        execute_prepared_case(prepared_case(url), None, with_wire(url, (("Key", "CKey"),), "Key", "CKey"))
    assert seen and all(not {"auth", "cookies", "headers", "params"} & set(kwargs) for kwargs in seen)


# 5. The suite ------------------------------------------------------------------------------------

PUBLIC = {"/public": {"security": []}}


def baseline(suite: GeneratedTestSuite, path: str) -> GeneratedTestCase:
    return next(item for item in suite.cases if item.path == path and item.category == "positive")


def run_suite(suite: GeneratedTestSuite, api: ApiModel, server: RawServer, credentials: Any = None) -> Any:
    return execute_suite(suite, api, server.url(""), ExecutionConfig(connect_timeout=2.0), credentials)


def outcome_of(result: Any, index: int = 0) -> Any:
    item = result.results[index]
    return item.preparation_failure if item.preparation_failure is not None else item.execution


def test_credentials_are_a_separate_argument_and_not_part_of_the_config() -> None:
    import inspect

    assert "credentials" in inspect.signature(execute_suite).parameters
    assert not any("credential" in name or "auth" in name for name in ExecutionConfig.model_fields)
    with pytest.raises(ValidationError):
        ExecutionConfig(credentials=creds("Key"))  # type: ignore[call-arg]


def test_global_security_is_inherited_and_a_credential_is_sent() -> None:
    normalized = build_api({"/a": {}}, security=[{"Key": []}])
    suite = generate_test_suite(normalized)
    chosen = baseline(suite, "/a")
    assert chosen.security is not None
    with RawServer(lambda raw: reply()) as server:
        result = run_suite(suite_of(chosen), normalized.api, server, creds("Key"))
    execution = outcome_of(result)
    assert execution.failure is None and execution.authentication.alternative_index == 0
    assert (b"X-Api-Key", KEY.encode()) in header_pairs(server.requests[0])


def test_an_operation_override_replaces_the_global_security() -> None:
    normalized = build_api({"/a": {"security": [{"Bearer": []}]}}, security=[{"Key": []}])
    chosen = baseline(generate_test_suite(normalized), "/a")
    with RawServer(lambda raw: reply()) as server:
        result = run_suite(suite_of(chosen), normalized.api, server, creds("Key", "Bearer"))
    pairs = header_pairs(server.requests[0])
    assert (b"Authorization", f"Bearer {TOKEN}".encode()) in pairs and not any(n == b"X-Api-Key" for n, _ in pairs)
    assert outcome_of(result).authentication.applied[0].scheme_name == "Bearer"


@pytest.mark.parametrize("global_security", [_MISSING, [], [{"Key": []}]])
def test_an_explicitly_empty_operation_security_is_anonymous_even_with_credentials(global_security: Any) -> None:
    normalized = build_api({"/a": {"security": []}}, security=global_security)
    chosen = baseline(generate_test_suite(normalized), "/a")
    assert chosen.security == ()
    with RawServer(lambda raw: reply()) as server:
        result = run_suite(suite_of(chosen), normalized.api, server, creds("Key", "Bearer", "QKey"))
    execution = outcome_of(result)
    assert execution.failure is None and execution.authentication is None
    assert head_lines(server.requests[0])[0] == b"GET /a HTTP/1.1"
    assert not {b"X-Api-Key", b"Authorization"} & {name for name, _ in header_pairs(server.requests[0])}


@pytest.mark.parametrize("global_security", [_MISSING, []])
def test_no_global_security_and_an_empty_one_both_need_no_credentials(global_security: Any) -> None:
    normalized = build_api({"/a": {}}, security=global_security)
    chosen = baseline(generate_test_suite(normalized), "/a")
    assert chosen.security in (None, ())
    with RawServer(lambda raw: reply()) as server:
        result = run_suite(suite_of(chosen), normalized.api, server)
    assert outcome_of(result).failure is None and outcome_of(result).authentication is None


def test_an_anonymous_alternative_in_the_global_security_works_without_credentials() -> None:
    normalized = build_api({"/a": {}}, security=[{"Key": []}, {}])
    chosen = baseline(generate_test_suite(normalized), "/a")
    with RawServer(lambda raw: reply()) as server:
        anonymous = run_suite(suite_of(chosen), normalized.api, server)
        credentialed = run_suite(suite_of(chosen), normalized.api, server, creds("Key"))
    first, second = outcome_of(anonymous), outcome_of(credentialed)
    assert first.authentication == AuthenticationPlan(alternative_index=None, applied=())
    assert second.authentication.alternative_index == 0
    assert not any(n == b"X-Api-Key" for n, _ in header_pairs(server.requests[0]))
    assert (b"X-Api-Key", KEY.encode()) in header_pairs(server.requests[1])


FAILURES = {
    "missing": ([{"Key": []}], None, "authentication_credentials_missing", "Key", None),
    "invalid": ([{"Key": []}], creds(Key=CREDENTIALS["Bearer"]), "authentication_credentials_invalid", "Key", None),
    "unsupported": ([{"OAuth": []}], creds("Key"), "authentication_scheme_unsupported", "OAuth", None),
    "no-alternative": ([{"Key": []}, {"Bearer": []}], None, "authentication_no_usable_alternative", None, None),
    "conflict": ([{"Bearer": [], "AuthKey": []}], creds("Bearer", "AuthKey"), "authentication_conflict", "Authorization", "header"),
}


@pytest.mark.parametrize("name", list(FAILURES))
def test_an_authentication_failure_is_a_preparation_failure_and_nothing_is_sent(name: str) -> None:
    security, credentials, code, scheme, location = FAILURES[name]
    normalized = build_api({"/a": {"security": security}, **PUBLIC})
    suite = generate_test_suite(normalized)
    cases = (baseline(suite, "/a"), baseline(suite, "/public"))
    with RawServer(lambda raw: reply()) as server:
        result = run_suite(suite_of(*cases), normalized.api, server, credentials)
    first, second = result.results
    assert first.execution is None and first.preparation_failure is not None
    failure = first.preparation_failure
    assert (failure.source, failure.code, failure.name, failure.location) == ("authentication", code, scheme, location)
    assert failure.resolver_code is None
    # Nothing was sent for it; the other case still ran.
    assert len(server.requests) == 1 and head_lines(server.requests[0])[0] == b"GET /public HTTP/1.1"
    assert second.preparation_failure is None and second.execution is not None and second.execution.failure is None
    no_secret(result, result.model_dump_json(), result.model_dump(mode="json"))


def test_a_header_conflict_with_a_prepared_header_stops_the_request() -> None:
    parameter = {"name": "X-Api-Key", "in": "header", "required": True, "schema": {"type": "string"}}
    normalized = build_api({"/a": {"parameters": [parameter], "security": [{"Key": []}]}})
    chosen = baseline(generate_test_suite(normalized), "/a")
    with RawServer(lambda raw: reply()) as server:
        result = run_suite(suite_of(chosen), normalized.api, server, creds("Key"))
    failure = result.results[0].preparation_failure
    assert failure is not None and (failure.code, failure.location, failure.name) == (
        "authentication_conflict",
        "header",
        "X-Api-Key",
    )
    assert server.requests == []


@pytest.mark.parametrize(
    ("parameter", "scheme", "location", "name"),
    [
        ({"name": "api_key", "in": "query", "required": True, "schema": {"type": "string"}}, "QKey", "query", "api_key"),
        ({"name": "sid", "in": "cookie", "required": True, "schema": {"type": "string"}}, "CKey", "cookie", "sid"),
    ],
)
def test_query_and_cookie_conflicts_with_parameters_stop_the_request(
    parameter: Any, scheme: str, location: str, name: str
) -> None:
    normalized = build_api({"/a": {"parameters": [parameter], "security": [{scheme: []}]}})
    chosen = baseline(generate_test_suite(normalized), "/a")
    with RawServer(lambda raw: reply()) as server:
        result = run_suite(suite_of(chosen), normalized.api, server, creds(scheme))
    failure = result.results[0].preparation_failure
    assert failure is not None and (failure.code, failure.location, failure.name) == (
        "authentication_conflict",
        location,
        name,
    )
    assert server.requests == []


def test_a_user_defined_authorization_parameter_still_fails_at_preparation() -> None:
    # The Generator ignores a header parameter named Authorization (reserved_header_parameter_ignored),
    # so such a case is built by hand: Request Preparation must keep rejecting it, with or without credentials.
    from app.services.test_generation.models import GeneratedParameterValue

    parameter = {"name": "Authorization", "in": "header", "required": True, "schema": {"type": "string"}}
    normalized = build_api({"/a": {"parameters": [parameter], "security": [{"Bearer": []}]}})
    value = GeneratedParameterValue(name="Authorization", location="header", value="x", provenance=())
    manual = case(security=requirements(("Bearer",)), parameters=(value,))
    with RawServer(lambda raw: reply()) as server:
        result = run_suite(suite_of(manual), normalized.api, server, creds("Bearer"))
    failure = result.results[0].preparation_failure
    assert failure is not None and failure.source == "request_preparation" and failure.code == "header_conflict"
    assert server.requests == []


def test_one_failing_case_does_not_stop_the_others() -> None:
    normalized = build_api({"/a": {"security": [{"Key": []}]}, "/b": {"security": [{"Bearer": []}]}, **PUBLIC})
    suite = generate_test_suite(normalized)
    ordered = (baseline(suite, "/a"), baseline(suite, "/public"), baseline(suite, "/b"), baseline(suite, "/a"))
    ordered = tuple(item.model_copy(update={"case_id": f"c{n}"}) for n, item in enumerate(ordered))
    unique = (ordered[0], ordered[1], ordered[2])
    with RawServer(lambda raw: reply()) as server:
        result = run_suite(suite_of(*unique), normalized.api, server, creds("Bearer"))
    kinds = [("failure" if item.preparation_failure else "sent") for item in result.results]
    assert kinds == ["failure", "sent", "sent"]
    assert [item.index for item in result.results] == [0, 1, 2]
    assert len(server.requests) == 2


def test_nothing_is_retried_with_another_alternative_after_a_response() -> None:
    normalized = build_api({"/a": {"security": [{"Key": []}, {"Bearer": []}]}})
    chosen = baseline(generate_test_suite(normalized), "/a")
    with RawServer(lambda raw: reply("401 Unauthorized")) as server:
        result = run_suite(suite_of(chosen), normalized.api, server, creds("Key", "Bearer"))
    execution = outcome_of(result)
    assert execution.response.status_code == 401 and execution.authentication.alternative_index == 0
    assert len(server.requests) == 1 and server.connections == 1


def test_credentials_for_other_schemes_are_never_sent() -> None:
    normalized = build_api({"/a": {"security": [{"Key": []}]}})
    chosen = baseline(generate_test_suite(normalized), "/a")
    with RawServer(lambda raw: reply()) as server:
        run_suite(suite_of(chosen), normalized.api, server, creds("Key", "Bearer", "Basic", "QKey", "CKey"))
    raw = server.requests[0]
    for secret in (QKEY, CKEY, TOKEN, USER, PASSWORD):
        assert secret.encode() not in raw
    assert KEY.encode() in raw


def test_a_run_level_credential_error_is_raised_before_anything_is_prepared_or_sent() -> None:
    normalized = build_api({"/a": {"security": [{"Key": []}]}})
    chosen = baseline(generate_test_suite(normalized), "/a")
    broken = AuthenticationCredentials.model_construct(
        credentials=(NamedCredential.model_construct(scheme_name="Key", credential=ApiKeyCredential.model_construct(value=SecretStr(""))),)
    )
    with RawServer(lambda raw: reply()) as server:
        with pytest.raises(CredentialConfigurationError):
            run_suite(suite_of(chosen), normalized.api, server, broken)
        for wrong in ("secret", {}, [], ApiKeyCredential(value=KEY)):
            with pytest.raises(TypeError, match="credentials"):
                run_suite(suite_of(chosen), normalized.api, server, wrong)
    assert server.requests == []


def test_the_run_does_not_modify_its_inputs_and_is_deterministic() -> None:
    normalized = build_api({"/a": {"security": [{"Key": [], "QKey": []}, {"Bearer": []}]}, **PUBLIC})
    suite = generate_test_suite(normalized)
    chosen = suite_of(baseline(suite, "/a"), baseline(suite, "/public"))
    credentials = creds("Key", "QKey", "Bearer")
    before = (copy.deepcopy(normalized.api), chosen.model_dump(), credentials.model_dump())
    runs = []
    with RawServer(lambda raw: reply()) as server:
        for _ in range(2):
            runs.append(run_suite(chosen, normalized.api, server, credentials))
    assert (normalized.api, chosen.model_dump(), credentials.model_dump()) == before
    plans = [[outcome_of(run, n).authentication for n in (0, 1)] for run in runs]
    assert plans[0] == plans[1] and plans[0][0].alternative_index == 0
    assert server.requests[0] == server.requests[2] and server.requests[1] == server.requests[3]


def test_a_whole_run_result_holds_no_secret_in_any_representation() -> None:
    normalized = build_api(
        {
            "/a": {"security": [{"Key": [], "QKey": [], "CKey": []}]},
            "/b": {"security": [{"Basic": []}]},
            "/c": {"security": [{"Bearer": [], "AuthKey": []}]},
        }
    )
    suite = generate_test_suite(normalized)
    chosen = suite_of(*(baseline(suite, path) for path in ("/a", "/b", "/c")))
    with RawServer(lambda raw: reply(body=b"ok")) as server:
        result = run_suite(chosen, normalized.api, server, creds("Key", "QKey", "CKey", "Basic", "Bearer", "AuthKey"))
    assert len(server.requests) == 2  # /c is a conflict and is not sent
    no_secret(result, result.model_dump_json(), result.model_dump(mode="json"), result.results, str(result.model_dump()))


def test_a_server_that_echoes_a_credential_shows_it_in_the_stored_response() -> None:
    """Documented limitation: the response is stored as received and is not scrubbed."""
    normalized = build_api({"/a": {"security": [{"Key": []}]}})
    chosen = baseline(generate_test_suite(normalized), "/a")
    with RawServer(lambda raw: reply(headers=[("X-Echo", KEY)], body=KEY.encode())) as server:
        result = run_suite(suite_of(chosen), normalized.api, server, creds("Key"))
    response = outcome_of(result).response
    assert response.body == KEY.encode() and (b"X-Echo", KEY.encode()) in response.headers
