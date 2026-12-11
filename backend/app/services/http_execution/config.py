"""Per-run execution configuration.

Retries, redirect following and use of the process environment (proxy and certificate
variables) are fixed policies of the first executor, not settings, so they are not fields.
Nothing here touches the file system or the network: `ca_bundle_path` and `proxy_url` are kept
exactly as supplied, and the executor will interpret them.
"""

from __future__ import annotations

from pydantic import Field, model_validator

from app.services.openapi.models import Model


class ExecutionConfig(Model):
    """Immutable transport settings for one execution run. Timeouts are in seconds."""

    connect_timeout: float = Field(default=5.0, gt=0, allow_inf_nan=False)
    read_timeout: float = Field(default=30.0, gt=0, allow_inf_nan=False)
    write_timeout: float = Field(default=30.0, gt=0, allow_inf_nan=False)
    pool_timeout: float = Field(default=5.0, gt=0, allow_inf_nan=False)
    max_response_bytes: int = Field(default=10 * 1024 * 1024, gt=0)
    verify_tls: bool = True
    ca_bundle_path: str | None = None
    proxy_url: str | None = None
    max_connections: int = Field(default=10, gt=0)
    max_keepalive_connections: int = Field(default=10, gt=0)

    @model_validator(mode="after")
    def _keepalive_within_connections(self) -> ExecutionConfig:
        if self.max_keepalive_connections > self.max_connections:
            raise ValueError("max_keepalive_connections must not exceed max_connections")
        return self
