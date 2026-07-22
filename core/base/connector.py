from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Dict


class BaseConnector(ABC):
    """Source connector contract: fetch raw data only."""

    @abstractmethod
    def fetch(self, config: Dict[str, Any], context: Any) -> Any:
        """Fetch raw data from one source."""
        raise NotImplementedError
