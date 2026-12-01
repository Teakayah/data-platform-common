# ADR-002: Redis Write-Behind Overlay and Read-Only DuckDB Snapshots

- **Status**: Accepted
- **Date**: 2026-12-01

## Context

DuckDB permits only a single read-write process per database file. Horizontal scaling of FastAPI and Streamlit replicas (`replicas >= 2`) fails when web pods open DuckDB in read-write mode, causing file lock contention and split-brain state.

## Decision

Adopt a shared **Read-Only DuckDB + Redis Write-Behind Overlay** architecture:

1. **Web Replicas (`ReadOnlyDuckDBManager`)**: Every API/UI replica opens the published DuckDB snapshot with `read_only=True` and supports lock-guarded atomic snapshot swapping (`swap_snapshot`).
2. **Atomic Write-Behind (`WriteBehindStore`)**: Mutations execute inside an atomic Redis `pipeline()`:
   - Upsert or tombstone (`_deleted: true`) written to `overlay:<table>` hash keyed by primary key with `_updated_at`.
   - Durable outbox event appended to `stream:pending_sync` via `XADD`.
   - Global `cache_epoch` incremented via `INCR`.
3. **Overlay Read Merge (`read_merged`)**: Reads combine RO DuckDB baseline rows with Redis overlay entries (overlay wins on key collision; tombstones hide deleted rows).
4. **Single-Replica Sync Worker (`PlatformSyncWorker`)**:
   - Consumes `stream:pending_sync` via Redis Stream Consumer Group (`XREADGROUP`).
   - Commits idempotent `MERGE INTO` / `DELETE` operations to `WarehouseSink` (using strict `^[a-zA-Z_][a-zA-Z0-9_]*$` identifier whitelisting and parameterized SQL for Databricks).
   - Calls `XACK` **only after** durable warehouse commit; retries transient errors up to `max_attempts` and routes poison events to `stream:pending_sync:dlq`.
   - Periodically executes `rebuild_ro_snapshot()` to pull durable warehouse tables, build a new DuckDB snapshot atomically (`build_snapshot_db`), advance `watermark_iso`, and prune absorbed Redis overlays (`_updated_at <= watermark_iso`).

## Consequences

- API and UI pods scale horizontally with zero DuckDB write lock contention.
- Writes are immediately visible across all replicas via Redis overlay while remaining durably queued for warehouse persistence.
- Any writes occurring after `watermark_iso` during a snapshot rebuild are preserved in the overlay until the next cycle.
