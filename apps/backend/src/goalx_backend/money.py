"""
Exact integer-cent monetary conversion helpers (v4 Ticket 05).

Storage in ``workstation.sqlite`` uses ``INTEGER`` cents (``*_cents``) to
eliminate binary floating-point drift in ledger arithmetic. HTTP OpenAPI
surfaces remain float yuan with 2-decimal precision for compatibility.
"""

from __future__ import annotations

import math
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

_HUNDRED = Decimal(100)
_QUANT = Decimal("1")


def yuan_to_cents(value: int | float | Decimal | str) -> int:
    """Convert a yuan amount to exact integer cents using ``ROUND_HALF_UP``."""
    if isinstance(value, bool):
        raise TypeError("boolean is not a valid monetary amount")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError(f"non-finite monetary amount: {value!r}")
    try:
        dec = value if isinstance(value, Decimal) else Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError(f"invalid monetary amount: {value!r}") from exc
    if not dec.is_finite():
        raise ValueError(f"non-finite monetary amount: {value!r}")
    return int((dec * _HUNDRED).quantize(_QUANT, rounding=ROUND_HALF_UP))


def yuan_to_cents_or_none(value: int | float | Decimal | str | None) -> int | None:
    """Convert an optional yuan amount to integer cents, preserving ``None``."""
    if value is None:
        return None
    return yuan_to_cents(value)


def cents_to_yuan(cents: int) -> float:
    """Convert integer cents to a 2-decimal yuan float for API serialization."""
    return float((Decimal(int(cents)) / _HUNDRED).quantize(Decimal("0.01")))


def cents_to_yuan_or_none(cents: int | None) -> float | None:
    """Convert optional integer cents to a yuan float, preserving ``None``."""
    if cents is None:
        return None
    return cents_to_yuan(cents)


__all__ = [
    "cents_to_yuan",
    "cents_to_yuan_or_none",
    "yuan_to_cents",
    "yuan_to_cents_or_none",
]
