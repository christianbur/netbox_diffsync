from __future__ import annotations

from typing import Any, Dict, List, Set

from urllib.parse import urljoin

from ..netbox.model.manifest import ModelManifestEntry


def discover_dynamic_manifest_entries(*, netbox_config: Dict[str, Any], logger: Any = None) -> Dict[str, ModelManifestEntry]:
    """Discover NetBox object kinds dynamically via pynetbox and build manifest entries."""
    api = _build_api(netbox_config=netbox_config)
    if api is None:
        return {}

    entries: Dict[str, ModelManifestEntry] = {}
    object_type_rows = list(_iter_all_object_types(api=api))
    try:
        schema_index = _build_openapi_schema_index(api=api)
    except Exception as exc:
        schema_index = {}
        if logger is not None:
            logger.warning("OpenAPI schema discovery failed; continuing without inferred refs: %s", exc)
    schema_name_to_kind = _build_schema_name_to_kind_index(object_type_rows)

    # Discover object kinds via NetBox object types (core + plugin models).
    try:
        for row in object_type_rows:
            kind = _kind_from_object_type_row(row)
            if not kind:
                continue
            required_refs, optional_refs = _infer_refs_for_object_type_row(
                row=row,
                kind=kind,
                schema_index=schema_index,
                schema_name_to_kind=schema_name_to_kind,
            )
            entries[kind] = ModelManifestEntry(
                kind=kind,
                key_fields=_infer_key_fields_for_kind(kind),
                children={},
                required_refs=required_refs,
                optional_refs=optional_refs,
            )
    except Exception:
        # Keep discovery best-effort: other dynamic sources may still be available.
        pass

    # Dynamic custom object types (best-effort).
    try:
        for row in _iter_custom_object_types(api=api):
            slug = str(getattr(row, "slug", "") or "").strip()
            if not slug:
                continue
            kind = _slug_to_kind(slug)
            entries[kind] = ModelManifestEntry(
                kind=kind,
                key_fields=_infer_key_fields_for_custom_object_type_row(row),
                children={},
                required_refs=[],
                optional_refs=[],
            )
    except Exception:
        # Custom Objects plugin is optional; keep discovery best-effort.
        pass

    # Dynamic custom fields mapped to object types as dedicated dynamic kinds.
    cf_by_object_type: Dict[str, List[str]] = {}
    for row in api.extras.custom_fields.all(limit=0):
        name = str(getattr(row, "name", "") or "").strip()
        if not name:
            continue
        for obj_type in getattr(row, "object_types", []) or []:
            if isinstance(obj_type, dict):
                obj_name = str(obj_type.get("value") or obj_type.get("id") or "").strip()
            else:
                obj_name = str(obj_type).strip()
            if not obj_name:
                continue
            cf_by_object_type.setdefault(obj_name, []).append(name)

    for obj_type, fields in cf_by_object_type.items():
        kind = f"CustomFields::{obj_type}"
        entries[kind] = ModelManifestEntry(
            kind=kind,
            key_fields=["object_key"],
            children={},
            required_refs=[],
            optional_refs=[],
        )

    entries = _with_inverted_children(entries)

    if logger is not None and entries:
        logger.info("Dynamic manifest entries discovered: %s", len(entries))

    return entries


def get_dynamic_schema_report(*, netbox_config: Dict[str, Any]) -> Dict[str, Any]:
    """Return report of dynamic schema availability for diagnostics."""
    api = _build_api(netbox_config=netbox_config)
    report: Dict[str, Any] = {
        "enabled": api is not None,
        "custom_object_types": 0,
        "custom_fields": 0,
        "notes": [],
    }
    if not report["enabled"]:
        report["notes"].append("dynamic schema disabled (url/token missing)")
        return report

    try:
        report["custom_object_types"] = sum(1 for _ in _iter_custom_object_types(api=api))
    except Exception as exc:
        report["notes"].append(f"custom object type discovery failed: {exc}")

    try:
        report["custom_fields"] = sum(1 for _ in api.extras.custom_fields.all(limit=0))
    except Exception as exc:
        report["notes"].append(f"custom field discovery failed: {exc}")

    return report


def discover_dynamic_kind_endpoints(*, netbox_config: Dict[str, Any], logger: Any = None) -> Dict[str, Dict[str, str]]:
    """Discover kind -> endpoint mapping from NetBox object types via pynetbox."""
    api = _build_api(netbox_config=netbox_config)
    if api is None:
        return {}

    mapping: Dict[str, Dict[str, str]] = {}
    try:
        for row in _iter_all_object_types(api=api):
            kind = _kind_from_object_type_row(row)
            if not kind:
                continue

            app_label = str(getattr(row, "app_label", "") or "").strip()
            model = str(getattr(row, "model", "") or "").strip()
            rest_api_endpoint = str(getattr(row, "rest_api_endpoint", "") or "").strip()
            if not app_label or not model:
                continue

            mapping[kind] = {
                "app_label": app_label,
                "model": model,
                "rest_api_endpoint": rest_api_endpoint,
                "pynetbox_path": _pynetbox_path(
                    app_label=app_label,
                    model=model,
                    rest_api_endpoint=rest_api_endpoint,
                ),
            }
    except Exception as exc:
        if logger is not None:
            logger.warning("Dynamic kind endpoint discovery failed: %s", exc)

    return mapping


def discover_dynamic_kind_schemas(*, netbox_config: Dict[str, Any], logger: Any = None) -> Dict[str, Dict[str, Any]]:
    """Discover per-kind OpenAPI field metadata keyed by canonical kind."""
    api = _build_api(netbox_config=netbox_config)
    if api is None:
        return {}

    object_type_rows = list(_iter_all_object_types(api=api))
    schema_index = _build_openapi_schema_index(api=api)

    mapping: Dict[str, Dict[str, Any]] = {}
    for row in object_type_rows:
        kind = _kind_from_object_type_row(row)
        if not kind:
            continue

        schema_row = _resolve_openapi_schema_for_object_type_row(
            row=row,
            kind=kind,
            schema_index=schema_index,
        )
        if schema_row is None:
            continue

        schema_def = schema_row.get("schema") if isinstance(schema_row.get("schema"), dict) else {}
        properties = schema_def.get("properties") if isinstance(schema_def.get("properties"), dict) else {}
        required_fields = [str(field).strip() for field in (schema_def.get("required") or []) if str(field).strip()]

        writable_fields: List[str] = []
        for field_name, field_def in properties.items():
            if not isinstance(field_def, dict):
                continue
            name = str(field_name or "").strip()
            if not name:
                continue
            if bool(field_def.get("readOnly", False)):
                continue
            writable_fields.append(name)

        writable_set = set(writable_fields)
        diffsync_attributes: List[Dict[str, Any]] = []
        for field_name, field_def in properties.items():
            if not isinstance(field_def, dict):
                continue
            name = str(field_name or "").strip()
            if not name:
                continue
            diffsync_attributes.append(
                {
                    "name": name,
                    "python_type": _infer_python_type_name(field_def),
                    "required": name in required_fields,
                    "read_only": bool(field_def.get("readOnly", False)),
                }
            )

        mapping[kind] = {
            "schema_name": schema_row.get("name"),
            "key_fields": _infer_key_fields_for_kind(kind),
            "writable_fields": sorted(writable_set),
            "required_create_fields": [field for field in required_fields if field in writable_set],
            "diffsync_attributes": diffsync_attributes,
        }

    # Custom Object Types expose their dynamic fields via plugin endpoint, not OpenAPI components.
    try:
        for row in _iter_custom_object_types(api=api):
            slug = str(getattr(row, "slug", "") or "").strip()
            if not slug:
                continue

            kind = _slug_to_kind(slug)
            field_rows = _custom_object_type_fields_from_row(row)

            diffsync_attributes: List[Dict[str, Any]] = []
            writable_fields: List[str] = []
            required_create_fields: List[str] = []

            for field_row in field_rows:
                name = str(_field_value(field_row, "name") or "").strip()
                if not name:
                    continue

                field_type = str(_field_value(field_row, "type") or "text").strip().lower()
                required = bool(_field_value(field_row, "required", False))
                ui_editable = str(_field_value(field_row, "ui_editable", "yes") or "yes").strip().lower()
                read_only = ui_editable in {"never", "no", "readonly", "read_only"}

                diffsync_attributes.append(
                    {
                        "name": name,
                        "python_type": _infer_python_type_name_from_custom_field_type(field_type),
                        "required": required,
                        "read_only": read_only,
                    }
                )

                if not read_only:
                    writable_fields.append(name)
                    if required:
                        required_create_fields.append(name)

            mapping[kind] = {
                "schema_name": slug,
                "key_fields": _infer_key_fields_for_custom_object_type_row(row),
                "writable_fields": sorted(set(writable_fields)),
                "required_create_fields": sorted(set(required_create_fields)),
                "diffsync_attributes": diffsync_attributes,
            }
    except Exception as exc:
        if logger is not None:
            logger.warning("Dynamic custom-object-type schema discovery failed: %s", exc)

    if logger is not None and mapping:
        logger.info("Dynamic kind schemas discovered: %s", len(mapping))

    return mapping


def _build_api(*, netbox_config: Dict[str, Any]) -> Any | None:
    url = str(netbox_config.get("url") or "").strip()
    token = str(netbox_config.get("token") or "").strip()
    validate_certs = bool(netbox_config.get("validate_certs", False))
    threading = bool(netbox_config.get("threading", False))
    strict_filters = bool(netbox_config.get("strict_filters", True))
    max_workers = _positive_int_or_none(netbox_config.get("max_workers"))
    pagination = str(netbox_config.get("pagination") or "").strip()
    if not url or not token:
        return None

    try:
        import pynetbox
    except Exception:
        return None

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
    return api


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


def _positive_int_or_none(value: Any) -> int | None:
    try:
        parsed = int(value)
    except Exception:
        return None
    return parsed if parsed > 0 else None


def _build_openapi_schema_index(*, api: Any) -> Dict[str, Dict[str, Any]]:
    payload = _fetch_openapi_payload(api=api)
    if not isinstance(payload, dict):
        return {}

    components = payload.get("components") if isinstance(payload.get("components"), dict) else {}
    schemas = components.get("schemas") if isinstance(components.get("schemas"), dict) else {}

    index: Dict[str, Dict[str, Any]] = {}
    for schema_name, schema_def in schemas.items():
        if not isinstance(schema_def, dict):
            continue
        name = str(schema_name or "").strip()
        if not name:
            continue
        index[_normalize_token(name)] = {"name": name, "schema": schema_def}

    return index


def _fetch_openapi_payload(*, api: Any) -> Dict[str, Any] | None:
    """Fetch OpenAPI payload with fallbacks that do not depend on Swagger UI."""
    try:
        payload = api.openapi()
        if isinstance(payload, dict):
            return payload
    except Exception:
        pass

    session = getattr(api, "http_session", None)
    base_url = str(getattr(api, "base_url", "") or "").strip().rstrip("/")
    if session is None or not base_url:
        return None

    token = str(getattr(api, "token", "") or "").strip()
    headers = {"Accept": "application/json, application/vnd.oai.openapi"}
    if token:
        headers["Authorization"] = f"Token {token}"

    candidates = [
        "/api/schema/?format=openapi",
        "/api/schema/?format=json",
        "/api/schema/",
    ]
    for path in candidates:
        try:
            response = session.get(
                urljoin(base_url + "/", path.lstrip("/")),
                headers=headers,
                timeout=30,
            )
            response.raise_for_status()
            payload = response.json()
            if isinstance(payload, dict):
                return payload
        except Exception:
            continue

    return None


def _build_schema_name_to_kind_index(object_type_rows: List[Any]) -> Dict[str, str]:
    mapping: Dict[str, str] = {}
    for row in object_type_rows:
        kind = _kind_from_object_type_row(row)
        if not kind:
            continue

        candidates = [
            str(getattr(row, "model", "") or "").strip(),
            str(getattr(row, "model_name", "") or "").strip(),
            str(getattr(row, "display", "") or "").strip(),
            kind,
        ]
        for candidate in candidates:
            token = _normalize_token(candidate)
            if token:
                mapping[token] = kind

    return mapping


def _infer_refs_for_object_type_row(
    *,
    row: Any,
    kind: str,
    schema_index: Dict[str, Dict[str, Any]],
    schema_name_to_kind: Dict[str, str],
) -> tuple[List[str], List[str]]:
    schema_row = _resolve_openapi_schema_for_object_type_row(
        row=row,
        kind=kind,
        schema_index=schema_index,
    )
    if schema_row is None:
        return [], []

    schema_def = schema_row.get("schema") if isinstance(schema_row.get("schema"), dict) else {}
    properties = schema_def.get("properties") if isinstance(schema_def.get("properties"), dict) else {}
    required_fields = schema_def.get("required") if isinstance(schema_def.get("required"), list) else []
    required_field_set = {str(field).strip() for field in required_fields if str(field).strip()}

    required_refs: List[str] = []
    optional_refs: List[str] = []
    seen_required: Set[str] = set()
    seen_optional: Set[str] = set()

    for field_name, field_def in properties.items():
        if not isinstance(field_def, dict):
            continue
        if bool(field_def.get("readOnly", False)):
            continue

        ref_kind = _infer_ref_kind_from_property(
            field_name=str(field_name),
            field_def=field_def,
            schema_name_to_kind=schema_name_to_kind,
        )
        if not ref_kind or ref_kind == kind:
            continue

        is_required = str(field_name).strip() in required_field_set and not bool(field_def.get("nullable", False))
        if is_required:
            if ref_kind not in seen_required:
                required_refs.append(ref_kind)
                seen_required.add(ref_kind)
            continue

        if ref_kind not in seen_required and ref_kind not in seen_optional:
            optional_refs.append(ref_kind)
            seen_optional.add(ref_kind)

    return required_refs, optional_refs


def _resolve_openapi_schema_for_object_type_row(
    *,
    row: Any,
    kind: str,
    schema_index: Dict[str, Dict[str, Any]],
) -> Dict[str, Any] | None:
    candidates = [
        str(getattr(row, "model_name", "") or "").strip(),
        str(getattr(row, "display", "") or "").strip(),
        str(getattr(row, "model", "") or "").strip(),
        kind,
    ]
    for candidate in candidates:
        token = _normalize_token(candidate)
        if token and token in schema_index:
            return schema_index[token]
    return None


def _infer_ref_kind_from_property(*, field_name: str, field_def: Dict[str, Any], schema_name_to_kind: Dict[str, str]) -> str:
    ref_names = _collect_schema_ref_names(field_def)
    for ref_name in ref_names:
        resolved = _resolve_kind_from_schema_name(ref_name, schema_name_to_kind)
        if resolved:
            return resolved

    field_token = _normalize_token(field_name)
    if field_token in schema_name_to_kind:
        return schema_name_to_kind[field_token]

    return ""


def _collect_schema_ref_names(field_def: Dict[str, Any]) -> List[str]:
    names: List[str] = []

    def visit(node: Any) -> None:
        if isinstance(node, dict):
            ref_value = str(node.get("$ref") or "").strip()
            if ref_value:
                names.append(ref_value.rsplit("/", 1)[-1])

            items = node.get("items")
            if items is not None:
                visit(items)

            for key in ["allOf", "anyOf", "oneOf"]:
                for item in node.get(key) or []:
                    visit(item)

        elif isinstance(node, list):
            for item in node:
                visit(item)

    visit(field_def)
    return names


def _resolve_kind_from_schema_name(schema_name: str, schema_name_to_kind: Dict[str, str]) -> str:
    token = _normalize_token(schema_name)
    if not token:
        return ""
    if token in schema_name_to_kind:
        return schema_name_to_kind[token]

    prefixes = ["brief", "nested", "writable", "patched"]
    trimmed = token
    for prefix in prefixes:
        if trimmed.startswith(prefix):
            trimmed = trimmed[len(prefix) :]
            if trimmed in schema_name_to_kind:
                return schema_name_to_kind[trimmed]

    for known_token, kind in schema_name_to_kind.items():
        if token.endswith(known_token):
            return kind

    return ""


def _infer_python_type_name(field_def: Dict[str, Any]) -> str:
    schema_type = str(field_def.get("type") or "").strip().lower()
    schema_format = str(field_def.get("format") or "").strip().lower()

    if schema_type == "boolean":
        return "bool"
    if schema_type == "integer":
        return "int"
    if schema_type == "number":
        return "float"
    if schema_type == "array":
        return "list"
    if schema_type == "object":
        return "dict"

    if schema_format in {"int32", "int64"}:
        return "int"
    if schema_format in {"float", "double", "decimal"}:
        return "float"

    return "str"


def _slug_to_kind(slug: str) -> str:
    return "CustomObject::" + "".join(part.capitalize() for part in slug.replace("-", "_").split("_"))


def _field_value(field_row: Any, key: str, default: Any = None) -> Any:
    if isinstance(field_row, dict):
        return field_row.get(key, default)
    return getattr(field_row, key, default)


def _custom_object_type_fields_from_row(row: Any) -> List[Any]:
    fields = getattr(row, "fields", None)
    if isinstance(fields, list):
        return fields
    return []


def _infer_key_fields_for_custom_object_type_row(row: Any) -> List[str]:
    key_fields: List[str] = []
    for field_row in _custom_object_type_fields_from_row(row):
        name = str(_field_value(field_row, "name") or "").strip()
        if not name:
            continue
        if bool(_field_value(field_row, "primary", False)):
            key_fields.append(name)

    if key_fields:
        return key_fields

    return ["name"]


def _infer_python_type_name_from_custom_field_type(field_type: str) -> str:
    mapping = {
        "text": "str",
        "longtext": "str",
        "url": "str",
        "json": "dict",
        "integer": "int",
        "decimal": "float",
        "boolean": "bool",
        "date": "str",
        "datetime": "str",
        "select": "str",
        "multiselect": "list",
        "object": "str",
        "multiobject": "list",
    }
    return mapping.get(str(field_type or "").strip().lower(), "str")


def _iter_all_object_types(*, api: Any):
    endpoint = getattr(getattr(api, "core", None), "object_types", None)
    if endpoint is not None:
        return endpoint.all(limit=0)
    return []


def _kind_from_object_type_row(row: Any) -> str:
    app_label = str(getattr(row, "app_label", "") or "").strip().lower()
    model = str(getattr(row, "model", "") or "").strip()
    model_name = str(getattr(row, "model_name", "") or "").strip()
    display = str(getattr(row, "display", "") or "").strip()

    # Custom Objects plugin should map to the established canonical kind prefix.
    if app_label == "custom_objects" and model:
        return _slug_to_kind(model)

    # Prefer the stable API model slug over UI labels/plurals.
    value = model or model_name or display
    if not value:
        return ""

    token = _normalize_token(value)
    special = {
        "prefix": "Prefix",
        "tenant": "Tenant",
        "device": "Device",
        "interface": "Interface",
        "site": "Site",
        "manufacturer": "Manufacturer",
        "devicetype": "DeviceType",
        "devicerole": "Role",
        "ipaddress": "IPAddress",
        "ipaddresses": "IPAddress",
        "vrf": "VRF",
        "vrfs": "VRF",
        "vlan": "VLAN",
        "vlans": "VLAN",
    }
    if token in special:
        return special[token]

    parts = [p for p in "".join(ch if ch.isalnum() else " " for ch in value).split() if p]
    return "".join(part.capitalize() for part in parts)


def _infer_key_fields_for_kind(kind: str) -> List[str]:
    key = _normalize_token(kind)
    if key == "prefix":
        return ["prefix"]
    if key == "ipaddress":
        return ["address"]
    if key == "devicetype":
        return ["model"]
    if key == "vlan":
        return ["vid", "name"]
    if key == "interface":
        return ["device", "name"]
    return ["name"]


def _with_inverted_children(entries: Dict[str, ModelManifestEntry]) -> Dict[str, ModelManifestEntry]:
    child_fields_by_parent: Dict[str, Dict[str, str]] = {
        kind: dict(entry.children or {}) for kind, entry in entries.items()
    }

    for child_kind, entry in entries.items():
        for parent_kind in list(entry.required_refs) + list(entry.optional_refs):
            if parent_kind not in child_fields_by_parent:
                continue
            child_fields_by_parent[parent_kind].setdefault(child_kind, _child_field_name_for_kind(child_kind))

    updated: Dict[str, ModelManifestEntry] = {}
    for kind, entry in entries.items():
        updated[kind] = ModelManifestEntry(
            kind=entry.kind,
            key_fields=list(entry.key_fields),
            children=child_fields_by_parent.get(kind, {}),
            required_refs=list(entry.required_refs),
            optional_refs=list(entry.optional_refs),
        )

    return updated


def _child_field_name_for_kind(kind: str) -> str:
    snake = _kind_to_snake(kind)
    if snake.endswith("y"):
        return snake[:-1] + "ies"
    if snake.endswith("s"):
        return snake + "es"
    return snake + "s"


def _kind_to_snake(kind: str) -> str:
    text = str(kind or "").strip()
    if "::" in text:
        text = text.split("::", 1)[1]

    chars: List[str] = []
    prev_is_lower_or_digit = False
    for ch in text:
        if ch.isupper() and prev_is_lower_or_digit:
            chars.append("_")
        if ch.isalnum():
            chars.append(ch.lower())
            prev_is_lower_or_digit = ch.islower() or ch.isdigit()
        else:
            if chars and chars[-1] != "_":
                chars.append("_")
            prev_is_lower_or_digit = False

    snake = "".join(chars).strip("_")
    while "__" in snake:
        snake = snake.replace("__", "_")
    return snake


def _normalize_token(value: Any) -> str:
    return "".join(ch.lower() for ch in str(value or "") if ch.isalnum())


def _pynetbox_path(*, app_label: str, model: str, rest_api_endpoint: str = "") -> str:
    app = app_label.replace("-", "_")
    endpoint = ""

    # Prefer the concrete REST endpoint segment from object-types because
    # model names are often singular (e.g. ipaddress) while pynetbox uses
    # plural endpoint attrs (e.g. ip_addresses).
    path = str(rest_api_endpoint or "").strip().strip("/")
    if path:
        parts = [part for part in path.split("/") if part]
        if len(parts) >= 3 and parts[0] == "api":
            endpoint = parts[-1].replace("-", "_")

    if not endpoint:
        endpoint = model.replace("-", "_")

    if app == "custom_objects":
        return f"plugins.custom_objects.{endpoint}"
    return f"{app}.{endpoint}"


def _iter_custom_object_types(*, api: Any):
    app = api.plugins.custom_objects
    endpoint = getattr(app, "custom_object_types", None)
    if endpoint is not None:
        return endpoint.all(limit=0)

    endpoint_factory = getattr(app, "endpoint", None)
    if callable(endpoint_factory):
        return endpoint_factory("custom_object_types").all(limit=0)

    return app.types.all(limit=0)
