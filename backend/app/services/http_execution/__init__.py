"""HTTP execution contracts: per-run configuration and the result of sending one prepared case.

This package only defines data. It has no HTTP client and no executor yet. A result says what
happened during transport and carries the actual response when there is one; it never says
whether a test passed.
"""

from app.services.http_execution.config import ExecutionConfig
from app.services.http_execution.models import ExecutionResult, HttpResponse, TransportFailure

__all__ = ["ExecutionConfig", "ExecutionResult", "HttpResponse", "TransportFailure"]
