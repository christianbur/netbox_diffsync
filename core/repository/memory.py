from __future__ import annotations

from copy import deepcopy
from typing import Dict, Iterable, List, Set, Tuple

from ..base.model import CanonicalObject


TOMBSTONE_SOURCE_TAG = "tombstone"


def _eligible_for_tombstone(*, sources: Set[str], active_source_tags: Set[str]) -> bool:
    owner_tags = {str(tag).strip() for tag in sources if str(tag).strip() and tag != TOMBSTONE_SOURCE_TAG}
    active = {str(tag).strip() for tag in active_source_tags if str(tag).strip()}
    return len(owner_tags) == 1 and next(iter(owner_tags)) in active


class SourceRepository:
    """In memory desired-state repository with source ownership tracking."""

    def __init__(self) -> None:
        self._objects: Dict[Tuple[str, str], CanonicalObject] = {}
        self._seen_tags_by_object: Dict[Tuple[str, str], Set[str]] = {}

    def upsert(self, obj: CanonicalObject, source_tag: str, import_date: str) -> CanonicalObject:
        key = (obj.kind, obj.key)
        seen_tags = self._seen_tags_by_object.setdefault(key, set())
        clean_source_tag = str(source_tag).strip()
        if clean_source_tag:
            seen_tags.add(clean_source_tag)

        current = self._objects.get(key)
        if current is None:
            if clean_source_tag:
                obj.sources.add(clean_source_tag)
            obj.sources.discard(TOMBSTONE_SOURCE_TAG)
            obj.source_tags_explicit = True
            obj.lifecycle_import_source_added = bool(clean_source_tag)
            if clean_source_tag and not str(obj.import_date or "").strip():
                obj.import_date = import_date
            current = obj
            current.tombstone = False
            self._objects[key] = current
            return current

        current.attributes.update(obj.attributes)

        tag_was_added = False
        if clean_source_tag and clean_source_tag not in current.sources:
            current.sources.add(clean_source_tag)
            tag_was_added = True

        if TOMBSTONE_SOURCE_TAG in current.sources and clean_source_tag:
            current.sources.discard(TOMBSTONE_SOURCE_TAG)

        if tag_was_added:
            current.source_tags_explicit = True
            current.lifecycle_import_source_added = True
            if clean_source_tag and not str(current.import_date or "").strip():
                current.import_date = import_date
        elif not str(current.import_date or "").strip() and clean_source_tag:
            current.import_date = import_date
            current.source_tags_explicit = True
            current.lifecycle_import_source_added = True

        current.tombstone = False
        return current

    def seed_missing_from_previous(self, previous_objects: Iterable[CanonicalObject]) -> int:
        """Insert prior objects that are absent in current run to support tombstone lifecycle."""
        added = 0
        for prev in previous_objects:
            if prev.tombstone or prev.sources == {TOMBSTONE_SOURCE_TAG}:
                continue
            key = (prev.kind, prev.key)
            if key in self._objects:
                continue

            seeded = CanonicalObject(
                kind=prev.kind,
                key=prev.key,
                attributes=deepcopy(prev.attributes),
                sources=set(prev.sources),
                source_tags_explicit=bool(getattr(prev, "source_tags_explicit", False)),
                import_date=prev.import_date,
                lifecycle_import_source_added=False,
                tombstone=bool(prev.tombstone),
            )
            self._objects[key] = seeded
            self._seen_tags_by_object.setdefault(key, set())
            added += 1

        return added

    def remove_source_ownership(self, active_source_tags: Set[str], import_date: str = "") -> int:
        """Remove source ownership only for active tags not observed in current run.

        Example: if an object had tags {a,b,c} and this run only a+b still report the object,
        tag c remains only when c is not active. If c is active and no current record exists,
        c is removed from the object.
        """
        changed = 0
        active = {str(tag).strip() for tag in active_source_tags if str(tag).strip()}

        for key, obj in self._objects.items():
            before = set(obj.sources)
            before_tombstone = bool(obj.tombstone)
            seen = self._seen_tags_by_object.get(key, set())
            before_non_tomb = {tag for tag in before if tag != TOMBSTONE_SOURCE_TAG}

            for tag in list(obj.sources):
                if tag == TOMBSTONE_SOURCE_TAG:
                    continue
                if tag in active and tag not in seen:
                    obj.sources.discard(tag)

            after_non_tomb = {tag for tag in obj.sources if tag != TOMBSTONE_SOURCE_TAG}
            had_only_active_owner_tags = bool(getattr(obj, "source_tags_explicit", False)) and _eligible_for_tombstone(sources=before, active_source_tags=active)
            became_unowned = bool(before_non_tomb) and not after_non_tomb

            if became_unowned and had_only_active_owner_tags:
                obj.sources = {TOMBSTONE_SOURCE_TAG}
                obj.tombstone = True
                obj.lifecycle_import_source_added = False
            else:
                if after_non_tomb and TOMBSTONE_SOURCE_TAG in obj.sources:
                    obj.sources.discard(TOMBSTONE_SOURCE_TAG)
                obj.tombstone = (obj.sources == {TOMBSTONE_SOURCE_TAG})

            if obj.sources != before or bool(obj.tombstone) != before_tombstone:
                changed += 1

        return changed

    def mark_tombstone_when_unowned(self, import_date: str = "") -> int:
        marked = 0
        for obj in self._objects.values():
            # Do not tombstone unowned/untagged objects implicitly. Keep this step
            # as a state normalizer for already-tombstoned source sets.
            if obj.sources != {TOMBSTONE_SOURCE_TAG}:
                continue
            if not obj.tombstone:
                obj.tombstone = True
                obj.lifecycle_import_source_added = False
                marked += 1
        return marked

    def all(self) -> Iterable[CanonicalObject]:
        return self._objects.values()

    def kinds(self) -> List[str]:
        return sorted({obj.kind for obj in self._objects.values()})

    def count_by_kind(self) -> Dict[str, int]:
        counts: Dict[str, int] = {}
        for obj in self._objects.values():
            counts[obj.kind] = counts.get(obj.kind, 0) + 1
        return dict(sorted(counts.items(), key=lambda item: item[0]))

    def count(self) -> int:
        return len(self._objects)
