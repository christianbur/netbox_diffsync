from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Iterable, List, Tuple

from .base.model import CanonicalObject
from .netbox.adapter.diffsync_adapter import build_diffsync_adapters, diffsync_is_available
from .netbox.model.manifest import ModelManifestEntry


@dataclass
class DiffPlanResult:
    mode: str
    summary: Dict[str, int]
    by_kind: Dict[str, Dict[str, int]]
    notes: List[str]


def build_diff_plan(
    *,
    source_objects: Iterable[CanonicalObject],
    previous_objects: Iterable[CanonicalObject],
    manifest: Dict[str, ModelManifestEntry],
    kind_schemas: Dict[str, Dict[str, object]] | None = None,
    delete_mode: str = "tombstone_only",
    active_source_tags: Iterable[str] | None = None,
) -> DiffPlanResult:
    """Build diff plan against previous snapshot with optional native DiffSync summary."""
    src_list = list(source_objects)
    prev_list = list(previous_objects)

    by_kind, summary = _build_manual_plan(
        src_list,
        prev_list,
        delete_mode=delete_mode,
        active_source_tags=active_source_tags,
    )

    notes: List[str] = []
    if diffsync_is_available():
        try:
            src_adapter, dst_adapter = build_diffsync_adapters(
                src_list,
                prev_list,
                manifest,
                kind_schemas=kind_schemas,
            )
            diff = src_adapter.diff_to(dst_adapter)
            ds_summary = diff.summary()
            notes.append(f"Native DiffSync summary: {ds_summary}")
            mode = "native"
        except Exception as exc:
            mode = "fallback"
            notes.append(f"DiffSync available, but adapter diff failed: {exc}")
            notes.append("Using manual snapshot diff plan as fallback.")
    else:
        mode = "fallback"
        notes.append("DiffSync package not installed in runtime environment.")
        notes.append("Install dependency 'diffsync' to enable native DiffSync summary.")

    return DiffPlanResult(mode=mode, summary=summary, by_kind=by_kind, notes=notes)


def _build_manual_plan(
    source_objects: List[CanonicalObject],
    previous_objects: List[CanonicalObject],
    *,
    delete_mode: str,
    active_source_tags: Iterable[str] | None,
) -> Tuple[Dict[str, Dict[str, int]], Dict[str, int]]:
    prev_idx = {_idx_key(obj): obj for obj in previous_objects}
    src_idx = {_idx_key(obj): obj for obj in source_objects}

    by_kind: Dict[str, Dict[str, int]] = {}

    for idx, src in src_idx.items():
        stats = by_kind.setdefault(src.kind, {"create": 0, "update": 0, "tombstone": 0})
        prev = prev_idx.get(idx)

        if src.tombstone:
            stats["tombstone"] += 1
            if prev is not None and _has_changed(src, prev):
                stats["update"] += 1
            continue

        if prev is None:
            stats["create"] += 1
            continue

        if _has_changed(src, prev):
            stats["update"] += 1

    if delete_mode == "tombstone_only":
        for idx, prev in prev_idx.items():
            if idx in src_idx:
                continue
            if not _eligible_for_tombstone(prev, active_source_tags):
                continue
            stats = by_kind.setdefault(prev.kind, {"create": 0, "update": 0, "tombstone": 0})
            stats["tombstone"] += 1

    summary = {
        "create": sum(v["create"] for v in by_kind.values()),
        "update": sum(v["update"] for v in by_kind.values()),
        "delete": 0,
        "tombstone": sum(v["tombstone"] for v in by_kind.values()),
    }
    return by_kind, summary


def _idx_key(obj: CanonicalObject) -> str:
    return f"{obj.kind}::{obj.key}"


def _has_changed(current: CanonicalObject, previous: CanonicalObject) -> bool:
    if current.tombstone != previous.tombstone:
        return True
    if current.attributes != previous.attributes:
        return True
    if set(current.sources) != set(previous.sources):
        return True
    return False


def _eligible_for_tombstone(obj: CanonicalObject, active_source_tags: Iterable[str] | None) -> bool:
    if active_source_tags is None:
        return True
    if not bool(getattr(obj, "source_tags_explicit", False)):
        return False
    active = {str(tag).strip() for tag in (active_source_tags or []) if str(tag).strip()}
    owner_tags = {str(tag).strip() for tag in obj.sources if str(tag).strip() and str(tag).strip() != "tombstone"}
    return len(owner_tags) == 1 and next(iter(owner_tags)) in active
