"""Compatibility re-export for ``data.polymarket_replay`` (v4 Ticket 07)."""

from __future__ import annotations

from goalx_backend.data import polymarket_replay as _impl
from goalx_backend.data.polymarket_replay import *  # noqa: F403

__all__ = [name for name in dir(_impl) if not name.startswith("__")]


def __getattr__(name: str) -> object:
    """Forward private/compatibility attribute lookups to ``data.polymarket_replay``."""
    return getattr(_impl, name)
