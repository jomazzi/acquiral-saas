"""
Independent Statutory Payroll & Tax Calculator under Nigeria Tax Act 2025 (NTA 2025).
Calculates exact PAYE, Pension (8% employee, 10% employer), and NHF (2.5%) using Python Decimal.
"""
from decimal import Decimal
from typing import Dict
from ai_qa.calculators.base import to_decimal, round_currency

# Nigeria Tax Act 2025 Annual Bands: (band_width, rate)
NTA_2025_BANDS = [
    (Decimal("800000.00"), Decimal("0.00")),   # 0% first ₦800,000
    (Decimal("2200000.00"), Decimal("0.15")),  # 15% next ₦2,200,000 (up to ₦3M)
    (Decimal("9000000.00"), Decimal("0.18")),  # 18% next ₦9,000,000 (up to ₦12M)
    (Decimal("13000000.00"), Decimal("0.21")), # 21% next ₦13,000,000 (up to ₦25M)
    (Decimal("25000000.00"), Decimal("0.23")), # 23% next ₦25,000,000 (up to ₦50M)
    (Decimal("999999999999.00"), Decimal("0.25")), # 25% above ₦50,000,000
]

PENSION_EMPLOYEE_RATE = Decimal("0.08")
PENSION_EMPLOYER_RATE = Decimal("0.10")
NHF_RATE = Decimal("0.025")
RENT_RELIEF_RATE = Decimal("0.20")
RENT_RELIEF_CAP = Decimal("500000.00")

def calculate_annual_paye_decimal(chargeable_income: Decimal) -> Decimal:
    """Computes exact annual PAYE tax liability across NTA 2025 progressive tax bands."""
    tax = Decimal("0.00")
    remaining = max(chargeable_income, Decimal("0.00"))

    for width, rate in NTA_2025_BANDS:
        if remaining <= Decimal("0.00"):
            break
        taxable_in_band = min(remaining, width)
        tax += taxable_in_band * rate
        remaining -= taxable_in_band

    return round_currency(tax)

def calculate_monthly_payroll_decimal(
    basic: float,
    housing: float = 0.0,
    transport: float = 0.0,
    other: float = 0.0,
    bonus: float = 0.0,
    pension_opt_in: bool = True,
    nhf_opt_in: bool = False,
    annual_rent: float = 0.0,
) -> Dict[str, Decimal]:
    """
    Independently computes complete statutory monthly payroll figures using Decimal:
    - Gross Salary
    - Pension Deductions (Employee 8%, Employer 10%)
    - NHF (2.5%)
    - Rent Relief (20% up to ₦500k cap)
    - Annual Chargeable Income
    - Monthly PAYE Tax
    - Net Take-Home Pay
    """
    b = to_decimal(basic)
    h = to_decimal(housing)
    t = to_decimal(transport)
    o = to_decimal(other)
    bn = to_decimal(bonus)

    gross_m = b + h + t + o + bn
    pensionable_m = b + h + t

    pension_emp_m = round_currency(pensionable_m * PENSION_EMPLOYEE_RATE) if pension_opt_in else Decimal("0.00")
    pension_empr_m = round_currency(pensionable_m * PENSION_EMPLOYER_RATE) if pension_opt_in else Decimal("0.00")
    nhf_m = round_currency(b * NHF_RATE) if nhf_opt_in else Decimal("0.00")

    annual_gross = gross_m * Decimal("12")
    annual_pension_emp = pension_emp_m * Decimal("12")
    annual_nhf = nhf_m * Decimal("12")

    rent_val = to_decimal(annual_rent)
    rent_relief = min(rent_val * RENT_RELIEF_RATE, RENT_RELIEF_CAP)

    statutory_deductions = annual_pension_emp + annual_nhf + rent_relief
    chargeable_annual = max(annual_gross - statutory_deductions, Decimal("0.00"))

    annual_paye = calculate_annual_paye_decimal(chargeable_annual)
    monthly_paye = round_currency(annual_paye / Decimal("12"))

    net_pay_m = round_currency(gross_m - pension_emp_m - nhf_m - monthly_paye)

    return {
        "gross": round_currency(gross_m),
        "pensionable": round_currency(pensionable_m),
        "pension_employee": pension_emp_m,
        "pension_employer": pension_empr_m,
        "nhf": nhf_m,
        "rent_relief": round_currency(rent_relief),
        "chargeable_annual": round_currency(chargeable_annual),
        "annual_paye": annual_paye,
        "monthly_paye": monthly_paye,
        "net_pay": net_pay_m,
    }
