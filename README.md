# data-platform-common

Shared Python 3.11 core library, Streamlit UI kit, pinned dependency constraints, Helm library chart, and reusable CI/CD workflows for the governed Data Platform (`data-portal`, `data-dictionary`, `table-data-api`, and `admin-console`).

## Repository Layout

- `packages/platform-core/` — Shared Python 3.11 runtime (`config`, `redis_client`, `auth`, `browser_auth`, `middleware`, `admin`, `db`, `outbox`, `sync_worker`, `http_client`, `notifications`, `preferences`, `table_api_client`).
- `packages/platform-ui/` — Shared Streamlit UI kit (`tokens`, `theme`, `i18n`, `chrome`, `components`, `icons`, `notifications`, `state`, `locale/{en,fr}.json`, `assets/fonts.css`).
- `constraints/platform-constraints.txt` — Pinned Python 3.11 versions matching the platform virtual environment.
- `charts/platform-app/` — Helm library chart for non-root pods, explicit Secret references, TLS and Redis authentication settings, and a singleton sync worker.
- `.github/workflows/` — Reusable Python CI (`reusable-python-ci.yml`) and Helm/Docker CD (`reusable-helm-cd.yml`).
- `docs/` — Architecture Decision Records (`adr-001`, `adr-002`).
- `tests/` — Comprehensive unit & multi-replica integration test suite.

## Verify locally

Use Python 3.11, Helm 3.17 or later, and Redis with Streams and AOF support. `REDIS_SERVER_BIN` can point to a local `redis-server` executable when it is outside `PATH`. The Redis test starts its own process on a temporary Unix socket. Helm renders a temporary consumer chart.

```bash
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install -c constraints/platform-constraints.txt \
  -e './packages/platform-core[databricks,dev]' -e './packages/platform-ui[dev]' \
  pytest-cov jsonschema pyyaml ruff bandit pip-audit
ruff check .
bandit -r -ll -ii packages
manifest=$(mktemp)
python -m pip freeze --exclude-editable > "$manifest"
pip-audit --strict --no-deps --disable-pip -r "$manifest"
rm -f "$manifest"
python -m pytest tests/ -q --junitxml=junit.xml --cov=platform_core --cov=platform_ui --cov-report=xml:coverage.xml
```

The foundation workflow installs Redis and Helm and uploads JUnit and coverage reports. For a full local run, check that pytest reports zero skips.

## Use the shared foundation

**Storage.** Provision authenticated TLS Redis with AOF enabled and persist its append-only files. Grant the singleton worker access to the warehouse tables it owns. Configure a stable stream consumer name across restarts. Call `drain_once` in the worker loop and `rebuild_ro_snapshot` on the refresh schedule. Share the snapshot location across replicas with atomic file replacement support. Use `read_table_with_generation` and pass the returned generation to `read_merged`. On `SnapshotOutOfDate`, reopen the current snapshot and retry from the beginning. Return a temporary unavailable response if the newer snapshot is still unreachable. See [ADR-002](docs/adr-002-redis-write-behind-and-ro-duckdb.md).

**Theme.** Create a `ThemePreferenceStore` from the application's outbox and snapshot manager with the authenticated `tenant_id:object_id` as `principal_id`. Pass it as `theme_preferences` to `render_header` and `inject_theme_css`. Include `ui_theme_preferences` (`id`, `theme_mode`) in the worker's warehouse tables and snapshot refresh. For anonymous views the Streamlit session is the default preference store.

**Internal notifications.** Use `platform_core.notifications.NotificationFeed` to append short-lived events to the producer's Redis state transaction. Use `NotificationFollows` with the authenticated `tenant_id:object_id`, a stable page topic, and the target environment. Check the page and environment permissions on follow, unfollow, and every read. Filter feed events with `filter_follow_events` using the stored follow timestamp. Pass an opaque browser scope, generic localized messages, and same-page query parameters to `platform_ui.notifications.render_browser_notifications`. The local component requests Chrome permission after a click and deduplicates deliveries across tabs. Serve the UI over trusted internal HTTPS. Chrome displays events from the app's existing internal refresh while the followed view is open.

**Admin mutations.** Invoke `IdempotencyGuard.execute` after authorization and target-environment checks. Use a TTL longer than the maximum mutation runtime. If execution fails before recording a response, the reservation stays until its TTL so a retry cannot immediately repeat a mutation that may already have succeeded.

**Entra ID group resolution.** Use `EntraJWTValidator.resolve_entra_groups(claims, token, oid=..., redis_client=...)` when services need consistent group membership resolution across inline `groups` claims and Microsoft Graph OBO/client-credentials group overage (`_claim_names.groups`). Use `flush_entra_groups_cache(redis_client, tenant_id, oid=...)` to invalidate a single caller or bump the tenant-wide epoch (`entra_groups_cache_key`) when catalog permissions change.

**Table Data API Discovery Client (`platform_core.table_api_client`).** Use `fetch_authorized_published_apis(bearer_token=..., base_url=...)`, `request_api_publication(...)`, and `build_consumer_snippets(...)` from UI surfaces (`data-dictionary`, `data-portal`, and `admin-console`). The client maintains a thread-safe in-memory 60 s TTL cache keyed by `(base_url, sha256(token))`, fails open to `{}` without caching transient errors, and clears cached entries via `clear_published_apis_cache()` or on successful self-service publication requests (`200`/`201`).

**Kubernetes and release.** Add `platform-app` as a Helm dependency and pass its values under the dependency name or alias. Render the named templates with the subchart context. Set the actual image, service port, ingress, identity configuration, and Redis URL and password Secret references. The worker image supplies the entry point and warehouse configuration. Use persistent storage accessible from all snapshot readers when sharing a single snapshot path. Use `values-prefix: platform-app.` when calling the reusable release workflow for the dependency as named. That workflow scans the built image before publication and deploys the registry digest.
