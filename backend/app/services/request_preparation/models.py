"""The prepared request model and the error raised when a case cannot be prepared."""

from __future__ import annotations

from app.services.openapi.models import Model, ParameterLocation
from app.services.test_generation.models import GeneratedTestCase


class PreparedRequest(Model):
    """The HTTP data of one request, ready for a later execution stage.

    Every field is required: a value is only present once a preparation step has
    produced it. `method` is the uppercase HTTP method and `url` an absolute URL
    without a fragment. `headers` and `cookies` are ordered (name, value) pairs; header
    values and cookie values are text, not wire bytes. `body` is None when the case has
    no request body.
    """

    method: str
    url: str
    headers: tuple[tuple[str, str], ...]
    cookies: tuple[tuple[str, str], ...]
    body: bytes | None


class PreparedCase(Model):
    """A fully prepared request together with the generated test case it came from.

    `request` is the complete HTTP data. `case` is the original GeneratedTestCase instance,
    retained as it is (not copied) so that a later stage can read its identity, category,
    response expectations, expected outcome, violated constraint, affected property and
    provenance. Consumers must treat `case` as read-only: the model is frozen, but nested
    dictionaries inside it are not, and it cannot be hashed. `case.case_id` is not unique
    across suites or runs. Wire data is read from `request` only, never from the logical
    `case.parameters` or `case.request_body`.
    """

    request: PreparedRequest
    case: GeneratedTestCase


class RequestPreparationError(Exception):
    """Raised when a test case cannot be prepared; no partial request is ever returned.

    `code` is a stable identifier. `case_id` is the case that failed. `location` and
    `name` identify the parameter involved, if any. `resolver_code` is the parameter
    serialization issue code, set only when the parameter is unsupported by the resolver.
    """

    def __init__(
        self,
        code: str,
        message: str,
        case_id: str,
        location: ParameterLocation | None = None,
        name: str | None = None,
        resolver_code: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.case_id = case_id
        self.location = location
        self.name = name
        self.resolver_code = resolver_code
