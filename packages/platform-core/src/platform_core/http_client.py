"""Shared HTTPX client factory with timeouts, correlation propagation, and ASGITransport injection."""

from __future__ import annotations

import os
import ssl
from contextvars import ContextVar
from typing import Any

import httpx

correlation_id_var: ContextVar[str | None] = ContextVar("platform_correlation_id", default=None)

CORRELATION_HEADER = "X-Correlation-ID"
DEFAULT_TIMEOUT_SECONDS = 10.0


def service_tls_context() -> ssl.SSLContext:
    """Honor a mounted CA bundle without inheriting proxy or client credentials."""
    return ssl.create_default_context(cafile=os.environ.get("SSL_CERT_FILE") or None)


def _build_default_headers(
    headers: dict[str, str] | None = None,
    correlation_id: str | None = None,
) -> dict[str, str]:
    merged = dict(headers or {})
    resolved_cid = correlation_id or correlation_id_var.get()
    if resolved_cid and CORRELATION_HEADER not in merged:
        merged[CORRELATION_HEADER] = resolved_cid
    return merged


def create_async_client(
    *,
    base_url: str = "",
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    transport: httpx.AsyncBaseTransport | None = None,
    asgi_app: Any | None = None,
    correlation_id: str | None = None,
    headers: dict[str, str] | None = None,
) -> httpx.AsyncClient:
    """Build an ``httpx.AsyncClient`` with standard timeouts, correlation header, and optional ASGI transport."""
    resolved_transport = transport
    if resolved_transport is None and asgi_app is not None:
        resolved_transport = httpx.ASGITransport(app=asgi_app)

    kwargs: dict[str, Any] = {
        "timeout": httpx.Timeout(timeout),
        "headers": _build_default_headers(headers=headers, correlation_id=correlation_id),
    }
    if base_url:
        kwargs["base_url"] = base_url
    if resolved_transport is not None:
        kwargs["transport"] = resolved_transport
    return httpx.AsyncClient(**kwargs)


def create_sync_client(
    *,
    base_url: str = "",
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    transport: httpx.BaseTransport | None = None,
    correlation_id: str | None = None,
    headers: dict[str, str] | None = None,
) -> httpx.Client:
    """Build a synchronous ``httpx.Client`` with standard timeouts and correlation header."""
    kwargs: dict[str, Any] = {
        "timeout": httpx.Timeout(timeout),
        "headers": _build_default_headers(headers=headers, correlation_id=correlation_id),
    }
    if base_url:
        kwargs["base_url"] = base_url
    if transport is not None:
        kwargs["transport"] = transport
    return httpx.Client(**kwargs)
