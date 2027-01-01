"""Compatibility re-export for ``goalx_backend.betting.live_pricing`` (v4 Ticket 07)."""

from __future__ import annotations

from goalx_backend.betting import live_pricing as _impl
from goalx_backend.betting.live_pricing import *  # noqa: F403

__all__ = [name for name in dir(_impl) if not name.startswith("__")]


def __getattr__(name: str) -> object:
    """Forward private/compatibility attribute lookups to ``betting.live_pricing``."""
    return getattr(_impl, name)
