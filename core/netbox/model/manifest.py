from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Set


@dataclass(frozen=True)
class ModelManifestEntry:
    """Canonical model metadata and dependencies."""

    kind: str
    key_fields: List[str]
    children: Dict[str, str] = field(default_factory=dict)
    required_refs: List[str] = field(default_factory=list)
    optional_refs: List[str] = field(default_factory=list)


DEFAULT_MANIFEST: Dict[str, ModelManifestEntry] = {}


def get_manifest_entry(kind: str) -> Optional[ModelManifestEntry]:
    return DEFAULT_MANIFEST.get(kind)


def build_effective_manifest(*, netbox_config: Dict[str, Any], logger: Any = None) -> Dict[str, ModelManifestEntry]:
    """Build manifest purely from dynamic NetBox schema discovery via pynetbox."""
    manifest: Dict[str, ModelManifestEntry] = {}

    try:
        from ...schema.netbox_schema import discover_dynamic_manifest_entries

        manifest.update(discover_dynamic_manifest_entries(netbox_config=netbox_config, logger=logger))
    except Exception as exc:
        if logger is not None:
            logger.warning("Dynamic manifest discovery failed: %s", exc)

    return manifest


def reduce_manifest_for_kinds(
    *,
    manifest: Dict[str, ModelManifestEntry],
    selected_kinds: Iterable[str],
) -> Dict[str, ModelManifestEntry]:
    """Reduce manifest to selected kinds plus transitive dependencies.

    Includes only forward required/optional references.
    Reverse child relationships stay on retained entries but must not pull
    unrelated kinds into the active manifest closure.
    Unknown kinds are ignored to keep the function permissive for source input.
    """
    roots = {str(kind).strip() for kind in selected_kinds if str(kind).strip()}
    roots = {kind for kind in roots if kind in manifest}
    if not roots:
        return manifest

    keep: Set[str] = set()
    stack: List[str] = sorted(roots)

    while stack:
        kind = stack.pop()
        if kind in keep:
            continue

        keep.add(kind)
        entry = manifest.get(kind)
        if entry is None:
            continue

        related = list(entry.required_refs) + list(entry.optional_refs)
        for ref_kind in related:
            if ref_kind in manifest and ref_kind not in keep:
                stack.append(ref_kind)

    return {kind: entry for kind, entry in manifest.items() if kind in keep}
