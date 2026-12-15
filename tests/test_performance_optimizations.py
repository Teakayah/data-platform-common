"""Regression tests for platform performance optimizations."""
from __future__ import annotations

import httpx
from platform_core import table_api_client
from platform_ui import chrome, theme


def test_table_api_client_require_token_and_error_backoff(monkeypatch):
    table_api_client.clear_published_apis_cache()
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("ENABLE_MOCK_AUTH", "false")
    calls = {"n": 0}
    now = [100.0]
    monkeypatch.setattr(table_api_client.time, "monotonic", lambda: now[0])

    def fake_get(url, headers=None, timeout=2.0):
        calls["n"] += 1
        return httpx.Response(503, request=httpx.Request("GET", url))

    monkeypatch.setattr(table_api_client.httpx, "get", fake_get)

    assert table_api_client.fetch_authorized_published_apis(
        bearer_token="tok-1", base_url="http://api.local",
    ) == {}
    assert calls["n"] == 0

    # require_token=True short-circuits without any HTTP call when token is absent
    assert (
        table_api_client.fetch_authorized_published_apis(
            bearer_token=None,
            base_url="https://api.local",
            require_token=True,
        )
        == {}
    )
    assert calls["n"] == 0

    # error_ttl_seconds backs off transient errors for 15s
    assert (
        table_api_client.fetch_authorized_published_apis(
            bearer_token="tok-1",
            base_url="https://api.local",
            require_token=True,
            error_ttl_seconds=15.0,
        )
        == {}
    )
    assert (
        table_api_client.fetch_authorized_published_apis(
            bearer_token="tok-1",
            base_url="https://api.local",
            require_token=True,
            error_ttl_seconds=15.0,
        )
        == {}
    )
    assert calls["n"] == 1

    now[0] = 116.0
    table_api_client.fetch_authorized_published_apis(
        bearer_token="tok-1",
        base_url="https://api.local",
        require_token=True,
        error_ttl_seconds=15.0,
    )
    assert calls["n"] == 2
    table_api_client.clear_published_apis_cache()


def test_theme_css_cache_and_brand_client_error_backoff(monkeypatch):
    theme._read_css_file.cache_clear()
    first = theme._read_css_file(str(theme.EDITORIAL_CSS_PATH))
    second = theme._read_css_file(str(theme.EDITORIAL_CSS_PATH))
    assert first == second
    assert theme._read_css_file.cache_info().hits >= 1

    now = [200.0]
    monkeypatch.setattr(theme.time, "monotonic", lambda: now[0])
    calls = {"n": 0}
    fail_mode = {"fail": True}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if fail_mode["fail"]:
            return httpx.Response(503)
        return httpx.Response(200, json={"version": 2, "company_name": "Org Co"})

    client = theme.BrandProfileClient(
        "http://portal.local",
        ttl_seconds=60.0,
        error_ttl_seconds=15.0,
        transport=httpx.MockTransport(handler),
    )
    assert client.get_active_profile()["company_name"] == "Data Platform"
    assert client.get_active_profile()["company_name"] == "Data Platform"
    assert calls["n"] == 1  # backed off without hammering unreachable Portal

    fail_mode["fail"] = False
    assert client.get_active_profile(force_refresh=True)["company_name"] == "Org Co"
    assert calls["n"] == 2


def test_header_observer_js_coalesces_with_request_animation_frame():
    js = chrome.build_header_observer_js("light")
    assert "requestAnimationFrame" in js
    assert "__pending" in js
    assert "parentWin.__platformHeaderObserver" in js
