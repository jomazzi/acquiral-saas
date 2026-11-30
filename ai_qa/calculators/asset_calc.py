"""
Independent Straight-Line Asset Depreciation Calculator using Decimal.
"""
from decimal import Decimal
from datetime import date
from typing import Dict
from ai_qa.calculators.base import to_decimal, round_currency

def compute_depreciation_decimal(
    cost: float,
    salvage_value: float,
    useful_life_years: int,
    acquisition_date: date,
    as_of_date: date,
    disposal_date: date = None,
) -> Dict[str, Decimal]:
    """
    Independently verifies:
    - Depreciable Cost = max(Cost - Salvage, 0)
    - Annual Depreciation = Depreciable Cost / Useful Life
    - Accumulated Depreciation = Annual Depreciation * Years Elapsed
    - Net Book Value = Cost - Accumulated Depreciation
    """
    c = to_decimal(cost)
    s = to_decimal(salvage_value)
    life = to_decimal(useful_life_years)

    if disposal_date:
        as_of_date = min(as_of_date, disposal_date)

    depreciable = max(c - s, Decimal("0.00"))
    if life <= Decimal("0") or depreciable <= Decimal("0"):
        return {
            "cost": round_currency(c),
            "salvage_value": round_currency(s),
            "annual_depreciation": Decimal("0.00"),
            "accumulated_depreciation": Decimal("0.00"),
            "net_book_value": round_currency(c),
        }

    days_elapsed = (as_of_date - acquisition_date).days
    years_elapsed = Decimal(str(days_elapsed)) / Decimal("365.25")
    years_elapsed = max(Decimal("0.0"), min(years_elapsed, life))

    annual_dep = depreciable / life
    accumulated_dep = min(annual_dep * years_elapsed, depreciable)
    nbv = c - accumulated_dep

    return {
        "cost": round_currency(c),
        "salvage_value": round_currency(s),
        "annual_depreciation": round_currency(annual_dep),
        "accumulated_depreciation": round_currency(accumulated_dep),
        "net_book_value": round_currency(nbv),
    }
