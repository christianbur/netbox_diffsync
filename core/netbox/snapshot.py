from __future__ import annotations

import json
import re
from typing import Any, Dict, Iterable, List, Tuple

from ..base.model import CanonicalObject
from ..schema import discover_dynamic_kind_endpoints


def _load_rows_from_endpoint(
    *,
    kind: str,
    endpoint: Any,
    loaded: List[CanonicalObject],
    logger: Any,
    default_sources: set[str],
    key_builder: Any,
    attrs_builder: Any,
) -> int:
    count = 0
    for row in endpoint.all(limit=0):
        sources, import_date = _extract_lifecycle(row)
        if not sources and default_sources:
            sources = set(default_sources)

        attrs = attrs_builder(row)
        key = key_builder(row, attrs)
        if not key:
            continue

        loaded.append(
            CanonicalObject(
                kind=kind,
                key=key,
                attributes=attrs,
                sources=sources,
                source_tags_explicit=bool(_extract_lifecycle(row)[0]),
                import_date=import_date,
                tombstone=False,
            )
        )
        count += 1
        _log_preload_progress(logger=logger, kind=kind, count=count)
    return count


def load_netbox_snapshot(
    *,
    netbox_config: Dict[str, Any],
    required_kinds: Iterable[str],
    logger: Any,
    default_source_tags: Iterable[str] | None = None,
) -> Tuple[List[CanonicalObject], List[str]]:
    """Load destination state from NetBox for the selected kinds."""
    notes: List[str] = []
    required = set(required_kinds)

    url = str(netbox_config.get("url") or "").strip()
    token = str(netbox_config.get("token") or "").strip()
    validate_certs = bool(netbox_config.get("validate_certs", False))
    threading = bool(netbox_config.get("threading", False))
    strict_filters = bool(netbox_config.get("strict_filters", True))
    max_workers = _positive_int_or_none(netbox_config.get("max_workers"))
    pagination = str(netbox_config.get("pagination") or "").strip()

    if not url or not token:
        notes.append("NetBox preload skipped: netbox.url or netbox.token not configured.")
        return [], notes

    try:
        import pynetbox
    except Exception:
        notes.append("NetBox preload skipped: pynetbox package not installed.")
        return [], notes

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

    loaded: List[CanonicalObject] = []
    endpoint_cache: Dict[str, Any | None] = {}
    default_sources = {str(tag).strip() for tag in (default_source_tags or []) if str(tag).strip()}

    if "IPAddress" in required:
        logger.info("NetBox preload: loading IPAddress objects")
        endpoint = _require_dynamic_endpoint(
            api=api,
            kind="IPAddress",
            kind_endpoints=kind_endpoints,
            endpoint_cache=endpoint_cache,
        )
        _load_rows_from_endpoint(
            kind="IPAddress",
            endpoint=endpoint,
            loaded=loaded,
            logger=logger,
            default_sources=default_sources,
            key_builder=lambda row, attrs: str(getattr(row, "address", "") or ""),
            attrs_builder=lambda row: {
                "address": str(getattr(row, "address", "") or ""),
                "description": str(getattr(row, "description", "") or ""),
                "status": str(getattr(getattr(row, "status", None), "value", "") or ""),
            },
        )

    if "Prefix" in required:
        logger.info("NetBox preload: loading Prefix objects")
        endpoint = _require_dynamic_endpoint(
            api=api,
            kind="Prefix",
            kind_endpoints=kind_endpoints,
            endpoint_cache=endpoint_cache,
        )
        _load_rows_from_endpoint(
            kind="Prefix",
            endpoint=endpoint,
            loaded=loaded,
            logger=logger,
            default_sources=default_sources,
            key_builder=lambda row, attrs: str(getattr(row, "prefix", "") or ""),
            attrs_builder=lambda row: {
                "prefix": str(getattr(row, "prefix", "") or ""),
                "description": str(getattr(row, "description", "") or ""),
                "status": str(getattr(getattr(row, "status", None), "value", "") or ""),
            },
        )

    if "Interface" in required:
        logger.info("NetBox preload: loading Interface objects")
        endpoint = _require_dynamic_endpoint(
            api=api,
            kind="Interface",
            kind_endpoints=kind_endpoints,
            endpoint_cache=endpoint_cache,
        )
        _load_rows_from_endpoint(
            kind="Interface",
            endpoint=endpoint,
            loaded=loaded,
            logger=logger,
            default_sources=default_sources,
            key_builder=lambda row, attrs: f"{attrs.get('device', '')}::{attrs.get('name', '')}" if attrs.get("device") and attrs.get("name") else "",
            attrs_builder=lambda row: {
                "device": str(getattr(getattr(row, "device", None), "name", "") or ""),
                "name": str(getattr(row, "name", "") or ""),
                "description": str(getattr(row, "description", "") or ""),
                "enabled": bool(getattr(row, "enabled", True)),
            },
        )

    if "CustomObject::NsmLabel" in required:
        logger.info("NetBox preload: loading CustomObject::NsmLabel objects")
        label_count = 0
        _log_preload_progress(logger=logger, kind="CustomObject::NsmLabel", count=label_count)
        endpoint = _resolve_endpoint_for_kind(
            api=api,
            kind="CustomObject::NsmLabel",
            endpoint_cache=endpoint_cache,
            kind_endpoints=kind_endpoints,
        )
        if endpoint is not None:
            for row in endpoint.all(limit=0):
                sources, import_date = _extract_lifecycle(row)
                if not sources and default_sources:
                    sources = set(default_sources)
                name = str(getattr(row, "name", "") or "").strip()
                if not name:
                    continue

                loaded.append(
                    CanonicalObject(
                        kind="CustomObject::NsmLabel",
                        key=name,
                        attributes={
                            "name": name,
                            "status": str(getattr(row, "status", "") or ""),
                            "label_type": str(getattr(row, "label_type", "") or ""),
                            "description": getattr(row, "description", None),
                            "color": getattr(row, "color", None),
                            "comments": getattr(row, "comments", None),
                        },
                        sources=sources,
                        source_tags_explicit=bool(_extract_lifecycle(row)[0]),
                        import_date=import_date,
                        tombstone=False,
                    )
                )
                label_count += 1
                _log_preload_progress(logger=logger, kind="CustomObject::NsmLabel", count=label_count)
        else:
            for row in _nsm_label_rows(api=api):
                sources, import_date = _extract_lifecycle(row)
                name = str(row.get("name") or "").strip()
                if not name:
                    continue

                loaded.append(
                    CanonicalObject(
                        kind="CustomObject::NsmLabel",
                        key=name,
                        attributes={
                            "name": name,
                            "status": str(row.get("status") or ""),
                            "label_type": str(row.get("label_type") or ""),
                            "description": row.get("description"),
                            "color": row.get("color"),
                            "comments": row.get("comments"),
                        },
                        sources=sources,
                        import_date=import_date,
                        tombstone=False,
                    )
                )
                label_count += 1
                _log_preload_progress(logger=logger, kind="CustomObject::NsmLabel", count=label_count)

    unsupported: List[str] = []
    generic_kinds = sorted(required.difference({"IPAddress", "Prefix", "Interface", "CustomObject::NsmLabel"}))
    for kind in generic_kinds:
        endpoint = _resolve_endpoint_for_kind(
            api=api,
            kind=kind,
            endpoint_cache=endpoint_cache,
            kind_endpoints=kind_endpoints,
        )
        if endpoint is None:
            unsupported.append(kind)
            continue
        try:
            count = _load_generic_kind(kind=kind, endpoint=endpoint, loaded=loaded)
        except Exception as exc:
            unsupported.append(kind)
            notes.append(f"NetBox preload skipped kind {kind}: {exc}")
            continue
        if count > 0:
            logger.info("NetBox preload: loaded %s objects for generic kind %s", count, kind)

    if unsupported:
        notes.append(f"NetBox preload skipped unsupported kinds: {unsupported}")

    notes.append(f"NetBox preload loaded objects: {len(loaded)}")
    return loaded, notes


def _extract_lifecycle(row: Any) -> Tuple[set[str], str]:
    cf = {}
    if isinstance(row, dict):
        cf = row.get("custom_fields") or {}
    else:
        cf = getattr(row, "custom_fields", None) or {}
    src = cf.get("import_source") or []
    sources = set(src) if isinstance(src, list) else set()
    import_date = str(cf.get("import_date") or "")
    return sources, import_date


def _log_preload_progress(*, logger: Any, kind: str, count: int) -> None:
    if count == 0 or count % 250 == 0:
        logger.info("NetBox preload progress: loaded %s %s objects", count, kind)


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


def _nsm_label_rows(*, api: Any) -> List[Dict[str, Any]]:
    url = str(api.base_url).rstrip("/") + "/plugins/custom-objects/nsm_label/?limit=0"
    token = str(getattr(api, "token", "") or "")
    headers = {"Authorization": f"Token {token}"} if token else None
    response = api.http_session.get(url, headers=headers, timeout=60)
    response.raise_for_status()
    data = json.loads(response.text) if response.text else {}
    rows = data.get("results") if isinstance(data, dict) else []
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, dict)]


def _custom_object_endpoint(*, api: Any, slug: str) -> Any | None:
    app = api.plugins.custom_objects
    endpoint_factory = getattr(app, "endpoint", None)
    if callable(endpoint_factory):
        return endpoint_factory(slug)
    return None


def _require_dynamic_endpoint(
    *,
    api: Any,
    kind: str,
    kind_endpoints: Dict[str, Dict[str, str]],
    endpoint_cache: Dict[str, Any | None],
) -> Any:
    endpoint = _resolve_endpoint_for_kind(
        api=api,
        kind=kind,
        endpoint_cache=endpoint_cache,
        kind_endpoints=kind_endpoints,
    )
    if endpoint is None:
        raise ValueError(f"no dynamic endpoint mapping available for kind: {kind}")
    return endpoint


def _resolve_endpoint_for_kind(
    *,
    api: Any,
    kind: str,
    endpoint_cache: Dict[str, Any | None],
    kind_endpoints: Dict[str, Dict[str, str]],
) -> Any | None:
    if kind in endpoint_cache:
        return endpoint_cache[kind]

    endpoint: Any | None = None

    endpoint_info = kind_endpoints.get(kind) or {}
    pynetbox_path = str(endpoint_info.get("pynetbox_path") or "").strip()
    if pynetbox_path:
        endpoint = _resolve_pynetbox_path(api=api, path=pynetbox_path)

    if endpoint is None and kind.startswith("CustomObject::"):
        endpoint = _custom_object_endpoint(api=api, slug=_kind_to_custom_object_slug(kind))

    endpoint_cache[kind] = endpoint
    return endpoint


def _load_generic_kind(*, kind: str, endpoint: Any, loaded: List[CanonicalObject]) -> int:
    count = 0
    for row in endpoint.all(limit=0):
        attrs = _record_to_dict(row)
        key = _guess_key_for_kind(kind=kind, attrs=attrs)
        if not key:
            continue
        sources, import_date = _extract_lifecycle(row)
        loaded.append(
            CanonicalObject(
                kind=kind,
                key=key,
                attributes=attrs,
                sources=sources,
                import_date=import_date,
                tombstone=False,
            )
        )
        count += 1
    return count


def _record_to_dict(row: Any) -> Dict[str, Any]:
    if isinstance(row, dict):
        return dict(row)
    serialize = getattr(row, "serialize", None)
    if callable(serialize):
        try:
            data = serialize()
        except Exception:
            data = None
        if isinstance(data, dict):
            return data
    if hasattr(row, "__dict__") and isinstance(row.__dict__, dict):
        return {k: v for k, v in row.__dict__.items() if not k.startswith("_")}
    return {}


def _guess_key_for_kind(*, kind: str, attrs: Dict[str, Any]) -> str:
    for candidate in ["name", "slug", "address", "prefix", "model", "id"]:
        value = attrs.get(candidate)
        if value is not None and str(value).strip():
            return str(value).strip()
    if kind == "Interface":
        device = attrs.get("device")
        iface = attrs.get("name")
        if isinstance(device, dict):
            device_name = str(device.get("name") or "").strip()
            iface_name = str(iface or "").strip()
            if device_name and iface_name:
                return f"{device_name}::{iface_name}"
    return ""


def _kind_to_custom_object_slug(kind: str) -> str:
    tail = kind.split("::", 1)[1] if "::" in kind else kind
    slug = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", tail).lower()
    return slug.replace("-", "_")


def _resolve_pynetbox_path(*, api: Any, path: str) -> Any | None:
    current: Any = api
    for part in [segment for segment in path.split(".") if segment]:
        current = getattr(current, part, None)
        if current is None:
            return None
    return current
