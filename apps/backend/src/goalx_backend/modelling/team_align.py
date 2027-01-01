"""Compatibility re-export for ``goalx_backend.data.team_aliases`` (v4 Ticket 07)."""

from __future__ import annotations

from goalx_backend.data import team_aliases as _impl
from goalx_backend.data.team_aliases import *  # noqa: F403

__all__ = [name for name in dir(_impl) if not name.startswith("__")]
