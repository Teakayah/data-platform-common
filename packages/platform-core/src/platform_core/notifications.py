"""Internal notification feeds and per-principal follows for platform applications."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from typing import Literal

from platform_core.redis_client import RedisClient, RedisPipelineProtocol

_SEGMENT = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_EVENT_ID = re.compile(r"[a-f0-9]{64}")
_EVENT_LIMIT = 64
_RETENTION_SECONDS = 15 * 60
NotificationState = Literal["firing", "resolved"]


def _segment(value: str) -> str:
    if not _SEGMENT.fullmatch(value):
        raise ValueError("Invalid notification namespace, topic, environment, or code.")
    return value


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("Notification timestamps must include a timezone.")
    return value.astimezone(timezone.utc)


@dataclass(frozen=True)
class NotificationEvent:
    id: str
    code: str
    state: NotificationState
    occurred_at: datetime

    def as_dict(self) -> dict[str, str]:
        return {"id": self.id, "code": self.code, "state": self.state, "occurred_at": self.occurred_at.isoformat()}


class NotificationFeed:
    """Bounded, Redis-backed event feed with no dependencies outside the deployment."""

    def __init__(self, redis: RedisClient, *, namespace: str, topic: str, environment: str) -> None:
        self.redis = redis
        self.key = f"{_segment(namespace)}:notifications:feed:{_segment(topic)}:{_segment(environment)}"

    def append(
        self, pipeline: RedisPipelineProtocol, *, code: str, state: NotificationState,
        incident_at: datetime, occurred_at: datetime,
    ) -> None:
        """Queue the alert event in the producer's state transaction."""
        code = _segment(code)
        if state not in ("firing", "resolved"):
            raise ValueError("Invalid notification event state.")
        identity = f"{self.key}:{code}:{state}:{_utc(incident_at).isoformat()}"
        event = NotificationEvent(sha256(identity.encode()).hexdigest(), code, state, _utc(occurred_at))
        pipeline.xadd(self.key, event.as_dict(), maxlen=_EVENT_LIMIT)
        pipeline.expire(self.key, _RETENTION_SECONDS)

    def recent(self, *, now: datetime) -> list[dict[str, str]]:
        now = _utc(now)
        cutoff = now - timedelta(seconds=_RETENTION_SECONDS)
        return [
            fields for _, fields in self.redis.xrange(self.key)[-_EVENT_LIMIT:]
            if cutoff < datetime.fromisoformat(fields["occurred_at"]) <= now
        ]


class NotificationFollows:
    """Per-user follow state partitioned by the app, topic, and target environment."""

    def __init__(self, redis: RedisClient, *, namespace: str, topic: str, environment: str, principal_id: str) -> None:
        if not principal_id.strip():
            raise ValueError("A stable authenticated principal is required for notification follows.")
        if not environment.strip():
            raise ValueError("A target environment is required for notification follows.")
        identity = sha256(principal_id.encode()).hexdigest()
        target = sha256(environment.encode()).hexdigest()
        self.redis = redis
        self.key = f"{_segment(namespace)}:notifications:follow:{_segment(topic)}:{target}:{identity}"
        self.browser_scope = sha256(self.key.encode()).hexdigest()

    def followed_since(self) -> datetime | None:
        timestamp = self.redis.get(self.key)
        return datetime.fromisoformat(timestamp) if timestamp else None

    def set_following(self, enabled: bool, *, now: datetime) -> None:
        if enabled:
            self.redis.set(self.key, _utc(now).isoformat(), nx=True)
        else:
            self.redis.delete(self.key)


def filter_follow_events(events: object, *, since: datetime) -> list[dict[str, str]]:
    """Return only the public event fields for valid events after a caller's follow time."""
    result = []
    since = _utc(since)
    if not isinstance(events, list):
        return result
    for item in events:
        if not isinstance(item, Mapping):
            continue
        event_id, code = str(item.get("id", "")), str(item.get("code", ""))
        state = item.get("state")
        if not _EVENT_ID.fullmatch(event_id) or not _SEGMENT.fullmatch(code) or state not in ("firing", "resolved"):
            continue
        try:
            occurred_at = _utc(datetime.fromisoformat(str(item.get("occurred_at", ""))))
        except ValueError:
            continue
        if occurred_at > since:
            result.append(NotificationEvent(event_id, code, state, occurred_at).as_dict())
    return result
