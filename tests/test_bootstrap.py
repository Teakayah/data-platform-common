import json

from platform_core.bootstrap import public_bootstrap
from platform_core.redis_client import InMemoryRedisClient, RedisError


def test_public_bootstrap_shares_data_and_rechecks_revision():
    redis = InMemoryRedisClient()
    rev = ["1"]
    builds = []

    def build():
        builds.append(rev[0])
        return {"name": f"Brand {rev[0]}"}

    def read():
        return public_bootstrap(redis, key="public", revision=lambda: rev[0], build=build)

    assert read() == {"name": "Brand 1"}
    assert read() == {"name": "Brand 1"}
    assert builds == ["1"]
    assert redis.ttl("public") > 0

    rev[0] = "2"
    assert read() == {"name": "Brand 2"}
    assert builds == ["1", "2"]


def test_public_bootstrap_never_stamps_old_data_with_new_revision():
    redis = InMemoryRedisClient()
    rev = ["1"]

    def build():
        rev[0] = "2"
        return {"name": "Previous brand"}

    assert public_bootstrap(redis, key="public", revision=lambda: rev[0], build=build) == {
        "name": "Previous brand"
    }
    assert redis.get("public") is None

    redis.set("public", "invalid json")
    assert public_bootstrap(
        redis, key="public", revision=lambda: rev[0], build=lambda: {"name": "Current brand"}
    ) == {"name": "Current brand"}
    assert json.loads(redis.get("public"))["revision"] == "2"


def test_public_bootstrap_is_bounded_and_falls_back_on_redis_error(monkeypatch):
    redis = InMemoryRedisClient()
    data = {"value": "x" * 70_000}
    assert public_bootstrap(redis, key="public", revision=lambda: "1", build=lambda: data) == data
    assert redis.get("public") is None

    def unavailable(*_args, **_kwargs):
        raise RedisError("Redis unavailable")

    monkeypatch.setattr(redis, "get", unavailable)
    assert public_bootstrap(
        redis, key="public", revision=lambda: "1", build=lambda: {"name": "Default brand"}
    ) == {"name": "Default brand"}
