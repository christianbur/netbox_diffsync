from __future__ import annotations

import logging
import unittest

from core.base.model import CanonicalObject
from core.commit_queue import PlannedChange
import core.netbox.snapshot as snapshot_module
import core.netbox.writer as writer_module
from core.netbox.writer import _LookupWriter, _NamedSlugWriter


class _DummyRecord:
    def __init__(self, *, endpoint: "_DummyEndpoint", fields: dict[str, object]) -> None:
        self.endpoint = endpoint
        self.fields = fields
        self.id = len(endpoint.rows) + 1
        self.updated = False

    def update(self, payload: dict[str, object]) -> None:
        self.fields.update(payload)
        self.updated = True
        self.endpoint.updated += 1

    def delete(self) -> None:
        self.endpoint.rows = [row for row in self.endpoint.rows if row.id != self.id]
        self.endpoint.deleted += 1


class _DummyEndpoint:
    def __init__(self) -> None:
        self.rows: list[_DummyRecord] = []
        self.created = 0
        self.updated = 0
        self.deleted = 0

    def get(self, **kwargs: object) -> _DummyRecord | None:
        for row in self.rows:
            if all(row.fields.get(key) == value for key, value in kwargs.items()):
                return row
        return None

    def create(self, payload: dict[str, object]) -> _DummyRecord:
        record = _DummyRecord(endpoint=self, fields=dict(payload))
        self.rows.append(record)
        self.created += 1
        return record


class TestNamedSlugWriterBase(unittest.TestCase):
    def test_named_slug_writer_handles_create_update_delete(self) -> None:
        endpoint = _DummyEndpoint()
        writer = _NamedSlugWriter(kind="Site", object_label="site")
        obj = CanonicalObject(
            kind="Site",
            key="site-a",
            attributes={"name": "site-a", "slug": "site-a"},
            sources={"test"},
        )

        writer.apply(endpoint=endpoint, change=PlannedChange(operation="create", kind="Site", key="site-a"), obj=obj, kind_schemas={})
        self.assertEqual(endpoint.created, 1)

        writer.apply(endpoint=endpoint, change=PlannedChange(operation="update", kind="Site", key="site-a"), obj=obj, kind_schemas={})
        self.assertEqual(endpoint.updated, 1)

        writer.apply(endpoint=endpoint, change=PlannedChange(operation="delete", kind="Site", key="site-a"), obj=obj, kind_schemas={})
        self.assertEqual(endpoint.deleted, 1)

    def test_lookup_writer_handles_tenant_lookup_and_update(self) -> None:
        endpoint = _DummyEndpoint()
        writer = _LookupWriter(
            kind="Tenant",
            object_label="tenant",
            payload_builder=lambda *, obj, include_identifier, kind_schemas: {
                "name": str(obj.attributes.get("name") or obj.key).strip(),
                "slug": str(obj.attributes.get("slug") or obj.key).strip(),
            },
            lookup_fields=("name", "slug"),
            current_lookup=lambda *, endpoint, change, obj, payload: endpoint.get(name=change.key),
        )
        obj = CanonicalObject(
            kind="Tenant",
            key="tenant-a",
            attributes={"name": "tenant-a", "slug": "tenant-a"},
            sources={"test"},
        )

        writer.apply(endpoint=endpoint, change=PlannedChange(operation="create", kind="Tenant", key="tenant-a"), obj=obj, kind_schemas={})
        self.assertEqual(endpoint.created, 1)

        writer.apply(endpoint=endpoint, change=PlannedChange(operation="update", kind="Tenant", key="tenant-a"), obj=obj, kind_schemas={})
        self.assertEqual(endpoint.updated, 1)

    def test_dispatch_change_routes_via_registry(self) -> None:
        called = {}

        def fake_handler(*, api, change, obj, now, kind_endpoints, kind_schemas):
            called["hit"] = True

        original_handlers = writer_module.WRITER_HANDLERS
        writer_module.WRITER_HANDLERS = {"DummyKind": fake_handler}
        try:
            writer_module._dispatch_change(
                api=object(),
                change=PlannedChange(operation="create", kind="DummyKind", key="dummy"),
                obj=None,
                now="",
                kind_endpoints={},
                kind_schemas={},
            )
        finally:
            writer_module.WRITER_HANDLERS = original_handlers

        self.assertTrue(called.get("hit"))

    def test_load_rows_from_endpoint_builds_canonical_objects(self) -> None:
        class _DummyRow:
            def __init__(self, address: str) -> None:
                self.address = address
                self.description = "desc"
                self.status = None

        class _DummyEndpoint:
            def __init__(self, rows: list[_DummyRow]) -> None:
                self.rows = rows

            def all(self, limit: int = 0) -> list[_DummyRow]:
                return list(self.rows)

        loaded: list[CanonicalObject] = []
        endpoint = _DummyEndpoint([_DummyRow("10.0.0.1")])
        snapshot_module._load_rows_from_endpoint(
            kind="IPAddress",
            endpoint=endpoint,
            loaded=loaded,
            logger=logging.getLogger("test"),
            default_sources=set(),
            key_builder=lambda row, attrs: str(getattr(row, "address", "") or ""),
            attrs_builder=lambda row: {
                "address": str(getattr(row, "address", "") or ""),
                "description": str(getattr(row, "description", "") or ""),
                "status": "",
            },
        )
        self.assertEqual(len(loaded), 1)
        self.assertEqual(loaded[0].kind, "IPAddress")
