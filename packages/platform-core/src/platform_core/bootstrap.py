"""Cache public, serializable bootstrap data across service replicas."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from platform_core.redis_client import RedisClient, RedisError

_MAX_PAYLOAD_BYTES = 65_536


def public_bootstrap(
    redis: RedisClient,
    *,
    key: str,
    revision: Callable[[], str],
    build: Callable[[], dict[str, Any]],
    ttl_seconds: int = 30,
) -> dict[str, Any]:
    """Reuse a bounded public response only while its source revision matches.

    A cache outage falls back to the ordinary source. The builder remains
    responsible for producing public data; never use this for access decisions,
    credentials, sessions, or personalized results.
    """
    try:
        expected = revision()
        raw = redis.get(key)
    except (RedisError, OSError):
        return build()

    if raw is not None and len(raw) <= _MAX_PAYLOAD_BYTES:
        try:
            cached = json.loads(raw)
            if (
                isinstance(cached, dict)
                and cached.get("revision") == expected
                and isinstance(cached.get("data"), dict)
                and revision() == expected
            ):
                return cached["data"]
        except (ValueError, RedisError, OSError):
            pass

    data = build()
    try:
        payload = json.dumps({"revision": expected, "data": data}, separators=(",", ":"))
        if len(payload.encode("utf-8")) <= _MAX_PAYLOAD_BYTES and revision() == expected:
            redis.set(key, payload, ex=ttl_seconds)
    except (ValueError, TypeError, RedisError, OSError):
        pass
    return data
