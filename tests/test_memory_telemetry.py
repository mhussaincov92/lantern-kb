"""Cross-platform process and system memory telemetry tests."""

import os
import unittest
from unittest.mock import patch

import lantern_kb as kb


class MemoryTelemetryTests(unittest.TestCase):
    def test_linux_procfs_parser_reports_process_and_system_memory(self):
        status = """Name:\tlantern-kb
VmHWM:\t2345 kB
VmRSS:\t1234 kB
"""
        smaps = """Private_Clean:\t10 kB
Private_Dirty:\t20 kB
Private_Hugetlb:\t5 kB
"""
        meminfo = """MemTotal:       100000 kB
MemAvailable:    40000 kB
"""
        metrics = kb._parse_linux_memory_metrics(status, smaps, meminfo)

        self.assertTrue(metrics["process_memory_available"])
        self.assertEqual(metrics["process_memory_source"], "linux-procfs")
        self.assertEqual(metrics["process_rss_bytes"], 1234 * 1024)
        self.assertEqual(metrics["process_peak_rss_bytes"], 2345 * 1024)
        self.assertEqual(metrics["process_private_bytes"], 35 * 1024)
        self.assertEqual(metrics["process_private_bytes_kind"], "private_resident")
        self.assertTrue(metrics["system_memory_available"])
        self.assertEqual(metrics["system_ram_total_bytes"], 100000 * 1024)
        self.assertEqual(metrics["system_ram_available_bytes"], 40000 * 1024)
        self.assertEqual(metrics["system_ram_used_percent"], 60.0)

    def test_linux_procfs_parser_keeps_rss_when_private_pages_are_unavailable(self):
        status = "VmRSS: 100 kB\nVmHWM: 200 kB\n"
        meminfo = "MemTotal: 1000 kB\nMemAvailable: 400 kB\n"
        metrics = kb._parse_linux_memory_metrics(status, "", meminfo)

        self.assertTrue(metrics["process_memory_available"])
        self.assertEqual(metrics["process_rss_bytes"], 100 * 1024)
        self.assertIsNone(metrics["process_private_bytes"])
        self.assertTrue(metrics["system_memory_available"])
        self.assertEqual(metrics["system_ram_used_percent"], 60.0)

    def test_health_includes_process_and_system_memory_separately_from_cache(self):
        from contextlib import contextmanager

        class FakeCursor:
            def fetchone(self):
                return (0,)

        @contextmanager
        def empty_database():
            class FakeDatabase:
                def execute(self, _sql, _parameters=()):
                    return FakeCursor()

            yield FakeDatabase()

        metrics = {
            "process_memory_available": True,
            "process_memory_source": "test",
            "process_rss_bytes": 50 * 1024 * 1024,
            "process_peak_rss_bytes": 60 * 1024 * 1024,
            "process_private_bytes": 45 * 1024 * 1024,
            "process_private_bytes_kind": "test-private",
            "system_memory_available": True,
            "system_memory_source": "test",
            "system_ram_total_bytes": 16 * 1024 * 1024 * 1024,
            "system_ram_available_bytes": 3 * 1024 * 1024 * 1024,
            "system_ram_used_percent": 81.25,
        }
        with patch.object(kb, "database", empty_database), patch.object(
            kb, "_get_process_memory_metrics", return_value=metrics
        ):
            health = kb.health()

        self.assertEqual(health["process_rss_bytes"], 50 * 1024 * 1024)
        self.assertEqual(health["process_peak_rss_bytes"], 60 * 1024 * 1024)
        self.assertEqual(health["system_ram_total_bytes"], 16 * 1024**3)
        self.assertEqual(health["system_ram_available_bytes"], 3 * 1024**3)
        self.assertEqual(health["system_ram_used_percent"], 81.25)
        self.assertNotEqual(
            health["process_rss_bytes"],
            health["cache_estimated_bytes"],
        )

    @unittest.skipUnless(os.name == "nt", "Windows process counters are Windows-specific")
    def test_windows_api_reports_real_process_and_system_memory(self):
        metrics = kb._get_process_memory_metrics()

        self.assertTrue(metrics["process_memory_available"])
        self.assertEqual(
            metrics["process_memory_source"], "windows-process-counters"
        )
        self.assertGreater(metrics["process_rss_bytes"], 0)
        self.assertGreaterEqual(
            metrics["process_peak_rss_bytes"], metrics["process_rss_bytes"]
        )
        self.assertEqual(metrics["process_private_bytes_kind"], "private_commit")
        self.assertGreater(metrics["process_private_bytes"], 0)

        self.assertTrue(metrics["system_memory_available"])
        self.assertGreater(metrics["system_ram_total_bytes"], 0)
        self.assertGreaterEqual(
            metrics["system_ram_available_bytes"], 0
        )
        self.assertGreaterEqual(metrics["system_ram_used_percent"], 0.0)
        self.assertLessEqual(metrics["system_ram_used_percent"], 100.0)


if __name__ == "__main__":
    unittest.main()
