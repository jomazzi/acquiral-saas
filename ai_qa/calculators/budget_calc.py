"""
Independent Project Encumbrance & Budget Deficit Calculator using Decimal.
"""
from decimal import Decimal
from typing import List, Dict
from ai_qa.calculators.base import to_decimal, round_currency

def compute_budget_encumbrance_decimal(
    budget: float,
    actual_spent: float,
    committed_pos: List[float],
) -> Dict[str, Decimal]:
    """
    Independently verifies:
    - Total Budget
    - Actual Spent (posted debits - credits to expense)
    - Active Reserved Encumbrances (approved POs)
    - Available Balance = Budget - Spent - Reserved
    - Deficit detection (available < 0)
    """
    b = to_decimal(budget)
    s = to_decimal(actual_spent)
    r = sum((to_decimal(amt) for amt in committed_pos), Decimal("0.00"))

    avail = b - s - r
    is_overspent = avail < Decimal("0.00")

    return {
        "budget": round_currency(b),
        "actual_spent": round_currency(s),
        "reserved_funds": round_currency(r),
        "available_budget": round_currency(avail),
        "is_overspent": is_overspent,
        "deficit": round_currency(abs(avail)) if is_overspent else Decimal("0.00"),
    }
