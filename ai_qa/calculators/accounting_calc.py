"""
Independent Double-Entry & Trial Balance Calculator using Decimal.
"""
from decimal import Decimal
from typing import List, Dict, Tuple
from ai_qa.calculators.base import to_decimal, round_currency

def verify_journal_balance(lines: List[Dict]) -> Tuple[bool, Decimal, Decimal, Decimal]:
    """
    Verifies that sum(Debits) equals sum(Credits).
    Returns (is_balanced, total_debits, total_credits, variance).
    """
    total_debit = Decimal("0.00")
    total_credit = Decimal("0.00")

    for line in lines:
        dr = to_decimal(line.get("debit", 0.0))
        cr = to_decimal(line.get("credit", 0.0))
        rate = to_decimal(line.get("exchange_rate", 1.0))
        total_debit += round_currency(dr * rate)
        total_credit += round_currency(cr * rate)

    total_debit = round_currency(total_debit)
    total_credit = round_currency(total_credit)
    variance = total_debit - total_credit
    is_balanced = (variance == Decimal("0.00"))

    return is_balanced, total_debit, total_credit, variance

def compute_account_balance(account_type: str, lines: List[Dict]) -> Decimal:
    """
    Computes net normal balance:
    - Asset & Expense: Normal side is Debit (Debits - Credits)
    - Liability, Equity, Income: Normal side is Credit (Credits - Debits)
    """
    debit_sum = Decimal("0.00")
    credit_sum = Decimal("0.00")
    for l in lines:
        rate = to_decimal(l.get("exchange_rate", 1.0))
        debit_sum += to_decimal(l.get("debit", 0.0)) * rate
        credit_sum += to_decimal(l.get("credit", 0.0)) * rate

    debit_sum = round_currency(debit_sum)
    credit_sum = round_currency(credit_sum)

    if account_type in ("Asset", "Expense"):
        return round_currency(debit_sum - credit_sum)
    else:
        return round_currency(credit_sum - debit_sum)
