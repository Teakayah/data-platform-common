# Common Platform Architecture

## Overview

`data-platform-common` centralizes security, storage synchronization, UI theming/i18n, and Kubernetes/CI/CD primitives across all platform services.

```mermaid
flowchart LR
  UI["Streamlit / React UI\n(platform-ui)"] -->|Bearer / OIDC| API["FastAPI Services\n(platform-core)"]
  API -->|Atomic Pipeline\nOverlay + XADD + INCR| REDIS["Redis (TLS + Auth + AOF)\nSession + Overlay + Stream"]
  API -->|SELECT read_only=True| DUCK["RO DuckDB Snapshot\n(Generation-tracked)"]
  REDIS -->|XREADGROUP\nstream:pending_sync| WORKER["PlatformSyncWorker\n(replicas: 1)"]
  WORKER -->|MERGE INTO / DELETE| WH["Databricks SQL Warehouse"]
  WORKER -->|Poison Rows| DLQ["stream:pending_sync:dlq"]
  WORKER -->|rebuild_ro_snapshot| DUCK
  WORKER -->|Prune committed revisions| REDIS
```

## Key Components

1. **Identity & Session Isolation (`platform_core.auth`)**:
   - `RedisMSALSessionManager`: Per-session `msal.SerializableTokenCache` persisted in Redis by cryptographic session ID with bounded TTL, strict `home_account_id`/`oid` silent lookup, sanitized `return_to`, RP-initiated Entra logout URL, and CSRF tokens.
   - `EntraJWTValidator`: `PyJWT[crypto]` RS256 JWKS verification with `asyncio.Lock` single-refresh on `kid` miss, strict `iss`/`aud`/`exp`/`tid`, delegated `scp` and MFA `amr` checks, OBO exchange, and SSRF-safe Graph overage resolution (50-page cap, fail-closed).
   - Unified 6-role RBAC (`ROLES`) and 15 dev mock personas strictly gated by `ENVIRONMENT=development` and `ENABLE_MOCK_AUTH=true`.

2. **Multi-Replica Write-Behind & RO DuckDB (`platform_core.db`, `outbox`, `sync_worker`)**:
   - Services never hold read-write DuckDB locks. Writes update Redis overlay + `stream:pending_sync` + `cache_epoch` in a single atomic pipeline.
   - Reads merge RO DuckDB snapshot rows with Redis overlays. The overlay takes precedence and tombstones hide deleted rows. Once any overlay is pruned, reads from older snapshots require reloading.
   - `PlatformSyncWorker` drains `stream:pending_sync` via `XREADGROUP`, applies idempotent `MERGE INTO` / `DELETE` through `WarehouseSink`, and records each committed revision with `XACK`. It routes invalid or unrecoverable events to `stream:pending_sync:dlq` and prunes only committed revisions present when the snapshot rebuild began.

3. **Editorial UI Kit (`platform_ui`)**:
   - Editorial light and dark tokens with contrast tests, magic-byte PNG/JPEG/WEBP logo validation, cached Portal `/api/v1/brand/active` consumer, air-gapped font mode, bilingual `en`/`fr` parity, and guarded single-observer Streamlit header chrome. The theme preference store uses the outbox and snapshot for persistence across replicas and sessions.
