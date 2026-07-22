"""Base contracts for connectors, parsers and canonical models."""

from .connector import BaseConnector
from .parser import BaseParser
from .model import CanonicalObject

__all__ = ["BaseConnector", "BaseParser", "CanonicalObject"]
