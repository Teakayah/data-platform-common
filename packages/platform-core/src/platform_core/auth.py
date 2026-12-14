"""Entra ID MSAL Redis session isolation, PyJWT validation, OBO, Graph overage, and unified RBAC."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import secrets
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Sequence
from urllib.parse import urlencode, urlparse

import httpx
import jwt
import msal
from fastapi import HTTPException, Request, status
from jwt import InvalidKeyError, InvalidTokenError
from jwt.algorithms import RSAAlgorithm

from platform_core.config import get_environment, is_mock_auth_enabled
from platform_core.http_client import create_async_client, create_sync_client
from platform_core.redis_client import RedisClient

logger = logging.getLogger("platform_core.auth")

ROLES: frozenset[str] = frozenset(
    {
        "operations_viewer",
        "service_operator",
        "brand_administrator",
        "access_approver",
        "api_steward",
        "admin",
    }
)

MAX_GRAPH_PAGES = 50
GRAPH_URL_PREFIX = "https://graph.microsoft.com/"
OBO_GRANT_TYPE = "urn:ietf:params:oauth:grant-type:jwt-bearer"


class AuthError(Exception):
    """Raised on authentication or token validation failure."""


class IdentityProviderUnavailable(AuthError):
    """Raised when the provider's signing keys cannot be retrieved or used."""


class AuthorizationError(Exception):
    """Raised on insufficient role, scope, or MFA claims."""


@dataclass
class AuthenticatedUser:
    """Normalized authenticated principal (Entra JWT, MSAL session, or dev mock persona)."""

    oid: str
    sub: str
    email: str
    name: str
    tenant_id: str
    roles: tuple[str, ...] = ()
    groups: tuple[str, ...] = ()
    scopes: tuple[str, ...] = ()
    app_roles: tuple[str, ...] = ()
    amr: tuple[str, ...] = ()
    caller_type: str = "human"  # "human" | "workload" | "admin"
    department: str = ""
    uc_principal: str = ""
    app_id: str = ""
    home_account_id: str = ""
    is_mock: bool = False
    raw_claims: dict[str, Any] = field(default_factory=dict, repr=False)

    def has_role(self, *allowed_roles: str) -> bool:
        """Return True if user holds ``admin`` (superset) or any role in ``allowed_roles``."""
        if "admin" in self.roles:
            return True
        allowed = set(allowed_roles)
        return any(role in allowed for role in self.roles)


def _make_persona(
    token: str,
    *,
    oid: str,
    email: str,
    name: str,
    roles: tuple[str, ...] = (),
    groups: tuple[str, ...] = (),
    scopes: tuple[str, ...] = (),
    app_roles: tuple[str, ...] = (),
    caller_type: str = "human",
    department: str = "",
    uc_principal: str = "",
    amr: tuple[str, ...] = ("mfa",),
) -> dict[str, Any]:
    return {
        "token": token,
        "oid": oid,
        "sub": oid,
        "email": email,
        "name": name,
        "tenant_id": "00000000-0000-0000-0000-000000000000",
        "roles": roles,
        "groups": groups,
        "scopes": scopes,
        "app_roles": app_roles,
        "caller_type": caller_type,
        "department": department,
        "uc_principal": uc_principal,
        "amr": amr,
    }


MOCK_PERSONAS: dict[str, dict[str, Any]] = {
    "mock-finance": _make_persona(
        "mock-finance",
        oid="00000000-0000-0000-0000-000000000101",
        email="finance.analyst@dev.local",
        name="Finance Analyst (Mock)",
        groups=("finance", "dictionary_readers"),
        scopes=("Dictionary.Read", "TableData.Read"),
        department="Finance",
    ),
    "mock-research": _make_persona(
        "mock-research",
        oid="00000000-0000-0000-0000-000000000102",
        email="research.lead@dev.local",
        name="Research Lead (Mock)",
        groups=("research", "dictionary_editors"),
        scopes=("Dictionary.Read", "Dictionary.Write", "TableData.Read"),
        department="Research",
    ),
    "mock-hr": _make_persona(
        "mock-hr",
        oid="00000000-0000-0000-0000-000000000103",
        email="hr.partner@dev.local",
        name="HR Partner (Mock)",
        groups=("hr", "dictionary_readers"),
        scopes=("Dictionary.Read",),
        department="HR",
    ),
    "mock-it": _make_persona(
        "mock-it",
        oid="00000000-0000-0000-0000-000000000104",
        email="it.architect@dev.local",
        name="IT Architect (Mock)",
        roles=("operations_viewer",),
        groups=("it", "dictionary_editors"),
        scopes=("Dictionary.Read", "Dictionary.Write"),
        department="IT",
    ),
    "mock-admin": _make_persona(
        "mock-admin",
        oid="00000000-0000-0000-0000-000000000105",
        email="platform.admin@dev.local",
        name="Platform Admin (Mock)",
        roles=("admin",),
        groups=("platform_admins",),
        scopes=("Dictionary.Read", "Dictionary.Write", "TableData.Read", "Admin.All"),
        caller_type="admin",
        department="Platform",
    ),
    "mock-ops-viewer": _make_persona(
        "mock-ops-viewer",
        oid="00000000-0000-0000-0000-000000000106",
        email="ops.viewer@dev.local",
        name="Operations Viewer (Mock)",
        roles=("operations_viewer",),
        groups=("ops_viewer_group",),
        scopes=("Admin.Read",),
        caller_type="admin",
    ),
    "mock-service-operator": _make_persona(
        "mock-service-operator",
        oid="00000000-0000-0000-0000-000000000107",
        email="service.operator@dev.local",
        name="Service Operator (Mock)",
        roles=("service_operator", "operations_viewer"),
        groups=("service_operator_group", "ops_viewer_group"),
        scopes=("Admin.Operate",),
        caller_type="admin",
    ),
    "mock-brand-admin": _make_persona(
        "mock-brand-admin",
        oid="00000000-0000-0000-0000-000000000108",
        email="brand.admin@dev.local",
        name="Brand Administrator (Mock)",
        roles=("brand_administrator", "operations_viewer"),
        groups=("brand_admin_group", "ops_viewer_group"),
        scopes=("Brand.Write",),
        caller_type="admin",
    ),
    "mock-access-approver": _make_persona(
        "mock-access-approver",
        oid="00000000-0000-0000-0000-000000000109",
        email="access.approver@dev.local",
        name="Access Approver (Mock)",
        roles=("access_approver", "operations_viewer"),
        groups=("access_approver_group", "ops_viewer_group"),
        scopes=("Access.Approve",),
        caller_type="admin",
    ),
    "mock-api-steward": _make_persona(
        "mock-api-steward",
        oid="00000000-0000-0000-0000-000000000110",
        email="api.steward@dev.local",
        name="API Steward (Mock)",
        roles=("api_steward", "operations_viewer"),
        groups=("api_steward_group", "ops_viewer_group"),
        scopes=("Dataset.Steward",),
        caller_type="admin",
    ),
    "mock-human-finance": _make_persona(
        "mock-human-finance",
        oid="00000000-0000-0000-0000-000000000111",
        email="human.finance@dev.local",
        name="Human Finance (Mock)",
        groups=("finance",),
        scopes=("TableData.Read",),
        caller_type="human",
        department="Finance",
        uc_principal="human.finance@dev.local",
    ),
    "mock-human-research": _make_persona(
        "mock-human-research",
        oid="00000000-0000-0000-0000-000000000112",
        email="human.research@dev.local",
        name="Human Research (Mock)",
        groups=("research",),
        scopes=("TableData.Read",),
        caller_type="human",
        department="Research",
        uc_principal="human.research@dev.local",
    ),
    "mock-human-denied": _make_persona(
        "mock-human-denied",
        oid="00000000-0000-0000-0000-000000000113",
        email="human.denied@dev.local",
        name="Denied Human (Mock)",
        groups=(),
        scopes=(),
        caller_type="human",
        department="None",
    ),
    "mock-workload-etl": _make_persona(
        "mock-workload-etl",
        oid="00000000-0000-0000-0000-000000000201",
        email="etl-workload@sp.dev.local",
        name="ETL Workload Service Principal (Mock)",
        app_roles=("TableData.Workload.Read",),
        caller_type="workload",
        uc_principal="sp-etl-workload",
        amr=(),
    ),
    "mock-workload-unmapped": _make_persona(
        "mock-workload-unmapped",
        oid="00000000-0000-0000-0000-000000000202",
        email="unmapped-workload@sp.dev.local",
        name="Unmapped Workload Service Principal (Mock)",
        app_roles=(),
        caller_type="workload",
        uc_principal="",
        amr=(),
    ),
}


def resolve_mock_persona(token: str) -> AuthenticatedUser | None:
    """Resolve a dev mock bearer token strictly when ``is_mock_auth_enabled()`` is True."""
    if not is_mock_auth_enabled():
        return None
    spec = MOCK_PERSONAS.get(token)
    if spec is None:
        return None
    return AuthenticatedUser(
        oid=spec["oid"],
        sub=spec["sub"],
        email=spec["email"],
        name=spec["name"],
        tenant_id=spec["tenant_id"],
        roles=spec["roles"],
        groups=spec["groups"],
        scopes=spec["scopes"],
        app_roles=spec["app_roles"],
        amr=spec["amr"],
        caller_type=spec["caller_type"],
        department=spec["department"],
        uc_principal=spec["uc_principal"],
        is_mock=True,
    )


def sanitize_return_to(return_to: str | None, default: str = "/") -> str:
    """Validate a relative ``return_to`` deep link to prevent open redirects."""
    if not return_to:
        return default
    candidate = return_to.strip()
    if not candidate or any(ch in candidate for ch in ("\r", "\n", "\x00", "\\")):
        return default
    if not candidate.startswith("/") or candidate.startswith("//"):
        return default
    return candidate


def safe_external_href(url: str | None) -> str | None:
    """Allow safe relative paths (``/...``) or ``http(s)://`` URLs; return ``None`` otherwise."""
    if not url or not isinstance(url, str):
        return None
    stripped = url.strip()
    if not stripped or "\\" in stripped or any(ord(ch) < 32 or ord(ch) == 127 for ch in stripped):
        return None
    if stripped.startswith("/"):
        return None if stripped.startswith("//") else stripped
    try:
        parsed = urlparse(stripped)
    except ValueError:
        return None
    if parsed.scheme.lower() in {"http", "https"} and parsed.netloc:
        return stripped
    return None


def require_roles(*allowed_roles: str) -> Callable[..., AuthenticatedUser]:
    """FastAPI dependency enforcing RBAC roles (``admin`` is superset of all roles)."""
    unknown = set(allowed_roles) - ROLES
    if unknown:
        raise ValueError(f"Unknown RBAC roles requested: {', '.join(sorted(unknown))}")

    def _dependency(request: Request) -> AuthenticatedUser:
        user: AuthenticatedUser | None = getattr(request.state, "user", None)
        if user is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication required.",
            )
        if not user.has_role(*allowed_roles):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Insufficient role permissions.",
            )
        return user

    return _dependency


def check_user_roles(user: AuthenticatedUser | None, *allowed_roles: str) -> None:
    """Imperative RBAC check raising ``AuthorizationError`` when role check fails."""
    if user is None:
        raise AuthorizationError("Authentication required.")
    if not user.has_role(*allowed_roles):
        raise AuthorizationError("Insufficient role permissions.")


class RedisMSALSessionManager:
    """Per-session MSAL ConfidentialClientApplication backed by Redis-serialized token caches.

    Eliminates process-wide shared MSAL caches: every browser session gets its own
    cryptographic ``session_id`` and its own ``msal.SerializableTokenCache`` stored
    in Redis with bounded TTL.
    """

    def __init__(
        self,
        *,
        redis_client: RedisClient,
        client_id: str,
        client_secret: str,
        tenant_id: str,
        authority: str | None = None,
        session_ttl_seconds: int = 3600,
        state_ttl_seconds: int = 600,
        key_prefix: str = "platform",
        msal_app_factory: Callable[..., Any] | None = None,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.redis = redis_client
        self.client_id = client_id
        self.client_secret = client_secret
        self.tenant_id = tenant_id
        self.authority = authority or f"https://login.microsoftonline.com/{tenant_id}"
        self.session_ttl_seconds = session_ttl_seconds
        self.state_ttl_seconds = state_ttl_seconds
        self.key_prefix = f"{key_prefix}:{get_environment()}:{tenant_id}:{client_id}"
        self._msal_app_factory = msal_app_factory
        self._http_client = http_client

    def _session_key(self, session_id: str) -> str:
        return f"{self.key_prefix}:session:{session_id}"

    def _state_key(self, state: str, browser_binding: str) -> str:
        digest = hashlib.sha256(f"{state}:{browser_binding}".encode()).hexdigest()
        return f"{self.key_prefix}:oidc_state:{digest}"

    def _csrf_key(self, session_id: str) -> str:
        return f"{self.key_prefix}:csrf:{session_id}"

    def _build_msal_app(self, token_cache: msal.SerializableTokenCache) -> Any:
        if self._msal_app_factory is not None:
            return self._msal_app_factory(
                client_id=self.client_id,
                authority=self.authority,
                client_credential=self.client_secret,
                token_cache=token_cache,
            )
        if self._http_client is None:
            self._http_client = create_sync_client()
        try:
            return msal.ConfidentialClientApplication(
                client_id=self.client_id,
                authority=self.authority,
                client_credential=self.client_secret,
                token_cache=token_cache,
                http_client=self._http_client,
            )
        except msal.exceptions.MsalServiceError as exc:
            raise IdentityProviderUnavailable("Entra sign-in is temporarily unavailable.") from exc

    @staticmethod
    def _deserialize_cache(serialized: str | None) -> msal.SerializableTokenCache:
        cache = msal.SerializableTokenCache()
        if serialized:
            cache.deserialize(serialized)
        return cache

    def create_session(
        self,
        *,
        user_info: dict[str, Any],
        token_cache: msal.SerializableTokenCache | None = None,
        return_to: str | None = None,
    ) -> str:
        """Create a new cryptographic session in Redis with its isolated MSAL token cache."""
        session_id = secrets.token_urlsafe(32)
        payload = {
            "session_id": session_id,
            "oid": str(user_info.get("oid") or ""),
            "home_account_id": str(user_info.get("home_account_id") or ""),
            "email": str(user_info.get("email") or user_info.get("preferred_username") or ""),
            "name": str(user_info.get("name") or ""),
            "roles": list(user_info.get("roles") or ()),
            "groups": list(user_info.get("groups") or ()),
            "groups_overage": bool(user_info.get("groups_overage")),
            "return_to": sanitize_return_to(return_to),
            "msal_cache": token_cache.serialize() if token_cache is not None else "",
            "created_at": int(time.time()),
        }
        self.redis.set(
            self._session_key(session_id),
            json.dumps(payload),
            ex=self.session_ttl_seconds,
        )
        return session_id

    def _get_session_record(self, session_id: str) -> dict[str, Any] | None:
        if not session_id:
            return None
        raw = self.redis.get(self._session_key(session_id))
        if not raw:
            return None
        return json.loads(raw)

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        """Fetch session metadata without returning the MSAL cache."""
        record = self._get_session_record(session_id)
        if record is not None:
            record.pop("msal_cache", None)
        return record

    def delete_session(self, session_id: str) -> None:
        """Revoke session and bound CSRF token from Redis."""
        if not session_id:
            return
        self.redis.delete(self._session_key(session_id), self._csrf_key(session_id))

    def build_auth_url(
        self,
        *,
        browser_binding: str,
        redirect_uri: str,
        scopes: Sequence[str],
        return_to: str | None = None,
    ) -> tuple[str, str]:
        """Generate an Entra OIDC authorization URL and store sanitized ``return_to`` in Redis."""
        if not browser_binding:
            raise AuthError("Missing OIDC browser binding.")
        state = secrets.token_urlsafe(32)
        app = self._build_msal_app(msal.SerializableTokenCache())
        flow = app.initiate_auth_code_flow(
            scopes=list(scopes),
            state=state,
            redirect_uri=redirect_uri,
            response_mode="query",
        )
        if not flow.get("auth_uri") or not flow.get("code_verifier") or not flow.get("nonce"):
            raise AuthError("Unable to start Entra sign-in.")
        self.redis.set(
            self._state_key(state, browser_binding),
            json.dumps({"flow": flow, "return_to": sanitize_return_to(return_to)}),
            ex=self.state_ttl_seconds,
        )
        return str(flow["auth_uri"]), state

    def complete_auth_code_flow(
        self,
        *,
        code: str,
        state: str,
        browser_binding: str,
    ) -> tuple[str, dict[str, Any]]:
        """Validate one-time state, exchange authorization code, and persist per-session MSAL cache."""
        if not state or not code or not browser_binding:
            raise AuthError("Missing OIDC authorization code or state.")

        raw_state = self.redis.getdel(self._state_key(state, browser_binding))
        if not raw_state:
            raise AuthError("Invalid or expired OIDC state.")
        state_payload = json.loads(raw_state)

        cache = msal.SerializableTokenCache()
        app = self._build_msal_app(cache)
        flow = state_payload["flow"]
        try:
            result = app.acquire_token_by_auth_code_flow(flow, {"code": code, "state": state})
        except (ValueError, RuntimeError) as exc:
            raise AuthError("Invalid Entra sign-in response.") from exc
        if not isinstance(result, dict) or "error" in result or not result.get("access_token"):
            raise AuthError("MSAL authorization code exchange failed.")

        claims = result.get("id_token_claims") or {}
        # MSAL binds the nonce to the flow using its own hashed on-wire value.
        if not claims.get("nonce"):
            raise AuthError("OIDC nonce is missing.")
        if claims.get("tid") != self.tenant_id or not claims.get("oid"):
            raise AuthError("Unexpected Entra tenant or missing user identity.")

        accounts = app.get_accounts()
        oid = str(claims.get("oid") or "")
        home_account_id = ""
        for acct in accounts:
            if oid and acct.get("local_account_id") == oid:
                home_account_id = str(acct.get("home_account_id") or "")
                break

        user_info = {
            "oid": oid,
            "home_account_id": home_account_id,
            "email": claims.get("preferred_username") or claims.get("email") or "",
            "name": claims.get("name") or "",
            "roles": claims.get("roles") or [],
            "groups": claims.get("groups") or [],
            "groups_overage": "groups" in (claims.get("_claim_names") or {}) or bool(claims.get("hasgroups")),
        }
        session_id = self.create_session(
            user_info=user_info,
            token_cache=cache,
            return_to=state_payload.get("return_to"),
        )
        session = self.get_session(session_id) or {}
        return session_id, session

    def acquire_token_silent(
        self,
        session_id: str,
        scopes: Sequence[str],
        *,
        expected_home_account_id: str | None = None,
        expected_oid: str | None = None,
    ) -> dict[str, Any] | None:
        """Silently refresh tokens strictly matching ``home_account_id`` or ``oid`` (no ``accounts[0]`` fallback)."""
        session = self._get_session_record(session_id)
        if not session:
            return None

        target_home_id = (expected_home_account_id or session.get("home_account_id") or "").strip()
        target_oid = (expected_oid or session.get("oid") or "").strip()
        if not target_home_id and not target_oid:
            # Security invariant: never fall back to accounts[0] when identity is empty.
            return None

        cache = self._deserialize_cache(session.get("msal_cache"))
        app = self._build_msal_app(cache)
        accounts = app.get_accounts()

        matched_account = None
        for acct in accounts:
            acct_home = str(acct.get("home_account_id") or "")
            acct_oid = str(acct.get("local_account_id") or "")
            if (not target_home_id or acct_home == target_home_id) and (
                not target_oid or acct_oid == target_oid
            ):
                matched_account = acct
                break

        if matched_account is None:
            return None

        result = app.acquire_token_silent(list(scopes), account=matched_account)
        if not isinstance(result, dict) or not result.get("access_token"):
            return None

        if getattr(cache, "has_state_changed", False):
            session["msal_cache"] = cache.serialize()
            if not self.redis.replace(self._session_key(session_id), json.dumps(session)):
                return None
        elif self._get_session_record(session_id) is None:
            return None
        return result

    def build_logout_url(self, post_logout_redirect_uri: str) -> str:
        """Build an RP-initiated Entra ID logout URL."""
        base = self.authority.rstrip("/")
        query = urlencode({"post_logout_redirect_uri": post_logout_redirect_uri})
        return f"{base}/oauth2/v2.0/logout?{query}"

    def generate_csrf_token(self, session_id: str) -> str:
        """Create and store a cryptographic CSRF token bound to ``session_id``."""
        if not session_id or not self.get_session(session_id):
            raise AuthError("Cannot create a CSRF token for an inactive session.")
        token = secrets.token_urlsafe(32)
        self.redis.set(self._csrf_key(session_id), token, ex=self.session_ttl_seconds)
        return token

    def verify_csrf_token(self, session_id: str, token: str | None) -> bool:
        """Constant-time verification of a session-bound CSRF token."""
        if not session_id or not token:
            return False
        expected = self.redis.get(self._csrf_key(session_id))
        if not expected:
            return False
        return hmac.compare_digest(expected, token)


def get_entra_groups_epoch(redis_client: RedisClient | None, tenant_id: str) -> int:
    """Return the active Entra ID groups cache epoch for ``tenant_id``."""
    epoch = 0
    if redis_client is not None:
        raw_epoch = redis_client.get(f"entra:groups:epoch:{tenant_id}")
        if raw_epoch:
            try:
                epoch = max(0, int(raw_epoch))
            except (TypeError, ValueError):
                epoch = 0
    return epoch


def entra_groups_cache_key(redis_client: RedisClient | None, tenant_id: str, oid: str) -> str:
    """Return the versioned Redis cache key for ``(tenant_id, oid)`` Entra group memberships."""
    epoch = get_entra_groups_epoch(redis_client, tenant_id)
    if epoch > 0:
        return f"entra:groups:{tenant_id}:v{epoch}:{oid}"
    return f"entra:groups:{tenant_id}:{oid}"


def flush_entra_groups_cache(
    redis_client: RedisClient,
    tenant_id: str,
    oid: str | None = None,
) -> int:
    """Invalidate cached Entra group memberships for one ``oid`` or all users via epoch bump."""
    if oid:
        return int(redis_client.delete(entra_groups_cache_key(redis_client, tenant_id, oid)))
    return int(redis_client.incr(f"entra:groups:epoch:{tenant_id}"))


class EntraJWTValidator:
    """PyJWT RS256 JWKS validator, OAuth2 OBO exchanger, and SSRF-safe Graph overage resolver."""

    def __init__(
        self,
        *,
        tenant_id: str,
        allowed_audiences: Sequence[str],
        client_id: str = "",
        client_secret: str = "",
        jwks_uri: str | None = None,
        http_client: httpx.AsyncClient | None = None,
        jwks_cache_ttl_seconds: int = 3600,
    ) -> None:
        self.tenant_id = tenant_id
        self.allowed_audiences = tuple(a for a in allowed_audiences if a)
        self.client_id = client_id
        self.client_secret = client_secret
        self.jwks_uri = (
            jwks_uri
            or f"https://login.microsoftonline.com/{tenant_id}/discovery/v2.0/keys"
        )
        self.token_endpoint = (
            f"https://login.microsoftonline.com/{tenant_id}/oauth2/v2.0/token"
        )
        self.valid_issuers = (
            f"https://login.microsoftonline.com/{tenant_id}/v2.0",
            f"https://sts.windows.net/{tenant_id}/",
        )
        self._http_client = http_client
        self._jwks_cache_ttl_seconds = jwks_cache_ttl_seconds
        self._jwks_lock = asyncio.Lock()
        self._keys_by_kid: dict[str, dict[str, Any]] = {}
        self._jwks_fetched_at: float = 0.0
        self._last_jwks_attempt: float | None = None
        self._last_unknown_refresh: float | None = None
        self._jwks_refresh_failed = False

    async def _fetch_jwks(self) -> dict[str, dict[str, Any]]:
        owns_client = self._http_client is None
        client = self._http_client or create_async_client()
        try:
            resp = await client.get(self.jwks_uri)
            resp.raise_for_status()
            payload = resp.json()
            keys = payload.get("keys") if isinstance(payload, dict) else None
            if not isinstance(keys, list):
                raise ValueError("Invalid signing key set.")
            return {
                str(k["kid"]): k
                for k in keys
                if isinstance(k, dict) and k.get("kid") and k.get("kty") == "RSA"
                and k.get("use", "sig") == "sig" and k.get("alg", "RS256") == "RS256"
            }
        finally:
            if owns_client:
                await client.aclose()

    async def get_signing_key(self, kid: str) -> Any:
        """Refresh on expiry or key rotation, with bounded refreshes for unknown keys."""
        if kid not in self._keys_by_kid or self._jwks_expired():
            async with self._jwks_lock:
                expired = self._jwks_expired()
                if expired or kid not in self._keys_by_kid:
                    now = time.monotonic()
                    if self._jwks_refresh_failed and self._last_jwks_attempt is not None and (
                        now - self._last_jwks_attempt < 5
                    ):
                        raise IdentityProviderUnavailable("Entra signing keys are temporarily unavailable.")
                    if not expired:
                        if self._last_unknown_refresh is not None and now - self._last_unknown_refresh < 30:
                            raise AuthError("Unknown Entra signing key.")
                        self._last_unknown_refresh = now
                    self._last_jwks_attempt = now
                    try:
                        keys = await self._fetch_jwks()
                        if not keys:
                            raise ValueError("Entra returned no usable signing keys.")
                    except (httpx.HTTPError, ValueError) as exc:
                        self._jwks_refresh_failed = True
                        raise IdentityProviderUnavailable("Entra signing keys are temporarily unavailable.") from exc
                    self._jwks_refresh_failed = False
                    self._keys_by_kid = keys
                    self._jwks_fetched_at = time.monotonic()

        jwk = self._keys_by_kid.get(kid)
        if jwk is None:
            raise AuthError("Unknown Entra signing key.")
        try:
            return RSAAlgorithm.from_jwk(jwk)
        except (InvalidKeyError, KeyError, TypeError, ValueError) as exc:
            raise IdentityProviderUnavailable("Entra returned an invalid signing key.") from exc

    def _jwks_expired(self) -> bool:
        return not self._keys_by_kid or time.monotonic() - self._jwks_fetched_at >= self._jwks_cache_ttl_seconds

    async def decode_access_token(self, token: str) -> dict[str, Any]:
        """Validate the signature, issuer, audience, expiry and tenant before returning claims."""
        if not self.tenant_id or not self.allowed_audiences or not token or token.count(".") != 2:
            raise AuthError("Invalid bearer token or Entra configuration.")
        try:
            header = jwt.get_unverified_header(token)
        except InvalidTokenError as exc:
            raise AuthError("Invalid JWT header.") from exc
        kid = header.get("kid")
        if header.get("alg") != "RS256" or not isinstance(kid, str) or not 1 <= len(kid) <= 256:
            raise AuthError("JWT must use RS256 with a valid kid header.")

        public_key = await self.get_signing_key(kid)
        try:
            claims = jwt.decode(
                token,
                key=public_key,
                algorithms=["RS256"],
                audience=self.allowed_audiences,
                issuer=self.valid_issuers,
                options={"require": ["exp", "iss", "aud", "tid"]},
            )
        except (InvalidTokenError, TypeError, OverflowError) as exc:
            raise AuthError("Invalid or expired Entra access token.") from exc
        if claims["tid"] != self.tenant_id:
            raise AuthError("JWT tenant ID mismatch.")
        return claims

    @staticmethod
    def _extract_claim_strings(claims: Mapping[str, Any], key: str) -> tuple[str, ...]:
        raw = claims.get(key) or []
        return tuple(str(item) for item in raw if isinstance(item, str))

    @staticmethod
    def _infer_caller_type(
        claims: Mapping[str, Any], raw_scp: str, roles_list: tuple[str, ...]
    ) -> str:
        idtyp = str(claims.get("idtyp") or "").lower()
        is_workload = idtyp == "app" or (
            not raw_scp
            and bool(claims.get("azp") or claims.get("appid"))
            and not claims.get("upn")
            and not claims.get("preferred_username")
        )
        if is_workload:
            return "workload"
        return "admin" if any(r in ROLES for r in roles_list) else "human"

    async def validate_token(
        self,
        token: str,
        *,
        required_scopes: Iterable[str] = (),
        require_mfa: bool = False,
    ) -> AuthenticatedUser:
        """Verify RS256 Entra JWT signature, ``iss``, ``aud``, ``exp``, ``tid``, scopes, and MFA ``amr``."""
        claims = await self.decode_access_token(token)

        raw_scp = str(claims.get("scp") or "").strip()
        scopes = tuple(s for s in raw_scp.split() if s)
        roles_list = self._extract_claim_strings(claims, "roles")
        amr = self._extract_claim_strings(claims, "amr")
        groups = self._extract_claim_strings(claims, "groups")

        req_scopes = set(required_scopes)
        if req_scopes and not req_scopes.issubset(set(scopes)):
            raise AuthorizationError(
                f"Missing required delegated scope(s): {', '.join(sorted(req_scopes - set(scopes)))}"
            )

        if require_mfa and "mfa" not in amr:
            raise AuthorizationError("MFA claim ('mfa' in amr) is required.")

        oid = str(claims.get("oid") or claims.get("sub") or "")
        if not oid:
            raise AuthError("JWT missing oid/sub claim.")

        caller_type = self._infer_caller_type(claims, raw_scp, roles_list)
        rbac_roles = tuple(r for r in roles_list if r in ROLES)
        app_roles = tuple(r for r in roles_list if r not in ROLES)

        return AuthenticatedUser(
            oid=oid,
            sub=str(claims.get("sub") or oid),
            email=str(claims.get("preferred_username") or claims.get("email") or claims.get("upn") or ""),
            name=str(claims.get("name") or ""),
            tenant_id=str(claims["tid"]),
            roles=rbac_roles,
            groups=groups,
            scopes=scopes,
            app_roles=app_roles,
            amr=amr,
            caller_type=caller_type,
            app_id=str(claims.get("azp") or claims.get("appid") or ""),
            raw_claims=dict(claims),
        )

    async def exchange_obo_token(
        self,
        assertion: str,
        target_scopes: Sequence[str],
    ) -> dict[str, Any]:
        """Exchange an incoming user JWT via OAuth2 On-Behalf-Of (``jwt-bearer``)."""
        if not self.client_id or not self.client_secret:
            raise AuthError("OBO exchange requires client_id and client_secret.")
        owns_client = self._http_client is None
        client = self._http_client or create_async_client()
        try:
            resp = await client.post(
                self.token_endpoint,
                data={
                    "grant_type": OBO_GRANT_TYPE,
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                    "assertion": assertion,
                    "scope": " ".join(target_scopes),
                    "requested_token_use": "on_behalf_of",
                },
            )
            if resp.status_code != 200:
                raise AuthError(f"OBO token exchange failed with status {resp.status_code}.")
            payload = resp.json()
            if not isinstance(payload, dict) or not payload.get("access_token"):
                raise AuthError("OBO token response missing access_token.")
            return payload
        except (httpx.RequestError, ValueError) as exc:
            raise AuthError("Unable to acquire a delegated token.") from exc
        finally:
            if owns_client:
                await client.aclose()

    async def resolve_group_overage(
        self,
        obo_token: str,
        oid: str,
        *,
        redis_client: RedisClient | None = None,
        cache_ttl_seconds: int = 300,
    ) -> list[str]:
        """Resolve Entra group memberships across ``@odata.nextLink`` (SSRF-safe, 50-page cap, fail-closed)."""
        cache_key = entra_groups_cache_key(redis_client, self.tenant_id, oid)
        if redis_client is not None:
            cached = redis_client.get(cache_key)
            if cached:
                parsed = json.loads(cached)
                if isinstance(parsed, list):
                    return [str(g) for g in parsed]

        next_url: str | None = (
            f"{GRAPH_URL_PREFIX}v1.0/me/transitiveMemberOf/"
            "microsoft.graph.group?$select=id,displayName"
        )
        groups: list[str] = []
        pages = 0

        owns_client = self._http_client is None
        client = self._http_client or create_async_client()
        try:
            while next_url:
                if not next_url.startswith(GRAPH_URL_PREFIX):
                    raise AuthError(
                        "Rejected untrusted Graph @odata.nextLink outside https://graph.microsoft.com/."
                    )
                pages += 1
                if pages > MAX_GRAPH_PAGES:
                    raise AuthError(
                        f"Graph group pagination exceeded safety cap of {MAX_GRAPH_PAGES} pages."
                    )
                resp = await client.get(
                    next_url,
                    headers={"Authorization": f"Bearer {obo_token}"},
                )
                if resp.status_code != 200:
                    raise AuthError(
                        f"Microsoft Graph group resolution failed with status {resp.status_code}."
                    )
                data = resp.json()
                for item in data.get("value", []):
                    if isinstance(item, dict) and item.get("id"):
                        groups.append(str(item["id"]))
                raw_next = data.get("@odata.nextLink")
                next_url = str(raw_next) if raw_next else None
        finally:
            if owns_client:
                await client.aclose()

        # Cache ONLY after full verified success; errors never touch Redis.
        if redis_client is not None:
            redis_client.set(cache_key, json.dumps(groups), ex=cache_ttl_seconds)
        return groups

    async def resolve_entra_groups(
        self,
        claims: Mapping[str, Any],
        token: str,
        *,
        oid: str,
        redis_client: RedisClient | None = None,
        cache_ttl_seconds: int = 300,
    ) -> list[str]:
        """Resolve Entra ID groups from inline JWT claims or Graph OBO overage (fail-closed)."""
        inline = self._extract_claim_strings(claims, "groups")
        if inline:
            return sorted(set(inline))

        claim_names = claims.get("_claim_names") or {}
        overage = (
            isinstance(claim_names, Mapping) and "groups" in claim_names
        ) or bool(claims.get("hasgroups"))
        if not overage or not oid:
            return []

        cache_key = entra_groups_cache_key(redis_client, self.tenant_id, oid)
        if redis_client is not None:
            cached = redis_client.get(cache_key)
            if cached:
                try:
                    parsed = json.loads(cached)
                    if isinstance(parsed, list):
                        return [str(g) for g in parsed]
                except ValueError:
                    pass

        try:
            obo = await self.exchange_obo_token(token, (f"{GRAPH_URL_PREFIX}.default",))
            return await self.resolve_group_overage(
                str(obo["access_token"]),
                oid,
                redis_client=redis_client,
                cache_ttl_seconds=cache_ttl_seconds,
            )
        except Exception as exc:
            logger.warning(
                "Entra groups overage resolution failed for oid=%s (%s) — failing closed.",
                oid,
                type(exc).__name__,
            )
            return []


__all__ = [
    "AuthError",
    "IdentityProviderUnavailable",
    "AuthenticatedUser",
    "AuthorizationError",
    "EntraJWTValidator",
    "GRAPH_URL_PREFIX",
    "MAX_GRAPH_PAGES",
    "MOCK_PERSONAS",
    "OBO_GRANT_TYPE",
    "ROLES",
    "RedisMSALSessionManager",
    "check_user_roles",
    "entra_groups_cache_key",
    "flush_entra_groups_cache",
    "require_roles",
    "resolve_mock_persona",
    "safe_external_href",
    "sanitize_return_to",
]
