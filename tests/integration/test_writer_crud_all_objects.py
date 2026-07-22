from __future__ import annotations

import logging
import sys
import types
import unittest
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Tuple
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.base.model import CanonicalObject
from core.commit_queue import PlannedChange, build_commit_queue
from core.netbox.writer import apply_commit_queue


@dataclass
class _FakeRecord:
    endpoint: "_FakeEndpoint"
    fields: Dict[str, Any]
    id: int

    def update(self, payload: Dict[str, Any]) -> None:
        self.fields.update(payload)
        self.endpoint.updated += 1

    def delete(self) -> None:
        self.endpoint._rows = [row for row in self.endpoint._rows if row.id != self.id]
        self.endpoint.deleted += 1


@dataclass
class _FakeEndpoint:
    name: str
    _rows: List[_FakeRecord] = field(default_factory=list)
    created: int = 0
    updated: int = 0
    deleted: int = 0

    def get(self, **kwargs: Any) -> _FakeRecord | None:
        query = dict(kwargs)
        if "device_id" in query and "device" not in query:
            query["device"] = query.pop("device_id")
        for row in self._rows:
            if all(row.fields.get(key) == value for key, value in query.items()):
                return row
        return None

    def create(self, payload: Dict[str, Any]) -> _FakeRecord:
        next_id = len(self._rows) + 1
        fields = dict(payload)
        fields.setdefault("url", f"http://fake/{self.name}/{next_id}/")
        record = _FakeRecord(endpoint=self, fields=fields, id=next_id)
        self._rows.append(record)
        self.created += 1
        return record


class _FakeCustomObjects:
    def __init__(self, endpoint: _FakeEndpoint) -> None:
        self._endpoint = endpoint

    def endpoint(self, slug: str) -> _FakeEndpoint | None:
        if slug == "nsm_label":
            return self._endpoint
        return None


class _FakeHttpSession:
    def __init__(self) -> None:
        self.verify = False

    def delete(self, url: str, headers: Dict[str, str] | None = None, timeout: int = 60) -> Any:
        class _Response:
            @staticmethod
            def raise_for_status() -> None:
                return None

        return _Response()

    def post(self, url: str, json: Dict[str, Any] | None = None, headers: Dict[str, str] | None = None, timeout: int = 60) -> Any:
        class _Response:
            @staticmethod
            def raise_for_status() -> None:
                return None

        return _Response()

    def patch(self, url: str, json: Dict[str, Any] | None = None, headers: Dict[str, str] | None = None, timeout: int = 60) -> Any:
        class _Response:
            @staticmethod
            def raise_for_status() -> None:
                return None

        return _Response()


class _FakeApi:
    def __init__(self) -> None:
        self.token = "token"
        self.base_url = "http://fake/api"
        self.http_session = _FakeHttpSession()

        self.ipam = types.SimpleNamespace(
            prefixes=_FakeEndpoint("prefixes"),
            ip_addresses=_FakeEndpoint("ip-addresses"),
        )
        self.tenancy = types.SimpleNamespace(
            tenants=_FakeEndpoint("tenants"),
        )
        self.dcim = types.SimpleNamespace(
            sites=_FakeEndpoint("sites"),
            device_roles=_FakeEndpoint("device-roles"),
            manufacturers=_FakeEndpoint("manufacturers"),
            device_types=_FakeEndpoint("device-types"),
            devices=_FakeEndpoint("devices"),
            interfaces=_FakeEndpoint("interfaces"),
        )
        self.plugins = types.SimpleNamespace(
            custom_objects=_FakeCustomObjects(_FakeEndpoint("nsm-labels")),
        )


class TestWriterCrudAllObjects(unittest.TestCase):
    def test_build_commit_queue_supports_hard_delete(self) -> None:
        destination = [CanonicalObject(kind="Prefix", key="10.200.0.0/24", attributes={})]
        changes = build_commit_queue(
            source_objects=[],
            destination_objects=destination,
            dependency_order=["Prefix"],
            delete_mode="hard_delete",
        )
        self.assertEqual(len(changes), 1)
        self.assertEqual(changes[0].operation, "delete")

    def test_all_supported_kinds_create_update_delete(self) -> None:
        kind_specs = self._kind_specs()

        for kind, spec in kind_specs.items():
            with self.subTest(kind=kind):
                fake_api = _FakeApi()
                fake_pynetbox = types.SimpleNamespace(api=lambda *args, **kwargs: fake_api)
                logger = logging.getLogger("test-writer-crud")

                with patch.dict(sys.modules, {"pynetbox": fake_pynetbox}), patch(
                    "core.netbox.writer.discover_dynamic_kind_endpoints",
                    return_value=self._kind_endpoints(),
                ), patch(
                    "core.netbox.writer.discover_dynamic_kind_schemas",
                    return_value=self._kind_schemas(),
                ), patch(
                    "core.netbox.writer._ensure_lifecycle_custom_fields",
                    return_value=None,
                ), patch(
                    "core.netbox.writer._resolve_reference_id",
                    return_value=1,
                ):
                    create_obj = self._object(kind=kind, key=spec["key"], attrs=spec["create_attrs"])  # type: ignore[index]
                    update_obj = self._object(kind=kind, key=spec["key"], attrs=spec["update_attrs"])  # type: ignore[index]
                    endpoint = spec["endpoint"](fake_api)  # type: ignore[index]

                    result_create = apply_commit_queue(
                        netbox_config=self._netbox_config(),
                        changes=[PlannedChange(operation="create", kind=kind, key=spec["key"])],  # type: ignore[index]
                        source_objects=[create_obj],
                        dry_run=False,
                        logger=logger,
                    )
                    self.assertEqual(result_create.summary["create"], 1)
                    self.assertEqual(result_create.summary["failed"], 0)
                    if kind != "CustomObject::NsmLabel":
                        self.assertEqual(endpoint.created, 1)

                    result_update = apply_commit_queue(
                        netbox_config=self._netbox_config(),
                        changes=[PlannedChange(operation="update", kind=kind, key=spec["key"])],  # type: ignore[index]
                        source_objects=[update_obj],
                        dry_run=False,
                        logger=logger,
                    )
                    self.assertEqual(result_update.summary["update"], 1)
                    self.assertEqual(result_update.summary["failed"], 0)
                    if kind != "CustomObject::NsmLabel":
                        self.assertGreaterEqual(endpoint.updated, 1)

                    result_delete = apply_commit_queue(
                        netbox_config=self._netbox_config(),
                        changes=[PlannedChange(operation="delete", kind=kind, key=spec["key"])],  # type: ignore[index]
                        source_objects=[update_obj],
                        dry_run=False,
                        logger=logger,
                    )
                    self.assertEqual(result_delete.summary["delete"], 1)
                    self.assertEqual(result_delete.summary["failed"], 0)
                    if kind != "CustomObject::NsmLabel":
                        self.assertEqual(endpoint.deleted, 1)

    def _object(self, *, kind: str, key: str, attrs: Dict[str, Any]) -> CanonicalObject:
        return CanonicalObject(
            kind=kind,
            key=key,
            attributes=dict(attrs),
            sources={"test-all-objects"},
            import_date="2026-07-21T00:00:00+00:00",
        )

    def _netbox_config(self) -> Dict[str, Any]:
        return {
            "url": "http://fake",
            "token": "token",
            "validate_certs": False,
            "threading": False,
            "strict_filters": True,
        }

    def _kind_endpoints(self) -> Dict[str, Dict[str, str]]:
        return {
            "Prefix": {"pynetbox_path": "ipam.prefixes"},
            "IPAddress": {"pynetbox_path": "ipam.ip_addresses"},
            "Tenant": {"pynetbox_path": "tenancy.tenants"},
            "Site": {"pynetbox_path": "dcim.sites"},
            "Role": {"pynetbox_path": "dcim.device_roles"},
            "Manufacturer": {"pynetbox_path": "dcim.manufacturers"},
            "DeviceType": {"pynetbox_path": "dcim.device_types"},
            "Device": {"pynetbox_path": "dcim.devices"},
            "Interface": {"pynetbox_path": "dcim.interfaces"},
            "CustomObject::NsmLabel": {"pynetbox_path": "plugins.custom_objects"},
        }

    def _kind_schemas(self) -> Dict[str, Dict[str, Any]]:
        return {
            "Prefix": {"writable_fields": ["prefix", "description", "status", "custom_fields"]},
            "IPAddress": {"writable_fields": ["address", "description", "status", "dns_name", "custom_fields"]},
            "Tenant": {"writable_fields": ["name", "slug", "custom_fields"], "key_fields": ["name"]},
            "Site": {"writable_fields": ["name", "slug", "custom_fields"], "key_fields": ["name"]},
            "Role": {"writable_fields": ["name", "slug", "custom_fields"], "key_fields": ["name"]},
            "Manufacturer": {"writable_fields": ["name", "slug", "custom_fields"], "key_fields": ["name"]},
            "DeviceType": {"writable_fields": ["model", "slug", "manufacturer", "custom_fields"], "key_fields": ["model"]},
            "Device": {"writable_fields": ["name", "site", "role", "device_type", "tenant", "status", "custom_fields"], "key_fields": ["name"]},
            "Interface": {"writable_fields": ["device", "name", "type", "enabled", "custom_fields"], "key_fields": ["name"]},
            "CustomObject::NsmLabel": {"writable_fields": ["name", "status", "label_type", "description", "custom_fields"], "key_fields": ["name"]},
        }

    def _kind_specs(self) -> Dict[str, Dict[str, Any]]:
        return {
            "Prefix": {
                "key": "10.10.10.0/24",
                "create_attrs": {"prefix": "10.10.10.0/24", "description": "create", "status": "active"},
                "update_attrs": {"prefix": "10.10.10.0/24", "description": "update", "status": "reserved"},
                "endpoint": lambda api: api.ipam.prefixes,
            },
            "IPAddress": {
                "key": "10.10.10.1/32",
                "create_attrs": {"address": "10.10.10.1/32", "description": "create", "dns_name": "host-a"},
                "update_attrs": {"address": "10.10.10.1/32", "description": "update", "dns_name": "host-b"},
                "endpoint": lambda api: api.ipam.ip_addresses,
            },
            "Tenant": {
                "key": "tenant-a",
                "create_attrs": {"name": "tenant-a"},
                "update_attrs": {"name": "tenant-a", "slug": "tenant-a"},
                "endpoint": lambda api: api.tenancy.tenants,
            },
            "Site": {
                "key": "site-a",
                "create_attrs": {"name": "site-a"},
                "update_attrs": {"name": "site-a", "slug": "site-a"},
                "endpoint": lambda api: api.dcim.sites,
            },
            "Role": {
                "key": "role-a",
                "create_attrs": {"name": "role-a"},
                "update_attrs": {"name": "role-a", "slug": "role-a"},
                "endpoint": lambda api: api.dcim.device_roles,
            },
            "Manufacturer": {
                "key": "manufacturer-a",
                "create_attrs": {"name": "manufacturer-a"},
                "update_attrs": {"name": "manufacturer-a", "slug": "manufacturer-a"},
                "endpoint": lambda api: api.dcim.manufacturers,
            },
            "DeviceType": {
                "key": "type-a",
                "create_attrs": {"model": "type-a", "manufacturer": "manufacturer-a"},
                "update_attrs": {"model": "type-a", "manufacturer": "manufacturer-a", "slug": "type-a"},
                "endpoint": lambda api: api.dcim.device_types,
            },
            "Device": {
                "key": "device-a",
                "create_attrs": {
                    "name": "device-a",
                    "site": "site-a",
                    "role": "role-a",
                    "device_type": "type-a",
                    "tenant": "tenant-a",
                    "status": "active",
                },
                "update_attrs": {
                    "name": "device-a",
                    "site": "site-a",
                    "role": "role-a",
                    "device_type": "type-a",
                    "tenant": "tenant-a",
                    "status": "offline",
                },
                "endpoint": lambda api: api.dcim.devices,
            },
            "Interface": {
                "key": "device-a::eth0",
                "create_attrs": {"device": "device-a", "name": "eth0", "type": "other", "enabled": True},
                "update_attrs": {"device": "device-a", "name": "eth0", "type": "virtual", "enabled": False},
                "endpoint": lambda api: api.dcim.interfaces,
            },
            "CustomObject::NsmLabel": {
                "key": "label-a",
                "create_attrs": {"name": "label-a", "status": "active", "label_type": "environment", "description": "create"},
                "update_attrs": {"name": "label-a", "status": "active", "label_type": "environment", "description": "update"},
                "endpoint": lambda api: api.plugins.custom_objects.endpoint("nsm_label"),
            },
        }


if __name__ == "__main__":
    unittest.main()
