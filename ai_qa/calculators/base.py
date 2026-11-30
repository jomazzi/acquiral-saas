"""
Base Decimal helpers for high-precision financial calculations.
Prevents binary floating-point rounding errors in financial assertions.
"""
from decimal import Decimal, ROUND_HALF_UP

TWOPLACES = Decimal("0.01")
FOURPLACES = Decimal("0.0001")

def to_decimal(val) -> Decimal:
    """Safely converts float, int, str, or Decimal into an exact Decimal."""
    if val is None:
        return Decimal("0.00")
    if isinstance(val, Decimal):
        return val
    # Convert float via string to avoid float precision artifacts (e.g. 0.100000000000000005)
    return Decimal(str(val).strip())

def round_currency(val) -> Decimal:
    """Rounds an amount to standard 2 decimal places using standard ROUND_HALF_UP (banker/commercial standard)."""
    return to_decimal(val).quantize(TWOPLACES, rounding=ROUND_HALF_UP)
