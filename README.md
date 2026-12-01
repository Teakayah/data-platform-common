# data-platform-common

Shared Python 3.11 core library, Streamlit UI kit, pinned dependency constraints, Helm library chart, and reusable CI/CD workflows for the governed Data Platform (`data-portal`, `data-dictionary`, `table-data-api`, and `admin-console`).

## Repository Layout

- `packages/platform-core/` — Shared Python 3.11 runtime (`config`, `redis_client`, `auth`, `middleware`, `admin`, `db`, `outbox`, `sync_worker`, `http_client`).
- `packages/platform-ui/` — Shared Streamlit UI kit (`tokens`, `theme`, `i18n`, `chrome`, `locale/{en,fr}.json`, `assets/fonts.css`).
- `constraints/platform-constraints.txt` — Pinned Python 3.11 versions matching the platform virtual environment.
- `charts/platform-app/` — Helm v2 library chart enforcing non-root pods, no `envFrom`, fail-closed production auth, Redis TLS/Auth/AOF, and single-replica sync worker.
- `.github/workflows/` — Reusable Python CI (`reusable-python-ci.yml`) and Helm/Docker CD (`reusable-helm-cd.yml`).
- `docs/` — Architecture Decision Records (`adr-001`, `adr-002`).
- `tests/` — Comprehensive unit & multi-replica integration test suite.

## Local Verification (`.venv311`)

```bash
/Users/nicolasleclerc/github/datadictionnary/.venv311/bin/python -c "import platform_core, platform_ui; print('IMPORTS OK')"
/Users/nicolasleclerc/github/datadictionnary/.venv311/bin/python -m pytest tests/ -q
```
