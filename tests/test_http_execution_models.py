"""HTTP execution contracts: configuration and result models."""

from __future__ import annotations

import math
from typing import Any, get_args

import pytest
from pydantic import ValidationError

import app.services.http_execution as package
from app.services.http_execution import ExecutionConfig, ExecutionResult, HttpResponse, TransportFailure
from app.services.http_execution.models import FailureCode, FailurePhase
from app.services.request_preparation import PreparedCase, PreparedRequest
from app.services.test_generation.models import GeneratedBody, GeneratedTestCase

MIB = 1024 * 1024


# ExecutionConfig ----------------------------------------------------------------------------------


def test_the_defaults() -> None:
    config = ExecutionConfig()
    assert (config.connect_timeout, config.read_timeout, config.write_timeout, config.pool_timeout) == (
        5.0,
        30.0,
        30.0,
        5.0,
    )
    assert config.max_response_bytes == 10 * MIB
    assert config.verify_tls is True
    assert config.ca_bundle_path is None and config.proxy_url is None
    assert (config.max_connections, config.max_keepalive_connections) == (10, 10)


def test_a_custom_configuration_is_kept_exactly() -> None:
    config = ExecutionConfig(
        connect_timeout=0.5,
        read_timeout=2,
        write_timeout=1e-3,
        pool_timeout=1e6,
        max_response_bytes=1,
        verify_tls=False,
        ca_bundle_path=" /not/checked/ca.pem ",
        proxy_url="http://user:pw@proxy.invalid:8080",
        max_connections=4,
        max_keepalive_connections=2,
    )
    assert config.connect_timeout == 0.5 and config.read_timeout == 2 and config.write_timeout == 1e-3
    assert config.pool_timeout == 1e6 and config.max_response_bytes == 1
    assert config.verify_tls is False
    assert config.ca_bundle_path == " /not/checked/ca.pem "
    assert config.proxy_url == "http://user:pw@proxy.invalid:8080"
    assert (config.max_connections, config.max_keepalive_connections) == (4, 2)


def test_tls_verification_can_be_disabled_only_explicitly() -> None:
    assert ExecutionConfig().verify_tls is True
    assert ExecutionConfig(verify_tls=False).verify_tls is False
    with pytest.raises(ValidationError):
        ExecutionConfig(verify_tls="false")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        ExecutionConfig(verify_tls=0)  # type: ignore[arg-type]


def test_the_configuration_is_frozen() -> None:
    config = ExecutionConfig()
    with pytest.raises(ValidationError):
        config.connect_timeout = 1.0  # type: ignore[misc]
    with pytest.raises(ValidationError):
        config.verify_tls = False  # type: ignore[misc]


@pytest.mark.parametrize(
    "name",
    ["total_timeout", "retries", "max_retries", "follow_redirects", "max_redirects", "trust_env", "environment", "mode", "x"],
)
def test_unknown_and_fixed_policy_fields_are_rejected(name: str) -> None:
    with pytest.raises(ValidationError) as info:
        ExecutionConfig(**{name: 1})
    assert info.value.errors()[0]["type"] == "extra_forbidden"
    assert name not in ExecutionConfig.model_fields


def test_the_field_set_is_exactly_the_approved_one() -> None:
    assert list(ExecutionConfig.model_fields) == [
        "connect_timeout",
        "read_timeout",
        "write_timeout",
        "pool_timeout",
        "max_response_bytes",
        "verify_tls",
        "ca_bundle_path",
        "proxy_url",
        "max_connections",
        "max_keepalive_connections",
    ]


TIMEOUTS = ["connect_timeout", "read_timeout", "write_timeout", "pool_timeout"]


@pytest.mark.parametrize("name", TIMEOUTS)
@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf, 0, 0.0, -0.0, -1, -1e-9])
def test_timeouts_must_be_finite_and_positive(name: str, value: float) -> None:
    with pytest.raises(ValidationError) as info:
        ExecutionConfig(**{name: value})
    assert info.value.errors()[0]["loc"] == (name,)


@pytest.mark.parametrize("name", TIMEOUTS)
@pytest.mark.parametrize("value", ["1", "1.5", None, b"1", [1], True, False])
def test_timeouts_must_be_numbers(name: str, value: Any) -> None:
    with pytest.raises(ValidationError) as info:
        ExecutionConfig(**{name: value})
    assert info.value.errors()[0]["loc"] == (name,)


@pytest.mark.parametrize("name", ["max_response_bytes", "max_connections", "max_keepalive_connections"])
@pytest.mark.parametrize("value", [True, False, 0, -1, 1.5, 2.0, "3", None, math.nan, math.inf])
def test_integer_limits_must_be_positive_integers_and_not_booleans(name: str, value: Any) -> None:
    extra = {"max_connections": 100} if name == "max_keepalive_connections" else {}
    with pytest.raises(ValidationError) as info:
        ExecutionConfig(**{name: value}, **extra)
    assert info.value.errors()[0]["loc"] == (name,)


def test_keepalive_must_not_exceed_the_connection_limit() -> None:
    assert ExecutionConfig(max_connections=3, max_keepalive_connections=3).max_keepalive_connections == 3
    assert ExecutionConfig(max_connections=3, max_keepalive_connections=1).max_connections == 3
    with pytest.raises(ValidationError, match="must not exceed"):
        ExecutionConfig(max_connections=3, max_keepalive_connections=4)
    with pytest.raises(ValidationError, match="must not exceed"):
        ExecutionConfig(max_connections=5)  # the keep-alive default of 10 is now too high
    assert ExecutionConfig(max_connections=50).max_keepalive_connections == 10


@pytest.mark.parametrize("name", ["ca_bundle_path", "proxy_url"])
@pytest.mark.parametrize("value", [1, b"x", ["x"], True])
def test_path_and_proxy_must_be_strings_or_none(name: str, value: Any) -> None:
    with pytest.raises(ValidationError) as info:
        ExecutionConfig(**{name: value})
    assert info.value.errors()[0]["loc"] == (name,)


def test_equal_configurations_compare_equal() -> None:
    assert ExecutionConfig() == ExecutionConfig(connect_timeout=5.0)
    assert ExecutionConfig() != ExecutionConfig(verify_tls=False)


# HttpResponse -------------------------------------------------------------------------------------


def response(**changes: Any) -> HttpResponse:
    values: dict[str, Any] = {
        "status_code": 200,
        "reason_phrase": "OK",
        "http_version": "HTTP/1.1",
        "headers": ((b"Content-Type", b"application/json"),),
        "body": b"{}",
        "url": "https://api.example.com/v1/items",
        "elapsed_seconds": 0.25,
        "body_complete": True,
    }
    values.update(changes)
    return HttpResponse(**values)


def test_a_complete_response() -> None:
    value = response()
    assert (value.status_code, value.reason_phrase, value.http_version) == (200, "OK", "HTTP/1.1")
    assert value.body == b"{}" and value.body_complete is True and value.elapsed_seconds == 0.25
    assert value.url == "https://api.example.com/v1/items"


def test_a_partial_response_keeps_what_was_read() -> None:
    value = response(body=b'{"a":', body_complete=False)
    assert value.body == b'{"a":' and value.body_complete is False and value.status_code == 200


def test_an_empty_body_and_an_empty_reason_phrase_are_valid() -> None:
    value = response(status_code=204, reason_phrase="", body=b"")
    assert value.body == b"" and value.reason_phrase == "" and value.body_complete is True


def test_a_binary_body_is_kept_byte_for_byte() -> None:
    body = bytes(range(256)) + b"\xff\xfe\x00\x80"
    value = response(body=body, headers=((b"Content-Type", b"application/octet-stream"),))
    assert value.body == body and isinstance(value.body, bytes)


def test_headers_keep_duplicates_order_case_and_raw_bytes() -> None:
    headers = (
        (b"Set-Cookie", b"a=1"),
        (b"X-B", b"\xe9\xff"),
        (b"set-cookie", b"b=2"),
        (b"Set-Cookie", b"a=1"),
        (b"X-Empty", b""),
    )
    assert response(headers=headers).headers == headers
    assert response(headers=()).headers == ()


@pytest.mark.parametrize("status", [100, 101, 200, 204, 301, 404, 418, 500, 503, 599])
def test_valid_status_codes(status: int) -> None:
    assert response(status_code=status).status_code == status


@pytest.mark.parametrize("status", [0, 99, 600, 1000, -200, 200.0, "200", None, True])
def test_invalid_status_codes(status: Any) -> None:
    with pytest.raises(ValidationError) as info:
        response(status_code=status)
    assert info.value.errors()[0]["loc"] == ("status_code",)


@pytest.mark.parametrize("elapsed", [0, 0.0, 1e-9, 12.5, 3600])
def test_valid_elapsed_times(elapsed: float) -> None:
    assert response(elapsed_seconds=elapsed).elapsed_seconds == elapsed


@pytest.mark.parametrize("elapsed", [-0.001, -1, math.nan, math.inf, -math.inf, "1", None, True])
def test_invalid_elapsed_times(elapsed: Any) -> None:
    with pytest.raises(ValidationError) as info:
        response(elapsed_seconds=elapsed)
    assert info.value.errors()[0]["loc"] == ("elapsed_seconds",)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("body", "text"),
        ("body", None),
        ("body", [1]),
        ("headers", (("a", "b"),)),
        ("headers", ((b"a",),)),
        ("headers", ((b"a", b"b", b"c"),)),
        ("headers", [(b"a", b"b")]),
        ("headers", {b"a": b"b"}),
        ("headers", ((b"a", None),)),
        ("body_complete", 1),
        ("body_complete", "true"),
        ("reason_phrase", b"OK"),
        ("http_version", 1.1),
        ("url", b"x"),
    ],
)
def test_wrong_field_types_are_rejected(field: str, value: Any) -> None:
    with pytest.raises(ValidationError) as info:
        response(**{field: value})
    assert info.value.errors()[0]["loc"][0] == field


def test_the_response_is_frozen_closed_and_complete() -> None:
    value = response()
    with pytest.raises(ValidationError):
        value.status_code = 500  # type: ignore[misc]
    with pytest.raises(ValidationError):
        value.body = b""  # type: ignore[misc]
    with pytest.raises(ValidationError) as info:
        response(redirects=())
    assert info.value.errors()[0]["type"] == "extra_forbidden"
    with pytest.raises(ValidationError) as info:
        HttpResponse(status_code=200)  # type: ignore[call-arg]
    assert {error["type"] for error in info.value.errors()} == {"missing"}
    assert list(HttpResponse.model_fields) == [
        "status_code",
        "reason_phrase",
        "http_version",
        "headers",
        "body",
        "url",
        "elapsed_seconds",
        "body_complete",
    ]


# TransportFailure ---------------------------------------------------------------------------------

CODES = [
    "request_not_sendable",
    "dns_resolution_failed",
    "connection_failed",
    "connect_timeout",
    "read_timeout",
    "write_timeout",
    "pool_timeout",
    "total_timeout",
    "tls_certificate_invalid",
    "tls_error",
    "protocol_error",
    "response_decoding_failed",
    "response_too_large",
    "transport_error",
]
PHASES = ["prepare", "connect", "send", "receive"]


MESSAGES = {
    "request_not_sendable": "The prepared request could not be sent.",
    "dns_resolution_failed": "The host name could not be resolved.",
    "connection_failed": "The connection to the host failed.",
    "connect_timeout": "The connection was not established in time.",
    "read_timeout": "Reading the response timed out.",
    "write_timeout": "Sending the request timed out.",
    "pool_timeout": "No connection became available in time.",
    "total_timeout": "The request exceeded its total time limit.",
    "tls_certificate_invalid": "The server certificate could not be verified.",
    "tls_error": "The TLS connection failed.",
    "protocol_error": "The HTTP exchange was invalid or interrupted.",
    "response_decoding_failed": "The response content could not be decoded.",
    "response_too_large": "The response body exceeded the size limit.",
    "transport_error": "The request failed for an unspecified transport reason.",
}


def failure(**changes: Any) -> TransportFailure:
    values: dict[str, Any] = {
        "code": "connect_timeout",
        "exception_type": "ConnectTimeout",
        "phase": "connect",
    }
    values.update(changes)
    values.setdefault("message", MESSAGES.get(values["code"], "unused"))
    return TransportFailure(**values)


def test_the_supported_codes_are_exactly_the_approved_set() -> None:
    assert list(get_args(FailureCode)) == CODES


def test_the_supported_phases_are_exactly_the_explicit_set() -> None:
    assert list(get_args(FailurePhase)) == PHASES


@pytest.mark.parametrize("code", CODES)
def test_every_code_is_accepted(code: str) -> None:
    assert failure(code=code).code == code


@pytest.mark.parametrize("code", ["", "Connect_Timeout", "timeout", "connect-timeout", "unknown", None, 1, b"tls_error"])
def test_an_unknown_code_is_rejected(code: Any) -> None:
    with pytest.raises(ValidationError) as info:
        failure(code=code)
    assert info.value.errors()[0]["loc"] == ("code",)


@pytest.mark.parametrize("phase", PHASES)
def test_every_phase_is_accepted(phase: str) -> None:
    assert failure(phase=phase).phase == phase


@pytest.mark.parametrize("phase", ["", "Send", "prepared", "sending", "response", None, 1])
def test_an_unknown_phase_is_rejected(phase: Any) -> None:
    with pytest.raises(ValidationError) as info:
        failure(phase=phase)
    assert info.value.errors()[0]["loc"] == ("phase",)


def test_the_fixed_messages_are_exactly_the_approved_table() -> None:
    from app.services.http_execution.models import _FAILURE_MESSAGES

    assert _FAILURE_MESSAGES == MESSAGES
    assert set(MESSAGES) == set(CODES)
    assert len(set(MESSAGES.values())) == len(CODES)


@pytest.mark.parametrize("code", CODES)
def test_every_code_accepts_exactly_its_own_fixed_message(code: str) -> None:
    value = TransportFailure(code=code, message=MESSAGES[code], phase="send")
    assert value.message == MESSAGES[code]
    assert failure(code=code).message == MESSAGES[code]


@pytest.mark.parametrize("code", CODES)
def test_a_message_that_belongs_to_another_code_is_rejected(code: str) -> None:
    other = next(c for c in CODES if c != code)
    with pytest.raises(ValidationError) as info:
        failure(code=code, message=MESSAGES[other])
    error = info.value.errors()[0]
    assert error["loc"] == ("message",) and error["type"] == "value_error"
    assert "fixed message" in error["msg"]


@pytest.mark.parametrize(
    "message",
    [
        "Connection refused",
        "The connection was not established in time",  # missing final period
        "the connection was not established in time.",
        "The connection was not established in time. ",
        " The connection was not established in time.",
        "The connection was not established in time.\n",
        "The connection was not established in time. https://api.example.com/v1/items?token=secret",
        "https://user:password@api.example.com/items?api_key=abc",
        "HTTPSConnectionPool(host='api.example.com', port=443): Max retries exceeded",
        "Authorization: Bearer abc123",
        "Cookie: sid=abc",
        "[Errno -2] Name or service not known",
        "The connection was not established in time.?key=1",
    ],
)
def test_any_other_message_is_rejected_for_the_code(message: str) -> None:
    with pytest.raises(ValidationError) as info:
        failure(code="connect_timeout", message=message)
    error = info.value.errors()[0]
    assert error["loc"] == ("message",) and error["type"] == "value_error"


def test_a_rejected_message_is_not_echoed_in_the_validation_error_text() -> None:
    secret = "https://user:password@api.example.com/items?api_key=SECRET-TOKEN"
    with pytest.raises(ValidationError) as info:
        failure(message=secret)
    assert "SECRET-TOKEN" not in info.value.errors()[0]["msg"]


@pytest.mark.parametrize("bad", [None, b"m", 1, ["m"]])
def test_the_message_must_be_a_string(bad: Any) -> None:
    with pytest.raises(ValidationError) as info:
        failure(message=bad)
    error = info.value.errors()[0]
    assert error["loc"] == ("message",) and error["type"] in {"string_type", "missing"}


def test_an_empty_message_is_rejected_for_every_code() -> None:
    for code in CODES:
        with pytest.raises(ValidationError) as info:
            failure(code=code, message="")
        assert info.value.errors()[0]["loc"] == ("message",)


def test_a_message_is_required() -> None:
    with pytest.raises(ValidationError) as info:
        TransportFailure(code="tls_error", phase="send")  # type: ignore[call-arg]
    assert [(e["loc"], e["type"]) for e in info.value.errors()] == [(("message",), "missing")]


def test_an_invalid_code_is_reported_without_a_second_message_error() -> None:
    with pytest.raises(ValidationError) as info:
        TransportFailure(code="unknown", message="anything", phase="send")  # type: ignore[arg-type]
    assert [e["loc"] for e in info.value.errors()] == [("code",)]


@pytest.mark.parametrize(
    "name",
    [
        "ConnectTimeout",
        "ReadTimeout",
        "ConnectError",
        "socket.gaierror",
        "ssl.SSLCertVerificationError",
        "httpx.ConnectError",
        "httpx._exceptions.ConnectError",
        "a",
        "_Private",
        "Error2",
        "pkg.sub.module.Class_Name",
    ],
)
def test_valid_simple_and_dotted_exception_types_are_accepted(name: str) -> None:
    assert failure(exception_type=name).exception_type == name


def test_exception_type_none_is_accepted_and_is_the_default() -> None:
    assert failure(exception_type=None).exception_type is None
    assert TransportFailure(code="tls_error", message=MESSAGES["tls_error"], phase="send").exception_type is None


@pytest.mark.parametrize(
    "bad",
    [
        "",
        " ",
        "Connect Timeout",
        " ConnectTimeout",
        "ConnectTimeout ",
        "ConnectTimeout\n",
        "\tConnectTimeout",
        "httpx. ConnectError",
        ".ConnectError",
        "httpx.",
        "httpx..ConnectError",
        "1Error",
        "httpx.1Error",
        "Connect-Timeout",
        "Connect:Timeout",
        "httpx:ConnectError",
        "ConnectError()",
        "<class 'httpx.ConnectError'>",
        "ConnectError('boom')",
        "connection refused by host",
        "Connection refused.",
        "https://api.example.com/items",
        "http://user:pass@host/x",
        "api.example.com/items?token=abc",
        "ConnectError?token=abc",
        "ConnectError#fragment",
        "user:pass@host",
        "ConnectError/../x",
        "Ünicode",
        "ConnéctError",
        "ＣonnectError",
    ],
)
def test_arbitrary_text_urls_and_non_names_are_rejected_as_exception_types(bad: str) -> None:
    with pytest.raises(ValidationError) as info:
        failure(exception_type=bad)
    error = info.value.errors()[0]
    assert error["loc"] == ("exception_type",) and error["type"] == "value_error"


def test_a_rejected_exception_type_is_not_echoed_in_the_validation_error_text() -> None:
    with pytest.raises(ValidationError) as info:
        failure(exception_type="https://user:password@host/?api_key=SECRET-TOKEN")
    assert "SECRET-TOKEN" not in info.value.errors()[0]["msg"]


@pytest.mark.parametrize("bad", [ConnectionError("secret"), b"ConnectTimeout", 1, ["ConnectTimeout"], ConnectionError])
def test_exception_type_cannot_be_an_exception_or_a_non_string(bad: Any) -> None:
    with pytest.raises(ValidationError) as info:
        failure(exception_type=bad)
    error = info.value.errors()[0]
    assert error["loc"] == ("exception_type",) and error["type"] == "string_type"


SECRETS = (
    "https://user:PASSWORD123@api.example.com/items?api_key=QUERYSECRET&x=1",
    "api.example.com/items?token=QUERYSECRET",
    "Authorization: Bearer TOKEN-abc123",
    "Bearer TOKEN-abc123",
)
SECRET_PARTS = ("PASSWORD123", "QUERYSECRET", "TOKEN-abc123")
BAD_FIELDS = ("message", "exception_type", "code", "phase")


def _rejected(field: str, secret: str) -> ValidationError:
    values: dict[str, Any] = {"code": "tls_error", "message": MESSAGES["tls_error"], "phase": "send"}
    values[field] = secret
    with pytest.raises(ValidationError) as info:
        TransportFailure(**values)
    return info.value


@pytest.mark.parametrize("secret", SECRETS)
@pytest.mark.parametrize("field", BAD_FIELDS)
def test_a_rejected_value_is_not_in_the_rendered_validation_error(field: str, secret: str) -> None:
    error = _rejected(field, secret)
    for rendered in (str(error), repr(error)):
        assert not any(part in rendered for part in SECRET_PARTS)
        assert "input_value" not in rendered
    assert error.errors()[0]["loc"] == (field,)


@pytest.mark.parametrize("secret", SECRETS)
def test_an_unknown_field_value_is_not_in_the_rendered_validation_error(secret: str) -> None:
    with pytest.raises(ValidationError) as info:
        TransportFailure(code="tls_error", message=MESSAGES["tls_error"], phase="send", url=secret)  # type: ignore[call-arg]
    assert not any(part in str(info.value) for part in SECRET_PARTS)
    assert info.value.errors()[0]["type"] == "extra_forbidden"


def test_the_error_locations_and_types_are_unchanged_by_hiding_the_input() -> None:
    secret = SECRETS[0]
    assert [(e["loc"], e["type"]) for e in _rejected("message", secret).errors()] == [(("message",), "value_error")]
    assert [(e["loc"], e["type"]) for e in _rejected("exception_type", secret).errors()] == [
        (("exception_type",), "value_error")
    ]
    assert [(e["loc"], e["type"]) for e in _rejected("code", secret).errors()] == [(("code",), "literal_error")]
    assert [(e["loc"], e["type"]) for e in _rejected("phase", secret).errors()] == [(("phase",), "literal_error")]


def test_the_structured_errors_still_hold_the_input_unless_it_is_excluded() -> None:
    """A known limitation: hide_input_in_errors only affects the rendered text.

    errors() and json() return the rejected input by default; a consumer must not log them
    unless it passes include_input=False.
    """
    secret = SECRETS[0]
    error = _rejected("message", secret)
    assert error.errors()[0]["input"] == secret
    assert "PASSWORD123" in error.json()
    assert all("input" not in item for item in error.errors(include_input=False))
    assert not any(part in error.json(include_input=False) for part in SECRET_PARTS)
    assert not any(part in str(item) for item in error.errors(include_input=False) for part in SECRET_PARTS)


def test_only_transport_failure_hides_the_input_and_the_base_model_is_unchanged() -> None:
    from app.services.openapi.models import Model

    assert TransportFailure.model_config.get("hide_input_in_errors") is True
    assert "hide_input_in_errors" not in Model.model_config
    for other in (ExecutionConfig, HttpResponse, ExecutionResult):
        assert "hide_input_in_errors" not in other.model_config


def test_the_failure_keeps_its_strict_frozen_and_closed_configuration() -> None:
    config = TransportFailure.model_config
    assert (config.get("strict"), config.get("frozen"), config.get("extra")) == (True, True, "forbid")


def test_validation_reports_both_a_wrong_message_and_a_wrong_exception_type() -> None:
    with pytest.raises(ValidationError) as info:
        failure(message="Boom", exception_type="not a name")
    assert sorted(e["loc"] for e in info.value.errors()) == [("exception_type",), ("message",)]


def test_the_failure_is_frozen_and_closed_and_holds_no_request_or_response_data() -> None:
    value = failure()
    with pytest.raises(ValidationError):
        value.code = "tls_error"  # type: ignore[misc]
    for name in ("exception", "url", "headers", "cookies", "body", "response", "request", "traceback"):
        with pytest.raises(ValidationError) as info:
            failure(**{name: "x"})
        assert info.value.errors()[0]["type"] == "extra_forbidden"
    assert list(TransportFailure.model_fields) == ["code", "message", "exception_type", "phase"]


# ExecutionResult ----------------------------------------------------------------------------------


def prepared(case_id: str = "case-1") -> PreparedCase:
    case = GeneratedTestCase(
        case_id=case_id,
        category="negative",
        path="/items/{id}",
        method="post",
        parameters=(),
        request_body=GeneratedBody(media_type="application/json", value=None),
        security=None,
        response_expectations=(),
        provenance=("p",),
        expected_outcome="request_rejection_status_unspecified",
        violated_constraint="type",
        affected_property="/a",
    )
    request = PreparedRequest(
        method="POST",
        url="https://api.example.com/v1/items/1",
        headers=(("Content-Type", "application/json"),),
        cookies=(),
        body=b"null",
    )
    return PreparedCase(request=request, case=case)


def test_a_complete_response_is_valid() -> None:
    result = ExecutionResult(prepared=prepared(), response=response())
    assert result.response is not None and result.response.body_complete is True
    assert result.failure is None


@pytest.mark.parametrize("status", [400, 404, 422, 500, 503])
def test_an_http_error_status_with_a_complete_body_is_a_response_and_not_a_failure(status: int) -> None:
    result = ExecutionResult(prepared=prepared(), response=response(status_code=status, body=b"error"))
    assert result.response is not None and result.response.status_code == status
    assert result.failure is None


def test_a_partial_response_with_its_failure_is_valid_and_keeps_the_metadata() -> None:
    partial = response(body=b"abc", body_complete=False, status_code=503)
    stopped = failure(code="read_timeout", phase="receive", exception_type="ReadTimeout")
    result = ExecutionResult(prepared=prepared(), response=partial, failure=stopped)
    assert result.response is partial or result.response == partial
    assert result.response is not None and result.response.status_code == 503 and result.response.body == b"abc"
    assert result.failure == stopped


def test_a_size_limit_gives_a_partial_response_with_response_too_large() -> None:
    result = ExecutionResult(
        prepared=prepared(),
        response=response(body=b"x" * 10, body_complete=False),
        failure=failure(code="response_too_large", phase="receive", exception_type=None),
    )
    assert result.failure is not None and result.failure.code == "response_too_large"


def test_a_failure_without_a_response_is_valid() -> None:
    result = ExecutionResult(prepared=prepared(), failure=failure())
    assert result.response is None and result.failure is not None


@pytest.mark.parametrize(
    "arguments",
    [
        {},
        {"response": None, "failure": None},
        {"response": response(), "failure": failure()},
        {"response": response(body_complete=False)},
        {"response": response(body_complete=False), "failure": None},
    ],
)
def test_invalid_state_combinations_are_rejected(arguments: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        ExecutionResult(prepared=prepared(), **arguments)


def test_the_invalid_states_have_distinct_messages() -> None:
    with pytest.raises(ValidationError, match="a result needs a response"):
        ExecutionResult(prepared=prepared())
    with pytest.raises(ValidationError, match="complete response cannot have a failure"):
        ExecutionResult(prepared=prepared(), response=response(), failure=failure())
    with pytest.raises(ValidationError, match="partial response needs the failure"):
        ExecutionResult(prepared=prepared(), response=response(body_complete=False))


def test_the_prepared_case_is_retained_unchanged() -> None:
    case = prepared("case-xyz")
    result = ExecutionResult(prepared=case, failure=failure())
    assert result.prepared is case
    assert result.prepared.case.case_id == "case-xyz"
    assert result.prepared.case.expected_outcome == "request_rejection_status_unspecified"
    assert result.prepared.request.body == b"null"


def test_results_for_the_same_case_id_are_independent_values() -> None:
    first = ExecutionResult(prepared=prepared(), response=response())
    second = ExecutionResult(prepared=prepared(), failure=failure())
    assert first.prepared.case.case_id == second.prepared.case.case_id
    assert first != second


def test_the_result_is_frozen_closed_and_strict() -> None:
    result = ExecutionResult(prepared=prepared(), response=response())
    with pytest.raises(ValidationError):
        result.failure = failure()  # type: ignore[misc]
    with pytest.raises(ValidationError):
        result.response = None  # type: ignore[misc]
    with pytest.raises(ValidationError) as info:
        ExecutionResult(prepared=prepared(), response=response(), passed=True)  # type: ignore[call-arg]
    assert info.value.errors()[0]["type"] == "extra_forbidden"
    for bad in ({"prepared": "case"}, {"prepared": None}):
        with pytest.raises(ValidationError):
            ExecutionResult(response=response(), **bad)
    with pytest.raises(ValidationError):
        ExecutionResult(prepared=prepared(), response="200")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        ExecutionResult(prepared=prepared(), failure="timeout")  # type: ignore[arg-type]
    assert list(ExecutionResult.model_fields) == ["prepared", "response", "failure", "authentication"]


# Package ----------------------------------------------------------------------------------------


def test_the_package_exports_only_the_public_names() -> None:
    assert sorted(package.__all__) == [
        "ApiKeyCredential",
        "AppliedScheme",
        "AuthenticationCredentials",
        "AuthenticationPlan",
        "BasicCredential",
        "BearerCredential",
        "CaseRunResult",
        "CredentialConfigurationError",
        "ExecutionConfig",
        "ExecutionResult",
        "HttpResponse",
        "NamedCredential",
        "PreparationFailure",
        "SuiteRunResult",
        "TransportFailure",
        "execute_prepared_case",
        "execute_suite",
    ]
    for name in package.__all__:
        assert hasattr(package, name)
    assert not hasattr(package, "FailureCode") and not hasattr(package, "_valid_state")


def test_the_package_does_not_import_an_http_client() -> None:
    import app.services.http_execution.config as config_module
    import app.services.http_execution.models as models_module

    for module in (package, config_module, models_module):
        names = {name for name in vars(module) if not name.startswith("__")}
        assert not names & {"httpx", "requests", "aiohttp", "urllib3", "socket", "ssl"}
