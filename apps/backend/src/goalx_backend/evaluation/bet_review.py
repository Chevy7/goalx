"""Compatibility re-export for ``goalx_backend.betting.bet_review`` (v4 Ticket 07)."""

from __future__ import annotations

from goalx_backend.betting import bet_review as _impl
from goalx_backend.betting.bet_review import *  # noqa: F403

__all__ = [name for name in dir(_impl) if not name.startswith("__")]


def __getattr__(name: str) -> object:
    """Forward private/compatibility attribute lookups to ``betting.bet_review``."""
    return getattr(_impl, name)
