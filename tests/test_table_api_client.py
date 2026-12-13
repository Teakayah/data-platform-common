"""Tests for platform_core.table_api_client."""
from __future__ import annotations

import httpx
import pytest

from platform_core import table_api_client as client


@pytest.fixture(autouse=True)
def _reset_cache():
    client.clear_published_apis_cache()
    yield
    client.clear_published_apis_cache()


def test_fetch_caches_within_ttl_and_isolates_tokens(monkeypatch):
    calls: list[str] = []

    def fake_get(url, headers=None, timeout=2.0):
        auth = (headers or {}).get("Authorization", "")
        calls.append(auth)
        req = httpx.Request("GET", url)
        return httpx.Response(
            200,
            json=[
                {
                    "dataset_id": f"cat.sch.{len(calls)}",
                    "catalog_name": "cat",
                    "schema_name": "sch",
                    "table_name": str(len(calls)),
                }
            ],
            request=req,
        )

    monkeypatch.setattr(client.httpx, "get", fake_get)

    first = client.fetch_authorized_published_apis(bearer_token="tok-a", base_url="http://api.local", ttl_seconds=60.0)
    second = client.fetch_authorized_published_apis(bearer_token="tok-a", base_url="http://api.local", ttl_seconds=60.0)
    assert first == second == {"cat.sch.1": {"dataset_id": "cat.sch.1", "catalog_name": "cat", "schema_name": "sch", "table_name": "1"}}
    assert len(calls) == 1

    # Different bearer token must not hit tok-a cache
    other = client.fetch_authorized_published_apis(bearer_token="tok-b", base_url="http://api.local", ttl_seconds=60.0)
    assert "cat.sch.2" in other
    assert len(calls) == 2

    # Explicit invalidation forces refetch
    client.clear_published_apis_cache()
    refreshed = client.fetch_authorized_published_apis(bearer_token="tok-a", base_url="http://api.local", ttl_seconds=60.0)
    assert "cat.sch.3" in refreshed
    assert len(calls) == 3


def test_fetch_cache_expiry_and_no_negative_caching(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(client.time, "monotonic", lambda: now[0])
    responses = [
        httpx.Response(503, json={"detail": "down"}, request=httpx.Request("GET", "http://api.local/api/v1/tables")),
        httpx.Response(200, json=[{"dataset_id": "cat.sch.tbl"}], request=httpx.Request("GET", "http://api.local/api/v1/tables")),
        httpx.Response(200, json=[{"dataset_id": "cat.sch.tbl2"}], request=httpx.Request("GET", "http://api.local/api/v1/tables")),
    ]
    calls = 0

    def fake_get(url, headers=None, timeout=2.0):
        nonlocal calls
        resp = responses[calls]
        calls += 1
        return resp

    monkeypatch.setattr(client.httpx, "get", fake_get)

    # 503 fails open and does NOT poison cache
    assert client.fetch_authorized_published_apis(base_url="http://api.local", ttl_seconds=30.0) == {}
    assert client.fetch_authorized_published_apis(base_url="http://api.local", ttl_seconds=30.0) == {
        "cat.sch.tbl": {"dataset_id": "cat.sch.tbl"}
    }
    assert calls == 2

    # Advance past TTL -> refetches
    now[0] = 131.0
    assert client.fetch_authorized_published_apis(base_url="http://api.local", ttl_seconds=30.0) == {
        "cat.sch.tbl2": {"dataset_id": "cat.sch.tbl2"}
    }
    assert calls == 3


def test_request_api_publication_and_snippets(monkeypatch):
    monkeypatch.setattr(client.httpx, "get", lambda *a, **kw: httpx.Response(200, json=[{"dataset_id": "c.s.t"}], request=httpx.Request("GET", a[0])))
    client.fetch_authorized_published_apis(base_url="http://api.local")
    assert client._PUBLISHED_APIS_CACHE

    def fake_post(url, json=None, headers=None, timeout=4.0):
        return httpx.Response(201, json={"dataset_id": "c.s.t"}, request=httpx.Request("POST", url))

    monkeypatch.setattr(client.httpx, "post", fake_post)
    ok, res = client.request_api_publication("c", "s", "t", "Need access", base_url="http://api.local")
    assert ok is True
    assert res == "c.s.t"
    assert not client._PUBLISHED_APIS_CACHE

    snippets = client.build_consumer_snippets(
        {
            "catalog_name": "c",
            "schema_name": "s",
            "table_name": "t",
            "allowed_columns": ["id", "name"],
            "allow_pk_lookup": True,
            "primary_key_column": "id",
            "allow_sorting": True,
            "allow_aggregates": True,
            "query_mode": "curated_presets_only",
        },
        api_base_url="http://api.local",
    )
    assert snippets["query_url"] == "http://api.local/api/v1/tables/c/s/t/query"
    assert "PK (id)" in snippets["capabilities"]
    assert "Curated Presets" in snippets["capabilities"]
    assert "Aggregate" in snippets["capabilities"]
