from __future__ import annotations

import inspect
import json
from dataclasses import dataclass, field
from datetime import datetime
import re
from typing import Any, Dict, Iterable, List, Set, Tuple
import urllib.request
import urllib.error

from ..base.model import CanonicalObject
from ..commit_queue import PlannedChange
from ..schema import discover_dynamic_kind_endpoints, discover_dynamic_kind_schemas


@dataclass
class CommitApplyResult:
    attempted: bool
    applied: bool
    summary: Dict[str, int] = field(default_factory=dict)
    notes: List[str] = field(default_factory=list)


def apply_commit_queue(
    *,
    netbox_config: Dict[str, Any],
    changes: Iterable[PlannedChange],
    source_objects: Iterable[CanonicalObject],
    dry_run: bool,
    logger: Any,
) -> CommitApplyResult:
    """Apply ordered commit queue to NetBox for supported kinds."""
    if dry_run:
        return CommitApplyResult(
            attempted=False,
            applied=False,
            summary={"create": 0, "update": 0, "tombstone": 0, "delete": 0, "failed": 0, "skipped": 0},
            notes=["Dry-run active: commit queue was not applied."],
        )

    url = str(netbox_config.get("url") or "").strip()
    token = str(netbox_config.get("token") or "").strip()
    validate_certs = bool(netbox_config.get("validate_certs", False))
    threading = bool(netbox_config.get("threading", False))
    strict_filters = bool(netbox_config.get("strict_filters", True))
    max_workers = _positive_int_or_none(netbox_config.get("max_workers"))
    pagination = str(netbox_config.get("pagination") or "").strip()
    if not url or not token:
        return CommitApplyResult(
            attempted=False,
            applied=False,
            summary={"create": 0, "update": 0, "tombstone": 0, "delete": 0, "failed": 0, "skipped": 0},
            notes=["Commit queue skipped: netbox.url or netbox.token not configured."],
        )

    try:
        import pynetbox
    except Exception:
        return CommitApplyResult(
            attempted=False,
            applied=False,
            summary={"create": 0, "update": 0, "tombstone": 0, "delete": 0, "failed": 0, "skipped": 0},
            notes=["Commit queue skipped: pynetbox package not installed."],
        )

    api_kwargs: Dict[str, Any] = {
        "token": token,
        "threading": threading,
        "strict_filters": strict_filters,
        "extensions": _pynetbox_extensions(pynetbox),
    }
    if max_workers is not None:
        api_kwargs["max_workers"] = max_workers
    if pagination:
        api_kwargs["pagination"] = pagination

    api = _build_pynetbox_api_compat(pynetbox=pynetbox, url=url.rstrip("/"), api_kwargs=api_kwargs)
    api.http_session.verify = validate_certs
    kind_endpoints = discover_dynamic_kind_endpoints(netbox_config=netbox_config, logger=logger)
    kind_schemas = discover_dynamic_kind_schemas(netbox_config=netbox_config, logger=logger)
    change_list = list(changes)
    total_changes = len(change_list)
    logger.info("Commit apply started: changes=%s dry_run=%s", total_changes, dry_run)

    now = datetime.now().astimezone().isoformat(timespec="seconds")
    source_index: Dict[Tuple[str, str], CanonicalObject] = {(obj.kind, obj.key): obj for obj in source_objects}

    try:
        _ensure_lifecycle_custom_fields(
            api=api,
            source_objects=source_index.values(),
            changes=change_list,
            kind_endpoints=kind_endpoints,
        )
    except Exception as exc:
        logger.warning("Unable to ensure lifecycle custom fields globally: %s", exc)

    summary = {"create": 0, "update": 0, "tombstone": 0, "delete": 0, "failed": 0, "skipped": 0}
    notes: List[str] = []

    bulk_supported_kinds = _resolve_bulk_create_kinds(netbox_config=netbox_config)
    bulk_handled_creates, bulk_notes = _apply_bulk_creates(
        api=api,
        changes=change_list,
        source_index=source_index,
        kind_endpoints=kind_endpoints,
        kind_schemas=kind_schemas,
        supported_kinds=bulk_supported_kinds,
    )
    notes.extend(bulk_notes)
    if bulk_notes:
        logger.info("Bulk create notes: %s", bulk_notes)

    for index, change in enumerate(change_list, start=1):
        if change.operation == "create" and (change.kind, change.key) in bulk_handled_creates:
            summary["create"] = summary.get("create", 0) + 1
            if index == 1 or index % 250 == 0 or index == total_changes:
                logger.info(
                    "Commit apply progress: processed=%s/%s create=%s update=%s tombstone=%s delete=%s failed=%s",
                    index,
                    total_changes,
                    summary.get("create", 0),
                    summary.get("update", 0),
                    summary.get("tombstone", 0),
                    summary.get("delete", 0),
                    summary.get("failed", 0),
                )
            continue

        obj = source_index.get((change.kind, change.key))

        try:
            _dispatch_change(
                api=api,
                change=change,
                obj=obj,
                now=now,
                kind_endpoints=kind_endpoints,
                kind_schemas=kind_schemas,
            )
            summary[change.operation] = summary.get(change.operation, 0) + 1
        except Exception as exc:
            summary["failed"] += 1
            notes.append(f"Failed {change.operation} {change.kind}::{change.key}: {exc}")
            logger.error("Commit failed for %s %s::%s: %s", change.operation, change.kind, change.key, exc)

        if index == 1 or index % 250 == 0 or index == total_changes:
            logger.info(
                "Commit apply progress: processed=%s/%s create=%s update=%s tombstone=%s delete=%s failed=%s",
                index,
                total_changes,
                summary.get("create", 0),
                summary.get("update", 0),
                summary.get("tombstone", 0),
                summary.get("delete", 0),
                summary.get("failed", 0),
            )

    applied = summary["create"] + summary["update"] + summary["tombstone"] + summary["delete"] > 0
    logger.info("Commit apply finished: applied=%s summary=%s", applied, summary)
    return CommitApplyResult(attempted=True, applied=applied, summary=summary, notes=notes)


WRITER_HANDLERS: Dict[str, Any] = {}


def _dispatch_change(*, api: Any, change: PlannedChange, obj: CanonicalObject | None, now: str, kind_endpoints: Dict[str, Dict[str, str]], kind_schemas: Dict[str, Dict[str, Any]]) -> None:
    handler = WRITER_HANDLERS.get(change.kind)
    if handler is None:
        raise ValueError(f"unsupported kind for write: {change.kind}")

    kwargs: Dict[str, Any] = {}
    try:
        signature = inspect.signature(handler)
    except (TypeError, ValueError):
        signature = None

    if signature is not None:
        parameters = signature.parameters
        if any(parameter.kind == inspect.Parameter.VAR_KEYWORD for parameter in parameters.values()):
            handler(api=api, change=change, obj=obj, now=now, kind_endpoints=kind_endpoints, kind_schemas=kind_schemas)
            return

        for name in ("api", "change", "obj", "now", "kind_endpoints", "kind_schemas"):
            if name in parameters:
                kwargs[name] = {
                    "api": api,
                    "change": change,
                    "obj": obj,
                    "now": now,
                    "kind_endpoints": kind_endpoints,
                    "kind_schemas": kind_schemas,
                }[name]

        handler(**kwargs)
        return

    handler(api=api, change=change, obj=obj, now=now, kind_endpoints=kind_endpoints, kind_schemas=kind_schemas)


class _GenericWriter:
    def __init__(
        self,
        *,
        kind: str,
        object_label: str,
        payload_builder: Any,
        lookup_fields: Tuple[str, ...],
        change_key_field: str | None = None,
        current_lookup: Any | None = None,
        payload_kwargs: Dict[str, Any] | None = None,
    ) -> None:
        self.kind = kind
        self.object_label = object_label
        self.payload_builder = payload_builder
        self.lookup_fields = lookup_fields
        self.change_key_field = change_key_field or (lookup_fields[0] if lookup_fields else None)
        self.current_lookup = current_lookup
        self.payload_kwargs = dict(payload_kwargs or {})

    def _lookup_payload(self, *, obj: CanonicalObject | None, include_identifier: bool, kind_schemas: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
        if obj is None:
            return {}
        return self.payload_builder(obj=obj, include_identifier=include_identifier, kind_schemas=kind_schemas, **self.payload_kwargs)

    def _resolve_existing(self, *, endpoint: Any, payload: Dict[str, Any], obj: CanonicalObject | None, change: PlannedChange) -> Any:
        if self.current_lookup is not None:
            return self.current_lookup(endpoint=endpoint, change=change, obj=obj, payload=payload)

        for field in self.lookup_fields:
            value = str(payload.get(field) or "").strip()
            if not value:
                continue
            existing = endpoint.get(**{field: value})
            if existing is not None:
                return existing
        return None

    def _resolve_current(self, *, endpoint: Any, change: PlannedChange, obj: CanonicalObject | None, payload: Dict[str, Any]) -> Any:
        if self.current_lookup is not None:
            return self.current_lookup(endpoint=endpoint, change=change, obj=obj, payload=payload)

        if self.change_key_field and change.key is not None:
            existing = endpoint.get(**{self.change_key_field: change.key})
            if existing is not None:
                return existing

        for field in self.lookup_fields:
            value = str(payload.get(field) or "").strip()
            if not value:
                continue
            existing = endpoint.get(**{field: value})
            if existing is not None:
                return existing
        return None

    def _apply_create(self, *, endpoint: Any, obj: CanonicalObject | None, kind_schemas: Dict[str, Dict[str, Any]]) -> None:
        if obj is None:
            raise ValueError("missing source object for create")
        payload = self._lookup_payload(obj=obj, include_identifier=True, kind_schemas=kind_schemas)
        existing = self._resolve_existing(endpoint=endpoint, payload=payload, obj=obj, change=PlannedChange(operation="create", kind=self.kind, key=obj.key))
        if existing is not None:
            _update_with_custom_field_fallback(current=existing, payload=self._lookup_payload(obj=obj, include_identifier=False, kind_schemas=kind_schemas))
            return
        try:
            _create_with_custom_field_fallback(endpoint=endpoint, payload=payload)
        except Exception as exc:
            if not _is_unique_constraint_error(exc):
                raise
            existing = self._resolve_existing(endpoint=endpoint, payload=payload, obj=obj, change=PlannedChange(operation="create", kind=self.kind, key=obj.key))
            if existing is None:
                raise
            _update_with_custom_field_fallback(current=existing, payload=self._lookup_payload(obj=obj, include_identifier=False, kind_schemas=kind_schemas))

    def _apply_update_or_delete(self, *, endpoint: Any, change: PlannedChange, obj: CanonicalObject | None, kind_schemas: Dict[str, Dict[str, Any]]) -> None:
        payload = self._lookup_payload(obj=obj, include_identifier=True, kind_schemas=kind_schemas)
        current = self._resolve_current(endpoint=endpoint, change=change, obj=obj, payload=payload)
        if current is None:
            if change.operation in {"tombstone", "delete"}:
                return
            raise ValueError(f"destination {self.object_label} not found")

        if change.operation == "update":
            if obj is None:
                raise ValueError("missing source object for update")
            update_payload = self._lookup_payload(obj=obj, include_identifier=False, kind_schemas=kind_schemas)
            if update_payload:
                _update_with_custom_field_fallback(current=current, payload=update_payload)
            return

        if change.operation == "tombstone":
            return

        if change.operation == "delete":
            _delete_object(current=current)
            return

    def apply(self, *, endpoint: Any, change: PlannedChange, obj: CanonicalObject | None, kind_schemas: Dict[str, Dict[str, Any]]) -> None:
        if change.operation == "create":
            self._apply_create(endpoint=endpoint, obj=obj, kind_schemas=kind_schemas)
            return
        self._apply_update_or_delete(endpoint=endpoint, change=change, obj=obj, kind_schemas=kind_schemas)


def _apply_ip_address(*, api: Any, change: PlannedChange, obj: CanonicalObject | None, now: str, kind_endpoints: Dict[str, Dict[str, str]], kind_schemas: Dict[str, Dict[str, Any]]) -> None:
    endpoint = _require_dynamic_endpoint(api=api, kind="IPAddress", kind_endpoints=kind_endpoints)
    _GenericWriter(
        kind="IPAddress",
        object_label="ip address",
        payload_builder=_ip_payload,
        lookup_fields=("address",),
        change_key_field="address",
        payload_kwargs={"api": api, "kind_endpoints": kind_endpoints},
    ).apply(endpoint=endpoint, change=change, obj=obj, kind_schemas=kind_schemas)


def _apply_prefix(*, api: Any, change: PlannedChange, obj: CanonicalObject | None, now: str, kind_endpoints: Dict[str, Dict[str, str]], kind_schemas: Dict[str, Dict[str, Any]]) -> None:
    endpoint = _require_dynamic_endpoint(api=api, kind="Prefix", kind_endpoints=kind_endpoints)
    _GenericWriter(
        kind="Prefix",
        object_label="prefix",
        payload_builder=_prefix_payload,
        lookup_fields=("prefix",),
        change_key_field="prefix",
    ).apply(endpoint=endpoint, change=change, obj=obj, kind_schemas=kind_schemas)


def _apply_tenant(*, api: Any, change: PlannedChange, obj: CanonicalObject | None, kind_endpoints: Dict[str, Dict[str, str]], kind_schemas: Dict[str, Dict[str, Any]]) -> None:
    endpoint = _require_dynamic_endpoint(api=api, kind="Tenant", kind_endpoints=kind_endpoints)
    _GenericWriter(
        kind="Tenant",
        object_label="tenant",
        payload_builder=_tenant_payload,
        lookup_fields=("name", "slug"),
        change_key_field="name",
        current_lookup=lambda *, endpoint, change, obj, payload: endpoint.get(name=change.key) if change.key is not None else None,
    ).apply(endpoint=endpoint, change=change, obj=obj, kind_schemas=kind_schemas)


class _LookupWriter(_GenericWriter):
    def __init__(
        self,
        *,
        kind: str,
        object_label: str,
        payload_builder: Any,
        lookup_fields: Tuple[str, ...],
        current_lookup: Any | None = None,
    ) -> None:
        super().__init__(
            kind=kind,
            object_label=object_label,
            payload_builder=payload_builder,
            lookup_fields=lookup_fields,
            change_key_field=None,
            current_lookup=current_lookup,
            payload_kwargs={},
        )

    def _resolve_current(self, *, endpoint: Any, change: PlannedChange, obj: CanonicalObject | None, payload: Dict[str, Any]) -> Any:
        if self.current_lookup is not None:
            return self.current_lookup(endpoint=endpoint, change=change, obj=obj, payload=payload)

        current = endpoint.get(name=change.key)
        if current is None and obj is not None:
            for field in self.lookup_fields:
                value = str(payload.get(field) or "").strip()
                if not value:
                    continue
                current = endpoint.get(**{field: value})
                if current is not None:
                    break
        return current


class _NamedSlugWriter(_GenericWriter):
    def __init__(self, *, kind: str, object_label: str) -> None:
        super().__init__(
            kind=kind,
            object_label=object_label,
            payload_builder=lambda *, obj, include_identifier, kind_schemas: _named_slug_payload(
                obj=obj,
                include_identifier=include_identifier,
                kind=kind,
                kind_schemas=kind_schemas,
            ),
            lookup_fields=("name", "slug"),
            change_key_field="name",
            current_lookup=None,
            payload_kwargs={},
        )

    def _resolve_existing(self, *, endpoint: Any, payload: Dict[str, Any], obj: CanonicalObject | None, change: PlannedChange) -> Any:
        existing = endpoint.get(name=str(payload.get("name") or ""))
        if existing is None:
            slug = str(payload.get("slug") or "").strip()
            if slug:
                existing = endpoint.get(slug=slug)
        return existing

    def _resolve_current(self, *, endpoint: Any, change: PlannedChange, obj: CanonicalObject | None, payload: Dict[str, Any]) -> Any:
        current = endpoint.get(name=change.key)
        if current is None and obj is not None:
            slug = str(payload.get("slug") or "").strip()
            if slug:
                current = endpoint.get(slug=slug)
        return current


def _apply_site(*, api: Any, change: PlannedChange, obj: CanonicalObject | None, kind_endpoints: Dict[str, Dict[str, str]], kind_schemas: Dict[str, Dict[str, Any]]) -> None:
    endpoint = _require_dynamic_endpoint(api=api, kind="Site", kind_endpoints=kind_endpoints)
    _NamedSlugWriter(kind="Site", object_label="site").apply(endpoint=endpoint, change=change, obj=obj, kind_schemas=kind_schemas)


def _apply_role(*, api: Any, change: PlannedChange, obj: CanonicalObject | None, kind_endpoints: Dict[str, Dict[str, str]], kind_schemas: Dict[str, Dict[str, Any]]) -> None:
    endpoint = _require_dynamic_endpoint(api=api, kind="Role", kind_endpoints=kind_endpoints)
    _NamedSlugWriter(kind="Role", object_label="role").apply(endpoint=endpoint, change=change, obj=obj, kind_schemas=kind_schemas)


def _apply_manufacturer(*, api: Any, change: PlannedChange, obj: CanonicalObject | None, kind_endpoints: Dict[str, Dict[str, str]], kind_schemas: Dict[str, Dict[str, Any]]) -> None:
    endpoint = _require_dynamic_endpoint(api=api, kind="Manufacturer", kind_endpoints=kind_endpoints)
    _NamedSlugWriter(kind="Manufacturer", object_label="manufacturer").apply(endpoint=endpoint, change=change, obj=obj, kind_schemas=kind_schemas)


def _apply_device_type(*, api: Any, change: PlannedChange, obj: CanonicalObject | None, kind_endpoints: Dict[str, Dict[str, str]], kind_schemas: Dict[str, Dict[str, Any]]) -> None:
    endpoint = _require_dynamic_endpoint(api=api, kind="DeviceType", kind_endpoints=kind_endpoints)

    if change.operation == "create":
        if obj is None:
            raise ValueError("missing source object for create")
        payload = _device_type_payload(api=api, obj=obj, include_identifier=True, kind_endpoints=kind_endpoints, kind_schemas=kind_schemas)
        existing = endpoint.get(model=str(payload.get("model") or ""))
        if existing is not None:
            _update_with_custom_field_fallback(current=existing, payload=_device_type_payload(api=api, obj=obj, include_identifier=False, kind_endpoints=kind_endpoints, kind_schemas=kind_schemas))
            return
        try:
            _create_with_custom_field_fallback(endpoint=endpoint, payload=payload)
        except Exception as exc:
            if not _is_unique_constraint_error(exc):
                raise
            existing = endpoint.get(model=str(payload.get("model") or obj.key))
            if existing is None:
                slug = str(payload.get("slug") or "").strip()
                if slug:
                    existing = endpoint.get(slug=slug)
            if existing is None:
                raise
            _update_with_custom_field_fallback(current=existing, payload=_device_type_payload(api=api, obj=obj, include_identifier=False, kind_endpoints=kind_endpoints, kind_schemas=kind_schemas))
        return

    current = endpoint.get(model=change.key)
    if current is None and obj is not None:
        payload = _device_type_payload(api=api, obj=obj, include_identifier=True, kind_endpoints=kind_endpoints, kind_schemas=kind_schemas)
        slug = str(payload.get("slug") or "").strip()
        if slug:
            current = endpoint.get(slug=slug)

    if current is None:
        if change.operation in {"tombstone", "delete"}:
            return
        raise ValueError("destination object not found")

    if change.operation == "update":
        if obj is None:
            raise ValueError("missing source object for update")
        payload = _device_type_payload(api=api, obj=obj, include_identifier=False, kind_endpoints=kind_endpoints, kind_schemas=kind_schemas)
        if payload:
            _update_with_custom_field_fallback(current=current, payload=payload)
        return

    if change.operation == "tombstone":
        return

    if change.operation == "delete":
        _delete_object(current=current)
        return


def _apply_device(*, api: Any, change: PlannedChange, obj: CanonicalObject | None, kind_endpoints: Dict[str, Dict[str, str]], kind_schemas: Dict[str, Dict[str, Any]]) -> None:
    endpoint = _require_dynamic_endpoint(api=api, kind="Device", kind_endpoints=kind_endpoints)

    if change.operation == "create":
        if obj is None:
            raise ValueError("missing source object for create")
        payload = _device_payload(api=api, obj=obj, include_identifier=True, kind_endpoints=kind_endpoints, kind_schemas=kind_schemas)
        existing = endpoint.get(name=str(payload.get("name") or obj.key))
        if existing is not None:
            _update_with_custom_field_fallback(current=existing, payload=_device_payload(api=api, obj=obj, include_identifier=False, kind_endpoints=kind_endpoints, kind_schemas=kind_schemas))
            return
        _create_with_custom_field_fallback(endpoint=endpoint, payload=payload)
        return

    current = endpoint.get(name=change.key)
    if current is None:
        if change.operation in {"tombstone", "delete"}:
            return
        raise ValueError("destination object not found")

    if change.operation == "update":
        if obj is None:
            raise ValueError("missing source object for update")
        payload = _device_payload(api=api, obj=obj, include_identifier=False, kind_endpoints=kind_endpoints, kind_schemas=kind_schemas)
        if payload:
            _update_with_custom_field_fallback(current=current, payload=payload)
        return

    if change.operation == "tombstone":
        return

    if change.operation == "delete":
        _delete_object(current=current)
        return


def _apply_interface(*, api: Any, change: PlannedChange, obj: CanonicalObject | None, kind_endpoints: Dict[str, Dict[str, str]], kind_schemas: Dict[str, Dict[str, Any]]) -> None:
    endpoint = _require_dynamic_endpoint(api=api, kind="Interface", kind_endpoints=kind_endpoints)

    if change.operation == "create":
        if obj is None:
            raise ValueError("missing source object for create")
        payload = _interface_payload(api=api, obj=obj, include_identifier=True, kind_endpoints=kind_endpoints, kind_schemas=kind_schemas)
        existing = None
        device_id = payload.get("device")
        interface_name = str(payload.get("name") or obj.key).strip()
        if device_id and interface_name:
            existing = endpoint.get(device_id=device_id, name=interface_name)
        if existing is not None:
            _update_with_custom_field_fallback(current=existing, payload=_interface_payload(api=api, obj=obj, include_identifier=False, kind_endpoints=kind_endpoints, kind_schemas=kind_schemas))
            return
        _create_with_custom_field_fallback(endpoint=endpoint, payload=payload)
        return

    current = None
    if obj is not None:
        attrs = obj.attributes
        device_name = str(attrs.get("device") or "").strip()
        interface_name = str(attrs.get("name") or obj.key).strip()
        if device_name and interface_name:
            device_id = _resolve_reference_id(api=api, ref_kind="Device", value=device_name, kind_endpoints=kind_endpoints, kind_schemas=kind_schemas)
            current = endpoint.get(device_id=device_id, name=interface_name)
    if current is None and change.operation == "delete":
        device_name, interface_name = _parse_interface_key(change.key)
        if device_name and interface_name:
            device_id = _resolve_reference_id(api=api, ref_kind="Device", value=device_name, kind_endpoints=kind_endpoints, kind_schemas=kind_schemas)
            current = endpoint.get(device_id=device_id, name=interface_name)

    if current is None:
        if change.operation in {"tombstone", "delete"}:
            return
        raise ValueError("destination object not found")

    if change.operation == "update":
        if obj is None:
            raise ValueError("missing source object for update")
        payload = _interface_payload(api=api, obj=obj, include_identifier=False, kind_endpoints=kind_endpoints, kind_schemas=kind_schemas)
        if payload:
            _update_with_custom_field_fallback(current=current, payload=payload)
        return

    if change.operation == "tombstone":
        return

    if change.operation == "delete":
        _delete_object(current=current)
        return


def _apply_nsm_label(*, api: Any, change: PlannedChange, obj: CanonicalObject | None, kind_schemas: Dict[str, Dict[str, Any]]) -> None:
    endpoint = _custom_object_endpoint(api=api, slug="nsm_label")
    if endpoint is None:
        _apply_nsm_label_via_http(api=api, change=change, obj=obj, kind_schemas=kind_schemas)
        return
    _apply_nsm_label_via_endpoint(endpoint=endpoint, change=change, obj=obj, kind_schemas=kind_schemas)


def _apply_nsm_label_via_http(*, api: Any, change: PlannedChange, obj: CanonicalObject | None, kind_schemas: Dict[str, Dict[str, Any]]) -> None:
    if change.operation == "create":
        if obj is None:
            raise ValueError("missing source object for create")
        payload = _nsm_label_payload(obj=obj, include_identifier=True, kind_schemas=kind_schemas)
        _write_custom_object_via_http(api=api, slug="nsm_label", payload=payload, method="post")
        return

    if change.operation in {"update", "delete"}:
        payload = _nsm_label_payload(obj=obj, include_identifier=False, kind_schemas=kind_schemas) if obj is not None else {}
        _write_custom_object_via_http(api=api, slug="nsm_label", payload=payload, method="patch")
        return

    if change.operation in {"tombstone"}:
        return


def _apply_nsm_label_via_endpoint(*, endpoint: Any, change: PlannedChange, obj: CanonicalObject | None, kind_schemas: Dict[str, Dict[str, Any]]) -> None:
    if change.operation == "create":
        if obj is None:
            raise ValueError("missing source object for create")
        payload = _nsm_label_payload(obj=obj, include_identifier=True, kind_schemas=kind_schemas)
        existing = endpoint.get(name=str(payload.get("name") or obj.key))
        if existing is not None:
            _update_with_custom_field_fallback(current=existing, payload=_nsm_label_payload(obj=obj, include_identifier=False, kind_schemas=kind_schemas))
            return
        _create_with_custom_field_fallback(endpoint=endpoint, payload=payload)
        return

    current = endpoint.get(name=change.key)
    if current is None:
        if change.operation in {"tombstone", "delete"}:
            return
        raise ValueError("destination object not found")

    if change.operation == "update":
        if obj is None:
            raise ValueError("missing source object for update")
        payload = _nsm_label_payload(obj=obj, include_identifier=False, kind_schemas=kind_schemas)
        if payload:
            _update_with_custom_field_fallback(current=current, payload=payload)
        return

    if change.operation == "tombstone":
        return

    if change.operation == "delete":
        _delete_object(current=current)
        return


WRITER_HANDLERS.update({
    "IPAddress": _apply_ip_address,
    "Prefix": _apply_prefix,
    "Tenant": _apply_tenant,
    "Site": _apply_site,
    "Role": _apply_role,
    "Manufacturer": _apply_manufacturer,
    "DeviceType": _apply_device_type,
    "Device": _apply_device,
    "Interface": _apply_interface,
    "CustomObject::NsmLabel": _apply_nsm_label,
})


def _ip_payload(*, api: Any, obj: CanonicalObject, include_identifier: bool, kind_endpoints: Dict[str, Dict[str, str]], kind_schemas: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    attrs = obj.attributes
    payload: Dict[str, Any] = {}

    if include_identifier:
        payload["address"] = attrs.get("address") or obj.key

    if "description" in attrs:
        payload["description"] = attrs.get("description")
    if "status" in attrs and attrs.get("status"):
        payload["status"] = attrs.get("status")
    if "dns_name" in attrs and attrs.get("dns_name"):
        payload["dns_name"] = attrs.get("dns_name")
    tenant_name = str(attrs.get("tenant") or "").strip()
    if tenant_name:
        payload["tenant"] = _resolve_reference_id(
            api=api,
            ref_kind="Tenant",
            value=tenant_name,
            kind_endpoints=kind_endpoints,
            kind_schemas=kind_schemas,
        )
    interface_ref = attrs.get("interface") or {}
    if isinstance(interface_ref, dict):
        device_name = str(interface_ref.get("device") or "").strip()
        interface_name = str(interface_ref.get("name") or "").strip()
        if device_name and interface_name:
            device_id = _resolve_reference_id(
                api=api,
                ref_kind="Device",
                value=device_name,
                kind_endpoints=kind_endpoints,
                kind_schemas=kind_schemas,
            )
            interface_endpoint = _require_dynamic_endpoint(api=api, kind="Interface", kind_endpoints=kind_endpoints)
            interface_obj = interface_endpoint.get(device_id=device_id, name=interface_name)
            if interface_obj is None:
                raise ValueError(f"missing referenced interface: device={device_name}, name={interface_name}")
            payload["assigned_object_type"] = "dcim.interface"
            payload["assigned_object_id"] = _extract_object_id(interface_obj)

    _set_lifecycle_custom_fields(payload=payload, obj=obj)
    return _finalize_payload(kind="IPAddress", payload=payload, include_identifier=include_identifier, kind_schemas=kind_schemas)


def _prefix_payload(*, obj: CanonicalObject, include_identifier: bool, kind_schemas: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    attrs = obj.attributes
    payload: Dict[str, Any] = {}

    if include_identifier:
        payload["prefix"] = attrs.get("prefix") or obj.key

    if "description" in attrs:
        payload["description"] = attrs.get("description")
    if "status" in attrs and attrs.get("status"):
        payload["status"] = attrs.get("status")

    _set_lifecycle_custom_fields(payload=payload, obj=obj)
    return _finalize_payload(kind="Prefix", payload=payload, include_identifier=include_identifier, kind_schemas=kind_schemas)


def _tenant_payload(*, obj: CanonicalObject, include_identifier: bool, kind_schemas: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    attrs = obj.attributes
    name = str(attrs.get("name") or obj.key).strip()
    slug = _slugify(str(attrs.get("slug") or name))

    payload: Dict[str, Any] = {}
    if include_identifier:
        payload["name"] = name
        payload["slug"] = slug
        _set_lifecycle_custom_fields(payload=payload, obj=obj)
        return _finalize_payload(kind="Tenant", payload=payload, include_identifier=include_identifier, kind_schemas=kind_schemas)

    if name:
        payload["name"] = name
    if slug:
        payload["slug"] = slug
    _set_lifecycle_custom_fields(payload=payload, obj=obj)
    return _finalize_payload(kind="Tenant", payload=payload, include_identifier=include_identifier, kind_schemas=kind_schemas)


def _named_slug_payload(*, obj: CanonicalObject, include_identifier: bool, kind: str, kind_schemas: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    attrs = obj.attributes
    name = str(attrs.get("name") or obj.key).strip()
    slug = _slugify(str(attrs.get("slug") or name))
    payload: Dict[str, Any] = {}
    if name:
        payload["name"] = name
    if slug:
        payload["slug"] = slug
    _set_lifecycle_custom_fields(payload=payload, obj=obj)
    return _finalize_payload(kind=kind, payload=payload, include_identifier=include_identifier, kind_schemas=kind_schemas)


def _device_type_payload(*, api: Any, obj: CanonicalObject, include_identifier: bool, kind_endpoints: Dict[str, Dict[str, str]], kind_schemas: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    attrs = obj.attributes
    model = str(attrs.get("model") or obj.key).strip()
    slug = _slugify(str(attrs.get("slug") or model))
    manufacturer_name = str(attrs.get("manufacturer") or "").strip()

    payload: Dict[str, Any] = {}
    if model:
        payload["model"] = model
    if slug:
        payload["slug"] = slug
    if manufacturer_name:
        payload["manufacturer"] = _resolve_reference_id(
            api=api,
            ref_kind="Manufacturer",
            value=manufacturer_name,
            kind_endpoints=kind_endpoints,
            kind_schemas=kind_schemas,
        )
    _set_lifecycle_custom_fields(payload=payload, obj=obj)
    return _finalize_payload(kind="DeviceType", payload=payload, include_identifier=include_identifier, kind_schemas=kind_schemas)


def _device_payload(*, api: Any, obj: CanonicalObject, include_identifier: bool, kind_endpoints: Dict[str, Dict[str, str]], kind_schemas: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    attrs = obj.attributes
    name = str(attrs.get("name") or obj.key).strip()
    site_name = str(attrs.get("site") or "").strip()
    role_name = str(attrs.get("role") or "").strip()
    device_type_name = str(attrs.get("device_type") or "").strip()
    status = str(attrs.get("status") or "").strip()

    payload: Dict[str, Any] = {}
    if include_identifier and name:
        payload["name"] = name
    elif name:
        payload["name"] = name

    if site_name:
        payload["site"] = _resolve_reference_id(api=api, ref_kind="Site", value=site_name, kind_endpoints=kind_endpoints, kind_schemas=kind_schemas)
    if role_name:
        payload["role"] = _resolve_reference_id(api=api, ref_kind="Role", value=role_name, kind_endpoints=kind_endpoints, kind_schemas=kind_schemas)
    if device_type_name:
        payload["device_type"] = _resolve_reference_id(api=api, ref_kind="DeviceType", value=device_type_name, kind_endpoints=kind_endpoints, kind_schemas=kind_schemas)
    tenant_name = str(attrs.get("tenant") or "").strip()
    if tenant_name:
        payload["tenant"] = _resolve_reference_id(api=api, ref_kind="Tenant", value=tenant_name, kind_endpoints=kind_endpoints, kind_schemas=kind_schemas)
    if status:
        payload["status"] = status
    _set_lifecycle_custom_fields(payload=payload, obj=obj)
    return _finalize_payload(kind="Device", payload=payload, include_identifier=include_identifier, kind_schemas=kind_schemas)


def _interface_payload(*, api: Any, obj: CanonicalObject, include_identifier: bool, kind_endpoints: Dict[str, Dict[str, str]], kind_schemas: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    attrs = obj.attributes
    device_name = str(attrs.get("device") or "").strip()
    interface_name = str(attrs.get("name") or obj.key).strip()
    interface_type = str(attrs.get("type") or "other").strip() or "other"

    payload: Dict[str, Any] = {}
    if device_name:
        payload["device"] = _resolve_reference_id(api=api, ref_kind="Device", value=device_name, kind_endpoints=kind_endpoints, kind_schemas=kind_schemas)
    if interface_name:
        payload["name"] = interface_name
    if interface_type:
        payload["type"] = interface_type
    if "enabled" in attrs:
        payload["enabled"] = bool(attrs.get("enabled"))
    _set_lifecycle_custom_fields(payload=payload, obj=obj)
    return _finalize_payload(kind="Interface", payload=payload, include_identifier=include_identifier, kind_schemas=kind_schemas)


def _nsm_label_payload(*, obj: CanonicalObject, include_identifier: bool, kind_schemas: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    attrs = obj.attributes
    name = str(attrs.get("name") or obj.key).strip()

    payload: Dict[str, Any] = {}
    if include_identifier and name:
        payload["name"] = name
    elif name:
        payload["name"] = name

    status = str(attrs.get("status") or "").strip()
    if status:
        payload["status"] = status

    label_type = str(attrs.get("label_type") or "").strip()
    if label_type:
        payload["label_type"] = label_type

    for field_name in ["description", "color", "comments"]:
        if field_name in attrs:
            payload[field_name] = attrs.get(field_name)

    _set_lifecycle_custom_fields(payload=payload, obj=obj)
    return _finalize_payload(kind="CustomObject::NsmLabel", payload=payload, include_identifier=include_identifier, kind_schemas=kind_schemas)


def _resolve_bulk_create_kinds(*, netbox_config: Dict[str, Any]) -> Set[str]:
    if not bool(netbox_config.get("bulk_create", False)):
        return set()

    configured = netbox_config.get("bulk_create_kinds")
    if isinstance(configured, list):
        return {str(item).strip() for item in configured if str(item).strip()}

    # Default only to Prefix. Lookup-style singleton objects like Tenant/Site/Role/
    # Manufacturer often already exist and bulk create mostly adds duplicate-conflict
    # noise with no throughput benefit.
    return {"Prefix"}


def _apply_bulk_creates(
    *,
    api: Any,
    changes: List[PlannedChange],
    source_index: Dict[Tuple[str, str], CanonicalObject],
    kind_endpoints: Dict[str, Dict[str, str]],
    kind_schemas: Dict[str, Dict[str, Any]],
    supported_kinds: Set[str],
) -> Tuple[Set[Tuple[str, str]], List[str]]:
    if not supported_kinds:
        return set(), []

    grouped: Dict[str, List[PlannedChange]] = {}
    for change in changes:
        if change.operation != "create":
            continue
        if change.kind not in supported_kinds:
            continue
        grouped.setdefault(change.kind, []).append(change)

    handled: Set[Tuple[str, str]] = set()
    notes: List[str] = []

    for kind, kind_changes in grouped.items():
        payloads: List[Dict[str, Any]] = []
        eligible: List[PlannedChange] = []
        for change in kind_changes:
            obj = source_index.get((change.kind, change.key))
            if obj is None:
                continue
            payload = _bulk_create_payload_for_kind(
                kind=kind,
                obj=obj,
                kind_schemas=kind_schemas,
            )
            if payload is None:
                continue
            payloads.append(payload)
            eligible.append(change)

        if not payloads:
            continue

        endpoint = _require_dynamic_endpoint(api=api, kind=kind, kind_endpoints=kind_endpoints)
        try:
            endpoint.create(payloads)
            for change in eligible:
                handled.add((change.kind, change.key))
            notes.append(f"Bulk create applied for kind={kind}, objects={len(eligible)}")
        except Exception as exc:
            notes.append(f"Bulk create fallback for kind={kind}: {exc}")

    return handled, notes


def _bulk_create_payload_for_kind(
    *,
    kind: str,
    obj: CanonicalObject,
    kind_schemas: Dict[str, Dict[str, Any]],
) -> Dict[str, Any] | None:
    if kind == "Prefix":
        return _prefix_payload(obj=obj, include_identifier=True, kind_schemas=kind_schemas)
    if kind == "Tenant":
        return _tenant_payload(obj=obj, include_identifier=True, kind_schemas=kind_schemas)
    if kind in {"Site", "Role", "Manufacturer"}:
        return _named_slug_payload(obj=obj, include_identifier=True, kind=kind, kind_schemas=kind_schemas)
    return None


def _delete_object(*, current: Any) -> None:
    delete_fn = getattr(current, "delete", None)
    if not callable(delete_fn):
        raise ValueError("destination object does not support delete")
    delete_fn()


def _parse_interface_key(value: str) -> Tuple[str, str]:
    text = str(value or "").strip()
    if "::" not in text:
        return "", ""
    device_name, interface_name = text.split("::", 1)
    return device_name.strip(), interface_name.strip()


def _create_with_custom_field_fallback(*, endpoint: Any, payload: Dict[str, Any]) -> None:
    endpoint.create(payload)


def _write_custom_object_via_http(*, api: Any, slug: str, payload: Dict[str, Any], method: str) -> None:
    session = getattr(api, "http_session", None)

    base_url = str(getattr(api, "base_url", "") or "").rstrip("/")
    token = str(getattr(api, "token", "") or "").strip()
    if not base_url:
        raise ValueError("netbox api has no base_url")

    base_url = base_url[:-4] if base_url.endswith("/api") else base_url
    url = f"{base_url}/api/plugins/custom-objects/{slug}/"
    headers = {"Authorization": f"Token {token}", "Content-Type": "application/json"}
    request_kwargs = {"headers": headers, "timeout": 30}

    if method.upper() == "PATCH":
        if session is not None and hasattr(session, "patch"):
            response = session.patch(url, json=payload, **request_kwargs)
            if hasattr(response, "raise_for_status"):
                response.raise_for_status()
            return
    else:
        if session is not None and hasattr(session, "post"):
            response = session.post(url, json=payload, **request_kwargs)
            if hasattr(response, "raise_for_status"):
                response.raise_for_status()
            return

    data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"http error {exc.code}") from exc


def _update_with_custom_field_fallback(*, current: Any, payload: Dict[str, Any]) -> None:
    current.update(payload)


def _finalize_payload(
    *,
    kind: str,
    payload: Dict[str, Any],
    include_identifier: bool,
    kind_schemas: Dict[str, Dict[str, Any]],
) -> Dict[str, Any]:
    schema = kind_schemas.get(kind) or {}
    writable_fields = set(schema.get("writable_fields") or [])
    required_create_fields = [str(field).strip() for field in (schema.get("required_create_fields") or []) if str(field).strip()]

    filtered = dict(payload)
    if writable_fields:
        filtered = {key: value for key, value in filtered.items() if key in writable_fields or key == "custom_fields"}

    if include_identifier:
        missing = [field for field in required_create_fields if field not in filtered or filtered.get(field) in [None, "", []]]
        if missing:
            raise ValueError(f"missing required create fields for {kind}: {', '.join(missing)}")

    return filtered


def _slugify(value: str) -> str:
    text = value.strip().lower()
    text = re.sub(r"[^a-z0-9]+", "-", text)
    return text.strip("-")


def _require_lookup(endpoint: Any, *, label: str, **kwargs: Any) -> Any:
    obj = endpoint.get(**kwargs)
    if obj is None:
        field_text = ", ".join(f"{key}={value}" for key, value in kwargs.items())
        raise ValueError(f"missing referenced {label}: {field_text}")
    return _extract_object_id(obj)


def _extract_object_id(obj: Any) -> Any:
    if obj is None:
        raise ValueError("referenced object is None")

    if isinstance(obj, (int, str)):
        value = str(obj).strip()
        if value:
            return obj

    if isinstance(obj, dict):
        for key in ["id", "pk", "value"]:
            value = obj.get(key)
            if value not in [None, ""]:
                return value

    for attr in ["id", "pk", "value"]:
        try:
            value = getattr(obj, attr)
        except Exception:
            value = None
        if value not in [None, ""]:
            return value

    serialize = getattr(obj, "serialize", None)
    if callable(serialize):
        try:
            payload = serialize()
        except Exception:
            payload = None
        if isinstance(payload, dict):
            for key in ["id", "pk", "value"]:
                value = payload.get(key)
                if value not in [None, ""]:
                    return value

    raise ValueError('object has no attribute "id"')


def _resolve_reference_id(
    *,
    api: Any,
    ref_kind: str,
    value: Any,
    kind_endpoints: Dict[str, Dict[str, str]],
    kind_schemas: Dict[str, Dict[str, Any]],
) -> Any:
    endpoint = _require_dynamic_endpoint(api=api, kind=ref_kind, kind_endpoints=kind_endpoints)
    lookup_kwargs = _reference_lookup_kwargs(ref_kind=ref_kind, value=value, kind_schemas=kind_schemas)
    return _require_lookup(endpoint, label=ref_kind.lower(), **lookup_kwargs)


def _reference_lookup_kwargs(*, ref_kind: str, value: Any, kind_schemas: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    schema = kind_schemas.get(ref_kind) or {}
    key_fields = [str(field).strip() for field in (schema.get("key_fields") or []) if str(field).strip()]

    if isinstance(value, dict):
        kwargs = {field: value.get(field) for field in key_fields if value.get(field) not in [None, "", []]}
        if kwargs:
            return kwargs
        if value.get("name") not in [None, "", []]:
            return {"name": value.get("name")}
        if value.get("model") not in [None, "", []]:
            return {"model": value.get("model")}

    text = str(value or "").strip()
    if not text:
        raise ValueError(f"missing referenced value for kind: {ref_kind}")

    lookup_field = key_fields[0] if key_fields else "name"
    return {lookup_field: text}


def _is_unique_constraint_error(exc: Exception) -> bool:
    text = str(exc)
    return "Constraint" in text and "is violated" in text


def _positive_int_or_none(value: Any) -> int | None:
    try:
        parsed = int(value)
    except Exception:
        return None
    return parsed if parsed > 0 else None


def _build_pynetbox_api_compat(*, pynetbox: Any, url: str, api_kwargs: Dict[str, Any]) -> Any:
    kwargs = dict(api_kwargs)
    while True:
        try:
            return pynetbox.api(url, **kwargs)
        except TypeError as exc:
            message = str(exc)
            if "unexpected keyword argument 'max_workers'" in message and "max_workers" in kwargs:
                kwargs.pop("max_workers", None)
                continue
            if "unexpected keyword argument 'pagination'" in message and "pagination" in kwargs:
                kwargs.pop("pagination", None)
                continue
            if "unexpected keyword argument 'extensions'" in message and "extensions" in kwargs:
                kwargs.pop("extensions", None)
                continue
            raise


def _pynetbox_extensions(pynetbox: Any) -> List[Any]:
    try:
        from pynetbox.extensions import CustomObjectsExtension
    except Exception:
        return []
    return [CustomObjectsExtension]


def _custom_object_endpoint(*, api: Any, slug: str) -> Any | None:
    plugins = getattr(api, "plugins", None)
    if plugins is None:
        return None

    app = getattr(plugins, "custom_objects", None)
    if app is None:
        return None

    endpoint_factory = getattr(app, "endpoint", None)
    if callable(endpoint_factory):
        try:
            endpoint = endpoint_factory("nsm_label")
            if endpoint is not None:
                return endpoint
        except Exception:
            pass

    for candidate in ["nsm_label", "nsm-label"]:
        try:
            endpoint = getattr(app, candidate, None)
        except Exception:
            endpoint = None
        if endpoint is not None:
            return endpoint

    return None


def _require_dynamic_endpoint(*, api: Any, kind: str, kind_endpoints: Dict[str, Dict[str, str]]) -> Any:
    endpoint_info = kind_endpoints.get(kind) or {}
    pynetbox_path = str(endpoint_info.get("pynetbox_path") or "").strip()
    if not pynetbox_path:
        raise ValueError(f"no dynamic endpoint mapping available for kind: {kind}")

    endpoint = _resolve_pynetbox_path(api=api, path=pynetbox_path)
    if endpoint is None:
        raise ValueError(f"unable to resolve pynetbox endpoint for kind={kind}, path={pynetbox_path}")
    return endpoint


def _resolve_pynetbox_path(*, api: Any, path: str) -> Any | None:
    current: Any = api
    for part in [segment for segment in path.split(".") if segment]:
        current = getattr(current, part, None)
        if current is None:
            return None
    return current


def _set_lifecycle_custom_fields(*, payload: Dict[str, Any], obj: CanonicalObject) -> None:
    custom_fields = payload.get("custom_fields")
    if not isinstance(custom_fields, dict):
        custom_fields = {}

    source_tags = sorted({str(tag).strip() for tag in obj.sources if str(tag).strip()})
    if source_tags:
        custom_fields["import_source"] = source_tags

    import_date = str(obj.import_date or "").strip()
    if import_date and bool(getattr(obj, "lifecycle_import_source_added", False)):
        custom_fields["import_date"] = import_date

    if custom_fields:
        payload["custom_fields"] = custom_fields


def _ensure_lifecycle_custom_fields(
    *,
    api: Any,
    source_objects: Iterable[CanonicalObject],
    changes: Iterable[PlannedChange],
    kind_endpoints: Dict[str, Dict[str, str]],
) -> None:
    kinds: Set[str] = {change.kind for change in changes}
    kinds.update({obj.kind for obj in source_objects})

    object_types: Set[str] = set()
    for kind in kinds:
        object_type = _kind_to_object_type(kind=kind, kind_endpoints=kind_endpoints)
        if object_type:
            object_types.add(object_type)

    source_tags = sorted(
        {
            str(tag).strip()
            for obj in source_objects
            for tag in obj.sources
            if str(tag).strip()
        }
    )

    _ensure_import_source_choice_set(api=api, source_tags=source_tags)
    _ensure_custom_field(
        api=api,
        name="import_source",
        field_type="multiselect",
        label="Import Source",
        description="Owner source of sync object",
        object_types=sorted(object_types),
        choice_set_name="import_source",
    )
    _ensure_custom_field(
        api=api,
        name="import_date",
        field_type="datetime",
        label="Import Date",
        description="Local timestamp of last successful sync",
        object_types=sorted(object_types),
        choice_set_name=None,
    )


def _ensure_import_source_choice_set(*, api: Any, source_tags: List[str]) -> None:
    endpoint = api.extras.custom_field_choice_sets
    existing = endpoint.get(name="import_source")

    existing_choices: Dict[str, str] = {}
    if existing is not None:
        for pair in _iter_choice_pairs(existing):
            value = str(pair[0]).strip()
            label = str(pair[1]).strip() if len(pair) > 1 else value
            if value:
                existing_choices[value] = label or value

    for tag in source_tags:
        existing_choices.setdefault(tag, tag)

    payload = {
        "name": "import_source",
        "description": "Owner source of sync object",
        "order_alphabetically": False,
        "extra_choices": [[value, label] for value, label in sorted(existing_choices.items())],
    }

    if existing is None:
        endpoint.create(payload)
    else:
        existing.update(payload)


def _ensure_custom_field(
    *,
    api: Any,
    name: str,
    field_type: str,
    label: str,
    description: str,
    object_types: List[str],
    choice_set_name: str | None,
) -> None:
    endpoint = api.extras.custom_fields
    existing = endpoint.get(name=name)

    merged_object_types = set(object_types)
    if existing is not None:
        merged_object_types.update(_normalize_object_types(getattr(existing, "object_types", None)))

    payload: Dict[str, Any] = {
        "name": name,
        "label": label,
        "type": field_type,
        "object_types": sorted(merged_object_types),
        "description": description,
        "required": False,
        "unique": False,
        "ui_visible": "always",
        "ui_editable": "yes",
        "is_cloneable": False,
    }
    if choice_set_name:
        payload["choice_set"] = _resolve_choice_set_id(api=api, name=choice_set_name)

    if existing is None:
        _upsert_custom_field_with_object_type_retry(endpoint=endpoint, existing=existing, payload=payload)
    else:
        _upsert_custom_field_with_object_type_retry(endpoint=endpoint, existing=existing, payload=payload)


def _upsert_custom_field_with_object_type_retry(*, endpoint: Any, existing: Any, payload: Dict[str, Any]) -> None:
    try:
        if existing is None:
            endpoint.create(payload)
        else:
            existing.update(payload)
        return
    except Exception as exc:
        invalid_values = _extract_invalid_content_types(exc)
        if not invalid_values:
            raise

    filtered_payload = dict(payload)
    object_types = [
        item
        for item in (filtered_payload.get("object_types") or [])
        if str(item).strip() and str(item).strip() not in invalid_values
    ]
    filtered_payload["object_types"] = object_types

    if existing is None:
        endpoint.create(filtered_payload)
    else:
        existing.update(filtered_payload)


def _extract_invalid_content_types(exc: Exception) -> Set[str]:
    text = str(exc)
    invalid: Set[str] = set()
    for value in re.findall(r"Invalid content type:\s*([A-Za-z0-9_.-]+)", text):
        cleaned = str(value).strip()
        if cleaned:
            invalid.add(cleaned)
    return invalid


def _resolve_choice_set_id(*, api: Any, name: str) -> int:
    existing = api.extras.custom_field_choice_sets.get(name=name)
    if existing is None:
        raise RuntimeError(f"Choice set not found: {name}")
    return int(_extract_object_id(existing))


def _iter_choice_pairs(choice_set: Any) -> List[List[Any]]:
    raw = getattr(choice_set, "extra_choices", None)
    if isinstance(raw, list):
        pairs: List[List[Any]] = []
        for entry in raw:
            if isinstance(entry, (list, tuple)) and entry:
                if len(entry) == 1:
                    pairs.append([entry[0], entry[0]])
                else:
                    pairs.append([entry[0], entry[1]])
        return pairs
    return []


def _normalize_object_types(raw: Any) -> Set[str]:
    normalized: Set[str] = set()
    if not isinstance(raw, list):
        return normalized

    for entry in raw:
        if isinstance(entry, dict):
            value = str(entry.get("value") or entry.get("id") or "").strip()
        else:
            value = str(entry).strip()
        if value:
            normalized.add(value)

    return normalized


def _kind_to_object_type(*, kind: str, kind_endpoints: Dict[str, Dict[str, str]]) -> str:
    endpoint_info = kind_endpoints.get(kind) or {}
    app_label = str(endpoint_info.get("app_label") or "").strip()
    model = str(endpoint_info.get("model") or "").strip()
    if app_label and model:
        return f"{app_label}.{model}"

    base_map = {
        "IPAddress": "ipam.ipaddress",
        "Prefix": "ipam.prefix",
        "VRF": "ipam.vrf",
        "VLAN": "ipam.vlan",
        "Tenant": "tenancy.tenant",
        "Site": "dcim.site",
        "Role": "dcim.devicerole",
        "Manufacturer": "dcim.manufacturer",
        "DeviceType": "dcim.devicetype",
        "Device": "dcim.device",
        "Interface": "dcim.interface",
    }
    mapped = base_map.get(kind)
    if mapped:
        return mapped

    if kind.startswith("CustomObject::"):
        # Custom object kinds should resolve via dynamic endpoint/object-type discovery only.
        # Fallback slugs are not guaranteed to be valid Django content types.
        return ""

    return ""


def _kind_to_custom_object_slug(kind: str) -> str:
    tail = kind.split("::", 1)[1] if "::" in kind else kind
    slug = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", tail).lower()
    return slug.replace("-", "_")


def _netbox_auth_headers(*, api: Any) -> Dict[str, str] | None:
    token = str(getattr(api, "token", "") or "")
    if not token:
        return None
    return {"Authorization": f"Token {token}"}
