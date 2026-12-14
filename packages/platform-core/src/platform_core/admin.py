"""Admin API helpers: X-Target-Environment guard, Redis IdempotencyGuard, Status/Audit models, and Audit Store."""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from typing import Any, Awaitable, Callable, Mapping

from fastapi import Header, HTTPException, Request, status
from pydantic import BaseModel, Field

from platform_core.config import get_environment
from platform_core.db import ReadOnlyDuckDBManager
from platform_core.http_client import correlation_id_var
from platform_core.outbox import WriteBehindStore, utc_now_iso
from platform_core.redis_client import RedisClient

TARGET_ENVIRONMENT_HEADER = "X-Target-Environment"
IDEMPOTENCY_KEY_HEADER = "Idempotency-Key"
AUDIT_TABLE_NAME = "admin_audit_events"

_SENSITIVE_KEY_TOKENS = (
    "token",
    "secret",
    "password",
    "passwd",
    "credential",
    "authorization",
    "api_key",
    "apikey",
    "private_key",
    "client_secret",
    "cookie",
    "row_value",
    "row_values",
    "sample_row",
    "sample_rows",
    "rows",
)
_JWT_RE = re.compile(r"^eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$")
_BEARER_RE = re.compile(r"^Bearer\s+\S+", re.IGNORECASE)


class ServiceStatus(BaseModel):
    """Standardized platform service status contract for Admin Console."""

    service: str
    environment: str
    version: str = "1.0.0"
    git_sha: str = "unknown"
    status: str = "healthy"  # healthy | degraded | unavailable
    checked_at: str = Field(default_factory=utc_now_iso)
    last_successful_sync_at: str | None = None
    last_failure: str | None = None
    metrics: dict[str, Any] = Field(default_factory=dict)
    diagnostics_url: str = "/health/ready"


class AuditEvent(BaseModel):
    """Standardized platform audit event contract."""

    event_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    correlation_id: str = Field(
        default_factory=lambda: correlation_id_var.get() or str(uuid.uuid4())
    )
    service: str
    environment: str = Field(default_factory=get_environment)
    actor_email: str
    actor_role: str
    action: str
    resource: str
    outcome: str = "success"
    created_at: str = Field(default_factory=utc_now_iso)
    details: dict[str, Any] = Field(default_factory=dict)


def _is_sensitive_key(key: str) -> bool:
    lowered = key.strip().lower()
    return any(tok in lowered for tok in _SENSITIVE_KEY_TOKENS)


def _sanitize_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return sanitize_audit_details(value)
    if isinstance(value, list):
        return [_sanitize_value(item) for item in value]
    if isinstance(value, str):
        stripped = value.strip()
        if _JWT_RE.match(stripped) or _BEARER_RE.match(stripped):
            return "[REDACTED]"
    return value


def sanitize_audit_details(details: Mapping[str, Any] | None) -> dict[str, Any]:
    """Recursively strip or redact tokens, secrets, passwords, credentials, and row values."""
    if not details:
        return {}
    sanitized: dict[str, Any] = {}
    for raw_key, value in details.items():
        key = str(raw_key)
        if _is_sensitive_key(key):
            sanitized[key] = "[REDACTED]"
        else:
            sanitized[key] = _sanitize_value(value)
    return sanitized


def validate_target_environment(
    target_env: str | None,
    *,
    expected_env: str | None = None,
    required: bool = False,
) -> str:
    """Reject ``X-Target-Environment`` mismatch with ``HTTP 409 Conflict``."""
    actual_env = (expected_env or get_environment()).strip().lower()
    if target_env is None or not target_env.strip():
        if required:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Missing required {TARGET_ENVIRONMENT_HEADER} header (expected '{actual_env}').",
            )
        return actual_env
    normalized_target = target_env.strip().lower()
    if normalized_target != actual_env:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Target environment mismatch: header '{normalized_target}' "
                f"does not match service environment '{actual_env}'."
            ),
        )
    return actual_env


def require_target_environment(
    *,
    required: bool = False,
    expected_env: str | None = None,
) -> Callable[..., str]:
    """FastAPI dependency enforcing ``X-Target-Environment`` matching."""

    def _dependency(
        x_target_environment: str | None = Header(default=None, alias=TARGET_ENVIRONMENT_HEADER),
    ) -> str:
        return validate_target_environment(
            x_target_environment,
            expected_env=expected_env,
            required=required,
        )

    return _dependency


class IdempotencyGuard:
    """Redis-backed ``Idempotency-Key`` deduplication with payload-hash ``409 Conflict`` detection."""

    def __init__(
        self,
        redis_client: RedisClient,
        *,
        ttl_seconds: int = 86400,
        key_prefix: str = "platform:idemp",
    ) -> None:
        if ttl_seconds < 1:
            raise ValueError("Idempotency TTL must be positive.")
        self.redis = redis_client
        self.ttl_seconds = ttl_seconds
        self.key_prefix = key_prefix

    @staticmethod
    def compute_payload_hash(payload: Any) -> str:
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def _redis_key(self, actor: str, action: str, idempotency_key: str) -> str:
        digest = hashlib.sha256(
            f"{actor}|{action}|{idempotency_key}".encode("utf-8")
        ).hexdigest()
        return f"{self.key_prefix}:{digest}"

    def execute(
        self,
        operation: Callable[[], tuple[int, Any]],
        *,
        actor: str,
        action: str,
        idempotency_key: str | None,
        payload: Any,
    ) -> dict[str, Any]:
        """Reserve a request before execution and replay the response across replicas."""
        if not idempotency_key:
            code, body = operation()
            return {"status_code": code, "body": body}

        key = self._redis_key(actor, action, idempotency_key)
        payload_hash = self.compute_payload_hash(payload)
        reservation = json.dumps({"payload_hash": payload_hash, "pending": uuid.uuid4().hex})
        if not self.redis.set(key, reservation, nx=True, ex=self.ttl_seconds):
            cached = self.check(actor=actor, action=action, idempotency_key=idempotency_key, payload=payload)
            if cached is None:
                raise HTTPException(status_code=409, detail="Idempotency reservation changed. Retry the request.")
            return cached

        code, body = operation()
        response = {"status_code": code, "body": body}
        completed = json.dumps({"payload_hash": payload_hash, **response}, default=str)
        if not self.redis.compare_and_set(key, reservation, completed, ttl_seconds=self.ttl_seconds):
            raise HTTPException(status_code=409, detail="Idempotency reservation expired before the response was saved.")
        return response

    async def execute_async(
        self,
        operation: Callable[[], Awaitable[tuple[int, Any]]],
        *,
        actor: str,
        action: str,
        idempotency_key: str | None,
        payload: Any,
        release_on_error: bool = True,
    ) -> dict[str, Any]:
        """Async counterpart to ``execute`` with atomic NX reservation and CAS completion."""
        if not idempotency_key:
            code, body = await operation()
            return {"status_code": int(code), "body": body, "replayed": False}

        key = self._redis_key(actor, action, idempotency_key)
        payload_hash = self.compute_payload_hash(payload)
        reservation = json.dumps({"payload_hash": payload_hash, "pending": uuid.uuid4().hex})
        if not self.redis.set(key, reservation, nx=True, ex=self.ttl_seconds):
            cached = self.check(actor=actor, action=action, idempotency_key=idempotency_key, payload=payload)
            if cached is None:
                raise HTTPException(status_code=409, detail="Idempotency reservation changed. Retry the request.")
            return {**cached, "replayed": True}

        try:
            code, body = await operation()
        except Exception:
            if release_on_error:
                self.redis.execute_if_value(key, reservation, lambda pipe: pipe.delete(key))
            raise

        response = {"status_code": int(code), "body": body}
        completed = json.dumps({"payload_hash": payload_hash, **response}, default=str)
        if not self.redis.compare_and_set(key, reservation, completed, ttl_seconds=self.ttl_seconds):
            raise HTTPException(status_code=409, detail="Idempotency reservation expired before the response was saved.")
        return {**response, "replayed": False}

    def check(
        self,
        *,
        actor: str,
        action: str,
        idempotency_key: str | None,
        payload: Any,
    ) -> dict[str, Any] | None:
        """Return cached result if key+actor+action+payload match; raise 409 on payload mismatch."""
        if not idempotency_key:
            return None
        raw = self.redis.get(self._redis_key(actor, action, idempotency_key))
        if not raw:
            return None
        record = json.loads(raw)
        incoming_hash = self.compute_payload_hash(payload)
        if record.get("payload_hash") != incoming_hash:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Idempotency-Key reuse with different request payload.",
            )
        if record.get("pending"):
            raise HTTPException(status_code=409, detail="A request with this Idempotency-Key is already in progress.")
        return {
            "status_code": int(record.get("status_code", 200)),
            "body": record.get("body"),
        }

    def record(
        self,
        *,
        actor: str,
        action: str,
        idempotency_key: str | None,
        payload: Any,
        status_code: int,
        body: Any,
    ) -> None:
        """Persist a response for existing check/record callers. New mutations use execute."""
        if not idempotency_key:
            return
        entry = {
            "payload_hash": self.compute_payload_hash(payload),
            "status_code": int(status_code),
            "body": body,
            "recorded_at": utc_now_iso(),
        }
        self.redis.set(
            self._redis_key(actor, action, idempotency_key),
            json.dumps(entry, default=str),
            ex=self.ttl_seconds,
        )


def idempotency_dependency(
    guard: IdempotencyGuard,
    *,
    action: str,
) -> Callable[..., str | None]:
    """FastAPI dependency exposing ``Idempotency-Key`` header validation."""

    def _dependency(
        request: Request,
        idempotency_key: str | None = Header(default=None, alias=IDEMPOTENCY_KEY_HEADER),
    ) -> str | None:
        request.state.idempotency_guard = guard
        request.state.idempotency_action = action
        return idempotency_key

    return _dependency


class AdminAuditStore:
    """Stores sanitized admin audit events via ``WriteBehindStore`` overlay + ``stream:pending_sync``."""

    def __init__(
        self,
        outbox: WriteBehindStore,
        *,
        db_manager: ReadOnlyDuckDBManager | None = None,
        table_name: str = AUDIT_TABLE_NAME,
    ) -> None:
        self.outbox = outbox
        self.db_manager = db_manager
        self.table_name = table_name

    def record_event(self, event: AuditEvent) -> AuditEvent:
        """Sanitize ``details`` and write event atomically to Redis overlay + ``stream:pending_sync``."""
        clean_details = sanitize_audit_details(event.details)
        sanitized_event = event.model_copy(update={"details": clean_details})
        row = {
            "event_id": sanitized_event.event_id,
            "correlation_id": sanitized_event.correlation_id,
            "service": sanitized_event.service,
            "environment": sanitized_event.environment,
            "actor_email": sanitized_event.actor_email,
            "actor_role": sanitized_event.actor_role,
            "action": sanitized_event.action,
            "resource": sanitized_event.resource,
            "outcome": sanitized_event.outcome,
            "created_at": sanitized_event.created_at,
            "details_json": json.dumps(clean_details, sort_keys=True),
        }
        self.outbox.write_upsert(
            self.table_name,
            "event_id",
            row,
            updated_at=sanitized_event.created_at,
            actor=sanitized_event.actor_email,
            correlation_id=sanitized_event.correlation_id,
        )
        return sanitized_event

    def list_events(
        self,
        *,
        correlation_id: str | None = None,
        actor: str | None = None,
        action: str | None = None,
        limit: int = 50,
    ) -> list[AuditEvent]:
        """Return newest-first merged audit events (RO DuckDB baseline + Redis overlay)."""
        base_rows, generation = (
            self.db_manager.read_table_with_generation(self.table_name)
            if self.db_manager is not None
            else ([], 0)
        )
        merged = self.outbox.read_merged(self.table_name, base_rows, "event_id", snapshot_generation=generation)

        events: list[AuditEvent] = []
        for row in merged:
            if correlation_id and row.get("correlation_id") != correlation_id:
                continue
            if actor and row.get("actor_email") != actor:
                continue
            if action and row.get("action") != action:
                continue
            raw_details = row.get("details_json")
            if isinstance(raw_details, str):
                details = json.loads(raw_details) if raw_details else {}
            elif isinstance(row.get("details"), dict):
                details = row["details"]
            else:
                details = {}
            events.append(
                AuditEvent(
                    event_id=str(row["event_id"]),
                    correlation_id=str(row.get("correlation_id") or ""),
                    service=str(row.get("service") or ""),
                    environment=str(row.get("environment") or ""),
                    actor_email=str(row.get("actor_email") or ""),
                    actor_role=str(row.get("actor_role") or ""),
                    action=str(row.get("action") or ""),
                    resource=str(row.get("resource") or ""),
                    outcome=str(row.get("outcome") or "success"),
                    created_at=str(row.get("created_at") or ""),
                    details=sanitize_audit_details(details),
                )
            )

        events.sort(key=lambda e: e.created_at, reverse=True)
        capped = min(max(int(limit), 1), 200)
        return events[:capped]


_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def sanitize_csv_cell(value: Any) -> Any:
    """Neutralize spreadsheet formula injection when exporting arbitrary text to CSV."""
    if value is None or not isinstance(value, str):
        return value
    stripped = value.lstrip(" \t\r\n")
    if value.startswith(_CSV_FORMULA_PREFIXES) or stripped.startswith(_CSV_FORMULA_PREFIXES):
        return f"'{value}"
    return value


__all__ = [
    "AUDIT_TABLE_NAME",
    "AdminAuditStore",
    "AuditEvent",
    "IDEMPOTENCY_KEY_HEADER",
    "IdempotencyGuard",
    "ServiceStatus",
    "TARGET_ENVIRONMENT_HEADER",
    "idempotency_dependency",
    "require_target_environment",
    "sanitize_audit_details",
    "sanitize_csv_cell",
    "validate_target_environment",
]
