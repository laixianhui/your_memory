"""Local web admin console for human memory governance.

The console is a human-only surface. It never exposes model tools and never
reuses the chat/work bearer tokens.
"""

from __future__ import annotations

from .app import create_admin_app

__all__ = ["create_admin_app"]
