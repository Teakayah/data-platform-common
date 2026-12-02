"""Durable Streamlit theme preferences keyed by the authenticated principal."""

from __future__ import annotations

from platform_core.db import ReadOnlyDuckDBManager
from platform_core.outbox import WriteBehindStore

THEME_PREFERENCES_TABLE = "ui_theme_preferences"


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
        if mode not in {"system", "light", "dark"}:
            raise ValueError("Invalid theme mode.")
        self.outbox.write_upsert(THEME_PREFERENCES_TABLE, "id", {"id": self.principal_id, "theme_mode": mode})
