import uuid
import hashlib
import json
import os
import time
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import timedelta
import re

from flask import current_app
from itsdangerous import BadSignature, URLSafeTimedSerializer
from markupsafe import escape
from app.blueprints.legal.routes import TERMS_VERSION

from app import mailer
from flask import Blueprint, render_template, request, redirect, url_for, flash, session
from flask_login import login_user, logout_user, login_required, current_user

from app.extensions import db
from app.decorators import admin_required
from app.models.tenant import Organization, User, USER_ROLES, JURISDICTIONS, ORG_TYPES
from app.models.accounting import seed_default_accounts
from app.models.audit import record_audit
from app.billing import plans
from app.billing.access import utcnow, user_limit

auth_bp = Blueprint("auth", __name__)

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
VERIFY_MAX_AGE = 24 * 3600
RESEND_COOLDOWN = timedelta(seconds=60)

# Common disposable/throwaway email domains blocked on public signup to curb spam
DISPOSABLE_EMAIL_DOMAINS = {
    "mailinator.com", "guerrillamail.com", "guerrillamail.org", "sharklasers.com",
    "tempmail.com", "temp-mail.org", "10minutemail.com", "yopmail.com",
    "throwaway.email", "trashmail.com", "dispostable.com", "getnada.com",
    "maildrop.cc", "fakeinbox.com", "mintemail.com", "mohmal.com",
}

# Lightweight in-memory sliding-window rate limiter keyed by (bucket, ip)
_RATE_BUCKETS = defaultdict(list)


def _client_ip():
    fwd = request.headers.get("X-Forwarded-For", "")
    if fwd:
        return fwd.split(",")[0].strip()
    return request.remote_addr or "unknown"


def _rate_limited(bucket, max_hits, window_seconds, record_hit=True):
    if current_app.config.get("TESTING"):
        return False
    key = (bucket, _client_ip())
    now = time.monotonic()
    cutoff = now - window_seconds
    recent = [t for t in _RATE_BUCKETS[key] if t > cutoff]
    if len(recent) >= max_hits:
        _RATE_BUCKETS[key] = recent
        return True
    if record_hit:
        recent.append(now)
    _RATE_BUCKETS[key] = recent
    return False


def _password_error(password):
    if not password or len(password) < 8:
        return "Password must be at least 8 characters long and include both letters and numbers."
    if not any(c.isalpha() for c in password) or not any(c.isdigit() for c in password):
        return "Password must include at least one letter and one number."
    return None


def _turnstile_site_key():
    return (os.environ.get("TURNSTILE_SITE_KEY") or "").strip() or None


def _verify_turnstile(token):
    secret = (os.environ.get("TURNSTILE_SECRET_KEY") or "").strip()
    if not secret or current_app.config.get("TESTING"):
        return True
    if not token:
        return False
    data = urllib.parse.urlencode({
        "secret": secret,
        "response": token,
        "remoteip": _client_ip(),
    }).encode()
    try:
        req = urllib.request.Request("https://challenges.cloudflare.com/turnstile/v0/siteverify", data=data, method="POST")
        with urllib.request.urlopen(req, timeout=10) as resp:
            body = json.loads(resp.read().decode())
            return bool(body.get("success"))
    except Exception:
        return False

VERIFY_EXEMPT = {"auth.verify_pending", "auth.verify_email", "auth.resend_verification",
                 "auth.change_email", "auth.logout", "static", "landing", "billing.pricing",
                 "billing.solution_detail", "assistant.chat", "referrals.public_landing",
                 "referrals.referral_redirect", "try_demo", "demo_pending", "demo_resend", "demo_confirm",
                 "pwa_manifest", "pwa_sw", "pwa_offline",
                 "legal.terms", "legal.privacy", "legal.dpa", "legal.sla"}


def _serializer():
    return URLSafeTimedSerializer(current_app.config["SECRET_KEY"], salt="email-verify")


def _send_verification(user):
    """The token carries the email address, so changing the address
    invalidates any link already sent."""
    token = _serializer().dumps({"uid": str(user.id), "email": user.email})
    link = url_for("auth.verify_email", token=token, _external=True)
    name = user.full_name or user.username
    text = (f"Hello {name},\n\nConfirm your email address to open your Acquiral workspace:\n\n{link}\n\n"
            "The link works for 24 hours. If you didn't sign up, you can ignore this email.\n\nAcquiral")
    html = (f"<p>Hello {escape(name)},</p><p>Confirm your email address to open your Acquiral workspace:</p>"
            f'<p><a href="{link}">Confirm my email</a></p>'
            "<p>The link works for 24 hours. If you didn't sign up, you can ignore this email.</p><p>Acquiral</p>")
    ok = mailer.send_email(user.email, "Confirm your email for Acquiral", text, html)
    if ok:
        user.verification_sent_at = utcnow()
        db.session.commit()
    return ok


@auth_bp.before_app_request
def require_verified_email():
    """Unverified users can only see the verification pages."""
    if not current_user.is_authenticated or current_user.email_verified:
        return None
    if (request.endpoint or "") in VERIFY_EXEMPT:
        return None
    return redirect(url_for("auth.verify_pending"))
def _unique_slug(base):
    slug = base
    n = 1
    while Organization.query.filter_by(slug=slug).first():
        n += 1
        slug = f"{base}-{n}"
    return slug


@auth_bp.route("/signup", methods=["GET", "POST"])
def signup():
    """Creates a brand-new tenant (Organization) plus its first admin
    User, then seeds that tenant's chart of accounts. This is the one
    place in the app that runs BEFORE any tenant context exists — there
    is nothing to scope to yet, since we're creating the tenant itself."""
    if current_user.is_authenticated:
        return redirect(url_for("accounting.dashboard"))

    if request.method == "POST":
        org_name = request.form["org_name"].strip()
        country = (request.form.get("country") or "NG").strip().upper()
        if country not in JURISDICTIONS:
            country = "NG"
        org_type = (request.form.get("org_type") or "ngo").strip().lower()
        if org_type not in ORG_TYPES:
            org_type = "ngo"
        jurisdiction = JURISDICTIONS[country]
        username = request.form["username"].strip()
        full_name = request.form["full_name"].strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form["password"]

        def _render_signup_err(msg):
            flash(msg, "error")
            return render_template(
                "auth/signup.html",
                jurisdictions=JURISDICTIONS,
                org_types=ORG_TYPES,
                selected_country=country,
                selected_org_type=org_type,
                turnstile_site_key=_turnstile_site_key(),
                form_ts=int(time.time()),
            )

        # Anti-spam & bot defenses: honeypot, submission timing, per-IP rate limit, Turnstile
        if (request.form.get("website") or "").strip():
            return _render_signup_err("Unable to complete signup. Please try again.")
        if not current_app.config.get("TESTING"):
            try:
                started = int(request.form.get("form_ts") or 0)
                if started and (time.time() - started) < 2:
                    return _render_signup_err("Please take a moment to review the form and submit again.")
            except ValueError:
                pass
        if _rate_limited("signup", max_hits=5, window_seconds=3600):
            return _render_signup_err("Too many signup attempts from this network. Please wait an hour and try again.")
        if not _verify_turnstile(request.form.get("cf-turnstile-response", "")):
            return _render_signup_err("Please complete the human verification check and try again.")

        if not org_name or not username:
            return _render_signup_err("Organisation name and username are required.")
        pw_err = _password_error(password)
        if pw_err:
            return _render_signup_err(pw_err)
        if not EMAIL_RE.match(email):
            return _render_signup_err("Enter a valid email address.")
        email_domain = email.rsplit("@", 1)[-1].lower()
        if email_domain in DISPOSABLE_EMAIL_DOMAINS:
            return _render_signup_err("Please use a permanent organisation or personal email address (disposable addresses are not accepted).")
        if not request.form.get("accept_terms"):
            return _render_signup_err("Please accept the Terms, Privacy Policy and Data Processing Addendum to continue.")

        base_slug = "".join(c.lower() if c.isalnum() else "-" for c in org_name).strip("-") or "org"
        slug = _unique_slug(base_slug)

        org = Organization(
            name=org_name,
            slug=slug,
            country=country,
            base_currency=jurisdiction["currency"],
            org_type=org_type,
            billing_status="trialing",
            trial_ends_at=utcnow() + timedelta(days=plans.TRIAL_DAYS),
        )
        db.session.add(org)
        db.session.commit()  # need org.id before we can create the tenant-scoped user

        user = User(organization_id=org.id, username=username, full_name=full_name, role="admin",
                    email=email, email_verified=not mailer.mail_enabled(), terms_accepted_at=utcnow(), terms_version=TERMS_VERSION,)
        user.set_password(password)
        db.session.add(user)
        db.session.commit()

        from app.referrals import service as ref_service
        ref_code = (request.form.get("referral_code") or session.pop("pending_referral_code", None) or "").strip()
        if ref_code:
            ref_service.record_referral_on_signup(org, user, ref_code)

        from app import set_tenant
        set_tenant(org.id)
        seed_default_accounts(org.id, country=country, org_type=org_type)
        set_tenant(org.id)
        record_audit(
            "Auth", "signup",
            entity_type="Organization", entity_id=org.id, entity_label=org.name,
            details=f"Created {org.org_type_label} workspace ({jurisdiction['name']}, {jurisdiction['currency']}).",
            org_id=org.id, user=user, commit=True,
        )

        login_user(user)
        if not user.email_verified:
            if _send_verification(user):
                flash(f"We sent a confirmation link to {email}.", "success")
            else:
                flash("We couldn't send the confirmation email. Use Resend below.", "error")
            return redirect(url_for("auth.verify_pending"))
        session["mivon_welcome_pending"] = True
        flash(f"Welcome to Acquiral, {org_name}! Your {jurisdiction['name']} {org.org_type_short} ({jurisdiction['currency']}) workspace is ready.", "success")
        return redirect(url_for("accounting.dashboard"))

    from app.referrals import service as ref_service
    raw_ref = (request.args.get("ref") or session.get("pending_referral_code") or "").strip().upper()
    referrer_org = ref_service.resolve_referrer_by_code(raw_ref) if raw_ref else None
    if referrer_org:
        session["pending_referral_code"] = referrer_org.referral_code
    else:
        raw_ref = ""

    default_country = (request.args.get("country") or "NG").strip().upper()
    if default_country not in JURISDICTIONS:
        default_country = "NG"
    default_org_type = (request.args.get("org_type") or "ngo").strip().lower()
    if default_org_type not in ORG_TYPES:
        default_org_type = "ngo"
    return render_template(
        "auth/signup.html",
        jurisdictions=JURISDICTIONS,
        org_types=ORG_TYPES,
        selected_country=default_country,
        selected_org_type=default_org_type,
        turnstile_site_key=_turnstile_site_key(),
        form_ts=int(time.time()),
        referral_code=referrer_org.referral_code if referrer_org else "",
        referrer_name=referrer_org.name if referrer_org else "",
        welcome_gift_ng=ref_service.reward_summary("NGN")["welcome_credit_fmt"],
        welcome_gift_gb=ref_service.reward_summary("GBP")["welcome_credit_fmt"],
        welcome_gift_us=ref_service.reward_summary("USD")["welcome_credit_fmt"],
    )

@auth_bp.route("/verify-email-pending")
@login_required
def verify_pending():
    if current_user.email_verified:
        return redirect(url_for("accounting.dashboard"))
    return render_template("auth/verify_pending.html", email=current_user.email)


@auth_bp.route("/verify-email/<token>")
def verify_email(token):
    try:
        data = _serializer().loads(token, max_age=VERIFY_MAX_AGE)
        uid, email = uuid.UUID(data["uid"]), data["email"]
    except (BadSignature, KeyError, ValueError, TypeError):
        flash("That confirmation link is invalid or has expired. Log in to request a new one.", "error")
        return redirect(url_for("auth.verify_pending" if current_user.is_authenticated else "auth.login"))
    user = User.query.filter_by(id=uid).first()
    if user is None or (user.email or "").lower() != email.lower():
        flash("That confirmation link is no longer valid.", "error")
        return redirect(url_for("auth.verify_pending" if current_user.is_authenticated else "auth.login"))
    if not user.email_verified:
        user.email_verified = True
        db.session.commit()
        if user.organization:
            from app.referrals import service as ref_service
            ref_service.qualify_referral_on_verification(user.organization)
    flash("Email confirmed. Welcome to Acquiral!", "success")
    if current_user.is_authenticated and current_user.id == user.id:
        session["mivon_welcome_pending"] = True
        return redirect(url_for("accounting.dashboard"))
    return redirect(url_for("auth.login"))


@auth_bp.route("/resend-verification", methods=["POST"])
@login_required
def resend_verification():
    if current_user.email_verified:
        return redirect(url_for("accounting.dashboard"))
    last = current_user.verification_sent_at
    if last and utcnow() - last < RESEND_COOLDOWN:
        flash("Please wait a minute before requesting another email.", "error")
    elif _send_verification(current_user):
        flash(f"Confirmation email sent to {current_user.email}.", "success")
    else:
        flash("We couldn't send the email right now. Please try again shortly.", "error")
    return redirect(url_for("auth.verify_pending"))


@auth_bp.route("/change-email", methods=["POST"])
@login_required
def change_email():
    email = request.form.get("email", "").strip().lower()
    if not EMAIL_RE.match(email):
        flash("Enter a valid email address.", "error")
        return redirect(url_for("auth.verify_pending"))
    current_user.email = email
    current_user.email_verified = False
    current_user.verification_sent_at = None
    db.session.commit()
    if _send_verification(current_user):
        flash(f"Confirmation email sent to {email}.", "success")
    else:
        flash("We couldn't send the email right now. Use Resend in a moment.", "error")
    return redirect(url_for("auth.verify_pending"))

@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("accounting.dashboard"))
    if request.method == "POST":
        if _rate_limited("login_fail", max_hits=10, window_seconds=900, record_hit=False):
            flash("Too many failed login attempts. Please wait 15 minutes before trying again.", "error")
            return render_template("auth/login.html")
        username = request.form["username"].strip()
        password = request.form["password"]
        # users is NOT row-secured (see app/models/tenant.py) — a
        # username is only unique WITHIN an org, so a bare
        # filter_by(username=...) could match a same-named user in a
        # different tenant. There is no tenant context yet at login
        # time (that's the whole point of the exclusion), so disambiguate
        # by also taking the org slug/name if provided; for now (single
        # login form, MVP) we accept the first active match — a real
        # multi-org-name-collision flow would ask which org, but that's
        # a UX decision for later, not a security one, since login()
        # still requires the correct password for whichever account is
        # matched.
        user = User.query.filter_by(username=username).first()
        if user and user.active and user.check_password(password):
            # Shared demo accounts must enter via the registered & email-confirmed /demo flow
            if user.organization and user.organization.is_demo:
                flash("To access the Acquiral Live Demo, please register and confirm your email address first.", "info")
                return redirect(url_for("try_demo"))
            login_user(user)
            session["mivon_welcome_pending"] = True
            from app import set_tenant
            set_tenant(user.organization_id)
            record_audit(
                "Auth", "login",
                entity_type="User", entity_id=user.id, entity_label=user.username,
                details=f"User {user.username} logged in.",
                org_id=user.organization_id, user=user, commit=True,
            )
            return redirect(request.args.get("next") or url_for("accounting.dashboard"))
        _rate_limited("login_fail", max_hits=10, window_seconds=900, record_hit=True)
        flash("Invalid username or password.", "error")
    return render_template("auth/login.html")


@auth_bp.route("/logout")
@login_required
def logout():
    was_demo = bool(current_user.organization and current_user.organization.is_demo)
    if not was_demo:
        record_audit(
            "Auth", "logout",
            entity_type="User", entity_id=current_user.id, entity_label=current_user.username,
            details=f"User {current_user.username} logged out.",
            commit=True,
        )
    from app.blueprints.auth.demo_gate import clear_demo_session
    logout_user()
    clear_demo_session()
    if was_demo:
        flash("You have signed out of the Live Demo sandbox. Your session details have been cleared.", "info")
        return redirect(url_for("landing"))
    return redirect(url_for("auth.login"))


@auth_bp.route("/change-password", methods=["GET", "POST"])
@login_required
def change_password():
    if request.method == "POST":
        current_pw = request.form["current_password"]
        new_pw = request.form["new_password"]
        if not current_user.check_password(current_pw):
            flash("Current password is incorrect.", "error")
        elif len(new_pw) < 6:
            flash("New password must be at least 6 characters.", "error")
        else:
            current_user.set_password(new_pw)
            db.session.commit()
            flash("Password updated.", "success")
            return redirect(url_for("accounting.dashboard"))
    return render_template("auth/change_password.html")


@auth_bp.route("/users", methods=["GET", "POST"])
@login_required
@admin_required
def users_list():
    # users is not RLS-protected -> every query here MUST filter by
    # organization_id by hand.
    if request.method == "POST":
        username = request.form["username"].strip()
        full_name = request.form["full_name"].strip()
        role = request.form.get("role", "user")
        approval_limit_raw = request.form.get("approval_limit", "0")
        try:
            approval_limit = float(approval_limit_raw or 0.0)
        except (ValueError, TypeError):
            approval_limit = 0.0

        password = request.form["password"]
        exists = User.query.filter_by(
            organization_id=current_user.organization_id, username=username
        ).first()
        limit = user_limit(current_user.organization)
        active_count = User.query.filter_by(organization_id=current_user.organization_id, active=True).count()
        if exists:
            flash("That username already exists.", "error")
        elif limit is not None and active_count >= limit:
            flash(f"Your plan allows up to {limit} active users. "
                  "Upgrade your plan on the Billing page to add more.", "error")
        else:
            u = User(organization_id=current_user.organization_id, username=username,
                      full_name=full_name, role=role, approval_limit=approval_limit)
            u.set_password(password)
            db.session.add(u)
            db.session.flush()
            record_audit(
                "Users", "user_created",
                entity_type="User", entity_id=u.id, entity_label=u.username,
                details=f"Created user {username} ({USER_ROLES.get(role, role)}, limit {approval_limit:,.2f}).",
                changes={"role": role, "approval_limit": approval_limit},
            )
            db.session.commit()
            flash(f"User {username} created with role {USER_ROLES.get(role, role)}.", "success")
        return redirect(url_for("auth.users_list"))

    all_users = (
        User.query.filter_by(organization_id=current_user.organization_id)
        .order_by(User.role.desc(), User.username)
        .all()
    )
    return render_template("auth/users.html", all_users=all_users, user_roles=USER_ROLES)


@auth_bp.route("/users/<uuid:user_id>/update-role", methods=["POST"])
@login_required
@admin_required
def user_update_role(user_id):
    u = User.query.filter_by(id=user_id, organization_id=current_user.organization_id).first_or_404()
    new_role = request.form.get("role", "user")
    approval_limit_raw = request.form.get("approval_limit", "0")
    try:
        approval_limit = float(approval_limit_raw or 0.0)
    except (ValueError, TypeError):
        approval_limit = 0.0

    old_role, old_limit = u.role, u.approval_limit
    u.role = new_role
    u.approval_limit = approval_limit
    record_audit(
        "Users", "role_changed",
        entity_type="User", entity_id=u.id, entity_label=u.username,
        details=f"Updated {u.username}: role {old_role} -> {new_role}, approval limit {old_limit:,.2f} -> {approval_limit:,.2f}.",
        changes={"before": {"role": old_role, "approval_limit": old_limit}, "after": {"role": new_role, "approval_limit": approval_limit}},
    )
    db.session.commit()
    flash(f"Role and approval limit updated for {u.username}.", "success")
    return redirect(url_for("auth.users_list"))


@auth_bp.route("/users/<uuid:user_id>/toggle", methods=["POST"])
@login_required
@admin_required
def user_toggle(user_id):
    u = User.query.filter_by(id=user_id, organization_id=current_user.organization_id).first_or_404()
    if u.id == current_user.id:
        flash("You cannot deactivate your own account.", "error")
    elif not u.active and (user_limit(current_user.organization) is not None
                           and User.query.filter_by(organization_id=current_user.organization_id,
                                                    active=True).count() >= user_limit(current_user.organization)):
        flash("Your plan's user limit is reached. Upgrade on the Billing page to activate more users.", "error")
    else:
        u.active = not u.active
        record_audit(
            "Users", "user_activated" if u.active else "user_deactivated",
            entity_type="User", entity_id=u.id, entity_label=u.username,
            details=f"User {u.username} {'activated' if u.active else 'deactivated'}.",
        )
        db.session.commit()
        flash(f"User {u.username} {'activated' if u.active else 'deactivated'}.", "success")
    return redirect(url_for("auth.users_list"))


@auth_bp.route("/users/<uuid:user_id>/reset-password", methods=["POST"])
@login_required
@admin_required
def user_reset_password(user_id):
    u = User.query.filter_by(id=user_id, organization_id=current_user.organization_id).first_or_404()
    new_pw = request.form["new_password"]
    if len(new_pw) < 6:
        flash("Password must be at least 6 characters.", "error")
    else:
        u.set_password(new_pw)
        record_audit(
            "Users", "password_reset",
            entity_type="User", entity_id=u.id, entity_label=u.username,
            details=f"Admin reset password for {u.username}.",
        )
        db.session.commit()
        flash(f"Password reset for {u.username}.", "success")
    return redirect(url_for("auth.users_list"))

RESET_MAX_AGE = 3600  # one hour


def _reset_serializer():
    return URLSafeTimedSerializer(current_app.config["SECRET_KEY"], salt="password-reset")


def _fingerprint(user):
    # Changes whenever the password changes, so a reset link works only once.
    return hashlib.sha256(user.password_hash.encode()).hexdigest()[:16]


def _user_from_reset_token(token):
    try:
        data = _reset_serializer().loads(token, max_age=RESET_MAX_AGE)
        user = User.query.filter_by(id=uuid.UUID(data["uid"])).first()
    except (BadSignature, KeyError, ValueError, TypeError):
        return None
    if user is None or not user.active or not user.email_verified:
        return None
    return user if data.get("fp") == _fingerprint(user) else None


@auth_bp.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    if current_user.is_authenticated:
        return redirect(url_for("accounting.dashboard"))
    if request.method == "POST":
        if _rate_limited("forgot_pw", max_hits=5, window_seconds=900):
            flash("Too many reset requests. Please wait 15 minutes before trying again.", "error")
            return render_template("auth/forgot_password.html")
        if not mailer.mail_enabled():
            flash("Outgoing email (SMTP) is not configured in this local environment. On the live server email reset is active; locally, ask an administrator or use Users → Reset Password.", "error")
            return render_template("auth/forgot_password.html")
        email = request.form.get("email", "").strip().lower()
        if EMAIL_RE.match(email):
            users = (User.query.filter(db.func.lower(User.email) == email,
                                       User.email_verified.is_(True), User.active.is_(True)).all())
            if users:
                parts = []
                html_parts = []
                for u in users:
                    link = url_for("auth.reset_password", token=_reset_serializer().dumps(
                        {"uid": str(u.id), "fp": _fingerprint(u)}), _external=True)
                    parts.append(f"Workspace: {u.organization.name}\nUsername: {u.username}\nReset link: {link}\n")
                    html_parts.append(
                        f"<p><strong>Workspace:</strong> {escape(u.organization.name)}<br>"
                        f"<strong>Username:</strong> {escape(u.username)}<br>"
                        f'<a href="{link}">Reset password</a></p>'
                    )
                text = ("Someone asked to reset an Acquiral password for this email address.\n\n"
                        + "\n".join(parts)
                        + "\nThe links work for one hour. If you didn't ask for this, ignore this email; "
                          "your password stays the same.\n\nAcquiral")
                html = ("<p>Someone asked to reset an Acquiral password for this email address.</p>"
                        + "".join(html_parts)
                        + "<p>The links work for one hour. If you didn't ask for this, ignore this email; "
                          "your password stays the same.</p><p>Acquiral</p>")
                mailer.send_email(email, "Reset your Acquiral password", text, html=html)
        # Same answer whether or not the address exists, so this page can't be used to find accounts.
        flash("If that address belongs to an account, we've sent a reset link. It works for one hour.", "success")
        return redirect(url_for("auth.login"))
    return render_template("auth/forgot_password.html")


@auth_bp.route("/reset-password/<token>", methods=["GET", "POST"])
def reset_password(token):
    user = _user_from_reset_token(token)
    if user is None:
        flash("That reset link is invalid or has expired. Request a new one.", "error")
        return redirect(url_for("auth.forgot_password"))
    if request.method == "POST":
        password = request.form.get("password", "")
        pw_err = _password_error(password)
        if pw_err:
            flash(pw_err, "error")
        else:
            user.set_password(password)
            db.session.commit()
            flash("Password updated. You can log in now.", "success")
            return redirect(url_for("auth.login"))
    return render_template("auth/reset_password.html", token=token, username=user.username)


@auth_bp.route("/account/email")
@login_required
def account_email():
    return render_template("auth/account_email.html", email=current_user.email or "")