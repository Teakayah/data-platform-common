"""App-local Entra authentication endpoints backed by shared MSAL code."""

from __future__ import annotations

import os
import json
import secrets
from functools import lru_cache
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from redis.exceptions import RedisError
from starlette.concurrency import run_in_threadpool

from platform_core.auth import (
    AuthError,
    EntraJWTValidator,
    IdentityProviderUnavailable,
    RedisMSALSessionManager,
    get_entra_groups_epoch,
)
from platform_core.config import ConfigError, get_environment
from platform_core.redis_client import get_redis_client


class BrowserAuth:
    """Run the browser leg of an Entra flow at the app's own origin."""

    def __init__(
        self,
        manager: RedisMSALSessionManager,
        *,
        app_name: str,
        redirect_uri: str,
        scopes: tuple[str, ...],
        csrf_cookie: str = "",
    ) -> None:
        self.manager = manager
        self.redirect_uri = redirect_uri
        self.scopes = scopes
        self.csrf_cookie = csrf_cookie
        self.secure = urlsplit(redirect_uri).scheme == "https"
        prefix = "__Host-" if self.secure else ""
        self.session_cookie = f"{prefix}{app_name}-session"
        self.binding_cookie = f"{prefix}{app_name}-flow"

    def login(self, return_to: str | None = None) -> RedirectResponse:
        binding = secrets.token_urlsafe(32)
        try:
            url, _ = self.manager.build_auth_url(
                browser_binding=binding,
                redirect_uri=self.redirect_uri,
                scopes=self.scopes,
                return_to=return_to,
            )
        except (AuthError, RedisError, httpx.HTTPError):
            raise HTTPException(503, "Entra sign-in is temporarily unavailable.") from None
        response = RedirectResponse(
            url, status_code=302, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
        )
        self._set_cookie(response, self.binding_cookie, binding, self.manager.state_ttl_seconds)
        return response

    def callback(self, request: Request, code: str | None, state: str | None) -> RedirectResponse:
        try:
            session_id, session = self.manager.complete_auth_code_flow(
                code=code or "",
                state=state or "",
                browser_binding=request.cookies.get(self.binding_cookie, ""),
            )
            old_session = request.cookies.get(self.session_cookie)
            if old_session:
                self.manager.delete_session(old_session)
            csrf = self.manager.generate_csrf_token(session_id) if self.csrf_cookie else None
        except IdentityProviderUnavailable:
            raise HTTPException(503, "Entra sign-in is temporarily unavailable.") from None
        except AuthError:
            raise HTTPException(401, "Entra sign-in could not be completed.") from None
        except (RedisError, httpx.HTTPError):
            raise HTTPException(503, "Entra sign-in is temporarily unavailable.") from None
        response = RedirectResponse(
            session["return_to"], status_code=303,
            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
        )
        self._clear_cookie(response, self.binding_cookie)
        self._set_cookie(response, self.session_cookie, session_id, self.manager.session_ttl_seconds)
        if csrf:
            response.set_cookie(
                self.csrf_cookie, csrf, secure=self.secure, samesite="lax", path="/",
                max_age=self.manager.session_ttl_seconds,
            )
        return response

    def sign_out(self, request: Request, response: Response) -> str:
        session_id = request.cookies.get(self.session_cookie, "")
        if session_id and self.manager.get_session(session_id):
            if self.csrf_cookie and not self.manager.verify_csrf_token(
                session_id, request.headers.get("X-CSRF-Token")
            ):
                raise HTTPException(403, "Missing or invalid CSRF token.")
            self.manager.delete_session(session_id)
        self._clear_cookie(response, self.session_cookie)
        if self.csrf_cookie:
            response.delete_cookie(self.csrf_cookie, path="/", secure=self.secure, samesite="lax")
        parsed = urlsplit(self.redirect_uri)
        post_logout = f"{parsed.scheme}://{parsed.netloc}/"
        return self.manager.build_logout_url(post_logout)

    async def groups(self, session: dict) -> list[str]:
        if not session["groups_overage"]:
            return session["groups"]
        epoch = await run_in_threadpool(
            get_entra_groups_epoch, self.manager.redis, self.manager.tenant_id
        )
        cache_key = f"{self.manager.key_prefix}:graph_groups:e{epoch}:{session['session_id']}"
        cached = await run_in_threadpool(self.manager.redis.get, cache_key)
        if cached is not None:
            return json.loads(cached)
        result = await run_in_threadpool(
            self.manager.acquire_token_silent, session["session_id"], ("User.Read",)
        )
        if not result:
            raise HTTPException(403, "Entra group membership could not be verified.")
        validator = EntraJWTValidator(tenant_id=self.manager.tenant_id, allowed_audiences=())
        try:
            groups = await validator.resolve_group_overage(result["access_token"], session["oid"])
        except (AuthError, ValueError):
            raise HTTPException(503, "Entra group membership could not be verified.") from None
        await run_in_threadpool(self.manager.redis.set, cache_key, json.dumps(groups), ex=300)
        return groups

    def _set_cookie(self, response: Response, name: str, value: str, max_age: int) -> None:
        response.set_cookie(
            name, value, secure=self.secure, httponly=True, samesite="lax", path="/", max_age=max_age
        )

    def _clear_cookie(self, response: Response, name: str) -> None:
        response.delete_cookie(name, path="/", secure=self.secure, httponly=True, samesite="lax")


@lru_cache(maxsize=8)
def _configure_browser_auth_cached(
    app_name: str,
    tenant_id: str,
    client_id: str,
    client_secret: str,
    redirect_uri: str,
    scopes: tuple[str, ...],
    csrf_cookie: str,
    environment: str,
    redis_url: str,
    redis_password: str | None,
    ssl_ca_certs: str | None,
) -> BrowserAuth:
    if not all((tenant_id, client_id, client_secret, redirect_uri, scopes)):
        raise ConfigError(f"{app_name} Entra browser configuration is incomplete.")
    redirect = urlsplit(redirect_uri)
    if not redirect.hostname or redirect.username or redirect.password or redirect.fragment or redirect.query:
        raise ConfigError(f"{app_name} requires a valid Entra redirect URI.")
    local_http = (
        environment == "development" and redirect.scheme == "http"
        and redirect.hostname in {"localhost", "127.0.0.1", "::1"}
    )
    if redirect.scheme != "https" and not local_http:
        raise ConfigError(f"{app_name} requires an HTTPS Entra redirect URI.")

    redis_uri = urlsplit(redis_url)
    if environment != "development" and (
        redis_uri.scheme != "rediss" or not redis_uri.hostname or redis_uri.query
        or not (redis_password or redis_uri.password)
    ):
        raise ConfigError(f"{app_name} requires authenticated Redis over TLS for browser sessions.")
    redis_client = get_redis_client(
        redis_url, password=redis_password, ssl_ca_certs=ssl_ca_certs,
        allow_in_memory_fallback=False,
    )
    return BrowserAuth(
        RedisMSALSessionManager(
            redis_client=redis_client, client_id=client_id, client_secret=client_secret,
            tenant_id=tenant_id, key_prefix=f"platform:auth:{app_name}",
        ),
        app_name=app_name, redirect_uri=redirect_uri, scopes=scopes, csrf_cookie=csrf_cookie,
    )


def configure_browser_auth(
    app_name: str, tenant_id: str, client_id: str, client_secret: str, redirect_uri: str,
    scopes: tuple[str, ...] = ("User.Read",),
    csrf_cookie: str = "",
) -> BrowserAuth:
    """Create a browser session boundary scoped to this app, tenant and environment."""
    environment = get_environment()
    redis_url = (os.environ.get("PLATFORM_AUTH_REDIS_URL") or os.environ.get("REDIS_URL", "")).strip()
    redis_password = os.environ.get("PLATFORM_AUTH_REDIS_PASSWORD") or os.environ.get("REDIS_PASSWORD")
    ssl_ca_certs = os.environ.get("PLATFORM_AUTH_REDIS_CA_CERTS")
    return _configure_browser_auth_cached(
        app_name, tenant_id, client_id, client_secret, redirect_uri,
        tuple(scopes), csrf_cookie, environment, redis_url, redis_password, ssl_ca_certs,
    )


configure_browser_auth.cache_clear = _configure_browser_auth_cached.cache_clear  # type: ignore[attr-defined]
configure_browser_auth.cache_info = _configure_browser_auth_cached.cache_info  # type: ignore[attr-defined]
