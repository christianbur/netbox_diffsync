from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

from ..base.model import CanonicalObject


def snapshot_path(runtime_dir: str) -> Path:
    return Path(runtime_dir) / "state" / "source_snapshot.json"


def load_snapshot(runtime_dir: str) -> List[CanonicalObject]:
    path = snapshot_path(runtime_dir)
    if not path.exists():
        return []

    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        return []

    objects: List[CanonicalObject] = []
    for row in data:
        if not isinstance(row, dict):
            continue
        kind = str(row.get("kind") or "").strip()
        key = str(row.get("key") or "").strip()
        if not kind or not key:
            continue

        attrs = row.get("attributes")
        if not isinstance(attrs, dict):
            attrs = {}

        src = row.get("sources")
        if not isinstance(src, list):
            src = []

        obj = CanonicalObject(
            kind=kind,
            key=key,
            attributes=attrs,
            sources={str(s) for s in src if isinstance(s, str)},
            source_tags_explicit=bool(src),
            import_date=str(row.get("import_date") or ""),
            tombstone=bool(row.get("tombstone", False)),
        )
        objects.append(obj)

    return objects


def save_snapshot(runtime_dir: str, objects: List[CanonicalObject]) -> Path:
    path = snapshot_path(runtime_dir)
    path.parent.mkdir(parents=True, exist_ok=True)

    payload: List[Dict[str, Any]] = []
    for obj in objects:
        payload.append(
            {
                "kind": obj.kind,
                "key": obj.key,
                "attributes": obj.attributes,
                "sources": sorted(obj.sources),
                "source_tags_explicit": obj.source_tags_explicit,
                "import_date": obj.import_date,
                "tombstone": obj.tombstone,
            }
        )

    path.write_text(json.dumps(payload, ensure_ascii=True, indent=2, sort_keys=True), encoding="utf-8")
    return path
