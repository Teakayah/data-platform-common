"""FastAPI security headers, strict CORS policy, and X-Correlation-ID middleware."""

from __future__ import annotations

import os
import re
import uuid
from pathlib import Path
from typing import Sequence

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint

from platform_core.config import get_environment
from platform_core.http_client import CORRELATION_HEADER, correlation_id_var

_SAFE_CID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_THEME_MODES = frozenset({"system", "light", "dark"})

DEFAULT_DEV_CORS_ORIGINS: tuple[str, ...] = (
    "http://localhost:8501",
    "http://127.0.0.1:8501",
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:3000",
    "http://127.0.0.1:3000",
)

DEFAULT_CORS_ALLOW_HEADERS: tuple[str, ...] = (
    "Authorization",
    "Content-Type",
    "Accept",
    "X-Simulate-Groups",
    "X-CSRF-Token",
    "X-Correlation-ID",
    "X-Target-Environment",
    "Idempotency-Key",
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
    """Attach standard security headers (nosniff, DENY, no-store, strict CSP, prod HSTS, optional policies)."""

    def __init__(
        self,
        app,
        *,
        csp: str = DEFAULT_CSP,
        enable_hsts: bool | None = None,
        referrer_policy: str | None = "strict-origin-when-cross-origin",
        permissions_policy: str | None = None,
    ) -> None:
        super().__init__(app)
        self.csp = csp
        self.enable_hsts = enable_hsts
        self.referrer_policy = referrer_policy
        self.permissions_policy = permissions_policy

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
        if self.referrer_policy:
            response.headers.setdefault("Referrer-Policy", self.referrer_policy)
        if self.permissions_policy:
            response.headers.setdefault("Permissions-Policy", self.permissions_policy)
        use_hsts = (
            self.enable_hsts
            if self.enable_hsts is not None
            else get_environment() != "development"
        )
        if use_hsts:
            response.headers.setdefault(
                "Strict-Transport-Security",
                "max-age=31536000; includeSubDomains",
            )
        return response


def resolve_correlation_id(candidate: str | None) -> str:
    """Return ``candidate`` if safe and bounded, otherwise generate a UUID4 string."""
    val = (candidate or "").strip()
    if val and _SAFE_CID_RE.fullmatch(val):
        return val
    return str(uuid.uuid4())


def resolve_request_correlation_id(
    request: Request,
    response: Response | None = None,
) -> str:
    """Resolve and bind the request's ``X-Correlation-ID``, echoing onto ``response`` when given."""
    existing = getattr(request.state, "correlation_id", None) or correlation_id_var.get()
    cid = str(existing) if existing else resolve_correlation_id(request.headers.get(CORRELATION_HEADER))
    request.state.correlation_id = cid
    if response is not None:
        response.headers[CORRELATION_HEADER] = cid
    return cid


class CorrelationIDMiddleware(BaseHTTPMiddleware):
    """Accept or generate ``X-Correlation-ID``, bind to contextvar, and echo on response."""

    async def dispatch(
        self,
        request: Request,
        call_next: RequestResponseEndpoint,
    ) -> Response:
        cid = resolve_correlation_id(request.headers.get(CORRELATION_HEADER))
        request.state.correlation_id = cid
        token = correlation_id_var.set(cid)
        try:
            response = await call_next(request)
        finally:
            correlation_id_var.reset(token)
        response.headers[CORRELATION_HEADER] = cid
        return response


def set_theme_cookie(
    response: Response,
    mode: str,
    *,
    secure: bool | None = None,
) -> None:
    """Propagate an explicit or durable theme mode into the shared ``platform_theme_mode`` cookie."""
    clean = (mode or "").strip().lower()
    if clean not in _THEME_MODES:
        return
    is_secure = (get_environment() != "development") if secure is None else bool(secure)
    response.set_cookie(
        key="platform_theme_mode",
        value=clean,
        httponly=False,
        samesite="lax",
        secure=is_secure,
        path="/",
        max_age=31536000,
    )


def register_platform_middleware(
    app: FastAPI,
    *,
    allowed_origins: Sequence[str] | None = None,
    allow_credentials: bool | None = None,
    allow_methods: Sequence[str] = ("GET", "POST", "PUT", "DELETE", "OPTIONS"),
    allow_headers: Sequence[str] | None = None,
    expose_headers: Sequence[str] = (CORRELATION_HEADER,),
    csp: str = DEFAULT_CSP,
    enable_hsts: bool | None = None,
    referrer_policy: str | None = None,
    permissions_policy: str | None = None,
) -> None:
    """Register standard correlation ID, security headers, and CORS middleware on a FastAPI app."""
    origins = list(build_cors_origins() if allowed_origins is None else allowed_origins)
    headers = list(DEFAULT_CORS_ALLOW_HEADERS if allow_headers is None else allow_headers)
    creds = (bool(origins) and "*" not in origins) if allow_credentials is None else bool(allow_credentials)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=creds,
        allow_methods=list(allow_methods),
        allow_headers=headers,
        expose_headers=list(expose_headers),
    )
    app.add_middleware(CorrelationIDMiddleware)
    app.add_middleware(
        SecurityHeadersMiddleware,
        csp=csp,
        enable_hsts=enable_hsts,
        referrer_policy=referrer_policy,
        permissions_policy=permissions_policy,
    )


def register_brand_asset_routes(
    app: FastAPI,
    *,
    favicon_path: str | Path,
    logo_svg: str | None = None,
) -> None:
    """Register ``/favicon.ico`` and optional ``/logo-mark.svg`` routes outside the OpenAPI schema."""
    fav = Path(favicon_path)
    cache_headers = {"Cache-Control": "public, max-age=86400"}

    @app.get("/favicon.ico", include_in_schema=False)
    async def _platform_favicon() -> Response:
        if fav.exists():
            return Response(content=fav.read_bytes(), media_type="image/png", headers=cache_headers)
        if logo_svg:
            return Response(content=logo_svg, media_type="image/svg+xml", headers=cache_headers)
        return Response(status_code=404)

    if logo_svg:
        @app.get("/logo-mark.svg", include_in_schema=False)
        async def _platform_logo_mark() -> Response:
            return Response(content=logo_svg, media_type="image/svg+xml", headers=cache_headers)
