"""HTTP execution contracts: per-run configuration and the result of sending one prepared case.

The models are plain data; `execute_prepared_case` is the one place that talks to the network. A result says what
happened during transport and carries the actual response when there is one; it never says
whether a test passed.
"""

from app.services.http_execution.config import ExecutionConfig
from app.services.http_execution.executor import execute_prepared_case
from app.services.http_execution.models import ExecutionResult, HttpResponse, TransportFailure
from app.services.http_execution.run_models import CaseRunResult, PreparationFailure, SuiteRunResult
from app.services.http_execution.suite_execution import execute_suite

__all__ = [
    "CaseRunResult",
    "ExecutionConfig",
    "ExecutionResult",
    "HttpResponse",
    "PreparationFailure",
    "SuiteRunResult",
    "TransportFailure",
    "execute_prepared_case",
    "execute_suite",
]
