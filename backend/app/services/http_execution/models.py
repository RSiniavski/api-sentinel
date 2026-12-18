"""Transport-level result models: the response, the failure, and the result of one send."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import ConfigDict, Field, ValidationInfo, field_validator, model_validator

from app.services.http_execution.authentication import AuthenticationPlan
from app.services.openapi.models import Model
from app.services.request_preparation import PreparedCase

FailureCode = Literal[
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
FailurePhase = Literal["prepare", "connect", "send", "receive"]

# The one message each code may carry. The texts are fixed and describe the kind of failure
# only: they never hold a URL, a host, a header, a value or the text of a client exception.
_FAILURE_MESSAGES: dict[str, str] = {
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
# A class name, or dotted qualified name, made of ASCII identifier parts and nothing else.
_EXCEPTION_TYPE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*")


class HttpResponse(Model):
    """The response as received, without interpretation.

    `headers` keep order and duplicates, as bytes. `body` is the raw bytes read, which may be
    empty or binary and is never decoded here. `body_complete` is False when the body stopped
    early (for example a read timeout or the size limit), so `body` is then partial. Redirects
    are not followed, so `url` is the URL this response answered, not a redirect target.
    """

    status_code: int = Field(ge=100, le=599)
    reason_phrase: str
    http_version: str
    headers: tuple[tuple[bytes, bytes], ...]
    body: bytes
    url: str
    elapsed_seconds: float = Field(ge=0, allow_inf_nan=False)
    body_complete: bool


class TransportFailure(Model):
    """A transport-level failure, described without any request or response data.

    `message` must be exactly the fixed text assigned to `code`, so it can never carry the text
    of a client exception, a URL or a credential. `exception_type` is None or only a class name
    (`ConnectTimeout`) or a dotted qualified name (`httpx.ConnectError`); no exception object or
    exception text is stored. `total_timeout` is reserved and not produced yet.
    """

    # Inherits strict, frozen and extra="forbid" from Model; this only keeps a rejected input
    # value out of the rendered ValidationError text (str and repr). It does not change
    # ValidationError.errors(), which still returns the input.
    model_config = ConfigDict(hide_input_in_errors=True)

    code: FailureCode
    message: str = Field(min_length=1)
    exception_type: str | None = None
    phase: FailurePhase

    @field_validator("message")
    @classmethod
    def _message_matches_code(cls, value: str, info: ValidationInfo) -> str:
        code = info.data.get("code")
        if code is not None and value != _FAILURE_MESSAGES[code]:
            raise ValueError("message must be the fixed message of the failure code")
        return value

    @field_validator("exception_type")
    @classmethod
    def _exception_type_is_a_name(cls, value: str | None) -> str | None:
        if value is not None and _EXCEPTION_TYPE.fullmatch(value) is None:
            raise ValueError("exception_type must be a class name or a dotted qualified name")
        return value


class ExecutionResult(Model):
    """What happened when one prepared case was sent.

    Exactly one of three states is valid: a complete response and no failure; a partial
    response (`body_complete` False) with the failure that stopped the body; or a failure and
    no response. An HTTP error status with a complete body is a response, not a failure.

    `authentication` is the non-secret record of the authentication applied to the request (None
    when no authentication was involved). `prepared` never holds credentials. The response is
    stored as received: a server may echo a credential in it.
    """

    prepared: PreparedCase
    response: HttpResponse | None = None
    failure: TransportFailure | None = None
    authentication: AuthenticationPlan | None = None

    @model_validator(mode="after")
    def _valid_state(self) -> ExecutionResult:
        if self.response is None:
            if self.failure is None:
                raise ValueError("a result needs a response, a failure, or both for a partial response")
        elif self.response.body_complete:
            if self.failure is not None:
                raise ValueError("a complete response cannot have a failure")
        elif self.failure is None:
            raise ValueError("a partial response needs the failure that stopped it")
        return self
