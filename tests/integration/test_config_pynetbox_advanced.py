from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.config import load_global_config


class TestConfigPynetboxAdvanced(unittest.TestCase):
    def test_parallel_workers_drive_threading_and_max_workers_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            cfg_path = Path(temp_dir) / "config.yml"
            cfg_path.write_text(
                "\n".join(
                    [
                        "runtime_dir: /tmp/netbox_sync_runtime",
                        "parallel:",
                        "  workers: 8",
                        "netbox:",
                        "  url: 'http://localhost:8000'",
                        "  token: 'x'",
                        "  validate_certs: false",
                        "  strict_filters: true",
                    ]
                ),
                encoding="utf-8",
            )

            cfg = load_global_config(cfg_path)
            self.assertTrue(bool(cfg.netbox.get("threading")))
            self.assertEqual(int(cfg.netbox.get("max_workers") or 0), 8)

    def test_explicit_threading_and_max_workers_are_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            cfg_path = Path(temp_dir) / "config.yml"
            cfg_path.write_text(
                "\n".join(
                    [
                        "runtime_dir: /tmp/netbox_sync_runtime",
                        "parallel:",
                        "  workers: 8",
                        "netbox:",
                        "  url: 'http://localhost:8000'",
                        "  token: 'x'",
                        "  validate_certs: false",
                        "  strict_filters: true",
                        "  threading: false",
                        "  max_workers: 2",
                        "  pagination: cursor",
                    ]
                ),
                encoding="utf-8",
            )

            cfg = load_global_config(cfg_path)
            self.assertFalse(bool(cfg.netbox.get("threading")))
            self.assertEqual(int(cfg.netbox.get("max_workers") or 0), 2)
            self.assertEqual(str(cfg.netbox.get("pagination") or ""), "cursor")


if __name__ == "__main__":
    unittest.main()
