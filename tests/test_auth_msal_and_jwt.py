"""Tests for MSAL Redis session isolation, PyJWT JWKS/OBO/Graph SSRF, and RBAC."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import time
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import msal
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import Depends, FastAPI, Request, Response
from fastapi.testclient import TestClient
from redis.exceptions import RedisError

from platform_core.auth import (
    MOCK_PERSONAS,
    ROLES,
    AuthError,
    AuthorizationError,
    EntraJWTValidator,
    IdentityProviderUnavailable,
    RedisMSALSessionManager,
    require_roles,
    resolve_mock_persona,
    sanitize_return_to,
)
from platform_core.browser_auth import BrowserAuth, configure_browser_auth
from platform_core.config import ConfigError
from platform_core.redis_client import InMemoryRedisClient


class _FakeMSALApp:
    """Minimal deterministic MSAL ConfidentialClientApplication test double backed by real SerializableTokenCache."""

    def __init__(self, *, client_id: str, authority: str, client_credential: str, token_cache: msal.SerializableTokenCache) -> None:
        self.client_id = client_id
        self.authority = authority
        self.client_credential = client_credential
        self.token_cache = token_cache
        self.silent_calls: list[dict[str, Any]] = []

    def initiate_auth_code_flow(self, *, scopes, state, redirect_uri, response_mode):
        assert response_mode == "query"
        return {
            "auth_uri": f"{self.authority}/oauth2/v2.0/authorize?state={state}",
            "state": state, "nonce": "fixed-nonce", "code_verifier": "test-verifier",
            "redirect_uri": redirect_uri, "scope": scopes,
        }

    def acquire_token_by_auth_code_flow(self, flow, response) -> dict[str, Any]:
        assert flow["state"] == response["state"]
        assert flow["code_verifier"] == "test-verifier"
        code = response["code"]
        oid = f"oid-{code}"
        home_id = f"{oid}.tenant-1"
        self.token_cache.deserialize(
            json.dumps(
                {
                    "Account": {
                        home_id: {
                            "home_account_id": home_id,
                            "local_account_id": oid,
                            "username": f"{code}@example.com",
                            "environment": "login.microsoftonline.com",
                            "realm": "tenant-1",
                            "authority_type": "MSSTS",
                        }
                    }
                }
            )
        )
        return {
            "access_token": f"access-{code}",
            "id_token_claims": {
                "oid": oid,
                "preferred_username": f"{code}@example.com",
                "name": f"User {code}",
                "nonce": None if code == "missing-nonce" else "fixture-wire-nonce",
                "tid": "tenant-1",
                "roles": ["operations_viewer"],
            },
        }

    def get_accounts(self) -> list[dict[str, Any]]:
        data = json.loads(self.token_cache.serialize() or "{}")
        return list((data.get("Account") or {}).values())

    def acquire_token_silent(self, scopes: list[str], account: dict[str, Any]) -> dict[str, Any]:
        self.silent_calls.append({"scopes": scopes, "account": account})
        return {"access_token": f"silent-{account['local_account_id']}"}


def test_msal_redis_session_isolation_and_no_accounts0_fallback() -> None:
    redis_client = InMemoryRedisClient()
    mgr = RedisMSALSessionManager(
        redis_client=redis_client,
        client_id="app-1",
        client_secret="secret-1",
        tenant_id="tenant-1",
        msal_app_factory=lambda **kw: _FakeMSALApp(**kw),
    )

    url_a, state_a = mgr.build_auth_url(
        browser_binding="browser-a",
        redirect_uri="https://app.local/callback",
        scopes=["User.Read"],
        return_to="/dictionary?tab=tables&table=orders",
    )
    assert "state=" in url_a

    url_b, state_b = mgr.build_auth_url(
        browser_binding="browser-b",
        redirect_uri="https://app.local/callback",
        scopes=["User.Read"],
        return_to="//evil.example.com/phish",
    )
    assert "state=" in url_b

    with pytest.raises(AuthError, match="Invalid or expired"):
        mgr.complete_auth_code_flow(code="alice", state=state_a, browser_binding="browser-b")
    sid_a, sess_a = mgr.complete_auth_code_flow(
        code="alice",
        state=state_a,
        browser_binding="browser-a",
    )
    sid_b, sess_b = mgr.complete_auth_code_flow(
        code="bob",
        state=state_b,
        browser_binding="browser-b",
    )
    assert sid_a != sid_b
    assert sess_a["return_to"] == "/dictionary?tab=tables&table=orders"
    assert sess_b["return_to"] == "/"

    # State cannot be replayed
    with pytest.raises(AuthError, match="Invalid or expired OIDC state"):
        mgr.complete_auth_code_flow(
            code="alice",
            state=state_a,
            browser_binding="browser-a",
        )

    _, state_c = mgr.build_auth_url(
        browser_binding="browser-c", redirect_uri="https://app.local/callback", scopes=["User.Read"],
    )
    with pytest.raises(AuthError, match="nonce is missing"):
        mgr.complete_auth_code_flow(code="missing-nonce", state=state_c, browser_binding="browser-c")

    # Silent refresh stays strictly isolated per session
    tok_a = mgr.acquire_token_silent(sid_a, ["User.Read"])
    tok_b = mgr.acquire_token_silent(sid_b, ["User.Read"])
    assert tok_a and tok_a["access_token"] == "silent-oid-alice"
    assert tok_b and tok_b["access_token"] == "silent-oid-bob"

    # Security invariant: empty identity NEVER falls back to accounts[0]
    assert "msal_cache" not in sess_a
    session_key = f"{mgr.key_prefix}:session:{sid_a}"
    raw_sess = json.loads(redis_client.get(session_key) or "{}")
    raw_sess["oid"] = ""
    raw_sess["home_account_id"] = ""
    redis_client.set(session_key, json.dumps(raw_sess))
    assert mgr.acquire_token_silent(sid_a, ["User.Read"]) is None
    # Mismatched oid also returns None
    assert (
        mgr.acquire_token_silent(
            sid_b,
            ["User.Read"],
            expected_home_account_id="wrong",
            expected_oid="wrong",
        )
        is None
    )


def test_sanitize_return_to_and_csrf_and_logout_url() -> None:
    assert sanitize_return_to("/catalog?tab=lineage") == "/catalog?tab=lineage"
    assert sanitize_return_to("//evil.com") == "/"
    assert sanitize_return_to("https://evil.com/abc") == "/"
    assert sanitize_return_to("/\\evil.com") == "/"
    assert sanitize_return_to("javascript:alert(1)") == "/"
    assert sanitize_return_to("/bad\nheader") == "/"

    redis_client = InMemoryRedisClient()
    mgr = RedisMSALSessionManager(
        redis_client=redis_client,
        client_id="cid",
        client_secret="sec",
        tenant_id="tid-123",
    )
    sid = mgr.create_session(user_info={"oid": "u1", "email": "u1@example.com"})
    csrf = mgr.generate_csrf_token(sid)
    assert mgr.verify_csrf_token(sid, csrf) is True
    assert mgr.verify_csrf_token(sid, "wrong-token") is False
    mgr.delete_session(sid)
    assert mgr.get_session(sid) is None
    assert mgr.verify_csrf_token(sid, csrf) is False

    logout_url = mgr.build_logout_url("https://app.example.com/signed-out")
    assert logout_url.startswith("https://login.microsoftonline.com/tid-123/oauth2/v2.0/logout?")


def test_browser_auth_issues_separate_app_cookies_and_preserves_deep_link():
    redis_client = InMemoryRedisClient()

    def build_app(app_name):
        manager = RedisMSALSessionManager(
            redis_client=redis_client, client_id=app_name, client_secret="fixture-secret",
            tenant_id="tenant-1", msal_app_factory=_FakeMSALApp,
        )
        auth = BrowserAuth(manager, app_name=app_name, redirect_uri=f"https://{app_name}.test/callback",
                           scopes=("User.Read",), csrf_cookie="fixture-csrf")
        app = FastAPI()
        app.get("/login")(auth.login)
        app.get("/callback")(auth.callback)
        return auth, TestClient(app, base_url=f"https://{app_name}.test", follow_redirects=False)

    portal_auth, portal = build_app("portal")
    dictionary_auth, dictionary = build_app("dictionary")
    login = portal.get("/login", params={"return_to": "/search"})
    assert "HttpOnly" in login.headers["set-cookie"] and "Secure" in login.headers["set-cookie"]
    portal_state = parse_qs(urlsplit(login.headers["location"]).query)["state"][0]
    portal_callback = portal.get("/callback", params={"code": "alice", "state": portal_state})
    assert portal_callback.status_code == 303
    portal_session = portal.cookies.get(portal_auth.session_cookie)
    assert portal_session
    assert dictionary_auth.manager.get_session(portal_session) is None

    table_route = "/?table=finance.reporting.sales"
    login = dictionary.get("/login", params={"return_to": table_route})
    dictionary_state = parse_qs(urlsplit(login.headers["location"]).query)["state"][0]
    response = dictionary.get("/callback", params={"code": "alice", "state": dictionary_state})
    assert response.status_code == 303
    assert response.headers["location"] == table_route
    assert dictionary.cookies.get(dictionary_auth.session_cookie) != portal_session


def test_msal_sends_pkce_verifier_and_accepts_the_on_wire_nonce():
    authority = "https://login.microsoftonline.com/11111111-1111-1111-1111-111111111111"
    client_id = "22222222-2222-2222-2222-222222222222"
    tenant_id = authority.rsplit("/", 1)[1]
    query = {}

    def reply(body):
        return httpx.Response(200, json=body)

    class TestEntra:
        def get(self, url, **kwargs):
            assert url == f"{authority}/v2.0/.well-known/openid-configuration"
            return reply({
                "authorization_endpoint": f"{authority}/oauth2/v2.0/authorize",
                "token_endpoint": f"{authority}/oauth2/v2.0/token",
                "issuer": f"{authority}/v2.0",
            })

        def post(self, url, *, data, **kwargs):
            assert url == f"{authority}/oauth2/v2.0/token"
            challenge = base64.urlsafe_b64encode(
                hashlib.sha256(data["code_verifier"].encode()).digest()
            ).decode().rstrip("=")
            assert challenge == query["code_challenge"][0]
            now = int(time.time())
            claims = {
                "iss": f"{authority}/v2.0", "aud": client_id, "tid": tenant_id, "oid": "alice",
                "sub": "alice", "iat": now, "exp": now + 3600, "nonce": query["nonce"][0],
            }
            return reply({
                "id_token": jwt.encode(claims, "fixture-signing-key-for-test-only", algorithm="HS256"),
                "access_token": "fixture-access-token", "expires_in": 3600, "token_type": "Bearer",
            })

    manager = RedisMSALSessionManager(
        redis_client=InMemoryRedisClient(), tenant_id=tenant_id, client_id=client_id,
        client_secret="fixture-secret",
        msal_app_factory=lambda **kwargs: msal.ConfidentialClientApplication(http_client=TestEntra(), **kwargs),
    )
    url, state = manager.build_auth_url(
        browser_binding="browser-fixture", redirect_uri="https://portal.test/callback", scopes=("User.Read",),
    )
    query.update(parse_qs(urlsplit(url).query))
    assert query["code_challenge_method"] == ["S256"]
    _, session = manager.complete_auth_code_flow(
        code="fixture-code", state=state, browser_binding="browser-fixture",
    )
    assert session["oid"] == "alice"

def _generate_rsa_jwk(kid: str) -> tuple[Any, dict[str, Any]]:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk_dict = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(private_key.public_key()))
    jwk_dict["kid"] = kid
    jwk_dict["use"] = "sig"
    jwk_dict["alg"] = "RS256"
    return private_key, jwk_dict


def test_signing_key_cache_limits_refresh_and_recovers_after_provider_failure(monkeypatch):
    _, key = _generate_rsa_jwk("known")
    now = 100.0
    calls = 0
    available = False
    monkeypatch.setattr("platform_core.auth.time", SimpleNamespace(monotonic=lambda: now))

    def issuer(_):
        nonlocal calls
        calls += 1
        if not available:
            return httpx.Response(503)
        return httpx.Response(200, json={"keys": [key]})

    async def check():
        nonlocal now, available
        async with httpx.AsyncClient(transport=httpx.MockTransport(issuer)) as client:
            validator = EntraJWTValidator(
                tenant_id="tenant-fixture", allowed_audiences=("api-fixture",), http_client=client,
            )
            with pytest.raises(IdentityProviderUnavailable):
                await validator.get_signing_key("known")
            available = True
            with pytest.raises(IdentityProviderUnavailable):
                await validator.get_signing_key("known")
            assert calls == 1
            now += 6
            assert await validator.get_signing_key("known")
            for key_id in ("unknown-one", "unknown-two"):
                with pytest.raises(AuthError, match="Unknown Entra signing key"):
                    await validator.get_signing_key(key_id)
            assert calls == 3
            assert await validator.get_signing_key("known")
            assert calls == 3

    asyncio.run(check())


def test_entra_jwt_validator_jwks_kid_refresh_claims_obo_and_graph_ssrf() -> None:
    async def _run() -> None:
        priv1, jwk1 = _generate_rsa_jwk("kid-1")
        priv2, jwk2 = _generate_rsa_jwk("kid-2")
        jwks_fetches = 0
        active_jwks = [jwk1]

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal jwks_fetches
            url = str(request.url)
            if url == "https://login.microsoftonline.com/tenant-1/discovery/v2.0/keys":
                jwks_fetches += 1
                return httpx.Response(200, json={"keys": active_jwks})
            if url == "https://login.microsoftonline.com/tenant-1/oauth2/v2.0/token":
                body = request.content.decode("utf-8")
                assert "urn%3Aietf%3Aparams%3Aoauth%3Agrant-type%3Ajwt-bearer" in body
                return httpx.Response(200, json={"access_token": "obo-graph-token"})
            if url == "https://graph.microsoft.com/v1.0/me/transitiveMemberOf/microsoft.graph.group?$select=id,displayName":
                return httpx.Response(
                    200,
                    json={
                        "value": [{"id": "grp-1"}],
                        "@odata.nextLink": "https://graph.microsoft.com/v1.0/me/transitiveMemberOf?$skiptoken=page2",
                    },
                )
            if url == "https://graph.microsoft.com/v1.0/me/transitiveMemberOf?$skiptoken=page2":
                return httpx.Response(200, json={"value": [{"id": "grp-2"}]})
            return httpx.Response(500, json={"error": "boom"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            validator = EntraJWTValidator(
                tenant_id="tenant-1",
                allowed_audiences=["api://platform"],
                client_id="api-client",
                client_secret="api-secret",
                http_client=http,
            )
            now = int(time.time())
            base_claims = {
                "iss": "https://login.microsoftonline.com/tenant-1/v2.0",
                "aud": "api://platform",
                "tid": "tenant-1",
                "oid": "user-oid-1",
                "sub": "user-sub-1",
                "preferred_username": "alice@example.com",
                "scp": "Dictionary.Read TableData.Read",
                "roles": ["service_operator"],
                "amr": ["pwd", "mfa"],
                "exp": now + 300,
            }
            tok1 = jwt.encode(base_claims, priv1, algorithm="RS256", headers={"kid": "kid-1"})
            user = await validator.validate_token(
                tok1,
                required_scopes=["Dictionary.Read"],
                require_mfa=True,
            )
            assert user.oid == "user-oid-1"
            assert user.roles == ("service_operator",)
            assert jwks_fetches == 1

            # Key rotation: concurrent unknown kid-2 triggers only ONE JWKS refresh under asyncio.Lock
            active_jwks = [jwk1, jwk2]
            tok2 = jwt.encode(base_claims, priv2, algorithm="RS256", headers={"kid": "kid-2"})
            u_a, u_b = await asyncio.gather(
                validator.validate_token(tok2),
                validator.validate_token(tok2),
            )
            assert u_a.oid == u_b.oid == "user-oid-1"
            assert jwks_fetches == 2

            # Fail-closed checks: wrong tid, missing scope, missing MFA
            bad_tid = jwt.encode({**base_claims, "tid": "other"}, priv2, algorithm="RS256", headers={"kid": "kid-2"})
            with pytest.raises(AuthError, match="tenant"):
                await validator.validate_token(bad_tid)

            no_mfa = jwt.encode({**base_claims, "amr": ["pwd"]}, priv2, algorithm="RS256", headers={"kid": "kid-2"})
            with pytest.raises(AuthorizationError, match="MFA"):
                await validator.validate_token(no_mfa, require_mfa=True)

            with pytest.raises(AuthorizationError, match="scope"):
                await validator.validate_token(tok2, required_scopes=["Admin.Write"])

            # OBO + Graph pagination + Redis caching
            obo = await validator.exchange_obo_token(tok2, ["https://graph.microsoft.com/.default"])
            assert obo["access_token"] == "obo-graph-token"

            redis_client = InMemoryRedisClient()
            groups = await validator.resolve_group_overage(
                obo["access_token"], "user-oid-1", redis_client=redis_client
            )
            assert groups == ["grp-1", "grp-2"]
            assert json.loads(redis_client.get("entra:groups:tenant-1:user-oid-1") or "[]") == [
                "grp-1",
                "grp-2",
            ]

    asyncio.run(_run())


def test_graph_overage_ssrf_and_fail_closed_no_error_cache() -> None:
    async def _run() -> None:
        def ssrf_handler(request: httpx.Request) -> httpx.Response:
            del request
            return httpx.Response(
                200,
                json={
                    "value": [{"id": "g1"}],
                    "@odata.nextLink": "https://evil.attacker.local/leak",
                },
            )

        redis_client = InMemoryRedisClient()
        async with httpx.AsyncClient(transport=httpx.MockTransport(ssrf_handler)) as http:
            validator = EntraJWTValidator(
                tenant_id="tenant-1",
                allowed_audiences=["api://platform"],
                http_client=http,
            )
            with pytest.raises(AuthError, match="untrusted Graph"):
                await validator.resolve_group_overage("tok", "oid-ssrf", redis_client=redis_client)
        # Fail-closed: errors NEVER cached in Redis
        assert redis_client.get("entra:groups:tenant-1:oid-ssrf") is None

    asyncio.run(_run())


def test_rbac_roles_and_all_15_mock_personas(monkeypatch: pytest.MonkeyPatch) -> None:
    expected_personas = {
        "mock-finance",
        "mock-research",
        "mock-hr",
        "mock-it",
        "mock-admin",
        "mock-ops-viewer",
        "mock-service-operator",
        "mock-brand-admin",
        "mock-access-approver",
        "mock-api-steward",
        "mock-human-finance",
        "mock-human-research",
        "mock-human-denied",
        "mock-workload-etl",
        "mock-workload-unmapped",
    }
    assert expected_personas.issubset(set(MOCK_PERSONAS.keys()))
    assert ROLES == {
        "operations_viewer",
        "service_operator",
        "brand_administrator",
        "access_approver",
        "api_steward",
        "admin",
    }

    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("ENABLE_MOCK_AUTH", "true")
    assert resolve_mock_persona("mock-admin") is None

    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("ENABLE_MOCK_AUTH", "true")

    app = FastAPI()

    @app.middleware("http")
    async def attach_mock_user(request: Request, call_next):
        auth = request.headers.get("Authorization", "")
        token = auth.removeprefix("Bearer ").strip()
        request.state.user = resolve_mock_persona(token)
        return await call_next(request)

    @app.get("/ops")
    def ops_endpoint(user=Depends(require_roles("service_operator"))):
        return {"email": user.email}

    client = TestClient(app)
    assert client.get("/ops").status_code == 401
    assert client.get("/ops", headers={"Authorization": "Bearer mock-ops-viewer"}).status_code == 403
    assert client.get("/ops", headers={"Authorization": "Bearer mock-service-operator"}).status_code == 200
    # admin is superset
    assert client.get("/ops", headers={"Authorization": "Bearer mock-admin"}).status_code == 200


def test_browser_auth_sign_out_with_and_without_csrf() -> None:
    redis_client = InMemoryRedisClient()

    def build_client(csrf_cookie: str) -> tuple[BrowserAuth, TestClient]:
        manager = RedisMSALSessionManager(
            redis_client=redis_client,
            client_id=f"cid-{csrf_cookie or 'nocsrf'}",
            client_secret="fixture-secret",
            tenant_id="tenant-1",
            msal_app_factory=_FakeMSALApp,
        )
        auth = BrowserAuth(
            manager,
            app_name=f"app-{csrf_cookie or 'nocsrf'}",
            redirect_uri="https://portal.test/callback",
            scopes=("User.Read",),
            csrf_cookie=csrf_cookie,
        )
        app = FastAPI()
        app.get("/login")(auth.login)
        app.get("/callback")(auth.callback)

        @app.post("/logout")
        def logout(request: Request, response: Response) -> dict[str, str]:
            return {"logout_url": auth.sign_out(request, response)}

        return auth, TestClient(app, base_url="https://portal.test", follow_redirects=False)

    # 1) With csrf_cookie configured: X-CSRF-Token is required on sign_out
    auth_csrf, client_csrf = build_client("fixture-csrf")
    login_resp = client_csrf.get("/login", params={"return_to": "/home"})
    state = parse_qs(urlsplit(login_resp.headers["location"]).query)["state"][0]
    cb_resp = client_csrf.get("/callback", params={"code": "alice", "state": state})
    assert cb_resp.status_code == 303
    sid = client_csrf.cookies.get(auth_csrf.session_cookie)
    csrf_val = client_csrf.cookies.get("fixture-csrf")
    assert sid and csrf_val

    assert client_csrf.post("/logout").status_code == 403
    assert client_csrf.post("/logout", headers={"X-CSRF-Token": "wrong"}).status_code == 403
    assert auth_csrf.manager.get_session(sid) is not None

    ok_logout = client_csrf.post("/logout", headers={"X-CSRF-Token": csrf_val})
    assert ok_logout.status_code == 200
    assert ok_logout.json()["logout_url"].startswith(
        "https://login.microsoftonline.com/tenant-1/oauth2/v2.0/logout?"
    )
    assert auth_csrf.manager.get_session(sid) is None
    # Calling logout without an active session still clears cookies and returns logout URL
    assert client_csrf.post("/logout").status_code == 200

    # 2) With csrf_cookie="" (empty): sign_out must NOT fail with 403
    auth_no_csrf, client_no_csrf = build_client("")
    login_2 = client_no_csrf.get("/login", params={"return_to": "/tables"})
    state_2 = parse_qs(urlsplit(login_2.headers["location"]).query)["state"][0]
    cb_2 = client_no_csrf.get("/callback", params={"code": "bob", "state": state_2})
    assert cb_2.status_code == 303
    assert client_no_csrf.cookies.get("fixture-csrf") is None
    sid_2 = client_no_csrf.cookies.get(auth_no_csrf.session_cookie)
    assert sid_2

    logout_2 = client_no_csrf.post("/logout")
    assert logout_2.status_code == 200
    assert logout_2.json()["logout_url"].startswith(
        "https://login.microsoftonline.com/tenant-1/oauth2/v2.0/logout?"
    )
    assert auth_no_csrf.manager.get_session(sid_2) is None


def test_browser_auth_login_callback_errors_and_old_session_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    redis_client = InMemoryRedisClient()
    manager = RedisMSALSessionManager(
        redis_client=redis_client,
        client_id="cid",
        client_secret="sec",
        tenant_id="tenant-1",
        msal_app_factory=_FakeMSALApp,
    )
    auth = BrowserAuth(
        manager,
        app_name="portal",
        redirect_uri="https://portal.test/callback",
        scopes=("User.Read",),
        csrf_cookie="portal-csrf",
    )
    app = FastAPI()
    app.get("/login")(auth.login)
    app.get("/callback")(auth.callback)
    client = TestClient(app, base_url="https://portal.test", follow_redirects=False)

    # First login & callback establishes an existing session
    login_1 = client.get("/login")
    state_1 = parse_qs(urlsplit(login_1.headers["location"]).query)["state"][0]
    assert client.get("/callback", params={"code": "alice", "state": state_1}).status_code == 303
    old_sid = client.cookies.get(auth.session_cookie)
    assert old_sid and manager.get_session(old_sid) is not None

    # Second login & callback replaces and deletes old_sid
    login_2 = client.get("/login")
    state_2 = parse_qs(urlsplit(login_2.headers["location"]).query)["state"][0]
    assert client.get("/callback", params={"code": "bob", "state": state_2}).status_code == 303
    new_sid = client.cookies.get(auth.session_cookie)
    assert new_sid and new_sid != old_sid
    assert manager.get_session(old_sid) is None

    # Invalid callback state -> 401
    assert client.get("/callback", params={"code": "bob", "state": "bad-state"}).status_code == 401

    # Login failures -> 503
    for exc in (
        AuthError("boom"),
        RedisError("redis down"),
        httpx.ConnectError("network down"),
    ):
        monkeypatch.setattr(manager, "build_auth_url", lambda **_kw: (_ for _ in ()).throw(exc))
        assert client.get("/login").status_code == 503

    # Callback transient failures -> 503
    for exc in (
        IdentityProviderUnavailable("idp 503"),
        RedisError("redis down"),
        httpx.ConnectError("network down"),
    ):
        monkeypatch.setattr(manager, "complete_auth_code_flow", lambda **_kw: (_ for _ in ()).throw(exc))
        assert client.get("/callback", params={"code": "x", "state": "y"}).status_code == 503

    # Default httpx client path in RedisMSALSessionManager maps MsalServiceError -> IdentityProviderUnavailable
    def fail_503(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"error": "temporarily_unavailable"})

    with httpx.Client(transport=httpx.MockTransport(fail_503)) as sync_http:
        live_mgr = RedisMSALSessionManager(
            redis_client=redis_client,
            client_id="cid",
            client_secret="sec",
            tenant_id="11111111-1111-1111-1111-111111111111",
            http_client=sync_http,
        )
        with pytest.raises(IdentityProviderUnavailable):
            live_mgr.build_auth_url(
                browser_binding="b1",
                redirect_uri="https://portal.test/callback",
                scopes=("User.Read",),
            )


def test_browser_auth_groups_overage_and_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    redis_client = InMemoryRedisClient()
    manager = RedisMSALSessionManager(
        redis_client=redis_client,
        client_id="cid",
        client_secret="sec",
        tenant_id="tenant-1",
        msal_app_factory=_FakeMSALApp,
    )
    auth = BrowserAuth(
        manager,
        app_name="portal",
        redirect_uri="https://portal.test/callback",
        scopes=("User.Read",),
    )

    async def _run() -> None:
        # Non-overage returns embedded groups directly
        direct = await auth.groups({"groups_overage": False, "groups": ["g-inline"]})
        assert direct == ["g-inline"]

        # Create real session with overage
        sid = manager.create_session(user_info={"oid": "oid-1", "home_account_id": "oid-1.tenant-1"})
        session = {"session_id": sid, "oid": "oid-1", "groups_overage": True, "groups": []}

        # Missing silent token -> 403
        monkeypatch.setattr(manager, "acquire_token_silent", lambda *_a, **_kw: None)
        with pytest.raises(Exception) as exc_403:
            await auth.groups(session)
        assert getattr(exc_403.value, "status_code", None) == 403

        # Graph error -> 503 and does not cache
        monkeypatch.setattr(
            manager, "acquire_token_silent", lambda *_a, **_kw: {"access_token": "tok-1"}
        )

        async def fail_graph(self, _tok: str, _oid: str) -> list[str]:
            raise AuthError("graph failed")

        monkeypatch.setattr(EntraJWTValidator, "resolve_group_overage", fail_graph)
        with pytest.raises(Exception) as exc_503:
            await auth.groups(session)
        assert getattr(exc_503.value, "status_code", None) == 503

        # Success caches in Redis; subsequent call hits cache without calling Graph
        calls = {"graph": 0}

        async def ok_graph(self, tok: str, oid: str) -> list[str]:
            assert tok == "tok-1" and oid == "oid-1"
            calls["graph"] += 1
            return ["grp-a", "grp-b"]

        monkeypatch.setattr(EntraJWTValidator, "resolve_group_overage", ok_graph)
        assert await auth.groups(session) == ["grp-a", "grp-b"]
        assert await auth.groups(session) == ["grp-a", "grp-b"]
        assert calls["graph"] == 1

    asyncio.run(_run())


def test_configure_browser_auth_guards_and_env_cache_key(monkeypatch: pytest.MonkeyPatch) -> None:
    configure_browser_auth.cache_clear()
    try:
        monkeypatch.setenv("ENVIRONMENT", "development")
        monkeypatch.setenv("PLATFORM_AUTH_REDIS_URL", "redis://localhost:6379/0")
        monkeypatch.delenv("PLATFORM_AUTH_REDIS_PASSWORD", raising=False)
        monkeypatch.delenv("REDIS_PASSWORD", raising=False)

        with pytest.raises(ConfigError, match="incomplete"):
            configure_browser_auth("portal", "t1", "c1", "", "https://portal.test/cb")

        with pytest.raises(ConfigError, match="valid Entra redirect"):
            configure_browser_auth("portal", "t1", "c1", "s1", "https://portal.test/cb?foo=1")

        with pytest.raises(ConfigError, match="HTTPS Entra redirect"):
            configure_browser_auth("portal", "t1", "c1", "s1", "http://portal.example.com/cb")

        # Dev localhost HTTP works and caches singleton for identical env
        auth_dev_1 = configure_browser_auth("portal", "t1", "c1", "s1", "http://localhost:8501/cb")
        auth_dev_2 = configure_browser_auth("portal", "t1", "c1", "s1", "http://localhost:8501/cb")
        assert auth_dev_1 is auth_dev_2
        assert auth_dev_1.secure is False

        # Changing Redis URL env invalidates cache key instead of returning stale singleton
        monkeypatch.setenv("PLATFORM_AUTH_REDIS_URL", "redis://localhost:6380/1")
        auth_dev_3 = configure_browser_auth("portal", "t1", "c1", "s1", "http://localhost:8501/cb")
        assert auth_dev_3 is not auth_dev_1

        # Staging/prod requires HTTPS redirect + authenticated rediss://
        monkeypatch.setenv("ENVIRONMENT", "staging")
        with pytest.raises(ConfigError, match="HTTPS Entra redirect"):
            configure_browser_auth("portal", "t1", "c1", "s1", "http://localhost:8501/cb")

        with pytest.raises(ConfigError, match="authenticated Redis over TLS"):
            configure_browser_auth("portal", "t1", "c1", "s1", "https://portal.test/cb")

        monkeypatch.setenv("PLATFORM_AUTH_REDIS_URL", "rediss://redis.internal:6380/0")
        monkeypatch.setenv("PLATFORM_AUTH_REDIS_PASSWORD", "redis-secret")
        auth_staging = configure_browser_auth("portal", "t1", "c1", "s1", "https://portal.test/cb")
        assert auth_staging is not auth_dev_3
        assert auth_staging.secure is True

        # Switching ENVIRONMENT to production with same args must not return staging singleton
        monkeypatch.setenv("ENVIRONMENT", "production")
        auth_prod = configure_browser_auth("portal", "t1", "c1", "s1", "https://portal.test/cb")
        assert auth_prod is not auth_staging
    finally:
        configure_browser_auth.cache_clear()


def test_safe_external_href_validation() -> None:
    from platform_core.auth import safe_external_href

    assert safe_external_href("https://app.powerbi.com/groups/me") == "https://app.powerbi.com/groups/me"
    assert safe_external_href("http://localhost:8501/?tab=overview") == "http://localhost:8501/?tab=overview"
    assert safe_external_href("/api/v1/auth/login") == "/api/v1/auth/login"
    assert safe_external_href("  https://example.org/path  ") == "https://example.org/path"

    assert safe_external_href(None) is None
    assert safe_external_href("") is None
    assert safe_external_href("   ") is None
    assert safe_external_href("javascript:alert(1)") is None
    assert safe_external_href("data:text/html,<script>alert(1)</script>") is None
    assert safe_external_href("//evil.example.com/phish") is None
    assert safe_external_href("/ok\r\nInjected: header") is None
    assert safe_external_href("/path\tsegment") is None
    assert safe_external_href("https://[invalid") is None
    assert safe_external_href("https://example.org\\bad") is None


def test_resolve_entra_groups_inline_overage_and_flush() -> None:
    from platform_core.auth import entra_groups_cache_key, flush_entra_groups_cache

    calls = {"obo": 0, "graph": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/oauth2/v2.0/token"):
            calls["obo"] += 1
            return httpx.Response(200, json={"access_token": "graph-obo-tok"})
        if "transitiveMemberOf" in str(request.url):
            calls["graph"] += 1
            if "fail-oid" in request.headers.get("Authorization", ""):
                return httpx.Response(500, json={"error": "boom"})
            return httpx.Response(200, json={"value": [{"id": "grp-1"}, {"id": "grp-2"}]})
        return httpx.Response(404)

    async def _run() -> None:
        redis_client = InMemoryRedisClient()
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
            validator = EntraJWTValidator(
                tenant_id="tenant-g",
                allowed_audiences=("api://test",),
                client_id="cid",
                client_secret="csec",
                http_client=http_client,
            )

            # 1. Inline groups short-circuit without calling OBO/Graph
            assert await validator.resolve_entra_groups(
                {"groups": ["b", "a", "b"]},
                "tok-inline",
                oid="oid-1",
                redis_client=redis_client,
            ) == ["a", "b"]
            assert calls["obo"] == 0 and calls["graph"] == 0

            # 2. No inline and no overage -> []
            assert await validator.resolve_entra_groups(
                {"sub": "oid-1"},
                "tok-none",
                oid="oid-1",
                redis_client=redis_client,
            ) == []

            # 3. Overage -> exchanges OBO, calls Graph once, caches in Redis
            overage_claims = {"_claim_names": {"groups": "src1"}}
            assert await validator.resolve_entra_groups(
                overage_claims,
                "tok-overage",
                oid="oid-overage",
                redis_client=redis_client,
            ) == ["grp-1", "grp-2"]
            assert calls["obo"] == 1 and calls["graph"] == 1

            # 4. Cache hit avoids repeating OBO/Graph
            assert await validator.resolve_entra_groups(
                overage_claims,
                "tok-overage",
                oid="oid-overage",
                redis_client=redis_client,
            ) == ["grp-1", "grp-2"]
            assert calls["obo"] == 1 and calls["graph"] == 1

            # 5. Single-OID flush deletes cached entry and forces fresh Graph call
            assert flush_entra_groups_cache(redis_client, "tenant-g", oid="oid-overage") == 1
            assert await validator.resolve_entra_groups(
                overage_claims,
                "tok-overage",
                oid="oid-overage",
                redis_client=redis_client,
            ) == ["grp-1", "grp-2"]
            assert calls["obo"] == 2 and calls["graph"] == 2

            # 6. Global flush bumps epoch (versioned cache key)
            old_key = entra_groups_cache_key(redis_client, "tenant-g", "oid-overage")
            epoch = flush_entra_groups_cache(redis_client, "tenant-g")
            assert epoch == 1
            new_key = entra_groups_cache_key(redis_client, "tenant-g", "oid-overage")
            assert new_key != old_key
            assert await validator.resolve_entra_groups(
                overage_claims,
                "tok-overage",
                oid="oid-overage",
                redis_client=redis_client,
            ) == ["grp-1", "grp-2"]
            assert calls["obo"] == 3 and calls["graph"] == 3

            # 7. Fail-closed on OBO/Graph error -> []
            validator.client_secret = ""
            assert await validator.resolve_entra_groups(
                overage_claims,
                "tok-fail",
                oid="oid-fail",
                redis_client=redis_client,
            ) == []

    asyncio.run(_run())
