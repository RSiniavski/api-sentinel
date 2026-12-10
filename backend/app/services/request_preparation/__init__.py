"""Request preparation: turns a generated test case into HTTP request data.

This first slice defines the result model and the error type. The URL, path and query
part is internal (`url_preparation`); no public function returns a partially prepared
request.
"""

from app.services.request_preparation.models import PreparedRequest, RequestPreparationError

__all__ = ["PreparedRequest", "RequestPreparationError"]
