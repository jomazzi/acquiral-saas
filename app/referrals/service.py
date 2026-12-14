"""Business logic for Acquiral Refer & Earn rewards, Wallet Credits, and Payout Requests.

Reward Schedule (Original Acquiral Rewards):
- Verified Signup Bonus (Referrer):    $5 / £4 / ₦7,500
- Subscription Commission (Referrer):  15% of referred organisation's subscription payment
- New Subscriber Welcome Gift:         $20 / £15 / ₦30,000 in Acquiral Wallet Credits
- Referral Limit:                      Unlimited
- Min Cash Payout Request:             $30 / £25 / ₦25,000 (Ops Admin approved)
"""
from __future__ import annotations

import logging
import re
import secrets
from datetime import datetime, timezone

from sqlalchemy.exc import IntegrityError

from app.billing import plans
from app.extensions import db
from app.models.referrals import Referral, ReferralPayoutRequest, WalletCreditTransaction
from app.models.tenant import Organization, User

log = logging.getLogger("acquiral.referrals")

COMMISSION_PERCENT = 15

# Amounts in minor units (kobo / pence / cents)
SIGNUP_BONUS_MINOR = {
    "NGN": 750_000,   # ₦7,500
    "GBP": 400,       # £4
    "USD": 500,       # $5
}

WELCOME_CREDIT_MINOR = {
    "NGN": 3_000_000, # ₦30,000
    "GBP": 1_500,     # £15
    "USD": 2_000,     # $20
}

MIN_PAYOUT_MINOR = {
    "NGN": 2_500_000, # ₦25,000
    "GBP": 2_500,     # £25
    "USD": 3_000,     # $30
}

# Reference conversion rates to USD (for cross-currency 15% referral commission)
_TO_USD = {
    "USD": 1.0,
    "GBP": 1.27,
    "NGN": 1.0 / 1500.0,
    "EUR": 1.08,
}

# Public email domains allowed between referrer & referred org (only same corporate domain is blocked)
_PUBLIC_EMAIL_DOMAINS = {
    "gmail.com", "googlemail.com", "yahoo.com", "yahoo.co.uk", "outlook.com",
    "hotmail.com", "hotmail.co.uk", "live.com", "icloud.com", "me.com",
    "protonmail.com", "proton.me", "aol.com", "zoho.com", "ymail.com", "gmx.com",
}

_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def wallet_currency_for(org: Organization) -> str:
    cur = (org.base_currency or ("GBP" if org.is_uk else "NGN")).upper()
    return cur if cur in ("NGN", "GBP", "USD") else "NGN"


def format_credit(minor: int, currency: str) -> str:
    cur = (currency or "NGN").upper()
    return plans.format_money(int(minor or 0), cur, minor=True)


def reward_summary(currency: str = "NGN") -> dict:
    cur = (currency or "NGN").upper()
    if cur not in SIGNUP_BONUS_MINOR:
        cur = "NGN"
    return {
        "currency": cur,
        "signup_bonus_minor": SIGNUP_BONUS_MINOR[cur],
        "signup_bonus_fmt": format_credit(SIGNUP_BONUS_MINOR[cur], cur),
        "welcome_credit_minor": WELCOME_CREDIT_MINOR[cur],
        "welcome_credit_fmt": format_credit(WELCOME_CREDIT_MINOR[cur], cur),
        "min_payout_minor": MIN_PAYOUT_MINOR[cur],
        "min_payout_fmt": format_credit(MIN_PAYOUT_MINOR[cur], cur),
        "commission_pct": COMMISSION_PERCENT,
    }


def convert_minor(amount_minor: int, from_cur: str, to_cur: str) -> int:
    fc = (from_cur or "NGN").upper()
    tc = (to_cur or "NGN").upper()
    if fc == tc or amount_minor <= 0:
        return int(amount_minor)
    usd_val = float(amount_minor) * _TO_USD.get(fc, 1.0)
    to_rate = _TO_USD.get(tc, 1.0)
    return max(1, int(round(usd_val / to_rate)))


def ensure_referral_code(org: Organization, commit: bool = True) -> str:
    """Return or lazily generate a unique, human-friendly referral code for an organisation."""
    if org.is_demo:
        return "ACQ-DEMO"
    if org.referral_code:
        return org.referral_code

    prefix = re.sub(r"[^A-Z0-9]", "", (org.name or "ACQ").upper())[:4] or "ACQ"
    for _ in range(12):
        suffix = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(4))
        candidate = f"{prefix}-{suffix}"
        if not Organization.query.filter_by(referral_code=candidate).first():
            org.referral_code = candidate
            if commit:
                db.session.commit()
            return candidate
    fallback = f"ACQ-{secrets.token_hex(3).upper()}"
    org.referral_code = fallback
    if commit:
        db.session.commit()
    return fallback


def resolve_referrer_by_code(code: str | None) -> Organization | None:
    clean = (code or "").strip().upper()
    if not clean or clean == "ACQ-DEMO" or len(clean) > 24:
        return None
    org = Organization.query.filter(
        db.func.upper(Organization.referral_code) == clean,
        Organization.active.is_(True),
        Organization.is_demo.is_(False),
    ).first()
    return org


def _is_same_corporate_domain(referrer_org: Organization, referred_email: str) -> bool:
    ref_email = (referred_email or "").strip().lower()
    if "@" not in ref_email:
        return False
    ref_domain = ref_email.rsplit("@", 1)[-1]
    if ref_domain in _PUBLIC_EMAIL_DOMAINS:
        return False
    admins = User.query.filter_by(organization_id=referrer_org.id, role="admin").all()
    for a in admins:
        ae = (a.email or "").strip().lower()
        if "@" in ae and ae.rsplit("@", 1)[-1] == ref_domain:
            return True
    return False


def _post_credit_txn(
    org: Organization,
    entry_type: str,
    amount_minor: int,
    currency: str,
    description: str,
    reference_key: str | None = None,
    referral_id=None,
) -> bool:
    """Idempotently record a wallet credit/debit and update org.wallet_credit_minor."""
    if amount_minor == 0:
        return False
    if reference_key and WalletCreditTransaction.query.filter_by(reference_key=reference_key).first():
        return False

    txn = WalletCreditTransaction(
        organization_id=org.id,
        referral_id=referral_id,
        entry_type=entry_type,
        amount_minor=int(amount_minor),
        currency=currency,
        description=description[:255],
        reference_key=reference_key,
    )
    db.session.add(txn)
    org.wallet_credit_minor = max(0, int(org.wallet_credit_minor or 0) + int(amount_minor))
    return True


def record_referral_on_signup(
    referred_org: Organization,
    referred_user: User,
    referral_code: str | None,
) -> Referral | None:
    """Link a newly signed-up organisation to its referrer with anti-abuse checks."""
    if not referral_code or referred_org.is_demo:
        return None
    referrer_org = resolve_referrer_by_code(referral_code)
    if not referrer_org or referrer_org.id == referred_org.id:
        return None
    if _is_same_corporate_domain(referrer_org, referred_user.email or ""):
        log.info("Blocked same-domain self-referral: %s -> %s", referrer_org.slug, referred_org.slug)
        return None
    if Referral.query.filter_by(referred_org_id=referred_org.id).first():
        return None

    referrer_admin = (
        User.query.filter_by(organization_id=referrer_org.id, role="admin")
        .order_by(User.username)
        .first()
    )
    ref = Referral(
        referrer_org_id=referrer_org.id,
        referrer_user_id=referrer_admin.id if referrer_admin else None,
        referred_org_id=referred_org.id,
        referral_code_used=referrer_org.referral_code or referral_code.strip().upper(),
        status="pending_verification",
        signup_bonus_currency=wallet_currency_for(referrer_org),
        welcome_credit_currency=wallet_currency_for(referred_org),
    )
    db.session.add(ref)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return None

    # If email verification is disabled (local dev / testing), qualify immediately
    if referred_user.email_verified:
        qualify_referral_on_verification(referred_org)
    return ref


def qualify_referral_on_verification(referred_org: Organization) -> bool:
    """Award the verified signup bonus (referrer) and welcome gift (new org) once email is verified."""
    ref = Referral.query.filter_by(referred_org_id=referred_org.id).first()
    if not ref or ref.status != "pending_verification":
        return False

    referrer_org = db.session.get(Organization, ref.referrer_org_id)
    if not referrer_org or referrer_org.is_demo or referred_org.is_demo:
        return False

    ref_cur = wallet_currency_for(referrer_org)
    new_cur = wallet_currency_for(referred_org)
    bonus_minor = SIGNUP_BONUS_MINOR.get(ref_cur, SIGNUP_BONUS_MINOR["NGN"])
    welcome_minor = WELCOME_CREDIT_MINOR.get(new_cur, WELCOME_CREDIT_MINOR["NGN"])

    _post_credit_txn(
        referrer_org,
        entry_type="signup_bonus",
        amount_minor=bonus_minor,
        currency=ref_cur,
        description=f"Qualified referral signup bonus — {referred_org.name}",
        reference_key=f"ref_signup:{ref.id}",
        referral_id=ref.id,
    )
    _post_credit_txn(
        referred_org,
        entry_type="welcome_gift",
        amount_minor=welcome_minor,
        currency=new_cur,
        description=f"Acquiral Welcome Credits — referred by {referrer_org.name}",
        reference_key=f"ref_welcome:{ref.id}",
        referral_id=ref.id,
    )

    ref.status = "qualified"
    ref.signup_bonus_minor = bonus_minor
    ref.signup_bonus_currency = ref_cur
    ref.welcome_credit_minor = welcome_minor
    ref.welcome_credit_currency = new_cur
    ref.qualified_at = _utcnow()
    try:
        db.session.commit()
        return True
    except IntegrityError:
        db.session.rollback()
        return False


def reward_referral_on_subscription_payment(
    referred_org: Organization,
    payment_amount_minor: int,
    payment_currency: str,
    payment_reference: str,
) -> bool:
    """Award the referrer 15% of the referred org's first paid subscription as Acquiral Wallet Credits."""
    if not referred_org or referred_org.is_demo or int(payment_amount_minor or 0) <= 0:
        return False

    ref = Referral.query.filter_by(referred_org_id=referred_org.id).first()
    if not ref or ref.converted_at is not None:
        return False

    # Ensure signup bonus & welcome gift are also settled if the org paid directly
    if ref.status == "pending_verification":
        qualify_referral_on_verification(referred_org)
        ref = Referral.query.filter_by(referred_org_id=referred_org.id).first()

    referrer_org = db.session.get(Organization, ref.referrer_org_id)
    if not referrer_org or referrer_org.is_demo:
        return False

    ref_cur = wallet_currency_for(referrer_org)
    raw_commission = int(round(int(payment_amount_minor) * (COMMISSION_PERCENT / 100.0)))
    commission_minor = convert_minor(raw_commission, payment_currency, ref_cur)
    if commission_minor <= 0:
        return False

    posted = _post_credit_txn(
        referrer_org,
        entry_type="conversion_commission",
        amount_minor=commission_minor,
        currency=ref_cur,
        description=f"{COMMISSION_PERCENT}% subscription reward — {referred_org.name} ({payment_reference})",
        reference_key=f"ref_conv:{ref.id}",
        referral_id=ref.id,
    )
    if not posted:
        return False

    ref.status = "converted"
    ref.conversion_commission_minor = commission_minor
    ref.conversion_commission_currency = ref_cur
    ref.subscription_payment_ref = (payment_reference or "")[:100]
    ref.converted_at = _utcnow()
    try:
        db.session.commit()
        return True
    except IntegrityError:
        db.session.rollback()
        return False


def consume_wallet_credit_for_renewal(
    org: Organization,
    max_debit_minor: int,
    currency: str,
    description: str,
    reference_key: str,
) -> int:
    """Apply up to `max_debit_minor` of the org's wallet credit toward a subscription payment.
    Returns the actual minor amount deducted in the org's wallet currency."""
    available = int(org.wallet_credit_minor or 0)
    if available <= 0 or max_debit_minor <= 0 or org.is_demo:
        return 0
    org_cur = wallet_currency_for(org)
    needed_in_org_cur = convert_minor(max_debit_minor, currency, org_cur)
    applied = min(available, needed_in_org_cur)
    if applied <= 0:
        return 0
    posted = _post_credit_txn(
        org,
        entry_type="renewal_applied",
        amount_minor=-applied,
        currency=org_cur,
        description=description,
        reference_key=reference_key,
    )
    if posted:
        db.session.commit()
        return applied
    return 0


def create_payout_request(
    org: Organization,
    user: User,
    amount_minor: int,
    bank_name: str,
    account_name: str,
    account_number: str,
    routing_or_sort_code: str = "",
) -> tuple[ReferralPayoutRequest | None, str | None]:
    """Reserve wallet credits and create an Ops-approved cash payout request."""
    if org.is_demo:
        return None, "Payout requests are disabled in the shared demo workspace."
    cur = wallet_currency_for(org)
    min_amt = MIN_PAYOUT_MINOR.get(cur, MIN_PAYOUT_MINOR["NGN"])
    available = int(org.wallet_credit_minor or 0)

    if amount_minor < min_amt:
        return None, f"Minimum payout request is {format_credit(min_amt, cur)}."
    if amount_minor > available:
        return None, f"Requested amount exceeds your available wallet balance ({format_credit(available, cur)})."
    if not bank_name.strip() or not account_name.strip() or not account_number.strip():
        return None, "Please enter Bank Name, Account Name, and Account Number."

    req = ReferralPayoutRequest(
        organization_id=org.id,
        requested_by_user_id=user.id,
        amount_minor=int(amount_minor),
        currency=cur,
        bank_name=bank_name.strip()[:120],
        account_name=account_name.strip()[:150],
        account_number=account_number.strip()[:80],
        routing_or_sort_code=(routing_or_sort_code or "").strip()[:60] or None,
        status="pending",
    )
    db.session.add(req)
    db.session.flush()

    _post_credit_txn(
        org,
        entry_type="payout_reserved",
        amount_minor=-int(amount_minor),
        currency=cur,
        description=f"Payout request reserved ({bank_name.strip()} · {account_number.strip()[-4:]})",
        reference_key=f"payout_req:{req.id}",
    )
    db.session.commit()
    return req, None
