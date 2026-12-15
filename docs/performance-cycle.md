# Performance cycle · assignment brief

Start from the five feat/common-platform revisions used for the testing rollout. Record their full SHAs before work begins. The coordinator creates separate branches or worktrees for each assignment. Each owner commits only in the paths below. Return changes to the coordinator for review before publishing. Do not launch simultaneous benchmarks on the same host.

## Starting measurements

Local, one Uvicorn process per app, HTTPS, TLS Redis, synthetic data and demo identities. Each load level used one persistent HTTPX session per concurrent loop, one warmup per loop, and 200 measured requests per endpoint. All 3,000 measured responses had the expected status. A separate shared-client run gave much higher tail latencies, so hold client configuration constant. These figures are reference observations, not service objectives.

| Path | p95 ms at 1 / 10 / 50 concurrent loops | Expected responses/s at 50 |
| --- | --- | ---: |
| Admin overview | 23 / 170 / 807 | 72 |
| Dictionary search | 5 / 26 / 54 | 1,307 |
| Portal search | 6 / 53 / 208 | 280 |
| Table query | 7 / 41 / 165 | 353 |
| Denied query | 3 / 18 / 71 | 834 |

## Wave 1 · establish the baseline and remove known waste

### Agent A · repeatable benchmark and CI
Own datadictionnary/scripts/performance/, related tests and a dedicated performance workflow. Build a reproducible synthetic benchmark with explicit endpoints, bounded concurrency and isolated test data. Record revisions, CPU, memory, worker count, payload sizes, cache state, connection counts, p50/p95/p99, throughput, errors and downstream calls as JSON. Start with the five paths above, finance search for Encumbrances and a single amount column from finance.gl_transactions with page size one. Include expected 403s and stale Admin results as separate counters. Do not save tokens, raw queries or customer data. Publish a runnable command and baseline before other agents measure gains. Use a short correctness run in CI and a controlled runner for timing comparisons.

### Agent B · audit growth
Own table-data-api/src/store.py, src/store_audit.py and focused audit tests. Measure get_metrics_snapshot and find_onboarding_events at 1k, 10k and 100k events. A previous six-field fixture with an empty overlay took about 1.3, 11.6 and 123 ms per lookup. Filter in DuckDB and handle pending Redis events without copying the full history into Python. Preserve snapshot generation checks, duplicate IDs, ambiguous evidence, actor and dataset boundaries. Compare with the current merge logic before and after worker drain, snapshot swap and restart. Coordinate any shared storage interface change with the coordinator. Proposed goal is at least 5x faster lookup at 100k and no full table materialization for counts.

### Agent C · shared HTTP lifecycle
Own data-platform-common/packages/platform-core/src/platform_core/http_client.py and transport tests. Define the client lifecycle contract first for D and E. Measure connection creation before choosing a pool design. Scope transports to the event loop and trust configuration, close them on shutdown and bound timeouts and pool size. Test concurrent callers, cookies, bearer tokens, correlation IDs, cancellation, invalid certificates, hostname mismatch and reconnects. Require zero cross-user state leakage. Keep the existing one-shot interface compatible.

## Wave 2 · integrate and profile in parallel

### Agent D · Admin overview
Own admin-console/src/http_client.py, src/services/aggregator.py and tests. Start tracing immediately. Integrate C after contract tests pass. Profile the three parallel status and readiness pairs with B both enabled and disabled. Reuse connections and avoid duplicate work only when authorization, environment and freshness agree. Test a slow or unavailable dependency, stale indicators and role changes. Proposed goal is 30% lower p95 at 50 callers with no reduction in healthy throughput.

### Agent E · Portal search
Own dataportal/src/services/dd_client.py, UI async adapters and tests. Trace browser reruns, client creation, downstream time, serialization and cache hits. Reuse C only where the event loop lifecycle permits. Keep Dictionary authoritative. Compare identical searches, filters, pagination and personas, including permission removal on a warm cache and language changes. Proposed goal is 20% lower Portal p95 at 50 with no access or result differences.

### Agent F · Table API and warehouse comparison
Own table-data-api query routes, query cache and benchmark fixtures outside B's files. Profile policy lookup, Redis round trips, warehouse execution and serialization. Cover cold, warm, denied and mixed-identity workloads at multiple page sizes. Test cache invalidation and tenant separation. With approved staging access compare direct SQL and API calls using equivalent effective permissions, filters, rows, projections and warehouse state. Report warehouse requests avoided and latency separately. Mark real SQL comparison pending when unavailable. Proposed goal is 20% better throughput at 50 on the measured bottleneck without worsening tail latency.

## Integration and acceptance

The coordinator runs A against the pinned baseline, each isolated change and the integrated candidate. Use three paired runs with alternating order, a steady load interval of at least 60 seconds per case and separate cold-start samples. Compare median run results. Investigate any p95 or throughput regression over 10% and repeat noisy cases before deciding. Require matching data, expected denials, no new timeouts or stale successes, passing security and recovery suites and unchanged TLS verification. Provisional targets above need confirmation on the controlled runner.

Each agent returns its commit, exact commands, results, limitations and rollback instructions. Integrate benchmark tooling first, then B and C, then D, E and F. Recheck all five repositories together in staging, including replica scale-out. Keep changes independently revertible and record any untested dependencies before release.
