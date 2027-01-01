"""Compatibility re-export for ``goalx_backend.betting.bucket_face`` (v4 Ticket 07)."""

from __future__ import annotations

from goalx_backend.betting import bucket_face as _impl
from goalx_backend.betting.bucket_face import *  # noqa: F403

__all__ = [name for name in dir(_impl) if not name.startswith("__")]


def __getattr__(name: str) -> object:
    """Forward private/compatibility attribute lookups to ``betting.bucket_face``."""
    return getattr(_impl, name)
