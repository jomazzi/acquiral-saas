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
        "tagline": "For small NGOs and growing businesses",
        "max_users": 1,
        "price": {
            "NGN": {"monthly": 55_000, "annual": 561_000},
            "USD": {"monthly": 46, "annual": 469},
            "GBP": {"monthly": 35, "annual": 357},
        },
        "features": {"payroll": False, "multi_currency": False},
        "feature_list": [
            "Fund & project accounting with donor reporting",
            "Double-entry journal, trial balance, income statement, balance sheet",
            "Fixed-asset register with automatic depreciation",
            "Invoicing, vendor bills and bank reconciliation",
            "Instant financial statements formatted for funders and boards",
            "Books in your local currency (NGN or GBP)",
            "Multi-Donor Ledgers",
            "Indirect cost allocation",
            "Sovereign Deployment (Cloud or Local LAN)",
        ],


    },
    "organisation": {
        "name": "Organisation",
        "tagline": "For medium to larger teams with more people in the books",
        "max_users": 10,
        "price": {
            "NGN": {"monthly": 79_000, "annual": 805_800},
            "USD": {"monthly": 57, "annual": 581},
            "GBP": {"monthly": 45, "annual": 459},
        },
        "features": {"payroll": True, "multi_currency": True},
        "feature_list": [
            "Fund & project accounting with donor reporting",
            "Double-entry journal, trial balance, income statement, balance sheet",
            "Fixed-asset register with automatic depreciation",
            "Statutory NGO payroll (Nigeria Tax Act 2025 & UK HMRC PAYE)",
            "Invoicing, vendor bills and bank reconciliation",
            "Multi-currency (NGN, USD, EUR, GBP.)",
            "Instant financial statements formatted for funders and boards",
            "Multi-Donor Ledgers",
            "Indirect cost allocation",
            "Real-time exchange rate revaluation tracking",
            "Sovereign Deployment (Cloud or Local LAN)",
        ],
    },
}

# Full feature list. Organisation gets all of it; Starter gets everything
# except multi-currency (the pricing page handles that difference).
FEATURES = [
    "Fund & project accounting with donor reporting",
    "Double-entry journal, trial balance, income statement, balance sheet",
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