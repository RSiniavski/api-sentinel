"""Atomic preparation of one generated test case into a PreparedCase.

The parts are prepared by the existing internal components in a fixed order, so that the
first failure is always the same one for the same input:

1. URL and query (checks the method, then the endpoint identity, the base URL, the path
   template and the path and query parameters)
2. headers, then cookies
3. body

When a body exists, `("Content-Type", media type)` is appended after every parameter header;
the media type is the one body preparation returns, unchanged. No `Accept` or other header
is added. A RequestPreparationError from any part propagates unchanged, and nothing is
built or returned before every part has succeeded.
"""

from __future__ import annotations

from app.services.openapi.parameter_serialization import EndpointParameterSerialization
from app.services.request_preparation.body_preparation import _prepare_body
from app.services.request_preparation.header_cookie_preparation import _prepare_headers_and_cookies
from app.services.request_preparation.models import PreparedCase, PreparedRequest
from app.services.request_preparation.url_preparation import _prepare_url
from app.services.test_generation.models import GeneratedTestCase


def prepare_case(case: GeneratedTestCase, serialization: EndpointParameterSerialization, base_url: str) -> PreparedCase:
    """The prepared request of `case`, together with `case` itself (the same instance).

    Raises RequestPreparationError, unchanged, for the first part that fails; a wrong
    argument type raises TypeError.
    """
    url = _prepare_url(case, serialization, base_url)
    headers, cookies = _prepare_headers_and_cookies(case, serialization)
    body = _prepare_body(case)
    if body is not None:
        headers = (*headers, ("Content-Type", body.content_type))
    request = PreparedRequest(
        method=case.method.upper(),
        url=url,
        headers=headers,
        cookies=cookies,
        body=None if body is None else body.content,
    )
    return PreparedCase(request=request, case=case)
