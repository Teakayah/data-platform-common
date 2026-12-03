"""Shared Redis abstraction with LiveRedisClient and deterministic InMemoryRedisClient."""

from __future__ import annotations

import fnmatch
import os
import threading
import time
from typing import Any, Callable, Protocol, runtime_checkable
from urllib.parse import urlparse

import redis
from redis.exceptions import RedisError, ResponseError, WatchError

from platform_core.config import ConfigError, get_environment, get_redis_url


@runtime_checkable
class RedisPipelineProtocol(Protocol):
    """Protocol for atomic Redis pipelines."""

    def get(self, key: str) -> "RedisPipelineProtocol": ...
    def set(
        self,
        key: str,
        value: str | bytes,
        ex: int | None = None,
        nx: bool = False,
    ) -> "RedisPipelineProtocol": ...
    def delete(self, *keys: str) -> "RedisPipelineProtocol": ...
    def incr(self, key: str, amount: int = 1) -> "RedisPipelineProtocol": ...
    def expire(self, key: str, seconds: int) -> "RedisPipelineProtocol": ...
    def hset(
        self,
        name: str,
        key: str | None = None,
        value: str | bytes | None = None,
        mapping: dict[str, Any] | None = None,
    ) -> "RedisPipelineProtocol": ...
    def hdel(self, name: str, *keys: str) -> "RedisPipelineProtocol": ...
    def hget(self, name: str, key: str) -> "RedisPipelineProtocol": ...
    def hgetall(self, name: str) -> "RedisPipelineProtocol": ...
    def rpush(self, name: str, *values: str | bytes) -> "RedisPipelineProtocol": ...
    def xadd(
        self,
        name: str,
        fields: dict[str, Any],
        id: str = "*",
        maxlen: int | None = None,
    ) -> "RedisPipelineProtocol": ...
    def xack(self, name: str, groupname: str, *ids: str) -> "RedisPipelineProtocol": ...
    def execute(self) -> list[Any]: ...
    def __enter__(self) -> "RedisPipelineProtocol": ...
    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None: ...


@runtime_checkable
class RedisClient(Protocol):
    """Protocol implemented by both LiveRedisClient and InMemoryRedisClient."""

    def ping(self) -> bool: ...
    def get(self, key: str) -> str | None: ...
    def getdel(self, key: str) -> str | None: ...
    def replace(self, key: str, value: str) -> bool: ...
    def compare_and_set(self, key: str, expected: str, value: str, *, ttl_seconds: int) -> bool: ...
    def execute_if_value(
        self, key: str, expected: str, queue: Callable[[RedisPipelineProtocol], None],
    ) -> list[Any] | None: ...
    def requeue_if_current(
        self, source: str, target: str, entry_id: str, overlay: str, pk: str,
        expected: str, fields: dict[str, str],
    ) -> str | None: ...
    def set(
        self,
        key: str,
        value: str | bytes,
        ex: int | None = None,
        nx: bool = False,
    ) -> bool | None: ...
    def delete(self, *keys: str) -> int: ...
    def incr(self, key: str, amount: int = 1) -> int: ...
    def expire(self, key: str, seconds: int) -> bool: ...
    def ttl(self, key: str) -> int: ...
    def hget(self, name: str, key: str) -> str | None: ...
    def hset(
        self,
        name: str,
        key: str | None = None,
        value: str | bytes | None = None,
        mapping: dict[str, Any] | None = None,
    ) -> int: ...
    def hgetall(self, name: str) -> dict[str, str]: ...
    def hdel(self, name: str, *keys: str) -> int: ...
    def prune_snapshot(
        self, overlay: str, committed: str, floor: str, generation: int, candidates: dict[str, str],
    ) -> int: ...
    def rpush(self, name: str, *values: str | bytes) -> int: ...
    def lpop(self, name: str, count: int | None = None) -> str | list[str] | None: ...
    def llen(self, name: str) -> int: ...
    def xadd(
        self,
        name: str,
        fields: dict[str, Any],
        id: str = "*",
        maxlen: int | None = None,
    ) -> str: ...
    def xgroup_create(
        self,
        name: str,
        groupname: str,
        id: str = "0",
        mkstream: bool = False,
    ) -> bool: ...
    def xreadgroup(
        self,
        groupname: str,
        consumername: str,
        streams: dict[str, str],
        count: int | None = None,
        block: int | None = None,
    ) -> list[Any]: ...
    def xack(self, name: str, groupname: str, *ids: str) -> int: ...
    def xlen(self, name: str) -> int: ...
    def xrange(
        self,
        name: str,
        min: str = "-",
        max: str = "+",
        count: int | None = None,
    ) -> list[tuple[str, dict[str, str]]]: ...
    def xdel(self, name: str, *ids: str) -> int: ...
    def pipeline(self, transaction: bool = True) -> RedisPipelineProtocol: ...


def _to_str(val: Any) -> str:
    if isinstance(val, bytes):
        return val.decode("utf-8")
    return str(val)


def _parse_stream_id(stream_id: str) -> tuple[int, int]:
    if stream_id in {"-", "0", "0-0"}:
        return (0, 0)
    if stream_id == "+":
        return (10**18, 10**18)
    parts = stream_id.split("-", 1)
    ms = int(parts[0])
    seq = int(parts[1]) if len(parts) > 1 else 0
    return (ms, seq)


class _InMemoryPipeline:
    """Queued pipeline executed atomically under the InMemoryRedisClient lock."""

    def __init__(self, client: "InMemoryRedisClient") -> None:
        self._client = client
        self._ops: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    def get(self, key: str) -> "_InMemoryPipeline":
        self._ops.append(("get", (key,), {}))
        return self

    def set(
        self,
        key: str,
        value: str | bytes,
        ex: int | None = None,
        nx: bool = False,
    ) -> "_InMemoryPipeline":
        self._ops.append(("set", (key, value), {"ex": ex, "nx": nx}))
        return self

    def delete(self, *keys: str) -> "_InMemoryPipeline":
        self._ops.append(("delete", keys, {}))
        return self

    def incr(self, key: str, amount: int = 1) -> "_InMemoryPipeline":
        self._ops.append(("incr", (key, amount), {}))
        return self

    def expire(self, key: str, seconds: int) -> "_InMemoryPipeline":
        self._ops.append(("expire", (key, seconds), {}))
        return self

    def hset(
        self,
        name: str,
        key: str | None = None,
        value: str | bytes | None = None,
        mapping: dict[str, Any] | None = None,
    ) -> "_InMemoryPipeline":
        self._ops.append(("hset", (name, key, value), {"mapping": mapping}))
        return self

    def hdel(self, name: str, *keys: str) -> "_InMemoryPipeline":
        self._ops.append(("hdel", (name, *keys), {}))
        return self

    def hget(self, name: str, key: str) -> "_InMemoryPipeline":
        self._ops.append(("hget", (name, key), {}))
        return self

    def hgetall(self, name: str) -> "_InMemoryPipeline":
        self._ops.append(("hgetall", (name,), {}))
        return self

    def rpush(self, name: str, *values: str | bytes) -> "_InMemoryPipeline":
        self._ops.append(("rpush", (name, *values), {}))
        return self

    def xadd(
        self,
        name: str,
        fields: dict[str, Any],
        id: str = "*",
        maxlen: int | None = None,
    ) -> "_InMemoryPipeline":
        self._ops.append(("xadd", (name, fields), {"id": id, "maxlen": maxlen}))
        return self

    def xack(self, name: str, groupname: str, *ids: str) -> "_InMemoryPipeline":
        self._ops.append(("xack", (name, groupname, *ids), {}))
        return self

    def execute(self) -> list[Any]:
        with self._client._lock:
            results: list[Any] = []
            ops = list(self._ops)
            self._ops.clear()
            for method_name, args, kwargs in ops:
                fn = getattr(self._client, method_name)
                results.append(fn(*args, **kwargs))
            return results

    def __enter__(self) -> "_InMemoryPipeline":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self._ops.clear()


class InMemoryRedisClient:
    """Thread-safe, deterministic in-memory Redis client for unit and integration tests."""

    def __init__(self, clock: Callable[[], float] | None = None) -> None:
        self._lock = threading.RLock()
        self._clock = clock or time.monotonic
        self._kv: dict[str, str] = {}
        self._hashes: dict[str, dict[str, str]] = {}
        self._lists: dict[str, list[str]] = {}
        self._streams: dict[str, list[tuple[str, dict[str, str]]]] = {}
        self._stream_last_id: dict[str, tuple[int, int]] = {}
        # groups[stream_name][group_name] = {"last_delivered": (ms, seq), "pel": {consumer: [id, ...]}}
        self._groups: dict[str, dict[str, dict[str, Any]]] = {}
        self._expires: dict[str, float] = {}
        self._seq_ms_base = 1700000000000
        self._seq_counter = 0

    def _now(self) -> float:
        return self._clock()

    def _purge_if_expired(self, key: str) -> bool:
        exp = self._expires.get(key)
        if exp is not None and self._now() >= exp:
            self._expires.pop(key, None)
            self._kv.pop(key, None)
            self._hashes.pop(key, None)
            self._lists.pop(key, None)
            self._streams.pop(key, None)
            self._groups.pop(key, None)
            return True
        return False

    def ping(self) -> bool:
        return True

    def get(self, key: str) -> str | None:
        with self._lock:
            self._purge_if_expired(key)
            return self._kv.get(key)

    def getdel(self, key: str) -> str | None:
        with self._lock:
            value = self.get(key)
            self.delete(key)
            return value

    def replace(self, key: str, value: str) -> bool:
        with self._lock:
            if self.get(key) is None:
                return False
            self._kv[key] = value
            return True

    def compare_and_set(self, key: str, expected: str, value: str, *, ttl_seconds: int) -> bool:
        with self._lock:
            if self.get(key) != expected:
                return False
            return bool(self.set(key, value, ex=ttl_seconds))

    def execute_if_value(
        self, key: str, expected: str, queue: Callable[[RedisPipelineProtocol], None],
    ) -> list[Any] | None:
        with self._lock, self.pipeline() as pipe:
            if self.get(key) != expected:
                return None
            queue(pipe)
            return pipe.execute()

    def requeue_if_current(
        self, source: str, target: str, entry_id: str, overlay: str, pk: str,
        expected: str, fields: dict[str, str],
    ) -> str | None:
        with self._lock:
            if self.hget(overlay, pk) != expected or not self.xrange(source, min=entry_id, max=entry_id):
                return None
            queued = self.xadd(target, fields)
            self.xdel(source, entry_id)
            return queued

    def set(
        self,
        key: str,
        value: str | bytes,
        ex: int | None = None,
        nx: bool = False,
    ) -> bool | None:
        with self._lock:
            self._purge_if_expired(key)
            if nx and key in self._kv:
                return None
            self._kv[key] = _to_str(value)
            if ex is not None:
                if ex <= 0:
                    self._kv.pop(key, None)
                    self._expires.pop(key, None)
                else:
                    self._expires[key] = self._now() + float(ex)
            else:
                self._expires.pop(key, None)
            return True

    def delete(self, *keys: str) -> int:
        with self._lock:
            removed = 0
            for key in keys:
                self._purge_if_expired(key)
                found = False
                for store in (self._kv, self._hashes, self._lists, self._streams):
                    if key in store:
                        del store[key]
                        found = True
                self._groups.pop(key, None)
                self._expires.pop(key, None)
                if found:
                    removed += 1
            return removed

    def incr(self, key: str, amount: int = 1) -> int:
        with self._lock:
            self._purge_if_expired(key)
            cur = self._kv.get(key)
            val = int(cur) if cur is not None else 0
            val += amount
            self._kv[key] = str(val)
            return val

    def expire(self, key: str, seconds: int) -> bool:
        with self._lock:
            self._purge_if_expired(key)
            exists = (
                key in self._kv
                or key in self._hashes
                or key in self._lists
                or key in self._streams
            )
            if not exists:
                return False
            if seconds <= 0:
                self.delete(key)
                return True
            self._expires[key] = self._now() + float(seconds)
            return True

    def ttl(self, key: str) -> int:
        with self._lock:
            self._purge_if_expired(key)
            exists = (
                key in self._kv
                or key in self._hashes
                or key in self._lists
                or key in self._streams
            )
            if not exists:
                return -2
            exp = self._expires.get(key)
            if exp is None:
                return -1
            return max(0, int(exp - self._now()))

    def keys(self, pattern: str = "*") -> list[str]:
        with self._lock:
            all_keys = (
                set(self._kv)
                | set(self._hashes)
                | set(self._lists)
                | set(self._streams)
            )
            active: list[str] = []
            for key in sorted(all_keys):
                if not self._purge_if_expired(key) and fnmatch.fnmatch(key, pattern):
                    active.append(key)
            return active

    def hget(self, name: str, key: str) -> str | None:
        with self._lock:
            self._purge_if_expired(name)
            return self._hashes.get(name, {}).get(key)

    def hset(
        self,
        name: str,
        key: str | None = None,
        value: str | bytes | None = None,
        mapping: dict[str, Any] | None = None,
    ) -> int:
        with self._lock:
            self._purge_if_expired(name)
            h = self._hashes.setdefault(name, {})
            added = 0
            if key is not None:
                if value is None:
                    raise ValueError("hset value cannot be None when key is provided")
                if key not in h:
                    added += 1
                h[key] = _to_str(value)
            if mapping:
                for k, v in mapping.items():
                    sk = _to_str(k)
                    if sk not in h:
                        added += 1
                    h[sk] = _to_str(v)
            return added

    def hgetall(self, name: str) -> dict[str, str]:
        with self._lock:
            self._purge_if_expired(name)
            return dict(self._hashes.get(name, {}))

    def hdel(self, name: str, *keys: str) -> int:
        with self._lock:
            self._purge_if_expired(name)
            h = self._hashes.get(name)
            if not h:
                return 0
            removed = 0
            for k in keys:
                if k in h:
                    del h[k]
                    removed += 1
            if not h:
                self._hashes.pop(name, None)
            return removed

    def rpush(self, name: str, *values: str | bytes) -> int:
        with self._lock:
            self._purge_if_expired(name)
            lst = self._lists.setdefault(name, [])
            for v in values:
                lst.append(_to_str(v))
            return len(lst)

    def lpop(self, name: str, count: int | None = None) -> str | list[str] | None:
        with self._lock:
            self._purge_if_expired(name)
            lst = self._lists.get(name)
            if not lst:
                return None
            if count is None:
                val = lst.pop(0)
                if not lst:
                    self._lists.pop(name, None)
                return val
            popped = lst[:count]
            del lst[:count]
            if not lst:
                self._lists.pop(name, None)
            return popped

    def llen(self, name: str) -> int:
        with self._lock:
            self._purge_if_expired(name)
            return len(self._lists.get(name, []))

    def _next_stream_id(self, name: str) -> str:
        last = self._stream_last_id.get(name, (0, 0))
        self._seq_counter += 1
        ms = self._seq_ms_base + self._seq_counter
        seq = 0
        if (ms, seq) <= last:
            ms, seq = last[0], last[1] + 1
        self._stream_last_id[name] = (ms, seq)
        return f"{ms}-{seq}"

    def xadd(
        self,
        name: str,
        fields: dict[str, Any],
        id: str = "*",
        maxlen: int | None = None,
    ) -> str:
        with self._lock:
            self._purge_if_expired(name)
            stream = self._streams.setdefault(name, [])
            if id == "*":
                entry_id = self._next_stream_id(name)
            else:
                parsed = _parse_stream_id(id)
                last = self._stream_last_id.get(name, (0, 0))
                if parsed <= last:
                    raise ResponseError(
                        "ERR The ID specified in XADD is equal or smaller than the target stream top item"
                    )
                self._stream_last_id[name] = parsed
                entry_id = f"{parsed[0]}-{parsed[1]}"
            clean_fields = {_to_str(k): _to_str(v) for k, v in fields.items()}
            stream.append((entry_id, clean_fields))
            if maxlen is not None and maxlen >= 0 and len(stream) > maxlen:
                del stream[: len(stream) - maxlen]
            return entry_id

    def xgroup_create(
        self,
        name: str,
        groupname: str,
        id: str = "0",
        mkstream: bool = False,
    ) -> bool:
        with self._lock:
            self._purge_if_expired(name)
            if name not in self._streams:
                if not mkstream:
                    raise ResponseError("ERR The XGROUP subcommand requires the key to exist")
                self._streams[name] = []
            groups = self._groups.setdefault(name, {})
            if groupname in groups:
                raise ResponseError("BUSYGROUP Consumer Group name already exists")
            if id == "$":
                last_delivered = self._stream_last_id.get(name, (0, 0))
            else:
                last_delivered = _parse_stream_id(id)
            groups[groupname] = {"last_delivered": last_delivered, "pel": {}}
            return True

    def xreadgroup(
        self,
        groupname: str,
        consumername: str,
        streams: dict[str, str],
        count: int | None = None,
        block: int | None = None,
    ) -> list[Any]:
        del block  # deterministic non-blocking test implementation
        with self._lock:
            result: list[Any] = []
            for stream_name, start_id in streams.items():
                self._purge_if_expired(stream_name)
                if stream_name not in self._streams:
                    continue
                group = self._groups.get(stream_name, {}).get(groupname)
                if group is None:
                    raise ResponseError(
                        f"NOGROUP No such consumer group '{groupname}' for key '{stream_name}'"
                    )
                entries = self._streams[stream_name]
                entry_map = {eid: fields for eid, fields in entries}
                pel_list: list[str] = group["pel"].setdefault(consumername, [])
                matched: list[tuple[str, dict[str, str]]] = []

                if start_id == ">":
                    last_delivered = group["last_delivered"]
                    for eid, fields in entries:
                        parsed = _parse_stream_id(eid)
                        if parsed > last_delivered:
                            matched.append((eid, dict(fields)))
                            pel_list.append(eid)
                            group["last_delivered"] = parsed
                            if count is not None and len(matched) >= count:
                                break
                else:
                    min_id = _parse_stream_id(start_id)
                    for eid in pel_list:
                        if _parse_stream_id(eid) >= min_id and eid in entry_map:
                            matched.append((eid, dict(entry_map[eid])))
                            if count is not None and len(matched) >= count:
                                break

                if matched:
                    result.append([stream_name, matched])
            return result

    def xack(self, name: str, groupname: str, *ids: str) -> int:
        with self._lock:
            group = self._groups.get(name, {}).get(groupname)
            if group is None:
                return 0
            id_set = set(ids)
            acked = 0
            for consumer, pel_list in group["pel"].items():
                remaining = [eid for eid in pel_list if eid not in id_set]
                acked += len(pel_list) - len(remaining)
                group["pel"][consumer] = remaining
            return acked

    def xlen(self, name: str) -> int:
        with self._lock:
            self._purge_if_expired(name)
            return len(self._streams.get(name, []))

    def xrange(
        self,
        name: str,
        min: str = "-",
        max: str = "+",
        count: int | None = None,
    ) -> list[tuple[str, dict[str, str]]]:
        with self._lock:
            self._purge_if_expired(name)
            min_id = _parse_stream_id(min)
            max_id = _parse_stream_id(max)
            out: list[tuple[str, dict[str, str]]] = []
            for eid, fields in self._streams.get(name, []):
                parsed = _parse_stream_id(eid)
                if min_id <= parsed <= max_id:
                    out.append((eid, dict(fields)))
                    if count is not None and len(out) >= count:
                        break
            return out

    def xdel(self, name: str, *ids: str) -> int:
        with self._lock:
            self._purge_if_expired(name)
            stream = self._streams.get(name)
            if not stream:
                return 0
            id_set = set(ids)
            before = len(stream)
            self._streams[name] = [(eid, fields) for eid, fields in stream if eid not in id_set]
            return before - len(self._streams[name])

    def xpending(self, name: str, groupname: str) -> dict[str, Any]:
        with self._lock:
            group = self._groups.get(name, {}).get(groupname)
            if not group:
                return {"pending": 0, "consumers": []}
            consumers = [
                {"name": c, "pending": len(ids)}
                for c, ids in group["pel"].items()
                if ids
            ]
            return {
                "pending": sum(c["pending"] for c in consumers),
                "consumers": consumers,
            }

    def prune_snapshot(
        self, overlay: str, committed: str, floor: str, generation: int, candidates: dict[str, str],
    ) -> int:
        with self._lock:
            if generation < int(self.get(floor) or 0):
                return 0
            fields = [pk for pk, raw in candidates.items() if self.hget(overlay, pk) == raw]
            if fields:
                self.hdel(overlay, *fields)
                self.hdel(committed, *fields)
                self.set(floor, str(generation))
            return len(fields)

    def pipeline(self, transaction: bool = True) -> _InMemoryPipeline:
        del transaction
        return _InMemoryPipeline(self)


class LiveRedisClient:
    """Production wrapper around ``redis.Redis`` supporting TLS (``rediss://``) and ``--requirepass``."""

    def __init__(
        self,
        url: str,
        *,
        password: str | None = None,
        ssl_ca_certs: str | None = None,
        socket_timeout: float = 5.0,
        socket_connect_timeout: float = 5.0,
    ) -> None:
        parsed = urlparse(url)
        conn_kwargs: dict[str, Any] = {
            "decode_responses": True,
            "socket_timeout": socket_timeout,
            "socket_connect_timeout": socket_connect_timeout,
            "health_check_interval": 30,
        }
        if password:
            conn_kwargs["password"] = password
        if parsed.scheme == "rediss":
            conn_kwargs["ssl_cert_reqs"] = "required"
            conn_kwargs["ssl_check_hostname"] = True
            if ssl_ca_certs:
                conn_kwargs["ssl_ca_certs"] = ssl_ca_certs
        self._client: redis.Redis = redis.Redis.from_url(url, **conn_kwargs)

    @property
    def raw_client(self) -> redis.Redis:
        return self._client

    def ping(self) -> bool:
        return bool(self._client.ping())

    def get(self, key: str) -> str | None:
        return self._client.get(key)

    def getdel(self, key: str) -> str | None:
        return self._client.getdel(key)

    def replace(self, key: str, value: str) -> bool:
        return bool(self._client.set(key, value, xx=True, keepttl=True))

    def compare_and_set(self, key: str, expected: str, value: str, *, ttl_seconds: int) -> bool:
        return bool(self._client.eval(
            "if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 0 end "
            "redis.call('SET', KEYS[1], ARGV[2], 'EX', ARGV[3]); return 1",
            1, key, expected, value, ttl_seconds,
        ))

    def execute_if_value(
        self, key: str, expected: str, queue: Callable[[RedisPipelineProtocol], None],
    ) -> list[Any] | None:
        with self._client.pipeline() as pipe:
            try:
                pipe.watch(key)
                if pipe.get(key) != expected:
                    return None
                pipe.multi()
                queue(pipe)
                return pipe.execute()
            except WatchError:
                return None

    def requeue_if_current(
        self, source: str, target: str, entry_id: str, overlay: str, pk: str,
        expected: str, fields: dict[str, str],
    ) -> str | None:
        with self._client.pipeline() as pipe:
            try:
                pipe.watch(source, overlay)
                if pipe.hget(overlay, pk) != expected or not pipe.xrange(source, min=entry_id, max=entry_id):
                    return None
                pipe.multi()
                pipe.xadd(target, fields)
                pipe.xdel(source, entry_id)
                queued, _ = pipe.execute()
                return queued
            except WatchError:
                return None

    def set(
        self,
        key: str,
        value: str | bytes,
        ex: int | None = None,
        nx: bool = False,
    ) -> bool | None:
        return self._client.set(key, value, ex=ex, nx=nx)

    def delete(self, *keys: str) -> int:
        if not keys:
            return 0
        return int(self._client.delete(*keys))

    def incr(self, key: str, amount: int = 1) -> int:
        return int(self._client.incr(key, amount))

    def expire(self, key: str, seconds: int) -> bool:
        return bool(self._client.expire(key, seconds))

    def ttl(self, key: str) -> int:
        return int(self._client.ttl(key))

    def hget(self, name: str, key: str) -> str | None:
        return self._client.hget(name, key)

    def hset(
        self,
        name: str,
        key: str | None = None,
        value: str | bytes | None = None,
        mapping: dict[str, Any] | None = None,
    ) -> int:
        return int(self._client.hset(name, key=key, value=value, mapping=mapping))

    def hgetall(self, name: str) -> dict[str, str]:
        return dict(self._client.hgetall(name))

    def hdel(self, name: str, *keys: str) -> int:
        if not keys:
            return 0
        return int(self._client.hdel(name, *keys))

    def rpush(self, name: str, *values: str | bytes) -> int:
        if not values:
            return self.llen(name)
        return int(self._client.rpush(name, *values))

    def lpop(self, name: str, count: int | None = None) -> str | list[str] | None:
        return self._client.lpop(name, count=count)

    def llen(self, name: str) -> int:
        return int(self._client.llen(name))

    def xadd(
        self,
        name: str,
        fields: dict[str, Any],
        id: str = "*",
        maxlen: int | None = None,
    ) -> str:
        return str(self._client.xadd(name, fields, id=id, maxlen=maxlen))

    def xgroup_create(
        self,
        name: str,
        groupname: str,
        id: str = "0",
        mkstream: bool = False,
    ) -> bool:
        return bool(
            self._client.xgroup_create(name, groupname, id=id, mkstream=mkstream)
        )

    def xreadgroup(
        self,
        groupname: str,
        consumername: str,
        streams: dict[str, str],
        count: int | None = None,
        block: int | None = None,
    ) -> list[Any]:
        return list(
            self._client.xreadgroup(
                groupname,
                consumername,
                streams,
                count=count,
                block=block,
            )
        )

    def xack(self, name: str, groupname: str, *ids: str) -> int:
        if not ids:
            return 0
        return int(self._client.xack(name, groupname, *ids))

    def xlen(self, name: str) -> int:
        return int(self._client.xlen(name))

    def xrange(
        self,
        name: str,
        min: str = "-",
        max: str = "+",
        count: int | None = None,
    ) -> list[tuple[str, dict[str, str]]]:
        return list(self._client.xrange(name, min=min, max=max, count=count))

    def xdel(self, name: str, *ids: str) -> int:
        if not ids:
            return 0
        return int(self._client.xdel(name, *ids))

    def prune_snapshot(
        self, overlay: str, committed: str, floor: str, generation: int, candidates: dict[str, str],
    ) -> int:
        args = [item for pair in candidates.items() for item in pair]
        return int(self._client.eval(
            """
            local generation = tonumber(ARGV[1])
            local floor = tonumber(redis.call('GET', KEYS[3]) or '0')
            if generation < floor then return 0 end
            local count = 0
            for i = 2, #ARGV, 2 do
                if redis.call('HGET', KEYS[1], ARGV[i]) == ARGV[i + 1] then
                    redis.call('HDEL', KEYS[1], ARGV[i])
                    redis.call('HDEL', KEYS[2], ARGV[i])
                    count = count + 1
                end
            end
            if count > 0 then redis.call('SET', KEYS[3], ARGV[1]) end
            return count
            """,
            3, overlay, committed, floor, generation, *args,
        ))

    def pipeline(self, transaction: bool = True) -> Any:
        return self._client.pipeline(transaction=transaction)


def get_redis_client(
    url: str | None = None,
    *,
    allow_in_memory_fallback: bool | None = None,
    password: str | None = None,
    ssl_ca_certs: str | None = None,
) -> RedisClient:
    """Return a configured ``LiveRedisClient`` or dev/test ``InMemoryRedisClient``."""
    environment = get_environment()
    resolved_url = (url if url is not None else get_redis_url()).strip()
    if resolved_url:
        parsed = urlparse(resolved_url)
        password = password or os.getenv("REDIS_PASSWORD")
        if environment != "development" and (
            parsed.scheme != "rediss" or not parsed.hostname or parsed.query
            or not (password or parsed.password)
        ):
            raise ConfigError("REDIS_URL must use authenticated Redis over TLS outside development.")
        return LiveRedisClient(
            resolved_url,
            password=password,
            ssl_ca_certs=ssl_ca_certs or os.getenv("REDIS_TLS_CA_FILE") or None,
        )

    use_memory = (
        allow_in_memory_fallback
        if allow_in_memory_fallback is not None
        else environment == "development"
    )
    if use_memory and environment == "development":
        return InMemoryRedisClient()

    raise ConfigError(
        f"REDIS_URL is required in environment '{environment}'."
    )


__all__ = [
    "InMemoryRedisClient",
    "LiveRedisClient",
    "RedisClient",
    "RedisError",
    "RedisPipelineProtocol",
    "ResponseError",
    "get_redis_client",
]
