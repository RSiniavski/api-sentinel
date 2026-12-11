"""Request preparation: turns a generated test case into HTTP request data.

`prepare_case` is the one public operation: it returns a `PreparedCase` only when the URL,
the headers, the cookies and the body were all prepared, and raises RequestPreparationError
otherwise. The single-part functions are internal; no partially prepared request is exposed.
"""

from app.services.request_preparation.models import PreparedCase, PreparedRequest, RequestPreparationError
from app.services.request_preparation.prepare_case import prepare_case

__all__ = ["PreparedCase", "PreparedRequest", "RequestPreparationError", "prepare_case"]
