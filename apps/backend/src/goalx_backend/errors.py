"""
Single-root domain exception hierarchy for GoalX (v4 Ticket 07 / Ex-C7).

Every custom exception defined in ``goalx_backend`` inherits from
:class:`GoalxError` (with standard builtin mixins such as ``ValueError``,
``RuntimeError``, or ``LookupError`` retained where callers expect them).
FastAPI maps ``GoalxError`` to RFC 9457-compatible JSON containing a stable
``error_code`` field.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

_CAMEL_TO_SNAKE_1 = re.compile(r"(.)([A-Z][a-z]+)")
_CAMEL_TO_SNAKE_2 = re.compile(r"([a-z0-9])([A-Z])")


def _derive_error_code(cls_name: str) -> str:
    stem = cls_name.lstrip("_")
    for suffix in ("Error", "Exception"):
        if stem.endswith(suffix) and len(stem) > len(suffix):
            stem = stem[: -len(suffix)]
            break
    s1 = _CAMEL_TO_SNAKE_1.sub(r"\1_\2", stem)
    return _CAMEL_TO_SNAKE_2.sub(r"\1_\2", s1).upper() or "GOALX_ERROR"


class GoalxError(Exception):
    """Canonical root exception for all GoalX domain and runtime errors."""

    default_error_code: str = ""
    default_http_status: int = 400

    def __init__(
        self,
        message: object = "",
        *,
        error_code: str | None = None,
        http_status: int | None = None,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        """Initialize with structured code, HTTP status, and optional details."""
        resolved_code = (
            error_code
            if error_code is not None
            else (self.default_error_code or _derive_error_code(type(self).__name__))
        )
        self.error_code = resolved_code
        self.http_status = (
            http_status if http_status is not None else self.default_http_status
        )
        self.details: dict[str, Any] = dict(details) if details is not None else {}
        super().__init__(message)


__all__ = ["GoalxError"]
