import hmac
import os
import re
import secrets
import subprocess
import sys
import uuid

from flask import Flask, abort, g, has_request_context, render_template, redirect, send_from_directory, session, url_for, request, flash
from flask_login import current_user, login_user, logout_user
from sqlalchemy import event
from sqlalchemy.orm import Session, with_loader_criteria
from werkzeug.middleware.proxy_fix import ProxyFix

from config import get_config
from app.extensions import db, login_manager, migrate


def _coerce_uuid(val):
    if not val:
        return None
    if isinstance(val, uuid.UUID):
        return val
    try:
        return uuid.UUID(str(val))
    except (ValueError, TypeError, AttributeError):
        return None


def _apply_sqlite_tenant_isolation(execute_state):
    """Mirror PostgreSQL RLS on SQLite (used in local dev/preview/tests) so
    queries on TenantScopedMixin models never leak rows across organisations."""
    if not execute_state.is_select or not has_request_context():
        return
    tenant_id = getattr(g, "current_tenant_id", None)
    if not tenant_id:
        return
    try:
        if db.engine.dialect.name == "postgresql":
            return
    except Exception:
        return
    from app.models.tenant import TenantScopedMixin
    execute_state.statement = execute_state.statement.options(
        with_loader_criteria(
            TenantScopedMixin,
            lambda cls: cls.organization_id == tenant_id,
            include_aliases=True,
        )
    )


def set_tenant(organization_id):
    """Explicitly apply the tenant context for the CURRENT transaction.

    Deliberately NOT wired up via an ORM `after_begin`/`before_commit`
    event hook — an earlier attempt at that had unpredictable firing
    timing relative to when queries actually ran, which is worse than
    useless for something security-critical. Called by hand instead:
    once in before_request (for the common case), and again after ANY
    commit that happens mid-request (e.g. signup, where the Organization
    and User rows must be committed before the id even exists, and any
    later query in that same request runs in a fresh transaction that
    has lost the SET LOCAL from before).

    Rationale for the explicitness: prefer a route that fails loudly
    (RLS denies everything if you forget to call this) over one that
    could silently apply the wrong tenant.
    """
    if has_request_context():
        g.current_tenant_id = _coerce_uuid(organization_id)
    if db.engine.dialect.name == "postgresql":
        db.session.execute(
            db.text("SET LOCAL app.current_tenant = :tenant"),
            {"tenant": str(organization_id) if organization_id else ""},
        )


def create_app():
    app = Flask(__name__)
    app.config.from_object(get_config())

    if app.config.get("BEHIND_PROXY"):
        # Cloud platforms (Render, Railway, Fly, most PaaS/reverse-proxy
        # setups) terminate HTTPS in front of the app and forward plain
        # HTTP internally, adding X-Forwarded-* headers. Without this,
        # Flask thinks every request is HTTP -- breaking secure cookies,
        # url_for(..., _external=True), and Flask-Login's redirect
        # handling. x_for/x_host default to 1 hop, matching a single
        # reverse proxy in front of the app (the normal PaaS setup).
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    db.init_app(app)
    if not event.contains(Session, "do_orm_execute", _apply_sqlite_tenant_isolation):
        event.listen(Session, "do_orm_execute", _apply_sqlite_tenant_isolation)
    login_manager.init_app(app)
    login_manager.login_view = "auth.login"
    migrate.init_app(app, db)

    from app.models.tenant import User
    from app.models.audit import AuditLog  # noqa: F401 — ensure table registered in metadata
    from app.models.referrals import Referral, WalletCreditTransaction, ReferralPayoutRequest  # noqa: F401
    from app.models.narrative import NarrativeReport  # noqa: F401

    @login_manager.user_loader
    def load_user(user_id):
        # Flask-Login's get_id()/user_loader contract passes/returns a
        # string, but our primary keys are UUID objects. db.session.get
        # does NOT coerce the string for you — it just silently returns
        # None on the type mismatch, which looks exactly like "not
        # logged in" rather than an error. Cast explicitly.
        try:
            return db.session.get(User, uuid.UUID(user_id))
        except (ValueError, AttributeError, TypeError):
            return None

    from app.blueprints.auth.routes import auth_bp
    from app.blueprints.accounting.routes import accounting_bp
    from app.blueprints.assets.routes import assets_bp
    from app.blueprints.payroll.routes import payroll_bp
    from app.blueprints.invoicing.routes import invoicing_bp
    from app.blueprints.banking.routes import banking_bp
    from app.blueprints.purchasing.routes import purchasing_bp
    from app.blueprints.billing.routes import billing_bp, enforce_billing
    from app.blueprints.pay.routes import pay_bp
    from app.blueprints.legal.routes import legal_bp
    from app.blueprints.ops.routes import ops_bp
    from app.blueprints.ops.cli import ops_admin_create, ops_admin_reset
    from app.blueprints.governance.routes import governance_bp
    from app.blueprints.assistant.routes import assistant_bp, build_request_context
    from app.blueprints.referrals.routes import referrals_bp
    from app.blueprints.narrative.routes import narrative_bp, org_can_use_narrative_reports
    from app.assistant.service import get_starter_prompts

    app.register_blueprint(auth_bp)
    app.register_blueprint(accounting_bp)
    app.register_blueprint(assets_bp)
    app.register_blueprint(payroll_bp)
    app.register_blueprint(invoicing_bp)
    app.register_blueprint(banking_bp)
    app.register_blueprint(purchasing_bp)
    app.register_blueprint(billing_bp)
    app.register_blueprint(pay_bp)
    app.register_blueprint(legal_bp)
    app.register_blueprint(ops_bp)
    app.register_blueprint(governance_bp)
    app.register_blueprint(assistant_bp)
    app.register_blueprint(referrals_bp)
    app.register_blueprint(narrative_bp)
    app.cli.add_command(ops_admin_create)
    app.cli.add_command(ops_admin_reset)
        
    APP_NAME = "Acquiral"
    APP_TAGLINE = "Cloud accounting, invoicing, statutory payroll & audit governance for SMEs and NGOs (Nigeria & UK)."
    COMPANY_NAME = "Admiral Sentinel"
    COMPANY_URL = "https://www.admiralsentinel.com"
    CONTACT_EMAIL = (os.environ.get("CONTACT_EMAIL") or "info@admiralsentinel.com").strip()

    @app.context_processor
    def inject_branding():
        return dict(app_name=APP_NAME, app_tagline=APP_TAGLINE,
                    company_name=COMPANY_NAME, company_url=COMPANY_URL,
                    contact_email=CONTACT_EMAIL,
                    csrf_token=_get_csrf_token)

    @app.context_processor
    def inject_jurisdiction():
        if current_user.is_authenticated and current_user.organization:
            org = current_user.organization
            has_logo = bool(org.brand_logo_filename)
            logo_url = url_for("governance.org_logo", v=org.brand_logo_filename[:16]) if has_logo else None
            return dict(
                org_name=org.name,
                org_country=org.country or "NG",
                org_type=org.org_type or "ngo",
                is_uk_org=org.is_uk,
                is_ng_org=org.is_nigeria,
                is_sme_org=org.is_sme,
                is_ngo_org=org.is_ngo,
                org_type_label=org.org_type_label,
                org_type_short=org.org_type_short,
                books_locked_until=org.books_locked_until,
                base_currency=org.currency_code,
                currency_sym=org.currency_symbol,
                currency_name=org.currency_name,
                org_brand_colors=org.effective_brand_colors,
                org_has_logo=has_logo,
                org_logo_url=logo_url,
                org_tagline=org.brand_tagline or "",
            )
        return dict(
            org_name=APP_NAME,
            org_country="NG",
            org_type="ngo",
            is_uk_org=False,
            is_ng_org=True,
            is_sme_org=False,
            is_ngo_org=True,
            org_type_label="NGO / Charity",
            org_type_short="NGO",
            books_locked_until=None,
            base_currency="NGN",
            currency_sym="₦",
            currency_name="Nigerian Naira",
            org_brand_colors={"theme": "navy_gold", "is_default": True, "primary": "#141518", "primary_800": "#1F2127", "primary_700": "#2C2F38", "accent": "#F4DE76", "accent_dark": "#8E6B10", "accent_soft": "#FAF2CF"},
            org_has_logo=False,
            org_logo_url=None,
            org_tagline="",
        )

    @app.context_processor
    def inject_demo_flag():
        # Drives the read-only sandbox banner and UI lock in base.html -- kept
        # as a template flag rather than templates guessing from org name/slug.
        is_demo_org = bool(current_user.is_authenticated and current_user.organization and current_user.organization.is_demo)
        return dict(
            is_demo_org=is_demo_org,
            demo_visitor_name=(session.get("demo_visitor_name") or "") if is_demo_org else "",
            demo_visitor_org=(session.get("demo_visitor_org") or "") if is_demo_org else "",
        )

    @app.context_processor
    def inject_assistant_defaults():
        ctx = build_request_context()
        badge = (
            f"Your Acquiral Guide · {'UK' if ctx['country'] == 'UK' else 'Nigeria'} · {'SME' if ctx['org_type'] == 'sme' else 'NGO'}"
            if ctx["is_authenticated"]
            else "Your Acquiral Guide"
        )
        welcome_enabled = False
        welcome_show = False
        first_name = ""
        if current_user.is_authenticated:
            is_demo_user = bool(current_user.organization and current_user.organization.is_demo)
            if is_demo_user:
                welcome_enabled = bool(session.get("demo_mivon_welcome", True))
                raw_name = (session.get("demo_visitor_name") or "").strip()
            else:
                welcome_enabled = bool(getattr(current_user, "show_mivon_welcome", True))
                raw_name = (current_user.full_name or current_user.username or "").strip()
            first_name = raw_name.split()[0] if raw_name else "there"
            ep = request.endpoint or ""
            is_portal_page = (
                request.method == "GET"
                and not ep.startswith("assistant.")
                and ep not in ("static", "auth.verify_pending", "auth.logout")
            )
            if is_portal_page and session.get("mivon_welcome_pending"):
                session.pop("mivon_welcome_pending", None)
                if welcome_enabled:
                    welcome_show = True
        return dict(
            assistant_starters=get_starter_prompts(ctx),
            assistant_mode_badge=badge,
            mivon_welcome_enabled=welcome_enabled,
            mivon_welcome_show=welcome_show,
            mivon_user_first_name=first_name,
        )

    @app.context_processor
    def inject_billing_state():
        # Drives the trial/expired banner in base.html. Silent (None)
        # unless Paystack is configured -- see billing.access.billing_enforced.
        from app.billing.access import access_state, billing_enforced, trial_days_left
        if not current_user.is_authenticated:
            return dict(billing_state=None, billing_trial_days_left=0, org_has_narrative_reports=False)
        org = current_user.organization
        has_narr = org_can_use_narrative_reports(org)
        if not billing_enforced():
            return dict(billing_state=None, billing_trial_days_left=0, org_has_narrative_reports=has_narr)
        return dict(
            billing_state=access_state(org),
            billing_trial_days_left=trial_days_left(org),
            org_has_narrative_reports=has_narr,
        )

    @app.route("/manifest.webmanifest")
    def pwa_manifest():
        resp = send_from_directory(app.static_folder, "manifest.webmanifest", mimetype="application/manifest+json")
        resp.headers["Cache-Control"] = "public, max-age=3600"
        return resp

    @app.route("/sw.js")
    def pwa_sw():
        resp = send_from_directory(app.static_folder, "sw.js", mimetype="application/javascript")
        resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        resp.headers["Service-Worker-Allowed"] = "/"
        return resp

    @app.route("/offline")
    def pwa_offline():
        return render_template("offline.html")

    @app.route("/")
    def landing():
        if current_user.is_authenticated:
            return redirect(url_for("accounting.dashboard"))
        return render_template("landing.html")

    @app.route("/demo", methods=["GET", "POST"])
    def try_demo():
        """Gated Live Demo entry point: requires registration with strictly
        screened inputs and email confirmation before granting access to the
        read-only shared demo sandbox. Zero visitor data is ever written to
        the database."""
        import time as _time
        from app.blueprints.auth.demo_gate import (
            DEMO_INTERESTS,
            _rate_limited,
            _turnstile_site_key,
            _verify_turnstile,
            send_demo_confirmation_email,
            validate_demo_registration,
        )

        if current_user.is_authenticated:
            if not (current_user.organization and current_user.organization.is_demo):
                return redirect(url_for("accounting.dashboard"))
            if session.get("demo_verified"):
                return redirect(url_for("accounting.dashboard"))

        form_values = {
            "full_name": "",
            "email": "",
            "org_name": "",
            "interest": (request.args.get("interest") or "ng_ngo").strip().lower(),
        }
        if form_values["interest"] not in DEMO_INTERESTS:
            form_values["interest"] = "ng_ngo"

        def _render_form(error_msg=None):
            if error_msg:
                flash(error_msg, "error")
            return render_template(
                "auth/demo_register.html",
                interests=DEMO_INTERESTS,
                form_values=form_values,
                turnstile_site_key=_turnstile_site_key(),
                form_ts=int(_time.time()),
            )

        if request.method == "POST":
            form_values["full_name"] = (request.form.get("full_name") or "").strip()
            form_values["email"] = (request.form.get("email") or "").strip().lower()
            form_values["org_name"] = (request.form.get("org_name") or "").strip()
            raw_int = (request.form.get("interest") or "ng_ngo").strip().lower()
            form_values["interest"] = raw_int if raw_int in DEMO_INTERESTS else "ng_ngo"

            # Anti-bot defenses: honeypot, minimum fill time, IP rate limit, Turnstile
            if (request.form.get("website") or "").strip():
                return _render_form("Unable to process your demo request. Please try again.")
            if not app.config.get("TESTING"):
                try:
                    started = int(request.form.get("form_ts") or 0)
                    if started and (_time.time() - started) < 2:
                        return _render_form("Please take a moment to review your details and submit again.")
                except ValueError:
                    pass
            if _rate_limited("demo_register", max_hits=5, window_seconds=3600):
                return _render_form("Too many demo registration attempts from this network. Please wait an hour and try again.")
            if not _verify_turnstile(request.form.get("cf-turnstile-response", "")):
                return _render_form("Please complete the human verification check and try again.")
            if not request.form.get("accept_terms"):
                return _render_form("Please accept the Terms and Privacy Policy to receive your demo confirmation link.")

            cleaned, err = validate_demo_registration(
                form_values["full_name"],
                form_values["email"],
                form_values["org_name"],
                form_values["interest"],
            )
            if err or not cleaned:
                return _render_form(err or "Please check your details and try again.")

            ok, confirm_url, used_dev_fallback = send_demo_confirmation_email(cleaned)
            if not ok:
                return _render_form(
                    f"We couldn't send the confirmation email right now. Please try again shortly or contact {CONTACT_EMAIL}."
                )

            session["demo_pending"] = {
                **cleaned,
                "sent_at": int(_time.time()),
            }
            if used_dev_fallback:
                session["demo_dev_confirm_url"] = confirm_url
            else:
                session.pop("demo_dev_confirm_url", None)

            flash(f"Confirmation link sent to {cleaned['email']}. Click it to unlock the Live Demo sandbox.", "success")
            return redirect(url_for("demo_pending"))

        return _render_form()

    @app.route("/demo/pending")
    def demo_pending():
        pending = session.get("demo_pending")
        if not pending or not isinstance(pending, dict) or not pending.get("email"):
            flash("Please register your email below to receive a Live Demo confirmation link.", "info")
            return redirect(url_for("try_demo"))
        return render_template(
            "auth/demo_pending.html",
            email=pending.get("email", ""),
            visitor_name=pending.get("name", ""),
            org_name=pending.get("org", ""),
            dev_confirm_url=session.get("demo_dev_confirm_url"),
        )

    @app.route("/demo/resend", methods=["POST"])
    def demo_resend():
        import time as _time
        from app.blueprints.auth.demo_gate import (
            DEMO_RESEND_COOLDOWN_SEC,
            _rate_limited,
            send_demo_confirmation_email,
            validate_demo_registration,
        )

        pending = session.get("demo_pending")
        if not pending or not isinstance(pending, dict):
            flash("Your demo request expired. Please register again.", "error")
            return redirect(url_for("try_demo"))

        last_sent = int(pending.get("sent_at") or 0)
        if last_sent and (_time.time() - last_sent) < DEMO_RESEND_COOLDOWN_SEC:
            flash("Please wait a minute before requesting another confirmation email.", "error")
            return redirect(url_for("demo_pending"))
        if _rate_limited("demo_resend", max_hits=5, window_seconds=3600):
            flash("Too many resend attempts from this network. Please wait before trying again.", "error")
            return redirect(url_for("demo_pending"))

        cleaned, err = validate_demo_registration(
            pending.get("name", ""),
            pending.get("email", ""),
            pending.get("org", ""),
            pending.get("interest", "ng_ngo"),
        )
        if err or not cleaned:
            return redirect(url_for("try_demo"))

        ok, confirm_url, used_dev_fallback = send_demo_confirmation_email(cleaned)
        if ok:
            pending["sent_at"] = int(_time.time())
            session["demo_pending"] = pending
            if used_dev_fallback:
                session["demo_dev_confirm_url"] = confirm_url
            flash(f"A fresh confirmation link has been sent to {cleaned['email']}.", "success")
        else:
            flash("We couldn't send the email right now. Please try again shortly.", "error")
        return redirect(url_for("demo_pending"))

    @app.route("/demo/confirm/<token>")
    def demo_confirm(token):
        """Validates the signed email confirmation token and opens the
        read-only shared demo sandbox. Zero visitor data is written to DB."""
        from app.blueprints.auth.demo_gate import (
            notify_owner_demo_confirmed,
            parse_demo_token,
        )
        from app.models.tenant import Organization, User

        cleaned, err = parse_demo_token(token)
        if err or not cleaned:
            flash(err or "Invalid or expired confirmation link.", "error")
            return redirect(url_for("try_demo"))

        interest_map = {
            "ng_ngo": ("NG", "ngo"),
            "ng_sme": ("NG", "sme"),
            "uk_ngo": ("GB", "ngo"),
            "uk_sme": ("GB", "sme"),
            "global": ("NG", "ngo"),
        }
        want_country, want_type = interest_map.get(cleaned.get("interest", "ng_ngo"), ("NG", "ngo"))
        demo_org = (
            Organization.query.filter_by(
                is_demo=True, active=True, country=want_country, org_type=want_type
            ).first()
            or Organization.query.filter_by(is_demo=True, active=True).order_by(Organization.created_at.asc()).first()
        )
        demo_user = (
            User.query.filter_by(organization_id=demo_org.id).order_by(User.username).first()
            if demo_org
            else None
        )
        if not demo_user:
            flash("The demo sandbox isn't set up yet — please check back soon.", "error")
            return redirect(url_for("landing"))

        # Log into the shared read-only demo workspace (verified via email)
        login_user(demo_user)
        session["demo_verified"] = True
        session["demo_visitor_name"] = cleaned["name"]
        session["demo_visitor_email"] = cleaned["email"]
        session["demo_visitor_org"] = cleaned["org"]
        session["demo_visitor_interest"] = cleaned["interest"]
        session["demo_mivon_welcome"] = True
        session["mivon_welcome_pending"] = True
        session.pop("demo_pending", None)
        session.pop("demo_dev_confirm_url", None)

        notify_owner_demo_confirmed(cleaned)

        first_name = cleaned["name"].split()[0]
        flash(
            f"Email confirmed! Welcome, {first_name}. You are in the read-only Acquiral Live Demo sandbox — "
            "explore accounts, reports, payroll, and sample exports freely. Data entry is disabled to protect the sandbox, "
            "and your session details clear automatically when you sign out.",
            "success",
        )
        return redirect(url_for("accounting.dashboard"))

    @app.route("/internal/seed-demo", methods=["GET", "POST"])
    def internal_seed_demo():
        """One-time, manually-triggered hook to bring this deploy's own
        database up to date and seed the public demo org: runs
        `flask db upgrade`, applies scripts/setup_rls.sql (via psycopg2
        rather than shelling out to `psql`, which isn't installed in
        this image -- see Dockerfile's comment on staying dependency-free),
        then runs scripts/seed_demo.py.

        Exists ONLY because the Render Free plan offers neither a Shell
        tab nor a configurable Pre-Deploy Command, so there is no other
        way to run these one-off steps against the database from outside
        a request -- the platform's web process is the only thing with a
        working DB connection. Guarded by a random token set as the
        ADMIN_SEED_TOKEN env var (never committed, never defaulted) so
        this isn't just an open "touch the database" endpoint sitting on
        the public internet.

        Safe to leave in place (every step here is idempotent -- migrations
        no-op once applied, the RLS SQL uses IF NOT EXISTS/OR REPLACE
        throughout, and seed_demo.py just prints "already exists" and
        exits on a second run), but once the demo org is seeded, removing
        ADMIN_SEED_TOKEN from the environment (or this route in a
        follow-up commit) closes it off.
        """
        expected = os.environ.get("ADMIN_SEED_TOKEN")
        if not expected or request.args.get("token") != expected:
            return "Not found", 404

        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        run_env = {**os.environ, "PYTHONPATH": "."}
        log = []

        migrate_result = subprocess.run(
            [sys.executable, "-m", "flask", "db", "upgrade"],
            cwd=repo_root, env=run_env, capture_output=True, text=True, timeout=120,
        )
        log.append(f"--- flask db upgrade (exit {migrate_result.returncode}) ---\n"
                    f"{migrate_result.stdout}\n{migrate_result.stderr}")
        if migrate_result.returncode != 0:
            return "\n\n".join(log), 200, {"Content-Type": "text/plain"}

        try:
            import psycopg2
            with open(os.path.join(repo_root, "scripts", "setup_rls.sql")) as f:
                rls_sql = f.read()
            conn = psycopg2.connect(os.environ["DATABASE_URL"])
            conn.autocommit = True
            with conn.cursor() as cur:
                cur.execute(rls_sql)
            conn.close()
            log.append("--- setup_rls.sql: applied successfully ---")
        except Exception as e:
            log.append(f"--- setup_rls.sql: FAILED ---\n{type(e).__name__}: {e}")
            return "\n\n".join(log), 200, {"Content-Type": "text/plain"}

        seed_result = subprocess.run(
            [sys.executable, "scripts/seed_demo.py"] + (["--reset"] if request.args.get("reset") == "1" else []),
            cwd=repo_root, env=run_env, capture_output=True, text=True, timeout=180,
        )
        log.append(f"--- seed_demo.py (exit {seed_result.returncode}) ---\n"
                    f"{seed_result.stdout}\n{seed_result.stderr}")
        return "\n\n".join(log), 200, {"Content-Type": "text/plain"}

    CSRF_EXEMPT_ENDPOINTS = {
        "billing.webhook",
        "billing.paddle_webhook",
        "pay.org_webhook",
        "internal_seed_demo",
    }
    _POST_FORM_RE = re.compile(
        r"(<form\b[^>]*\bmethod\s*=\s*[\"']?post[\"']?[^>]*>)",
        re.IGNORECASE,
    )

    def _get_csrf_token():
        tok = session.get("_csrf_token")
        if not tok:
            tok = secrets.token_urlsafe(32)
            session["_csrf_token"] = tok
        return tok

    @app.before_request
    def enforce_csrf():
        if request.method not in ("POST", "PUT", "PATCH", "DELETE"):
            return None
        csrf_enabled = app.config.get("WTF_CSRF_ENABLED", not app.config.get("TESTING", False))
        if not csrf_enabled:
            return None
        if (request.endpoint or "") in CSRF_EXEMPT_ENDPOINTS:
            return None
        expected = session.get("_csrf_token")
        provided = (
            request.form.get("csrf_token")
            or request.headers.get("X-CSRF-Token")
            or ""
        )
        if not expected or not provided or not hmac.compare_digest(str(expected), str(provided)):
            abort(403)
        return None

    @app.after_request
    def apply_security_headers_and_csrf_fields(response):
        # OWASP core HTTP security headers
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")

        # Auto-inject hidden csrf_token input into every HTML POST form
        if (
            response.mimetype == "text/html"
            and not response.direct_passthrough
            and response.status_code < 500
        ):
            try:
                body = response.get_data(as_text=True)
                if "<form" in body.lower():
                    tok = _get_csrf_token()
                    hidden = f'<input type="hidden" name="csrf_token" value="{tok}">'

                    def _inject(match):
                        return match.group(1) + hidden

                    if 'name="csrf_token"' not in body:
                        new_body = _POST_FORM_RE.sub(_inject, body)
                        if new_body != body:
                            response.set_data(new_body)
            except Exception:
                pass
        return response

    @app.before_request
    def apply_tenant_context():
        g.tenant_set = False
        if (request.endpoint or "").startswith("ops."):
            return None
        if current_user.is_authenticated:
            set_tenant(current_user.organization_id)
            g.tenant_set = True
            if current_user.organization and current_user.organization.is_demo:
                # 1. Require confirmed email session for every demo request
                demo_gate_endpoints = ("auth.logout", "static", "try_demo", "demo_pending", "demo_resend", "demo_confirm", "pwa_manifest", "pwa_sw", "pwa_offline")
                if not session.get("demo_verified") and (request.endpoint or "") not in demo_gate_endpoints:
                    from app.blueprints.auth.demo_gate import clear_demo_session
                    clear_demo_session()
                    logout_user()
                    flash("Please register and confirm your email address to access the Live Demo.", "info")
                    return redirect(url_for("try_demo"))

                # 2. Database-engine-level read-only lock on PostgreSQL:
                # PostgreSQL physically refuses any INSERT/UPDATE/DELETE/DDL
                # during this request, even on GET routes.
                if db.engine.dialect.name == "postgresql":
                    db.session.execute(db.text("SET LOCAL transaction_read_only = on"))

                # 3. HTTP-method deny-by-default guard: block every non-GET
                # request except the zero-DB-write Mivon guide endpoints.
                if request.method != "GET" and request.endpoint not in ("assistant.chat", "assistant.welcome_pref"):
                    flash(
                        "The Live Demo sandbox is strictly read-only — data entry and edits are disabled to protect the sandbox. "
                        "Start a free trial to enter your own organisation's data.",
                        "error",
                    )
                    return redirect(url_for("accounting.dashboard"))

            # Lapsed trial/subscription -> read-only (never locked out).
            billing_redirect = enforce_billing()
            if billing_redirect is not None:
                return billing_redirect

    return app
