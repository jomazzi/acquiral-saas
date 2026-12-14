"""Routes for Acquiral Refer & Earn:
- Public landing page:          GET  /refer
- Short referral link redirect: GET  /r/<code>
- In-app Refer & Earn portal:   GET  /referrals
- Cash payout request (Admin):  POST /referrals/payout
"""
from __future__ import annotations

import urllib.parse

from flask import Blueprint, flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required

from app.decorators import admin_required
from app.models.referrals import Referral, ReferralPayoutRequest, WalletCreditTransaction
from app.referrals import service as ref_service

referrals_bp = Blueprint("referrals", __name__)


@referrals_bp.route("/refer")
def public_landing():
    default_cur = "NGN"
    if current_user.is_authenticated and current_user.organization:
        default_cur = ref_service.wallet_currency_for(current_user.organization)
    rewards_by_cur = {c: ref_service.reward_summary(c) for c in ("NGN", "GBP", "USD")}
    return render_template(
        "referrals/public.html",
        rewards_by_cur=rewards_by_cur,
        default_cur=default_cur,
    )


@referrals_bp.route("/r/<code>")
def referral_redirect(code):
    referrer = ref_service.resolve_referrer_by_code(code)
    if referrer:
        session["pending_referral_code"] = referrer.referral_code
        return redirect(url_for("auth.signup", ref=referrer.referral_code))
    flash("That referral link was not recognised — you can still start your 14-day free trial below.", "info")
    return redirect(url_for("auth.signup"))


@referrals_bp.route("/referrals")
@login_required
def dashboard():
    org = current_user.organization
    code = ref_service.ensure_referral_code(org)
    share_url = url_for("referrals.referral_redirect", code=code, _external=True)
    cur = ref_service.wallet_currency_for(org)
    rewards = ref_service.reward_summary(cur)

    # Tenant-isolated queries (explicitly filtered by org.id)
    my_referrals = (
        Referral.query.filter_by(referrer_org_id=org.id)
        .order_by(Referral.created_at.desc())
        .all()
    )
    ledger = (
        WalletCreditTransaction.query.filter_by(organization_id=org.id)
        .order_by(WalletCreditTransaction.created_at.desc())
        .limit(40)
        .all()
    )
    payouts = (
        ReferralPayoutRequest.query.filter_by(organization_id=org.id)
        .order_by(ReferralPayoutRequest.created_at.desc())
        .limit(20)
        .all()
    )

    total_referrals = len(my_referrals)
    qualified_count = sum(1 for r in my_referrals if r.status in ("qualified", "converted"))
    converted_count = sum(1 for r in my_referrals if r.status == "converted")
    total_earned_minor = sum(
        int(t.amount_minor) for t in ledger if t.entry_type in ("signup_bonus", "conversion_commission", "welcome_gift") and t.amount_minor > 0
    )
    wallet_minor = int(org.wallet_credit_minor or 0)

    share_msg = (
        f"We use Acquiral for clean cloud accounting, invoicing, fixed assets & statutory payroll. "
        f"Sign up through my invite link to start a 14-day free trial and receive {rewards['welcome_credit_fmt']} in Acquiral Wallet Credits: {share_url}"
    )
    whatsapp_url = "https://wa.me/?text=" + urllib.parse.quote(share_msg)
    email_subject = urllib.parse.quote("Try Acquiral + Unlock Your Welcome Wallet Credits")
    email_body = urllib.parse.quote(share_msg)
    mailto_url = f"mailto:?subject={email_subject}&body={email_body}"
    linkedin_url = "https://www.linkedin.com/sharing/share-offsite/?url=" + urllib.parse.quote(share_url)

    return render_template(
        "referrals/dashboard.html",
        org=org,
        referral_code=code,
        share_url=share_url,
        wallet_currency=cur,
        wallet_minor=wallet_minor,
        wallet_fmt=ref_service.format_credit(wallet_minor, cur),
        total_earned_fmt=ref_service.format_credit(total_earned_minor, cur),
        rewards=rewards,
        my_referrals=my_referrals,
        ledger=ledger,
        payouts=payouts,
        total_referrals=total_referrals,
        qualified_count=qualified_count,
        converted_count=converted_count,
        can_request_payout=(wallet_minor >= rewards["min_payout_minor"]) and not org.is_demo and current_user.is_admin,
        format_credit=ref_service.format_credit,
        whatsapp_url=whatsapp_url,
        mailto_url=mailto_url,
        linkedin_url=linkedin_url,
    )


@referrals_bp.route("/referrals/payout", methods=["POST"])
@login_required
@admin_required
def request_payout():
    org = current_user.organization
    try:
        raw_major = float(request.form.get("amount") or 0)
    except (ValueError, TypeError):
        raw_major = 0.0
    amount_minor = int(round(raw_major * 100))

    req, err = ref_service.create_payout_request(
        org=org,
        user=current_user,
        amount_minor=amount_minor,
        bank_name=request.form.get("bank_name", ""),
        account_name=request.form.get("account_name", ""),
        account_number=request.form.get("account_number", ""),
        routing_or_sort_code=request.form.get("routing_or_sort_code", ""),
    )
    if err:
        flash(err, "error")
    else:
        cur = ref_service.wallet_currency_for(org)
        flash(
            f"Payout request for {ref_service.format_credit(req.amount_minor, cur)} submitted! "
            "Our team will review and process it shortly.",
            "success",
        )
    return redirect(url_for("referrals.dashboard"))
