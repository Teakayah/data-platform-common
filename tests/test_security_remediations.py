"""Security regression tests for XSS, CSRF/browser groups epoch, headers, CSV, cache bounds, and Helm."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from jsonschema import ValidationError, validate

from platform_core import table_api_client
from platform_core.admin import sanitize_csv_cell
from platform_core.auth import (
    RedisMSALSessionManager,
    flush_entra_groups_cache,
)
from platform_core.browser_auth import BrowserAuth
from platform_core.middleware import SecurityHeadersMiddleware
from platform_core.redis_client import InMemoryRedisClient
from platform_ui.chrome import build_brand_hero_mark_html, build_header_observer_js
from platform_ui.components import build_brand_preview_card_html


def test_header_observer_js_escapes_script_breakout() -> None:
    malicious = 'Acme </script><img src=x onerror=alert(1)>'
    script = build_header_observer_js("light", locale="en", page_title=malicious)
    assert "</script>" not in script[:-9]  # only the closing </script> at EOF
    assert "\\u003c/script\\u003e" in script


def test_brand_hero_mark_and_preview_card_reject_unsafe_inputs() -> None:
    bad_logo_html = build_brand_hero_mark_html(
        {"logo_url": "//evil.example/logo.png"},
        title="Safe Corp",
    )
    assert "//evil.example" not in bad_logo_html
    assert "platform-wordmark" in bad_logo_html

    bad_proto_html = build_brand_hero_mark_html(
        {"logo_url": "http:foo"},
        title="Safe Corp",
    )
    assert "http:foo" not in bad_proto_html

    card_html = build_brand_preview_card_html(
        "<Acme>",
        {"paper": "#FAF7F0;background-image:url(https://evil.example)", "ink": "#14110C"},
        mode_label="Light",
    )
    assert "evil.example" not in card_html
    assert "&lt;Acme&gt;" in card_html


def test_browser_auth_groups_respect_entra_epoch_flush() -> None:
    redis = InMemoryRedisClient()
    mgr = RedisMSALSessionManager(
        redis_client=redis,
        client_id="cid",
        client_secret="secret",
        tenant_id="tenant-1",
    )
    mgr.acquire_token_silent = lambda sid, scopes: {"access_token": "graph-tok"}  # type: ignore[method-assign]
    auth = BrowserAuth(mgr, app_name="portal", redirect_uri="https://portal.example/cb", scopes=("User.Read",))

    from platform_core.auth import EntraJWTValidator

    calls: list[int] = []
    responses = [["grp-old"], ["grp-new"]]

    async def fake_resolve(self, token: str, oid: str, **kwargs):  # type: ignore[no-untyped-def]
        idx = len(calls)
        calls.append(1)
        return responses[idx]

    orig = EntraJWTValidator.resolve_group_overage
    EntraJWTValidator.resolve_group_overage = fake_resolve  # type: ignore[method-assign]
    try:
        session = {"session_id": "sid-1", "oid": "oid-1", "groups_overage": True, "groups": []}
        assert asyncio.run(auth.groups(session)) == ["grp-old"]
        assert asyncio.run(auth.groups(session)) == ["grp-old"]
        assert len(calls) == 1

        flush_entra_groups_cache(redis, "tenant-1")
        assert asyncio.run(auth.groups(session)) == ["grp-new"]
        assert len(calls) == 2
    finally:
        EntraJWTValidator.resolve_group_overage = orig  # type: ignore[assignment]


def test_table_api_client_mock_token_guard_and_cache_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    table_api_client.clear_published_apis_cache()
    monkeypatch.setenv("TABLE_DATA_API_MOCK_TOKEN", "mock-secret-token")
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("ENABLE_MOCK_AUTH", "false")
    assert table_api_client._resolve_bearer_token(None) == ""

    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("ENABLE_MOCK_AUTH", "true")
    assert table_api_client._resolve_bearer_token(None) == "mock-secret-token"

    # Cache stays bounded at _MAX_CACHE_ENTRIES
    monkeypatch.setattr(
        table_api_client.httpx,
        "get",
        lambda url, headers=None, timeout=2.0: httpx.Response(
            200, json=[{"dataset_id": "cat.sch.t"}], request=httpx.Request("GET", url)
        ),
    )
    for idx in range(table_api_client._MAX_CACHE_ENTRIES + 20):
        table_api_client.fetch_authorized_published_apis(
            bearer_token=f"tok-{idx}",
            base_url="http://api.local",
            ttl_seconds=60.0,
        )
    assert len(table_api_client._PUBLISHED_APIS_CACHE) <= table_api_client._MAX_CACHE_ENTRIES
    table_api_client.clear_published_apis_cache()


def test_sanitize_csv_cell_neutralizes_formulas() -> None:
    assert sanitize_csv_cell("=cmd|'/C calc'!A0") == "'=cmd|'/C calc'!A0"
    assert sanitize_csv_cell("  +SUM(A1:A2)") == "'  +SUM(A1:A2)"
    assert sanitize_csv_cell("-1+1") == "'-1+1"
    assert sanitize_csv_cell("@SUM(1,1)") == "'@SUM(1,1)"
    assert sanitize_csv_cell("\t=1") == "'\t=1"
    assert sanitize_csv_cell("normal text") == "normal text"
    assert sanitize_csv_cell(42) == 42


def test_security_headers_include_hsts_in_staging_and_default_referrer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ENVIRONMENT", "staging")
    app = FastAPI()
    app.add_middleware(SecurityHeadersMiddleware)

    @app.get("/ping")
    def ping() -> dict[str, bool]:
        return {"ok": True}

    resp = TestClient(app).get("/ping")
    assert resp.status_code == 200
    assert "max-age=31536000" in resp.headers["Strict-Transport-Security"]
    assert resp.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"


def test_helm_schema_and_templates_hardened() -> None:
    root = Path(__file__).resolve().parent.parent
    schema = json.loads((root / "charts" / "platform-app" / "values.schema.json").read_text(encoding="utf-8"))
    import yaml

    vals = yaml.safe_load((root / "charts" / "platform-app" / "values.yaml").read_text(encoding="utf-8"))
    vals["ingress"]["annotations"] = {"nginx.ingress.kubernetes.io/configuration-snippet": "more_set_headers foo;"}
    with pytest.raises(ValidationError):
        validate(instance=vals, schema=schema)

    np_tpl = (root / "charts" / "platform-app" / "templates" / "_networkpolicy.tpl").read_text(encoding="utf-8")
    assert "k8s-app" in np_tpl
    ing_tpl = (root / "charts" / "platform-app" / "templates" / "_ingress.tpl").read_text(encoding="utf-8")
    assert "session-cookie-secure" in ing_tpl
    dep_tpl = (root / "charts" / "platform-app" / "templates" / "_deployment.tpl").read_text(encoding="utf-8")
    assert "sizeLimit: 256Mi" in dep_tpl
    cd_yml = (root / ".github" / "workflows" / "reusable-helm-cd.yml").read_text(encoding="utf-8")
    assert "environment: ${{ inputs.environment }}" in cd_yml
