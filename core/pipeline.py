from __future__ import annotations

from typing import Any, Dict, Iterable, List

from .base.model import CanonicalObject
from .context import SyncContext
from .netbox.model.manifest import ModelManifestEntry
from .registry import SourcePlugin
from .repository import SourceRepository


class Pipeline:
    """Orchestrates source fetch/parse into repository."""

    def __init__(self, repository: SourceRepository, manifest: Dict[str, ModelManifestEntry]) -> None:
        self.repository = repository
        self.manifest = manifest

    def run_source(self, plugin: SourcePlugin, context: SyncContext) -> Dict[str, Any]:
        raw = plugin.fetch(plugin.config.options, context)
        parsed = plugin.parse(raw, plugin.config.options, context)
        inserted = self._store_records(parsed, plugin, context)

        return {
            "source": plugin.directory_name,
            "tag": plugin.config.tag,
            "records_in": len(raw) if isinstance(raw, list) else None,
            "records_parsed": inserted,
        }

    def _store_records(self, records: Iterable[Dict[str, Any]], plugin: SourcePlugin, context: SyncContext) -> int:
        count = 0
        for item in records:
            kind = str(item.get("kind") or "").strip()
            key = str(item.get("key") or "").strip()
            attributes = item.get("attributes") or {}
            if not kind or not key or not isinstance(attributes, dict):
                continue

            if kind not in self.manifest:
                raise ValueError(
                    "Source produced kind not present in effective manifest: "
                    f"source={plugin.directory_name} tag={plugin.config.tag} kind={kind} key={key}"
                )

            required = plugin.config.required_fields.get(kind, [])
            if required and not _has_required_fields(attributes, required):
                context.logger.warning(
                    "Skip source=%s kind=%s key=%s due to missing required fields: %s",
                    plugin.directory_name,
                    kind,
                    key,
                    ", ".join(required),
                )
                continue

            managed = plugin.config.managed_fields.get(kind, [])
            if managed:
                attributes = {k: v for k, v in attributes.items() if k in managed}
                if not attributes:
                    continue

            obj = CanonicalObject(kind=kind, key=key, attributes=attributes)
            self.repository.upsert(obj, source_tag=plugin.config.tag, import_date=context.import_date)
            count += 1

        return count


def _has_required_fields(attributes: Dict[str, Any], required: List[str]) -> bool:
    for field in required:
        if field not in attributes:
            return False
        value = attributes.get(field)
        if value is None:
            return False
        if isinstance(value, str) and value.strip() == "":
            return False
    return True
