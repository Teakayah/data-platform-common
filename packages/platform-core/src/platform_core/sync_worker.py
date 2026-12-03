"""Platform Sync Worker: Redis Stream consumer -> Warehouse Sink -> DLQ -> RO DuckDB snapshot rebuild."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol, Sequence, runtime_checkable

from platform_core.db import ReadOnlyDuckDBManager, build_snapshot_db
from platform_core.outbox import DEFAULT_STREAM_NAME, WriteBehindStore, utc_now_iso
from platform_core.redis_client import RedisClient, ResponseError

logger = logging.getLogger("platform_core.sync_worker")

IDENT_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")
DEFAULT_DLQ_STREAM = "stream:pending_sync:dlq"


class WarehouseUnavailable(RuntimeError):
    """Warehouse connectivity failed and pending writes must be retried later."""


def validate_identifier(name: str, *, kind: str = "identifier") -> str:
    """Strictly whitelist SQL identifiers matching ``^[a-zA-Z_][a-zA-Z0-9_]*$``."""
    if not isinstance(name, str) or not IDENT_RE.fullmatch(name):
        raise ValueError(f"Unsafe SQL {kind} rejected: {name!r}")
    return name


@dataclass(frozen=True)
class SyncOperation:
    """Normalized mutation event read from ``stream:pending_sync``."""

    stream_id: str
    op: str  # "upsert" | "delete"
    table: str
    pk_field: str
    pk_value: str
    payload: dict[str, Any]
    updated_at: str
    actor: str = ""
    correlation_id: str = ""
    attempts: int = 0
    revision: str = ""


@dataclass(frozen=True)
class DrainResult:
    """Outcome summary from a single ``drain_once()`` pass."""

    acked: int = 0
    retried: int = 0
    dlq: int = 0
    acked_ids: tuple[str, ...] = ()
    dlq_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class SnapshotRebuildResult:
    """Outcome summary from ``rebuild_ro_snapshot()``."""

    snapshot_path: str
    watermark_iso: str
    table_counts: dict[str, int]
    pruned_counts: dict[str, int]
    generation: int


@runtime_checkable
class WarehouseSink(Protocol):
    """Pluggable durable warehouse sink for idempotent MERGE/DELETE and snapshot pulls."""

    def apply_batch(self, operations: Sequence[SyncOperation]) -> None: ...
    def fetch_table_rows(self, table: str) -> list[dict[str, Any]]: ...


class InMemoryWarehouseSink:
    """Deterministic in-memory warehouse sink for unit and multi-replica integration tests."""

    def __init__(
        self,
        *,
        initial_tables: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
        fail_pks: set[str] | None = None,
        fail_next_n: int = 0,
    ) -> None:
        self.tables: dict[str, dict[str, dict[str, Any]]] = {}
        self.fail_pks: set[str] = set(fail_pks or ())
        self.fail_next_n = fail_next_n
        self.applied_batches: list[list[str]] = []
        if initial_tables:
            for table, rows in initial_tables.items():
                validate_identifier(table, kind="table")
                bucket = self.tables.setdefault(table, {})
                for row in rows:
                    pk_key = "id" if "id" in row else next(iter(row.keys()))
                    bucket[str(row[pk_key])] = dict(row)

    def apply_batch(self, operations: Sequence[SyncOperation]) -> None:
        if self.fail_next_n > 0:
            self.fail_next_n -= 1
            raise RuntimeError("Simulated transient warehouse failure")

        for op in operations:
            validate_identifier(op.table, kind="table")
            validate_identifier(op.pk_field, kind="column")
            if op.pk_value in self.fail_pks:
                raise RuntimeError(f"Simulated poison row failure for pk={op.pk_value}")

        batch_ids: list[str] = []
        for op in operations:
            bucket = self.tables.setdefault(op.table, {})
            if op.op == "delete":
                bucket.pop(op.pk_value, None)
            elif op.op == "upsert":
                bucket[op.pk_value] = dict(op.payload)
            else:
                raise ValueError(f"Unsupported sync operation: {op.op!r}")
            batch_ids.append(op.stream_id)
        self.applied_batches.append(batch_ids)

    def fetch_table_rows(self, table: str) -> list[dict[str, Any]]:
        validate_identifier(table, kind="table")
        bucket = self.tables.get(table, {})
        return [dict(row) for row in bucket.values()]


class RedisDemoWarehouseSink:
    """Persistent synthetic warehouse for development with an AOF-backed Redis server."""

    def __init__(self, redis: RedisClient, *, key_prefix: str, tables: Sequence[str]) -> None:
        self.redis = redis
        self.key_prefix = key_prefix
        self.tables = frozenset(tables)

    def _key(self, table: str) -> str:
        if table not in self.tables:
            raise ValueError("Unknown demo warehouse table.")
        return f"{self.key_prefix}:{table}"

    def apply_batch(self, operations: Sequence[SyncOperation]) -> None:
        with self.redis.pipeline() as pipe:
            for operation in operations:
                key = self._key(operation.table)
                if operation.op == "upsert":
                    pipe.hset(key, operation.pk_value, json.dumps(operation.payload))
                else:
                    pipe.hdel(key, operation.pk_value)
            pipe.execute()

    def fetch_table_rows(self, table: str) -> list[dict[str, Any]]:
        return [json.loads(row) for row in self.redis.hgetall(self._key(table)).values()]


class DatabricksSQLWarehouseSink:
    """Durable Databricks SQL Warehouse sink using strict identifier whitelisting & parameterized SQL."""

    def __init__(
        self,
        *,
        catalog: str,
        schema: str,
        server_hostname: str = "",
        http_path: str = "",
        access_token: str = "",
        connection_factory: Callable[[], Any] | None = None,
    ) -> None:
        self.catalog = validate_identifier(catalog, kind="catalog")
        self.schema = validate_identifier(schema, kind="schema")
        self.server_hostname = server_hostname
        self.http_path = http_path
        self.access_token = access_token
        self._connection_factory = connection_factory

    def _fq_table(self, table: str) -> str:
        t = validate_identifier(table, kind="table")
        return f"`{self.catalog}`.`{self.schema}`.`{t}`"

    @classmethod
    def from_service_principal(
        cls, *, catalog: str, schema: str, host: str, warehouse_id: str, client_id: str, client_secret: str,
    ) -> DatabricksSQLWarehouseSink:
        """Bind the sink to a Databricks OAuth service principal."""
        from urllib.parse import urlsplit

        from databricks import sql
        from databricks.sdk.core import Config

        url = urlsplit(host)
        if (url.scheme != "https" or not url.hostname or url.username or url.password
                or url.path not in ("", "/") or url.query or url.fragment
                or not re.fullmatch(r"[A-Za-z0-9_-]+", warehouse_id)):
            raise ValueError("Warehouse sync requires an HTTPS workspace origin and valid warehouse ID.")
        oauth = Config(host=host, client_id=client_id, client_secret=client_secret, auth_type="oauth-m2m")

        def connect():
            return sql.connect(
                server_hostname=url.hostname, http_path=f"/sql/1.0/warehouses/{warehouse_id}",
                credentials_provider=lambda: oauth.authenticate,
            )

        return cls(catalog=catalog, schema=schema, connection_factory=connect)

    def _get_connection(self) -> Any:
        try:
            if self._connection_factory is not None:
                return self._connection_factory()
            from databricks import sql as databricks_sql  # type: ignore[import-untyped]

            return databricks_sql.connect(
                server_hostname=self.server_hostname,
                http_path=self.http_path,
                access_token=self.access_token,
            )
        except Exception as exc:
            raise WarehouseUnavailable("Unable to connect to the sync warehouse.") from exc

    def build_merge_sql(
        self,
        table: str,
        pk_field: str,
        payload: Mapping[str, Any],
    ) -> tuple[str, list[Any]]:
        """Build a strictly whitelisted, parameterized ``MERGE INTO`` statement."""
        fq_table = self._fq_table(table)
        pk = validate_identifier(pk_field, kind="column")
        cols = [validate_identifier(c, kind="column") for c in payload.keys()]
        if pk not in cols:
            cols.insert(0, pk)

        select_exprs = ", ".join(f"? AS `{c}`" for c in cols)
        non_pk_cols = [c for c in cols if c != pk]
        if non_pk_cols:
            update_clause = ", ".join(f"target.`{c}` = source.`{c}`" for c in non_pk_cols)
            # Column identifiers above have already been validated.
            matched_sql = f"WHEN MATCHED THEN UPDATE SET {update_clause} "  # nosec B608
        else:
            matched_sql = ""
        insert_cols = ", ".join(f"`{c}`" for c in cols)
        insert_vals = ", ".join(f"source.`{c}`" for c in cols)

        # Only validated identifiers are interpolated. Row values use parameters.
        sql = (
            f"MERGE INTO {fq_table} AS target "  # nosec B608
            f"USING (SELECT {select_exprs}) AS source "
            f"ON target.`{pk}` = source.`{pk}` "
            f"{matched_sql}"
            f"WHEN NOT MATCHED THEN INSERT ({insert_cols}) VALUES ({insert_vals})"
        )
        params = [payload.get(c) for c in cols]
        return sql, params

    def build_delete_sql(self, table: str, pk_field: str, pk_value: Any) -> tuple[str, list[Any]]:
        """Build a strictly whitelisted, parameterized ``DELETE FROM`` statement."""
        fq_table = self._fq_table(table)
        pk = validate_identifier(pk_field, kind="column")
        # The identifiers above have already been validated.
        sql = f"DELETE FROM {fq_table} WHERE `{pk}` = ?"  # nosec B608
        return sql, [pk_value]

    def apply_batch(self, operations: Sequence[SyncOperation]) -> None:
        if not operations:
            return
        conn = self._get_connection()
        try:
            with conn.cursor() as cursor:
                for op in operations:
                    if op.op == "upsert":
                        sql, params = self.build_merge_sql(
                            op.table, op.pk_field, op.payload
                        )
                    elif op.op == "delete":
                        pk_raw = op.payload.get(op.pk_field, op.pk_value)
                        sql, params = self.build_delete_sql(op.table, op.pk_field, pk_raw)
                    else:
                        raise ValueError(f"Unsupported sync operation: {op.op!r}")
                    cursor.execute(sql, params)
            if hasattr(conn, "commit"):
                conn.commit()
        finally:
            conn.close()

    def fetch_table_rows(self, table: str) -> list[dict[str, Any]]:
        fq_table = self._fq_table(table)
        conn = self._get_connection()
        try:
            with conn.cursor() as cursor:
                # _fq_table validates each identifier in the table name.
                cursor.execute(f"SELECT * FROM {fq_table}")  # nosec B608
                cols = [desc[0] for desc in (cursor.description or ())]
                return [dict(zip(cols, row)) for row in cursor.fetchall()]
        finally:
            conn.close()


class PlatformSyncWorker:
    """Consumes ``stream:pending_sync`` via Consumer Group, writes to WarehouseSink, and rebuilds RO DuckDB."""

    def __init__(
        self,
        *,
        redis_client: RedisClient,
        sink: WarehouseSink,
        outbox: WriteBehindStore | None = None,
        stream_name: str = DEFAULT_STREAM_NAME,
        dlq_stream: str = DEFAULT_DLQ_STREAM,
        group_name: str = "platform-sync-workers",
        consumer_name: str = "sync-worker-1",
        max_attempts: int = 3,
    ) -> None:
        self.redis = redis_client
        self.sink = sink
        self.outbox = outbox or WriteBehindStore(redis_client, stream_name=stream_name)
        self.stream_name = stream_name
        self.dlq_stream = dlq_stream
        self.group_name = group_name
        self.consumer_name = consumer_name
        self.max_attempts = max(1, max_attempts)
        self._attempts_hash = f"{self.stream_name}:attempts:{self.group_name}"

    def ensure_consumer_group(self) -> None:
        """Idempotently ensure the Redis Stream consumer group exists."""
        try:
            self.redis.xgroup_create(
                self.stream_name,
                self.group_name,
                id="0",
                mkstream=True,
            )
        except ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise

    @staticmethod
    def _parse_entry(stream_id: str, fields: Mapping[str, str]) -> SyncOperation:
        payload_raw = fields.get("payload_json", "{}")
        payload = json.loads(payload_raw) if payload_raw else {}
        op = fields["op"]
        table = validate_identifier(fields["table"], kind="table")
        pk_field = validate_identifier(fields["pk_field"], kind="column")
        pk_value = fields["pk_value"]
        if op not in {"upsert", "delete"} or not isinstance(payload, dict):
            raise ValueError("Invalid outbox operation.")
        if pk_field not in payload or payload[pk_field] is None or str(payload[pk_field]) != pk_value:
            raise ValueError("Outbox primary key does not match payload.")
        return SyncOperation(
            stream_id=stream_id,
            op=op,
            table=table,
            pk_field=pk_field,
            pk_value=pk_value,
            payload=payload,
            updated_at=str(fields.get("updated_at") or ""),
            actor=str(fields.get("actor") or ""),
            correlation_id=str(fields.get("correlation_id") or ""),
            attempts=int(fields.get("attempts") or 0),
            revision=fields.get("revision", ""),
        )

    def _read_entries(self, count: int) -> list[tuple[str, dict[str, str]]]:
        """Read pending entries first (``0``), then new entries (``>``), up to ``count``."""
        collected: list[tuple[str, dict[str, str]]] = []
        pending_batches = self.redis.xreadgroup(
            self.group_name,
            self.consumer_name,
            {self.stream_name: "0"},
            count=count,
        )
        for _sname, entries in pending_batches:
            collected.extend(entries)

        remaining = count - len(collected)
        if remaining > 0:
            new_batches = self.redis.xreadgroup(
                self.group_name,
                self.consumer_name,
                {self.stream_name: ">"},
                count=remaining,
            )
            for _sname, entries in new_batches:
                collected.extend(entries)
        return collected

    def _handle_failed_op(
        self,
        op: SyncOperation,
        raw_fields: dict[str, str],
        exc: Exception,
    ) -> bool:
        """Record attempt; return True if moved to DLQ (and ACKed), False if kept for retry."""
        prev = self.redis.hget(self._attempts_hash, op.stream_id)
        attempts = (int(prev) if prev is not None else op.attempts) + 1
        if attempts >= self.max_attempts:
            self._dead_letter(op.stream_id, raw_fields, type(exc).__name__, attempts)
            return True

        self.redis.hset(self._attempts_hash, op.stream_id, str(attempts))
        return False

    def _dead_letter(self, stream_id: str, fields: dict[str, str], error: str, attempts: int) -> None:
        with self.redis.pipeline(transaction=True) as pipe:
            pipe.xadd(self.dlq_stream, {
                **fields, "source_stream_id": stream_id, "attempts": str(attempts),
                "error": error, "failed_at": utc_now_iso(),
            })
            pipe.hdel(self._attempts_hash, stream_id)
            pipe.xack(self.stream_name, self.group_name, stream_id)
            pipe.execute()

    def _ack_committed(self, ops: Sequence[SyncOperation]) -> list[str]:
        ids = [op.stream_id for op in ops]
        with self.redis.pipeline(transaction=True) as pipe:
            for op in ops:
                if op.revision:
                    pipe.hset(self.outbox.committed_key(op.table), op.pk_value, op.revision)
            pipe.xack(self.stream_name, self.group_name, *ids)
            pipe.hdel(self._attempts_hash, *ids)
            pipe.execute()
        return ids

    def drain_once(self, count: int = 50) -> DrainResult:
        """Consume up to ``count`` events, commit to warehouse, XACK only after commit, retry/DLQ failures."""
        self.ensure_consumer_group()
        raw_entries = self._read_entries(count)
        if not raw_entries:
            return DrainResult()

        ops: list[SyncOperation] = []
        raw_by_id: dict[str, dict[str, str]] = {}
        dlq_ids: list[str] = []
        for stream_id, fields in raw_entries:
            raw_by_id[stream_id] = dict(fields)
            try:
                ops.append(self._parse_entry(stream_id, fields))
            except (KeyError, ValueError, TypeError):
                self._dead_letter(stream_id, dict(fields), "InvalidOutboxEntry", 1)
                dlq_ids.append(stream_id)

        if not ops:
            return DrainResult(dlq=len(dlq_ids), dlq_ids=tuple(dlq_ids))

        acked_ids: list[str] = []
        retried = 0

        try:
            self.sink.apply_batch(ops)
        except WarehouseUnavailable:
            raise
        except Exception:
            # Preserve stream order while a failed operation is pending.
            for op in ops:
                try:
                    self.sink.apply_batch([op])
                except WarehouseUnavailable:
                    raise
                except Exception as item_exc:
                    moved = self._handle_failed_op(op, raw_by_id[op.stream_id], item_exc)
                    if moved:
                        dlq_ids.append(op.stream_id)
                    else:
                        retried += 1
                        break
                else:
                    acked_ids.extend(self._ack_committed([op]))
        else:
            acked_ids.extend(self._ack_committed(ops))

        return DrainResult(
            acked=len(acked_ids),
            retried=retried,
            dlq=len(dlq_ids),
            acked_ids=tuple(acked_ids),
            dlq_ids=tuple(dlq_ids),
        )

    def inspect_dlq(self, count: int = 100) -> list[dict[str, Any]]:
        """Inspect dead-lettered events in ``stream:pending_sync:dlq``."""
        entries = self.redis.xrange(self.dlq_stream, count=count)
        out: list[dict[str, Any]] = []
        for dlq_id, fields in entries:
            out.append({"dlq_id": dlq_id, **fields})
        return out

    def rebuild_ro_snapshot(
        self,
        snapshot_path: str | Path,
        tables: Sequence[str],
        *,
        duckdb_manager: ReadOnlyDuckDBManager | None = None,
        watermark_iso: str | None = None,
        table_columns: Mapping[str, Mapping[str, str]] | None = None,
    ) -> SnapshotRebuildResult:
        """Publish a snapshot and prune only captured, committed overlay revisions."""
        resolved_watermark = watermark_iso or utc_now_iso()
        generation = self.outbox.begin_snapshot()
        tables_data: dict[str, list[dict[str, Any]]] = {}
        table_counts: dict[str, int] = {}
        candidates = {table: self.outbox.committed_overlays(table) for table in tables}

        for table in tables:
            validate_identifier(table, kind="table")
            rows = self.sink.fetch_table_rows(table)
            tables_data[table] = rows
            table_counts[table] = len(rows)

        built_path = build_snapshot_db(
            snapshot_path, tables_data, resolved_watermark, generation=generation, table_columns=table_columns,
        )
        if duckdb_manager is not None:
            duckdb_manager.swap_snapshot(built_path, watermark_iso=resolved_watermark)

        pruned_counts: dict[str, int] = {}
        for table in tables:
            pruned_counts[table] = self.outbox.prune_overlay(table, generation, candidates[table])

        return SnapshotRebuildResult(
            snapshot_path=str(built_path),
            watermark_iso=resolved_watermark,
            table_counts=table_counts,
            pruned_counts=pruned_counts,
            generation=generation,
        )


__all__ = [
    "DEFAULT_DLQ_STREAM",
    "DatabricksSQLWarehouseSink",
    "DrainResult",
    "IDENT_RE",
    "InMemoryWarehouseSink",
    "PlatformSyncWorker",
    "RedisDemoWarehouseSink",
    "SnapshotRebuildResult",
    "SyncOperation",
    "WarehouseSink",
    "WarehouseUnavailable",
    "validate_identifier",
]
