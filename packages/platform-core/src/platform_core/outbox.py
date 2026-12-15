"""Redis Write-Behind Overlay & Durable Outbox Stream (``WriteBehindStore``)."""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Sequence, TypeVar

from platform_core.redis_client import RedisClient, RedisPipelineProtocol

_IDENT_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")
DEFAULT_STREAM_NAME = "stream:pending_sync"
DEFAULT_OVERLAY_PREFIX = "overlay"
DEFAULT_EPOCH_KEY = "cache_epoch"
_INTERNAL_FIELDS = frozenset({"_deleted", "_updated_at", "_pk_field", "_pk_value", "_revision"})


class SnapshotOutOfDate(RuntimeError):
    """The current snapshot must be reloaded before reading this overlay."""


class WriteGuardExpired(RuntimeError):
    """The Redis lease changed before the guarded write could commit."""


_T = TypeVar("_T")


def utc_now_iso() -> str:
    """Return an ISO-8601 UTC timestamp with microsecond precision."""
    return datetime.now(timezone.utc).isoformat()


def parse_utc_iso(value: str | None) -> datetime | None:
    """Parse an ISO-8601 timestamp string (supporting trailing ``Z``) as UTC."""
    if not value:
        return None
    normalized = value.strip()
    if not normalized:
        return None
    if normalized.endswith("Z"):
        normalized = f"{normalized[:-1]}+00:00"
    dt = datetime.fromisoformat(normalized)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def run_with_snapshot_reload(
    fn: Callable[[], _T],
    reload_snapshot: Callable[[], bool],
    *,
    on_exhausted: Callable[[], Any] | None = None,
) -> _T:
    """Execute ``fn()``, reloading a stale snapshot once on ``SnapshotOutOfDate``."""
    for attempt in range(2):
        try:
            return fn()
        except SnapshotOutOfDate:
            if attempt == 0 and reload_snapshot():
                continue
            if on_exhausted is not None:
                return on_exhausted()
            raise
    raise AssertionError("unreachable")  # pragma: no cover


def _validate_ident(name: str) -> str:
    if not _IDENT_RE.fullmatch(name or ""):
        raise ValueError(f"Invalid identifier: {name!r}")
    return name


class WriteBehindStore:
    """Multi-replica atomic Redis write-behind overlay + durable ``stream:pending_sync`` outbox."""

    def __init__(
        self,
        redis_client: RedisClient,
        *,
        stream_name: str = DEFAULT_STREAM_NAME,
        overlay_prefix: str = DEFAULT_OVERLAY_PREFIX,
        epoch_key: str = DEFAULT_EPOCH_KEY,
    ) -> None:
        self.redis = redis_client
        self.stream_name = stream_name
        self.overlay_prefix = overlay_prefix
        self.epoch_key = epoch_key

    def overlay_key(self, table: str) -> str:
        return f"{self.overlay_prefix}:{_validate_ident(table)}"

    def committed_key(self, table: str) -> str:
        return f"{self.overlay_key(table)}:committed"

    def _snapshot_floor(self, table: str) -> str:
        return f"{self.overlay_key(table)}:snapshot_floor"

    def begin_snapshot(self) -> int:
        return self.redis.incr(f"{self.overlay_prefix}:snapshot_sequence")

    def write_upsert(
        self,
        table: str,
        pk_field: str,
        row: Mapping[str, Any],
        *,
        updated_at: str | None = None,
        actor: str = "",
        correlation_id: str = "",
        guard: tuple[str, str] | None = None,
        enqueue: str | None = None,
    ) -> dict[str, Any]:
        """Atomically write overlay entry, append ``stream:pending_sync``, and bump ``cache_epoch``."""
        _validate_ident(table)
        _validate_ident(pk_field)
        if pk_field not in row or row[pk_field] is None:
            raise ValueError(f"Row is missing primary key '{pk_field}'.")

        pk_value = str(row[pk_field])
        ts = updated_at or utc_now_iso()
        revision = uuid.uuid4().hex
        clean_row = {k: v for k, v in row.items() if k not in _INTERNAL_FIELDS}
        overlay_entry = {
            **clean_row,
            "_deleted": False,
            "_updated_at": ts,
            "_pk_field": pk_field,
            "_pk_value": pk_value,
            "_revision": revision,
        }
        stream_fields = {
            "op": "upsert",
            "table": table,
            "pk_field": pk_field,
            "pk_value": pk_value,
            "payload_json": json.dumps(clean_row, sort_keys=True),
            "updated_at": ts,
            "actor": actor,
            "correlation_id": correlation_id,
            "attempts": "0",
            "revision": revision,
        }

        def queue(pipe: RedisPipelineProtocol) -> None:
            pipe.hset(self.overlay_key(table), pk_value, json.dumps(overlay_entry))
            pipe.hdel(self.committed_key(table), pk_value)
            pipe.xadd(self.stream_name, stream_fields)
            pipe.incr(self.epoch_key)
            if enqueue is not None:
                pipe.rpush(enqueue, pk_value)

        if guard is None:
            with self.redis.pipeline(transaction=True) as pipe:
                queue(pipe)
                results = pipe.execute()
        else:
            guarded_results = self.redis.execute_if_value(*guard, queue)
            if guarded_results is None:
                raise WriteGuardExpired("Redis write lease changed.")
            results = guarded_results

        return {
            "op": "upsert",
            "table": table,
            "pk_field": pk_field,
            "pk_value": pk_value,
            "updated_at": ts,
            "stream_id": results[2],
            "cache_epoch": int(results[3]),
        }

    def write_delete(
        self,
        table: str,
        pk_field: str,
        pk_value: Any,
        *,
        updated_at: str | None = None,
        actor: str = "",
        correlation_id: str = "",
    ) -> dict[str, Any]:
        """Atomically write delete tombstone ``_deleted: true``, append stream, and bump ``cache_epoch``."""
        _validate_ident(table)
        _validate_ident(pk_field)
        pk_str = str(pk_value)
        if pk_value is None or not pk_str:
            raise ValueError("pk_value must not be empty.")

        ts = updated_at or utc_now_iso()
        revision = uuid.uuid4().hex
        tombstone = {
            pk_field: pk_value,
            "_deleted": True,
            "_updated_at": ts,
            "_pk_field": pk_field,
            "_pk_value": pk_str,
            "_revision": revision,
        }
        stream_fields = {
            "op": "delete",
            "table": table,
            "pk_field": pk_field,
            "pk_value": pk_str,
            "payload_json": json.dumps({pk_field: pk_value}),
            "updated_at": ts,
            "actor": actor,
            "correlation_id": correlation_id,
            "attempts": "0",
            "revision": revision,
        }

        with self.redis.pipeline(transaction=True) as pipe:
            pipe.hset(self.overlay_key(table), pk_str, json.dumps(tombstone))
            pipe.hdel(self.committed_key(table), pk_str)
            pipe.xadd(self.stream_name, stream_fields)
            pipe.incr(self.epoch_key)
            results = pipe.execute()

        return {
            "op": "delete",
            "table": table,
            "pk_field": pk_field,
            "pk_value": pk_str,
            "updated_at": ts,
            "stream_id": results[2],
            "cache_epoch": int(results[3]),
        }

    def read_merged(
        self,
        table: str,
        base_rows: Sequence[Mapping[str, Any]],
        pk_field: str,
        *,
        snapshot_generation: int = 0,
        pk_value: str | None = None,
    ) -> list[dict[str, Any]]:
        """Merge snapshot rows with the latest overlay, optionally scoped to one primary key."""
        _validate_ident(pk_field)
        overlay = self.read_overlay(table, snapshot_generation=snapshot_generation, pk_value=pk_value)
        if pk_value is not None:
            base_rows = [row for row in base_rows if str(row.get(pk_field)) == pk_value]
        return self.merge_overlay(base_rows, pk_field, overlay)

    def read_overlay(
        self,
        table: str,
        *,
        snapshot_generation: int,
        pk_value: str | None = None,
    ) -> dict[str, dict[str, Any] | None]:
        """Read current rows and tombstones atomically with the snapshot generation floor."""
        _validate_ident(table)
        with self.redis.pipeline(transaction=True) as pipe:
            pipe.get(self._snapshot_floor(table))
            if pk_value is None:
                pipe.hgetall(self.overlay_key(table))
            else:
                pipe.hget(self.overlay_key(table), pk_value)
            floor, raw_overlay = pipe.execute()
        if pk_value is not None:
            raw_overlay = {pk_value: raw_overlay} if raw_overlay is not None else {}
        return self._decode_overlay(table, snapshot_generation, floor, raw_overlay)

    def read_overlays(
        self, tables: Sequence[str], *, snapshot_generation: int,
    ) -> dict[str, dict[str, dict[str, Any] | None]]:
        """Read related tables and their generation floors in one Redis transaction."""
        with self.redis.pipeline(transaction=True) as pipe:
            for table in tables:
                _validate_ident(table)
                pipe.get(self._snapshot_floor(table))
                pipe.hgetall(self.overlay_key(table))
            values = pipe.execute()
        return {
            table: self._decode_overlay(table, snapshot_generation, values[2 * i], values[2 * i + 1])
            for i, table in enumerate(tables)
        }

    @staticmethod
    def _decode_overlay(
        table: str, snapshot_generation: int, floor: str | None, raw_overlay: Mapping[str, str],
    ) -> dict[str, dict[str, Any] | None]:
        if snapshot_generation < int(floor or 0):
            raise SnapshotOutOfDate(f"Reload the snapshot before reading '{table}'.")
        overlay: dict[str, dict[str, Any] | None] = {}
        for pk, value in raw_overlay.items():
            row = json.loads(value)
            overlay[pk] = None if row.get("_deleted") else {
                key: val for key, val in row.items() if key not in _INTERNAL_FIELDS
            }
        return overlay

    @staticmethod
    def merge_overlay(
        base_rows: Sequence[Mapping[str, Any]],
        pk_field: str,
        overlay_by_pk: Mapping[str, dict[str, Any] | None],
    ) -> list[dict[str, Any]]:
        """Apply replacements and tombstones while retaining snapshot row multiplicity."""
        _validate_ident(pk_field)
        merged: list[dict[str, Any]] = []
        seen_pks: set[str] = set()

        for base_row in base_rows:
            pk_val = str(base_row.get(pk_field, ""))
            seen_pks.add(pk_val)
            row = overlay_by_pk.get(pk_val, base_row)
            if row is not None:
                merged.append(dict(row))

        for pk_val, overlay_row in overlay_by_pk.items():
            if pk_val not in seen_pks and overlay_row is not None:
                merged.append(dict(overlay_row))

        return merged

    def committed_overlays(self, table: str) -> dict[str, str]:
        """Capture the exact overlay revisions already committed to the warehouse."""
        with self.redis.pipeline(transaction=True) as pipe:
            pipe.hgetall(self.overlay_key(table))
            pipe.hgetall(self.committed_key(table))
            overlays, committed = pipe.execute()
        return {
            pk: overlays[pk] for pk, revision in committed.items()
            if pk in overlays and revision == json.loads(overlays[pk]).get("_revision")
        }

    def prune_overlay(self, table: str, generation: int, candidates: dict[str, str]) -> int:
        """Prune the captured revisions when the matching snapshot is published."""
        entries = list(candidates.items())
        return sum(
            self.redis.prune_snapshot(
                self.overlay_key(table), self.committed_key(table), self._snapshot_floor(table),
                generation, dict(entries[start:start + 500]),
            )
            for start in range(0, len(entries), 500)
        )

    def get_cache_epoch(self) -> int:
        raw = self.redis.get(self.epoch_key)
        return int(raw) if raw is not None else 0


__all__ = [
    "DEFAULT_EPOCH_KEY",
    "DEFAULT_OVERLAY_PREFIX",
    "DEFAULT_STREAM_NAME",
    "SnapshotOutOfDate",
    "WriteGuardExpired",
    "WriteBehindStore",
    "utc_now_iso",
]
