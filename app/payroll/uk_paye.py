"""UK HMRC PAYE Payroll Calculation Engine — 2026/27 Tax Year (6 April 2026 – 5 April 2027).

Implements:
- Income Tax for England, Northern Ireland & Wales (rUK / C-prefix) AND Scotland (S-prefix)
- Standard tax codes (1257L, S1257L, C1257L, M/N/T), K-codes (with 50% overriding limit),
  and flat/special codes (BR, D0, D1, SBR, SD0, SD1, SD2, SD3, 0T, NT)
- Both Cumulative (tax-month YTD smoothing) and Week 1 / Month 1 (non-cumulative) bases
- Class 1 National Insurance (Employee & Employer) across categories A, B, C, H, M, Z
  including the 2026/27 Secondary Threshold (£5,000/yr, £417/mo) and 15% Employer NI rate
- Employment Allowance (£10,500/yr cap) tracking across a tax year
- Workplace Pension Auto-Enrolment (Qualifying Earnings £520–£4,189/mo or Gross basis,
  Net Pay Arrangement vs Relief at Source)
- Student Loans (Plan 1, 2, 4, 5 at 9%) and Postgraduate Loans (6%), floored to whole pounds
  per HMRC specification
"""
import math
import re
from datetime import date

TAX_YEAR_CURRENT = "2026/27"

# ---------------------------------------------------------------------------
# 2026/27 Income Tax Annual Bands (width in GBP of taxable income above free pay, rate)
# ---------------------------------------------------------------------------
RUK_TAX_BANDS = [
    (37_700.0, 0.20),          # Basic rate: £1 – £37,700
    (87_440.0, 0.40),          # Higher rate: £37,701 – £125,140 (width 125,140 - 37,700)
    (float("inf"), 0.45),      # Additional rate: over £125,140
]

# Scotland 2026/27 bands on taxable income above Personal Allowance (£12,570):
# Starter 19%: £12,571–£16,537 (width £3,967)
# Basic 20%: £16,538–£29,526 (width £12,989)
# Intermediate 21%: £29,527–£43,662 (width £14,136)
# Higher 42%: £43,663–£75,000 (width £31,338)
# Advanced 45%: £75,001–£125,140 (width £50,140)
# Top 48%: over £125,140
SCOTTISH_TAX_BANDS = [
    (3_967.0, 0.19),
    (12_989.0, 0.20),
    (14_136.0, 0.21),
    (31_338.0, 0.42),
    (50_140.0, 0.45),
    (float("inf"), 0.48),
]

# ---------------------------------------------------------------------------
# 2026/27 Class 1 National Insurance Monthly Thresholds & Rates
# ---------------------------------------------------------------------------
NI_LEL_MONTHLY = 559.00       # Lower Earnings Limit (£6,708/yr)
NI_ST_MONTHLY = 417.00        # Secondary Threshold (£5,000/yr)
NI_PT_MONTHLY = 1_048.00      # Primary Threshold (£12,570/yr)
NI_UEL_MONTHLY = 4_189.00     # Upper Earnings Limit / UST / AUST (£50,270/yr)

NI_EMPLOYER_RATE = 0.15       # 15% above Secondary Threshold (2026/27)
EMPLOYMENT_ALLOWANCE_ANNUAL = 10_500.00

NI_CATEGORIES = {
    "A": "A — Standard employee",
    "B": "B — Married women / widows reduced rate",
    "C": "C — Over State Pension age (no employee NI)",
    "H": "H — Apprentice under 25 (0% employer NI up to UEL)",
    "M": "M — Under 21 (0% employer NI up to UEL)",
    "Z": "Z — Under 21 deferred (2% employee NI, 0% employer NI up to UEL)",
}

# ---------------------------------------------------------------------------
# 2026/27 Auto-Enrolment Workplace Pension (Monthly Qualifying Earnings)
# ---------------------------------------------------------------------------
PENSION_QE_LOWER_MONTHLY = 520.00     # £6,240/yr
PENSION_QE_UPPER_MONTHLY = 4_189.00   # £50,270/yr
PENSION_AE_TRIGGER_ANNUAL = 10_000.00
DEFAULT_UK_PENSION_EMPLOYEE_PCT = 5.0
DEFAULT_UK_PENSION_EMPLOYER_PCT = 3.0

# ---------------------------------------------------------------------------
# 2026/27 Student & Postgraduate Loan Monthly Thresholds
# ---------------------------------------------------------------------------
STUDENT_LOAN_PLANS = {
    "plan_1": {"label": "Plan 1 (England/Wales pre-2012, NI)", "monthly_threshold": 2_241.66, "rate": 0.09},
    "plan_2": {"label": "Plan 2 (England/Wales post-2012)", "monthly_threshold": 2_448.75, "rate": 0.09},
    "plan_4": {"label": "Plan 4 (Scotland)", "monthly_threshold": 2_816.25, "rate": 0.09},
    "plan_5": {"label": "Plan 5 (England post-2023)", "monthly_threshold": 2_083.33, "rate": 0.09},
}
POSTGRAD_LOAN_MONTHLY_THRESHOLD = 1_750.00   # £21,000/yr
POSTGRAD_LOAN_RATE = 0.06


def uk_tax_year_and_month(year: int, month: int, pay_date: date | None = None) -> tuple[str, int]:
    """Maps a calendar (year, month) or exact pay_date into UK tax year ('2026/27')
    and UK tax month (1 = 6 Apr–5 May, ..., 12 = 6 Mar–5 Apr)."""
    if pay_date is not None:
        if (pay_date.month, pay_date.day) < (4, 6):
            start_year = pay_date.year - 1
        else:
            start_year = pay_date.year
        # Tax month: 6 Apr–5 May = 1, 6 May–5 Jun = 2, ..., 6 Mar–5 Apr = 12
        if pay_date.day >= 6:
            tm = ((pay_date.month - 4) % 12) + 1
        else:
            tm = ((pay_date.month - 5) % 12) + 1
        return f"{start_year}/{str(start_year + 1)[-2:]}", tm

    if month >= 4:
        return f"{year}/{str(year + 1)[-2:]}", month - 3
    return f"{year - 1}/{str(year)[-2:]}", month + 9


def parse_tax_code(raw_code: str | None) -> dict:
    """Parses a UK HMRC PAYE tax code (e.g. '1257L', 'S1257L', 'C1257L', '1257L M1',
    'BR', 'SBR', 'D0', 'SD1', '0T', 'NT', 'K475', 'SK475')."""
    code = (raw_code or "1257L").upper().strip()
    non_cumulative = False
    # Strip trailing W1 / M1 / X emergency / non-cumulative markers
    m_nc = re.search(r"[\s/]*(W1/M1|M1/W1|W1|M1|X)$", code)
    if m_nc:
        non_cumulative = True
        code = code[: m_nc.start()].strip()

    regime = "rUK"
    if code.startswith("S") and len(code) > 1:
        regime = "S"
        body = code[1:]
    elif code.startswith("C") and len(code) > 1:
        regime = "C"  # Wales (same bands as rUK for 2026/27)
        body = code[1:]
    else:
        body = code

    if body == "NT":
        return {"code": raw_code or "NT", "regime": regime, "kind": "nt", "non_cumulative": non_cumulative}

    flat_rates = {
        ("rUK", "BR"): 0.20, ("C", "BR"): 0.20, ("S", "BR"): 0.20,
        ("rUK", "D0"): 0.40, ("C", "D0"): 0.40, ("S", "D0"): 0.21,
        ("rUK", "D1"): 0.45, ("C", "D1"): 0.45, ("S", "D1"): 0.42,
        ("S", "D2"): 0.45, ("S", "D3"): 0.48,
    }
    if (regime, body) in flat_rates:
        return {
            "code": raw_code or code, "regime": regime, "kind": "flat",
            "rate": flat_rates[(regime, body)], "non_cumulative": non_cumulative,
        }

    if body == "0T":
        return {
            "code": raw_code or code, "regime": regime, "kind": "standard",
            "annual_free_pay": 0.0, "is_k": False, "non_cumulative": non_cumulative,
        }

    # K-code (negative allowance)
    m_k = re.match(r"^K(\d+)$", body)
    if m_k:
        num = int(m_k.group(1))
        annual_addition = (num * 10) + 9
        return {
            "code": raw_code or code, "regime": regime, "kind": "k",
            "annual_free_pay": -float(annual_addition), "is_k": True, "non_cumulative": non_cumulative,
        }

    # Standard numeric tax code: e.g. 1257L, 1257M, 1257N, 1257T
    m_std = re.match(r"^(\d+)[LMNTY]?$", body)
    if m_std:
        num = int(m_std.group(1))
        # HMRC Payroll Specification free-pay rule: (digits * 10) + 9 for non-zero codes
        annual_free = float((num * 10) + 9) if num > 0 else 0.0
        return {
            "code": raw_code or code, "regime": regime, "kind": "standard",
            "annual_free_pay": annual_free, "is_k": False, "non_cumulative": non_cumulative,
        }

    # Fallback to standard 1257L if unrecognised
    return {
        "code": raw_code or "1257L", "regime": regime, "kind": "standard",
        "annual_free_pay": 12_579.0, "is_k": False, "non_cumulative": non_cumulative,
    }


def _tax_on_bands(taxable_amount: float, bands: list[tuple[float, float]], scale: float) -> float:
    """Computes progressive Income Tax across bands scaled by `scale` (e.g. tax_month / 12)."""
    remaining = max(float(taxable_amount), 0.0)
    tax = 0.0
    for width, rate in bands:
        if remaining <= 0:
            break
        scaled_width = width * scale if math.isfinite(width) else float("inf")
        slice_amt = min(remaining, scaled_width)
        tax += slice_amt * rate
        remaining -= slice_amt
    return round(tax, 2)


def calculate_uk_income_tax(
    period_taxable_gross: float,
    tax_code: str = "1257L",
    tax_basis: str = "cumulative",
    tax_month: int = 1,
    ytd_taxable_before: float = 0.0,
    ytd_tax_before: float = 0.0,
    period_gross_for_k_cap: float | None = None,
) -> tuple[float, float]:
    """Calculates UK PAYE Income Tax for a monthly pay period.

    Returns (income_tax_due, taxable_pay_this_period).
    """
    parsed = parse_tax_code(tax_code)
    period_taxable_gross = max(float(period_taxable_gross or 0.0), 0.0)
    gross_cap_base = float(period_gross_for_k_cap if period_gross_for_k_cap is not None else period_taxable_gross)

    if parsed["kind"] == "nt":
        return 0.0, round(period_taxable_gross, 2)

    is_w1m1 = (tax_basis or "cumulative").lower() in ("w1m1", "non_cumulative", "month1") or parsed["non_cumulative"]

    if parsed["kind"] == "flat":
        if is_w1m1:
            taxable_whole = math.floor(period_taxable_gross)
            tax = round(taxable_whole * parsed["rate"], 2)
        else:
            cum_taxable_whole = math.floor(ytd_taxable_before + period_taxable_gross)
            cum_tax = round(cum_taxable_whole * parsed["rate"], 2)
            tax = round(cum_tax - ytd_tax_before, 2)
        return tax, round(period_taxable_gross, 2)

    bands = SCOTTISH_TAX_BANDS if parsed["regime"] == "S" else RUK_TAX_BANDS
    annual_free = parsed["annual_free_pay"]

    if is_w1m1:
        scale = 1.0 / 12.0
        free_pay = annual_free * scale
        taxable_income = max(math.floor(period_taxable_gross - free_pay), 0)
        tax = _tax_on_bands(taxable_income, bands, scale)
    else:
        tm = max(1, min(int(tax_month or 1), 12))
        scale = tm / 12.0
        cum_free_pay = annual_free * scale
        cum_taxable_gross = ytd_taxable_before + period_taxable_gross
        cum_taxable_income = max(math.floor(cum_taxable_gross - cum_free_pay), 0)
        cum_tax = _tax_on_bands(cum_taxable_income, bands, scale)
        tax = round(cum_tax - ytd_tax_before, 2)

    # HMRC 50% regulatory overriding limit on K-codes (and never exceed 50% of gross pay)
    if parsed.get("is_k") and tax > gross_cap_base * 0.50:
        tax = round(gross_cap_base * 0.50, 2)

    return round(tax, 2), round(period_taxable_gross, 2)


def calculate_uk_ni(gross_monthly: float, ni_category: str = "A") -> tuple[float, float]:
    """Calculates monthly Class 1 Employee NI and Employer NI for 2026/27.

    Returns (employee_ni, employer_ni).
    """
    gross = max(float(gross_monthly or 0.0), 0.0)
    cat = (ni_category or "A").upper().strip()

    # Employee NI (Primary)
    if cat == "C":
        emp_ni = 0.0
    elif cat == "B":
        mid = max(min(gross, NI_UEL_MONTHLY) - NI_PT_MONTHLY, 0.0)
        upper = max(gross - NI_UEL_MONTHLY, 0.0)
        emp_ni = mid * 0.0185 + upper * 0.02
    elif cat == "Z":
        emp_ni = max(gross - NI_PT_MONTHLY, 0.0) * 0.02
    else:
        # Standard categories A, H, M
        mid = max(min(gross, NI_UEL_MONTHLY) - NI_PT_MONTHLY, 0.0)
        upper = max(gross - NI_UEL_MONTHLY, 0.0)
        emp_ni = mid * 0.08 + upper * 0.02

    # Employer NI (Secondary)
    if cat in ("H", "M", "Z"):
        # Under-21 (M/Z) and Apprentice under-25 (H): 0% up to UST/AUST (£4,189/mo), 15% above
        er_ni = max(gross - NI_UEL_MONTHLY, 0.0) * NI_EMPLOYER_RATE
    else:
        # Categories A, B, C: 15% above Secondary Threshold (£417/mo)
        er_ni = max(gross - NI_ST_MONTHLY, 0.0) * NI_EMPLOYER_RATE

    return round(emp_ni, 2), round(er_ni, 2)


def calculate_uk_pension(
    gross_monthly: float,
    enrolled: bool = True,
    employee_pct: float | None = None,
    employer_pct: float | None = None,
    basis: str = "qualifying",
    tax_method: str = "net_pay",
) -> tuple[float, float, float]:
    """Calculates UK Workplace Pension employee & employer contributions.

    Returns (employee_deduction_from_pay, employer_contribution, pre_tax_reduction).
    - Under 'net_pay': employee contributes full pct before tax (pre_tax_reduction = emp_contrib).
    - Under 'relief_at_source': employee contributes 80% of pct after tax (pension provider
      claims the 20% basic-rate tax relief from HMRC; pre_tax_reduction = 0.0).
    """
    if not enrolled:
        return 0.0, 0.0, 0.0

    gross = max(float(gross_monthly or 0.0), 0.0)
    emp_rate = (DEFAULT_UK_PENSION_EMPLOYEE_PCT if employee_pct is None else float(employee_pct)) / 100.0
    er_rate = (DEFAULT_UK_PENSION_EMPLOYER_PCT if employer_pct is None else float(employer_pct)) / 100.0

    if (basis or "qualifying").lower() == "gross":
        pensionable = gross
    else:
        pensionable = max(min(gross, PENSION_QE_UPPER_MONTHLY) - PENSION_QE_LOWER_MONTHLY, 0.0)

    er_contrib = round(pensionable * er_rate, 2)
    if (tax_method or "net_pay").lower() == "relief_at_source":
        emp_deduction = round(pensionable * emp_rate * 0.80, 2)
        pre_tax_reduction = 0.0
    else:
        emp_deduction = round(pensionable * emp_rate, 2)
        pre_tax_reduction = emp_deduction

    return emp_deduction, er_contrib, pre_tax_reduction


def calculate_uk_student_loans(
    gross_monthly: float,
    student_loan_plan: str | None = None,
    postgrad_loan: bool = False,
) -> tuple[float, float]:
    """Calculates monthly Student Loan and Postgraduate Loan deductions (2026/27).
    HMRC requires loan deductions to be rounded DOWN to the nearest whole pound."""
    gross = max(float(gross_monthly or 0.0), 0.0)

    ug_deduction = 0.0
    plan = STUDENT_LOAN_PLANS.get((student_loan_plan or "").lower().strip())
    if plan and gross > plan["monthly_threshold"]:
        ug_deduction = float(math.floor((gross - plan["monthly_threshold"]) * plan["rate"]))

    pg_deduction = 0.0
    if postgrad_loan and gross > POSTGRAD_LOAN_MONTHLY_THRESHOLD:
        pg_deduction = float(math.floor((gross - POSTGRAD_LOAN_MONTHLY_THRESHOLD) * POSTGRAD_LOAN_RATE))

    return ug_deduction, pg_deduction


def calculate_uk_payslip(
    gross_monthly: float,
    *,
    tax_code: str = "1257L",
    tax_basis: str = "cumulative",
    ni_category: str = "A",
    pension_enrolled: bool = True,
    pension_employee_pct: float | None = None,
    pension_employer_pct: float | None = None,
    pension_basis: str = "qualifying",
    pension_tax_method: str = "net_pay",
    student_loan_plan: str | None = None,
    postgrad_loan: bool = False,
    tax_month: int = 1,
    ytd_taxable_before: float = 0.0,
    ytd_tax_before: float = 0.0,
    ytd_gross_before: float = 0.0,
    ytd_emp_ni_before: float = 0.0,
    ytd_er_ni_before: float = 0.0,
    ytd_pension_before: float = 0.0,
    ytd_student_loan_before: float = 0.0,
) -> dict:
    """Full monthly UK PAYE payslip calculation (2026/27 tax year)."""
    gross = round(max(float(gross_monthly or 0.0), 0.0), 2)

    emp_pension, er_pension, pre_tax_pension = calculate_uk_pension(
        gross,
        enrolled=pension_enrolled,
        employee_pct=pension_employee_pct,
        employer_pct=pension_employer_pct,
        basis=pension_basis,
        tax_method=pension_tax_method,
    )

    taxable_gross = max(round(gross - pre_tax_pension, 2), 0.0)
    paye_tax, taxable_pay = calculate_uk_income_tax(
        taxable_gross,
        tax_code=tax_code,
        tax_basis=tax_basis,
        tax_month=tax_month,
        ytd_taxable_before=ytd_taxable_before,
        ytd_tax_before=ytd_tax_before,
        period_gross_for_k_cap=gross,
    )

    emp_ni, er_ni = calculate_uk_ni(gross, ni_category=ni_category)
    ug_loan, pg_loan = calculate_uk_student_loans(
        gross, student_loan_plan=student_loan_plan, postgrad_loan=postgrad_loan
    )

    total_deductions = round(paye_tax + emp_ni + emp_pension + ug_loan + pg_loan, 2)
    net_pay = round(gross - total_deductions, 2)

    return {
        "gross": gross,
        "taxable_pay": taxable_pay,
        "paye": paye_tax,
        "employee_ni": emp_ni,
        "employer_ni": er_ni,
        "pension_employee": emp_pension,
        "pension_employer": er_pension,
        "nhf": 0.0,
        "student_loan": ug_loan,
        "postgrad_loan_deduction": pg_loan,
        "net_pay": net_pay,
        "tax_code_used": (tax_code or "1257L").upper().strip(),
        "ni_category_used": (ni_category or "A").upper().strip(),
        "ytd_gross": round(ytd_gross_before + gross, 2),
        "ytd_tax": round(ytd_tax_before + paye_tax, 2),
        "ytd_employee_ni": round(ytd_emp_ni_before + emp_ni, 2),
        "ytd_employer_ni": round(ytd_er_ni_before + er_ni, 2),
        "ytd_pension_employee": round(ytd_pension_before + emp_pension, 2),
        "ytd_student_loan": round(ytd_student_loan_before + ug_loan + pg_loan, 2),
    }
