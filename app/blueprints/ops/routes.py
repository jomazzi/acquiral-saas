"""Ops console: full platform administration for the operator of Acquiral.
Served ONLY on OPS_HOST (404 everywhere else). Dedicated login (password +
RFC 6238 TOTP authenticator), dedicated session, least-privilege acquiral_ops
PostgreSQL role (cannot read customer accounting, payroll, bank, or password
hash data), and mandatory fresh step-up TOTP on every state-changing action."""
import csv
import hmac
import io
import os
import re
import secrets
import uuid
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from functools import wraps
from types import SimpleNamespace

from flask import (
    Blueprint,
    Response,
    abort,
    flash,
    g,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from cryptography.fernet import InvalidToken
from werkzeug.security import check_password_hash, generate_password_hash

from app import mailer
from app.billing import plans, quotes
from app.billing.access import access_state, utcnow
from app.blueprints.ops import store, totp
from app.blueprints.ops.security import dec

ops_bp = Blueprint("ops", __name__, url_prefix="/ops")

IDLE = timedelta(minutes=30)
ABSOLUTE = timedelta(hours=12)
PENDING = timedelta(minutes=5)
MAX_FAILS = 5
LOCK_FOR = timedelta(minutes=15)
PAGE = 50
WAT = timedelta(hours=1)  # Nigeria is UTC+1 all year
STATUSES = ("trialing", "active", "past_due", "canceled", "comped")
CURRENCIES = ("NGN", "GBP", "USD", "EUR")
USER_ROLES = ("admin", "accountant", "auditor", "staff")
_DUMMY_HASH = generate_password_hash("not-a-real-password")

BAD_CODE = (
    "The authenticator code wasn't accepted. If you just signed in or ran another "
    "action, wait for the next 30-second code and try again."
)


def _client_ip():
    fwd = (request.headers.get("X-Forwarded-For") or "").strip()
    if fwd:
        return fwd.split(",")[0].strip()[:64]
    return (request.remote_addr or "")[:64]


def _csv_cell(val):
    """Prevent spreadsheet formula injection on exported CSV cells."""
    s = "" if val is None else str(val)
    if s and s[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + s
    return s


@ops_bp.before_request
def _gate():
    host = request.host.split(":")[0].lower()
    if not store.enabled() or host != os.environ["OPS_HOST"].strip().lower():
        abort(404)
    session.setdefault("ops_csrf", secrets.token_urlsafe(24))
    if request.method == "POST" and not hmac.compare_digest(
        request.form.get("csrf", ""), session["ops_csrf"]
    ):
        abort(400)


@ops_bp.after_request
def _headers(resp):
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["Content-Security-Policy"] = (
        "default-src 'self'; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com; "
        "script-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; "
        "frame-ancestors 'none'; "
        "base-uri 'self'; "
        "form-action 'self'"
    )
    return resp


@ops_bp.context_processor
def _ctx():
    pending_payouts = 0
    if getattr(g, "ops", None):
        try:
            row = store.one("select count(*) as n from referral_payout_requests where status='pending'")
            pending_payouts = int(row["n"]) if row else 0
        except Exception:
            pending_payouts = 0
    return {
        "csrf": session.setdefault("ops_csrf", secrets.token_urlsafe(24)),
        "ops_pending_payouts": pending_payouts,
    }


@ops_bp.app_template_filter("opsmoney")
def _money(minor, currency):
    return plans.format_money(int(minor or 0), currency or "NGN", minor=True)


@ops_bp.app_template_filter("opsdt")
def _dt(value):
    return value.strftime("%d %b %Y %H:%M") if value else "—"


@ops_bp.app_template_filter("opswat")
def _wat(value):
    return (value + WAT).strftime("%d %b %Y %H:%M") + " WAT" if value else "—"


def _audit(action, org_id=None, detail="", username=None):
    store.execute(
        "insert into ops_audit_log (admin_username, action, organization_id, detail, ip) "
        "values (%s, %s, %s::uuid, %s, %s)",
        (
            username or session.get("ops_user"),
            action,
            org_id,
            (detail or "")[:500],
            _client_ip(),
        ),
    )


def _register_failure(admin):
    fails = admin["failed_attempts"] + 1
    if fails >= MAX_FAILS:
        store.execute(
            "update ops_admins set failed_attempts=0, locked_until=%s where id=%s::uuid",
            (utcnow() + LOCK_FOR, admin["id"]),
        )
    else:
        store.execute(
            "update ops_admins set failed_attempts=%s where id=%s::uuid",
            (fails, admin["id"]),
        )


def _current_admin():
    pid = session.get("ops_id")
    if not pid:
        return None
    now = utcnow()
    try:
        seen = datetime.fromisoformat(session["ops_seen"])
        began = datetime.fromisoformat(session["ops_login_at"])
    except (KeyError, ValueError):
        session.clear()
        return None
    if now - seen > IDLE or now - began > ABSOLUTE:
        session.clear()
        return None
    admin = store.one(
        "select id::text as id, username, active, last_login_at from ops_admins where id=%s::uuid",
        (pid,),
    )
    if not admin or not admin["active"]:
        session.clear()
        return None
    session["ops_seen"] = now.isoformat()
    return admin


def ops_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        admin = _current_admin()
        if admin is None:
            return redirect(url_for("ops.login"))
        g.ops = admin
        return view(*args, **kwargs)

    return wrapped


def _page():
    try:
        return max(1, int(request.args.get("page", "1")))
    except ValueError:
        return 1


def _stepup():
    """Every state-changing ops action requires a fresh 6-digit TOTP code.
    A code already used (e.g. to sign in or for a prior action) is refused
    via last_totp_step replay protection."""
    admin = store.one(
        "select id::text as id, username, totp_secret_enc, last_totp_step, failed_attempts, locked_until "
        "from ops_admins where id=%s::uuid",
        (g.ops["id"],),
    )
    if not admin or (admin["locked_until"] and admin["locked_until"] > utcnow()):
        return False
    try:
        secret = dec(admin["totp_secret_enc"])
    except (InvalidToken, RuntimeError):
        _audit("stepup_key_error", detail=f"endpoint={request.endpoint}")
        return False
    step = totp.verify(secret, request.form.get("code", ""), admin["last_totp_step"])
    if step is None:
        _register_failure(admin)
        _audit("stepup_failed", detail=f"endpoint={request.endpoint}")
        return False
    store.execute(
        "update ops_admins set failed_attempts=0, last_totp_step=%s where id=%s::uuid",
        (step, admin["id"]),
    )
    return True


def _system_status():
    ps_key = (os.environ.get("PAYSTACK_SECRET_KEY") or "").strip()
    paddle_key = (os.environ.get("PADDLE_API_KEY") or "").strip()
    paddle_env = (os.environ.get("PADDLE_ENV") or "sandbox").strip().lower()
    gemini_key = (os.environ.get("GEMINI_API_KEY") or "").strip()
    turnstile_key = (os.environ.get("TURNSTILE_SECRET_KEY") or "").strip()
    demo_orgs = store.rows(
        "select coalesce(country,'NG') as country, coalesce(org_type,'ngo') as org_type "
        "from organizations where is_demo=true and active=true order by country desc, org_type asc"
    )
    head_row = store.one("select version_num from alembic_version")
    demo_summary = (
        f"Active ({len(demo_orgs)} editions: "
        + ", ".join(f"{d['country']} {d['org_type'].upper()}" for d in demo_orgs)
        + ")"
        if demo_orgs
        else "Inactive / not seeded"
    )
    return {
        "head": head_row["version_num"] if head_row else "unknown",
        "paystack": (
            "LIVE" if ps_key.startswith("sk_live")
            else "TEST" if ps_key.startswith("sk_test")
            else "Not configured"
        ),
        "paddle": (
            ("LIVE" if paddle_env == "production" else "SANDBOX")
            if paddle_key else "Not configured"
        ),
        "mail": "Configured" if mailer.mail_enabled() else "Not configured",
        "gemini": "Live API" if gemini_key else "Fallback KB only",
        "turnstile": "Active" if turnstile_key else "Off",
        "demo": demo_summary,
        "ops_host": os.environ.get("OPS_HOST", ""),
        "app_env": os.environ.get("APP_ENV", "development"),
        "now": utcnow(),
    }


# ---------------------------------------------------------------------------
# Authentication (Password + RFC 6238 Authenticator)
# ---------------------------------------------------------------------------

@ops_bp.route("/login", methods=["GET", "POST"])
def login():
    if _current_admin():
        return redirect(url_for("ops.dashboard"))
    error = None
    if request.method == "POST":
        username = request.form.get("username", "").strip().lower()
        password = request.form.get("password", "")
        admin = store.one(
            "select id::text as id, username, password_hash, active, failed_attempts, locked_until "
            "from ops_admins where lower(username)=%s",
            (username,),
        )
        now = utcnow()
        if admin and admin["active"] and admin["locked_until"] and admin["locked_until"] > now:
            _audit("login_blocked", username=username)
            error = "Account temporarily locked after repeated failures. Try again in 15 minutes."
        elif admin and admin["active"] and check_password_hash(admin["password_hash"], password):
            session["ops_pending"] = admin["id"]
            session["ops_pending_at"] = now.isoformat()
            return redirect(url_for("ops.two_factor"))
        else:
            if admin is None:
                check_password_hash(_DUMMY_HASH, password)
            else:
                _register_failure(admin)
            _audit("login_failed", username=username)
            error = "Invalid username or password."
    return render_template("ops/login.html", error=error)


@ops_bp.route("/2fa", methods=["GET", "POST"])
def two_factor():
    pid = session.get("ops_pending")
    try:
        started = datetime.fromisoformat(session.get("ops_pending_at", ""))
    except ValueError:
        started = None
    if not pid or started is None or utcnow() - started > PENDING:
        session.pop("ops_pending", None)
        return redirect(url_for("ops.login"))
    error = None
    if request.method == "POST":
        admin = store.one(
            "select id::text as id, username, active, totp_secret_enc, last_totp_step, failed_attempts, "
            "locked_until from ops_admins where id=%s::uuid",
            (pid,),
        )
        now = utcnow()
        if not admin or not admin["active"] or (admin["locked_until"] and admin["locked_until"] > now):
            session.pop("ops_pending", None)
            return redirect(url_for("ops.login"))
        try:
            secret = dec(admin["totp_secret_enc"])
        except (InvalidToken, RuntimeError):
            _audit("2fa_key_error", username=admin["username"])
            error = "This operator's 2FA key was encrypted with a different server key. Use the local test account (ops_local) here, or reset 2FA via CLI."
            return render_template("ops/two_factor.html", error=error)
        step = totp.verify(secret, request.form.get("code", ""), admin["last_totp_step"])
        if step is None:
            _register_failure(admin)
            _audit("2fa_failed", username=admin["username"])
            error = "Invalid or already-used 6-digit code. Wait for the next code if needed."
        else:
            store.execute(
                "update ops_admins set failed_attempts=0, locked_until=null, last_totp_step=%s, "
                "last_login_at=%s where id=%s::uuid",
                (step, now, admin["id"]),
            )
            session.clear()
            session["ops_csrf"] = secrets.token_urlsafe(24)
            session["ops_id"] = admin["id"]
            session["ops_user"] = admin["username"]
            session["ops_login_at"] = now.isoformat()
            session["ops_seen"] = now.isoformat()
            _audit("login", username=admin["username"])
            return redirect(url_for("ops.dashboard"))
    return render_template("ops/two_factor.html", error=error)


@ops_bp.route("/logout", methods=["POST"])
@ops_required
def logout():
    _audit("logout")
    session.clear()
    return redirect(url_for("ops.login"))


# ---------------------------------------------------------------------------
# Executive Command Dashboard
# ---------------------------------------------------------------------------

@ops_bp.route("/")
@ops_required
def dashboard():
    utc_now = "(now() at time zone 'utc')"
    totals = store.one(
        "select count(*) filter (where not is_demo) as orgs, "
        "count(*) filter (where not is_demo and billing_status='trialing') as trialing, "
        "count(*) filter (where not is_demo and billing_status='active') as active, "
        "count(*) filter (where not is_demo and billing_status='past_due') as past_due, "
        "count(*) filter (where not is_demo and billing_status='canceled') as canceled, "
        "count(*) filter (where not is_demo and billing_status='comped') as comped, "
        "count(*) filter (where not is_demo and not active) as suspended, "
        "count(*) filter (where not is_demo and upper(coalesce(country,'NG'))='NG') as ng_orgs, "
        "count(*) filter (where not is_demo and upper(coalesce(country,'NG'))='GB') as gb_orgs, "
        "count(*) filter (where not is_demo and lower(coalesce(org_type,'ngo'))='ngo') as ngo_orgs, "
        "count(*) filter (where not is_demo and lower(coalesce(org_type,'ngo'))='sme') as sme_orgs "
        "from organizations"
    )
    users_row = store.one(
        "select count(*) as total, "
        "count(*) filter (where email_verified) as verified, "
        "count(*) filter (where not email_verified) as unverified "
        "from users where organization_id in (select id from organizations where not is_demo)"
    )
    month = store.rows(
        "select currency, count(*) as n, sum(amount_minor) as total from subscription_payments "
        f"where paid_at >= date_trunc('month', {utc_now}) group by currency order by currency"
    )
    alltime = store.rows(
        "select currency, count(*) as n, sum(amount_minor) as total from subscription_payments "
        "group by currency order by currency"
    )
    ending = store.rows(
        "select id::text as id, name, country, org_type, trial_ends_at from organizations "
        f"where billing_status='trialing' and not is_demo and trial_ends_at between {utc_now} "
        f"and {utc_now} + interval '7 days' order by trial_ends_at limit 15"
    )
    attention = store.rows(
        "select id::text as id, name, country, org_type, active, billing_status, trial_ends_at, current_period_end "
        "from organizations where not is_demo and (not active or billing_status='past_due' "
        f"or (billing_status in ('active','canceled') and current_period_end < {utc_now}) "
        f"or (billing_status='trialing' and trial_ends_at < {utc_now})) order by name limit 20"
    )
    recent = store.rows(
        "select p.reference, p.amount_minor, p.currency, p.plan_key, p.plan_interval, p.paid_at, "
        "o.id::text as org_id, o.name from subscription_payments p join organizations o "
        "on o.id = p.organization_id order by p.paid_at desc limit 10"
    )
    sec_alerts = store.rows(
        "select created_at, admin_username, action, detail, ip from ops_audit_log "
        "where action in ('login_failed', 'login_blocked', '2fa_failed', 'stepup_failed') "
        f"and created_at >= {utc_now} - interval '14 days' order by id desc limit 10"
    )
    system = _system_status()
    return render_template(
        "ops/dashboard.html",
        t=totals,
        users_row=users_row,
        month=month,
        alltime=alltime,
        ending=ending,
        attention=attention,
        recent=recent,
        sec_alerts=sec_alerts,
        system=system,
    )


# ---------------------------------------------------------------------------
# Subscribers Directory & Admin Console
# ---------------------------------------------------------------------------

def _subscriber_query_parts():
    q = request.args.get("q", "").strip()
    status = request.args.get("status", "").strip().lower()
    country = request.args.get("country", "").strip().upper()
    org_type = request.args.get("org_type", "").strip().lower()
    where, params = ["true"], []
    if q:
        where.append(
            "(o.name ilike %s or o.slug ilike %s or coalesce(o.billing_email,'') ilike %s "
            "or exists (select 1 from users u where u.organization_id = o.id and (u.email ilike %s or u.username ilike %s)))"
        )
        params += [f"%{q}%"] * 5
    if status == "suspended":
        where.append("not o.active")
    elif status in STATUSES:
        where.append("o.billing_status = %s")
        params.append(status)
    if country in ("NG", "GB"):
        where.append("upper(coalesce(o.country,'NG')) = %s")
        params.append(country)
    if org_type in ("ngo", "sme"):
        where.append("lower(coalesce(o.org_type,'ngo')) = %s")
        params.append(org_type)
    return q, status, country, org_type, " and ".join(where), params


@ops_bp.route("/subscribers")
@ops_required
def subscribers():
    q, status, country, org_type, cond, params = _subscriber_query_parts()
    page = _page()
    orgs = store.rows(
        "select o.id::text as id, o.name, o.slug, o.active, o.is_demo, "
        "coalesce(o.country,'NG') as country, coalesce(o.org_type,'ngo') as org_type, "
        "o.billing_status, o.plan_key, o.plan_interval, o.plan_currency, "
        "o.trial_ends_at, o.current_period_end, o.created_at, o.wallet_credit_minor, "
        "(select count(*) from users u where u.organization_id = o.id and u.active) as users, "
        "(select count(*) from users u where u.organization_id = o.id and not u.email_verified) as unverified_users "
        f"from organizations o where {cond} order by o.created_at desc limit %s offset %s",
        params + [PAGE + 1, (page - 1) * PAGE],
    )
    more = len(orgs) > PAGE
    orgs = orgs[:PAGE]
    for o in orgs:
        o["state"] = access_state(SimpleNamespace(**o))
    return render_template(
        "ops/subscribers.html",
        orgs=orgs,
        q=q,
        status=status,
        country=country,
        org_type=org_type,
        statuses=STATUSES,
        page=page,
        more=more,
    )


@ops_bp.route("/subscribers/export.csv")
@ops_required
def subscribers_csv():
    _, _, _, _, cond, params = _subscriber_query_parts()
    orgs = store.rows(
        "select o.name, o.slug, o.active, o.is_demo, coalesce(o.country,'NG') as country, "
        "coalesce(o.org_type,'ngo') as org_type, o.billing_status, o.billing_email, "
        "o.plan_key, o.plan_interval, o.plan_currency, o.trial_ends_at, o.current_period_end, "
        "o.created_at, o.referral_code, o.wallet_credit_minor, "
        "(select count(*) from users u where u.organization_id = o.id and u.active) as users "
        f"from organizations o where {cond} order by o.created_at desc limit 5000",
        params,
    )
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([
        "Organisation", "Slug", "Active", "Demo", "Country", "Edition", "Billing Status",
        "Billing Email", "Plan", "Interval", "Currency", "Active Users", "Trial Ends (UTC)",
        "Period Ends (UTC)", "Referral Code", "Wallet Minor", "Created (UTC)",
    ])
    for o in orgs:
        w.writerow([
            _csv_cell(o["name"]), _csv_cell(o["slug"]), "yes" if o["active"] else "no",
            "yes" if o["is_demo"] else "no", o["country"], o["org_type"].upper(),
            o["billing_status"], _csv_cell(o["billing_email"]), o["plan_key"] or "",
            o["plan_interval"] or "", o["plan_currency"] or "", o["users"],
            o["trial_ends_at"].isoformat() if o["trial_ends_at"] else "",
            o["current_period_end"].isoformat() if o["current_period_end"] else "",
            _csv_cell(o["referral_code"]), int(o["wallet_credit_minor"] or 0),
            o["created_at"].isoformat() if o["created_at"] else "",
        ])
    _audit("export_subscribers_csv", detail=f"exported {len(orgs)} rows")
    return Response(
        buf.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=acquiral-subscribers.csv"},
    )


def _load_org_or_404(org_id):
    oid = str(org_id)
    org = store.one(
        "select id::text as id, name, slug, created_at, active, is_demo, "
        "coalesce(country,'NG') as country, coalesce(base_currency,'NGN') as base_currency, "
        "coalesce(org_type,'ngo') as org_type, billing_status, billing_email, "
        "plan_key, plan_interval, plan_currency, trial_ends_at, current_period_end, "
        "paystack_customer_code, paystack_subscription_code, "
        "paddle_customer_id, paddle_subscription_id, referral_code, wallet_credit_minor "
        "from organizations where id = %s::uuid",
        (oid,),
    )
    if not org:
        abort(404)
    return org


@ops_bp.route("/subscribers/<uuid:org_id>")
@ops_required
def subscriber(org_id):
    oid = str(org_id)
    org = _load_org_or_404(oid)
    users = store.rows(
        "select id::text as id, username, full_name, role, active, email, email_verified, "
        "terms_accepted_at, terms_version from users where organization_id = %s::uuid "
        "order by role desc, username",
        (oid,),
    )
    payments = store.rows(
        "select reference, amount_minor, currency, plan_key, plan_interval, paid_at, bonus_months "
        "from subscription_payments where organization_id = %s::uuid order by paid_at desc limit 100",
        (oid,),
    )
    org_audit = store.rows(
        "select created_at, admin_username, action, detail, ip from ops_audit_log "
        "where organization_id = %s::uuid order by id desc limit 25",
        (oid,),
    )
    org["state"] = access_state(SimpleNamespace(**org))
    _audit("view_subscriber", oid, org["name"])
    return render_template(
        "ops/subscriber.html",
        o=org,
        users=users,
        payments=payments,
        org_audit=org_audit,
        plans=plans,
        currencies=CURRENCIES,
        user_roles=USER_ROLES,
    )


def _sub_back(org_id, message, category="error"):
    flash(message, category)
    return redirect(url_for("ops.subscriber", org_id=org_id))


@ops_bp.route("/subscribers/<uuid:org_id>/extend-trial", methods=["POST"])
@ops_required
def subscriber_extend_trial(org_id):
    org = _load_org_or_404(org_id)
    if org["is_demo"]:
        return _sub_back(org_id, "The public demo workspace cannot be modified here.")
    try:
        days = int(request.form.get("days", "0"))
    except ValueError:
        days = 0
    if not 1 <= days <= 180:
        return _sub_back(org_id, "Choose a trial extension between 1 and 180 days.")
    reason = (request.form.get("reason") or "").strip()[:200]
    if not _stepup():
        return _sub_back(org_id, BAD_CODE)
    now = utcnow()
    base = org["trial_ends_at"] if (org["trial_ends_at"] and org["trial_ends_at"] > now) else now
    new_end = base + timedelta(days=days)
    new_status = "trialing" if org["billing_status"] in ("trialing", "past_due", "canceled") else org["billing_status"]
    store.execute(
        "update organizations set trial_ends_at=%s, billing_status=%s where id=%s::uuid",
        (new_end, new_status, str(org_id)),
    )
    _audit(
        "sub_extend_trial",
        str(org_id),
        f"+{days}d -> {new_end:%Y-%m-%d %H:%M} UTC (status={new_status})" + (f" | {reason}" if reason else ""),
    )
    return _sub_back(org_id, f"Trial extended by {days} days (new end: {new_end:%d %b %Y}).", "success")


@ops_bp.route("/subscribers/<uuid:org_id>/manual-activate", methods=["POST"])
@ops_required
def subscriber_manual_activate(org_id):
    """Record a manual / bank-transfer subscription payment (UK bank transfer,
    enterprise NGO invoice, etc.) and activate/extend the subscriber atomically."""
    org = _load_org_or_404(org_id)
    if org["is_demo"]:
        return _sub_back(org_id, "The public demo workspace cannot be modified here.")
    plan_key = (request.form.get("plan_key") or "").strip()
    interval = (request.form.get("interval") or "").strip()
    currency = (request.form.get("currency") or org["base_currency"] or "NGN").strip().upper()
    ref = (request.form.get("reference") or "").strip()[:95]
    amount_minor = _money_in(request.form.get("amount"))
    try:
        bonus_months = int(request.form.get("bonus_months") or "0")
    except ValueError:
        bonus_months = -1

    if plan_key not in plans.PLANS or interval not in plans.INTERVALS or currency not in CURRENCIES:
        return _sub_back(org_id, "Select a valid plan, billing interval, and currency.")
    if amount_minor is None:
        return _sub_back(org_id, "Enter the amount received as a positive number (up to 2 decimals).")
    if not ref or len(ref) < 3:
        return _sub_back(org_id, "Enter a unique bank transfer or invoice reference (at least 3 characters).")
    if not 0 <= bonus_months <= 6:
        return _sub_back(org_id, "Bonus months must be between 0 and 6.")

    existing_ref = store.one("select 1 from subscription_payments where reference=%s", (ref,))
    if existing_ref:
        return _sub_back(org_id, f"Payment reference '{ref}' has already been recorded.")
    if not _stepup():
        return _sub_back(org_id, BAD_CODE)

    now = utcnow()
    base = org["current_period_end"] if (org["current_period_end"] and org["current_period_end"] > now) else now
    period_days = (365 if interval == "annual" else 30) + (bonus_months * 30)
    new_end = base + timedelta(days=period_days)

    with store.transaction() as cur:
        cur.execute(
            "insert into subscription_payments "
            "(id, organization_id, reference, amount_minor, currency, plan_key, plan_interval, paid_at, "
            "list_minor, discount_minor, vat_minor, bonus_months, bonus_name) "
            "values (%s::uuid, %s::uuid, %s, %s, %s, %s, %s, %s, %s, 0, 0, %s, %s)",
            (
                str(uuid.uuid4()),
                str(org_id),
                ref,
                amount_minor,
                currency,
                plan_key,
                interval,
                now,
                amount_minor,
                bonus_months or None,
                "Manual Ops Activation" if bonus_months else None,
            ),
        )
        cur.execute(
            "update organizations set billing_status='active', active=true, plan_key=%s, "
            "plan_interval=%s, plan_currency=%s, current_period_end=%s where id=%s::uuid",
            (plan_key, interval, currency, new_end, str(org_id)),
        )

    _audit(
        "sub_manual_activate",
        str(org_id),
        f"{plan_key}/{interval} {plans.format_money(amount_minor, currency, minor=True)} "
        f"ref={ref} bonus=+{bonus_months}m -> ends {new_end:%Y-%m-%d}",
    )
    return _sub_back(
        org_id,
        f"Activated {plan_key.title()} ({interval}) and logged payment {ref}. Period ends {new_end:%d %b %Y}.",
        "success",
    )


@ops_bp.route("/subscribers/<uuid:org_id>/comp", methods=["POST"])
@ops_required
def subscriber_comp(org_id):
    org = _load_org_or_404(org_id)
    if org["is_demo"]:
        return _sub_back(org_id, "The public demo workspace cannot be modified here.")
    mode = (request.form.get("mode") or "grant").strip().lower()
    plan_key = (request.form.get("plan_key") or "organisation").strip()
    reason = (request.form.get("reason") or "").strip()[:200]
    if plan_key not in plans.PLANS:
        plan_key = "organisation"
    if not _stepup():
        return _sub_back(org_id, BAD_CODE)

    if mode == "revoke":
        new_status = "active" if (org["current_period_end"] and org["current_period_end"] > utcnow()) else "trialing"
        store.execute(
            "update organizations set billing_status=%s where id=%s::uuid",
            (new_status, str(org_id)),
        )
        _audit("sub_comp_revoked", str(org_id), f"status -> {new_status}" + (f" | {reason}" if reason else ""))
        return _sub_back(org_id, f"Comped access revoked (status is now {new_status}).", "success")

    store.execute(
        "update organizations set billing_status='comped', active=true, plan_key=%s where id=%s::uuid",
        (plan_key, str(org_id)),
    )
    _audit("sub_comp_granted", str(org_id), f"plan={plan_key}" + (f" | {reason}" if reason else ""))
    return _sub_back(org_id, f"Granted comped {plan_key.title()} access.", "success")


@ops_bp.route("/subscribers/<uuid:org_id>/suspend", methods=["POST"])
@ops_required
def subscriber_suspend(org_id):
    org = _load_org_or_404(org_id)
    if org["is_demo"]:
        return _sub_back(org_id, "The public demo workspace cannot be suspended here.")
    reason = (request.form.get("reason") or "").strip()[:200]
    if not _stepup():
        return _sub_back(org_id, BAD_CODE)
    new_active = not bool(org["active"])
    store.execute("update organizations set active=%s where id=%s::uuid", (new_active, str(org_id)))
    _audit(
        "sub_reactivated" if new_active else "sub_suspended",
        str(org_id),
        reason or ("Reactivated workspace" if new_active else "Suspended workspace"),
    )
    return _sub_back(
        org_id,
        "Organisation reactivated." if new_active else "Organisation suspended.",
        "success",
    )


@ops_bp.route("/subscribers/<uuid:org_id>/org-type", methods=["POST"])
@ops_required
def subscriber_org_type(org_id):
    org = _load_org_or_404(org_id)
    if org["is_demo"]:
        return _sub_back(org_id, "The public demo workspace cannot be modified here.")
    new_type = (request.form.get("org_type") or "").strip().lower()
    if new_type not in ("ngo", "sme"):
        return _sub_back(org_id, "Choose either NGO or SME.")
    if not _stepup():
        return _sub_back(org_id, BAD_CODE)
    store.execute("update organizations set org_type=%s where id=%s::uuid", (new_type, str(org_id)))
    _audit("sub_org_type", str(org_id), f"{org['org_type']} -> {new_type}")
    return _sub_back(org_id, f"Organisation edition switched to {new_type.upper()}.", "success")


@ops_bp.route("/subscribers/<uuid:org_id>/users/<uuid:uid>/action", methods=["POST"])
@ops_required
def subscriber_user_action(org_id, uid):
    org = _load_org_or_404(org_id)
    if org["is_demo"]:
        return _sub_back(org_id, "Demo workspace users cannot be modified here.")
    user = store.one(
        "select id::text as id, username, email, role, active, email_verified "
        "from users where id=%s::uuid and organization_id=%s::uuid",
        (str(uid), str(org_id)),
    )
    if not user:
        abort(404)
    action = (request.form.get("action") or "").strip().lower()
    if action not in ("verify_email", "toggle_active", "set_role"):
        abort(400)
    if not _stepup():
        return _sub_back(org_id, BAD_CODE)

    if action == "verify_email":
        store.execute("update users set email_verified=true where id=%s::uuid", (str(uid),))
        _audit("user_verify_email", str(org_id), f"Verified email for {user['username']} ({user['email'] or 'no email'})")
        return _sub_back(org_id, f"Email marked verified for {user['username']}.", "success")

    if action == "toggle_active":
        new_active = not bool(user["active"])
        store.execute("update users set active=%s where id=%s::uuid", (new_active, str(uid)))
        _audit(
            "user_activated" if new_active else "user_deactivated",
            str(org_id),
            f"{user['username']} active -> {new_active}",
        )
        return _sub_back(
            org_id,
            f"User {user['username']} {'activated' if new_active else 'deactivated'}.",
            "success",
        )

    new_role = (request.form.get("role") or "").strip().lower()
    if new_role not in USER_ROLES:
        return _sub_back(org_id, "Select a valid user role.")
    store.execute("update users set role=%s where id=%s::uuid", (new_role, str(uid)))
    _audit("user_role_changed", str(org_id), f"{user['username']}: {user['role']} -> {new_role}")
    return _sub_back(org_id, f"Updated role for {user['username']} to {new_role}.", "success")


# ---------------------------------------------------------------------------
# Payments Ledger & CSV Export
# ---------------------------------------------------------------------------

def _payments_query_parts():
    currency = request.args.get("currency", "").strip().upper()
    month = request.args.get("month", "").strip()
    plan_key = request.args.get("plan_key", "").strip().lower()
    where, params = ["true"], []
    if currency in CURRENCIES:
        where.append("p.currency = %s")
        params.append(currency)
    if re.fullmatch(r"\d{4}-\d{2}", month):
        where.append("to_char(p.paid_at, 'YYYY-MM') = %s")
        params.append(month)
    if plan_key in plans.PLANS:
        where.append("p.plan_key = %s")
        params.append(plan_key)
    return currency, month, plan_key, " and ".join(where), params


@ops_bp.route("/payments")
@ops_required
def payments():
    currency, month, plan_key, cond, params = _payments_query_parts()
    page = _page()
    totals = store.rows(
        f"select p.currency, count(*) as n, sum(p.amount_minor) as total from subscription_payments p "
        f"where {cond} group by p.currency order by p.currency",
        params,
    )
    items = store.rows(
        "select p.reference, p.amount_minor, p.currency, p.plan_key, p.plan_interval, p.paid_at, p.bonus_months, "
        "o.id::text as org_id, o.name from subscription_payments p join organizations o "
        f"on o.id = p.organization_id where {cond} order by p.paid_at desc limit %s offset %s",
        params + [PAGE + 1, (page - 1) * PAGE],
    )
    more = len(items) > PAGE
    return render_template(
        "ops/payments.html",
        totals=totals,
        items=items[:PAGE],
        currency=currency,
        month=month,
        plan_key=plan_key,
        currencies=CURRENCIES,
        plans=plans,
        page=page,
        more=more,
    )


@ops_bp.route("/payments/export.csv")
@ops_required
def payments_csv():
    _, _, _, cond, params = _payments_query_parts()
    items = store.rows(
        "select p.paid_at, o.name, p.plan_key, p.plan_interval, p.currency, p.amount_minor, p.reference, p.bonus_months "
        "from subscription_payments p join organizations o on o.id = p.organization_id "
        f"where {cond} order by p.paid_at desc limit 5000",
        params,
    )
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Paid At (UTC)", "Organisation", "Plan", "Interval", "Currency", "Amount", "Reference", "Bonus Months"])
    for p in items:
        w.writerow([
            p["paid_at"].isoformat() if p["paid_at"] else "",
            _csv_cell(p["name"]),
            p["plan_key"] or "",
            p["plan_interval"] or "",
            p["currency"] or "",
            f"{int(p['amount_minor'] or 0) / 100:.2f}",
            _csv_cell(p["reference"]),
            p["bonus_months"] or 0,
        ])
    _audit("export_payments_csv", detail=f"exported {len(items)} rows")
    return Response(
        buf.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=acquiral-payments.csv"},
    )


# ---------------------------------------------------------------------------
# Pricing, VAT, Campaigns & Bonus Months
# ---------------------------------------------------------------------------

def _money_in(text):
    """'55,000' or '46.20' -> minor units, or None if unusable."""
    try:
        d = Decimal((text or "").replace(",", "").strip())
    except InvalidOperation:
        return None
    if not d.is_finite() or d <= 0 or d > Decimal("100000000") or d != d.quantize(Decimal("0.01")):
        return None
    return int(d * 100)


def _percent_in(text, maximum):
    """'15' or '12.5' -> basis points (1500, 1250), or None."""
    try:
        d = Decimal((text or "").replace("%", "").strip())
    except InvalidOperation:
        return None
    if not d.is_finite() or d < 0 or d > Decimal(maximum) or d != d.quantize(Decimal("0.01")):
        return None
    return int(d * 100)


def _wat_in(text):
    """'2026-11-27T09:00' typed in WAT -> naive UTC, or None."""
    try:
        return datetime.strptime((text or "").strip(), "%Y-%m-%dT%H:%M") - WAT
    except ValueError:
        return None


def _back(message, category="error", tab=None):
    flash(message, category)
    if tab:
        return redirect(url_for("ops.pricing", tab=tab))
    return redirect(url_for("ops.pricing"))


@ops_bp.route("/pricing")
@ops_required
def pricing():
    now = utcnow()
    active_tab = request.args.get("tab", "plans").strip().lower()
    if active_tab not in ("plans", "taxes", "campaigns", "bonuses", "history"):
        active_tab = "plans"
    prices = store.rows(
        "select plan_key, interval, currency, amount_minor, discount_bp, updated_at, updated_by "
        "from price_list order by plan_key, currency, interval"
    )
    taxes = store.rows(
        "select currency, vat_bp, enabled, sellable, updated_at, updated_by from tax_settings order by currency"
    )
    camps = store.rows(
        "select id::text as id, name, discount_bp, stacks, plan_key, interval, currency, "
        "starts_at, ends_at, active from campaigns order by ends_at desc limit 50"
    )
    vat = {t["currency"]: (int(t["vat_bp"]) if t["enabled"] else 0) for t in taxes}
    rows = []
    for p in prices:
        standing = int(p["discount_bp"])
        camp = quotes.pick_campaign(camps, p["plan_key"], p["interval"], p["currency"], standing, now)
        q = quotes.build_quote(
            p["plan_key"],
            p["interval"],
            p["currency"],
            int(p["amount_minor"]),
            standing,
            camp,
            vat.get(p["currency"], 0),
        )
        rows.append({**p, "q": q, "plan_name": plans.PLANS.get(p["plan_key"], {}).get("name", p["plan_key"])})
    for c in camps:
        c["status"] = (
            "off" if not c["active"]
            else "scheduled" if c["starts_at"] > now
            else "running" if c["ends_at"] > now
            else "ended"
        )
    bonuses = store.rows(
        "select id::text as id, name, bonus_months, plan_key, interval, currency, starts_at, ends_at, "
        "active from bonuses order by ends_at desc limit 50"
    )
    for b in bonuses:
        b["status"] = (
            "off" if not b["active"]
            else "scheduled" if b["starts_at"] > now
            else "running" if b["ends_at"] > now
            else "ended"
        )
    history = store.rows(
        "select created_at, admin_username, action, detail from ops_audit_log "
        "where action like 'pricing_%' or action like 'campaign_%' or action like 'bonus_%' "
        "order by id desc limit 40"
    )
    return render_template(
        "ops/pricing.html",
        rows=rows,
        taxes=taxes,
        camps=camps,
        history=history,
        vat_pct={k: v / 100 for k, v in vat.items()},
        plans=plans,
        bonuses=bonuses,
        active_tab=active_tab,
    )


@ops_bp.route("/pricing/price", methods=["POST"])
@ops_required
def pricing_price():
    plan_key, interval, currency = (request.form.get(k, "") for k in ("plan_key", "interval", "currency"))
    if plan_key not in plans.PLANS or interval not in plans.INTERVALS or currency not in plans.CURRENCIES:
        abort(400)
    minor = _money_in(request.form.get("amount"))
    disc = _percent_in(request.form.get("discount"), 90)
    if minor is None or disc is None:
        return _back("Enter the price as a number (up to two decimals) and a discount between 0 and 90.", tab="plans")
    old = store.one(
        "select amount_minor, discount_bp from price_list where plan_key=%s and interval=%s and currency=%s",
        (plan_key, interval, currency),
    )
    if old is None:
        abort(404)
    big = abs(minor - old["amount_minor"]) * 100 > old["amount_minor"] * 30
    if (big or disc > 5000) and not request.form.get("confirm_large"):
        return _back(
            "That is a large change (price moves over 30%, or discount above 50%). Tick the confirmation box if you mean it.",
            tab="plans",
        )
    if not _stepup():
        return _back(BAD_CODE, tab="plans")
    store.execute(
        "update price_list set amount_minor=%s, discount_bp=%s, updated_at=%s, updated_by=%s "
        "where plan_key=%s and interval=%s and currency=%s",
        (minor, disc, utcnow(), g.ops["username"], plan_key, interval, currency),
    )
    _audit(
        "pricing_price",
        detail=(
            f"{plan_key} {interval} {currency}: list {old['amount_minor'] / 100:,.2f} -> "
            f"{minor / 100:,.2f}, discount {old['discount_bp'] / 100:g}% -> {disc / 100:g}%"
        ),
    )
    return _back(f"Saved: {plan_key} {interval} {currency}. New subscriptions use it from now on.", "success", tab="plans")


@ops_bp.route("/pricing/vat", methods=["POST"])
@ops_required
def pricing_vat():
    currency = request.form.get("currency", "")
    if currency not in plans.CURRENCIES:
        abort(400)
    bp = _percent_in(request.form.get("rate"), 30)
    if bp is None:
        return _back("Enter a VAT rate between 0 and 30.", tab="taxes")
    enabled = bool(request.form.get("enabled"))
    old = store.one("select vat_bp, enabled from tax_settings where currency=%s", (currency,))
    if old is None:
        abort(404)
    if not _stepup():
        return _back(BAD_CODE, tab="taxes")
    store.execute(
        "update tax_settings set vat_bp=%s, enabled=%s, updated_at=%s, updated_by=%s where currency=%s",
        (bp, enabled, utcnow(), g.ops["username"], currency),
    )
    _audit(
        "pricing_vat",
        detail=(
            f"{currency}: {old['vat_bp'] / 100:g}% {'on' if old['enabled'] else 'off'} -> "
            f"{bp / 100:g}% {'on' if enabled else 'off'}"
        ),
    )
    return _back(f"Saved VAT for {currency}. Existing subscribers keep their current amount.", "success", tab="taxes")


@ops_bp.route("/pricing/currency", methods=["POST"])
@ops_required
def pricing_currency():
    currency = request.form.get("currency", "")
    if currency not in plans.CURRENCIES:
        abort(400)
    sellable = bool(request.form.get("sellable"))
    if store.one("select sellable from tax_settings where currency=%s", (currency,)) is None:
        abort(404)
    if not sellable and not store.one(
        "select count(*) as n from tax_settings where sellable and currency <> %s", (currency,)
    )["n"]:
        return _back("At least one currency must stay available.", tab="taxes")
    if not _stepup():
        return _back(BAD_CODE, tab="taxes")
    store.execute(
        "update tax_settings set sellable=%s, updated_at=%s, updated_by=%s where currency=%s",
        (sellable, utcnow(), g.ops["username"], currency),
    )
    _audit("pricing_currency", detail=f"{currency}: {'on sale' if sellable else 'hidden'}")
    return _back(f"{currency} is now {'on sale' if sellable else 'hidden from customers'}.", "success", tab="taxes")


@ops_bp.route("/pricing/campaigns", methods=["POST"])
@ops_required
def campaign_create():
    name = request.form.get("name", "").strip()
    bp = _percent_in(request.form.get("percent"), 90)
    plan_key = request.form.get("plan_key", "") or None
    interval = request.form.get("interval", "") or None
    currency = request.form.get("currency", "") or None
    starts, ends = _wat_in(request.form.get("starts")), _wat_in(request.form.get("ends"))
    now = utcnow()
    if not 3 <= len(name) <= 120 or bp is None or bp < 100:
        return _back("Give the campaign a name and a discount between 1 and 90 percent.", tab="campaigns")
    if (
        (plan_key and plan_key not in plans.PLANS)
        or (interval and interval not in plans.INTERVALS)
        or (currency and currency not in plans.CURRENCIES)
    ):
        abort(400)
    if starts is None or ends is None or ends <= starts or ends <= now or ends - starts > timedelta(days=90):
        return _back("Check the dates: it must end after it starts and in the future, and last at most 90 days.", tab="campaigns")
    if bp > 5000 and not request.form.get("confirm_large"):
        return _back("A discount above 50% needs the confirmation box ticked.", tab="campaigns")
    if not _stepup():
        return _back(BAD_CODE, tab="campaigns")
    stacks = bool(request.form.get("stacks"))
    store.execute(
        "insert into campaigns (name, discount_bp, stacks, plan_key, interval, currency, starts_at, ends_at, "
        "active, created_by) values (%s,%s,%s,%s,%s,%s,%s,%s,true,%s)",
        (name, bp, stacks, plan_key, interval, currency, starts, ends, g.ops["username"]),
    )
    _audit(
        "campaign_create",
        detail=(
            f"{name}: {bp / 100:g}% {'stacking' if stacks else 'replaces standing discount'}, "
            f"{plan_key or 'all plans'}/{interval or 'all periods'}/{currency or 'all currencies'}, "
            f"{starts:%Y-%m-%d %H:%M} to {ends:%Y-%m-%d %H:%M} UTC"
        ),
    )
    return _back(f"Campaign '{name}' created.", "success", tab="campaigns")


@ops_bp.route("/pricing/campaigns/<uuid:cid>/toggle", methods=["POST"])
@ops_required
def campaign_toggle(cid):
    row = store.one("select name, active from campaigns where id=%s::uuid", (str(cid),))
    if row is None:
        abort(404)
    if not _stepup():
        return _back(BAD_CODE, tab="campaigns")
    new = not row["active"]
    store.execute("update campaigns set active=%s where id=%s::uuid", (new, str(cid)))
    _audit("campaign_toggle", detail=f"{row['name']}: {'on' if new else 'off'}")
    return _back(f"Campaign '{row['name']}' is now {'on' if new else 'off'}.", "success", tab="campaigns")


@ops_bp.route("/pricing/bonuses", methods=["POST"])
@ops_required
def bonus_create():
    name = request.form.get("name", "").strip()
    try:
        months = int(request.form.get("months", ""))
    except ValueError:
        months = 0
    plan_key = request.form.get("plan_key", "") or None
    interval = request.form.get("interval", "") or None
    currency = request.form.get("currency", "") or None
    starts, ends = _wat_in(request.form.get("starts")), _wat_in(request.form.get("ends"))
    now = utcnow()
    if not 3 <= len(name) <= 120 or not 1 <= months <= 12:
        return _back("Give the bonus a name and a number of free months between 1 and 12.", tab="bonuses")
    if (
        (plan_key and plan_key not in plans.PLANS)
        or (interval and interval not in plans.INTERVALS)
        or (currency and currency not in plans.CURRENCIES)
    ):
        abort(400)
    if starts is None or ends is None or ends <= starts or ends <= now or ends - starts > timedelta(days=120):
        return _back("Check the dates: it must end after it starts and in the future, and last at most 120 days.", tab="bonuses")
    if months > 6 and not request.form.get("confirm_large"):
        return _back("More than 6 free months needs the confirmation box ticked.", tab="bonuses")
    if not _stepup():
        return _back(BAD_CODE, tab="bonuses")
    store.execute(
        "insert into bonuses (name, bonus_months, plan_key, interval, currency, starts_at, ends_at, active, created_by) "
        "values (%s,%s,%s,%s,%s,%s,%s,true,%s)",
        (name, months, plan_key, interval, currency, starts, ends, g.ops["username"]),
    )
    _audit(
        "bonus_create",
        detail=(
            f"{name}: +{months} months, {plan_key or 'all plans'}/{interval or 'all periods'}/"
            f"{currency or 'all currencies'}, {starts:%Y-%m-%d %H:%M} to {ends:%Y-%m-%d %H:%M} UTC"
        ),
    )
    return _back(f"Bonus '{name}' created.", "success", tab="bonuses")


@ops_bp.route("/pricing/bonuses/<uuid:bid>/toggle", methods=["POST"])
@ops_required
def bonus_toggle(bid):
    row = store.one("select name, active from bonuses where id=%s::uuid", (str(bid),))
    if row is None:
        abort(404)
    if not _stepup():
        return _back(BAD_CODE, tab="bonuses")
    new = not row["active"]
    store.execute("update bonuses set active=%s where id=%s::uuid", (new, str(bid)))
    _audit("bonus_toggle", detail=f"{row['name']}: {'on' if new else 'off'}")
    return _back(f"Bonus '{row['name']}' is now {'on' if new else 'off'}.", "success", tab="bonuses")


# ---------------------------------------------------------------------------
# Refer & Earn Payout Approvals (with mandatory Step-Up 2FA)
# ---------------------------------------------------------------------------

@ops_bp.route("/referrals")
@ops_required
def referrals():
    payouts = store.rows(
        "select p.id::text as id, p.organization_id::text as organization_id, o.name as org_name, "
        "p.amount_minor, p.currency, p.bank_name, p.account_name, p.account_number, p.routing_or_sort_code, "
        "p.status, p.payout_reference, p.admin_notes, p.processed_by, p.processed_at, p.created_at "
        "from referral_payout_requests p "
        "join organizations o on o.id = p.organization_id "
        "order by case when p.status='pending' then 0 else 1 end, p.created_at desc limit 100"
    )
    refs = store.rows(
        "select r.id::text as id, ro.name as referrer_name, no.name as referred_name, r.referral_code_used, "
        "r.status, r.signup_bonus_minor, r.signup_bonus_currency, r.conversion_commission_minor, "
        "r.conversion_commission_currency, r.created_at, r.converted_at "
        "from referrals r "
        "join organizations ro on ro.id = r.referrer_org_id "
        "join organizations no on no.id = r.referred_org_id "
        "order by r.created_at desc limit 100"
    )
    stats = store.one(
        "select count(*) as total_refs, "
        "count(*) filter (where status in ('qualified','converted')) as qualified_refs, "
        "count(*) filter (where status='converted') as converted_refs "
        "from referrals"
    ) or {"total_refs": 0, "qualified_refs": 0, "converted_refs": 0}
    pending_count = sum(1 for p in payouts if p["status"] == "pending")
    return render_template(
        "ops/referrals.html",
        payouts=payouts,
        refs=refs,
        stats=stats,
        pending_count=pending_count,
    )


@ops_bp.route("/referrals/payouts/<uuid:pid>/approve", methods=["POST"])
@ops_required
def referral_payout_approve(pid):
    row = store.one(
        "select id::text as id, organization_id::text as organization_id, amount_minor, currency, status "
        "from referral_payout_requests where id=%s::uuid",
        (str(pid),),
    )
    if row is None:
        abort(404)
    if row["status"] != "pending":
        flash("That payout request has already been processed.", "warning")
        return redirect(url_for("ops.referrals"))
    payout_ref = (request.form.get("payout_reference") or "").strip()[:120]
    notes = (request.form.get("admin_notes") or "").strip()[:255] or None
    if not payout_ref:
        flash("Enter a bank transfer / payout reference before marking paid.", "error")
        return redirect(url_for("ops.referrals"))
    if not _stepup():
        flash(BAD_CODE, "error")
        return redirect(url_for("ops.referrals"))
    store.execute(
        "update referral_payout_requests set status='paid', payout_reference=%s, admin_notes=%s, "
        "processed_by=%s, processed_at=%s where id=%s::uuid and status='pending'",
        (payout_ref, notes, g.ops["username"], utcnow(), str(pid)),
    )
    _audit(
        "referral_payout_paid",
        org_id=row["organization_id"],
        detail=f"Paid {plans.format_money(row['amount_minor'], row['currency'], minor=True)} (ref: {payout_ref})",
    )
    flash("Payout marked as paid.", "success")
    return redirect(url_for("ops.referrals"))


@ops_bp.route("/referrals/payouts/<uuid:pid>/reject", methods=["POST"])
@ops_required
def referral_payout_reject(pid):
    row = store.one(
        "select id::text as id, organization_id::text as organization_id, amount_minor, currency, status "
        "from referral_payout_requests where id=%s::uuid",
        (str(pid),),
    )
    if row is None:
        abort(404)
    if row["status"] != "pending":
        flash("That payout request has already been processed.", "warning")
        return redirect(url_for("ops.referrals"))
    if not _stepup():
        flash(BAD_CODE, "error")
        return redirect(url_for("ops.referrals"))
    notes = (request.form.get("admin_notes") or "Declined by Ops — refunded to Acquiral Credits Wallet").strip()[:255]
    with store.transaction() as cur:
        cur.execute(
            "update referral_payout_requests set status='rejected', admin_notes=%s, "
            "processed_by=%s, processed_at=%s where id=%s::uuid and status='pending'",
            (notes, g.ops["username"], utcnow(), str(pid)),
        )
        if cur.rowcount == 1:
            cur.execute(
                "update organizations set wallet_credit_minor = wallet_credit_minor + %s where id=%s::uuid",
                (int(row["amount_minor"]), row["organization_id"]),
            )
            cur.execute(
                "insert into wallet_credit_transactions "
                "(id, organization_id, entry_type, amount_minor, currency, description, reference_key) "
                "values (%s::uuid, %s::uuid, 'payout_refunded', %s, %s, %s, %s) on conflict (reference_key) do nothing",
                (
                    str(uuid.uuid4()),
                    row["organization_id"],
                    int(row["amount_minor"]),
                    row["currency"],
                    f"Payout request refunded: {notes}"[:255],
                    f"payout_refund:{pid}",
                ),
            )
    _audit(
        "referral_payout_rejected",
        org_id=row["organization_id"],
        detail=f"Rejected & refunded {plans.format_money(row['amount_minor'], row['currency'], minor=True)} ({notes})",
    )
    flash("Payout request rejected and credits refunded to the organisation's wallet.", "success")
    return redirect(url_for("ops.referrals"))


# ---------------------------------------------------------------------------
# Filterable Audit & Security Log + CSV Export
# ---------------------------------------------------------------------------

def _audit_query_parts():
    category = request.args.get("category", "").strip().lower()
    admin = request.args.get("admin", "").strip()
    q = request.args.get("q", "").strip()
    where, params = ["true"], []
    if category == "security":
        where.append("a.action in ('login','logout','login_failed','login_blocked','2fa_failed','stepup_failed','ops_password_changed')")
    elif category == "subscribers":
        where.append("(a.action like 'sub_%' or a.action like 'user_%' or a.action='view_subscriber')")
    elif category == "pricing":
        where.append("(a.action like 'pricing_%' or a.action like 'campaign_%' or a.action like 'bonus_%')")
    elif category == "payouts":
        where.append("a.action like 'referral_payout_%'")
    if admin:
        where.append("lower(coalesce(a.admin_username,'')) = lower(%s)")
        params.append(admin)
    if q:
        where.append("(coalesce(a.detail,'') ilike %s or a.action ilike %s or coalesce(a.ip,'') ilike %s)")
        params += [f"%{q}%"] * 3
    return category, admin, q, " and ".join(where), params


@ops_bp.route("/audit")
@ops_required
def audit():
    category, admin, q, cond, params = _audit_query_parts()
    page = _page()
    per_page = 100
    entries = store.rows(
        "select a.created_at, a.admin_username, a.action, a.organization_id::text as org_id, "
        "o.name as org_name, a.detail, a.ip "
        "from ops_audit_log a left join organizations o on o.id = a.organization_id "
        f"where {cond} order by a.id desc limit %s offset %s",
        params + [per_page + 1, (page - 1) * per_page],
    )
    more = len(entries) > per_page
    admins = store.rows("select username from ops_admins order by username")
    return render_template(
        "ops/audit.html",
        entries=entries[:per_page],
        category=category,
        admin=admin,
        q=q,
        admins=admins,
        page=page,
        more=more,
    )


@ops_bp.route("/audit/export.csv")
@ops_required
def audit_csv():
    _, _, _, cond, params = _audit_query_parts()
    entries = store.rows(
        "select a.created_at, a.admin_username, a.action, a.organization_id::text as org_id, "
        "o.name as org_name, a.detail, a.ip "
        "from ops_audit_log a left join organizations o on o.id = a.organization_id "
        f"where {cond} order by a.id desc limit 5000",
        params,
    )
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["When (UTC)", "Admin", "Action", "Organisation", "Org ID", "Detail", "IP"])
    for e in entries:
        w.writerow([
            e["created_at"].isoformat() if e["created_at"] else "",
            _csv_cell(e["admin_username"]),
            _csv_cell(e["action"]),
            _csv_cell(e["org_name"]),
            e["org_id"] or "",
            _csv_cell(e["detail"]),
            _csv_cell(e["ip"]),
        ])
    _audit("export_audit_csv", detail=f"exported {len(entries)} rows")
    return Response(
        buf.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=acquiral-ops-audit.csv"},
    )


# ---------------------------------------------------------------------------
# System Health, Security Center & Ops Password Rotation
# ---------------------------------------------------------------------------

@ops_bp.route("/security")
@ops_required
def security():
    admins = store.rows(
        "select id::text as id, username, active, failed_attempts, locked_until, last_login_at, created_at "
        "from ops_admins order by username"
    )
    sec_events = store.rows(
        "select created_at, admin_username, action, detail, ip from ops_audit_log "
        "where action in ('login','logout','login_failed','login_blocked','2fa_failed','stepup_failed','ops_password_changed') "
        "order by id desc limit 30"
    )
    return render_template(
        "ops/security.html",
        system=_system_status(),
        admins=admins,
        sec_events=sec_events,
    )


@ops_bp.route("/security/password", methods=["POST"])
@ops_required
def change_password():
    current_pw = request.form.get("current_password", "")
    new_pw = request.form.get("new_password", "")
    confirm_pw = request.form.get("confirm_password", "")

    if len(new_pw) < 12 or not any(c.isalpha() for c in new_pw) or not any(c.isdigit() for c in new_pw):
        flash("New Ops password must be at least 12 characters and include both letters and numbers.", "error")
        return redirect(url_for("ops.security"))
    if new_pw != confirm_pw:
        flash("New password and confirmation do not match.", "error")
        return redirect(url_for("ops.security"))

    admin = store.one("select id::text as id, password_hash from ops_admins where id=%s::uuid", (g.ops["id"],))
    if not admin or not check_password_hash(admin["password_hash"], current_pw):
        _audit("ops_password_failed", detail="wrong current password")
        flash("Current password is incorrect.", "error")
        return redirect(url_for("ops.security"))

    if not _stepup():
        flash(BAD_CODE, "error")
        return redirect(url_for("ops.security"))

    store.execute(
        "update ops_admins set password_hash=%s where id=%s::uuid",
        (generate_password_hash(new_pw), g.ops["id"]),
    )
    _audit("ops_password_changed", detail="self-service password rotation")
    flash("Your Ops password has been updated.", "success")
    return redirect(url_for("ops.security"))
