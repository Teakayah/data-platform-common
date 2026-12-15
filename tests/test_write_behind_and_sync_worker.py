"""Tests for multi-replica WriteBehindStore, RO DuckDB, PlatformSyncWorker, DLQ, and Databricks sink."""

from __future__ import annotations

from pathlib import Path

import pytest

from platform_core.db import ReadOnlyDuckDBManager, build_snapshot_db
from platform_core.outbox import SnapshotOutOfDate, WriteBehindStore
from platform_core.preferences import THEME_PREFERENCES_TABLE, ThemePreferenceStore
from platform_core.redis_client import InMemoryRedisClient
from platform_core.sync_worker import (
    DatabricksSQLWarehouseSink,
    InMemoryWarehouseSink,
    PlatformSyncWorker,
    validate_identifier,
)


def test_theme_preferences_survive_snapshot_rehydration_and_isolate_users(tmp_path: Path) -> None:
    redis = InMemoryRedisClient()
    snapshot = ReadOnlyDuckDBManager()
    alice = ThemePreferenceStore(WriteBehindStore(redis), snapshot, principal_id="tenant:alice")
    assert alice.load() is None
    alice.save("dark")
    bob = ThemePreferenceStore(WriteBehindStore(redis), snapshot, principal_id="tenant:bob")
    assert bob.load() is None
    bob.save("light")
    assert alice.load() == "dark"

    worker = PlatformSyncWorker(redis_client=redis, sink=InMemoryWarehouseSink())
    assert worker.drain_once().acked == 2
    rebuilt = worker.rebuild_ro_snapshot(tmp_path / "preferences.duckdb", [THEME_PREFERENCES_TABLE])
    assert rebuilt.pruned_counts == {THEME_PREFERENCES_TABLE: 2}
    with pytest.raises(SnapshotOutOfDate):
        alice.load()
    snapshot.swap_snapshot(rebuilt.snapshot_path)
    try:
        assert alice.load() == "dark"
        assert bob.load() == "light"
    finally:
        snapshot.close()


def test_multi_replica_write_behind_sync_dlq_and_ro_snapshot_rebuild(tmp_path: Path) -> None:
    redis_client = InMemoryRedisClient()
    snapshot_path = tmp_path / "catalog.duckdb"

    initial_rows = [
        {"id": "t1", "name": "Orders", "owner": "finance"},
        {"id": "t2", "name": "Patients", "owner": "research"},
    ]
    build_snapshot_db(snapshot_path, {"datasets": initial_rows}, "2026-12-01T10:00:00+00:00")

    # Two independent web replicas open the snapshot read-only
    replica_a_db = ReadOnlyDuckDBManager(snapshot_path)
    replica_b_db = ReadOnlyDuckDBManager(snapshot_path)
    assert replica_a_db.watermark_iso == "2026-12-01T10:00:00+00:00"

    outbox_a = WriteBehindStore(redis_client)
    outbox_b = WriteBehindStore(redis_client)

    # Replica A updates t1, inserts t3, and deletes t2
    outbox_a.write_upsert(
        "datasets",
        "id",
        {"id": "t1", "name": "Orders_V2", "owner": "finance"},
        updated_at="2026-12-01T10:05:00+00:00",
    )
    outbox_a.write_upsert(
        "datasets",
        "id",
        {"id": "t3", "name": "Payroll", "owner": "hr"},
        updated_at="2026-12-01T10:06:00+00:00",
    )
    outbox_a.write_delete(
        "datasets",
        "id",
        "t2",
        updated_at="2026-12-01T10:07:00+00:00",
    )
    assert outbox_a.get_cache_epoch() == 3

    # Replica B immediately reads merged state (overlay wins; tombstone hides t2)
    merged_b = outbox_b.read_merged("datasets", replica_b_db.read_table("datasets"), "id")
    by_id_b = {r["id"]: r for r in merged_b}
    assert set(by_id_b) == {"t1", "t3"}
    assert by_id_b["t1"]["name"] == "Orders_V2"
    assert by_id_b["t3"]["owner"] == "hr"

    # Sync worker drains to warehouse sink (transient failure across batch+isolation first, then succeeds)
    sink = InMemoryWarehouseSink(initial_tables={"datasets": initial_rows}, fail_next_n=2)
    worker = PlatformSyncWorker(redis_client=redis_client, sink=sink, outbox=outbox_a, max_attempts=3)

    r_retry = worker.drain_once()
    assert r_retry.retried == 1
    assert r_retry.acked == 0

    r_ok = worker.drain_once()
    assert r_ok.acked == 3
    assert r_ok.dlq == 0

    # Inject a new write strictly AFTER snapshot watermark, to prove prune_overlay preserves it
    outbox_a.write_upsert(
        "datasets",
        "id",
        {"id": "t4", "name": "PostWatermark", "owner": "it"},
        updated_at="2026-12-01T09:15:00+00:00",
    )

    # Rebuild RO snapshot at 10:10:00 (versioned file avoids same-process DuckDB path cache) and swap both replicas
    snapshot_v2 = tmp_path / "catalog_v2.duckdb"
    rebuild = worker.rebuild_ro_snapshot(
        snapshot_v2,
        ["datasets"],
        duckdb_manager=replica_a_db,
        watermark_iso="2026-12-01T10:10:00+00:00",
    )
    with pytest.raises(SnapshotOutOfDate):
        outbox_b.read_merged("datasets", replica_b_db.read_table("datasets"), "id")
    with pytest.raises(SnapshotOutOfDate):
        outbox_b.read_overlays(["missing", "datasets"], snapshot_generation=0)
    replica_b_db.swap_snapshot(snapshot_v2)

    assert rebuild.table_counts["datasets"] == 2  # t1 and t3
    assert rebuild.pruned_counts["datasets"] == 3  # t1, t2 tombstone, t3 pruned; t4 preserved!
    assert "t4" in redis_client.hgetall("overlay:datasets")
    assert "t1" not in redis_client.hgetall("overlay:datasets")
    assert outbox_b.read_overlays(["missing", "datasets"], snapshot_generation=rebuild.generation) == {
        "missing": {},
        "datasets": {"t4": {"id": "t4", "name": "PostWatermark", "owner": "it"}},
    }

    rows, generation = replica_b_db.read_table_with_generation("datasets")
    final_b = outbox_b.read_merged("datasets", rows, "id", snapshot_generation=generation)
    assert {r["id"] for r in final_b} == {"t1", "t3", "t4"}

    replica_a_db.close()
    replica_b_db.close()

    # Also verify single-manager same-path os.replace reload works cleanly
    same_path = tmp_path / "same.duckdb"
    build_snapshot_db(same_path, {"items": [{"id": "a"}]}, "2026-12-01T10:00:00+00:00")
    mgr = ReadOnlyDuckDBManager(same_path)
    assert mgr.read_table("items") == [{"id": "a"}]
    with mgr.snapshot_read() as previous_version:
        assert mgr.table_columns("items") == {"id"}
        assert mgr.table_columns("additional") == set()
    build_snapshot_db(
        same_path, {"items": [{"id": "b", "label": "latest"}], "additional": [{"key": "x"}]},
        "2026-12-01T10:05:00+00:00",
    )
    mgr.swap_snapshot(same_path)
    with mgr.snapshot_read() as current_version:
        assert current_version[0] == previous_version[0]
        assert current_version != previous_version
        assert mgr.table_columns("items") == {"id", "label"}
        assert mgr.table_columns("additional") == {"key"}
        assert mgr.read_table("items") == [{"id": "b", "label": "latest"}]
    assert mgr.watermark_iso == "2026-12-01T10:05:00+00:00"
    mgr.close()
    assert mgr.table_columns("items") == set()


def test_sync_worker_moves_poison_row_to_dlq() -> None:
    redis_client = InMemoryRedisClient()
    outbox = WriteBehindStore(redis_client)
    sink = InMemoryWarehouseSink(fail_pks={"poison-1"})
    worker = PlatformSyncWorker(redis_client=redis_client, sink=sink, outbox=outbox, max_attempts=2)

    outbox.write_upsert("datasets", "id", {"id": "good-1", "name": "Valid"})
    outbox.write_upsert("datasets", "id", {"id": "poison-1", "name": "Broken"})

    res1 = worker.drain_once()
    assert res1.acked == 1
    assert res1.retried == 1
    assert res1.dlq == 0

    res2 = worker.drain_once()
    assert res2.dlq == 1
    assert len(worker.inspect_dlq()) == 1
    assert worker.inspect_dlq()[0]["pk_value"] == "poison-1"
    assert sink.tables["datasets"]["good-1"]["name"] == "Valid"


def test_snapshot_pruning_preserves_concurrent_updates_and_pending_revocations(tmp_path):
    redis_client = InMemoryRedisClient()
    outbox = WriteBehindStore(redis_client)

    class ConcurrentWriteSink(InMemoryWarehouseSink):
        def fetch_table_rows(self, table):
            rows = super().fetch_table_rows(table)
            outbox.write_upsert("grants", "id", {"id": "scope-a", "active": False})
            return rows

    sink = ConcurrentWriteSink()
    worker = PlatformSyncWorker(redis_client=redis_client, sink=sink, outbox=outbox)
    outbox.write_upsert("grants", "id", {"id": "scope-a", "active": True})
    assert worker.drain_once().acked == 1
    result = worker.rebuild_ro_snapshot(tmp_path / "grants.duckdb", ["grants"])
    assert result.pruned_counts == {"grants": 0}
    with_snapshot = ReadOnlyDuckDBManager(result.snapshot_path)
    try:
        rows, generation = with_snapshot.read_table_with_generation("grants")
        assert outbox.read_merged(
            "grants", rows, "id", snapshot_generation=generation,
        ) == [{"id": "scope-a", "active": False}]
    finally:
        with_snapshot.close()


def test_invalid_entry_does_not_block_the_consumer_group():
    redis_client = InMemoryRedisClient()
    outbox = WriteBehindStore(redis_client)
    worker = PlatformSyncWorker(redis_client=redis_client, sink=InMemoryWarehouseSink(), outbox=outbox)
    redis_client.xadd("stream:pending_sync", {"payload_json": "invalid"})
    outbox.write_upsert("datasets", "id", {"id": "valid", "name": "Current"})
    result = worker.drain_once()
    assert (result.acked, result.dlq) == (1, 1)
    assert worker.inspect_dlq()[0]["error"] == "InvalidOutboxEntry"


def test_databricks_sink_identifier_whitelist_and_parameterized_sql() -> None:
    sink = DatabricksSQLWarehouseSink(catalog="main_cat", schema="gov_schema")
    sql, params = sink.build_merge_sql(
        "table_meta",
        "id",
        {"id": "1", "desc": "DROP TABLE x; --"},
    )
    assert "MERGE INTO `main_cat`.`gov_schema`.`table_meta`" in sql
    assert "DROP TABLE" not in sql  # Values stay strictly parameterized
    assert params == ["1", "DROP TABLE x; --"]

    del_sql, del_params = sink.build_delete_sql("table_meta", "id", "1; DELETE")
    assert del_sql == "DELETE FROM `main_cat`.`gov_schema`.`table_meta` WHERE `id` = ?"
    assert del_params == ["1; DELETE"]

    for bad_ident in ("users; DROP TABLE x", "123bad", "col`name", ""):
        with pytest.raises(ValueError, match="Unsafe SQL"):
            validate_identifier(bad_ident)
        with pytest.raises(ValueError, match="Unsafe SQL"):
            sink.build_delete_sql(bad_ident, "id", "1")
