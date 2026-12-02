"""Exercise the shared storage protocol against a disposable AOF Redis process."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi import HTTPException

from platform_core.admin import IdempotencyGuard
from platform_core.db import ReadOnlyDuckDBManager
from platform_core.outbox import SnapshotOutOfDate, WriteBehindStore
from platform_core.redis_client import LiveRedisClient, RedisError
from platform_core.sync_worker import InMemoryWarehouseSink, PlatformSyncWorker


@contextmanager
def redis_process(executable: str, directory: Path):
    socket = directory / "redis.sock"
    with subprocess.Popen(
        [
            executable, "--port", "0", "--unixsocket", str(socket), "--unixsocketperm", "700",
            "--dir", str(directory), "--appendonly", "yes", "--appendfsync", "always",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.STDOUT,
    ) as process:
        try:
            client = LiveRedisClient(f"unix://{socket}")
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and process.poll() is None:
                try:
                    if client.ping():
                        break
                except RedisError:
                    time.sleep(0.05)
            else:
                pytest.fail("The disposable Redis server did not start.")
            yield client
        finally:
            client.raw_client.close()
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=5)


def test_live_redis_restart_and_safe_snapshot_rehydration():
    executable = os.getenv("REDIS_SERVER_BIN") or shutil.which("redis-server")
    if not executable:
        pytest.skip("Set REDIS_SERVER_BIN to verify Redis AOF restart behavior.")

    with tempfile.TemporaryDirectory(prefix="platform-redis-", dir="/tmp") as name:
        directory = Path(name)
        warehouse = InMemoryWarehouseSink()
        with redis_process(executable, directory) as redis:
            outbox = WriteBehindStore(redis)
            request = {"actor": "tenant:operator", "action": "sync", "idempotency_key": "one", "payload": {}}

            def handle_sync():
                with pytest.raises(HTTPException, match="already in progress"):
                    IdempotencyGuard(redis).execute(lambda: pytest.fail("Duplicate operation ran"), **request)
                return 202, {"accepted": True}

            assert IdempotencyGuard(redis).execute(handle_sync, **request) == {"status_code": 202, "body": {"accepted": True}}
            outbox.write_upsert("grants", "id", {"id": "retired", "active": True})
            worker = PlatformSyncWorker(redis_client=redis, sink=warehouse)
            assert worker.drain_once().acked == 1
            first = worker.rebuild_ro_snapshot(directory / "first.duckdb", ["grants"])
            outbox.write_delete("grants", "id", "retired", updated_at="2000-01-01T00:00:00+00:00")

        with redis_process(executable, directory) as redis:
            outbox = WriteBehindStore(redis)
            response = IdempotencyGuard(redis).execute(lambda: pytest.fail("Completed operation ran again"), **request)
            assert response == {"status_code": 202, "body": {"accepted": True}}
            worker = PlatformSyncWorker(redis_client=redis, sink=warehouse)
            assert outbox.read_merged("grants", [{"id": "retired"}], "id", snapshot_generation=first.generation) == []
            pending = worker.rebuild_ro_snapshot(directory / "pending.duckdb", ["grants"])
            assert pending.pruned_counts == {"grants": 0}
            assert worker.drain_once().acked == 1
            committed = worker.rebuild_ro_snapshot(directory / "committed.duckdb", ["grants"])
            assert committed.pruned_counts == {"grants": 1}
            with pytest.raises(SnapshotOutOfDate):
                outbox.read_merged("grants", [{"id": "retired"}], "id", snapshot_generation=first.generation)
            db = ReadOnlyDuckDBManager(committed.snapshot_path)
            try:
                rows, generation = db.read_table_with_generation("grants")
                assert outbox.read_merged("grants", rows, "id", snapshot_generation=generation) == []
            finally:
                db.close()
