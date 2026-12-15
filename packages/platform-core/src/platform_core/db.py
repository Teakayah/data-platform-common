"""Read-only DuckDB snapshot manager and atomic snapshot builder."""

from __future__ import annotations

import os
import re
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence

import duckdb

_IDENT_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")
META_TABLE = "_platform_meta"


def _validate_ident(name: str) -> str:
    if not _IDENT_RE.fullmatch(name or ""):
        raise ValueError(f"Unsafe SQL identifier rejected: {name!r}")
    return name


def _quote_ident(name: str) -> str:
    return f'"{_validate_ident(name)}"'


def _infer_duckdb_type(values: Sequence[Any]) -> str:
    non_null = [v for v in values if v is not None]
    if not non_null:
        return "VARCHAR"
    if all(isinstance(v, bool) for v in non_null):
        return "BOOLEAN"
    if all(isinstance(v, int) and not isinstance(v, bool) for v in non_null):
        return "BIGINT"
    if all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in non_null):
        return "DOUBLE"
    return "VARCHAR"


def build_snapshot_db(
    path: str | Path,
    tables_dict: Mapping[str, Sequence[Mapping[str, Any]]],
    watermark_iso: str,
    *,
    generation: int = 0,
    table_columns: Mapping[str, Mapping[str, str]] | None = None,
) -> Path:
    """Build a fresh DuckDB snapshot atomically via temp file + ``os.replace``."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.parent / f".{target.name}.tmp.{uuid.uuid4().hex}"

    conn = duckdb.connect(str(tmp_path), read_only=False)
    try:
        conn.execute(
            "CREATE TABLE _platform_meta (key VARCHAR PRIMARY KEY, value VARCHAR)"
        )
        conn.execute(
            "INSERT INTO _platform_meta (key, value) VALUES (?, ?)",
            ["watermark_iso", watermark_iso],
        )
        conn.execute("INSERT INTO _platform_meta VALUES (?, ?)", ["generation", str(generation)])

        for table_name, rows in tables_dict.items():
            q_table = _quote_ident(table_name)
            row_list = [dict(r) for r in rows]
            declared = (table_columns or {}).get(table_name, {})
            if not row_list and not declared:
                conn.execute(f"CREATE TABLE {q_table} (id VARCHAR)")
                continue

            # Preserve deterministic column ordering across all rows
            columns = list(declared)
            seen = set(columns)
            for row in row_list:
                for col in row.keys():
                    _validate_ident(col)
                    if col not in seen:
                        seen.add(col)
                        columns.append(col)

            col_defs = []
            for col in columns:
                values = [row.get(col) for row in row_list]
                if any(value is not None for value in values):
                    col_type = _infer_duckdb_type(values)
                else:
                    col_type = declared.get(col, "VARCHAR")
                if col_type not in {"VARCHAR", "BOOLEAN", "BIGINT", "DOUBLE", "INTEGER", "TIMESTAMP"}:
                    raise ValueError("Unsupported DuckDB snapshot column type.")
                col_defs.append(f"{_quote_ident(col)} {col_type}")

            conn.execute(f"CREATE TABLE {q_table} ({', '.join(col_defs)})")
            if not row_list:
                continue
            placeholders = ", ".join(["?"] * len(columns))
            col_list_sql = ", ".join(_quote_ident(c) for c in columns)
            # Names are validated above and every value uses a parameter.
            insert_sql = f"INSERT INTO {q_table} ({col_list_sql}) VALUES ({placeholders})"  # nosec B608
            for row in row_list:
                conn.execute(insert_sql, [row.get(c) for c in columns])
    finally:
        conn.close()

    os.replace(tmp_path, target)
    return target


class ReadOnlyDuckDBManager:
    """Thread-safe read-only DuckDB snapshot manager with atomic snapshot swapping."""

    def __init__(
        self,
        snapshot_path: str | Path | None = None,
        *,
        watermark_iso: str | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._path: Path | None = None
        self._conn: duckdb.DuckDBPyConnection | None = None
        self._watermark_iso: str | None = watermark_iso
        self._generation = 0
        self._revision = 0
        self._table_columns: dict[str, frozenset[str]] = {}
        if snapshot_path is not None:
            self.swap_snapshot(snapshot_path, watermark_iso=watermark_iso)

    @property
    def snapshot_path(self) -> Path | None:
        with self._lock:
            return self._path

    @property
    def watermark_iso(self) -> str | None:
        with self._lock:
            return self._watermark_iso

    @property
    def snapshot_version(self) -> tuple[int, int]:
        """Return the durable generation and process-local connection revision."""
        with self._lock:
            return self._generation, self._revision

    def _read_metadata(self, conn: duckdb.DuckDBPyConnection, key: str) -> str | None:
        try:
            row = conn.execute(
                "SELECT value FROM _platform_meta WHERE key = ?", [key],
            ).fetchone()
            return str(row[0]) if row and row[0] is not None else None
        except duckdb.Error:
            return None

    def swap_snapshot(
        self,
        new_path: str | Path,
        watermark_iso: str | None = None,
    ) -> None:
        """Open ``new_path`` with ``read_only=True`` and atomically replace the active connection."""
        resolved = Path(new_path).resolve()
        with self._lock:
            # A fresh root catalog prevents the global file connection cache from
            # reusing an old inode while another local reader still has it open.
            new_conn = duckdb.connect()
            try:
                escaped_path = str(resolved).replace("'", "''")
                new_conn.execute(f"ATTACH '{escaped_path}' AS platform_snapshot (READ_ONLY)")
                new_conn.execute("USE platform_snapshot")
                detected_watermark = watermark_iso or self._read_metadata(new_conn, "watermark_iso")
                generation = int(self._read_metadata(new_conn, "generation") or 0)
            except Exception:
                new_conn.close()
                raise

            old_conn = self._conn
            self._conn = new_conn
            self._path = resolved
            self._watermark_iso = detected_watermark
            self._generation = generation
            self._revision += 1
            self._table_columns.clear()

            if old_conn is not None:
                old_conn.close()

    def query(
        self,
        sql: str,
        params: Sequence[Any] | None = None,
    ) -> list[tuple[Any, ...]]:
        """Execute a read-only SQL query and return row tuples."""
        with self._lock:
            if self._conn is None:
                raise RuntimeError("No DuckDB snapshot is currently loaded.")
            cursor = self._conn.execute(sql, list(params or ()))
            return cursor.fetchall()

    def query_dicts(
        self,
        sql: str,
        params: Sequence[Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Execute a read-only SQL query and return a list of column-keyed dicts."""
        with self._lock:
            if self._conn is None:
                return []
            cursor = self._conn.execute(sql, list(params or ()))
            cols = [desc[0] for desc in (cursor.description or ())]
            return [dict(zip(cols, row)) for row in cursor.fetchall()]

    def read_table(self, table: str) -> list[dict[str, Any]]:
        """Return all rows of ``table`` as dicts (returns ``[]`` if no snapshot or table missing)."""
        q_table = _quote_ident(table)
        with self._lock:
            if self._conn is None:
                return []
            try:
                # _quote_ident validates the table name.
                return self.query_dicts(f"SELECT * FROM {q_table}")  # nosec B608
            except duckdb.Error:
                return []

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None
                self._path = None
                self._generation = 0
                self._revision += 1
                self._table_columns.clear()

    @contextmanager
    def snapshot_read(self) -> Iterator[tuple[int, int]]:
        """Pin the active connection and its version for a compound read."""
        with self._lock:
            yield self.snapshot_version

    def table_columns(self, table: str) -> frozenset[str]:
        """Return the active snapshot's columns, or an empty set for a missing table."""
        q_table = _quote_ident(table)
        with self._lock:
            if table not in self._table_columns:
                try:
                    rows = self.query_dicts(f"DESCRIBE {q_table}")
                except duckdb.CatalogException:
                    rows = []
                self._table_columns[table] = frozenset(row["column_name"] for row in rows)
            return self._table_columns[table]

    def read_table_with_generation(self, table: str) -> tuple[list[dict[str, Any]], int]:
        """Capture a table and its snapshot generation under the same lock."""
        with self._lock:
            return self.read_table(table), self._generation

    def read_row_with_generation(
        self, table: str, pk_field: str, pk_value: str,
    ) -> tuple[list[dict[str, Any]], int]:
        """Capture rows for a single primary key and their snapshot generation."""
        q_table = _quote_ident(table)
        q_pk = _quote_ident(pk_field)
        with self._lock:
            try:
                # Names are validated above. The primary key value is bound.
                return self.query_dicts(f"SELECT * FROM {q_table} WHERE {q_pk} = ?", [pk_value]), self._generation  # nosec B608
            except duckdb.CatalogException:
                return [], self._generation
            except duckdb.BinderException:
                # Older snapshots give empty tables a placeholder id column.
                if self.query(f"SELECT 1 FROM {q_table} LIMIT 1"):  # nosec B608
                    raise
                return [], self._generation


__all__ = [
    "META_TABLE",
    "ReadOnlyDuckDBManager",
    "build_snapshot_db",
]
