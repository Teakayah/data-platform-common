"""Coverage tests for platform_ui.notifications, platform_core.notifications, preferences, and table_api_client."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from platform_core import table_api_client
from platform_core.db import ReadOnlyDuckDBManager
from platform_core.notifications import (
    NotificationFeed,
    NotificationFollows,
    filter_follow_events,
)
from platform_core.outbox import WriteBehindStore
from platform_core.preferences import SharedThemePreferences, ThemePreferenceStore
from platform_core.redis_client import InMemoryRedisClient, RedisError
from platform_ui import notifications as ui_notifications


def test_render_browser_notifications_emits_escaped_payload_and_js(monkeypatch: pytest.MonkeyPatch) -> None:
    rendered: list[tuple[str, bool]] = []
    monkeypatch.setattr(
        ui_notifications.st,
        "html",
        lambda body, unsafe_allow_javascript=False: rendered.append((body, unsafe_allow_javascript)),
    )

    events = [{"id": "a" * 64, "code": "alert_1", "state": "firing", "occurred_at": "2026-12-12T10:00:00+00:00"}]
    ui_notifications.render_browser_notifications(
        scope='scope-"<x>',
        events=events,
        query={"env": "staging"},
        locale="fr",
    )
    assert len(rendered) == 1
    html_body, allow_js = rendered[0]
    assert allow_js is True
    assert "platform-notification-controls" in html_body
    assert "scope-\\&quot;&lt;x&gt;" in html_body
    assert "Notification" in html_body
    assert "<script>" in html_body


def test_notification_validation_and_filter_follow_events() -> None:
    redis = InMemoryRedisClient()
    now = datetime.now(timezone.utc)
    naive = datetime(2026, 12, 12, 10, 0, 0)

    with pytest.raises(ValueError):
        NotificationFeed(redis, namespace="INVALID SPACE", topic="alerts", environment="dev")
    with pytest.raises(ValueError):
        NotificationFollows(redis, namespace="console", topic="alerts", environment="dev", principal_id="  ")
    with pytest.raises(ValueError):
        NotificationFollows(redis, namespace="console", topic="alerts", environment="  ", principal_id="user-1")

    feed = NotificationFeed(redis, namespace="console", topic="alerts", environment="dev")
    with redis.pipeline() as pipe:
        with pytest.raises(ValueError):
            feed.append(pipe, code="code_a", state="unknown", incident_at=now, occurred_at=now)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            feed.append(pipe, code="code_a", state="firing", incident_at=naive, occurred_at=now)

    with pytest.raises(ValueError):
        filter_follow_events([], since=naive)

    assert filter_follow_events("not-a-list", since=now) == []

    valid_id = hashlib.sha256(b"evt-1").hexdigest()
    old_ts = (now - timedelta(minutes=2)).isoformat()
    new_ts = (now + timedelta(minutes=2)).isoformat()
    filtered = filter_follow_events(
        [
            "not-a-dict",
            {"id": "bad", "code": "ok", "state": "firing", "occurred_at": new_ts},
            {"id": valid_id, "code": "BAD CODE!", "state": "firing", "occurred_at": new_ts},
            {"id": valid_id, "code": "ok", "state": "other", "occurred_at": new_ts},
            {"id": valid_id, "code": "ok", "state": "firing", "occurred_at": "not-an-iso"},
            {"id": valid_id, "code": "ok", "state": "firing", "occurred_at": old_ts},
            {"id": valid_id, "code": "ok", "state": "resolved", "occurred_at": new_ts, "extra": "dropped"},
        ],
        since=now,
    )
    assert len(filtered) == 1
    assert set(filtered[0]) == {"id", "code", "state", "occurred_at"}
    assert filtered[0]["state"] == "resolved"


def test_theme_preferences_and_shared_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ENVIRONMENT", "production")
    redis = InMemoryRedisClient()

    with pytest.raises(ValueError):
        SharedThemePreferences(redis, tenant_id="t1", principal_id="  ")
    with pytest.raises(ValueError):
        SharedThemePreferences(redis, tenant_id="  ", principal_id="u1")
    with pytest.raises(ValueError):
        SharedThemePreferences(redis, tenant_id="t1", principal_id="u1", demo=True)

    monkeypatch.setenv("ENVIRONMENT", "development")

    snap_path = tmp_path / "prefs_snapshot.duckdb"
    import duckdb

    con = duckdb.connect(str(snap_path))
    con.execute("CREATE TABLE ui_theme_preferences (id VARCHAR PRIMARY KEY, theme_mode VARCHAR)")
    con.close()

    with pytest.raises(ValueError):
        ThemePreferenceStore(WriteBehindStore(redis), ReadOnlyDuckDBManager(snap_path), principal_id=" ")

    store_fallback = ThemePreferenceStore(
        WriteBehindStore(redis),
        ReadOnlyDuckDBManager(snap_path),
        principal_id="u-alice",
    )
    with pytest.raises(ValueError):
        store_fallback.save("neon")

    shared = SharedThemePreferences(redis, tenant_id="tenant-1", principal_id="u-alice", demo=True, fallback=store_fallback)
    with pytest.raises(ValueError):
        shared.save("neon")

    # Save via fallback while Redis raises on set, then read back when Redis raises on get
    class _BrokenRedis:
        def get(self, _k: str) -> str | None:
            raise RedisError("down")

        def set(self, *_a, **_kw) -> None:
            raise RedisError("down")

    store_fallback.save("dark")
    degraded = SharedThemePreferences(
        _BrokenRedis(),  # type: ignore[arg-type]
        tenant_id="tenant-1",
        principal_id="u-alice",
        demo=True,
        fallback=store_fallback,
    )
    assert degraded.load() == "dark"
    degraded.save("light")
    assert store_fallback.load() == "light"

    # When both primary and fallback fail on save, RedisError is raised
    class _FailingFallback:
        def load(self) -> str | None:
            raise RedisError("fallback down")

        def save(self, _mode: str) -> None:
            raise RedisError("fallback down")

    both_broken = SharedThemePreferences(
        _BrokenRedis(),  # type: ignore[arg-type]
        tenant_id="tenant-1",
        principal_id="u-alice",
        demo=True,
        fallback=_FailingFallback(),
    )
    assert both_broken.load() is None
    with pytest.raises(RedisError):
        both_broken.save("dark")


def test_table_api_client_edge_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    table_api_client.clear_published_apis_cache()
    monkeypatch.delenv("TABLE_DATA_API_URL", raising=False)
    monkeypatch.delenv("TABLE_DATA_API_MOCK_TOKEN", raising=False)
    assert table_api_client.get_table_api_base_url() == ""
    assert table_api_client.fetch_authorized_published_apis() == {}
    ok, msg = table_api_client.request_api_publication("c", "s", "t", "Need access")
    assert ok is False and "TABLE_DATA_API_URL" in msg

    # Non-list payload & ConnectError fail open
    monkeypatch.setattr(
        table_api_client.httpx,
        "get",
        lambda url, **_kw: httpx.Response(200, json={"not": "a list"}, request=httpx.Request("GET", url)),
    )
    assert table_api_client.fetch_authorized_published_apis(base_url="http://api.local", ttl_seconds=0) == {}

    def _boom_get(*_a, **_kw):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(table_api_client.httpx, "get", _boom_get)
    assert table_api_client.fetch_authorized_published_apis(base_url="http://api.local") == {}

    # Publication request with requested_columns, error JSON, non-JSON error, and network error
    responses = [
        httpx.Response(400, json={"detail": "bad column"}, request=httpx.Request("POST", "http://api.local")),
        httpx.Response(502, text="bad gateway", request=httpx.Request("POST", "http://api.local")),
    ]
    idx = [0]

    def _fake_post(url, json=None, **_kw):
        assert json["requested_columns"] == ["id"]
        r = responses[idx[0]]
        idx[0] += 1
        return r

    monkeypatch.setattr(table_api_client.httpx, "post", _fake_post)
    assert table_api_client.request_api_publication("c", "s", "t", "Need access", requested_columns=["id"], base_url="http://api.local") == (False, "bad column")
    assert table_api_client.request_api_publication("c", "s", "t", "Need access", requested_columns=["id"], base_url="http://api.local") == (False, "HTTP 502")

    def _boom_post(*_a, **_kw):
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(table_api_client.httpx, "post", _boom_post)
    ok_net, msg_net = table_api_client.request_api_publication("c", "s", "t", "Need access", base_url="http://api.local")
    assert ok_net is False and "offline" in msg_net
