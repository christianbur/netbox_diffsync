from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None


@dataclass
class GlobalConfig:
    """Global runtime configuration."""

    runtime_dir: str = "/tmp/netbox_sync_runtime"
    workdir: Dict[str, Any] = field(default_factory=dict)
    logging: Dict[str, Any] = field(default_factory=lambda: {"level": "INFO"})
    parallel: Dict[str, Any] = field(default_factory=lambda: {"workers": 4})
    netbox: Dict[str, Any] = field(default_factory=dict)
    sync: Dict[str, Any] = field(default_factory=lambda: {"create": True, "update": True, "delete": False})
    lifecycle: Dict[str, Any] = field(default_factory=lambda: {"delete_mode": "tombstone_only"})


@dataclass
class SourceLocalConfig:
    """Per source local configuration."""

    name: str
    enabled: bool
    tag: str
    runtime: str = "python"
    source_type: str = "generic"
    provides: List[str] = field(default_factory=list)
    managed_fields: Dict[str, List[str]] = field(default_factory=dict)
    required_fields: Dict[str, List[str]] = field(default_factory=dict)
    optional_fields: Dict[str, List[str]] = field(default_factory=dict)
    ignore_unmatched_destination: bool = True
    options: Dict[str, Any] = field(default_factory=dict)


def load_yaml_file(path: Path) -> Dict[str, Any]:
    if not path.exists():
        raise FileNotFoundError(f"Config not found: {path}")

    text = path.read_text(encoding="utf-8")
    if yaml is not None:
        data = yaml.safe_load(text)
    else:
        data = _minimal_yaml_load(text)

    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ValueError(f"Config must be a mapping: {path}")
    return data


def _minimal_yaml_load(text: str) -> Any:
    """Parse a small YAML subset used by local source/global configs."""
    lines: List[tuple[int, str]] = []
    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        lines.append((indent, raw[indent:]))

    value, idx = _parse_block(lines, 0, 0)
    if idx != len(lines):
        raise ValueError("Invalid YAML structure in config")
    return value


def _parse_block(lines: List[tuple[int, str]], start: int, indent: int) -> tuple[Any, int]:
    if start >= len(lines):
        return {}, start

    first_indent, first_text = lines[start]
    if first_indent < indent:
        return {}, start

    if first_text.startswith("- "):
        return _parse_list(lines, start, indent)
    return _parse_dict(lines, start, indent)


def _parse_dict(lines: List[tuple[int, str]], start: int, indent: int) -> tuple[Dict[str, Any], int]:
    data: Dict[str, Any] = {}
    i = start

    while i < len(lines):
        line_indent, text = lines[i]
        if line_indent < indent:
            break
        if line_indent > indent:
            raise ValueError("Unexpected indentation in YAML mapping")
        if text.startswith("- "):
            raise ValueError("List item not allowed at mapping level")

        if ":" not in text:
            raise ValueError(f"Invalid mapping entry: {text}")

        key, rest = _split_mapping_entry(text)
        key = key.strip()
        rest = rest.strip()

        if key.startswith('"') and key.endswith('"') and len(key) >= 2:
            key = key[1:-1]
        elif key.startswith("'") and key.endswith("'") and len(key) >= 2:
            key = key[1:-1]

        if rest == "":
            i += 1
            if i < len(lines) and lines[i][0] > indent:
                nested, i = _parse_block(lines, i, lines[i][0])
                data[key] = nested
            else:
                data[key] = {}
        else:
            data[key] = _parse_scalar(rest)
            i += 1

    return data, i


def _parse_list(lines: List[tuple[int, str]], start: int, indent: int) -> tuple[List[Any], int]:
    items: List[Any] = []
    i = start

    while i < len(lines):
        line_indent, text = lines[i]
        if line_indent < indent:
            break
        if line_indent > indent:
            raise ValueError("Unexpected indentation in YAML list")
        if not text.startswith("- "):
            break

        rest = text[2:].strip()
        if rest == "":
            i += 1
            if i < len(lines) and lines[i][0] > indent:
                nested, i = _parse_block(lines, i, lines[i][0])
                items.append(nested)
            else:
                items.append({})
            continue

        if ":" in rest and not rest.startswith("\"") and not rest.startswith("'"):
            key, value = rest.split(":", 1)
            entry: Dict[str, Any] = {key.strip(): _parse_scalar(value.strip())}
            i += 1
            if i < len(lines) and lines[i][0] > indent:
                nested, i = _parse_block(lines, i, lines[i][0])
                if isinstance(nested, dict):
                    entry.update(nested)
                else:
                    entry["value"] = nested
            items.append(entry)
            continue

        items.append(_parse_scalar(rest))
        i += 1

    return items, i


def _parse_scalar(value: str) -> Any:
    lower = value.lower()
    if lower in {"true", "yes", "on"}:
        return True
    if lower in {"false", "no", "off"}:
        return False
    if lower in {"null", "none", "~"}:
        return None

    if value.startswith('"') and value.endswith('"') and len(value) >= 2:
        return value[1:-1]
    if value.startswith("'") and value.endswith("'") and len(value) >= 2:
        return value[1:-1]

    try:
        if "." in value:
            return float(value)
        return int(value)
    except ValueError:
        return value


def _split_mapping_entry(text: str) -> tuple[str, str]:
    in_single = False
    in_double = False

    for idx, ch in enumerate(text):
        if ch == "'" and not in_double:
            in_single = not in_single
            continue
        if ch == '"' and not in_single:
            in_double = not in_double
            continue
        if ch == ":" and not in_single and not in_double:
            return text[:idx], text[idx + 1 :]

    raise ValueError(f"Invalid mapping entry: {text}")


def load_global_config(path: Path) -> GlobalConfig:
    raw = load_yaml_file(path)
    resolved = _resolve_env_vars(raw)

    workdir = resolved.get("workdir") if isinstance(resolved.get("workdir"), dict) else {}
    parallel = resolved.get("parallel") if isinstance(resolved.get("parallel"), dict) else {}
    runtime_dir = str(resolved.get("runtime_dir") or "").strip()
    if not runtime_dir and isinstance(workdir, dict):
        root = str(workdir.get("root") or "").strip()
        runtime_name = str(workdir.get("runtime_dir") or "runtime").strip()
        if root:
            runtime_dir = str(Path(root) / runtime_name)

    netbox = resolved.get("netbox") or {}
    if not isinstance(netbox, dict):
        netbox = {}

    workers = parallel.get("workers") if isinstance(parallel, dict) else None
    try:
        worker_count = int(workers)
    except Exception:
        worker_count = 0

    if "threading" not in netbox:
        netbox["threading"] = worker_count > 1

    if "max_workers" not in netbox and worker_count > 0:
        netbox["max_workers"] = worker_count

    # Ensure token is resolved from environment when configured as ${NETBOX_TOKEN}.
    token_value = str(netbox.get("token") or "").strip()
    if token_value == "${NETBOX_TOKEN}" or not token_value:
        env_token = os.getenv("NETBOX_TOKEN", "").strip()
        if env_token:
            netbox["token"] = env_token
        elif token_value == "${NETBOX_TOKEN}":
            netbox["token"] = ""

    return GlobalConfig(
        runtime_dir=runtime_dir or "/tmp/netbox_sync_runtime",
        workdir=workdir,
        logging=resolved.get("logging") or {"level": "INFO"},
        parallel=parallel or {"workers": 4},
        netbox=netbox,
        sync=resolved.get("sync") or {"create": True, "update": True, "delete": False},
        lifecycle=resolved.get("lifecycle") or {"delete_mode": "tombstone_only"},
    )


def _resolve_env_vars(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _resolve_env_vars(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_resolve_env_vars(v) for v in value]
    if isinstance(value, str):
        return _resolve_env_string(value)
    return value


def _resolve_env_string(value: str) -> str:
    # Supports ${VAR} and leaves unchanged if the env var is not set.
    if value.startswith("${") and value.endswith("}") and len(value) > 3:
        key = value[2:-1].strip()
        return os.getenv(key, value)
    return value


def load_source_config(path: Path, source_dir_name: str) -> SourceLocalConfig:
    raw = load_yaml_file(path)

    if "enabled" not in raw:
        raise ValueError(f"Missing mandatory field 'enabled' in {path}")
    if "tag" not in raw:
        raise ValueError(f"Missing mandatory field 'tag' in {path}")

    name = str(raw.get("name") or raw.get("source_name") or source_dir_name)
    tag = str(raw.get("tag") or "").strip()
    if not tag:
        raise ValueError(f"Field 'tag' must not be empty in {path}")

    simple_fields_by_kind = _as_kind_field_map(raw.get("fields_by_kind"))
    simple_required_by_kind = _as_kind_field_map(raw.get("required_by_kind"))
    simple_optional_by_kind = _as_kind_field_map(raw.get("optional_by_kind"))

    provides = [str(item).strip() for item in list(raw.get("provides") or []) if str(item).strip()]

    managed_fields = _normalize_kind_field_map(
        field_value=raw.get("managed_fields"),
        default_value=raw.get("managed_fields_default"),
        provides=provides,
    )
    if not managed_fields and simple_fields_by_kind:
        managed_fields = simple_fields_by_kind

    required_fields = _normalize_kind_field_map(
        field_value=raw.get("required_fields"),
        default_value=raw.get("required_fields_default"),
        provides=provides,
    )
    if not required_fields and simple_required_by_kind:
        required_fields = simple_required_by_kind

    optional_fields = _normalize_kind_field_map(
        field_value=raw.get("optional_fields"),
        default_value=raw.get("optional_fields_default"),
        provides=provides,
    )
    if not optional_fields and simple_optional_by_kind:
        optional_fields = simple_optional_by_kind

    # If provides is omitted, infer it from configured kind maps.
    if not provides:
        inferred: List[str] = []
        for mapping in [managed_fields, required_fields, optional_fields, simple_fields_by_kind]:
            for kind in mapping.keys():
                if kind not in inferred:
                    inferred.append(kind)
        provides = inferred

    # If optional fields are omitted, derive them from managed minus required.
    if not optional_fields:
        for kind in provides:
            managed = list(managed_fields.get(kind) or [])
            required = set(required_fields.get(kind) or [])
            if managed:
                optional_fields[kind] = [field for field in managed if field not in required]

    return SourceLocalConfig(
        name=name,
        enabled=bool(raw.get("enabled")),
        tag=tag,
        runtime=str(raw.get("runtime") or "python"),
        source_type=str(raw.get("type") or "generic"),
        provides=provides,
        managed_fields=managed_fields,
        required_fields=required_fields,
        optional_fields=optional_fields,
        ignore_unmatched_destination=bool(raw.get("ignore_unmatched_destination", True)),
        options=dict(raw.get("options") or {}),
    )


def _normalize_kind_field_map(*, field_value: Any, default_value: Any, provides: List[str]) -> Dict[str, List[str]]:
    result: Dict[str, List[str]] = {}

    if isinstance(field_value, dict):
        for kind, fields in field_value.items():
            field_list = _as_field_list(fields)
            if field_list:
                result[str(kind)] = field_list
    elif field_value is not None:
        shared = _as_field_list(field_value)
        if shared:
            for kind in provides:
                result[kind] = list(shared)

    default_list = _as_field_list(default_value)
    if default_list:
        for kind in provides:
            if kind not in result:
                result[kind] = list(default_list)

    return result


def _as_field_list(value: Any) -> List[str]:
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, tuple):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, str):
        text = value.strip()
        return [text] if text else []
    return []


def _as_kind_field_map(value: Any) -> Dict[str, List[str]]:
    result: Dict[str, List[str]] = {}
    if not isinstance(value, dict):
        return result

    for kind, fields in value.items():
        kind_name = str(kind).strip()
        if not kind_name:
            continue
        parsed = _as_field_list(fields)
        if not parsed:
            continue
        result[kind_name] = parsed

    return result
