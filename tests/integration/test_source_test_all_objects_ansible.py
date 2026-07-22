from __future__ import annotations

import json
import logging
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.base.model import CanonicalObject
from core.commit_queue import build_commit_queue, summarize_changes
from core.config import load_source_config
from core.context import SyncContext
from core.netbox.model.manifest import ModelManifestEntry
from core.pipeline import Pipeline
from core.registry import PluginRegistry
from core.repository import SourceRepository


@unittest.skipUnless(shutil.which("ansible-playbook"), "ansible-playbook is required for ansible source integration test")
class TestAllObjectsAnsibleSourceIntegration(unittest.TestCase):
    def test_fetch_parse_and_commit_queue_crud_coverage(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source_root = root / "import_ansible" / "roles"
            source_name = "test_all_objects_ansible"
            source_dir = source_root / source_name
            playbooks_dir = root / "import_ansible" / "playbooks"
            playbooks_dir.mkdir(parents=True, exist_ok=True)
            (playbooks_dir / "run_source_role.yml").write_text(
                "\n".join(
                    [
                        "---",
                        "- name: Run source role phase",
                        "  hosts: localhost",
                        "  gather_facts: false",
                        "  tasks:",
                        "    - name: Execute source role",
                        "      ansible.builtin.include_role:",
                        "        name: \"{{ source_role_name }}\"",
                    ]
                ),
                encoding="utf-8",
            )
            self._create_temp_source(source_dir)

            config_path = source_dir / "defaults" / "main.yml"
            fixture_path = source_dir / "files" / "raw_all_objects.json"

            local_cfg = load_source_config(config_path, source_dir_name=source_name)
            fixture_records = self._load_fixture_records(fixture_path)
            expected_kinds = {str(item.get("kind") or "").strip() for item in fixture_records if str(item.get("kind") or "").strip()}

            self.assertEqual(set(local_cfg.provides), expected_kinds)

            plugin = self._discover_plugin(source_root=source_root, source_name=source_name)
            manifest = {
                kind: ModelManifestEntry(kind=kind, key_fields=["name"], children={}, required_refs=[], optional_refs=[])
                for kind in local_cfg.provides
            }

            runtime_dir = root / "runtime"
            run_dir = root / "run"
            logs_dir = root / "logs"
            models_dir = root / "engine" / "netbox" / "model"
            adapters_dir = root / "engine" / "netbox" / "adapter"
            for path in [runtime_dir, run_dir, logs_dir, models_dir, adapters_dir]:
                path.mkdir(parents=True, exist_ok=True)

            context = SyncContext.create(
                run_id="test-all-objects-ansible",
                dry_run=True,
                runtime_dir=str(runtime_dir),
                run_dir=str(run_dir),
                logs_dir=str(logs_dir),
                generated_models_dir=str(models_dir),
                generated_adapters_dir=str(adapters_dir),
                logger=logging.getLogger("test_all_objects_ansible"),
            )

            repository = SourceRepository()
            pipeline = Pipeline(repository=repository, manifest=manifest)
            report = pipeline.run_source(plugin, context)

        self.assertEqual(report["source"], "test_all_objects_ansible")
        self.assertEqual(report["records_parsed"], len(fixture_records))
        self.assertEqual(repository.count(), len(fixture_records))

        count_by_kind = repository.count_by_kind()
        self.assertEqual(set(count_by_kind.keys()), expected_kinds)
        self.assertTrue(all(value >= 1 for value in count_by_kind.values()))

        source_objects = list(repository.all())
        dependency_order = sorted(expected_kinds)

        create_changes = build_commit_queue(
            source_objects=source_objects,
            destination_objects=[],
            dependency_order=dependency_order,
            delete_mode="tombstone_only",
        )
        create_summary = summarize_changes(create_changes)
        self.assertEqual(create_summary["create"], len(source_objects))
        self.assertEqual(create_summary["update"], 0)
        self.assertEqual(create_summary["delete"], 0)
        self.assertTrue(
            any(
                c.operation == "create"
                and c.kind == "CustomObject::NsmLabel"
                and c.key == "APP-PROD"
                for c in create_changes
            ),
            "Create plan must contain CustomObject::NsmLabel APP-PROD",
        )

        previous_with_drift = [
            CanonicalObject(
                kind=obj.kind,
                key=obj.key,
                attributes={"_old": True},
                sources=set(obj.sources),
                import_date=obj.import_date,
                tombstone=False,
            )
            for obj in source_objects
        ]
        update_changes = build_commit_queue(
            source_objects=source_objects,
            destination_objects=previous_with_drift,
            dependency_order=dependency_order,
            delete_mode="tombstone_only",
        )
        update_summary = summarize_changes(update_changes)
        self.assertEqual(update_summary["update"], len(source_objects))
        self.assertEqual(update_summary["create"], 0)
        self.assertEqual(update_summary["delete"], 0)
        self.assertTrue(
            any(
                c.operation == "update"
                and c.kind == "CustomObject::NsmLabel"
                and c.key == "APP-PROD"
                for c in update_changes
            ),
            "Update plan must contain CustomObject::NsmLabel APP-PROD",
        )

        delete_changes = build_commit_queue(
            source_objects=[],
            destination_objects=source_objects,
            dependency_order=dependency_order,
            delete_mode="hard_delete",
        )
        delete_summary = summarize_changes(delete_changes)
        self.assertEqual(delete_summary["delete"], len(source_objects))
        self.assertEqual(delete_summary["create"], 0)
        self.assertEqual(delete_summary["update"], 0)
        self.assertTrue(
            any(
                c.operation == "delete"
                and c.kind == "CustomObject::NsmLabel"
                and c.key == "APP-PROD"
                for c in delete_changes
            ),
            "Delete plan must contain CustomObject::NsmLabel APP-PROD",
        )

    def _discover_plugin(self, *, source_root: Path, source_name: str):
        registry = PluginRegistry(source_root)
        for plugin in registry.discover():
            if plugin.directory_name == source_name:
                return plugin
        self.fail(f"Source plugin not found: {source_name}")

    def _create_temp_source(self, source_dir: Path) -> None:
        (source_dir / "defaults").mkdir(parents=True, exist_ok=True)
        (source_dir / "tasks").mkdir(parents=True, exist_ok=True)
        (source_dir / "files").mkdir(parents=True, exist_ok=True)

        (source_dir / "defaults" / "main.yml").write_text(
            "\n".join(
                [
                    "enabled: true",
                    "tag: test-all-objects-ansible",
                    "name: Test All Objects Ansible Source",
                    "runtime: ansible",
                    "type: integration-test",
                    "provides:",
                    "  - Site",
                    "  - Role",
                    "  - Manufacturer",
                    "  - DeviceType",
                    "  - Tenant",
                    "  - Device",
                    "  - Interface",
                    "  - IPAddress",
                    "  - Prefix",
                    "  - \"CustomObject::NsmLabel\"",
                    "fields_by_kind:",
                    "  Site:",
                    "    - name",
                    "  Role:",
                    "    - name",
                    "  Manufacturer:",
                    "    - name",
                    "  DeviceType:",
                    "    - model",
                    "    - manufacturer",
                    "  Tenant:",
                    "    - name",
                    "  Device:",
                    "    - name",
                    "    - tenant",
                    "    - site",
                    "    - role",
                    "    - device_type",
                    "    - status",
                    "  Interface:",
                    "    - device",
                    "    - name",
                    "    - type",
                    "    - enabled",
                    "  IPAddress:",
                    "    - address",
                    "    - dns_name",
                    "    - tenant",
                    "    - interface",
                    "  Prefix:",
                    "    - prefix",
                    "    - description",
                    "    - status",
                    "  \"CustomObject::NsmLabel\":",
                    "    - name",
                    "    - status",
                    "    - label_type",
                    "    - description",
                    "required_by_kind:",
                    "  Device:",
                    "    - name",
                    "  Interface:",
                    "    - device",
                    "    - name",
                    "    - type",
                    "  IPAddress:",
                    "    - address",
                    "  Prefix:",
                    "    - prefix",
                    "  \"CustomObject::NsmLabel\":",
                    "    - name",
                    "ignore_unmatched_destination: true",
                    "options:",
                    "  fixture_file: files/raw_all_objects.json",
                ]
            ),
            encoding="utf-8",
        )

        (source_dir / "tasks" / "main.yml").write_text(
            "\n".join(
                [
                    "---",
                    "- name: Source phase run",
                    "  ansible.builtin.include_tasks: \"{{ source_phase }}.yml\"",
                ]
            ),
            encoding="utf-8",
        )

        (source_dir / "tasks" / "fetch.yml").write_text(
            "\n".join(
                [
                    "---",
                    "- name: Fixture JSON als raw schreiben",
                    "  ansible.builtin.copy:",
                    "    dest: \"{{ raw_file }}\"",
                    "    content: \"{{ lookup('file', source_dir ~ '/' ~ (source_options.fixture_file | default('files/raw_all_objects.json'))) }}\"",
                    "  changed_when: false",
                ]
            ),
            encoding="utf-8",
        )

        (source_dir / "tasks" / "parse.yml").write_text(
            "\n".join(
                [
                    "---",
                    "- name: Raw JSON laden",
                    "  ansible.builtin.slurp:",
                    "    src: \"{{ raw_file }}\"",
                    "  register: raw_blob",
                    "",
                    "- name: Records aus Fixture extrahieren",
                    "  ansible.builtin.set_fact:",
                    "    _raw_data: \"{{ (raw_blob.content | b64decode | from_json) if (raw_blob.content | default('') | length > 0) else {} }}\"",
                    "",
                    "- name: Record-Liste ableiten",
                    "  ansible.builtin.set_fact:",
                    "    _records: \"{{ _raw_data.records | default([]) }}\"",
                    "",
                    "- name: Parsed JSON schreiben",
                    "  ansible.builtin.copy:",
                    "    dest: \"{{ parsed_file }}\"",
                    "    content: \"{{ _records | to_nice_json }}\"",
                    "  changed_when: false",
                ]
            ),
            encoding="utf-8",
        )

        fixture = {
            "records": [
                {"kind": "Site", "key": "test-site-01", "attributes": {"name": "test-site-01"}},
                {"kind": "Role", "key": "test-role-01", "attributes": {"name": "test-role-01"}},
                {"kind": "Manufacturer", "key": "test-mfr-01", "attributes": {"name": "test-mfr-01"}},
                {"kind": "DeviceType", "key": "test-dt-01", "attributes": {"model": "test-dt-01", "manufacturer": "test-mfr-01"}},
                {"kind": "Tenant", "key": "test-tenant-01", "attributes": {"name": "test-tenant-01"}},
                {
                    "kind": "Device",
                    "key": "test-dev-01",
                    "attributes": {
                        "name": "test-dev-01",
                        "tenant": "test-tenant-01",
                        "site": "test-site-01",
                        "role": "test-role-01",
                        "device_type": "test-dt-01",
                        "status": "active",
                    },
                },
                {"kind": "Interface", "key": "test-dev-01::eth0", "attributes": {"device": "test-dev-01", "name": "eth0", "type": "other", "enabled": True}},
                {
                    "kind": "IPAddress",
                    "key": "10.250.0.10/24",
                    "attributes": {
                        "address": "10.250.0.10/24",
                        "dns_name": "test-dev-01.example.local",
                        "tenant": "test-tenant-01",
                        "interface": {"device": "test-dev-01", "name": "eth0"},
                    },
                },
                {"kind": "Prefix", "key": "10.250.0.0/24", "attributes": {"prefix": "10.250.0.0/24", "description": "integration prefix", "status": "active"}},
                {
                    "kind": "CustomObject::NsmLabel",
                    "key": "APP-PROD",
                    "attributes": {
                        "name": "APP-PROD",
                        "status": "active",
                        "label_type": "environment",
                        "description": "integration label",
                    },
                },
            ]
        }
        (source_dir / "files" / "raw_all_objects.json").write_text(
            json.dumps(fixture, ensure_ascii=True, indent=2),
            encoding="utf-8",
        )

    def _load_fixture_records(self, path: Path):
        payload = json.loads(path.read_text(encoding="utf-8"))
        rows = payload.get("records") if isinstance(payload, dict) else []
        if not isinstance(rows, list):
            return []
        return [row for row in rows if isinstance(row, dict)]


if __name__ == "__main__":
    unittest.main()
