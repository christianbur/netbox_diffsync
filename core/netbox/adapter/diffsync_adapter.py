from __future__ import annotations

import json
from typing import Any, Dict, Iterable, List

from ...base.model import CanonicalObject
from ..model.diffsync_models import build_diffsync_model_classes
from ..model.manifest import ModelManifestEntry


def diffsync_is_available() -> bool:
    try:
        import diffsync  # noqa: F401

        return True
    except Exception:
        return False


def build_diffsync_adapters(
    source_objects: Iterable[CanonicalObject],
    dest_objects: Iterable[CanonicalObject],
    manifest: Dict[str, ModelManifestEntry],
    kind_schemas: Dict[str, Dict[str, Any]] | None = None,
):
    """Create source/destination adapters with one DiffSync model per manifest kind."""
    from diffsync import Adapter

    src_list = list(source_objects)
    dst_list = list(dest_objects)
    local_manifest = dict(manifest)

    unknown_kinds = sorted({obj.kind for obj in src_list + dst_list if obj.kind not in local_manifest})
    if unknown_kinds:
        raise ValueError(
            "DiffSync adapter build failed: object kinds missing in effective manifest: "
            + ", ".join(unknown_kinds)
        )

    model_classes = build_diffsync_model_classes(local_manifest, kind_schemas=kind_schemas)

    present_kinds = sorted({obj.kind for obj in src_list + dst_list})
    if not present_kinds:
        present_kinds = sorted(local_manifest.keys())

    top_level = _build_top_level_modelnames(
        manifest=local_manifest,
        present_kinds=present_kinds,
    )

    adapter_namespace = {"top_level": top_level}
    for kind, cls in model_classes.items():
        adapter_namespace[_model_name_for_kind(kind)] = cls

    CanonicalAdapter = type("CanonicalAdapter", (Adapter,), adapter_namespace)

    class _LoaderAdapter(CanonicalAdapter):
        def load_items(self, objects: Iterable[CanonicalObject]) -> None:
            loaded_models: Dict[str, Any] = {}
            loaded_objects: Dict[str, CanonicalObject] = {}

            for obj in objects:
                uid = f"{obj.kind}::{obj.key}"
                model_cls = model_classes.get(obj.kind)
                if model_cls is None:
                    continue

                model_attrs: Dict[str, Any] = {
                    "kind": obj.kind,
                    "object_key": obj.key,
                    "payload_json": json.dumps(obj.attributes, sort_keys=True, ensure_ascii=True),
                    "sources_json": json.dumps(sorted(obj.sources), sort_keys=True, ensure_ascii=True),
                    "tombstone": obj.tombstone,
                }

                schema_attr_map = getattr(model_cls, "_schema_attr_map", {}) or {}
                for source_field, model_attr in schema_attr_map.items():
                    value = (obj.attributes or {}).get(source_field)
                    if value is not None:
                        model_attrs[model_attr] = value

                model, _ = self.get_or_instantiate(model_cls, ids={"uid": uid}, attrs=model_attrs)
                loaded_models[uid] = model
                loaded_objects[uid] = obj

            for uid, obj in loaded_objects.items():
                child_model = loaded_models.get(uid)
                if child_model is None:
                    continue

                entry = local_manifest.get(obj.kind)
                if entry is None:
                    continue

                for parent_kind in list(entry.required_refs) + list(entry.optional_refs):
                    parent_uid = _parent_uid_for_reference(obj=obj, parent_kind=parent_kind)
                    if not parent_uid:
                        continue

                    parent_model = loaded_models.get(parent_uid)
                    if parent_model is None:
                        continue

                    parent_children = getattr(parent_model, "_children", {}) or {}
                    if _model_name_for_kind(obj.kind) not in parent_children:
                        continue

                    parent_model.add_child(child_model)

    src = _LoaderAdapter(name="source_repository")
    dst = _LoaderAdapter(name="destination_snapshot")
    src.load_items(src_list)
    dst.load_items(dst_list)
    return src, dst


def _model_name_for_kind(kind: str) -> str:
    return "".join(ch.lower() if ch.isalnum() else "_" for ch in kind).strip("_") or "canonical"


def _parent_uid_for_reference(*, obj: CanonicalObject, parent_kind: str) -> str:
    attrs = obj.attributes or {}

    if parent_kind == "Device":
        device_name = str(attrs.get("device") or "").strip()
        if device_name:
            return f"Device::{device_name}"

    if parent_kind == "Interface":
        interface_ref = attrs.get("interface")
        if isinstance(interface_ref, dict):
            device_name = str(interface_ref.get("device") or "").strip()
            interface_name = str(interface_ref.get("name") or "").strip()
            if device_name and interface_name:
                return f"Interface::{device_name}::{interface_name}"

    if parent_kind == "DeviceType":
        model_name = str(attrs.get("device_type") or "").strip()
        if model_name:
            return f"DeviceType::{model_name}"

    value = attrs.get(_reference_field_name_for_kind(parent_kind))
    if isinstance(value, dict):
        name = str(value.get("name") or value.get("model") or "").strip()
        if name:
            return f"{parent_kind}::{name}"
        return ""

    text = str(value or "").strip()
    if not text:
        return ""
    return f"{parent_kind}::{text}"


def _reference_field_name_for_kind(kind: str) -> str:
    special = {
        "DeviceType": "device_type",
        "IPAddress": "ip_address",
    }
    if kind in special:
        return special[kind]
    return "".join(ch.lower() if ch.isalnum() else "_" for ch in kind).strip("_")


def _build_top_level_modelnames(
    *,
    manifest: Dict[str, ModelManifestEntry],
    present_kinds: List[str],
) -> List[str]:
    present = {kind for kind in present_kinds if kind in manifest}
    if not present:
        present = set(manifest.keys())

    referenced_children = set()
    for parent_kind in present:
        entry = manifest.get(parent_kind)
        if entry is None:
            continue
        for child_kind in (entry.children or {}).keys():
            if child_kind in present:
                referenced_children.add(child_kind)

    root_kinds = sorted(kind for kind in present if kind not in referenced_children)
    if not root_kinds:
        root_kinds = sorted(present)

    return [_model_name_for_kind(kind) for kind in root_kinds]
