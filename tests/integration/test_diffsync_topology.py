from __future__ import annotations

import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.netbox.adapter.diffsync_adapter import _build_top_level_modelnames
from core.netbox.model.manifest import ModelManifestEntry


class TestDiffSyncTopology(unittest.TestCase):
    def test_top_level_roots_are_derived_from_children(self) -> None:
        manifest = {
            "Site": ModelManifestEntry(kind="Site", key_fields=["name"], children={"Device": "devices"}, required_refs=[], optional_refs=[]),
            "Device": ModelManifestEntry(kind="Device", key_fields=["name"], children={"Interface": "interfaces"}, required_refs=["Site"], optional_refs=[]),
            "Interface": ModelManifestEntry(kind="Interface", key_fields=["device", "name"], children={"IPAddress": "ip_addresses"}, required_refs=["Device"], optional_refs=[]),
            "IPAddress": ModelManifestEntry(kind="IPAddress", key_fields=["address"], children={}, required_refs=["Interface"], optional_refs=[]),
            "Prefix": ModelManifestEntry(kind="Prefix", key_fields=["prefix"], children={}, required_refs=[], optional_refs=[]),
        }

        top_level = _build_top_level_modelnames(
            manifest=manifest,
            present_kinds=["Site", "Device", "Interface", "IPAddress", "Prefix"],
        )

        self.assertEqual(top_level, ["prefix", "site"])


if __name__ == "__main__":
    unittest.main()
