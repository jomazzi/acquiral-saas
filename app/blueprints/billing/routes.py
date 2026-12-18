import logging
import re
import uuid

from flask import Blueprint, render_template, request, redirect, url_for, flash, abort, jsonify
from flask_login import login_required, current_user

from app.extensions import db
from app.decorators import admin_required
from app.models.tenant import User
from app.models.billing import SubscriptionPayment
from app.billing import plans, paystack, paddle, service, quotes
from app import mailer
from app.billing.access import access_state, billing_enforced, trial_days_left, user_limit, utcnow

log = logging.getLogger("acquiral.billing")

billing_bp = Blueprint("billing", __name__)

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

# Endpoints a tenant can still POST to when its subscription has lapsed
# (the app is otherwise read-only): paying, and the basics of being
# logged in. Everything else that mutates data is blocked.
WRITE_ALLOWED_ENDPOINTS = {
    "billing.checkout", "billing.callback", "billing.cancel", "billing.webhook",
    "billing.paddle_webhook", "billing.uk_bank_claim", "billing.redeem_wallet_credit",
    "auth.logout", "auth.change_password",
    "assistant.chat", "assistant.welcome_pref",
    "referrals.request_payout",
}


def enforce_billing():
    """Called from app-wide before_request (see app/__init__.py) for a
    logged-in user. Lapsed trial/subscription = read-only, never locked
    out: people can always still see and export their own books."""
    from app.billing.access import is_writable
    org = current_user.organization
    if org.is_demo or is_writable(org):
        return None
    if request.method == "GET" or request.endpoint in WRITE_ALLOWED_ENDPOINTS:
        return None
    flash("Your trial or subscription has ended, so Acquiral is read-only. "
          "Choose a plan to keep making changes.", "error")
    return redirect(url_for("billing.billing_page"))


def _plan_cards():
    """One dict per plan for the templates, priced from the database.
    `prices` is what the customer pays (ex-VAT), `listed` the list price,
    `was` the list price when a discount applies, `off` the discount percent,
    `bonus` the free months a new subscriber gets. All pre-formatted."""
    cards = []
    now = utcnow()
    running = quotes.running_bonuses(now)
    for key, p in plans.PLANS.items():
        prices, listed, was, off, saving, bonus = {}, {}, {}, {}, {}, {}
        for cur in quotes.sellable_currencies():
            prices[cur], listed[cur], was[cur], off[cur], bonus[cur] = {}, {}, {}, {}, {}
            qs = {i: quotes.quote(key, i, cur) for i in plans.INTERVALS}
            for i, q in qs.items():
                if q is None:
                    prices[cur][i], listed[cur][i], was[cur][i], off[cur][i], bonus[cur][i] = "—", "—", None, None, 0
                    continue
                prices[cur][i] = plans.format_money(q["net_minor"], cur, minor=True)
                listed[cur][i] = plans.format_money(q["list_minor"], cur, minor=True)
                was[cur][i] = listed[cur][i] if q["discount_minor"] else None
                off[cur][i] = f"{q['discount_bp'] / 100:g}" if q["discount_minor"] else None
                b = quotes.pick_bonus(running, key, i, cur, now)
                bonus[cur][i] = b["bonus_months"] if b else 0
            m, a = qs.get("monthly"), qs.get("annual")
            s = (m["list_minor"] * 12 - a["net_minor"]) if m and a else 0
            saving[cur] = plans.format_money(s, cur, minor=True) if s > 0 else None
        cards.append({"key": key, "name": p["name"], "tagline": p["tagline"],
                      "sme_tagline": p.get("sme_tagline", p["tagline"]),
                      "ngo_tagline": p.get("ngo_tagline", p["tagline"]),
                      "feature_list": p["feature_list"],
                      "sme_feature_list": p.get("sme_feature_list", p["feature_list"]),
                      "ngo_feature_list": p.get("ngo_feature_list", p["feature_list"]),
                      "max_users": p["max_users"],
                      "prices": prices, "listed": listed, "was": was, "off": off, "saving": saving,
                      "bonus": bonus})
    return cards


def _quote_table(org):
    """Every plan x period x currency quote for this organisation, for the
    billing page summary (including any bonus months it is eligible for)."""
    table = {}
    now = utcnow()
    running = quotes.running_bonuses(now) if quotes.bonus_eligible(org) else []
    for key in plans.PLANS:
        for i in plans.INTERVALS:
            for cur in quotes.sellable_currencies():
                q = quotes.quote(key, i, cur, org=org)
                if q is None:
                    continue
                b = quotes.pick_bonus(running, key, i, cur, now)
                money = lambda v: plans.format_money(v, cur, minor=True)
                table[f"{key}|{i}|{cur}"] = {
                    "list": money(q["list_minor"]),
                    "standing": money(q["standing_minor"]), "standing_pct": q["standing_bp"] / 100,
                    "campaign": q["campaign_name"], "campaign_amt": money(q["campaign_minor"]),
                    "campaign_pct": q["campaign_bp"] / 100,
                    "net": money(q["net_minor"]), "vat": money(q["vat_minor"]), "vat_pct": q["vat_bp"] / 100,
                    "total": money(q["total_minor"]), "total_minor": q["total_minor"],
                    "bonus_months": b["bonus_months"] if b else 0, "bonus_name": b["name"] if b else None,
                    "period_months": 12 if i == "annual" else 1,
                }
    return table


PRICING_EDITIONS = {
    "ng-ngo": {
        "slug": "ng-ngo",
        "solution_slug": "ngn-ngo",
        "short_label": "Nigeria NGO",
        "region_key": "ng",
        "region_label": "Nigeria",
        "country": "NG",
        "org_type": "ngo",
        "sector_label": "NGO & Charity",
        "default_currency": "NGN",
        "currency_symbol": "₦",
        "eyebrow": "Nigeria · NGO & Charity Pricing (NGN)",
        "headline": "Simple Naira pricing for Nigerian NGOs & Charities.",
        "subheadline": "Fund & restricted-grant accounting, Funder donor reports, Fixed Assets, Nigeria Tax Act 2025 payroll, and editable Word (.docx) donor reports.",
        "ideal_for": "Foundations, charities, and donor-funded programmes in Nigeria",
        "compliance_badge": "Nigeria Tax Act 2025 · FIRS · IFRS / IPSAS Ready",
        "payment_note": "Pay securely in Naira (NGN) or US Dollars (USD) via Paystack (card, bank transfer, or USSD). Cancel anytime.",
    },
    "ng-sme": {
        "slug": "ng-sme",
        "solution_slug": "ngn-sme",
        "short_label": "Nigeria SME",
        "region_key": "ng",
        "region_label": "Nigeria",
        "country": "NG",
        "org_type": "sme",
        "sector_label": "SME & Business",
        "default_currency": "NGN",
        "currency_symbol": "₦",
        "eyebrow": "Nigeria · SME & Business Pricing (NGN)",
        "headline": "Simple Naira pricing for Nigerian SMEs & Businesses.",
        "subheadline": "Quotes, branded Invoices, Partial Payments, Vendor Bills, FIRS 7.5% VAT Return, Nigeria Tax Act 2025 payroll, and editable Word (.docx) management packs.",
        "ideal_for": "Growing businesses, agencies, consultancies, and commercial teams in Nigeria",
        "compliance_badge": "Nigeria FIRS 7.5% VAT · NTA 2025 PAYE · IAS 7 Cash Flow",
        "payment_note": "Pay securely in Naira (NGN) or US Dollars (USD) via Paystack (card, bank transfer, or USSD). Cancel anytime.",
    },
    "uk-ngo": {
        "slug": "uk-ngo",
        "solution_slug": "uk-ngo",
        "short_label": "UK NGO",
        "region_key": "uk",
        "region_label": "United Kingdom",
        "country": "GB",
        "org_type": "ngo",
        "sector_label": "NGO & Charity",
        "default_currency": "GBP",
        "currency_symbol": "£",
        "eyebrow": "United Kingdom · NGO & Charity Pricing (GBP)",
        "headline": "Clear Pound Sterling pricing for UK Charities & NGOs.",
        "subheadline": "Restricted fund accounting, Funder donor reporting, UK HMRC PAYE 2026/27 (RTI & P32), 9-Box MTD VAT, and editable Word (.docx) trustees' & donor reports.",
        "ideal_for": "UK charities, CIOs, trusts, and international non-profits operating in GBP",
        "compliance_badge": "UK HMRC PAYE 2026/27 · P32 & RTI FPS · 9-Box MTD VAT",
        "payment_note": "Pay in British Pounds (GBP) or US Dollars (USD) via Paddle (card / Direct Debit, UK VAT handled automatically) or UK Faster Payments / BACS. Cancel anytime.",
    },
    "uk-sme": {
        "slug": "uk-sme",
        "solution_slug": "uk-sme",
        "short_label": "UK SME",
        "region_key": "uk",
        "region_label": "United Kingdom",
        "country": "GB",
        "org_type": "sme",
        "sector_label": "SME & Business",
        "default_currency": "GBP",
        "currency_symbol": "£",
        "eyebrow": "United Kingdom · SME & Business Pricing (GBP)",
        "headline": "Clear Pound Sterling pricing for UK SMEs & Companies.",
        "subheadline": "Quotes-to-Invoices, Jobs & Cost Centres, 9-Box HMRC MTD VAT, UK HMRC PAYE 2026/27 payroll, and editable Word (.docx) board & management packs.",
        "ideal_for": "UK limited companies, consultancies, and commercial SMEs operating in GBP",
        "compliance_badge": "UK HMRC 9-Box MTD VAT · PAYE 2026/27 RTI · GBP / USD / EUR",
        "payment_note": "Pay in British Pounds (GBP) or US Dollars (USD) via Paddle (card / Direct Debit, UK VAT handled automatically) or UK Faster Payments / BACS. Cancel anytime.",
    },
}

PRICING_EDITION_ALIASES = {
    "ngn-ngo": "ng-ngo",
    "ngn-sme": "ng-sme",
    "nigeria-ngo": "ng-ngo",
    "nigeria-sme": "ng-sme",
    "gb-ngo": "uk-ngo",
    "gb-sme": "uk-sme",
}


def _edition_slug_for_org(org) -> str:
    reg = "uk" if (org and org.is_uk) else "ng"
    sec = "sme" if (org and org.is_sme) else "ngo"
    return f"{reg}-{sec}"


def _build_edition_cards(all_cards, org_type: str, currency: str) -> list[dict]:
    """Build simplified single-currency, single-sector plan cards for a dedicated pricing page."""
    out = []
    for c in all_cards:
        out.append({
            "key": c["key"],
            "name": c["name"],
            "max_users": c["max_users"],
            "tagline": c["sme_tagline"] if org_type == "sme" else c["ngo_tagline"],
            "features": c["sme_feature_list"] if org_type == "sme" else c["ngo_feature_list"],
            "monthly": c["prices"].get(currency, {}).get("monthly", "—"),
            "annual": c["prices"].get(currency, {}).get("annual", "—"),
            "was_monthly": c["was"].get(currency, {}).get("monthly"),
            "was_annual": c["was"].get(currency, {}).get("annual"),
            "off_monthly": c["off"].get(currency, {}).get("monthly"),
            "off_annual": c["off"].get(currency, {}).get("annual"),
            "bonus_monthly": c["bonus"].get(currency, {}).get("monthly", 0),
            "bonus_annual": c["bonus"].get(currency, {}).get("annual", 0),
        })
    return out


@billing_bp.route("/pricing")
def pricing():
    """Fast 2-second regional & sector pricing hub.

    - Logged-in users jump straight to their own edition (unless ?all=1).
    - Direct query hints (?region=uk&package=sme) jump straight to that edition.
    - Public visitors see 4 unmistakable cards (Nigeria NGO/SME & UK NGO/SME)
      with live starting prices so they reach the exact right page in <3 seconds.
    """
    show_all = request.args.get("all") == "1"
    region = (request.args.get("region") or "").strip().lower()
    pkg = (request.args.get("package") or "").strip().lower()
    if region in ("ng", "ngn", "nigeria") and pkg in ("ngo", "sme"):
        return redirect(url_for("billing.pricing_edition", edition=f"ng-{pkg}"))
    if region in ("uk", "gb", "gbp") and pkg in ("ngo", "sme"):
        return redirect(url_for("billing.pricing_edition", edition=f"uk-{pkg}"))

    if not show_all and current_user.is_authenticated and current_user.organization:
        return redirect(url_for("billing.pricing_edition", edition=_edition_slug_for_org(current_user.organization)))

    all_cards = _plan_cards()
    starter_card = next((c for c in all_cards if c["key"] == "starter"), all_cards[0])
    org_card = next((c for c in all_cards if c["key"] == "organisation"), all_cards[-1])

    def _hub_item(ed: dict) -> dict:
        cur = ed["default_currency"]
        return {
            **ed,
            "starter_monthly": starter_card["prices"].get(cur, {}).get("monthly", "—"),
            "starter_was": starter_card["was"].get(cur, {}).get("monthly"),
            "org_monthly": org_card["prices"].get(cur, {}).get("monthly", "—"),
            "org_was": org_card["was"].get(cur, {}).get("monthly"),
            "org_bonus": org_card["bonus"].get(cur, {}).get("annual", 0),
        }

    ng_editions = [_hub_item(PRICING_EDITIONS["ng-ngo"]), _hub_item(PRICING_EDITIONS["ng-sme"])]
    uk_editions = [_hub_item(PRICING_EDITIONS["uk-ngo"]), _hub_item(PRICING_EDITIONS["uk-sme"])]
    return render_template(
        "billing/pricing_hub.html",
        ng_editions=ng_editions,
        uk_editions=uk_editions,
        all_editions=list(PRICING_EDITIONS.values()),
        all_solutions=list(SOLUTIONS.values()),
        trial_days=plans.TRIAL_DAYS,
        campaign=quotes.banner(),
        bonus=quotes.bonus_banner(),
        usd_starter=starter_card["prices"].get("USD", {}).get("monthly", "$10.20"),
    )


@billing_bp.route("/pricing/<edition>")
def pricing_edition(edition):
    slug = (edition or "").strip().lower()
    if slug in PRICING_EDITION_ALIASES:
        return redirect(url_for("billing.pricing_edition", edition=PRICING_EDITION_ALIASES[slug], **request.args), code=301)
    ed = PRICING_EDITIONS.get(slug)
    if not ed:
        abort(404)

    sellable = quotes.sellable_currencies()
    req_cur = (request.args.get("currency") or "").strip().upper()
    if req_cur == "USD" and "USD" in sellable:
        active_cur = "USD"
    else:
        active_cur = ed["default_currency"] if ed["default_currency"] in sellable else (sellable[0] if sellable else ed["default_currency"])

    all_cards = _plan_cards()
    cards = _build_edition_cards(all_cards, ed["org_type"], active_cur)

    return render_template(
        "billing/pricing_edition.html",
        ed=ed,
        active_currency=active_cur,
        usd_available=("USD" in sellable),
        cards=cards,
        all_editions=list(PRICING_EDITIONS.values()),
        all_solutions=list(SOLUTIONS.values()),
        trial_days=plans.TRIAL_DAYS,
        campaign=quotes.banner(),
        bonus=quotes.bonus_banner(),
    )


SOLUTIONS = {
    "ngn-ngo": {
        "slug": "ngn-ngo",
        "menu_label": "NGN NGO",
        "eyebrow": "Nigeria · NGO & Charity Edition (NGN)",
        "title": "Fund Accounting, Grants & NTA 2025 Payroll for Nigerian NGOs",
        "subtitle": (
            "Built for Nigerian foundations, charities, and donor-funded programmes. "
            "Ring-fence restricted grants, track every Funder and Project in NGN, USD, GBP, or EUR, "
            "automate Fixed Asset depreciation, and run Nigeria Tax Act 2025 payroll in minutes."
        ),
        "country": "NG",
        "org_type": "ngo",
        "currency": "NGN",
        "currency_symbol": "₦",
        "compliance_badge": "Nigeria Tax Act 2025 · FIRS · IFRS / IPSAS Ready",
        "payment_note": "Pay securely in Naira (NGN) or USD via Paystack (card, bank transfer, or USSD). Cancel anytime.",
        "highlights": [
            ("Funders & Restricted Projects", "Assign grants to specific donors, ring-fence restricted funds automatically, and generate 1-click By Project / Funder donor reports."),
            ("Maker-Checker Purchase Orders", "Reserve project budget automatically when POs are raised and enforce Finance Manager / Director approval limits."),
            ("Nigeria Tax Act 2025 Payroll", "Calculate statutory PAYE bands, Pension, and NHF automatically with individual branded PDF payslips and GL posting."),
            ("Fixed Assets & Depreciation", "Track field vehicles, solar systems, and office hardware with 1-click monthly straight-line depreciation and Asset Register exports."),
            ("Multi-Currency Bank Reconciliation", "Import Nigerian bank CSV, Excel, or PDF statements across NGN, USD, GBP, and EUR domiciliary accounts."),
            ("Financial & Narrative Reports (Word .docx)", "Organisation plan: produce branded Donor Grant, Quarterly Programme, and Trustees' reports combining live ledger tables and AI-assisted narrative in editable Microsoft Word (.docx)."),
            ("Audit Trail & White-Label Branding", "Protect donor trust with a tamper-evident SHA-256 Audit Trail, Period Locks, Full-Org Backup ZIPs, and your custom logo & theme."),
        ],
    },
    "ngn-sme": {
        "slug": "ngn-sme",
        "menu_label": "NGN SME",
        "eyebrow": "Nigeria · SME & Business Edition (NGN)",
        "title": "Modern Cloud Accounting, Invoicing & Payroll for Nigerian Businesses",
        "subtitle": (
            "Designed for growing Nigerian SMEs, agencies, and commercial enterprises. "
            "Send branded Quotes and Invoices, manage partial payments and vendor bills, file FIRS 7.5% VAT schedules, "
            "and run Nigeria Tax Act 2025 payroll — all in one clean workspace."
        ),
        "country": "NG",
        "org_type": "sme",
        "currency": "NGN",
        "currency_symbol": "₦",
        "compliance_badge": "Nigeria FIRS 7.5% VAT · NTA 2025 PAYE · IAS 7 Cash Flow",
        "payment_note": "Pay securely in Naira (NGN) or USD via Paystack (card, bank transfer, or USSD). Cancel anytime.",
        "highlights": [
            ("Quotes, Catalog & Branded Invoices", "Store Products & Services, send branded Quotes, convert to Invoices in 1 click, and track partial payments & Credit Notes."),
            ("FIRS 7.5% VAT Return Summary", "Automatically summarize Output VAT, Input VAT, and Net VAT payable with full invoice and bill transaction breakdowns."),
            ("Nigeria Tax Act 2025 Payroll", "Compute monthly PAYE, Pension, and NHF cleanly, email/download branded PDF payslips, and post balanced journals automatically."),
            ("Bills, Purchase Orders & AP/AR Aging", "Track supplier bills, enforce PO approval limits, put retainers on Recurring schedules, and monitor 30/60/90+ day receivables."),
            ("Jobs / Cost Centres & Cash Flow", "Track profitability by client job or branch, reconcile Nigerian bank statements (CSV/Excel/PDF), and export GL-reconciled IAS 7 Cash Flow."),
            ("Financial & Narrative Packs (Word .docx)", "Organisation plan: generate executive Management Packs, Board & Investor Reports, and Lender Packs with ledger-verified P&L, Cash Flow, and editable Word (.docx) commentary."),
            ("Your Logo, Theme & Security", "White-label every Invoice, Quote, Statement PDF, and Word report with your business logo and colours, backed by a SHA-256 Audit Trail."),
        ],
    },
    "uk-ngo": {
        "slug": "uk-ngo",
        "menu_label": "UK NGO",
        "eyebrow": "United Kingdom · NGO & Charity Edition (GBP)",
        "title": "Restricted Fund Accounting & HMRC Payroll for UK Charities & NGOs",
        "subtitle": (
            "Purpose-built for UK charities, CIOs, and international non-profits operating in GBP, USD, and EUR. "
            "Keep restricted grants ring-fenced by Funder and Project, automate Fixed Assets, and stay fully compliant "
            "with UK HMRC PAYE 2026/27 RTI and 9-Box MTD VAT."
        ),
        "country": "GB",
        "org_type": "ngo",
        "currency": "GBP",
        "currency_symbol": "£",
        "compliance_badge": "UK HMRC PAYE 2026/27 · P32 & RTI FPS · 9-Box MTD VAT",
        "payment_note": "Pay in British Pounds (GBP) or USD via Paddle (card / Direct Debit, UK VAT handled automatically) or UK Faster Payments / BACS.",
        "highlights": [
            ("Funders & Restricted Fund Control", "Separate restricted and unrestricted income by Funder and Project, prevent fund commingling, and export donor-ready PDF & Excel reports."),
            ("UK HMRC 2026/27 Statutory Payroll", "Supports UK Tax Codes (1257L / S1257L), National Insurance, Workplace Pension, Student Loans, P32 PDFs, and RTI FPS CSV exports."),
            ("Fixed Assets & Auto-Depreciation", "Maintain a complete charity asset register with 1-click monthly straight-line depreciation and instant Balance Sheet integration."),
            ("Grant Budget Encumbrance & POs", "Purchase Orders reserve project budgets automatically with maker-checker approvals to protect trustee governance."),
            ("UK Bank Import & 9-Box MTD VAT", "Import UK bank statements (Paid Out / Paid In CSV, Excel, or PDF) and generate your HMRC 9-Box MTD VAT summary."),
            ("Donor & Trustees' Narrative Reports (.docx)", "Organisation plan: assemble combined Financial & Narrative Grant Reports and Annual Trustees' Reports grounded in your ledger and exported to editable Microsoft Word (.docx)."),
            ("Trustee-Ready Audit Governance", "Read-only Auditor access, SHA-256 tamper-evident Audit Trail, Period Locks, Full-Org Backups, and custom charity logo & branding."),
        ],
    },
    "uk-sme": {
        "slug": "uk-sme",
        "menu_label": "UK SME",
        "eyebrow": "United Kingdom · SME & Business Edition (GBP)",
        "title": "Cloud Accounting, 9-Box MTD VAT & HMRC Payroll for UK SMEs",
        "subtitle": (
            "Tailored for UK limited companies, consultancies, and growing SMEs. "
            "Manage Quotes, Invoices, Partial Payments, Supplier Bills, Jobs / Cost Centres, UK HMRC 2026/27 PAYE Payroll, "
            "and 9-Box Making Tax Digital (MTD) VAT in one streamlined GBP workspace."
        ),
        "country": "GB",
        "org_type": "sme",
        "currency": "GBP",
        "currency_symbol": "£",
        "compliance_badge": "UK HMRC 9-Box MTD VAT · PAYE 2026/27 RTI · GBP / USD / EUR",
        "payment_note": "Pay in British Pounds (GBP) or USD via Paddle (card / Direct Debit, UK VAT handled automatically) or UK Faster Payments / BACS.",
        "highlights": [
            ("Quote-to-Cash Commercial Suite", "Build a Products & Services Catalog, issue branded Quotes, convert to Invoices in 1 click, record partial payments, and issue Credit Notes."),
            ("UK HMRC 9-Box MTD VAT Return", "Generate accurate Box 1–9 VAT Return summaries with complete transaction drill-down and Portrait/Landscape PDF & Excel exports."),
            ("UK HMRC 2026/27 Payroll & RTI", "Run monthly payroll with automatic PAYE, National Insurance, Workplace Pension, P32 Employer Payment Summary PDF, and RTI FPS CSV."),
            ("Bills, Recurring & AR/AP Aging", "Automate monthly retainers with Recurring schedules, control spend via Maker-Checker POs, and track overdue Customer & Vendor statements."),
            ("UK Bank Reconciliation & Cash Flow", "Upload UK bank CSV, Excel, or PDF statements, manage GBP/USD/EUR accounts, and review GL-reconciled IAS 7 Cash Flows & P&L."),
            ("Board & Management Packs (Word .docx)", "Organisation plan: build editable Microsoft Word (.docx) Management, Board & Investor, and Bank/Lender financial + narrative packs directly from your live ledger."),
            ("White-Label Branding & Security", "Upload your company logo and brand palette across the entire workspace, every PDF, and every Word report, protected by SHA-256 audit logging."),
        ],
    },
}


@billing_bp.route("/solutions/<slug>")
def solution_detail(slug):
    sol = SOLUTIONS.get((slug or "").strip().lower())
    if not sol:
        abort(404)
    all_cards = _plan_cards()
    cur = sol["currency"]
    pkg = sol["org_type"]
    plan_summaries = []
    for c in all_cards:
        monthly = c["prices"].get(cur, {}).get("monthly")
        annual = c["prices"].get(cur, {}).get("annual")
        was_monthly = c["was"].get(cur, {}).get("monthly")
        was_annual = c["was"].get(cur, {}).get("annual")
        off_monthly = c["off"].get(cur, {}).get("monthly")
        off_annual = c["off"].get(cur, {}).get("annual")
        bonus_annual = c["bonus"].get(cur, {}).get("annual") or 0
        if not monthly or monthly == "—":
            raw_m = plans.PLANS[c["key"]]["price"][cur]["monthly"]
            raw_a = plans.PLANS[c["key"]]["price"][cur]["annual"]
            monthly = f"{sol['currency_symbol']}{raw_m:,}"
            annual = f"{sol['currency_symbol']}{raw_a:,}"
        plan_summaries.append({
            "key": c["key"],
            "name": c["name"],
            "max_users": c["max_users"],
            "tagline": c["sme_tagline"] if pkg == "sme" else c["ngo_tagline"],
            "monthly": monthly,
            "annual": annual,
            "was_monthly": was_monthly,
            "was_annual": was_annual,
            "off_monthly": off_monthly,
            "off_annual": off_annual,
            "bonus_annual": bonus_annual,
            "features": (c["sme_feature_list"] if pkg == "sme" else c["ngo_feature_list"])[:5],
        })
    pricing_slug = f"{'uk' if sol['country'] == 'GB' else 'ng'}-{sol['org_type']}"
    return render_template(
        "solutions/detail.html",
        sol=sol,
        all_solutions=list(SOLUTIONS.values()),
        pricing_slug=pricing_slug,
        all_pricing_editions=list(PRICING_EDITIONS.values()),
        plan_summaries=plan_summaries,
        trial_days=plans.TRIAL_DAYS,
    )

@billing_bp.app_context_processor
def _promo_context():
    def promo():
        try:
            return {"campaign": quotes.banner(), "bonus": quotes.bonus_banner()}
        except Exception:
            db.session.rollback()
            return {"campaign": None, "bonus": None}
    return {"promo": promo}                      

@billing_bp.route("/billing")
@login_required
@admin_required
def billing_page():
    org = current_user.organization
    state = access_state(org)
    payments = (SubscriptionPayment.query.order_by(SubscriptionPayment.paid_at.desc()).limit(24).all())
    active_users = User.query.filter_by(organization_id=org.id, active=True).count()
    all_sellable = quotes.sellable_currencies()
    if org.is_uk:
        cur_list = [c for c in plans.UK_CURRENCIES if c in all_sellable] or [c for c in all_sellable if c != "NGN"] or all_sellable
    else:
        cur_list = [c for c in plans.PAYSTACK_CURRENCIES if c in all_sellable] or all_sellable

    if org.plan_currency in cur_list:
        default_cur = org.plan_currency
    elif org.is_uk and "GBP" in cur_list:
        default_cur = "GBP"
    elif org.is_uk and "USD" in cur_list:
        default_cur = "USD"
    else:
        default_cur = cur_list[0]

    recurring_live = state in ("active", "past_due") and bool(
        org.paystack_subscription_code or org.paddle_subscription_id
    )
    prepaid = state == "active" and not (org.paystack_subscription_code or org.paddle_subscription_id)
    can_cancel_paystack = bool(org.paystack_subscription_code and org.paystack_email_token and state in ("active", "past_due"))
    can_cancel_paddle = bool(org.paddle_subscription_id and state in ("active", "past_due"))
    uk_bank = paddle.uk_bank_details()
    uk_bank_ref = f"ACQ-{''.join(c for c in org.slug.upper() if c.isalnum())[:10]}"
    from app.referrals import service as ref_service
    w_cur = ref_service.wallet_currency_for(org)
    wallet_minor = int(org.wallet_credit_minor or 0)
    starter_monthly_minor = int(plans.PLANS["starter"]["price"][w_cur]["monthly"]) * 100
    org_monthly_minor = int(plans.PLANS["organisation"]["price"][w_cur]["monthly"]) * 100

    return render_template(
        "billing/billing.html", org=org, state=state, payments=payments,
        cards=_plan_cards(), features=plans.FEATURES, enforced=billing_enforced(),
        trial_days_left=trial_days_left(org), active_users=active_users,
        user_limit=user_limit(org), plans=plans, currencies=cur_list,
        default_currency=default_cur,
        can_cancel=can_cancel_paystack or can_cancel_paddle,
        has_live_subscription=recurring_live, prepaid=prepaid,
        quote_table=_quote_table(org), campaign=quotes.banner(),
        paddle_configured=paddle.is_configured(),
        paddle_client_token=paddle.client_token(),
        paddle_env=paddle.environment(),
        paddle_prices=paddle.price_map(),
        uk_bank=uk_bank,
        uk_bank_ref=uk_bank_ref,
        paystack_configured=paystack.is_configured(),
        wallet_credit_minor=wallet_minor,
        wallet_credit_fmt=ref_service.format_credit(wallet_minor, w_cur),
        wallet_currency=w_cur,
        can_redeem_starter=wallet_minor >= starter_monthly_minor,
        can_redeem_org=wallet_minor >= org_monthly_minor,
    )


@billing_bp.route("/billing/redeem-credits", methods=["POST"])
@login_required
@admin_required
def redeem_wallet_credit():
    """Apply Acquiral Wallet Credits to extend a subscription by 1 full month."""
    from datetime import timedelta
    from app.referrals import service as ref_service

    org = current_user.organization
    if org.is_demo:
        abort(403)
    plan_key = (request.form.get("plan") or org.plan_key or "starter").strip().lower()
    if plan_key not in plans.PLANS:
        plan_key = "starter"
    cur = ref_service.wallet_currency_for(org)
    cost_minor = int(plans.PLANS[plan_key]["price"][cur]["monthly"]) * 100
    available = int(org.wallet_credit_minor or 0)
    if available < cost_minor:
        flash(
            f"You need at least {ref_service.format_credit(cost_minor, cur)} in Acquiral Credits to redeem 1 month of {plans.PLANS[plan_key]['name']} "
            f"(current balance: {ref_service.format_credit(available, cur)}).",
            "error",
        )
        return redirect(url_for("billing.billing_page"))

    now = utcnow()
    ref_key = f"wallet_renew:{org.id}:{int(now.timestamp())}"
    applied = ref_service.consume_wallet_credit_for_renewal(
        org,
        cost_minor,
        cur,
        f"Applied Acquiral Credits — 1 month {plans.PLANS[plan_key]['name']} renewal",
        ref_key,
    )
    if applied <= 0:
        flash("Unable to apply wallet credits right now.", "error")
        return redirect(url_for("billing.billing_page"))

    base = org.current_period_end if (org.current_period_end and org.current_period_end > now) else now
    org.plan_key = plan_key
    org.plan_interval = org.plan_interval or "monthly"
    org.plan_currency = cur
    org.billing_status = "active"
    org.current_period_end = base + timedelta(days=31)
    db.session.commit()
    flash(
        f"Applied {ref_service.format_credit(applied, cur)} from your Acquiral Credits Wallet! "
        f"Your {plans.PLANS[plan_key]['name']} subscription is active until {org.current_period_end.strftime('%d %b %Y')}.",
        "success",
    )
    return redirect(url_for("billing.billing_page"))


@billing_bp.route("/billing/checkout", methods=["POST"])
@login_required
@admin_required
def checkout():
    org = current_user.organization
    if org.is_demo:
        abort(403)
    plan_key = request.form.get("plan", "")
    interval = request.form.get("interval", "")
    currency = request.form.get("currency", plans.DEFAULT_CURRENCY)
    email = request.form.get("email", "").strip()
    mode = request.form.get("mode", "subscribe")
    if mode not in ("subscribe", "once"):
        abort(400)

    if plan_key not in plans.PLANS or interval not in plans.INTERVALS or currency not in plans.CURRENCIES:
        flash("Choose a plan, billing period and currency.", "error")
        return redirect(url_for("billing.billing_page"))
    if currency not in quotes.sellable_currencies():
        flash(f"Payments in {currency} aren't available yet. Please choose another currency.", "error")
        return redirect(url_for("billing.billing_page"))
    if not EMAIL_RE.match(email):
        flash("Enter a valid billing email — receipts and renewal notices go there.", "error")
        return redirect(url_for("billing.billing_page"))
    state = access_state(org)
    recurring_live = state in ("active", "past_due") and bool(org.paystack_subscription_code)
    prepaid_live = state == "active" and not org.paystack_subscription_code
    if mode == "subscribe" and (recurring_live or prepaid_live):
        if recurring_live:
            flash("You already have a live subscription. Cancel it first (it stays active until the "
                  "end of the period you paid for), then choose the new plan.", "error")
        else:
            until = org.current_period_end.strftime("%d %b %Y") if org.current_period_end else "the end of this period"
            flash(f"You're paid up until {until}. Pay for the next period, or subscribe once this one has ended.", "error")
        return redirect(url_for("billing.billing_page"))
    if mode == "once" and recurring_live:
        flash("You have a recurring subscription. Cancel it first (it stays active until the end of the "
              "period you paid for), then you can pay one period at a time.", "error")
        return redirect(url_for("billing.billing_page"))

    active_users = User.query.filter_by(organization_id=org.id, active=True).count()
    if active_users > plans.max_users_for(plan_key):
        flash(f"{plans.PLANS[plan_key]['name']} allows up to {plans.max_users_for(plan_key)} users and you have "
              f"{active_users} active. Deactivate some users or choose a larger plan.", "error")
        return redirect(url_for("billing.billing_page"))

    q = quotes.quote(plan_key, interval, currency, org=org)
    if q is None or not paystack.is_configured():
        log.error("Checkout attempted but %s/%s/%s isn't for sale or Paystack isn't configured",
                  plan_key, interval, currency)
        flash("Online payment isn't available for that plan yet. Please contact Admiral Sentinel to subscribe.", "error")
        return redirect(url_for("billing.billing_page"))
    expected = request.form.get("expected_total", "").strip()
    if expected and expected != str(q["total_minor"]):
        flash("The price changed while you were on this page. Please review the new total and confirm again.", "error")
        return redirect(url_for("billing.billing_page"))

    reference = f"acq_{org.id.hex[:12]}_{uuid.uuid4().hex[:16]}"
    callback_url = url_for("billing.callback", _external=True)
    metadata = {"organization_id": str(org.id), "plan_key": plan_key, "interval": interval, "currency": currency}
    try:
        if mode == "once":
            metadata.update({"mode": "once", "list_minor": q["list_minor"], "discount_minor": q["discount_minor"],
                             "vat_bp": q["vat_bp"], "vat_minor": q["vat_minor"]})
            init = paystack.initialize_transaction(
                email=email, amount_minor=q["total_minor"], currency=currency, plan_code=None,
                reference=reference, callback_url=callback_url, metadata=metadata)
        else:
            offer = quotes.get_or_create_offer(q)
            metadata["offer_id"] = str(offer.id)
            init = paystack.initialize_transaction(
                email=email, amount_minor=q["total_minor"], currency=currency, plan_code=offer.paystack_plan_code,
                reference=reference, callback_url=callback_url, metadata=metadata)
    except paystack.PaystackError as e:
        log.error("Could not start the %s payment for org %s: %s", mode, org.id, e)
        flash("We couldn't prepare the payment just now. Please try again in a moment.", "error")
        return redirect(url_for("billing.billing_page"))


    org.billing_email = email
    db.session.commit()
    return redirect(init["authorization_url"])


@billing_bp.route("/billing/callback")
@login_required
def callback():
    """Where Paystack sends the customer after checkout. Never trusts the
    query string: re-verifies the transaction with Paystack and checks it
    belongs to the logged-in organisation before activating anything."""
    reference = request.args.get("reference") or request.args.get("trxref") or ""
    org = current_user.organization
    if not reference:
        return redirect(url_for("billing.billing_page"))
    try:
        data = paystack.verify_transaction(reference)
    except paystack.PaystackError as e:
        log.error("Paystack verify failed for %s: %s", reference, e)
        flash("We couldn't confirm your payment yet. If you were charged, your plan will activate "
              "automatically within a few minutes.", "error")
        return redirect(url_for("billing.billing_page"))

    meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
    if str(meta.get("organization_id")) != str(org.id):
        abort(403)
    if data.get("status") != "success":
        if data.get("status") in ("pending", "ongoing", "processing", "queued"):
            flash("We're waiting for your bank to confirm the payment. Your plan will activate "
                  "automatically as soon as it does.", "success")
        else:
            flash("The payment wasn't completed, so you haven't been charged. You can try again.", "error")
        return redirect(url_for("billing.billing_page"))

    service.apply_successful_charge(org, data)
    if meta.get("mode") == "once":
        db.session.refresh(org)
        until = org.current_period_end.strftime("%d %b %Y") if org.current_period_end else "the end of the period"
        flash(f"Payment received — thank you! You're paid up until {until}.", "success")
    else:
        flash("Payment received — thank you! Your subscription is active.", "success")
    return redirect(url_for("billing.billing_page"))


@billing_bp.route("/billing/cancel", methods=["POST"])
@login_required
@admin_required
def cancel():
    org = current_user.organization
    if org.paddle_subscription_id:
        try:
            paddle.cancel_subscription(org.paddle_subscription_id)
        except paddle.PaddleError as e:
            log.error("Paddle cancel failed for org %s: %s", org.id, e)
            flash("We couldn't cancel your Paddle subscription just now. Please try again, or contact us.", "error")
            return redirect(url_for("billing.billing_page"))
        org.billing_status = "canceled"
        db.session.commit()
        flash("Subscription cancelled. You keep full access until the end of the period you've paid for.", "success")
        return redirect(url_for("billing.billing_page"))

    if not (org.paystack_subscription_code and org.paystack_email_token):
        flash("We don't have a recurring subscription on file to cancel.", "error")
        return redirect(url_for("billing.billing_page"))
    try:
        paystack.disable_subscription(org.paystack_subscription_code, org.paystack_email_token)
    except paystack.PaystackError as e:
        log.error("Paystack disable failed for org %s: %s", org.id, e)
        flash("We couldn't cancel just now. Please try again, or contact us.", "error")
        return redirect(url_for("billing.billing_page"))
    org.billing_status = "canceled"
    db.session.commit()
    flash("Subscription cancelled. You keep full access until the end of the period you've paid for.", "success")
    return redirect(url_for("billing.billing_page"))


@billing_bp.route("/billing/uk-bank-claim", methods=["POST"])
@login_required
@admin_required
def uk_bank_claim():
    """UK NGO confirms they have sent a Faster Payments / BACS transfer to Admiral Sentinel's UK bank account."""
    org = current_user.organization
    if org.is_demo:
        abort(403)
    plan_key = request.form.get("plan", "")
    interval = request.form.get("interval", "")
    currency = request.form.get("currency", "GBP")
    transfer_ref = request.form.get("transfer_ref", "").strip()
    billing_email = request.form.get("email", "").strip() or org.billing_email or current_user.email or ""

    if plan_key not in plans.PLANS or interval not in plans.INTERVALS:
        flash("Select a plan and billing period before submitting your transfer notification.", "error")
        return redirect(url_for("billing.billing_page"))
    if not transfer_ref:
        flash("Enter the payment reference used on your UK bank transfer.", "error")
        return redirect(url_for("billing.billing_page"))

    if billing_email and EMAIL_RE.match(billing_email):
        org.billing_email = billing_email
        db.session.commit()

    uk_bank = paddle.uk_bank_details()
    q = quotes.quote(plan_key, interval, currency, org=org)
    amount_str = plans.format_money(q["total_minor"], currency, minor=True) if q else f"{currency}"
    if mailer.mail_enabled() and uk_bank["email"]:
        body = (
            f"UK Bank Transfer notification submitted in Acquiral:\n\n"
            f"Organisation: {org.name} ({org.id})\n"
            f"Submitted by: {current_user.full_name or current_user.username} ({billing_email})\n"
            f"Plan: {plans.PLANS[plan_key]['name']} ({interval}, {currency})\n"
            f"Quoted Total: {amount_str}\n"
            f"Transfer Reference: {transfer_ref}\n\n"
            f"Verify receipt in the UK bank account and activate this organisation in the Ops Console."
        )
        mailer.send_email(uk_bank["email"], f"Acquiral UK Bank Transfer: {org.name} ({transfer_ref})", body)

    log.info("UK bank transfer claim org=%s plan=%s/%s/%s ref=%s", org.id, plan_key, interval, currency, transfer_ref)
    flash(
        f"Thank you! We've logged your UK bank transfer notification (ref: {transfer_ref}) for "
        f"{plans.PLANS[plan_key]['name']} ({interval}, {amount_str}). Your workspace will be activated as soon as funds clear.",
        "success",
    )
    return redirect(url_for("billing.billing_page"))


@billing_bp.route("/billing/webhook/paddle", methods=["POST"])
def paddle_webhook():
    """Paddle Billing v2 -> us. Authenticated via HMAC-SHA256 `Paddle-Signature` header."""
    raw = request.get_data()
    if not paddle.valid_webhook_signature(raw, request.headers.get("Paddle-Signature", "")):
        return "Invalid signature", 401

    payload = request.get_json(silent=True) or {}
    event_type = payload.get("event_type", "")
    data = payload.get("data") or {}
    try:
        outcome = service.handle_paddle_event(event_type, data)
    except Exception:
        db.session.rollback()
        log.exception("Paddle webhook processing failed for event %s", event_type)
        return "Processing error", 500
    log.info("Paddle webhook %s -> %s", event_type, outcome)
    return jsonify({"received": True})


@billing_bp.route("/billing/webhook/paystack", methods=["POST"])
def webhook():
    """Paystack -> us. Authenticated solely by the HMAC signature over the
    raw body; there is no session. Answers 200 to every validly-signed
    event (even ones we ignore) so Paystack doesn't retry them, and 5xx
    only if processing genuinely failed, so Paystack DOES retry that."""
    raw = request.get_data()
    if not paystack.valid_webhook_signature(raw, request.headers.get("X-Paystack-Signature", "")):
        return "Invalid signature", 401

    payload = request.get_json(silent=True) or {}
    event, data = payload.get("event", ""), payload.get("data") or {}
    try:
        outcome = service.handle_event(event, data)
    except Exception:
        db.session.rollback()
        log.exception("Paystack webhook processing failed for event %s", event)
        return "Processing error", 500
    log.info("Paystack webhook %s -> %s", event, outcome)
    return jsonify({"received": True})
