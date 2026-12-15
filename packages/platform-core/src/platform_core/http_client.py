"""Shared HTTPX client factory with timeouts, correlation propagation, and ASGITransport injection."""

from __future__ import annotations

import asyncio
import os
import ssl
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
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


class _BorrowedTransport(httpx.AsyncBaseTransport):
    """Forward requests without transferring ownership of the underlying pool."""

    def __init__(self, transport: httpx.AsyncHTTPTransport) -> None:
        self._transport = transport

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return await self._transport.handle_async_request(request)

    async def aclose(self) -> None:
        # The application lifespan closes the pool after outstanding requests complete.
        pass


class ServiceTransportPool:
    """One direct HTTP transport per application loop and mounted trust configuration.

    Only use for internal service calls. Each operation gets a fresh AsyncClient
    with its own cookies and headers. Outside an ASGI lifespan use a one-shot client.
    """

    def __init__(self, max_operations: int = 8) -> None:
        if max_operations < 1:
            raise ValueError("max_operations must be positive")
        # A monitoring operation can issue a status and readiness request together.
        self._limit = 2 * max_operations
        self._slots: dict[asyncio.AbstractEventLoop, asyncio.Semaphore] = {}
        self._active: dict[asyncio.AbstractEventLoop, _BorrowedTransport] = {}

    @asynccontextmanager
    async def lifespan(self) -> AsyncIterator[None]:
        loop = asyncio.get_running_loop()
        if loop in self._active:
            raise RuntimeError("Service transport already started on this loop")
        async with httpx.AsyncHTTPTransport(
            verify=service_tls_context(),
            trust_env=False,
            limits=httpx.Limits(max_connections=self._limit, max_keepalive_connections=self._limit, keepalive_expiry=15),
        ) as transport:
            self._active[loop] = _BorrowedTransport(transport)
            self._slots[loop] = asyncio.Semaphore(self._limit // 2)
            try:
                yield
            finally:
                del self._slots[loop]
                del self._active[loop]

    def borrow(self) -> httpx.AsyncBaseTransport | None:
        return self._active.get(asyncio.get_running_loop())


    @asynccontextmanager
    async def client(
        self, *, base_url: str = "", timeout: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> AsyncIterator[httpx.AsyncClient]:
        """Queue callers fairly before dispatching concurrent requests to HTTPX."""
        slots = self._slots.get(asyncio.get_running_loop())
        if slots is not None:
            try:
                await asyncio.wait_for(slots.acquire(), timeout=timeout)
            except asyncio.TimeoutError as exc:
                raise httpx.PoolTimeout("Service connection budget exhausted") from exc
        try:
            async with create_async_client(base_url=base_url, timeout=timeout, transport=self.borrow()) as client:
                yield client
        finally:
            if slots is not None:
                slots.release()
