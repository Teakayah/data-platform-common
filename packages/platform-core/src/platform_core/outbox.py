"""Redis Write-Behind Overlay & Durable Outbox Stream (``WriteBehindStore``)."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from platform_core.redis_client import RedisClient

_IDENT_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")
DEFAULT_STREAM_NAME = "stream:pending_sync"
DEFAULT_OVERLAY_PREFIX = "overlay"
DEFAULT_EPOCH_KEY = "cache_epoch"
_INTERNAL_FIELDS = frozenset({"_deleted", "_updated_at", "_pk_field", "_pk_value"})


def utc_now_iso() -> str:
    """Return an ISO-8601 UTC timestamp with microsecond precision."""
    return datetime.now(timezone.utc).isoformat()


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

    def write_upsert(
        self,
        table: str,
        pk_field: str,
        row: Mapping[str, Any],
        *,
        updated_at: str | None = None,
        actor: str = "",
        correlation_id: str = "",
    ) -> dict[str, Any]:
        """Atomically write overlay entry, append ``stream:pending_sync``, and bump ``cache_epoch``."""
        _validate_ident(table)
        _validate_ident(pk_field)
        if pk_field not in row or row[pk_field] is None:
            raise ValueError(f"Row is missing primary key '{pk_field}'.")

        pk_value = str(row[pk_field])
        ts = updated_at or utc_now_iso()
        clean_row = {k: v for k, v in row.items() if k not in _INTERNAL_FIELDS}
        overlay_entry = {
            **clean_row,
            "_deleted": False,
            "_updated_at": ts,
            "_pk_field": pk_field,
            "_pk_value": pk_value,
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
        }

        with self.redis.pipeline(transaction=True) as pipe:
            pipe.hset(self.overlay_key(table), pk_value, json.dumps(overlay_entry))
            pipe.xadd(self.stream_name, stream_fields)
            pipe.incr(self.epoch_key)
            results = pipe.execute()

        return {
            "op": "upsert",
            "table": table,
            "pk_field": pk_field,
            "pk_value": pk_value,
            "updated_at": ts,
            "stream_id": results[1],
            "cache_epoch": int(results[2]),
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
        if not pk_str:
            raise ValueError("pk_value must not be empty.")

        ts = updated_at or utc_now_iso()
        tombstone = {
            pk_field: pk_value,
            "_deleted": True,
            "_updated_at": ts,
            "_pk_field": pk_field,
            "_pk_value": pk_str,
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
        }

        with self.redis.pipeline(transaction=True) as pipe:
            pipe.hset(self.overlay_key(table), pk_str, json.dumps(tombstone))
            pipe.xadd(self.stream_name, stream_fields)
            pipe.incr(self.epoch_key)
            results = pipe.execute()

        return {
            "op": "delete",
            "table": table,
            "pk_field": pk_field,
            "pk_value": pk_str,
            "updated_at": ts,
            "stream_id": results[1],
            "cache_epoch": int(results[2]),
        }

    def read_merged(
        self,
        table: str,
        base_rows: Sequence[Mapping[str, Any]],
        pk_field: str,
    ) -> list[dict[str, Any]]:
        """Merge RO DuckDB baseline rows with Redis overlay (overlay wins; tombstones hide deletes)."""
        _validate_ident(table)
        _validate_ident(pk_field)
        raw_overlay = self.redis.hgetall(self.overlay_key(table))
        overlay_by_pk: dict[str, dict[str, Any]] = {
            pk: json.loads(val) for pk, val in raw_overlay.items()
        }

        merged: list[dict[str, Any]] = []
        seen_pks: set[str] = set()

        for base_row in base_rows:
            row_dict = dict(base_row)
            pk_val = str(row_dict.get(pk_field, ""))
            seen_pks.add(pk_val)
            overlay_row = overlay_by_pk.get(pk_val)
            if overlay_row is None:
                merged.append(row_dict)
                continue
            if overlay_row.get("_deleted"):
                continue
            merged.append(
                {k: v for k, v in overlay_row.items() if k not in _INTERNAL_FIELDS}
            )

        for pk_val, overlay_row in overlay_by_pk.items():
            if pk_val in seen_pks or overlay_row.get("_deleted"):
                continue
            merged.append(
                {k: v for k, v in overlay_row.items() if k not in _INTERNAL_FIELDS}
            )

        return merged

    def prune_overlay(self, table: str, watermark_iso: str) -> int:
        """Delete overlay entries already absorbed into a snapshot with ``_updated_at <= watermark_iso``."""
        _validate_ident(table)
        key = self.overlay_key(table)
        raw_overlay = self.redis.hgetall(key)
        to_remove: list[str] = []
        for pk_val, raw_json in raw_overlay.items():
            entry = json.loads(raw_json)
            updated_at = str(entry.get("_updated_at") or "")
            if updated_at and updated_at <= watermark_iso:
                to_remove.append(pk_val)
        if not to_remove:
            return 0
        return int(self.redis.hdel(key, *to_remove))

    def get_cache_epoch(self) -> int:
        raw = self.redis.get(self.epoch_key)
        return int(raw) if raw is not None else 0


__all__ = [
    "DEFAULT_EPOCH_KEY",
    "DEFAULT_OVERLAY_PREFIX",
    "DEFAULT_STREAM_NAME",
    "WriteBehindStore",
    "utc_now_iso",
]
