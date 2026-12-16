"""Subscription plans.

Prices are the single source of truth: both the pricing page and
scripts/create_paystack_plans.py read them, so the price shown to a
customer always matches the amount of the Paystack plan they are
charged on. If you change a price here, create a NEW Paystack plan
(Paystack plan amounts are fixed once created) and point the matching
PAYSTACK_PLAN_* env var at the new plan code.

There is one Paystack plan per plan x interval x currency (8 in all).
"""
import os
import calendar
TRIAL_DAYS = 14

INTERVALS = ("monthly", "annual")

# Paystack's own interval names for the plan-creation API.
PAYSTACK_INTERVAL = {"monthly": "monthly", "annual": "annually"}

# Approximate length of one paid period, used to estimate
# current_period_end between webhooks (the subscription.create event
# later overwrites it with Paystack's exact next_payment_date).
PERIOD_DAYS = {"monthly": 31, "annual": 366}

CURRENCIES = ("NGN", "USD", "GBP")
PAYSTACK_CURRENCIES = ("NGN", "USD")
UK_CURRENCIES = ("GBP", "USD")
DEFAULT_CURRENCY = "NGN"
CURRENCY_SYMBOL = {"NGN": "\u20a6", "USD": "$", "GBP": "\u00a3"}

PLANS = {
    "starter": {
        "name": "Starter",
        "tagline": "For small businesses and solo operators",
        "sme_tagline": "For small businesses, consultants, and growing SMEs",
        "ngo_tagline": "For small NGOs, charities, and community organisations",
        "max_users": 1,
        "price": {
            "NGN": {"monthly": 16_000, "annual": 192_000},
            "USD": {"monthly": 12, "annual": 144},
            "GBP": {"monthly": 12, "annual": 144},
        },
        "features": {"payroll": False, "multi_currency": False, "narrative_reports": False},
        "sme_feature_list": [
            "Profit & Loss (P&L), Statement of Financial Position, Cash Flow & Trial Balance",
            "Quotes & Estimates with 1-click conversion to branded Invoices",
            "Products & Services Catalog, Partial Payments & Customer Credit Notes",
            "Vendor Bills, Purchase Orders, Recurring Invoices & Recurring Bills",
            "AR Aging, AP Aging & branded Customer / Vendor Account Statements",
            "VAT Return Summary (UK HMRC 9-Box MTD & Nigeria FIRS 7.5%)",
            "Bank Reconciliation (CSV, Excel & PDF statements) & Fixed Asset Register",
            "Jobs & Cost Centres, Accounting Period Lock & SHA-256 Audit Trail",
            "Custom Logo, Brand Color Theme & Full-Organisation Admin Backups",
        ],
        "ngo_feature_list": [
            "Fund & Project accounting with restricted-grant purpose controls",
            "Double-entry Journal, Trial Balance, Income Statement, Cash Flow & Statement of Financial Position",
            "Multi-Donor Ledgers & By Project / Funder donor reports (PDF & Excel)",
            "Purchase Orders with budget reservation & maker-checker approvals",
            "Fixed-Asset Register with automatic straight-line depreciation",
            "Invoicing, Vendor Bills, Partial Payments & Bank Reconciliation",
            "Books in your local currency (NGN or GBP)",
            "Accounting Period Lock, SHA-256 Audit Trail & Full-Org Admin Backups",
            "Custom Logo, Brand Color Theme & Sovereign Cloud/LAN Deployment",
        ],
        "feature_list": [
            "Double-entry accounting: P&L, Statement of Financial Position, Cash Flow & Trial Balance",
            "Quotes, Invoices, Partial Payments, Credit Notes & Products/Services Catalog",
            "Vendor Bills, Purchase Orders, Recurring Schedules & AR/AP Aging",
            "Bank Reconciliation (CSV, Excel & PDF) & Fixed-Asset Register",
            "VAT Return Summary (UK HMRC 9-Box MTD & Nigeria FIRS)",
            "Custom Logo, Brand Color Theme, Period Lock & SHA-256 Audit Trail",
        ],
    },
    "organisation": {
        "name": "Organisation",
        "tagline": "For medium to larger teams with payroll, multi-currency & Word narrative reports",
        "sme_tagline": "For growing companies with teams, payroll, multi-currency & editable Word management packs",
        "ngo_tagline": "For medium to larger NGOs with multi-donor grants, payroll & editable Word donor reports",
        "max_users": 10,
        "price": {
            "NGN": {"monthly": 24_000, "annual": 288_000},
            "USD": {"monthly": 18, "annual": 216},
            "GBP": {"monthly": 18, "annual": 216},
        },
        "features": {"payroll": True, "multi_currency": True, "narrative_reports": True},
        "sme_feature_list": [
            "Everything in Starter, plus up to 10 team users with Role-Based Access",
            "Financial & Narrative Report Studio — Management, Board & Lender packs in editable Word (.docx)",
            "Statutory Business Payroll (UK HMRC PAYE 2026/27 RTI & Nigeria Tax Act 2025)",
            "P32 Employer Payment Summary PDF, RTI FPS CSV & individual PDF payslips",
            "Multi-currency banking & automatic exchange-rate revaluation (GBP, USD, EUR / NGN)",
            "Maker-Checker Purchase Order approval workflows & spending limits",
            "Dedicated Auditor (Read-Only) role with cryptographic Audit Trail verification",
            "Priority Full-Org Admin Backup ZIP & SHA-256 integrity verifier",
            "White-label branding: custom logo & color theme across workspace, PDFs and Word (.docx) reports",
        ],
        "ngo_feature_list": [
            "Everything in Starter, plus up to 10 team users with Role-Based Access",
            "Financial & Narrative Report Studio — Donor Grant, Programme & Trustees' reports in editable Word (.docx)",
            "Statutory NGO Payroll (Nigeria Tax Act 2025 & UK HMRC PAYE 2026/27 RTI)",
            "Multi-currency Donor Grants & Bank Accounts (NGN, GBP, USD, EUR) with FX tracking",
            "Multi-Donor Ledgers, Restricted Fund enforcement & Grant Budget Encumbrance",
            "Maker-Checker Purchase Order approval workflows & Director escalation",
            "Dedicated Auditor (Read-Only) role with SHA-256 Audit Trail & Backup Verifier",
            "White-label branding: custom logo & color theme across workspace, PDFs and Word (.docx) reports",
        ],
        "feature_list": [
            "Everything in Starter, plus up to 10 team users with Role-Based Access",
            "Financial & Narrative Report Studio — editable Microsoft Word (.docx) donor & board reports",
            "Statutory Payroll (UK HMRC PAYE 2026/27 RTI & Nigeria Tax Act 2025)",
            "Multi-currency banking & real-time exchange-rate tracking",
            "Maker-Checker Purchase Orders & dedicated Auditor (Read-Only) role",
            "White-label branding: custom logo & color theme across workspace, PDFs and Word reports",
        ],
    },
}

# Full feature list. Organisation gets all of it; Starter gets everything
# except multi-currency (the pricing page handles that difference).
FEATURES = [
    "Fund & project accounting with donor reporting",
    "Double-entry journal, trial balance, income statement, statement of financial position",
    "Fixed-asset register with automatic depreciation",
    "Statutory NGO payroll (Nigeria Tax Act 2025 & UK HMRC PAYE)",
    "Invoicing, vendor bills and bank reconciliation",
    "Multi-currency (NGN, USD, EUR, GBP)",
]


def price(plan_key, interval, currency):
    """Price in whole currency units (naira / dollars)."""
    return PLANS[plan_key]["price"][currency][interval]


def price_minor(plan_key, interval, currency):
    """Price in the currency's minor unit (kobo / cents), which is what
    Paystack's API takes."""
    return price(plan_key, interval, currency) * 100


def annual_saving(plan_key, currency):
    """What paying annually saves versus 12 monthly payments (0 if it
    doesn't). Computed, never hard-coded, so the pricing copy can't drift
    from the actual prices."""
    p = PLANS[plan_key]["price"][currency]
    return max(0, p["monthly"] * 12 - p["annual"])


def format_money(amount, currency, minor=False):
    """'\u20a645,000' / '$21'. `minor=True` takes kobo/cents."""
    if minor:
        amount = amount / 100
    sym = CURRENCY_SYMBOL.get(currency, currency + " ")
    return f"{sym}{amount:,.2f}" if (minor and amount != int(amount)) else f"{sym}{int(amount):,}"


def plan_code_env_var(plan_key, interval, currency):
    return f"PAYSTACK_PLAN_{plan_key.upper()}_{interval.upper()}_{currency.upper()}"


def paystack_plan_code(plan_key, interval, currency):
    """The Paystack plan code (PLN_xxx) for this plan/interval/currency,
    from the environment -- None if it hasn't been configured."""
    return os.environ.get(plan_code_env_var(plan_key, interval, currency)) or None


def lookup_by_plan_code(plan_code):
    """Reverse of paystack_plan_code: (plan_key, interval, currency) or
    (None, None, None). Needed for renewal webhooks, which carry only
    Paystack's plan code."""
    if not plan_code:
        return None, None, None
    for key in PLANS:
        for interval in INTERVALS:
            for currency in CURRENCIES:
                if paystack_plan_code(key, interval, currency) == plan_code:
                    return key, interval, currency
    return None, None, None


def max_users_for(plan_key):
    plan = PLANS.get(plan_key)
    return plan["max_users"] if plan else None
def add_months(dt, n):
    """dt plus n calendar months, clamped to the end of a shorter month
    (30 Nov + 3 months = 28 Feb)."""
    y, m = divmod(dt.month - 1 + n, 12)
    year, month = dt.year + y, m + 1
    return dt.replace(year=year, month=month, day=min(dt.day, calendar.monthrange(year, month)[1]))