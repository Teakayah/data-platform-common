# ADR-001: Common Platform Standardization Architecture

- **Status**: Accepted
- **Date**: 2026-12-01

## Context

The Data Platform spans four independently deployable services (`data-portal`, `data-dictionary`, `table-data-api`, and `admin-console`). Duplicating Entra ID OIDC/JWT validation, MSAL session handling, security headers, admin audit contracts, Streamlit chrome, Helm security hardening, and CI/CD pipelines across repositories introduces drift and security regressions.

## Decision

1. Extract shared runtime primitives into `packages/platform-core` (`platform_core`) and shared Streamlit UI components into `packages/platform-ui` (`platform_ui`), pinned by `constraints/platform-constraints.txt` on Python 3.11.
2. Standardize Entra ID authentication on `PyJWT[crypto]` (RS256 JWKS with lock-guarded `kid` refresh) and per-session Redis-backed `msal.SerializableTokenCache` (`RedisMSALSessionManager`).
3. Standardize RBAC on 6 platform roles (`operations_viewer`, `service_operator`, `brand_administrator`, `access_approver`, `api_steward`, `admin`), fail-closed `validate_auth_config()`, and strict `X-Target-Environment` + `Idempotency-Key` guards.
4. Provide a shared Helm library chart (`charts/platform-app`) whose values schema requires non-root containers, explicit `env` and `secretKeyRef`, disabled mock auth in staging and production, Redis TLS and authentication configuration, and one sync worker replica. The Redis operator enables AOF and provisions storage on the Redis service.
5. Provide reusable GitHub Actions workflows enforcing `ruff`, blocking `bandit`, blocking `pip-audit`, locale parity, Helm lint/schema checks, multi-stage Python 3.11 builds, blocking Trivy scans, and digest-pinned deployments.

## Consequences

- Security invariants (fail-closed auth, no `accounts[0]` fallback, SSRF-guarded Graph pagination, no `envFrom`) are enforced once and reused everywhere.
- Service repositories adopt `platform-core` and `platform-ui` incrementally without breaking existing public signatures.
