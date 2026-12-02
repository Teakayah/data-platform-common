# ADR-002: Redis Write-Behind Overlay and Read-Only DuckDB Snapshots

- **Status**: Accepted
- **Date**: 2026-12-01

## Context

DuckDB permits only a single read-write process per database file. Horizontal scaling of FastAPI and Streamlit replicas (`replicas >= 2`) fails when web pods open DuckDB in read-write mode, causing file lock contention and split-brain state.

## Decision

Adopt a shared **Read-Only DuckDB + Redis Write-Behind Overlay** architecture:

1. **Web Replicas (`ReadOnlyDuckDBManager`)**: Every API/UI replica opens the published DuckDB snapshot with `read_only=True` and supports lock-guarded atomic snapshot swapping (`swap_snapshot`).
2. **Atomic Write-Behind (`WriteBehindStore`)**: Mutations execute inside an atomic Redis `pipeline()`:
   - Upsert or tombstone (`_deleted: true`) written to `overlay:<table>` by primary key with a unique write revision.
   - Durable outbox event with the same revision appended to `stream:pending_sync` via `XADD`.
   - Global `cache_epoch` incremented via `INCR`.
3. **Overlay read merge (`read_merged`)** combines RO DuckDB baseline rows with Redis overlay entries. The overlay takes precedence and tombstones hide deleted rows. Read the snapshot generation with the rows so Redis can reject a stale baseline once overlay entries have been pruned.
4. **Single-Replica Sync Worker (`PlatformSyncWorker`)**:
   - Consumes `stream:pending_sync` via Redis Stream Consumer Group (`XREADGROUP`).
   - Commits idempotent `MERGE INTO` / `DELETE` operations to `WarehouseSink` (using strict `^[a-zA-Z_][a-zA-Z0-9_]*$` identifier whitelisting and parameterized SQL for Databricks).
   - Records committed revisions and calls `XACK` in one Redis transaction after warehouse commit. It retries the first blocked operation before later writes, and dead-letters invalid records or those that exhaust their configured attempts.
   - Captures the revisions confirmed committed before reading the warehouse. `rebuild_ro_snapshot()` publishes a generation-tagged DuckDB file, then prunes only entries that still match the captured revisions. The prune operation also advances the minimum readable snapshot generation in Redis.

## Consequences

- API and UI pods scale horizontally with zero DuckDB write lock contention.
- Writes are immediately visible across all replicas via Redis overlay while remaining durably queued for warehouse persistence.
- Pending, overwritten, dead-lettered, or legacy unversioned entries remain visible in Redis until a later confirmed write or an operator resolves the entry. A write timestamp alone cannot establish that the warehouse committed it.
- Keep a stable Redis consumer name across singleton worker restarts. Provision authenticated TLS Redis with AOF and durable storage, and give every replica access to the published snapshot generation. The Redis restart test covers the stream and pruning protocol using a disposable AOF server and an in-memory warehouse sink.
