#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
import sys
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlparse


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.config import load_global_config, load_yaml_file


READ_ONLY_FIELD_NAMES = {
    "id",
    "url",
    "display",
    "display_url",
    "created",
    "last_updated",
    "custom_fields",
}

KEY_FIELD_CANDIDATES: List[Tuple[str, ...]] = [
    ("prefix",),
    ("address",),
    ("slug",),
    ("name",),
    ("model",),
    ("vid", "name"),
    ("asn",),
    ("identifier",),
]

SPECIAL_KIND_NAMES = {
    "ipaddress": "IPAddress",
    "ipaddresses": "IPAddress",
    "vrf": "VRF",
    "vlan": "VLAN",
    "vlanrole": "VLANRole",
    "asn": "ASN",
}


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Generate model and adapter scaffolds for all NetBox object types."
    )
    parser.add_argument("--config", default="configs/config.yml")
    parser.add_argument(
        "--openapi-cache-file",
        default="",
        help="Optional JSON cache file for OpenAPI payload.",
    )
    parser.add_argument(
        "--refresh-openapi-cache",
        action="store_true",
        help="Force refresh of OpenAPI payload from NetBox API even if cache exists.",
    )
    parser.add_argument(
        "--object-types-file",
        default="",
        help="Optional existing object types export JSON. If omitted, fetches from object_types.source_url.",
    )
    parser.add_argument(
        "--output-dir",
        default="core/netbox",
        help="Directory where model and adapter scaffold modules will be written.",
    )
    return parser.parse_args()


def _fetch_all_object_types(
    *,
    url: str,
    token: str,
    validate_certs: bool,
) -> Dict[str, Any]:
    base_url = _base_url_from_source_url(url)
    api = _build_api(base_url=base_url, token=token, validate_certs=validate_certs)
    endpoint = _endpoint_from_source_url(api=api, source_url=url)

    results: List[Dict[str, Any]] = []
    for row in endpoint.all(limit=0):
        results.append(
            {
                "id": getattr(row, "id", None),
                "url": getattr(row, "url", None),
                "display": getattr(row, "display", None),
                "app_label": getattr(row, "app_label", None),
                "app_name": getattr(row, "app_name", None),
                "model": getattr(row, "model", None),
                "model_name": getattr(row, "model_name", None),
                "model_name_plural": getattr(row, "model_name_plural", None),
                "public": getattr(row, "public", None),
                "features": getattr(row, "features", []) if isinstance(getattr(row, "features", []), list) else [],
                "is_plugin_model": getattr(row, "is_plugin_model", None),
                "rest_api_endpoint": getattr(row, "rest_api_endpoint", None),
                "description": getattr(row, "description", None),
            }
        )

    object_types = []
    for row in results:
        object_types.append(
            {
                "id": row.get("id"),
                "url": row.get("url"),
                "display": row.get("display"),
                "app_label": row.get("app_label"),
                "app_name": row.get("app_name"),
                "model": row.get("model"),
                "model_name": row.get("model_name"),
                "model_name_plural": row.get("model_name_plural"),
                "public": row.get("public"),
                "features": row.get("features") if isinstance(row.get("features"), list) else [],
                "is_plugin_model": row.get("is_plugin_model"),
                "rest_api_endpoint": row.get("rest_api_endpoint"),
                "description": row.get("description"),
            }
        )

    object_types.sort(key=lambda x: (str(x.get("app_label") or ""), str(x.get("model") or "")))
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "count": len(object_types),
        "object_type_count": len(object_types),
        "object_types": object_types,
    }


def _base_url_from_source_url(source_url: str) -> str:
    parsed = urlparse(source_url)
    marker = "/api/"
    path = parsed.path or ""
    if marker in path:
        base_path = path.split(marker, 1)[0].rstrip("/")
    else:
        base_path = path.rstrip("/")
    return f"{parsed.scheme}://{parsed.netloc}{base_path}"


def _build_api(*, base_url: str, token: str, validate_certs: bool):
    try:
        import pynetbox
    except Exception as exc:
        raise RuntimeError("pynetbox is required for object-type scaffold generation") from exc

    api_kwargs: Dict[str, Any] = {"token": token, "extensions": _pynetbox_extensions()}
    while True:
        try:
            api = pynetbox.api(base_url.rstrip("/"), **api_kwargs)
            break
        except TypeError as exc:
            message = str(exc)
            if "unexpected keyword argument 'extensions'" in message and "extensions" in api_kwargs:
                api_kwargs.pop("extensions", None)
                continue
            raise
    api.http_session.verify = validate_certs
    return api


def _pynetbox_extensions() -> List[Any]:
    try:
        from pynetbox.extensions import CustomObjectsExtension
    except Exception:
        return []
    return [CustomObjectsExtension]


def _fetch_openapi_payload(*, url: str, token: str, validate_certs: bool) -> Dict[str, Any]:
    base_url = _base_url_from_source_url(url)
    api = _build_api(base_url=base_url, token=token, validate_certs=validate_certs)
    payload = api.openapi()
    if not isinstance(payload, dict):
        raise RuntimeError("OpenAPI payload is not a dictionary")
    return payload


def _load_openapi_payload(
    *,
    url: str,
    token: str,
    validate_certs: bool,
    cache_file: str,
    refresh_cache: bool,
) -> Dict[str, Any]:
    cache_path = Path(cache_file).resolve() if str(cache_file).strip() else None

    if cache_path is not None and cache_path.exists() and not refresh_cache:
        payload = json.loads(cache_path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise RuntimeError(f"Invalid OpenAPI cache content: {cache_path}")
        return payload

    payload = _fetch_openapi_payload(url=url, token=token, validate_certs=validate_certs)

    if cache_path is not None:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(
            json.dumps(payload, ensure_ascii=True, indent=2, sort_keys=True),
            encoding="utf-8",
        )

    return payload


def _endpoint_from_source_url(*, api: Any, source_url: str):
    parsed = urlparse(source_url)
    path = parsed.path or ""
    parts = [p for p in path.split("/") if p]
    if "api" in parts:
        idx = parts.index("api")
        parts = parts[idx + 1 :]

    if len(parts) >= 3 and parts[0] == "plugins":
        plugin_attr = parts[1].replace("-", "_")
        endpoint_attr = parts[2].replace("-", "_")
        return getattr(getattr(api.plugins, plugin_attr), endpoint_attr)

    if len(parts) >= 2:
        app_attr = parts[0].replace("-", "_")
        endpoint_attr = parts[1].replace("-", "_")
        return getattr(getattr(api, app_attr), endpoint_attr)

    return api.core.object_types


def _normalize_token(value: Any) -> str:
    return "".join(ch.lower() for ch in str(value or "") if ch.isalnum())


def _kind_from_object_type(row: Dict[str, Any], openapi_index: Dict[str, Dict[str, Any]]) -> str:
    candidates = [
        row.get("model_name"),
        row.get("display"),
        row.get("model"),
        row.get("model_name_plural"),
    ]
    for candidate in candidates:
        token = _normalize_token(candidate)
        if token in openapi_index:
            return str(openapi_index[token].get("name") or candidate)

    model_token = _normalize_token(row.get("model_name") or row.get("model") or row.get("display"))
    if model_token in SPECIAL_KIND_NAMES:
        return SPECIAL_KIND_NAMES[model_token]

    raw = str(row.get("model_name") or row.get("display") or row.get("model") or "Canonical").strip()
    cleaned = "".join(ch if ch.isalnum() else " " for ch in raw)
    parts = [part for part in cleaned.split() if part]
    return "".join(part.capitalize() for part in parts) or "Canonical"


def _openapi_model_index(openapi_payload: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    components = openapi_payload.get("components") if isinstance(openapi_payload.get("components"), dict) else {}
    schemas = components.get("schemas") if isinstance(components.get("schemas"), dict) else {}

    index: Dict[str, Dict[str, Any]] = {}
    for name, schema in schemas.items():
        if not isinstance(schema, dict):
            continue

        schema_name = str(name or "").strip()
        if not schema_name:
            continue

        properties = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
        required = schema.get("required") if isinstance(schema.get("required"), list) else []
        required_set = {str(item).strip() for item in required if str(item).strip()}

        fields: List[Dict[str, Any]] = []
        for field_name, field_def in properties.items():
            if not isinstance(field_def, dict):
                field_def = {}

            fields.append(
                {
                    "name": str(field_name),
                    "required": str(field_name) in required_set,
                    "read_only": bool(field_def.get("readOnly", False)),
                    "nullable": bool(field_def.get("nullable", False)),
                    "type": field_def.get("type"),
                    "format": field_def.get("format"),
                }
            )

        key = _normalize_token(schema_name)
        if key:
            index[key] = {
                "name": schema_name,
                "fields": fields,
                "required_fields": sorted(required_set),
            }

    return index


def _derive_object_types_from_openapi(openapi_payload: Dict[str, Any]) -> Dict[str, Any]:
    paths = openapi_payload.get("paths") if isinstance(openapi_payload.get("paths"), dict) else {}
    rows_by_kind: Dict[str, Dict[str, Any]] = {}

    for raw_path, path_item in paths.items():
        if not isinstance(path_item, dict):
            continue

        path = str(raw_path or "").strip()
        if not path or "{" in path:
            continue

        get_op = path_item.get("get") if isinstance(path_item.get("get"), dict) else None
        if get_op is None:
            continue

        schema_name = _primary_schema_name_from_operation(get_op)
        if not schema_name:
            continue

        app_label, model = _openapi_path_to_app_and_model(path)
        if not app_label or not model:
            continue

        kind_key = _normalize_token(schema_name)
        if not kind_key or kind_key in rows_by_kind:
            continue

        rows_by_kind[kind_key] = {
            "app_label": app_label,
            "app_name": app_label,
            "display": schema_name,
            "model": model,
            "model_name": schema_name,
            "model_name_plural": model,
            "public": True,
            "features": [],
            "is_plugin_model": app_label not in {
                "circuits",
                "core",
                "dcim",
                "extras",
                "ipam",
                "tenancy",
                "users",
                "virtualization",
                "vpn",
                "wireless",
            },
            "rest_api_endpoint": path,
            "description": f"Derived from OpenAPI path {path}",
        }

    object_types = sorted(
        rows_by_kind.values(),
        key=lambda row: (str(row.get("app_label") or ""), str(row.get("model") or "")),
    )
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "count": len(object_types),
        "object_type_count": len(object_types),
        "object_types": object_types,
    }


def _primary_schema_name_from_operation(operation: Dict[str, Any]) -> str:
    responses = operation.get("responses") if isinstance(operation.get("responses"), dict) else {}
    for status in ["200", "201", "202", "default"]:
        response = responses.get(status)
        if not isinstance(response, dict):
            continue
        content = response.get("content") if isinstance(response.get("content"), dict) else {}
        for media in content.values():
            if not isinstance(media, dict):
                continue
            schema = media.get("schema") if isinstance(media.get("schema"), dict) else {}
            names = _schema_ref_names_from_node(schema)
            for name in names:
                if name.startswith("Paginated"):
                    continue
                return name
    return ""


def _schema_ref_names_from_node(node: Any) -> List[str]:
    names: List[str] = []

    def visit(value: Any) -> None:
        if isinstance(value, dict):
            ref = str(value.get("$ref") or "").strip()
            if ref:
                names.append(ref.rsplit("/", 1)[-1])
            for key in ["items", "additionalProperties"]:
                if key in value:
                    visit(value.get(key))
            for key in ["allOf", "anyOf", "oneOf"]:
                for item in value.get(key) or []:
                    visit(item)
            properties = value.get("properties") if isinstance(value.get("properties"), dict) else {}
            for item in properties.values():
                visit(item)
        elif isinstance(value, list):
            for item in value:
                visit(item)

    visit(node)
    return names


def _openapi_path_to_app_and_model(path: str) -> Tuple[str, str]:
    parts = [segment for segment in str(path or "").split("/") if segment]
    if "api" in parts:
        parts = parts[parts.index("api") + 1 :]

    if len(parts) >= 3 and parts[0] == "plugins":
        return parts[1].replace("-", "_"), parts[2].replace("-", "_")

    if len(parts) >= 2:
        return parts[0].replace("-", "_"), parts[1].replace("-", "_")

    return "", ""


def _writable_fields(openapi_row: Dict[str, Any]) -> List[Dict[str, Any]]:
    fields = openapi_row.get("fields") if isinstance(openapi_row.get("fields"), list) else []
    writable: List[Dict[str, Any]] = []
    for field in fields:
        if not isinstance(field, dict):
            continue
        name = str(field.get("name") or "").strip()
        if not name or name in READ_ONLY_FIELD_NAMES:
            continue
        if bool(field.get("read_only", False)):
            continue
        writable.append(field)
    return writable


def _infer_key_fields(openapi_row: Optional[Dict[str, Any]]) -> List[str]:
    if not openapi_row:
        return ["name"]

    writable_names = {str(field.get("name") or "").strip() for field in _writable_fields(openapi_row)}
    for candidate in KEY_FIELD_CANDIDATES:
        if all(part in writable_names for part in candidate):
            return list(candidate)

    required_fields = openapi_row.get("required_fields") if isinstance(openapi_row.get("required_fields"), list) else []
    required_writable = [field for field in required_fields if field in writable_names]
    if required_writable:
        return required_writable[:2]

    fallback = sorted(writable_names)
    return fallback[:1] or ["name"]


def _infer_required_create_fields(openapi_row: Optional[Dict[str, Any]]) -> List[str]:
    if not openapi_row:
        return []
    writable_names = {str(field.get("name") or "").strip() for field in _writable_fields(openapi_row)}
    required_fields = openapi_row.get("required_fields") if isinstance(openapi_row.get("required_fields"), list) else []
    return [field for field in required_fields if field in writable_names and field not in READ_ONLY_FIELD_NAMES]


def _infer_writable_field_names(openapi_row: Optional[Dict[str, Any]]) -> List[str]:
    if not openapi_row:
        return []
    return [str(field.get("name") or "").strip() for field in _writable_fields(openapi_row)]


def _python_literal(value: Any) -> str:
    return json.dumps(value, ensure_ascii=True, indent=2, sort_keys=True)


def _render_python_module(*, title: str, variable_name: str, payload: Any) -> str:
    return (
        "from __future__ import annotations\n\n"
        f'"""{title}\n\n'
        "Auto-generated scaffold. Review key fields, dependencies, reference resolution,\n"
        "and create/update semantics before using this for live writes.\n"
        '"""\n\n'
        f"{variable_name} = {_python_literal(payload)}\n"
    )


def main() -> int:
    args = _parse_args()

    config_path = Path(args.config).resolve()
    raw_cfg = load_yaml_file(config_path)
    global_cfg = load_global_config(config_path)

    object_types_cfg = raw_cfg.get("object_types") if isinstance(raw_cfg.get("object_types"), dict) else {}
    source_url = str((object_types_cfg or {}).get("source_url") or "").strip()
    if not source_url:
        raise SystemExit("Missing config: object_types.source_url")

    netbox_cfg = global_cfg.netbox or {}
    token = str(netbox_cfg.get("token") or "")
    validate_certs = bool(netbox_cfg.get("validate_certs", True))

    openapi_payload = _load_openapi_payload(
        url=source_url,
        token=token,
        validate_certs=validate_certs,
        cache_file=str(args.openapi_cache_file or ""),
        refresh_cache=bool(args.refresh_openapi_cache),
    )
    openapi_index = _openapi_model_index(openapi_payload)

    object_types_payload: Dict[str, Any]
    if args.object_types_file:
        object_types_path = Path(args.object_types_file).resolve()
        if not object_types_path.exists():
            raise SystemExit(f"Object types file not found: {object_types_path}")
        object_types_payload = json.loads(object_types_path.read_text(encoding="utf-8"))
    else:
        object_types_payload = _derive_object_types_from_openapi(openapi_payload)

    object_types = object_types_payload.get("object_types") if isinstance(object_types_payload.get("object_types"), list) else []

    model_manifest: Dict[str, Any] = {}
    adapter_map: Dict[str, Any] = {}
    summary: List[Dict[str, Any]] = []
    unresolved_kinds: List[str] = []

    for row in object_types:
        if not isinstance(row, dict):
            continue

        kind = _kind_from_object_type(row, openapi_index)
        openapi_row = openapi_index.get(_normalize_token(kind))
        endpoint = str(row.get("rest_api_endpoint") or "").strip()

        if openapi_row is None:
            model = str(row.get("model") or "")
            unresolved_kinds.append(f"{kind} (model={model}, endpoint={endpoint})")
            continue

        key_fields = _infer_key_fields(openapi_row)
        required_create_fields = _infer_required_create_fields(openapi_row)
        writable_fields = _infer_writable_field_names(openapi_row)

        model_manifest[kind] = {
            "kind": kind,
            "key_fields": key_fields,
            "children": {},
            "required_refs": [],
            "optional_refs": [],
            "source_model": str(row.get("model") or ""),
            "source_display": str(row.get("display") or ""),
            "notes": [
                "Scaffold only: dependencies and reference fields require manual review.",
            ],
        }

        adapter_map[kind] = {
            "endpoint": endpoint,
            "key_fields": key_fields,
            "required_create_fields": required_create_fields,
            "writable_fields": writable_fields,
            "supports_create": bool(endpoint),
            "supports_update": bool(endpoint),
            "notes": [
                "Scaffold only: field-to-reference resolution requires manual review.",
            ],
        }

        summary.append(
            {
                "kind": kind,
                "endpoint": endpoint,
                "key_fields": key_fields,
                "required_create_fields": required_create_fields,
                "writable_field_count": len(writable_fields),
            }
        )

    if unresolved_kinds:
        details = "; ".join(unresolved_kinds)
        raise SystemExit("OpenAPI resolution failed for object-types kinds: " + details)

    output_dir = Path(args.output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    manifest_py = output_dir / "common_models.py"
    adapter_py = output_dir / "common_adapter_map.py"
    summary_json = output_dir / "common_scaffold_summary.json"

    manifest_py.write_text(
        _render_python_module(
            title="Generated NetBox model manifest scaffold for all object types",
            variable_name="GENERATED_MODEL_MANIFEST",
            payload=model_manifest,
        ),
        encoding="utf-8",
    )
    adapter_py.write_text(
        _render_python_module(
            title="Generated NetBox adapter scaffold for all object types",
            variable_name="GENERATED_ADAPTER_MAP",
            payload=adapter_map,
        ),
        encoding="utf-8",
    )
    summary_json.write_text(
        json.dumps(
            {
                "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "object_type_count": len(summary),
                "summary": summary,
            },
            ensure_ascii=True,
            indent=2,
            sort_keys=True,
        ),
        encoding="utf-8",
    )

    print(f"Generated model scaffold -> {manifest_py}")
    print(f"Generated adapter scaffold -> {adapter_py}")
    print(f"Generated summary -> {summary_json}")
    print(f"Object types processed: {len(summary)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())