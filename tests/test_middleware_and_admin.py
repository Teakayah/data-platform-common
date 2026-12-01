"""Tests for SecurityHeadersMiddleware, CORS, CorrelationID, IdempotencyGuard, and AdminAuditStore."""

from __future__ import annotations

import asyncio

import pytest
from fastapi import Depends, FastAPI, Request
from fastapi.testclient import TestClient

from platform_core.admin import (
    AdminAuditStore,
    AuditEvent,
    IdempotencyGuard,
    ServiceStatus,
    require_target_environment,
    sanitize_audit_details,
)
from platform_core.http_client import CORRELATION_HEADER, correlation_id_var, create_async_client
from platform_core.middleware import (
    CorrelationIDMiddleware,
    SecurityHeadersMiddleware,
    build_cors_origins,
)
from platform_core.outbox import WriteBehindStore
from platform_core.redis_client import InMemoryRedisClient


def test_security_headers_cors_and_correlation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ENVIRONMENT", "development")
    assert len(build_cors_origins()) > 0

    monkeypatch.setenv("ENVIRONMENT", "production")
    assert build_cors_origins() == []

    app = FastAPI()
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(CorrelationIDMiddleware)

    @app.get("/ping")
    def ping(request: Request) -> dict[str, str]:
        return {
            "cid": request.state.correlation_id,
            "ctx": correlation_id_var.get() or "",
        }

    client = TestClient(app)
    resp = client.get("/ping", headers={CORRELATION_HEADER: "corr-12345"})
    assert resp.status_code == 200
    assert resp.json() == {"cid": "corr-12345", "ctx": "corr-12345"}
    assert resp.headers[CORRELATION_HEADER] == "corr-12345"
    assert resp.headers["X-Content-Type-Options"] == "nosniff"
    assert resp.headers["X-Frame-Options"] == "DENY"
    assert resp.headers["Cache-Control"] == "no-store"
    assert "frame-ancestors 'none'" in resp.headers["Content-Security-Policy"]
    assert "max-age=31536000" in resp.headers["Strict-Transport-Security"]


def test_http_client_forwards_correlation_id() -> None:
    async def _run() -> None:
        app = FastAPI()
        app.add_middleware(CorrelationIDMiddleware)

        @app.get("/echo")
        def echo(request: Request) -> dict[str, str]:
            return {"cid": request.state.correlation_id}

        token = correlation_id_var.set("outbound-cid-99")
        try:
            async with create_async_client(base_url="http://test.local", asgi_app=app) as http:
                resp = await http.get("/echo")
                assert resp.status_code == 200
                assert resp.json()["cid"] == "outbound-cid-99"
        finally:
            correlation_id_var.reset(token)

    asyncio.run(_run())


def test_target_environment_and_idempotency_and_audit_store(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ENVIRONMENT", "staging")
    redis_client = InMemoryRedisClient()
    guard = IdempotencyGuard(redis_client)
    outbox = WriteBehindStore(redis_client)
    audit_store = AdminAuditStore(outbox)

    app = FastAPI()
    executions = {"count": 0}

    @app.post("/admin/sync")
    def trigger_sync(
        payload: dict,
        request: Request,
        _env: str = Depends(require_target_environment(required=True)),
    ) -> dict:
        idem_key = request.headers.get("Idempotency-Key")
        cached = guard.check(
            actor="ops@example.com",
            action="trigger_sync",
            idempotency_key=idem_key,
            payload=payload,
        )
        if cached is not None:
            return cached["body"]

        executions["count"] += 1
        body = {"ok": True, "executions": executions["count"]}
        guard.record(
            actor="ops@example.com",
            action="trigger_sync",
            idempotency_key=idem_key,
            payload=payload,
            status_code=200,
            body=body,
        )
        audit_store.record_event(
            AuditEvent(
                service="data-dictionary",
                actor_email="ops@example.com",
                actor_role="service_operator",
                action="trigger_sync",
                resource="sync-worker",
                details={
                    "target": "staging",
                    "access_token": "eyJhbGciOiJIUzI1NiJ9.aaa.bbb",
                    "nested": {"client_secret": "super-secret", "row_values": [{"ssn": "123"}]},
                },
            )
        )
        return body

    client = TestClient(app)

    # Wrong environment -> 409 Conflict
    r_mismatch = client.post(
        "/admin/sync",
        json={"table": "orders"},
        headers={"X-Target-Environment": "production"},
    )
    assert r_mismatch.status_code == 409

    # First idempotent call executes once
    r1 = client.post(
        "/admin/sync",
        json={"table": "orders"},
        headers={"X-Target-Environment": "staging", "Idempotency-Key": "idem-1"},
    )
    assert r1.status_code == 200
    assert r1.json() == {"ok": True, "executions": 1}

    # Replay with identical payload returns cached result without re-executing
    r2 = client.post(
        "/admin/sync",
        json={"table": "orders"},
        headers={"X-Target-Environment": "staging", "Idempotency-Key": "idem-1"},
    )
    assert r2.status_code == 200
    assert r2.json() == {"ok": True, "executions": 1}
    assert executions["count"] == 1

    # Reuse Idempotency-Key with different payload -> 409 Conflict
    r3 = client.post(
        "/admin/sync",
        json={"table": "customers"},
        headers={"X-Target-Environment": "staging", "Idempotency-Key": "idem-1"},
    )
    assert r3.status_code == 409

    # Audit store wrote via WriteBehindStore overlay + stream:pending_sync and sanitized secrets
    assert redis_client.xlen("stream:pending_sync") == 1
    events = audit_store.list_events(action="trigger_sync")
    assert len(events) == 1
    assert events[0].details["target"] == "staging"
    assert events[0].details["access_token"] == "[REDACTED]"
    assert events[0].details["nested"]["client_secret"] == "[REDACTED]"
    assert events[0].details["nested"]["row_values"] == "[REDACTED]"

    # Direct sanitizer & ServiceStatus smoke
    cleaned = sanitize_audit_details({"auth": "Bearer abc.def.ghi", "ok": 42})
    assert cleaned == {"auth": "[REDACTED]", "ok": 42}
    st_model = ServiceStatus(service="data-portal", environment="staging")
    assert st_model.status == "healthy"
