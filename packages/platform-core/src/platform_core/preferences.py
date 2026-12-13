"""Durable Streamlit theme preferences keyed by the authenticated principal."""

from __future__ import annotations

import hashlib
import json
from typing import Protocol

from platform_core.config import get_environment
from platform_core.db import ReadOnlyDuckDBManager
from platform_core.outbox import WriteBehindStore
from platform_core.redis_client import RedisClient, RedisError

THEME_PREFERENCES_TABLE = "ui_theme_preferences"
_THEME_MODES = frozenset({"system", "light", "dark"})


class ThemePreferences(Protocol):
    def load(self) -> str | None: ...
    def save(self, mode: str) -> None: ...


class SharedThemePreferences:
    """Keep the latest choice in Redis and read an existing app preference until the first shared choice."""

    def __init__(
        self, redis: RedisClient, *, tenant_id: str, principal_id: str,
        demo: bool = False, fallback: ThemePreferences | None = None,
    ) -> None:
        environment = get_environment()
        if not principal_id.strip() or (not demo and not tenant_id.strip()) or (demo and environment != "development"):
            raise ValueError("A stable authenticated theme identity is required.")
        identity = json.dumps([environment, "demo" if demo else tenant_id.strip().lower(), principal_id.strip().lower()])
        self.key = "platform:ui:theme:" + hashlib.sha256(identity.encode()).hexdigest()
        self.redis = redis
        self.fallback = fallback

    def load(self) -> str | None:
        try:
            mode = self.redis.get(self.key)
            if mode in _THEME_MODES:
                return mode
        except RedisError:
            pass
        if self.fallback is None:
            return None
        try:
            return self.fallback.load()
        except RedisError:
            return None

    def save(self, mode: str) -> None:
        if mode not in _THEME_MODES:
            raise ValueError("Invalid theme mode.")
        saved = False
        try:
            self.redis.set(self.key, mode)
            saved = True
        except RedisError:
            pass
        if self.fallback is not None:
            try:
                self.fallback.save(mode)
            except RedisError:
                if not saved:
                    raise


class ThemePreferenceStore:
    def __init__(self, outbox: WriteBehindStore, snapshot: ReadOnlyDuckDBManager, *, principal_id: str) -> None:
        if not principal_id.strip():
            raise ValueError("A stable authenticated principal ID is required.")
        self.outbox = outbox
        self.snapshot = snapshot
        self.principal_id = principal_id

    def load(self) -> str | None:
        base, generation = self.snapshot.read_row_with_generation(THEME_PREFERENCES_TABLE, "id", self.principal_id)
        rows = self.outbox.read_merged(
            THEME_PREFERENCES_TABLE, base, "id", snapshot_generation=generation, pk_value=self.principal_id,
        )
        return str(rows[0]["theme_mode"]) if rows else None

    def save(self, mode: str) -> None:
        if mode not in _THEME_MODES:
            raise ValueError("Invalid theme mode.")
        self.outbox.write_upsert(THEME_PREFERENCES_TABLE, "id", {"id": self.principal_id, "theme_mode": mode})
