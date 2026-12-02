"""Tests for platform_core.config and platform_core.redis_client."""

from __future__ import annotations

import pytest

from platform_core.config import (
    ConfigError,
    get_environment,
    get_redis_url,
    is_mock_auth_enabled,
    validate_auth_config,
)
from platform_core.redis_client import (
    InMemoryRedisClient,
    LiveRedisClient,
    ResponseError,
    get_redis_client,
)


def test_environment_and_mock_auth_strict_gating(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.delenv("ENABLE_MOCK_AUTH", raising=False)
    assert get_environment() == "development"
    assert is_mock_auth_enabled() is False

    monkeypatch.setenv("ENABLE_MOCK_AUTH", "true")
    assert is_mock_auth_enabled() is True

    monkeypatch.setenv("ENVIRONMENT", "production")
    assert is_mock_auth_enabled() is False

    monkeypatch.setenv("ENVIRONMENT", "staging")
    assert is_mock_auth_enabled() is False


def test_validate_auth_config_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("ENABLE_MOCK_AUTH", "true")
    monkeypatch.delenv("TENANT_ID", raising=False)
    monkeypatch.delenv("CLIENT_ID", raising=False)
    monkeypatch.delenv("API_AUDIENCE", raising=False)

    with pytest.raises(ConfigError, match="TENANT_ID"):
        validate_auth_config()

    monkeypatch.setenv("TENANT_ID", "tenant-123")
    with pytest.raises(ConfigError, match="API_AUDIENCE or CLIENT_ID"):
        validate_auth_config()

    monkeypatch.setenv("API_AUDIENCE", "api://platform")
    validate_auth_config()

    # In dev mock mode, missing Entra config is allowed.
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("ENABLE_MOCK_AUTH", "true")
    monkeypatch.delenv("TENANT_ID", raising=False)
    monkeypatch.delenv("API_AUDIENCE", raising=False)
    validate_auth_config()


def test_in_memory_redis_kv_hashes_lists_ttl_and_pipeline() -> None:
    now = [100.0]
    client = InMemoryRedisClient(clock=lambda: now[0])
    assert client.ping() is True

    assert client.set("k1", "v1", ex=10) is True
    assert client.set("k1", "v2", nx=True) is None
    assert client.get("k1") == "v1"
    assert client.ttl("k1") == 10
    now[0] = 111.0
    assert client.get("k1") is None
    assert client.ttl("k1") == -2

    assert client.incr("counter") == 1
    assert client.incr("counter", 4) == 5
    assert client.expire("counter", 5) is True
    now[0] = 117.0
    assert client.get("counter") is None

    assert client.hset("h1", "a", "1") == 1
    assert client.hset("h1", mapping={"b": "2", "c": "3"}) == 2
    assert client.hget("h1", "b") == "2"
    assert client.hgetall("h1") == {"a": "1", "b": "2", "c": "3"}
    assert client.hdel("h1", "a", "missing") == 1
    assert client.hgetall("h1") == {"b": "2", "c": "3"}

    assert client.rpush("q", "m1", "m2", "m3") == 3
    assert client.llen("q") == 3
    assert client.lpop("q") == "m1"
    assert client.lpop("q", count=2) == ["m2", "m3"]
    assert client.llen("q") == 0

    with client.pipeline() as pipe:
        pipe.set("p1", "ok")
        pipe.hset("ph", "f", "v")
        pipe.incr("epoch")
        res = pipe.execute()
    assert res == [True, 1, 1]
    assert client.get("p1") == "ok"


def test_in_memory_redis_streams_and_consumer_group() -> None:
    client = InMemoryRedisClient()
    assert client.xgroup_create("stream:test", "g1", id="0", mkstream=True) is True
    with pytest.raises(ResponseError, match="BUSYGROUP"):
        client.xgroup_create("stream:test", "g1", id="0", mkstream=True)

    id1 = client.xadd("stream:test", {"op": "upsert", "pk": "1"})
    id2 = client.xadd("stream:test", {"op": "delete", "pk": "2"})
    assert client.xlen("stream:test") == 2

    batches = client.xreadgroup("g1", "c1", {"stream:test": ">"}, count=10)
    assert len(batches) == 1
    assert batches[0][0] == "stream:test"
    assert [eid for eid, _ in batches[0][1]] == [id1, id2]

    # Pending messages remain readable via "0" until XACK
    pending_before = client.xreadgroup("g1", "c1", {"stream:test": "0"}, count=10)
    assert len(pending_before[0][1]) == 2
    assert client.xack("stream:test", "g1", id1) == 1

    pending_after = client.xreadgroup("g1", "c1", {"stream:test": "0"}, count=10)
    assert [eid for eid, _ in pending_after[0][1]] == [id2]

    assert len(client.xrange("stream:test")) == 2
    assert client.xdel("stream:test", id1) == 1
    assert client.xlen("stream:test") == 1


def test_get_redis_client_modes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.delenv("REDIS_URL", raising=False)
    assert get_redis_url() == ""
    dev_client = get_redis_client()
    assert isinstance(dev_client, InMemoryRedisClient)

    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.delenv("REDIS_PASSWORD", raising=False)
    with pytest.raises(ConfigError, match="REDIS_URL"):
        get_redis_client()
    with pytest.raises(ConfigError, match="REDIS_URL"):
        get_redis_client(allow_in_memory_fallback=True)
    for url in ("redis://:secret@redis.internal", "rediss://redis.internal", "rediss://:secret@redis.internal?ssl_check_hostname=false"):
        with pytest.raises(ConfigError, match="TLS"):
            get_redis_client(url)

    live = get_redis_client("rediss://:secret@redis.internal:6380/0")
    assert isinstance(live, LiveRedisClient)
    assert live.raw_client.connection_pool.connection_kwargs["ssl_check_hostname"]
    monkeypatch.setenv("REDIS_PASSWORD", "separate-secret")
    live = get_redis_client("rediss://redis.internal:6380/0")
    assert live.raw_client.connection_pool.connection_kwargs["password"] == "separate-secret"
