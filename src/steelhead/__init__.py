"""Steelhead: a minimal single-instance personal memory kernel."""

from .db import SCHEMA_VERSION
from .store import Store

__all__ = ["SCHEMA_VERSION", "Store"]
__version__ = "0.1.0"
