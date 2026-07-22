from __future__ import annotations

from typing import Any, Dict, List, Type

from .manifest import ModelManifestEntry


def build_diffsync_model_classes(
    manifest: Dict[str, ModelManifestEntry],
    kind_schemas: Dict[str, Dict[str, Any]] | None = None,
):
    """Build one DiffSyncModel class per canonical kind with _children mapping."""
    from diffsync import DiffSyncModel

    model_classes: Dict[str, Type[DiffSyncModel]] = {}
    schema_map = kind_schemas or {}

    for kind, entry in manifest.items():
        cls_name = _sanitize_class_name(kind) + "Model"

        schema_attributes = _build_schema_attribute_specs(schema_map.get(kind) or {})
        schema_attr_names = [spec["attr"] for spec in schema_attributes]

        namespace: Dict[str, Any] = {
            "__annotations__": {
                "uid": str,
                "kind": str,
                "object_key": str,
                "sources_json": str,
                "tombstone": bool,
                "payload_json": str,
            },
            "_modelname": _model_name_for(kind),
            "_identifiers": ("uid",),
            "_attributes": tuple(["kind", "object_key", "sources_json", "tombstone", *schema_attr_names, "payload_json"]),
            "_children": {_model_name_for(child): field for child, field in (entry.children or {}).items()},
            "_schema_attr_map": {spec["name"]: spec["attr"] for spec in schema_attributes},
            "uid": "",
            "kind": kind,
            "object_key": "",
            "sources_json": "[]",
            "tombstone": False,
            "payload_json": "{}",
        }

        for spec in schema_attributes:
            attr = spec["attr"]
            namespace["__annotations__"][attr] = _python_type_for_name(spec["python_type"])
            namespace[attr] = _default_value_for_type_name(spec["python_type"])

        for child_kind, field_name in (entry.children or {}).items():
            namespace["__annotations__"][field_name] = List[str]
            namespace[field_name] = []

        model_classes[kind] = type(cls_name, (DiffSyncModel,), namespace)

    return model_classes


def _sanitize_class_name(kind: str) -> str:
    cleaned = "".join(ch if ch.isalnum() else "_" for ch in kind)
    return "".join(part.capitalize() for part in cleaned.split("_") if part) or "Canonical"


def _model_name_for(kind: str) -> str:
    return "".join(ch.lower() if ch.isalnum() else "_" for ch in kind).strip("_") or "canonical"


def _build_schema_attribute_specs(schema_meta: Dict[str, Any]) -> List[Dict[str, str]]:
    specs: List[Dict[str, str]] = []
    seen_attrs: set[str] = set()

    reserved = {"uid", "kind", "object_key", "sources_json", "tombstone", "payload_json"}
    for item in schema_meta.get("diffsync_attributes") or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        attr = _sanitize_attr_name(name)
        if not attr or attr in reserved:
            continue
        if attr in seen_attrs:
            continue
        seen_attrs.add(attr)
        specs.append(
            {
                "name": name,
                "attr": attr,
                "python_type": str(item.get("python_type") or "str").strip().lower(),
            }
        )

    return specs


def _sanitize_attr_name(name: str) -> str:
    sanitized = "".join(ch if ch.isalnum() else "_" for ch in name).strip("_").lower()
    if not sanitized:
        return ""
    if sanitized[0].isdigit():
        sanitized = f"f_{sanitized}"
    return sanitized


def _python_type_for_name(type_name: str):
    mapping = {
        "str": str,
        "int": int,
        "float": float,
        "bool": bool,
        "list": list,
        "dict": dict,
    }
    return mapping.get(type_name, str)


def _default_value_for_type_name(type_name: str):
    if type_name == "bool":
        return False
    if type_name == "int":
        return 0
    if type_name == "float":
        return 0.0
    if type_name == "list":
        return []
    if type_name == "dict":
        return {}
    return ""
