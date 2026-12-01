"""FastAPI security headers, strict CORS policy, and X-Correlation-ID middleware."""

from __future__ import annotations

import os
import re
import uuid

from fastapi import Request, Response
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint

from platform_core.config import get_environment
from platform_core.http_client import CORRELATION_HEADER, correlation_id_var

_SAFE_CID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")

DEFAULT_DEV_CORS_ORIGINS: tuple[str, ...] = (
    "http://localhost:8501",
    "http://127.0.0.1:8501",
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:3000",
    "http://127.0.0.1:3000",
)

DEFAULT_CSP = (
    "default-src 'self'; "
    "frame-ancestors 'none'; "
    "object-src 'none'; "
    "base-uri 'self'"
)


def build_cors_origins() -> list[str]:
    """Return allowed CORS origins strictly in ``development``; always ``[]`` outside development."""
    if get_environment() != "development":
        return []
    raw = os.getenv("CORS_ORIGINS", "").strip()
    if raw:
        return [origin.strip() for origin in raw.split(",") if origin.strip()]
    return list(DEFAULT_DEV_CORS_ORIGINS)


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Attach standard security headers (nosniff, DENY, no-store, strict CSP, prod HSTS)."""

    def __init__(
        self,
        app,
        *,
        csp: str = DEFAULT_CSP,
        enable_hsts: bool | None = None,
    ) -> None:
        super().__init__(app)
        self.csp = csp
        self.enable_hsts = enable_hsts

    async def dispatch(
        self,
        request: Request,
        call_next: RequestResponseEndpoint,
    ) -> Response:
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Cache-Control", "no-store")
        response.headers.setdefault("Content-Security-Policy", self.csp)
        use_hsts = (
            self.enable_hsts
            if self.enable_hsts is not None
            else get_environment() == "production"
        )
        if use_hsts:
            response.headers.setdefault(
                "Strict-Transport-Security",
                "max-age=31536000; includeSubDomains",
            )
        return response


class CorrelationIDMiddleware(BaseHTTPMiddleware):
    """Accept or generate ``X-Correlation-ID``, bind to contextvar, and echo on response."""

    async def dispatch(
        self,
        request: Request,
        call_next: RequestResponseEndpoint,
    ) -> Response:
        incoming = request.headers.get(CORRELATION_HEADER, "").strip()
        cid = incoming if _SAFE_CID_RE.fullmatch(incoming) else str(uuid.uuid4())
        request.state.correlation_id = cid
        token = correlation_id_var.set(cid)
        try:
            response = await call_next(request)
        finally:
            correlation_id_var.reset(token)
        response.headers[CORRELATION_HEADER] = cid
        return response
