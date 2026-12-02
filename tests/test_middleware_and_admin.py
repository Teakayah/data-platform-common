"""Tests for SecurityHeadersMiddleware, CORS, CorrelationID, IdempotencyGuard, and AdminAuditStore."""

from __future__ import annotations

import asyncio

import pytest
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from platform_core.admin import (
    AdminAuditStore,
    AuditEvent,
    IdempotencyGuard,
    ServiceStatus,
    idempotency_dependency,
    require_target_environment,
    sanitize_audit_details,
    validate_target_environment,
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
    cleaned = sanitize_audit_details({"auth": "Bearer abc.def.ghi", "ok": 42, "items": [{"token": "x"}]})
    assert cleaned == {"auth": "[REDACTED]", "ok": 42, "items": [{"token": "[REDACTED]"}]}
    assert sanitize_audit_details(None) == {}
    st_model = ServiceStatus(service="data-portal", environment="staging")
    assert st_model.status == "healthy"


def test_validate_target_environment_required_missing_and_optional(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ENVIRONMENT", "production")

    with pytest.raises(HTTPException) as exc_none:
        validate_target_environment(None, required=True)
    assert exc_none.value.status_code == 409

    with pytest.raises(HTTPException) as exc_blank:
        validate_target_environment("   ", required=True)
    assert exc_blank.value.status_code == 409

    assert validate_target_environment(None, required=False) == "production"
    assert validate_target_environment("PRODUCTION", required=True) == "production"


def test_idempotency_guard_execute_cas_and_audit_filtering(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ENVIRONMENT", "staging")
    redis_client = InMemoryRedisClient()

    with pytest.raises(ValueError, match="positive"):
        IdempotencyGuard(redis_client, ttl_seconds=0)

    guard = IdempotencyGuard(redis_client)
    assert guard.check(actor="a", action="act", idempotency_key=None, payload={}) is None
    guard.record(
        actor="a", action="act", idempotency_key=None, payload={}, status_code=200, body={}
    )

    calls = {"n": 0}

    def op() -> tuple[int, dict[str, int]]:
        calls["n"] += 1
        return 201, {"created": calls["n"]}

    # Without Idempotency-Key, execute runs directly without caching
    direct = guard.execute(op, actor="alice", action="create", idempotency_key=None, payload={"v": 1})
    assert direct == {"status_code": 201, "body": {"created": 1}}
    assert calls["n"] == 1

    # With Idempotency-Key, execute reserves via NX + finalizes via compare_and_set
    first = guard.execute(op, actor="alice", action="create", idempotency_key="k-1", payload={"v": 1})
    assert first == {"status_code": 201, "body": {"created": 2}}
    replay = guard.execute(op, actor="alice", action="create", idempotency_key="k-1", payload={"v": 1})
    assert replay == first
    assert calls["n"] == 2

    # Payload mismatch on replay raises 409
    with pytest.raises(HTTPException) as exc_mismatch:
        guard.execute(op, actor="alice", action="create", idempotency_key="k-1", payload={"v": 2})
    assert exc_mismatch.value.status_code == 409

    # Pending reservation raises 409 "already in progress"
    pending_key = guard._redis_key("alice", "create", "k-pending")
    redis_client.set(
        pending_key,
        f'{{"payload_hash": "{guard.compute_payload_hash({"v": 3})}", "pending": "abc"}}',
        ex=60,
    )
    with pytest.raises(HTTPException) as exc_pending:
        guard.execute(op, actor="alice", action="create", idempotency_key="k-pending", payload={"v": 3})
    assert exc_pending.value.status_code == 409

    # Reservation changed between NX failure and check() -> 409
    monkeypatch.setattr(redis_client, "set", lambda *_a, **_kw: None)
    with pytest.raises(HTTPException) as exc_changed:
        guard.execute(op, actor="alice", action="create", idempotency_key="k-gone", payload={"v": 4})
    assert exc_changed.value.status_code == 409
    monkeypatch.undo()

    # Reservation expired before compare_and_set -> 409
    monkeypatch.setattr(redis_client, "compare_and_set", lambda *_a, **_kw: False)
    with pytest.raises(HTTPException) as exc_cas:
        guard.execute(op, actor="alice", action="create", idempotency_key="k-cas-fail", payload={"v": 5})
    assert exc_cas.value.status_code == 409
    monkeypatch.undo()

    # idempotency_dependency + AdminAuditStore list_events filters
    app = FastAPI()

    @app.post("/dep")
    def dep_route(
        request: Request,
        key: str | None = Depends(idempotency_dependency(guard, action="dep_action")),
    ) -> dict[str, str | None]:
        return {
            "key": key,
            "action": request.state.idempotency_action,
            "same_guard": str(request.state.idempotency_guard is guard),
        }

    client = TestClient(app)
    resp = client.post("/dep", headers={"Idempotency-Key": "dep-1"})
    assert resp.status_code == 200
    assert resp.json() == {"key": "dep-1", "action": "dep_action", "same_guard": "True"}

    outbox = WriteBehindStore(redis_client)
    audit_store = AdminAuditStore(outbox)
    audit_store.record_event(
        AuditEvent(
            correlation_id="c1",
            service="svc",
            actor_email="a@example.com",
            actor_role="admin",
            action="act1",
            resource="r1",
        )
    )
    audit_store.record_event(
        AuditEvent(
            correlation_id="c2",
            service="svc",
            actor_email="b@example.com",
            actor_role="admin",
            action="act2",
            resource="r2",
        )
    )
    assert len(audit_store.list_events(correlation_id="c1")) == 1
    assert len(audit_store.list_events(actor="b@example.com")) == 1
    assert len(audit_store.list_events(action="act2")) == 1
