from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Set


@dataclass
class CanonicalObject:
    """Canonical object shared by all sources."""

    kind: str
    key: str
    attributes: Dict[str, Any] = field(default_factory=dict)
    sources: Set[str] = field(default_factory=set)
    source_tags_explicit: bool = False
    import_date: str = ""
    lifecycle_import_source_added: bool = False
    tombstone: bool = False
