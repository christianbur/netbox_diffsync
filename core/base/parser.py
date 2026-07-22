from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Dict, Iterable


class BaseParser(ABC):
    """Parser contract: raw input to canonical records."""

    @abstractmethod
    def parse(self, raw: Any, config: Dict[str, Any], context: Any) -> Iterable[Dict[str, Any]]:
        """Parse source raw payload into canonical records."""
        raise NotImplementedError
