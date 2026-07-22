from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.engine import SyncEngine
from core.netbox.model.manifest import ModelManifestEntry


class TestSyncEngineIntegration(unittest.TestCase):
    def test_generates_model_and_adapter_artifacts(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            project_dir = Path(temp_dir)
            self._create_python_source_plugin(project_dir)
            global_config_path = self._create_global_config(project_dir)

            manifest = {
                "Prefix": ModelManifestEntry(
                    kind="Prefix",
                    key_fields=["prefix"],
                    children={},
                    required_refs=[],
                    optional_refs=[],
                )
            }
            kind_endpoints = {
                "Prefix": {
                    "app_label": "ipam",
                    "model": "prefix",
                    "rest_api_endpoint": "/api/ipam/prefixes/",
                    "pynetbox_path": "ipam.prefixes",
                }
            }
            kind_schemas = {
                "Prefix": {
                    "schema_name": "Prefix",
                    "key_fields": ["prefix"],
                    "writable_fields": ["prefix", "description", "status"],
                    "required_create_fields": ["prefix"],
                    "diffsync_attributes": [
                        {"name": "prefix", "python_type": "str", "required": True, "read_only": False},
                        {"name": "description", "python_type": "str", "required": False, "read_only": False},
                        {"name": "status", "python_type": "str", "required": False, "read_only": False},
                    ],
                }
            }

            with patch("core.engine.build_effective_manifest", return_value=manifest), patch(
                "core.engine.discover_dynamic_kind_endpoints", return_value=kind_endpoints
            ), patch("core.engine.discover_dynamic_kind_schemas", return_value=kind_schemas), patch(
                "core.engine.get_dynamic_schema_report", return_value={"enabled": True, "notes": []}
            ):
                engine = SyncEngine(project_root=project_dir, global_config_path=global_config_path)
                result = engine.run(selected_sources=["demo-source"], dry_run=True)

            self.assertEqual(result["repository_count"], 1)
            self.assertIn("generated_artifacts", result)

            models_path = Path(result["generated_artifacts"]["diffsync_models"])
            adapters_path = Path(result["generated_artifacts"]["pynetbox_adapter_map"])

            self.assertTrue(models_path.exists(), "diffsync_models.json must exist")
            self.assertTrue(adapters_path.exists(), "pynetbox_adapter_map.json must exist")

            self.assertIn("/core/netbox/model/", models_path.as_posix())
            self.assertIn("/core/netbox/adapter/", adapters_path.as_posix())

            models_payload = json.loads(models_path.read_text(encoding="utf-8"))
            adapters_payload = json.loads(adapters_path.read_text(encoding="utf-8"))

            self.assertEqual(models_payload["model_count"], 1)
            self.assertEqual(models_payload["models"][0]["kind"], "Prefix")
            self.assertEqual(
                [item["name"] for item in models_payload["models"][0]["schema_attributes"]],
                ["prefix", "description", "status"],
            )

            self.assertEqual(adapters_payload["adapter"], "pynetbox")
            self.assertEqual(adapters_payload["kinds"][0]["kind"], "Prefix")
            self.assertTrue(adapters_payload["kinds"][0]["supported"])

    def _create_global_config(self, project_dir: Path) -> Path:
        config_dir = project_dir / "configs"
        config_dir.mkdir(parents=True, exist_ok=True)
        config_path = config_dir / "config.yml"
        config_path.write_text(
            "\n".join(
                [
                    "runtime_dir: /tmp/netbox_sync_runtime",
                    "",
                    "workdir:",
                    f"  root: {str((project_dir / 'work').resolve())}",
                    "  runtime_dir: runtime",
                    "  run_dir: runs",
                    "  logs_dir: logs",
                    "  generated_models_dir: core/netbox/model",
                    "  generated_adapters_dir: core/netbox/adapter",
                    "",
                    "logging:",
                    "  level: INFO",
                    "",
                    "parallel:",
                    "  workers: 1",
                    "",
                    "netbox:",
                    "  url: ''",
                    "  token: ''",
                    "  validate_certs: false",
                    "  threading: false",
                    "  strict_filters: true",
                    "",
                    "sync:",
                    "  create: true",
                    "  update: true",
                    "  delete: false",
                    "",
                    "lifecycle:",
                    "  delete_mode: tombstone_only",
                ]
            ),
            encoding="utf-8",
        )
        return config_path

    def _create_python_source_plugin(self, project_dir: Path) -> None:
        source_dir = project_dir / "import_ansible" / "roles" / "demo-source"
        source_dir.mkdir(parents=True, exist_ok=True)

        (source_dir / "defaults").mkdir(parents=True, exist_ok=True)

        (source_dir / "defaults" / "main.yml").write_text(
            "\n".join(
                [
                    "enabled: true",
                    "tag: demo-prefix",
                    "runtime: python",
                    "type: test",
                    "provides:",
                    "  - Prefix",
                    "managed_fields:",
                    "  Prefix:",
                    "    - prefix",
                    "    - description",
                    "    - status",
                    "required_fields:",
                    "  Prefix:",
                    "    - prefix",
                ]
            ),
            encoding="utf-8",
        )

        (source_dir / "connect_fetch.py").write_text(
            "def fetch(config, context):\n"
            "    return [{'cidr': '10.0.0.0/24'}]\n",
            encoding="utf-8",
        )

        (source_dir / "parse.py").write_text(
            "def parse(raw, config, context):\n"
            "    return [\n"
            "        {\n"
            "            'kind': 'Prefix',\n"
            "            'key': '10.0.0.0/24',\n"
            "            'attributes': {\n"
            "                'prefix': '10.0.0.0/24',\n"
            "                'description': 'integration-test-prefix',\n"
            "                'status': 'active'\n"
            "            }\n"
            "        }\n"
            "    ]\n",
            encoding="utf-8",
        )


if __name__ == "__main__":
    unittest.main()
