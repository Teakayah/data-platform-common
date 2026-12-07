from datetime import datetime, timedelta, timezone

from platform_core.notifications import NotificationFeed, NotificationFollows
from platform_core.redis_client import InMemoryRedisClient


def test_follow_scopes_are_isolated_and_retries_preserve_start_time():
    redis = InMemoryRedisClient()
    now = datetime.now(timezone.utc)

    def follow(user, env):
        return NotificationFollows(redis, namespace="console", topic="api-monitor", environment=env, principal_id=user)

    mine = follow("operator-one", "staging")
    mine.set_following(True, now=now)
    mine.set_following(True, now=now + timedelta(seconds=1))
    assert mine.followed_since() == now
    assert follow("operator-two", "staging").followed_since() is None
    assert follow("operator-one", "production").followed_since() is None
    assert mine.browser_scope != follow("operator-one", "production").browser_scope
    mine.set_following(False, now=now)
    assert mine.followed_since() is None


def test_feed_event_identity_recovers_and_old_events_expire():
    redis = InMemoryRedisClient()
    now = datetime.now(timezone.utc)
    feed = NotificationFeed(redis, namespace="table-api", topic="incidents", environment="staging")
    with redis.pipeline() as pipe:
        for state in ("firing", "resolved"):
            feed.append(pipe, state=state, code="sync_stale", incident_at=now, occurred_at=now)
        pipe.execute()
    firing, resolved = feed.recent(now=now)
    assert firing["state"] == "firing" and resolved["state"] == "resolved"
    assert firing["id"] != resolved["id"]
    assert set(firing) == {"id", "code", "state", "occurred_at"}
    assert feed.recent(now=now + timedelta(minutes=15)) == []
