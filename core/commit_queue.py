from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Iterable, List, Tuple

from .base.model import CanonicalObject


@dataclass
class PlannedChange:
    operation: str
    kind: str
    key: str


def build_commit_queue(
    *,
    source_objects: Iterable[CanonicalObject],
    destination_objects: Iterable[CanonicalObject],
    dependency_order: List[str],
    delete_mode: str,
    active_source_tags: Iterable[str] | None = None,
) -> List[PlannedChange]:
    """Build an ordered change queue (create/update/tombstone)."""
    src_idx = {_idx(obj): obj for obj in source_objects}
    dst_idx = {_idx(obj): obj for obj in destination_objects}

    kind_rank = {kind: i for i, kind in enumerate(dependency_order)}

    changes: List[PlannedChange] = []

    for idx, src in src_idx.items():
        dst = dst_idx.get(idx)

        if src.tombstone:
            if dst is None:
                # Already absent in destination baseline.
                continue
            if _same(src, dst):
                continue
            changes.append(PlannedChange(operation="tombstone", kind=src.kind, key=src.key))
            continue

        if dst is None:
            changes.append(PlannedChange(operation="create", kind=src.kind, key=src.key))
            continue

        if not _same(src, dst):
            changes.append(PlannedChange(operation="update", kind=src.kind, key=src.key))

    if delete_mode == "tombstone_only":
        for idx, dst in dst_idx.items():
            if idx in src_idx:
                continue
            if not _eligible_for_tombstone(dst, active_source_tags):
                continue
            changes.append(PlannedChange(operation="tombstone", kind=dst.kind, key=dst.key))
    elif delete_mode == "hard_delete":
        for idx, dst in dst_idx.items():
            if idx in src_idx:
                continue
            if not _eligible_for_tombstone(dst, active_source_tags):
                continue
            changes.append(PlannedChange(operation="delete", kind=dst.kind, key=dst.key))

    # Order operations by model dependency first, then deterministic key.
    changes.sort(key=lambda c: (kind_rank.get(c.kind, 9999), c.kind, c.key, c.operation))
    return changes


def summarize_changes(changes: Iterable[PlannedChange]) -> Dict[str, int]:
    summary = {"create": 0, "update": 0, "tombstone": 0, "delete": 0}
    for change in changes:
        if change.operation in summary:
            summary[change.operation] += 1
    return summary


def _idx(obj: CanonicalObject) -> Tuple[str, str]:
    return obj.kind, obj.key


def _same(left: CanonicalObject, right: CanonicalObject) -> bool:
    return (
        left.tombstone == right.tombstone
        and left.attributes == right.attributes
        and set(left.sources) == set(right.sources)
    )


def _eligible_for_tombstone(obj: CanonicalObject, active_source_tags: Iterable[str] | None) -> bool:
    if active_source_tags is None:
        return True
    if not bool(getattr(obj, "source_tags_explicit", False)):
        return False
    active = {str(tag).strip() for tag in (active_source_tags or []) if str(tag).strip()}
    owner_tags = {str(tag).strip() for tag in obj.sources if str(tag).strip() and str(tag).strip() != "tombstone"}
    return len(owner_tags) == 1 and next(iter(owner_tags)) in active
