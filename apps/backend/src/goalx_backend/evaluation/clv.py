"""Compatibility re-export for ``goalx_backend.betting.clv`` (v4 Ticket 07)."""

from __future__ import annotations

from goalx_backend.betting import clv as _impl
from goalx_backend.betting.clv import *  # noqa: F403

__all__ = [name for name in dir(_impl) if not name.startswith("__")]


def __getattr__(name: str) -> object:
    """Forward private/compatibility attribute lookups to ``betting.clv``."""
    return getattr(_impl, name)
