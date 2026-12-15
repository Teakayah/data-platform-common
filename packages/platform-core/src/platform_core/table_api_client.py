"""Shared TTL-cached Table Data API discovery & snippet client."""
from __future__ import annotations

import hashlib
import logging
import os
import threading
import time
from typing import Any

import httpx

from platform_core.config import get_environment, is_mock_auth_enabled

logger = logging.getLogger(__name__)

_CACHE_LOCK = threading.Lock()
_MAX_CACHE_ENTRIES = 256
_PUBLISHED_APIS_CACHE: dict[tuple[str, str], tuple[float, dict[str, dict[str, Any]]]] = {}


def get_table_api_base_url() -> str:
    """Return configured ``TABLE_DATA_API_URL`` (empty string when disabled)."""
    return (os.getenv("TABLE_DATA_API_URL") or "").strip().rstrip("/")


def _resolve_bearer_token(bearer_token: str | None) -> str:
    if bearer_token and bearer_token.strip():
        return bearer_token.strip()
    if is_mock_auth_enabled():
        return (os.getenv("TABLE_DATA_API_MOCK_TOKEN") or "").strip()
    return ""


def _auth_headers(bearer_token: str | None) -> dict[str, str]:
    token = _resolve_bearer_token(bearer_token)
    return {"Authorization": f"Bearer {token}"} if token else {}


def _cache_key(base_url: str, bearer_token: str | None) -> tuple[str, str]:
    token = _resolve_bearer_token(bearer_token)
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    return (base_url, token_hash)


def clear_published_apis_cache() -> None:
    """Clear the in-memory TTL cache for authorized published APIs."""
    with _CACHE_LOCK:
        _PUBLISHED_APIS_CACHE.clear()


def _write_cache_entry(
    key: tuple[str, str],
    payload: dict[str, dict[str, Any]],
    ttl_seconds: float,
) -> None:
    write_now = time.monotonic()
    with _CACHE_LOCK:
        expired = [k for k, (exp, _) in _PUBLISHED_APIS_CACHE.items() if write_now >= exp]
        for k in expired:
            _PUBLISHED_APIS_CACHE.pop(k, None)
        _PUBLISHED_APIS_CACHE.pop(key, None)
        while len(_PUBLISHED_APIS_CACHE) >= _MAX_CACHE_ENTRIES:
            oldest_key = next(iter(_PUBLISHED_APIS_CACHE))
            _PUBLISHED_APIS_CACHE.pop(oldest_key, None)
        _PUBLISHED_APIS_CACHE[key] = (write_now + ttl_seconds, dict(payload))


def fetch_authorized_published_apis(
    *,
    bearer_token: str | None = None,
    base_url: str | None = None,
    timeout: float = 2.0,
    ttl_seconds: float = 60.0,
    error_ttl_seconds: float = 0.0,
    require_token: bool = False,
    force_refresh: bool = False,
) -> dict[str, dict[str, Any]]:
    """Fetch approved datasets visible to the caller's Entra ID groups.

    Uses an in-memory TTL cache keyed by ``(base_url, sha256(token))`` and fails
    open to ``{}``, with optional negative backoff via ``error_ttl_seconds``.
    """
    resolved = (base_url if base_url is not None else get_table_api_base_url()).strip().rstrip("/")
    if not resolved or (get_environment() != "development" and not resolved.startswith("https://")):
        return {}
    if require_token and not _resolve_bearer_token(bearer_token):
        return {}

    key = _cache_key(resolved, bearer_token)
    now = time.monotonic()
    if ttl_seconds > 0 and not force_refresh:
        with _CACHE_LOCK:
            cached = _PUBLISHED_APIS_CACHE.get(key)
            if cached is not None:
                expires_at, payload = cached
                if now < expires_at:
                    return dict(payload)
                _PUBLISHED_APIS_CACHE.pop(key, None)

    try:
        resp = httpx.get(
            f"{resolved}/api/v1/tables",
            headers=_auth_headers(bearer_token),
            timeout=timeout,
        )
        if resp.status_code != 200:
            if ttl_seconds > 0 and error_ttl_seconds > 0:
                _write_cache_entry(key, {}, error_ttl_seconds)
            return {}
        data = resp.json()
        if not isinstance(data, list):
            if ttl_seconds > 0 and error_ttl_seconds > 0:
                _write_cache_entry(key, {}, error_ttl_seconds)
            return {}
        mapped = {
            str(item["dataset_id"]): item
            for item in data
            if isinstance(item, dict) and item.get("dataset_id")
        }
    except httpx.HTTPError:
        if ttl_seconds > 0 and error_ttl_seconds > 0:
            _write_cache_entry(key, {}, error_ttl_seconds)
        return {}
    except Exception as exc:
        logger.debug("Table Data API lookup skipped (%s)", type(exc).__name__)
        if ttl_seconds > 0 and error_ttl_seconds > 0:
            _write_cache_entry(key, {}, error_ttl_seconds)
        return {}

    if ttl_seconds > 0:
        _write_cache_entry(key, mapped, ttl_seconds)
    return mapped


def request_api_publication(
    catalog: str,
    schema: str,
    table: str,
    justification: str,
    *,
    requested_columns: list[str] | None = None,
    bearer_token: str | None = None,
    base_url: str | None = None,
    timeout: float = 4.0,
) -> tuple[bool, str]:
    """Submit a self-service API publication request (creates a pending draft policy)."""
    resolved = (base_url if base_url is not None else get_table_api_base_url()).strip().rstrip("/")
    if not resolved or (get_environment() != "development" and not resolved.startswith("https://")):
        return False, "TABLE_DATA_API_URL is not configured."
    payload: dict[str, Any] = {
        "catalog": catalog,
        "schema": schema,
        "table": table,
        "justification": justification.strip(),
    }
    if requested_columns:
        payload["requested_columns"] = list(requested_columns)
    try:
        resp = httpx.post(
            f"{resolved}/api/v1/tables/publication-requests",
            json=payload,
            headers=_auth_headers(bearer_token),
            timeout=timeout,
        )
        if resp.status_code in (200, 201):
            clear_published_apis_cache()
            return True, str(resp.json().get("dataset_id") or f"{catalog}.{schema}.{table}")
        try:
            detail = str(resp.json().get("detail") or f"HTTP {resp.status_code}")
        except Exception:
            detail = f"HTTP {resp.status_code}"
        return False, detail
    except httpx.HTTPError as exc:
        return False, str(exc)


def build_consumer_snippets(summary: dict[str, Any], *, api_base_url: str = "") -> dict[str, str]:
    """Build quickstart consumer endpoints and snippets for an API-enabled dataset."""
    cat = str(summary.get("catalog_name") or "")
    sch = str(summary.get("schema_name") or "")
    tbl = str(summary.get("table_name") or "")
    base = (api_base_url or get_table_api_base_url() or "https://<apim-gateway>/table-data").rstrip("/")
    query_url = f"{base}/api/v1/tables/{cat}/{sch}/{tbl}/query"
    schema_url = f"{base}/api/v1/tables/{cat}/{sch}/{tbl}/schema"
    cols = list(summary.get("allowed_columns") or ["id"])[:4]
    cols_json = ", ".join(f'"{c}"' for c in cols)
    curl = (
        f'curl -X POST "{query_url}" \\\n'
        '  -H "Authorization: Bearer ${TABLE_DATA_TOKEN}" \\\n'
        "  -H 'Content-Type: application/json' \\\n"
        f"  -d '{{\"columns\":[{cols_json}],\"page_size\":25}}'"
    )
    py_code = (
        "import httpx\n"
        "resp = httpx.post(\n"
        f'    "{query_url}",\n'
        '    headers={"Authorization": f"Bearer {token}"},\n'
        f"    json={{'columns': {cols!r}, 'page_size': 25}},\n"
        ")\n"
        "print(resp.headers.get('X-Data-Freshness'), resp.json())"
    )
    caps: list[str] = []
    if summary.get("allow_pk_lookup") and summary.get("primary_key_column"):
        caps.append(f"PK ({summary['primary_key_column']})")
    if summary.get("allow_sorting", True):
        caps.append("Sort")
    if summary.get("allow_aggregates"):
        caps.append("Aggregate")
    if str(summary.get("query_mode") or "flexible") == "curated_presets_only":
        caps.append("Curated Presets")
    return {
        "query_url": query_url,
        "schema_url": schema_url,
        "curl": curl,
        "python": py_code,
        "capabilities": " · ".join(caps) if caps else "Query",
    }
