"""Regression tests for automatic corpus scans and guarded SQLite maintenance."""

from __future__ import annotations

import asyncio
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

import lantern_kb as kb


class AutomaticMaintenanceTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.original_database = kb.DATABASE_FILE
        self.original_docs_dir = kb.DOCS_DIR
        kb.DATABASE_FILE = self.root / "knowledge.sqlite3"
        kb.DOCS_DIR = self.root / "docs"
        kb.DOCS_DIR.mkdir()
        kb._cache_state = kb.CacheRuntimeState()
        kb._scan_state = kb.ScanRuntimeState()
        kb._maintenance_state = kb.MaintenanceRuntimeState()
        kb._shutdown_event.clear()
        kb.initialise_database()
        self.vector = np.asarray([1.0, 0.0, 0.0], dtype=np.float32)

    def tearDown(self):
        kb.DATABASE_FILE = self.original_database
        kb.DOCS_DIR = self.original_docs_dir
        kb._shutdown_event.clear()
        self.temp_dir.cleanup()

    def test_automatic_scan_skips_extraction_when_metadata_is_unchanged(self):
        source = kb.DOCS_DIR / "stable.txt"
        source.write_text("A stable source document for automatic indexing.", encoding="utf-8")
        with patch.object(kb, "EMBED_MODEL", "offline-auto-test"), patch.object(
            kb, "embed_text", return_value=self.vector
        ):
            first = kb.import_documents()
            self.assertEqual(first["new_documents"], 1)
            with patch.object(kb, "extract_file_text", side_effect=AssertionError("unchanged file was read")):
                second = kb.import_documents(automatic=True, verify_unchanged_content=False)

        self.assertEqual(second["new_documents"], 0)
        self.assertEqual(second["unchanged_sources"], 1)
        self.assertEqual(second["failed_sources"], 0)

    def test_automatic_scan_defers_a_file_that_changes_during_stability_check(self):
        source = kb.DOCS_DIR / "copying.txt"
        source.write_text("first version", encoding="utf-8")

        def change_during_wait(_seconds):
            source.write_text("a longer second version still being copied", encoding="utf-8")

        with patch.object(kb, "time") as mocked_time:
            mocked_time.sleep.side_effect = change_during_wait
            mocked_time.monotonic.side_effect = __import__("time").monotonic
            mocked_time.time.side_effect = __import__("time").time
            with patch.object(kb, "FILE_STABILITY_CHECK_SECONDS", 0.1):
                result = kb.import_documents(automatic=True, verify_unchanged_content=False)

        self.assertEqual(result["new_documents"], 0)
        self.assertEqual(result["unstable_sources"], 1)
        self.assertEqual(result["skipped_sources"], 1)
        with kb.database() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM documents").fetchone()[0], 0)

    def test_scheduler_runs_one_prompt_scan_then_stops_on_shutdown(self):
        calls = []

        def run_scan(**kwargs):
            calls.append(kwargs)
            kb._shutdown_event.set()
            return {"status": "unchanged"}

        async def run():
            with patch.object(kb, "AUTO_SCAN_ENABLED", True), patch.object(
                kb, "AUTO_SCAN_INTERVAL_SECONDS", 1
            ), patch.object(kb, "AUTO_SCAN_ON_STARTUP", True), patch.object(
                kb, "_execute_reindex", side_effect=run_scan
            ):
                await asyncio.wait_for(
                    kb._automatic_scan_loop(SimpleNamespace()), timeout=2
                )

        kb._shutdown_event.clear()
        asyncio.run(run())
        self.assertEqual(
            calls,
            [{"force": False, "automatic": True, "trigger": "startup"}],
        )
        self.assertIsNotNone(kb._scan_state.next_scan_at)

    def test_scheduler_defers_first_scan_when_startup_scan_is_disabled(self):
        calls = []
        stop_event = asyncio.Event()

        def run_scan(**kwargs):
            calls.append(kwargs)
            stop_event.set()
            return {"status": "unchanged"}

        async def run():
            with patch.object(kb, "AUTO_SCAN_ENABLED", True), patch.object(
                kb, "AUTO_SCAN_INTERVAL_SECONDS", 1
            ), patch.object(kb, "AUTO_SCAN_ON_STARTUP", False), patch.object(
                kb, "_execute_reindex", side_effect=run_scan
            ):
                started = __import__("time").monotonic()
                await asyncio.wait_for(
                    kb._automatic_scan_loop(SimpleNamespace(), stop_event),
                    timeout=2.0,
                )
                return __import__("time").monotonic() - started

        kb._shutdown_event.clear()
        elapsed = asyncio.run(run())
        self.assertGreaterEqual(elapsed, 0.8)
        self.assertEqual(
            calls,
            [{"force": False, "automatic": True, "trigger": "scheduled"}],
        )

    def test_scheduler_bounds_long_timer_waits_for_platform_portability(self):
        stop_event = asyncio.Event()
        observed_timeouts = []
        original_wait_for = asyncio.wait_for

        async def stop_after_wait_slice(awaitable, timeout):
            observed_timeouts.append(timeout)
            stop_event.set()
            return await original_wait_for(awaitable, timeout=0.1)

        async def run():
            with patch.object(kb, "AUTO_SCAN_ENABLED", True), patch.object(
                kb, "AUTO_SCAN_INTERVAL_SECONDS", 2_147_483_647
            ), patch.object(kb.asyncio, "wait_for", side_effect=stop_after_wait_slice):
                await kb._automatic_scan_loop(SimpleNamespace(), stop_event)

        kb._shutdown_event.clear()
        asyncio.run(run())
        self.assertEqual(observed_timeouts, [kb.SCAN_CONFIG_RELOAD_POLL_SECONDS])

    def test_scheduler_shutdown_waits_for_inflight_worker_to_finish(self):
        started = __import__("threading").Event()
        release = __import__("threading").Event()
        stop_event = asyncio.Event()

        def blocked_scan(**_kwargs):
            started.set()
            release.wait(timeout=3)
            return {"status": "unchanged"}

        async def run():
            with patch.object(kb, "AUTO_SCAN_ENABLED", True), patch.object(
                kb, "AUTO_SCAN_ON_STARTUP", True
            ), patch.object(
                kb, "AUTO_SCAN_INTERVAL_SECONDS", 3600
            ), patch.object(kb, "_execute_reindex", side_effect=blocked_scan):
                task = asyncio.create_task(
                    kb._automatic_scan_loop(SimpleNamespace(), stop_event)
                )
                try:
                    self.assertTrue(
                        await asyncio.to_thread(started.wait, 2.0),
                        "startup scan worker did not start",
                    )
                    stop_event.set()
                    await asyncio.sleep(0.05)
                    self.assertFalse(task.done(), "scheduler detached its active worker")
                finally:
                    # Always unblock the worker and scheduler, including when
                    # the timing assertion fails, so a test cannot leak a thread.
                    stop_event.set()
                    release.set()
                    await asyncio.wait_for(task, timeout=2.0)

        kb._shutdown_event.clear()
        asyncio.run(run())

    def test_maintenance_scheduler_runs_independently_of_auto_scan_setting(self):
        calls = []
        stop_event = asyncio.Event()

        def maintenance_tick():
            calls.append("maintenance")
            stop_event.set()
            return {"status": "complete"}

        async def run():
            with patch.object(kb, "MAINTENANCE_ENABLED", True), patch.object(
                kb, "MAINTENANCE_INTERVAL_SECONDS", 0.1
            ), patch.object(kb, "AUTO_SCAN_ENABLED", False), patch.object(
                kb, "_execute_scheduled_maintenance", side_effect=maintenance_tick
            ):
                await asyncio.wait_for(kb._automatic_maintenance_loop(stop_event), timeout=2)

        kb._shutdown_event.clear()
        asyncio.run(run())
        self.assertEqual(calls, ["maintenance"])
        self.assertIsNotNone(kb._maintenance_state.next_run_at)

    def test_maintenance_scheduler_waits_for_inflight_worker_at_shutdown(self):
        started = __import__("threading").Event()
        release = __import__("threading").Event()
        stop_event = asyncio.Event()

        def blocked_maintenance():
            started.set()
            release.wait(timeout=3)
            return {"status": "complete"}

        async def run():
            with patch.object(kb, "MAINTENANCE_ENABLED", True), patch.object(
                kb, "MAINTENANCE_INTERVAL_SECONDS", 0.1
            ), patch.object(kb, "_execute_scheduled_maintenance", side_effect=blocked_maintenance):
                task = asyncio.create_task(kb._automatic_maintenance_loop(stop_event))
                self.assertTrue(await asyncio.to_thread(started.wait, 1.0))
                stop_event.set()
                await asyncio.sleep(0.05)
                self.assertFalse(task.done(), "maintenance scheduler detached its active worker")
                release.set()
                await asyncio.wait_for(task, timeout=2.0)

        kb._shutdown_event.clear()
        asyncio.run(run())

    def test_failed_integrity_check_blocks_compaction_until_recheck_succeeds(self):
        db = sqlite3.connect(kb.DATABASE_FILE)
        try:
            with db:
                db.execute("CREATE TABLE bulk (payload BLOB NOT NULL)")
                db.execute("INSERT INTO bulk(payload) VALUES (?)", (b"x" * (20 * 1024 * 1024),))
                db.execute("DELETE FROM bulk")
        finally:
            db.close()

        now = __import__("time").monotonic()
        kb._maintenance_state = kb.MaintenanceRuntimeState(
            last_integrity_check_at=kb._utc_now_iso(),
            last_integrity_monotonic=now,
            last_integrity_result="failed",
        )
        kb._maintenance_state.last_run_monotonic = None
        self.assertTrue(kb._ingest_lock.acquire(blocking=False))
        try:
            with patch.object(kb, "MAINTENANCE_ENABLED", True), patch.object(
                kb, "MAINTENANCE_INTERVAL_SECONDS", 60
            ), patch.object(kb, "INTEGRITY_CHECK_INTERVAL_SECONDS", 3600), patch.object(
                kb, "COMPACT_MIN_FREE_MB", 16
            ), patch.object(kb, "COMPACT_MIN_FREE_RATIO", 0.05):
                result = kb._run_database_maintenance()
        finally:
            kb._ingest_lock.release()

        self.assertEqual(result["status"], "integrity_recheck_required")
        self.assertFalse(result["compacted"])

    def test_sqlite_compaction_only_runs_after_free_space_threshold_is_met(self):
        db = sqlite3.connect(kb.DATABASE_FILE)
        try:
            db.execute("CREATE TABLE bulk (payload BLOB NOT NULL)")
            db.execute("INSERT INTO bulk(payload) VALUES (?)", (b"x" * (20 * 1024 * 1024),))
            db.commit()
            db.execute("DELETE FROM bulk")
            db.commit()
        finally:
            db.close()

        acquired = kb._ingest_lock.acquire(blocking=False)
        self.assertTrue(acquired)
        try:
            with patch.object(kb, "MAINTENANCE_ENABLED", True), patch.object(
                kb, "MAINTENANCE_INTERVAL_SECONDS", 60
            ), patch.object(kb, "INTEGRITY_CHECK_INTERVAL_SECONDS", 60), patch.object(
                kb, "COMPACT_MIN_FREE_MB", 16
            ), patch.object(kb, "COMPACT_MIN_FREE_RATIO", 0.05), patch.object(
                kb.shutil,
                "disk_usage",
                return_value=SimpleNamespace(
                    total=1_000_000_000,
                    used=0,
                    free=1_000_000_000,
                ),
            ):
                kb._maintenance_state = kb.MaintenanceRuntimeState()
                before = kb.DATABASE_FILE.stat().st_size
                result = kb._run_database_maintenance()
                after = kb.DATABASE_FILE.stat().st_size
        finally:
            kb._ingest_lock.release()

        self.assertEqual(result["status"], "complete")
        self.assertTrue(result["compacted"])
        self.assertEqual(result["integrity_result"], "ok")
        self.assertLess(after, before)

    def test_sqlite_vacuum_is_skipped_when_filesystem_space_is_insufficient(self):
        db = sqlite3.connect(kb.DATABASE_FILE)
        try:
            db.execute("CREATE TABLE bulk (payload BLOB NOT NULL)")
            db.execute("INSERT INTO bulk(payload) VALUES (?)", (b"x" * (20 * 1024 * 1024),))
            db.commit()
            db.execute("DELETE FROM bulk")
            db.commit()
        finally:
            db.close()

        acquired = kb._ingest_lock.acquire(blocking=False)
        self.assertTrue(acquired)
        try:
            with patch.object(kb, "MAINTENANCE_ENABLED", True), patch.object(
                kb, "MAINTENANCE_INTERVAL_SECONDS", 60
            ), patch.object(kb, "INTEGRITY_CHECK_INTERVAL_SECONDS", 60), patch.object(
                kb, "COMPACT_MIN_FREE_MB", 16
            ), patch.object(kb, "COMPACT_MIN_FREE_RATIO", 0.05), patch.object(
                kb.shutil,
                "disk_usage",
                return_value=SimpleNamespace(total=100, used=99, free=1),
            ) as disk_usage:
                kb._maintenance_state = kb.MaintenanceRuntimeState()
                result = kb._run_database_maintenance()
        finally:
            kb._ingest_lock.release()

        disk_usage.assert_called_once_with(kb.DATABASE_FILE.parent)
        self.assertEqual(result["status"], "complete")
        self.assertFalse(result["compacted"])
        self.assertEqual(
            result["compaction_reason"],
            "insufficient_filesystem_space",
        )
        self.assertEqual(result["filesystem_free_bytes"], 1)
        self.assertGreater(result["vacuum_required_free_bytes"], 1)

    def test_fully_checkpointed_wal_is_truncated_without_vacuuming_database(self):
        writer = kb.connect_db()
        try:
            writer.execute("PRAGMA wal_autocheckpoint = 0")
            writer.execute("CREATE TABLE wal_probe (payload BLOB NOT NULL)")
            writer.commit()
            for _ in range(4):
                writer.execute("INSERT INTO wal_probe(payload) VALUES (?)", (b"x" * (1024 * 1024),))
                writer.commit()
            wal_path = Path(f"{kb.DATABASE_FILE}-wal")
            before = wal_path.stat().st_size
            self.assertGreater(before, 1024 * 1024)

            with patch.object(kb, "MAINTENANCE_ENABLED", True), patch.object(
                kb, "MAINTENANCE_INTERVAL_SECONDS", 60
            ), patch.object(kb, "INTEGRITY_CHECK_INTERVAL_SECONDS", 60), patch.object(
                kb, "COMPACT_MIN_FREE_MB", 128
            ), patch.object(kb, "COMPACT_MIN_FREE_RATIO", 0.20):
                kb._maintenance_state = kb.MaintenanceRuntimeState()
                result = kb._run_database_maintenance()

            self.assertEqual(result["status"], "complete")
            self.assertFalse(result["compacted"])
            self.assertTrue(result["checkpoint"]["truncate_attempted"])
            self.assertEqual(result["checkpoint"]["wal_size_before_bytes"], before)
            self.assertGreater(result["checkpoint"]["wal_truncated_bytes"], 0)
            self.assertEqual(result["checkpoint"]["wal_size_after_bytes"], 0)
        finally:
            writer.close()

    def test_wal_is_not_truncated_when_a_reader_holds_an_old_snapshot(self):
        writer = kb.connect_db()
        reader = None
        try:
            writer.execute("PRAGMA wal_autocheckpoint = 0")
            writer.execute("CREATE TABLE wal_probe (payload BLOB NOT NULL)")
            writer.execute("INSERT INTO wal_probe(payload) VALUES (?)", (b"initial",))
            writer.commit()

            reader = kb.connect_db(read_only=True)
            reader.execute("BEGIN")
            reader.execute("SELECT COUNT(*) FROM wal_probe").fetchone()

            writer.execute("INSERT INTO wal_probe(payload) VALUES (?)", (b"new frame " * 100_000,))
            writer.commit()
            wal_path = Path(f"{kb.DATABASE_FILE}-wal")
            before = wal_path.stat().st_size
            self.assertGreater(before, 0)

            with patch.object(kb, "MAINTENANCE_ENABLED", True), patch.object(
                kb, "MAINTENANCE_INTERVAL_SECONDS", 60
            ), patch.object(kb, "INTEGRITY_CHECK_INTERVAL_SECONDS", 60), patch.object(
                kb, "COMPACT_MIN_FREE_MB", 128
            ), patch.object(kb, "COMPACT_MIN_FREE_RATIO", 0.20):
                kb._maintenance_state = kb.MaintenanceRuntimeState()
                result = kb._run_database_maintenance()

            self.assertEqual(result["status"], "complete")
            self.assertFalse(result["checkpoint"]["truncate_attempted"])
            self.assertEqual(result["checkpoint"]["wal_truncated_bytes"], 0)
            self.assertGreaterEqual(wal_path.stat().st_size, before)
        finally:
            if reader is not None:
                reader.rollback()
                reader.close()
            writer.close()

    def test_scan_failure_is_counted_once_and_gets_completion_timestamp(self):
        kb._scan_state = kb.ScanRuntimeState()
        with patch.object(kb, "import_documents", side_effect=RuntimeError("test failure")):
            with self.assertRaisesRegex(RuntimeError, "test failure"):
                kb._execute_reindex(automatic=True)

        self.assertEqual(kb._scan_state.total_scans, 1)
        self.assertEqual(kb._scan_state.consecutive_failures, 1)
        self.assertEqual(kb._scan_state.last_status, "failed")
        self.assertIsNotNone(kb._scan_state.completed_at)

    def test_health_uses_last_scan_folder_availability_without_probing_roots(self):
        kb._scan_state = kb.ScanRuntimeState(last_result={"available_source_directories": 2})
        fake_root = type("RootWithoutAvailabilityProbe", (), {
            "is_dir": lambda _self: (_ for _ in ()).throw(AssertionError("health must not probe source roots"))
        })()
        with patch.object(kb, "_document_source_roots", return_value=(fake_root,)):
            payload = kb.health()
        self.assertEqual(payload["available_source_directories"], 2)

    def test_storage_and_health_metrics_do_not_expose_absolute_source_paths(self):
        with patch.object(kb, "DOCS_DIRS", (kb.DOCS_DIR,)):
            payload = kb.health()
        self.assertIn("auto_scan_enabled", payload)
        self.assertIn("auto_scan_scan_on_startup", payload)
        self.assertIn("scan_in_progress", payload)
        self.assertIn("unavailable_source_directories", payload)
        self.assertIn("configured_document_directories", payload)
        self.assertIn("available_document_directories", payload)
        self.assertIn("unavailable_document_directories", payload)
        self.assertIn("configuration_recovery_occurred", payload)
        self.assertIn("configuration_recovery_correction_count", payload)
        self.assertIn("configuration_migration_retained_count", payload)
        self.assertIn("configuration_migration_migrated_count", payload)
        self.assertIn("configuration_migration_defaulted_count", payload)
        self.assertIn("configuration_migration_unresolved_count", payload)
        self.assertIn("configuration_unknown_extension_keys_preserved_count", payload)
        self.assertIn("last_scan_status", payload)
        self.assertIn("last_scan_filename_warning_files", payload)
        self.assertIn("last_scan_filename_warnings_truncated", payload)
        self.assertIn("database_wal_size_bytes", payload)
        self.assertEqual(payload["configured_source_directories"], 1)
        self.assertNotIn(str(kb.DOCS_DIR), repr(payload))


if __name__ == "__main__":
    unittest.main()
