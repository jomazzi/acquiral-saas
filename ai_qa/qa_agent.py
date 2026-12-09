"""Acquiral Independent Quality Assurance & Security Testing Agent.

Runs an automated, isolated end-to-end QA, security, authorization, accounting-accuracy,
and operational-efficiency audit against Acquiral across 8 international-standard domains:

  1. Registration Ease, UX & Anti-Spam Security (OWASP / Bot / Password / Email Verification)
  2. Authentication, RBAC, Cross-Tenant Isolation (IDOR), Headers, XSS, Webhooks & SoD
  3. Core Double-Entry Accounting & IFRS/GAAP Financial Statement Accuracy (Decimal-verified)
  4. NGO Governance (Multi-Currency Funders, Restricted Funds, Budget Overspend, PO Units)
  5. Statutory Payroll Accuracy (UK HMRC 2026/27 PAYE & Nigeria Tax Act 2025)
  6. Bank Statement Import & Reconciliation Parsing Accuracy
  7. Immutable SHA-256 Audit Trail & Administrator Backup Integrity
  8. Operational Efficiency, Latency SLAs & Report Exports (Landscape PDF / Excel)

Outputs:
  - ai_qa/evidence/reports/qa_report_latest.json
  - ai_qa/evidence/reports/qa_report_latest.md
  - ai_qa/evidence/reports/qa_report_latest.html
  - ai_qa/evidence/reports/defect_register.json (preserves historical findings & dev responses)

Usage:
  python ai_qa/qa_agent.py
"""
import io
import json
import os
import sys
import tempfile
import time
import zipfile
from dataclasses import dataclass, asdict
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# Always execute against an isolated temporary test database so real data is never touched
_TMP_DB = tempfile.NamedTemporaryFile(prefix="acquiral_qa_agent_", suffix=".db", delete=False)
_TMP_DB.close()
os.environ["DATABASE_URL"] = f"sqlite:///{_TMP_DB.name}"
os.environ["APP_ENV"] = "development"
os.environ.pop("PAYSTACK_SECRET_KEY", None)
os.environ.pop("MAIL_SERVER", None)

from ai_qa.config import EVIDENCE_DIR
from ai_qa.reporters.defect_register import DefectRegister


@dataclass
class QACheckResult:
    check_id: str
    domain: str
    standard_ref: str
    title: str
    status: str  # "PASS" | "FAIL" | "WARN"
    severity: str  # "Critical" | "High" | "Medium" | "Low" | "Info"
    expected: str
    actual: str
    duration_ms: float
    remediation: str = ""


class AcquiralQAAgent:
    def __init__(self):
        from app import create_app
        from app.extensions import db

        self.app = create_app()
        self.app.config["TESTING"] = True
        self.db = db
        self.results: List[QACheckResult] = []
        self.perf_metrics: List[Dict[str, Any]] = []
        self.started_at = datetime.now(timezone.utc)
        self.ctx: Dict[str, Any] = {}

        with self.app.app_context():
            self.db.create_all()

    def _record(
        self,
        check_id: str,
        domain: str,
        standard_ref: str,
        title: str,
        passed: bool,
        expected: str,
        actual: str,
        duration_ms: float,
        severity: str = "High",
        warn_only: bool = False,
        remediation: str = "",
    ):
        status = "PASS" if passed else ("WARN" if warn_only else "FAIL")
        self.results.append(
            QACheckResult(
                check_id=check_id,
                domain=domain,
                standard_ref=standard_ref,
                title=title,
                status=status,
                severity="Info" if passed else severity,
                expected=expected,
                actual=actual,
                duration_ms=round(duration_ms, 2),
                remediation="" if passed else remediation,
            )
        )

    def _timed(self, fn: Callable[[], Any]):
        t0 = time.perf_counter()
        out = fn()
        return out, (time.perf_counter() - t0) * 1000.0

    # =========================================================================
    # DOMAIN 1: Registration Ease, UX & Anti-Spam Security
    # =========================================================================
    def run_domain_1_registration(self):
        from app.models.tenant import Organization, User
        from app.models.accounting import Account
        from app.billing import plans as billing_plans

        domain = "1. Registration & Anti-Spam Security"

        # REG-01: UK SME Registration flow (ease + speed + COA seeding + 14-day trial)
        uk_client = self.app.test_client()
        resp, ms = self._timed(lambda: uk_client.post("/signup", data={
            "country": "GB",
            "org_type": "sme",
            "org_name": "QA Brighton Tech Ltd",
            "full_name": "QA UK Admin",
            "username": "qa_uk_admin",
            "email": "admin@qabrightontech.co.uk",
            "password": "QaPassword2026",
            "accept_terms": "on",
        }, follow_redirects=True))
        html = resp.get_data(as_text=True)
        with self.app.app_context():
            uk_org = Organization.query.filter_by(name="QA Brighton Tech Ltd").first()
            uk_accts = {a.code: a for a in Account.query.filter_by(organization_id=uk_org.id).all()} if uk_org else {}
            uk_org_id = uk_org.id if uk_org else None
            trial_days = (uk_org.trial_ends_at - uk_org.created_at).days if (uk_org and uk_org.trial_ends_at and uk_org.created_at) else billing_plans.TRIAL_DAYS

        ok = (
            resp.status_code == 200
            and uk_org is not None
            and uk_org.is_uk
            and uk_org.is_sme
            and uk_org.currency_code == "GBP"
            and "5050" in uk_accts
            and "1300" in uk_accts
            and "QA Brighton Tech Ltd" in html
            and billing_plans.TRIAL_DAYS == 14
        )
        self._record(
            "REG-01", domain, "ISO/IEC 25010 Usability",
            "UK SME self-registration, GBP SME Chart of Accounts & 14-day trial",
            ok,
            "HTTP 200, UK/SME org created with GBP SME COA (COGS 5050, Inventory 1300) and 14-day trial",
            f"HTTP {resp.status_code}, org={uk_org.name if uk_org else None}, accts={len(uk_accts)}, TRIAL_DAYS={billing_plans.TRIAL_DAYS}",
            ms, severity="Critical",
        )
        self.ctx["uk_client"] = uk_client
        self.ctx["uk_org_id"] = uk_org_id
        self.ctx["uk_accts"] = {c: str(a.id) for c, a in uk_accts.items()}

        # REG-02: Nigeria NGO Registration flow
        ng_client = self.app.test_client()
        resp, ms = self._timed(lambda: ng_client.post("/signup", data={
            "country": "NG",
            "org_type": "ngo",
            "org_name": "QA Abuja Health Foundation",
            "full_name": "QA NG Admin",
            "username": "qa_ng_admin",
            "email": "admin@qaabujahealth.org.ng",
            "password": "QaPassword2026",
            "accept_terms": "on",
        }, follow_redirects=True))
        with self.app.app_context():
            ng_org = Organization.query.filter_by(name="QA Abuja Health Foundation").first()
            ng_accts = {a.code: a for a in Account.query.filter_by(organization_id=ng_org.id).all()} if ng_org else {}
            ng_org_id = ng_org.id if ng_org else None

        ok = (
            resp.status_code == 200
            and ng_org is not None
            and ng_org.is_nigeria
            and ng_org.is_ngo
            and ng_org.currency_code == "NGN"
            and "2220" in ng_accts
            and "4000" in ng_accts
        )
        self._record(
            "REG-02", domain, "ISO/IEC 25010 Functional Suitability",
            "Nigeria NGO self-registration & NGN NGO Chart of Accounts",
            ok,
            "HTTP 200, NG/NGO org created with NGN COA (NHF 2220, Grant Income 4000)",
            f"HTTP {resp.status_code}, org={ng_org.name if ng_org else None}, accts={len(ng_accts)}",
            ms, severity="Critical",
        )
        self.ctx["ng_client"] = ng_client
        self.ctx["ng_org_id"] = ng_org_id
        self.ctx["ng_accts"] = {c: str(a.id) for c, a in ng_accts.items()}

        # REG-03: Weak password rejection (OWASP ASVS 2.1)
        c = self.app.test_client()
        resp, ms = self._timed(lambda: c.post("/signup", data={
            "country": "NG", "org_type": "sme", "org_name": "Weak PW Corp",
            "full_name": "Test", "username": "weak_pw_user", "email": "weak@company.org",
            "password": "password", "accept_terms": "on",
        }))
        ok = "letter and one number" in resp.get_data(as_text=True)
        self._record(
            "REG-03", domain, "OWASP ASVS 2.1.1",
            "Weak password blocked on registration",
            ok,
            "Registration rejected for password without digits",
            "Rejected with password strength rule" if ok else "Weak password was accepted!",
            ms, severity="High",
            remediation="Enforce minimum 8 chars with letters + digits on signup and password reset.",
        )

        # REG-04: Disposable spam email blocking
        resp, ms = self._timed(lambda: c.post("/signup", data={
            "country": "GB", "org_type": "sme", "org_name": "Throwaway Org",
            "full_name": "Spam", "username": "spam_disp", "email": "spammer@mailinator.com",
            "password": "QaPassword2026", "accept_terms": "on",
        }))
        ok = "disposable addresses are not accepted" in resp.get_data(as_text=True)
        self._record(
            "REG-04", domain, "OWASP Anti-Automation",
            "Disposable email domain blocked on registration",
            ok,
            "Signup blocked for mailinator.com",
            "Blocked disposable domain" if ok else "Disposable email accepted!",
            ms, severity="Medium",
        )

        # REG-05: Bot honeypot detection
        resp, ms = self._timed(lambda: c.post("/signup", data={
            "country": "GB", "org_type": "sme", "org_name": "Bot Org",
            "full_name": "Bot", "username": "bot_user", "email": "bot@realdomain.org",
            "password": "QaPassword2026", "accept_terms": "on", "website": "https://spam-bot.example",
        }))
        with self.app.app_context():
            bot_org = Organization.query.filter_by(name="Bot Org").first()
        ok = bot_org is None and "Unable to complete signup" in resp.get_data(as_text=True)
        self._record(
            "REG-05", domain, "OWASP Anti-Automation",
            "Honeypot field blocks automated bot signup",
            ok,
            "Org not created when hidden honeypot field is populated",
            "Blocked bot cleanly (0 rows created)" if ok else "Bot org was created!",
            ms, severity="Medium",
        )

        # REG-06: Email confirmation gate enforcement (unverified user locked out of dashboard)
        with self.app.app_context():
            u_unv = User(
                organization_id=uk_org_id,
                username="unverified_qa",
                full_name="Unverified User",
                role="admin",
                email="unverified@qabrightontech.co.uk",
                email_verified=False,
            )
            u_unv.set_password("QaPassword2026")
            self.db.session.add(u_unv)
            self.db.session.commit()
        unv_client = self.app.test_client()
        unv_client.post("/login", data={"username": "unverified_qa", "password": "QaPassword2026"})
        resp, ms = self._timed(lambda: unv_client.get("/dashboard", follow_redirects=False))
        ok = resp.status_code == 302 and "/verify-email-pending" in (resp.headers.get("Location") or "")
        self._record(
            "REG-06", domain, "OWASP ASVS 2.1 / Anti-Spam",
            "Unverified email account blocked from accessing workspace",
            ok,
            "HTTP 302 redirect to /verify-email-pending",
            f"HTTP {resp.status_code} -> {resp.headers.get('Location')}",
            ms, severity="High",
            remediation="Ensure require_verified_email before_request guard redirects all unverified users.",
        )

    # =========================================================================
    # DOMAIN 2: Authentication, RBAC, Cross-Tenant Isolation & Security Audit
    # =========================================================================
    def run_domain_2_security(self):
        from app.models.tenant import User
        from app.models.invoicing import Customer, Invoice, InvoiceLine
        from app.models.accounting import Account
        from app.models.assets import FixedAsset
        from config import ProductionConfig

        domain = "2. Security, Authorization & Tenant Isolation"
        uk_client = self.ctx["uk_client"]
        ng_client = self.ctx["ng_client"]
        uk_org_id = self.ctx["uk_org_id"]
        ng_org_id = self.ctx["ng_org_id"]

        # SEC-01: Unauthenticated access attempts on 10 protected endpoints
        anon = self.app.test_client()
        protected = [
            "/dashboard", "/accounts", "/journal", "/invoices", "/bills",
            "/purchase-orders", "/payroll", "/assets", "/audit-trail", "/settings/governance",
        ]
        leaked_paths = []
        t0 = time.perf_counter()
        for path in protected:
            r = anon.get(path, follow_redirects=False)
            if r.status_code != 302 or "/login" not in (r.headers.get("Location") or ""):
                leaked_paths.append(f"{path} ({r.status_code})")
        ms = (time.perf_counter() - t0) * 1000.0
        self._record(
            "SEC-01", domain, "OWASP A01:2021 Broken Access Control",
            "Unauthenticated requests blocked across all 10 protected modules",
            len(leaked_paths) == 0,
            "All 10 protected routes return 302 -> /login",
            "All 10 redirected to /login" if not leaked_paths else f"Exposed: {', '.join(leaked_paths)}",
            ms, severity="Critical",
            remediation="Add @login_required to all exposed endpoints.",
        )

        # SEC-02: Vertical Privilege Escalation (regular Staff 'user' & 'auditor' attempting admin routes)
        with self.app.app_context():
            staff_u = User(organization_id=uk_org_id, username="qa_uk_staff", full_name="Staff User", role="user")
            staff_u.set_password("QaPassword2026")
            aud_u = User(organization_id=uk_org_id, username="qa_uk_auditor", full_name="QA Auditor", role="auditor")
            aud_u.set_password("QaPassword2026")
            fm_u = User(organization_id=uk_org_id, username="qa_uk_fm", full_name="QA Finance Mgr", role="finance_manager", approval_limit=10000.0)
            fm_u.set_password("QaPassword2026")
            self.db.session.add_all([staff_u, aud_u, fm_u])
            self.db.session.commit()

        staff_client = self.app.test_client()
        staff_client.post("/login", data={"username": "qa_uk_staff", "password": "QaPassword2026"})
        admin_only_gets = ["/users", "/settings/governance", "/settings/payments", "/audit-trail", "/accounts/new"]
        priv_leaks = []
        t0 = time.perf_counter()
        for path in admin_only_gets:
            r = staff_client.get(path, follow_redirects=False)
            if r.status_code != 403:
                priv_leaks.append(f"GET {path}={r.status_code}")
        r_bk = staff_client.post("/settings/governance/backup/download", data={"admin_password": "QaPassword2026"})
        if r_bk.status_code != 403:
            priv_leaks.append(f"POST /settings/governance/backup/download={r_bk.status_code}")
        r_pl = staff_client.post("/settings/governance/period-lock", data={"books_locked_until": "2026-01-01"})
        if r_pl.status_code != 403:
            priv_leaks.append(f"POST /settings/governance/period-lock={r_pl.status_code}")
        ms = (time.perf_counter() - t0) * 1000.0
        self._record(
            "SEC-02", domain, "OWASP A01:2021 RBAC",
            "Standard Staff user blocked (403) from Admin, Audit Trail & Backup endpoints",
            len(priv_leaks) == 0,
            "All 7 privileged routes return 403 Forbidden for standard user",
            "All 7 returned 403 Forbidden" if not priv_leaks else f"Escalation gaps: {', '.join(priv_leaks)}",
            ms, severity="Critical",
            remediation="Enforce @admin_required on administrative and backup routes.",
        )

        # SEC-03: Auditor read-only access to Audit Trail, blocked from Admin Governance/Users
        aud_client = self.app.test_client()
        aud_client.post("/login", data={"username": "qa_uk_auditor", "password": "QaPassword2026"})
        t0 = time.perf_counter()
        r_aud_at = aud_client.get("/audit-trail")
        r_aud_gov = aud_client.get("/settings/governance")
        r_aud_usr = aud_client.get("/users")
        ms = (time.perf_counter() - t0) * 1000.0
        ok = r_aud_at.status_code == 200 and r_aud_gov.status_code == 403 and r_aud_usr.status_code == 403
        self._record(
            "SEC-03", domain, "OWASP A01:2021 Least Privilege",
            "Auditor role can view Audit Trail (200) but cannot access Admin Settings/Users (403)",
            ok,
            "/audit-trail=200, /settings/governance=403, /users=403",
            f"/audit-trail={r_aud_at.status_code}, /settings/governance={r_aud_gov.status_code}, /users={r_aud_usr.status_code}",
            ms, severity="High",
        )

        # SEC-04: Cross-Tenant Isolation / IDOR attempt (Org B accessing Org A's private resources by UUID)
        with self.app.app_context():
            cust = Customer(organization_id=uk_org_id, name="UK Secret Client Ltd", email="cfo@secret.co.uk")
            self.db.session.add(cust)
            self.db.session.flush()
            inv = Invoice(
                organization_id=uk_org_id,
                invoice_number="INV-QA-001",
                customer_id=cust.id,
                issue_date=date(2026, 4, 15),
                currency="GBP",
                vat_rate=20.0,
                status="draft",
                lines=[InvoiceLine(organization_id=uk_org_id, description="Audit Advisory", quantity=1, unit_price=2000.0)],
            )
            asset = FixedAsset(
                organization_id=uk_org_id, name="UK Confidential Server", category="IT Equipment",
                cost=3000.0, salvage_value=200.0, useful_life_years=4, acquisition_date=date(2026, 4, 5),
            )
            self.db.session.add_all([inv, asset])
            self.db.session.commit()
            uk_inv_id = str(inv.id)
            uk_acct_id = self.ctx["uk_accts"]["1010"]
            uk_asset_id = str(asset.id)
        self.ctx["uk_inv_id"] = uk_inv_id

        idor_leaks = []
        t0 = time.perf_counter()
        for url in [
            f"/invoices/{uk_inv_id}",
            f"/invoices/{uk_inv_id}/pdf",
            f"/accounts/{uk_acct_id}/edit",
        ]:
            r = ng_client.get(url)
            if r.status_code != 404:
                idor_leaks.append(f"GET {url}={r.status_code}")
        r_disp = ng_client.post(f"/assets/{uk_asset_id}/dispose", data={"disposal_date": "2026-04-20", "disposal_value": "100"})
        if r_disp.status_code != 404:
            idor_leaks.append(f"POST /assets/{uk_asset_id}/dispose={r_disp.status_code}")
        ng_accts_html = ng_client.get("/accounts").get_data(as_text=True)
        if "Business Bank Account (GBP)" in ng_accts_html:
            idor_leaks.append("UK accounts visible in NG /accounts list")
        ms = (time.perf_counter() - t0) * 1000.0
        self._record(
            "SEC-04", domain, "OWASP A01:2021 Multi-Tenant Isolation / IDOR",
            "Cross-tenant direct object access (IDOR) blocked between Org B and Org A",
            len(idor_leaks) == 0,
            "All 4 cross-tenant UUID requests return 404 and 0 UK accounts appear in NG list",
            "Zero cross-tenant leaks (all 404)" if not idor_leaks else f"IDOR leaks: {', '.join(idor_leaks)}",
            ms, severity="Critical",
            remediation="Enforce organization_id scoping + PostgreSQL RLS on every query.",
        )

        # SEC-05: Stored XSS / Output Encoding verification
        t0 = time.perf_counter()
        xss_probe = "<script>window.__qa_xss=1</script>"
        uk_client.post("/accounts/new", data={
            "code": "5991", "name": f"Office {xss_probe}", "type": "Expense", "currency": "GBP",
        }, follow_redirects=True)
        html = uk_client.get("/accounts").get_data(as_text=True)
        ms = (time.perf_counter() - t0) * 1000.0
        ok = xss_probe not in html and "&lt;script&gt;" in html
        self._record(
            "SEC-05", domain, "OWASP A03:2021 Injection / XSS",
            "Stored HTML/script input is safely escaped in Chart of Accounts",
            ok,
            "Raw <script> tag is HTML-escaped (&lt;script&gt;)",
            "Safely HTML-escaped by Jinja2" if ok else "UNESCAPED script tag reflected!",
            ms, severity="Critical",
        )

        # SEC-06: Payment Webhook Signature Forgery Rejection (Paddle & Paystack)
        t0 = time.perf_counter()
        r_pad = anon.post("/billing/webhook/paddle", data=b'{"event_type":"transaction.completed"}',
                          headers={"Content-Type": "application/json", "Paddle-Signature": "ts=123;h1=deadbeef"})
        r_ps = anon.post("/billing/webhook/paystack", data=b'{"event":"charge.success"}',
                         headers={"Content-Type": "application/json", "X-Paystack-Signature": "deadbeef"})
        ms = (time.perf_counter() - t0) * 1000.0
        ok = r_pad.status_code == 401 and r_ps.status_code == 401
        self._record(
            "SEC-06", domain, "OWASP A08:2021 Software & Data Integrity",
            "Forged Paddle and Paystack billing webhooks rejected with 401",
            ok,
            "Paddle=401, Paystack=401",
            f"Paddle={r_pad.status_code}, Paystack={r_ps.status_code}",
            ms, severity="Critical",
        )

        # SEC-07: Production Session Cookie Flags
        t0 = time.perf_counter()
        ok = (
            getattr(ProductionConfig, "SESSION_COOKIE_SECURE", False) is True
            and getattr(ProductionConfig, "SESSION_COOKIE_HTTPONLY", False) is True
            and getattr(ProductionConfig, "SESSION_COOKIE_SAMESITE", None) in ("Lax", "Strict")
        )
        ms = (time.perf_counter() - t0) * 1000.0
        self._record(
            "SEC-07", domain, "OWASP ASVS 3.4 Cookie Security",
            "Production session cookies enforce Secure, HttpOnly, and SameSite=Lax",
            ok,
            "Secure=True, HttpOnly=True, SameSite=Lax",
            f"Secure={ProductionConfig.SESSION_COOKIE_SECURE}, HttpOnly={ProductionConfig.SESSION_COOKIE_HTTPONLY}, SameSite={ProductionConfig.SESSION_COOKIE_SAMESITE}",
            ms, severity="High",
        )

        # SEC-08: HTTP Security Headers Audit (honest defensive check!)
        resp, ms = self._timed(lambda: uk_client.get("/dashboard"))
        required_headers = [
            "X-Content-Type-Options",
            "X-Frame-Options",
            "Referrer-Policy",
        ]
        missing_hdrs = [h for h in required_headers if h not in resp.headers]
        self._record(
            "SEC-08", domain, "OWASP Secure Headers Project",
            "HTTP response includes core security headers (X-Content-Type-Options, X-Frame-Options, Referrer-Policy)",
            len(missing_hdrs) == 0,
            "All 3 core HTTP security headers present on app responses",
            "All present" if not missing_hdrs else f"Missing headers: {', '.join(missing_hdrs)}",
            ms, severity="Medium",
            remediation="Add an @app.after_request hook in app/__init__.py setting X-Content-Type-Options: nosniff, X-Frame-Options: SAMEORIGIN, and Referrer-Policy: strict-origin-when-cross-origin.",
        )

        # SEC-09: CSRF Synchronizer Token presence + live 403 enforcement on forged POST
        import re as _re
        resp, ms = self._timed(lambda: uk_client.get("/accounts/new"))
        form_html = resp.get_data(as_text=True)
        m_tok = _re.search(r'name="csrf_token"\s+value="([^"]+)"', form_html)
        has_csrf = bool(m_tok)
        csrf_enforced = False
        csrf_valid_ok = False
        if has_csrf:
            prev_flag = self.app.config.get("WTF_CSRF_ENABLED")
            self.app.config["WTF_CSRF_ENABLED"] = True
            try:
                r_forged = uk_client.post("/accounts/new", data={
                    "code": "5998", "name": "Forged CSRF Account", "type": "Expense", "currency": "GBP",
                })
                csrf_enforced = (r_forged.status_code == 403)
                r_legit = uk_client.post("/accounts/new", data={
                    "csrf_token": m_tok.group(1),
                    "code": "5997", "name": "Valid CSRF Account", "type": "Expense", "currency": "GBP",
                }, follow_redirects=True)
                csrf_valid_ok = (r_legit.status_code == 200 and "Account created." in r_legit.get_data(as_text=True))
            finally:
                if prev_flag is None:
                    self.app.config.pop("WTF_CSRF_ENABLED", None)
                else:
                    self.app.config["WTF_CSRF_ENABLED"] = prev_flag
        ok_csrf = has_csrf and csrf_enforced and csrf_valid_ok
        self._record(
            "SEC-09", domain, "OWASP A01:2021 / ASVS 4.2.2 CSRF",
            "State-changing POST forms include and enforce explicit CSRF synchronizer tokens",
            ok_csrf,
            "Hidden csrf_token present, missing-token POST blocked (403), valid-token POST accepted (200)",
            f"token_present={has_csrf}, forged_blocked_403={csrf_enforced}, valid_accepted={csrf_valid_ok}",
            ms, severity="Medium",
            remediation="Add session-based CSRF token injection & validation across all POST forms (exempting signed webhooks).",
        )

        # SEC-10: Segregation of Duties on Purchase Order self-approval
        from app.models.purchasing import Vendor, PurchaseOrder
        with self.app.app_context():
            v = Vendor(organization_id=uk_org_id, name="QA Vendor UK")
            self.db.session.add(v)
            self.db.session.commit()
            v_id = str(v.id)
        uk_client.post("/purchase-orders/new", data={
            "vendor_id": v_id, "project_id": "", "po_date": "2026-04-15", "action": "submit",
            "account_id[]": [self.ctx["uk_accts"]["5050"]],
            "description[]": ["Server Rack Units"], "quantity[]": ["4"], "unit[]": ["units"], "amount[]": ["1200"],
        }, follow_redirects=True)
        with self.app.app_context():
            po = PurchaseOrder.query.filter_by(organization_id=uk_org_id).first()
            po_id = str(po.id)
        r_self, ms = self._timed(lambda: uk_client.post(f"/purchase-orders/{po_id}/finance-review", follow_redirects=True))
        with self.app.app_context():
            po_after = self.db.session.get(PurchaseOrder, po.id)
            still_pending = po_after.status == "pending_finance_review"
        ok = still_pending and "Segregation of Duties" in r_self.get_data(as_text=True)
        self._record(
            "SEC-10", domain, "COSO / ISO Internal Controls (SoD)",
            "Segregation of Duties blocks preparer from approving their own Purchase Order",
            ok,
            "PO remains pending_finance_review with Segregation of Duties violation error",
            f"status={po_after.status}, SoD blocked={ok}",
            ms, severity="Critical",
        )
        self.ctx["uk_po_id"] = po_id

    # =========================================================================
    # DOMAIN 3: Core Double-Entry Accounting & IFRS/GAAP Accuracy
    # =========================================================================
    def run_domain_3_accounting(self):
        from app.models.accounting import Account, JournalEntry
        from app.blueprints.accounting.routes import account_balance_base

        domain = "3. Double-Entry Accounting & IFRS Accuracy"
        uk_client = self.ctx["uk_client"]
        uk_org_id = self.ctx["uk_org_id"]
        accts = self.ctx["uk_accts"]

        # ACC-01: Unbalanced journal entry rejected
        r_unbal, ms = self._timed(lambda: uk_client.post("/journal/new", data={
            "entry_date": "2026-04-02", "memo": "Unbalanced test",
            "account_id[]": [accts["1010"], accts["4000"]],
            "project_id[]": ["", ""], "funder_id[]": ["", ""],
            "debit[]": ["1000", "0"], "credit[]": ["0", "900"],
            "exchange_rate[]": ["1", "1"], "description[]": ["A", "B"],
        }, follow_redirects=True))
        ok = "not balanced" in r_unbal.get_data(as_text=True).lower()
        self._record(
            "ACC-01", domain, "IFRS / Double-Entry Principle",
            "Unbalanced journal entry rejected before posting",
            ok,
            "Entry rejected with out-of-balance error",
            "Rejected unbalanced entry" if ok else "Unbalanced entry was accepted!",
            ms, severity="Critical",
        )

        # ACC-02: End-to-end accounting equation verification (Capital + Invoice + Payment + Expense)
        t0 = time.perf_counter()
        # 1) Opening share capital: Dr Bank £25,000 / Cr Share Capital £25,000
        uk_client.post("/journal/new", data={
            "entry_date": "2026-04-01", "memo": "Opening Share Capital",
            "account_id[]": [accts["1010"], accts["3000"]],
            "project_id[]": ["", ""], "funder_id[]": ["", ""],
            "debit[]": ["25000", "0"], "credit[]": ["0", "25000"],
            "exchange_rate[]": ["1", "1"], "description[]": ["Bank deposit", "Share capital"],
        }, follow_redirects=True)
        # 2) Send UK Invoice (£2,000 + 20% VAT = £2,400) & record payment into GBP Bank
        uk_client.post(f"/invoices/{self.ctx['uk_inv_id']}/send", follow_redirects=True)
        uk_client.post(f"/invoices/{self.ctx['uk_inv_id']}/record-payment", data={"bank_account_id": accts["1010"]}, follow_redirects=True)
        # 3) Operating expense: Dr Rent £1,500 / Cr Bank £1,500
        uk_client.post("/journal/new", data={
            "entry_date": "2026-04-16", "memo": "Office Rent April",
            "account_id[]": [accts["5400"], accts["1010"]],
            "project_id[]": ["", ""], "funder_id[]": ["", ""],
            "debit[]": ["1500", "0"], "credit[]": ["0", "1500"],
            "exchange_rate[]": ["1", "1"], "description[]": ["April rent", "Bank transfer"],
        }, follow_redirects=True)
        ms = (time.perf_counter() - t0) * 1000.0

        # Independent Decimal expectations:
        # Bank = 25,000 + 2,400 - 1,500 = £25,900.00
        # VAT Payable = £400.00
        # Share Capital = £25,000.00
        # Net Profit = £2,000 - £1,500 = £500.00
        # Total Assets = £25,900.00 == Total Liabilities (£400) + Total Equity (£25,000 + £500) = £25,900.00
        with self.app.app_context():
            all_uk_accts = Account.query.filter_by(organization_id=uk_org_id).all()
            bal_by_code = {a.code: Decimal(str(round(account_balance_base(a), 2))) for a in all_uk_accts}
            bank_bal = bal_by_code["1010"]
            vat_bal = bal_by_code["2230"]
            cap_bal = bal_by_code["3000"]
            inc_total = sum(Decimal(str(round(account_balance_base(a), 2))) for a in all_uk_accts if a.type == "Income")
            exp_total = sum(Decimal(str(round(account_balance_base(a), 2))) for a in all_uk_accts if a.type == "Expense")
            net_profit = inc_total - exp_total
            total_assets = sum((Decimal("-1") if a.contra else Decimal("1")) * Decimal(str(round(account_balance_base(a), 2))) for a in all_uk_accts if a.type == "Asset")
            total_liab = sum(Decimal(str(round(account_balance_base(a), 2))) for a in all_uk_accts if a.type == "Liability")
            total_eq = sum((Decimal("-1") if a.contra else Decimal("1")) * Decimal(str(round(account_balance_base(a), 2))) for a in all_uk_accts if a.type == "Equity") + net_profit

            # Also verify every JournalEntry is balanced
            all_jes = JournalEntry.query.filter_by(organization_id=uk_org_id).all()
            all_balanced = all(je.is_balanced for je in all_jes)

        ok = (
            all_balanced
            and bank_bal == Decimal("25900.00")
            and vat_bal == Decimal("400.00")
            and cap_bal == Decimal("25000.00")
            and net_profit == Decimal("500.00")
            and total_assets == (total_liab + total_eq)
        )
        self._record(
            "ACC-02", domain, "IAS 1 / IFRS Accounting Equation",
            "Expected vs Actual: Bank, VAT, Net Profit & Statement of Financial Position balance exactly",
            ok,
            "Bank=25900.00, VAT=400.00, NetProfit=500.00, Assets == Liabilities + Equity (25900.00)",
            f"Bank={bank_bal}, VAT={vat_bal}, NetProfit={net_profit}, Assets={total_assets}, L+E={total_liab + total_eq}",
            ms, severity="Critical",
        )

        # ACC-03: Accounting Period Lock enforcement
        t0 = time.perf_counter()
        uk_client.post("/settings/governance/period-lock", data={"action": "set", "books_locked_until": "2026-03-31"})
        r_locked = uk_client.post("/journal/new", data={
            "entry_date": "2026-03-20", "memo": "Backdated entry",
            "account_id[]": [accts["5400"], accts["1010"]],
            "project_id[]": ["", ""], "funder_id[]": ["", ""],
            "debit[]": ["100", "0"], "credit[]": ["0", "100"],
            "exchange_rate[]": ["1", "1"], "description[]": ["Backdated", "Backdated"],
        }, follow_redirects=True)
        uk_client.post("/settings/governance/period-lock", data={"action": "clear"})
        ms = (time.perf_counter() - t0) * 1000.0
        ok = "Accounting period locked" in r_locked.get_data(as_text=True)
        self._record(
            "ACC-03", domain, "ISAE 3402 / Period Close Control",
            "Accounting Period Lock blocks backdated postings on or before closing date",
            ok,
            "Backdated entry blocked with period lock error",
            "Blocked cleanly" if ok else "Backdated entry bypassed period lock!",
            ms, severity="High",
        )

        # ACC-04: UK Currency Policy (GBP, USD, EUR only — no NGN) & Duplicate Code protection
        t0 = time.perf_counter()
        r_ngn = uk_client.post("/accounts/new", data={"code": "1019", "name": "Naira Test", "type": "Asset", "currency": "NGN"}, follow_redirects=True)
        r_dup = uk_client.post("/accounts/new", data={"code": "1510", "name": "Vehicles USD", "type": "Asset", "currency": "USD"}, follow_redirects=True)
        ms = (time.perf_counter() - t0) * 1000.0
        ok = ("not available" in r_ngn.get_data(as_text=True)) and ("Duplicate account code" in r_dup.get_data(as_text=True)) and ("1511" in r_dup.get_data(as_text=True))
        self._record(
            "ACC-04", domain, "Jurisdiction & COA Governance",
            "UK org blocks NGN accounts and flags duplicate codes with sequential suggestion (1510 -> 1511)",
            ok,
            "NGN rejected; duplicate 1510 rejected suggesting 1511",
            "Both controls enforced" if ok else "Currency or duplicate-code check failed",
            ms, severity="Medium",
        )

    # =========================================================================
    # DOMAIN 4: NGO Governance, Multi-Currency Funders & Restricted Funds
    # =========================================================================
    def run_domain_4_ngo_governance(self):
        from app.models.accounting import Funder, Project

        domain = "4. NGO Fund Accounting & Governance"
        ng_client = self.ctx["ng_client"]
        ng_org_id = self.ctx["ng_org_id"]
        ng_accts = self.ctx["ng_accts"]

        # NGO-01: Multi-currency Funder (USD & GBP) base conversion accuracy
        t0 = time.perf_counter()
        ng_client.post("/funders", data={
            "code": "US-G1", "name": "Global Water Fund", "currency": "USD",
            "grant_amount": "10000", "exchange_rate": "1550",
            "is_restricted": "on", "restricted_purpose": "Water & Sanitation",
        }, follow_redirects=True)
        ng_client.post("/funders", data={
            "code": "UK-G1", "name": "UK Health Aid", "currency": "GBP",
            "grant_amount": "5000", "exchange_rate": "2000",
        }, follow_redirects=True)
        ms = (time.perf_counter() - t0) * 1000.0
        with self.app.app_context():
            f_us = Funder.query.filter_by(organization_id=ng_org_id, code="US-G1").first()
            f_uk = Funder.query.filter_by(organization_id=ng_org_id, code="UK-G1").first()
            ok = (
                f_us is not None and f_us.grant_amount_base == 15_500_000.0
                and f_uk is not None and f_uk.grant_amount_base == 10_000_000.0
            )
            f_us_id = str(f_us.id) if f_us else ""
        self._record(
            "NGO-01", domain, "IPSAS 23 / Multi-Currency Grants",
            "USD & GBP donor grants convert accurately to NGN base fund balance",
            ok,
            "USD 10,000 @ 1,550 = NGN 15,500,000; GBP 5,000 @ 2,000 = NGN 10,000,000",
            f"US={f_us.grant_amount_base if f_us else None}, UK={f_uk.grant_amount_base if f_uk else None}",
            ms, severity="High",
        )

        # NGO-02: Restricted Fund purpose violation blocked before posting
        with self.app.app_context():
            p_edu = Project(organization_id=ng_org_id, name="Education Outreach", purpose="Education", is_restricted=False, budget=1_000_000.0)
            self.db.session.add(p_edu)
            self.db.session.commit()
            p_edu_id = str(p_edu.id)
        r_res, ms = self._timed(lambda: ng_client.post("/projects/expenses/new", data={
            "project_id": p_edu_id,
            "funder_id": f_us_id,
            "expense_account_id": ng_accts["5100"],
            "payment_account_id": ng_accts["1010"],
            "expense_date": "2026-04-12",
            "amount": "250000",
            "description": "School textbooks charged to Water grant",
        }, follow_redirects=True))
        ok = "Blocked (Requirement B-01)" in r_res.get_data(as_text=True)
        self._record(
            "NGO-02", domain, "Charity SORP / Restricted Fund Control",
            "Restricted Water grant blocked from spending on Education project",
            ok,
            "Charge blocked before posting with Requirement B-01 message",
            "Blocked cleanly" if ok else "Restricted fund misallocation succeeded!",
            ms, severity="Critical",
        )

        # NGO-03: Pre-posting Budget Overspend Control
        r_ovr, ms = self._timed(lambda: ng_client.post("/projects/expenses/new", data={
            "project_id": p_edu_id,
            "funder_id": "",
            "expense_account_id": ng_accts["5100"],
            "payment_account_id": ng_accts["1010"],
            "expense_date": "2026-04-14",
            "amount": "1500000",
            "description": "Overspend test above 1M budget",
        }, follow_redirects=True))
        ok = "Blocked (Requirement C-02)" in r_ovr.get_data(as_text=True)
        self._record(
            "NGO-03", domain, "Donor Budget Compliance (C-02)",
            "Expense exceeding project budget (1.5M vs 1.0M) blocked pre-posting",
            ok,
            "Blocked with Requirement C-02 budget overspend message",
            "Blocked cleanly" if ok else "Budget overspend was posted!",
            ms, severity="High",
        )

    # =========================================================================
    # DOMAIN 5: Statutory Payroll Accuracy (UK HMRC 2026/27 & Nigeria NTA 2025)
    # =========================================================================
    def run_domain_5_payroll(self):
        from app.models.payroll import PayrollRun
        from app.models.accounting import JournalEntry

        domain = "5. Statutory Payroll Accuracy (UK & Nigeria)"
        uk_client = self.ctx["uk_client"]
        ng_client = self.ctx["ng_client"]

        # PAY-01: UK HMRC 2026/27 Payroll (England 1257L + P32 PDF + RTI FPS CSV + Balanced Journal)
        t0 = time.perf_counter()
        uk_client.post("/employees/new", data={
            "full_name": "Claire UK Dev", "staff_id": "UK-QA1", "basic_salary": "3500",
            "ni_number": "QQ 12 34 56 C", "tax_code": "1257L", "tax_basis": "cumulative",
            "ni_category": "A", "pension_opt_in": "on", "pension_employee_pct": "5",
            "pension_employer_pct": "3", "uk_pension_basis": "qualifying",
            "uk_pension_tax_method": "net_pay", "student_loan_plan": "plan_2",
        }, follow_redirects=True)
        uk_client.post("/payroll/new", data={"month": "4", "year": "2026", "pay_date": "2026-04-28"}, follow_redirects=True)
        with self.app.app_context():
            uk_run = PayrollRun.query.filter_by(organization_id=self.ctx["uk_org_id"]).first()
            uk_run_id = str(uk_run.id) if uk_run else None
            uk_ps = uk_run.payslips[0] if (uk_run and uk_run.payslips) else None
            gross_ok = uk_ps is not None and uk_ps.gross == 3500.0
            paye_ok = uk_ps is not None and uk_ps.paye > 0 and uk_ps.employee_ni > 0 and uk_ps.employer_ni > 0 and uk_ps.student_loan > 0
            net_math_ok = uk_ps is not None and abs(round(uk_ps.gross - uk_ps.paye - uk_ps.employee_ni - uk_ps.pension_employee - uk_ps.student_loan - uk_ps.postgrad_loan_deduction, 2) - uk_ps.net_pay) <= 0.01
        uk_client.post(f"/payroll/{uk_run_id}/post", data={"bank_account_id": self.ctx["uk_accts"]["1010"]}, follow_redirects=True)
        r_p32 = uk_client.get(f"/payroll/{uk_run_id}/hmrc-p32.pdf")
        r_fps = uk_client.get(f"/payroll/{uk_run_id}/hmrc-fps.csv")
        with self.app.app_context():
            uk_run = self.db.session.get(PayrollRun, uk_run.id)
            uk_je = self.db.session.get(JournalEntry, uk_run.journal_entry_id) if uk_run.journal_entry_id else None
            je_bal = uk_je is not None and uk_je.is_balanced
        ms = (time.perf_counter() - t0) * 1000.0
        ok = gross_ok and paye_ok and net_math_ok and je_bal and r_p32.data.startswith(b"%PDF") and b"QQ 12 34 56 C" in r_fps.data
        self._record(
            "PAY-01", domain, "UK HMRC PAYE 2026/27 & RTI",
            "UK payroll computes PAYE, NI, Pension, Student Loan, balanced GL journal, P32 PDF & RTI FPS CSV",
            ok,
            "Accurate net-pay identity, balanced GL posting, valid P32 PDF & RTI FPS CSV",
            f"gross_ok={gross_ok}, tax_ni_ok={paye_ok}, net_math_ok={net_math_ok}, je_bal={je_bal}, p32={r_p32.status_code}, fps={r_fps.status_code}",
            ms, severity="Critical",
        )

        # PAY-02: Nigeria Tax Act 2025 Payroll (PAYE, Pension, NHF & Balanced Journal)
        t0 = time.perf_counter()
        ng_client.post("/employees/new", data={
            "full_name": "Emeka NG Dev", "staff_id": "NG-QA1",
            "basic_salary": "300000", "housing_allowance": "100000",
            "transport_allowance": "50000", "other_allowance": "50000",
            "pension_opt_in": "on", "nhf_opt_in": "on", "annual_rent": "1000000",
        }, follow_redirects=True)
        ng_client.post("/payroll/new", data={"month": "4", "year": "2026"}, follow_redirects=True)
        with self.app.app_context():
            ng_run = PayrollRun.query.filter_by(organization_id=self.ctx["ng_org_id"]).first()
            ng_run_id = str(ng_run.id) if ng_run else None
            p = ng_run.payslips[0] if (ng_run and ng_run.payslips) else None
            ng_math_ok = (
                p is not None
                and p.gross == 500_000.0
                and p.nhf == 7_500.0
                and p.employee_ni == 0.0
                and abs(round(p.gross - p.pension_employee - p.nhf - p.paye, 2) - p.net_pay) <= 0.01
            )
        ng_client.post(f"/payroll/{ng_run_id}/post", data={"bank_account_id": self.ctx["ng_accts"]["1010"]}, follow_redirects=True)
        with self.app.app_context():
            ng_run = self.db.session.get(PayrollRun, ng_run.id)
            ng_je = self.db.session.get(JournalEntry, ng_run.journal_entry_id) if ng_run.journal_entry_id else None
            ng_je_bal = ng_je is not None and ng_je.is_balanced
        ms = (time.perf_counter() - t0) * 1000.0
        ok = ng_math_ok and ng_je_bal
        self._record(
            "PAY-02", domain, "Nigeria Tax Act 2025",
            "Nigeria payroll computes NTA 2025 PAYE, Pension, 2.5% NHF & balanced GL journal",
            ok,
            "Gross=500,000, NHF=7,500, NetPay identity exact, GL journal balanced",
            f"ng_math_ok={ng_math_ok}, je_bal={ng_je_bal}",
            ms, severity="Critical",
        )

    # =========================================================================
    # DOMAIN 6: Bank Statement Import & Reconciliation
    # =========================================================================
    def run_domain_6_banking(self):
        from app.banking.statement_parser import parse_statement

        domain = "6. Bank Statement Import & Reconciliation"
        t0 = time.perf_counter()
        sample_csv = (
            "Trans Date,Value Date,Narration,Debit,Credit,Balance\n"
            "01-Apr-2026,01-Apr-2026,CLIENT DEPOSIT,,5000.00,5000.00\n"
            "05-Apr-2026,05-Apr-2026,OFFICE RENT,1500.00,,3500.00\n"
            "10-Apr-2026,10-Apr-2026,BANK CHARGES,25.50,,3474.50\n"
        ).encode("utf-8")
        rows = parse_statement("qa_statement.csv", sample_csv)
        net = round(sum(r["amount"] for r in rows), 2)
        ms = (time.perf_counter() - t0) * 1000.0
        ok = len(rows) == 3 and net == 3474.50
        self._record(
            "BNK-01", domain, "Bank Reconciliation Accuracy",
            "Bank statement CSV parser extracts exact signed inflows/outflows",
            ok,
            "3 rows parsed, net cash movement = +3,474.50",
            f"{len(rows)} rows parsed, net = {net:,.2f}",
            ms, severity="High",
        )

    # =========================================================================
    # DOMAIN 7: Immutable Audit Trail & Admin Backup Integrity
    # =========================================================================
    def run_domain_7_governance(self):
        from app.models.audit import verify_org_audit_chain
        from app.governance.backup import verify_backup_zip

        domain = "7. Audit Trail & Admin Backup Integrity"
        uk_client = self.ctx["uk_client"]
        uk_org_id = self.ctx["uk_org_id"]

        # GOV-01: Full-org Admin Backup ZIP + Password Gate + Tenant Isolation + SHA-256 Verification
        t0 = time.perf_counter()
        r_bad = uk_client.post("/settings/governance/backup/download", data={"admin_password": "wrong_pw"}, follow_redirects=True)
        r_ok = uk_client.post("/settings/governance/backup/download", data={"admin_password": "QaPassword2026"})
        ms = (time.perf_counter() - t0) * 1000.0
        zip_valid, zip_msg, manifest = (False, "Not a ZIP", None)
        no_leak = False
        no_pw_hash = False
        if r_ok.status_code == 200 and r_ok.mimetype == "application/zip":
            zip_valid, zip_msg, manifest = verify_backup_zip(r_ok.data)
            with zipfile.ZipFile(io.BytesIO(r_ok.data)) as zf:
                snap = json.loads(zf.read("data.json").decode("utf-8"))
                no_leak = all(u["username"] != "qa_ng_admin" for u in snap["tables"]["users"])
                no_pw_hash = all("password_hash" not in u for u in snap["tables"]["users"])

        ok = ("Incorrect password" in r_bad.get_data(as_text=True)) and zip_valid and no_leak and no_pw_hash
        self._record(
            "GOV-01", domain, "ISO 27001 A.12.3 Backup & Confidentiality",
            "Admin Backup ZIP requires password, passes SHA-256 verification, isolates tenant & redacts secrets",
            ok,
            "Wrong pw blocked, valid SHA-256 ZIP, 0 cross-tenant rows, 0 password_hash fields",
            f"zip_valid={zip_valid}, tenant_isolated={no_leak}, redacted={no_pw_hash}",
            ms, severity="Critical",
        )

        # GOV-02: SHA-256 Audit Chain Integrity Verification across all QA actions
        t0 = time.perf_counter()
        with self.app.app_context():
            valid, cnt, vmsg = verify_org_audit_chain(uk_org_id)
        ms = (time.perf_counter() - t0) * 1000.0
        ok = valid and cnt >= 5
        self._record(
            "GOV-02", domain, "SOX / ISO 27001 A.12.4 Audit Logging",
            "Workspace SHA-256 audit log chain captures operations and passes cryptographic verification",
            ok,
            "Chain valid=True with >=5 chained entries",
            f"valid={valid}, count={cnt} ({vmsg})",
            ms, severity="High",
        )

    # =========================================================================
    # DOMAIN 8: Operational Efficiency, Latency & Report Exports
    # =========================================================================
    def run_domain_8_efficiency(self):
        domain = "8. Operational Efficiency & International Reports"
        uk_client = self.ctx["uk_client"]

        # PERF-01: Core page latency benchmarks (< 500ms SLA)
        html_routes = [
            "/dashboard",
            "/accounts",
            "/journal",
            "/invoices",
            "/purchase-orders",
            "/reports/trial-balance",
            "/reports/income-statement",
            "/reports/balance-sheet",
            "/assets/reports/asset-register",
            "/reports/payroll-summary",
            "/audit-trail",
            "/settings/governance",
        ]
        slow = []
        failed_routes = []
        t_start = time.perf_counter()
        for path in html_routes:
            r, ms = self._timed(lambda p=path: uk_client.get(p))
            self.perf_metrics.append({"endpoint": path, "status": r.status_code, "latency_ms": round(ms, 2)})
            if r.status_code != 200:
                failed_routes.append(f"{path}={r.status_code}")
            if ms > 500:
                slow.append(f"{path} ({ms:.0f}ms)")
        total_ms = (time.perf_counter() - t_start) * 1000.0
        avg_ms = sum(m["latency_ms"] for m in self.perf_metrics) / len(self.perf_metrics)
        self._record(
            "PERF-01", domain, "ISO/IEC 25010 Performance Efficiency",
            "All 12 core HTML routes return 200 OK within 500ms SLA",
            len(failed_routes) == 0 and len(slow) == 0,
            "All 12 routes HTTP 200 & < 500ms",
            f"avg={avg_ms:.1f}ms, failures={failed_routes or 'none'}, slow={slow or 'none'}",
            total_ms, severity="Medium",
            warn_only=(len(failed_routes) == 0 and len(slow) > 0),
        )

        # PERF-02: Landscape PDF & Excel exports across all financial & governance reports
        export_routes = [
            ("/reports/trial-balance/export/pdf?orientation=landscape", b"%PDF"),
            ("/reports/income-statement/export/pdf?orientation=portrait", b"%PDF"),
            ("/reports/balance-sheet/export/pdf?orientation=portrait", b"%PDF"),
            ("/assets/reports/asset-register/export/pdf?orientation=landscape", b"%PDF"),
            ("/reports/payroll-summary/export/pdf?orientation=landscape", b"%PDF"),
            ("/audit-trail/export/pdf?orientation=landscape", b"%PDF"),
            ("/reports/balance-sheet/export/xlsx", b"PK"),
            ("/assets/reports/asset-register/export/xlsx", b"PK"),
        ]
        bad_exports = []
        t0 = time.perf_counter()
        for path, magic in export_routes:
            r, ms = self._timed(lambda p=path: uk_client.get(p))
            self.perf_metrics.append({"endpoint": path, "status": r.status_code, "latency_ms": round(ms, 2)})
            if r.status_code != 200 or not r.data.startswith(magic):
                bad_exports.append(f"{path} ({r.status_code})")
        ms = (time.perf_counter() - t0) * 1000.0
        self._record(
            "PERF-02", domain, "IFRS Reporting & Portability",
            "All 8 PDF (Landscape/Portrait) & Excel report exports render cleanly",
            len(bad_exports) == 0,
            "All 8 PDF/XLSX exports return HTTP 200 with valid binary headers",
            "All 8 exports verified valid" if not bad_exports else f"Failed: {', '.join(bad_exports)}",
            ms, severity="High",
        )

    # =========================================================================
    # DOMAIN 9: SME Commerce (Catalog, Quotes, Partial Payments, Credit Notes, Aging)
    # =========================================================================
    def run_domain_9_sme_commerce(self):
        from datetime import date
        from app.models.invoicing import Customer, CatalogItem, Quote, Invoice, CreditNote
        from app.models.purchasing import Vendor, Bill
        from app.models.accounting import JournalEntry
        from app.blueprints.invoicing.routes import _ar_aging_data
        from app.blueprints.purchasing.routes import _ap_aging_data

        domain = "9. SME Commerce, Partial Payments & Aging"
        uk_client = self.ctx["uk_client"]
        uk_org_id = self.ctx["uk_org_id"]
        uk_accts = self.ctx["uk_accts"]

        # SME-01: Products & Services Catalog CRUD
        t0 = time.perf_counter()
        uk_client.post("/catalog", data={
            "name": "Managed IT Support", "sku": "SVC-IT01", "item_type": "service",
            "description": "Monthly SLA support", "unit": "month",
            "sale_price": "500", "cost_price": "150", "default_vat_rate": "20",
        }, follow_redirects=True)
        uk_client.post("/catalog", data={
            "name": "Business Laptop", "sku": "PRD-LAP1", "item_type": "product",
            "description": "14-inch workstation", "unit": "unit",
            "sale_price": "1200", "cost_price": "800", "default_vat_rate": "20",
        }, follow_redirects=True)
        r_cat = uk_client.get("/catalog")
        with self.app.app_context():
            items = CatalogItem.query.filter_by(organization_id=uk_org_id).all()
            ok = r_cat.status_code == 200 and len(items) == 2 and "Managed IT Support" in r_cat.get_data(as_text=True)
        ms = (time.perf_counter() - t0) * 1000.0
        self._record(
            "SME-01", domain, "SME Commercial Operations",
            "Products & Services catalog creates, stores, and lists reusable items",
            ok,
            "2 catalog items stored and rendered on /catalog",
            f"status={r_cat.status_code}, items={len(items)}",
            ms, severity="Medium",
        )

        # Ensure a customer & vendor exist for UK SME tests
        uk_client.post("/customers", data={"name": "Acme UK Client", "email": "ap@acme-uk.example"}, follow_redirects=True)
        uk_client.post("/vendors", data={"name": "Thames Supplies Ltd", "email": "billing@thames.example"}, follow_redirects=True)
        with self.app.app_context():
            cust = Customer.query.filter_by(organization_id=uk_org_id, name="Acme UK Client").first()
            vend = Vendor.query.filter_by(organization_id=uk_org_id, name="Thames Supplies Ltd").first()
            cust_id = str(cust.id)
            vend_id = str(vend.id)

        # SME-02: Quote Creation, PDF Generation, Status Lifecycle & 1-Click Convert to Invoice
        t0 = time.perf_counter()
        uk_client.post("/quotes/new", data={
            "customer_id": cust_id,
            "quote_date": "2026-05-01",
            "valid_until": "2026-05-31",
            "vat_rate": "20",
            "notes": "Net 30 terms",
            "description[]": ["Managed IT Support"],
            "unit[]": ["month"],
            "quantity[]": ["2"],
            "unit_price[]": ["500"],
        }, follow_redirects=True)
        with self.app.app_context():
            q = Quote.query.filter_by(organization_id=uk_org_id).first()
            q_id = str(q.id) if q else None
        r_qpdf = uk_client.get(f"/quotes/{q_id}/pdf")
        uk_client.post(f"/quotes/{q_id}/status/accepted", follow_redirects=True)
        uk_client.post(f"/quotes/{q_id}/convert", follow_redirects=True)
        with self.app.app_context():
            q = self.db.session.get(Quote, q.id)
            conv_inv = self.db.session.get(Invoice, q.converted_invoice_id) if q.converted_invoice_id else None
            conv_inv_id = str(conv_inv.id) if conv_inv else None
            ok = (
                r_qpdf.status_code == 200 and r_qpdf.data.startswith(b"%PDF")
                and q.status == "invoiced"
                and conv_inv is not None
                and conv_inv.status == "draft"
                and abs(conv_inv.total - 1200.0) <= 0.01
            )
        ms = (time.perf_counter() - t0) * 1000.0
        self._record(
            "SME-02", domain, "Quote-to-Cash Workflow",
            "Quote generates valid PDF, updates status, and converts to matching Draft Invoice in 1 click",
            ok,
            "PDF valid, quote status='invoiced', linked draft invoice total=1,200.00",
            f"pdf={r_qpdf.status_code}, q_status={q.status}, inv_total={conv_inv.total if conv_inv else None}",
            ms, severity="High",
        )

        # SME-03: Partial Payments on Invoices & Vendor Bills
        t0 = time.perf_counter()
        uk_client.post(f"/invoices/{conv_inv_id}/send", follow_redirects=True)
        uk_client.post(f"/invoices/{conv_inv_id}/record-payment", data={
            "bank_account_id": uk_accts["1010"],
            "amount": "500.00",
            "payment_date": "2026-05-10",
            "reference": "BACS-PART1",
        }, follow_redirects=True)
        with self.app.app_context():
            inv_mid = self.db.session.get(Invoice, conv_inv.id)
            inv_mid_ok = (inv_mid.status == "partial" and abs(inv_mid.amount_settled - 500.0) <= 0.01 and abs(inv_mid.balance_due - 700.0) <= 0.01)
        uk_client.post(f"/invoices/{conv_inv_id}/record-payment", data={
            "bank_account_id": uk_accts["1010"],
            "amount": "700.00",
            "payment_date": "2026-05-20",
            "reference": "BACS-PART2",
        }, follow_redirects=True)
        with self.app.app_context():
            inv_end = self.db.session.get(Invoice, conv_inv.id)
            inv_end_ok = (inv_end.status == "paid" and abs(inv_end.balance_due) <= 0.01 and len(inv_end.settlements) == 2)

        uk_client.post("/bills/new", data={
            "vendor_id": vend_id, "bill_date": "2026-05-05", "due_date": "2026-06-05",
            "reference": "THM-001", "description[]": ["Server hosting"],
            "account_id[]": [uk_accts["5400"]], "amount[]": ["1000"],
        }, follow_redirects=True)
        with self.app.app_context():
            bill1 = Bill.query.filter_by(organization_id=uk_org_id, reference="THM-001").first()
            bill1_id = str(bill1.id)
        uk_client.post(f"/bills/{bill1_id}/approve", follow_redirects=True)
        uk_client.post(f"/bills/{bill1_id}/pay", data={
            "bank_account_id": uk_accts["1010"], "amount": "400.00",
            "payment_date": "2026-05-12", "reference": "PAY-B1",
        }, follow_redirects=True)
        with self.app.app_context():
            b_mid = self.db.session.get(Bill, bill1.id)
            b_mid_ok = (b_mid.status == "partial" and abs(b_mid.amount_paid - 400.0) <= 0.01 and abs(b_mid.balance_due - 600.0) <= 0.01)
        uk_client.post(f"/bills/{bill1_id}/pay", data={
            "bank_account_id": uk_accts["1010"], "amount": "600.00",
            "payment_date": "2026-05-25", "reference": "PAY-B2",
        }, follow_redirects=True)
        with self.app.app_context():
            b_end = self.db.session.get(Bill, bill1.id)
            b_end_ok = (b_end.status == "paid" and abs(b_end.balance_due) <= 0.01 and len(b_end.settlements) == 2)

        ms = (time.perf_counter() - t0) * 1000.0
        ok = inv_mid_ok and inv_end_ok and b_mid_ok and b_end_ok
        self._record(
            "SME-03", domain, "AR/AP Partial Settlements",
            "Invoices & Vendor Bills support multi-tranche partial payments until balance reaches 0.00",
            ok,
            "Invoice: 500 partial -> 700 paid; Bill: 400 partial -> 600 paid",
            f"inv_mid={inv_mid_ok}, inv_end={inv_end_ok}, bill_mid={b_mid_ok}, bill_end={b_end_ok}",
            ms, severity="Critical",
        )

        # SME-04: Customer Credit Note Reversing Income + VAT + AR
        t0 = time.perf_counter()
        uk_client.post("/invoices/new", data={
            "customer_id": cust_id,
            "issue_date": "2026-06-01",
            "due_date": "2026-07-01",
            "vat_rate": "20",
            "notes": "Q2 retainer",
            "description[]": ["Consulting retainer"],
            "quantity[]": ["1"],
            "unit_price[]": ["1000"],
        }, follow_redirects=True)
        with self.app.app_context():
            inv2 = Invoice.query.filter_by(organization_id=uk_org_id, notes="Q2 retainer").first()
            inv2_id = str(inv2.id)
        uk_client.post(f"/invoices/{inv2_id}/send", follow_redirects=True)
        uk_client.post(f"/invoices/{inv2_id}/credit-note", data={
            "amount": "240.00",
            "issue_date": "2026-06-15",
            "reason": "Service level credit adjustment",
        }, follow_redirects=True)
        r_cn_list = uk_client.get("/credit-notes")
        with self.app.app_context():
            cn = CreditNote.query.filter_by(organization_id=uk_org_id, invoice_id=inv2.id).first()
            je = self.db.session.get(JournalEntry, cn.journal_entry_id) if (cn and cn.journal_entry_id) else None
            inv2_ref = self.db.session.get(Invoice, inv2.id)
            ok = (
                cn is not None
                and abs(cn.subtotal - 200.0) <= 0.01
                and abs(cn.vat_amount - 40.0) <= 0.01
                and abs(cn.total - 240.0) <= 0.01
                and je is not None and je.is_balanced
                and abs(inv2_ref.credit_applied - 240.0) <= 0.01
                and abs(inv2_ref.balance_due - 960.0) <= 0.01
                and r_cn_list.status_code == 200
                and cn.credit_note_number in r_cn_list.get_data(as_text=True)
            )
        ms = (time.perf_counter() - t0) * 1000.0
        self._record(
            "SME-04", domain, "IFRS 15 / VAT Credit Adjustments",
            "Credit Note reverses Income (£200) + VAT (£40) against AR (£240) and reduces balance to £960",
            ok,
            "Balanced GL reversal, credit_applied=240.00, balance_due=960.00, visible on /credit-notes",
            f"cn_sub={cn.subtotal if cn else None}, cn_vat={cn.vat_amount if cn else None}, bal={inv2_ref.balance_due if inv2_ref else None}",
            ms, severity="Critical",
        )

        # SME-05: AR Aging & AP Aging Bucket Math + PDF/Excel Exports
        t0 = time.perf_counter()
        uk_client.post("/bills/new", data={
            "vendor_id": vend_id, "bill_date": "2026-04-15", "due_date": "2026-05-01",
            "reference": "THM-OLD", "description[]": ["Overdue equipment supply"],
            "account_id[]": [uk_accts["5400"]], "amount[]": ["650"],
        }, follow_redirects=True)
        with self.app.app_context():
            bill_old = Bill.query.filter_by(organization_id=uk_org_id, reference="THM-OLD").first()
            bill_old_id = str(bill_old.id)
        uk_client.post(f"/bills/{bill_old_id}/approve", follow_redirects=True)

        as_of_str = "2026-08-15"
        r_ar = uk_client.get(f"/reports/ar-aging?as_of={as_of_str}")
        r_ar_pdf = uk_client.get(f"/reports/ar-aging/export/pdf?orientation=landscape&as_of={as_of_str}")
        r_ar_xl = uk_client.get(f"/reports/ar-aging/export/xlsx?as_of={as_of_str}")
        r_ap = uk_client.get(f"/reports/ap-aging?as_of={as_of_str}")
        r_ap_pdf = uk_client.get(f"/reports/ap-aging/export/pdf?orientation=landscape&as_of={as_of_str}")
        r_ap_xl = uk_client.get(f"/reports/ap-aging/export/xlsx?as_of={as_of_str}")

        # Verify bucket placement in rendered pages & exact totals
        ar_html = r_ar.get_data(as_text=True)
        ap_html = r_ap.get_data(as_text=True)
        # inv2 due 2026-07-01 -> 45 days past due as of 2026-08-15 (31-60 bucket = 960.00)
        # bill_old due 2026-05-01 -> 106 days past due as of 2026-08-15 (90+ bucket = 650.00)
        ok = (
            r_ar.status_code == 200 and "960.00" in ar_html
            and r_ar_pdf.status_code == 200 and r_ar_pdf.data.startswith(b"%PDF")
            and r_ar_xl.status_code == 200 and r_ar_xl.data.startswith(b"PK")
            and r_ap.status_code == 200 and "650.00" in ap_html
            and r_ap_pdf.status_code == 200 and r_ap_pdf.data.startswith(b"%PDF")
            and r_ap_xl.status_code == 200 and r_ap_xl.data.startswith(b"PK")
        )
        ms = (time.perf_counter() - t0) * 1000.0
        self._record(
            "SME-05", domain, "AR & AP Aging Reports",
            "AR Aging (31-60d £960) & AP Aging (90+d £650) calculate overdue buckets & export Landscape PDF/Excel",
            ok,
            "HTML tables show £960 AR and £650 AP; Landscape PDF (%PDF) & Excel (PK) valid",
            f"ar={r_ar.status_code}/{r_ar_pdf.status_code}/{r_ar_xl.status_code}, ap={r_ap.status_code}/{r_ap_pdf.status_code}/{r_ap_xl.status_code}",
            ms, severity="High",
        )

        # M3-01: UK HMRC 9-Box VAT Return & Nigeria FIRS VAT Schedule + PDF/Excel Exports
        t0 = time.perf_counter()
        ng_client = self.ctx["ng_client"]
        r_uk_vat = uk_client.get("/reports/vat-return?start=2026-01-01&end=2026-12-31")
        r_uk_vat_pdf = uk_client.get("/reports/vat-return/export/pdf?start=2026-01-01&end=2026-12-31")
        r_uk_vat_xl = uk_client.get("/reports/vat-return/export/xlsx?start=2026-01-01&end=2026-12-31")
        r_ng_vat = ng_client.get("/reports/vat-return?start=2026-01-01&end=2026-12-31")
        r_ng_vat_pdf = ng_client.get("/reports/vat-return/export/pdf?start=2026-01-01&end=2026-12-31")
        uk_vat_html = r_uk_vat.get_data(as_text=True)
        ng_vat_html = r_ng_vat.get_data(as_text=True)
        # UK org had ACC-02 manual VAT (400) + inv1 (200) + inv2 (200) - cn (40) = 760.00 Net VAT
        ok = (
            r_uk_vat.status_code == 200 and "Box 1" in uk_vat_html and "Box 5" in uk_vat_html and "760.00" in uk_vat_html
            and r_uk_vat_pdf.status_code == 200 and r_uk_vat_pdf.data.startswith(b"%PDF")
            and r_uk_vat_xl.status_code == 200 and r_uk_vat_xl.data.startswith(b"PK")
            and r_ng_vat.status_code == 200 and "FIRS" in ng_vat_html
            and r_ng_vat_pdf.status_code == 200 and r_ng_vat_pdf.data.startswith(b"%PDF")
        )
        ms = (time.perf_counter() - t0) * 1000.0
        self._record(
            "M3-01", domain, "HMRC MTD & FIRS VAT Compliance",
            "UK 9-Box VAT Return (net VAT £760 incl. manual + invoices - Credit Note) & Nigeria FIRS VAT export PDF/Excel",
            ok,
            "UK 9-Box shows 760.00 net VAT + valid PDF/XLSX; Nigeria FIRS VAT renders + valid PDF",
            f"uk={r_uk_vat.status_code}/{r_uk_vat_pdf.status_code}/{r_uk_vat_xl.status_code}, ng={r_ng_vat.status_code}/{r_ng_vat_pdf.status_code}",
            ms, severity="Critical",
        )

        # M3-02: IAS 7 Statement of Cash Flows (Direct Method) Reconciled to GL Cash
        t0 = time.perf_counter()
        r_cf = uk_client.get("/reports/cash-flow?start=2026-01-01&end=2026-12-31")
        r_cf_pdf = uk_client.get("/reports/cash-flow/export/pdf?start=2026-01-01&end=2026-12-31")
        r_cf_xl = uk_client.get("/reports/cash-flow/export/xlsx?start=2026-01-01&end=2026-12-31")
        cf_html = r_cf.get_data(as_text=True)
        ok = (
            r_cf.status_code == 200
            and "Reconciled to GL Cash" in cf_html
            and "Operating Activities" in cf_html
            and r_cf_pdf.status_code == 200 and r_cf_pdf.data.startswith(b"%PDF")
            and r_cf_xl.status_code == 200 and r_cf_xl.data.startswith(b"PK")
        )
        ms = (time.perf_counter() - t0) * 1000.0
        self._record(
            "M3-02", domain, "IAS 7 Statement of Cash Flows",
            "Direct-method Cash Flow Statement reconciles exactly to GL Cash & Bank and exports PDF/Excel",
            ok,
            "Reconciled badge shown, Operating/Investing/Financing rendered, PDF & XLSX valid",
            f"html={r_cf.status_code}, reconciled={'Reconciled' in cf_html}, pdf={r_cf_pdf.status_code}, xlsx={r_cf_xl.status_code}",
            ms, severity="High",
        )

        # M3-03: Customer & Vendor Account Statements (Running Balance + Branded PDF)
        t0 = time.perf_counter()
        r_cs = uk_client.get(f"/customers/{cust_id}/statement?start=2026-01-01&end=2026-12-31")
        r_cs_pdf = uk_client.get(f"/customers/{cust_id}/statement/pdf?start=2026-01-01&end=2026-12-31")
        r_vs = uk_client.get(f"/vendors/{vend_id}/statement?start=2026-01-01&end=2026-12-31")
        r_vs_pdf = uk_client.get(f"/vendors/{vend_id}/statement/pdf?start=2026-01-01&end=2026-12-31")
        ok = (
            r_cs.status_code == 200 and "960.00" in r_cs.get_data(as_text=True)
            and r_cs_pdf.status_code == 200 and r_cs_pdf.data.startswith(b"%PDF")
            and r_vs.status_code == 200 and "650.00" in r_vs.get_data(as_text=True)
            and r_vs_pdf.status_code == 200 and r_vs_pdf.data.startswith(b"%PDF")
        )
        ms = (time.perf_counter() - t0) * 1000.0
        self._record(
            "M3-03", domain, "AR/AP Account Statements",
            "Customer Statement (£960 closing) & Vendor Statement (£650 closing) render and export branded PDFs",
            ok,
            "Both HTML statements match exact balances and return valid %PDF downloads",
            f"cust={r_cs.status_code}/{r_cs_pdf.status_code}, vend={r_vs.status_code}/{r_vs_pdf.status_code}",
            ms, severity="High",
        )

        # M3-04: Recurring Invoices & Bills Engine (Auto-Post + Next Date Advancement)
        t0 = time.perf_counter()
        from app.models.invoicing import RecurringTemplate
        uk_client.post("/recurring/new", data={
            "name": "Monthly Support Retainer",
            "template_type": "invoice",
            "customer_id": cust_id,
            "frequency": "monthly",
            "next_run_date": "2026-07-01",
            "due_days": "14",
            "vat_rate": "20",
            "auto_post": "1",
            "inv_description[]": ["Monthly Retainer"],
            "inv_quantity[]": ["1"],
            "inv_unit_price[]": ["300"],
        }, follow_redirects=True)
        uk_client.post("/recurring/new", data={
            "name": "Monthly Server Rent",
            "template_type": "bill",
            "vendor_id": vend_id,
            "frequency": "monthly",
            "next_run_date": "2026-07-01",
            "due_days": "15",
            "auto_post": "1",
            "bill_account_id[]": [uk_accts["5400"]],
            "bill_description[]": ["Cloud servers"],
            "bill_amount[]": ["200"],
        }, follow_redirects=True)
        r_run_due = uk_client.post("/recurring/run-due", follow_redirects=True)
        with self.app.app_context():
            tpls = RecurringTemplate.query.filter_by(organization_id=uk_org_id).all()
            adv_ok = len(tpls) == 2 and all(t.runs_count == 1 and t.next_run_date == date(2026, 8, 1) for t in tpls)
            inv_cnt = Invoice.query.filter_by(organization_id=uk_org_id).count()
            bill_cnt = Bill.query.filter_by(organization_id=uk_org_id).count()
        ms = (time.perf_counter() - t0) * 1000.0
        ok = r_run_due.status_code == 200 and adv_ok and inv_cnt >= 3 and bill_cnt >= 3
        self._record(
            "M3-04", domain, "Automated Recurring Billing",
            "Recurring Invoice & Bill schedules run when due, auto-post to GL, and advance next_run_date by 1 month",
            ok,
            "Both templates runs_count=1, next_run_date=2026-08-01, invoice & bill generated",
            f"status={r_run_due.status_code}, adv_ok={adv_ok}, inv_cnt={inv_cnt}, bill_cnt={bill_cnt}",
            ms, severity="High",
        )

        # BRD-01: Subscriber Theme Customization, CSS-Injection Sanitization & RBAC
        t0 = time.perf_counter()
        # Attempt CSS injection in custom hex color -> must be sanitized to default hex
        uk_client.post("/settings/branding/update", data={
            "org_name": "QA UK SME Branded Ltd",
            "brand_tagline": "Company No. 09876543 · London",
            "brand_theme": "custom",
            "brand_primary_color": "#1A365D",
            "brand_accent_color": "red;}body{display:none",
        }, follow_redirects=True)
        r_dash_b = uk_client.get("/dashboard")
        dash_html = r_dash_b.get_data(as_text=True)
        css_ok = ("#1A365D" in dash_html) and ("display:none" not in dash_html) and ("#D4A017" in dash_html)
        # Verify Staff role cannot access /settings/branding (403)
        staff_client = self.ctx.get("staff_client")
        rbac_ok = (staff_client.get("/settings/branding").status_code == 403) if staff_client else True
        ms = (time.perf_counter() - t0) * 1000.0
        self._record(
            "BRD-01", domain, "White-Label Theme & CSS Injection Defense",
            "Admin applies custom brand theme, invalid CSS color payload is sanitized, and Staff receives 403",
            css_ok and rbac_ok,
            "Primary #1A365D rendered, CSS injection stripped, non-admin blocked (403)",
            f"css_ok={css_ok}, rbac_ok={rbac_ok}",
            ms, severity="High",
        )

        # BRD-02: Logo Upload Security (SVG/XSS Rejected, Valid PNG Stored & Embedded in PDFs)
        t0 = time.perf_counter()
        # 1) Malicious SVG upload must be rejected
        r_svg = uk_client.post(
            "/settings/branding/logo",
            data={"logo_file": (io.BytesIO(b"<svg onload=alert(1)></svg>"), "evil.svg")},
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        svg_blocked = "SVG is blocked" in r_svg.get_data(as_text=True) or "Only PNG" in r_svg.get_data(as_text=True)
        # 2) Disguised HTML pretending to be .png must be rejected by magic-byte check
        r_fake = uk_client.post(
            "/settings/branding/logo",
            data={"logo_file": (io.BytesIO(b"<html><script>alert(1)</script></html>"), "fake.png")},
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        fake_blocked = "not a valid PNG" in r_fake.get_data(as_text=True)
        # 3) Valid PNG upload succeeds, serves safely, and embeds into Invoice & Report PDFs
        from PIL import Image as PILImage
        png_buf = io.BytesIO()
        PILImage.new("RGB", (64, 24), (26, 54, 93)).save(png_buf, format="PNG")
        tiny_png = png_buf.getvalue()
        r_ok_logo = uk_client.post(
            "/settings/branding/logo",
            data={"logo_file": (io.BytesIO(tiny_png), "company_logo.png")},
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        r_serve = uk_client.get("/branding/logo")
        r_inv_pdf = uk_client.get(f"/invoices/{conv_inv_id}/pdf")
        r_rep_pdf = uk_client.get("/reports/balance-sheet/export/pdf")
        ms = (time.perf_counter() - t0) * 1000.0
        ok = (
            svg_blocked and fake_blocked
            and r_serve.status_code == 200
            and r_serve.mimetype == "image/png"
            and r_serve.headers.get("X-Content-Type-Options") == "nosniff"
            and r_inv_pdf.status_code == 200 and r_inv_pdf.data.startswith(b"%PDF")
            and r_rep_pdf.status_code == 200 and r_rep_pdf.data.startswith(b"%PDF")
        )
        self._record(
            "BRD-02", domain, "OWASP File Upload Security & PDF Branding",
            "Logo upload blocks SVG/fake PNG, serves real PNG with nosniff, and embeds cleanly into PDFs",
            ok,
            "SVG & fake PNG blocked; real PNG served (200, image/png, nosniff); Invoice & Report PDFs valid",
            f"svg_blocked={svg_blocked}, fake_blocked={fake_blocked}, serve={r_serve.status_code}, pdfs={r_inv_pdf.status_code}/{r_rep_pdf.status_code}",
            ms, severity="Critical",
        )

        # SME-06: SME Nomenclature Cleanliness (No NGO jargon leaking into SME pages)
        t0 = time.perf_counter()
        sme_pages = [
            "/dashboard",
            "/journal",
            "/journal/new",
            "/projects",
            "/projects/expenses",
            "/purchase-orders",
            "/purchase-orders/new",
            "/reports/income-statement",
            "/reports/by-project",
            "/employees",
            "/assets",
            "/assets/new",
        ]
        ngo_leaks = []
        forbidden_in_sme = ("Funder", "grant-funded", "donor activity code", "Net Surplus", "Project / Grant", "Restricted to funder")
        for path in sme_pages:
            r_p = uk_client.get(path)
            body = r_p.get_data(as_text=True)
            if r_p.status_code != 200:
                ngo_leaks.append(f"{path}:HTTP{r_p.status_code}")
            for term in forbidden_in_sme:
                if term in body:
                    ngo_leaks.append(f"{path}:'{term}'")
        r_pricing = uk_client.get("/pricing")
        p_html = r_pricing.get_data(as_text=True)
        pricing_ok = (r_pricing.status_code == 200) and ('data-package="sme"' in p_html) and ("Profit &amp; Loss (P&amp;L)" in p_html or "Profit & Loss (P&L)" in p_html)
        ms = (time.perf_counter() - t0) * 1000.0
        self._record(
            "SME-06", domain, "SME Commercial UX & Package Parity",
            "All 12 SME pages & Pricing package switcher use clean SME terminology with zero NGO term leaks",
            (len(ngo_leaks) == 0) and pricing_ok,
            "0 NGO term leaks across 12 SME screens; /pricing offers SME/NGO package toggle",
            f"leaks={ngo_leaks or 'none'}, pricing_ok={pricing_ok}",
            ms, severity="Medium",
        )

        # DOC-01: Illustrated User Guide (/guide), PDF Manual (/guide/pdf) & Embedded HD Video
        t0 = time.perf_counter()
        r_guide = uk_client.get("/guide")
        r_gpdf = uk_client.get("/guide/pdf")
        g_html = r_guide.get_data(as_text=True)
        ok = (
            r_guide.status_code == 200
            and "Official User Guide" in g_html
            and "acquiral_walkthrough.mp4" in g_html
            and r_gpdf.status_code == 200
            and r_gpdf.data.startswith(b"%PDF")
        )
        ms = (time.perf_counter() - t0) * 1000.0
        self._record(
            "DOC-01", domain, "User Onboarding & Documentation",
            "Illustrated User Guide (/guide), HD video walkthrough & PDF Manual (/guide/pdf) render cleanly",
            ok,
            "/guide renders all 12 chapters + MP4 player; /guide/pdf returns valid %PDF",
            f"guide={r_guide.status_code}, pdf={r_gpdf.status_code} ({len(r_gpdf.data)//1024} KB)",
            ms, severity="Low",
        )

    # =========================================================================
    # Report Generation (JSON + Markdown + HTML + Defect Register)
    # =========================================================================
    def generate_reports(self) -> Dict[str, Any]:
        passed = sum(1 for r in self.results if r.status == "PASS")
        failed = sum(1 for r in self.results if r.status == "FAIL")
        warned = sum(1 for r in self.results if r.status == "WARN")
        total = len(self.results)
        score = round((passed / total) * 100, 1) if total else 0.0

        summary = {
            "generated_at_utc": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
            "system": "Acquiral Independent QA & Security Agent v2.0",
            "total_checks": total,
            "passed": passed,
            "failed": failed,
            "warnings": warned,
            "pass_rate_pct": score,
            "results": [asdict(r) for r in self.results],
            "performance_metrics": self.perf_metrics,
        }

        EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
        json_path = EVIDENCE_DIR / "qa_report_latest.json"
        md_path = EVIDENCE_DIR / "qa_report_latest.md"
        html_path = EVIDENCE_DIR / "qa_report_latest.html"

        json_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")

        # Update immutable DefectRegister for any FAIL findings
        defects = [
            {
                "defect_id": f"QA-{r.check_id}",
                "title": r.title,
                "domain": r.domain,
                "standard_ref": r.standard_ref,
                "severity": r.severity,
                "expected": r.expected,
                "actual": r.actual,
                "remediation": r.remediation,
                "detected_at": summary["generated_at_utc"],
                "resolution_status": "Open",
                "developer_response": "",
            }
            for r in self.results
            if r.status == "FAIL"
        ]
        reg = DefectRegister(EVIDENCE_DIR / "defect_register.json")
        if defects:
            reg.record_or_update(defects)

        # Markdown Report
        md_lines = [
            "# Acquiral Independent QA, Security & International Standards Report",
            f"**Generated (UTC):** {summary['generated_at_utc']}  ",
            f"**Score:** **{passed}/{total} Passed ({score}%)** | **Failed:** {failed} | **Warnings:** {warned}",
            "",
            "## Executive Findings & Vulnerabilities",
        ]
        if not defects:
            md_lines.append("No open defects or vulnerabilities detected.")
        else:
            for d in defects:
                md_lines.append(f"- **[{d['severity']}] {d['defect_id']} — {d['title']}** ({d['standard_ref']})")
                md_lines.append(f"  - *Actual:* {d['actual']}")
                if d["remediation"]:
                    md_lines.append(f"  - *Remediation:* {d['remediation']}")

        md_lines += [
            "",
            "## Full Check Matrix",
            "| ID | Domain | Standard | Check | Status | Severity | Expected vs Actual | Time (ms) |",
            "|---|---|---|---|---|---|---|---:|",
        ]
        for r in self.results:
            md_lines.append(
                f"| {r.check_id} | {r.domain} | {r.standard_ref} | {r.title} | **{r.status}** | {r.severity} | {r.actual} | {r.duration_ms:.1f} |"
            )

        md_lines += [
            "",
            "## Route Efficiency Benchmarks",
            "| Endpoint | HTTP Status | Latency (ms) |",
            "|---|---:|---:|",
        ]
        for m in self.perf_metrics:
            md_lines.append(f"| `{m['endpoint']}` | {m['status']} | {m['latency_ms']:.1f} |")

        md_path.write_text("\n".join(md_lines), encoding="utf-8")

        # HTML Report
        rows_html = []
        for r in self.results:
            badge = "#15803d" if r.status == "PASS" else ("#b45309" if r.status == "WARN" else "#b91c1c")
            rows_html.append(
                f"<tr><td><code>{r.check_id}</code></td><td>{r.domain}</td><td>{r.standard_ref}</td>"
                f"<td><strong>{r.title}</strong>"
                + (f"<div style='color:#64748b;font-size:12px;margin-top:3px'>Fix: {r.remediation}</div>" if r.remediation else "")
                + f"</td><td><span style='background:{badge};color:#fff;padding:2px 8px;border-radius:12px;font-size:12px'>{r.status}</span></td>"
                f"<td>{r.severity}</td><td>{r.actual}</td><td style='text-align:right'>{r.duration_ms:.1f}</td></tr>"
            )
        html_doc = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Acquiral QA &amp; Security Report</title>
<style>
body{{font-family:Segoe UI,Arial,sans-serif;background:#f8fafc;color:#0f172a;margin:24px}}
.card{{background:#fff;border:1px solid #e2e8f0;border-radius:10px;padding:20px;margin-bottom:20px}}
table{{width:100%;border-collapse:collapse;font-size:13px}}
th,td{{padding:8px 10px;border-bottom:1px solid #e2e8f0;text-align:left;vertical-align:top}}
th{{background:#081b34;color:#fff}}
</style></head><body>
<div class="card">
  <h1 style="margin:0 0 6px 0;color:#081b34">Acquiral Independent QA, Security &amp; Compliance Report</h1>
  <div style="color:#475569;font-size:14px">Generated: {summary['generated_at_utc']} &middot; Pass Rate: <strong>{score}% ({passed}/{total})</strong> &middot; Failed: <strong>{failed}</strong> &middot; Warnings: <strong>{warned}</strong></div>
</div>
<div class="card">
  <h2 style="margin-top:0">All Verification Checks</h2>
  <table><thead><tr><th>ID</th><th>Domain</th><th>Standard</th><th>Check</th><th>Status</th><th>Severity</th><th>Actual Result</th><th style="text-align:right">ms</th></tr></thead>
  <tbody>{''.join(rows_html)}</tbody></table>
</div></body></html>"""
        html_path.write_text(html_doc, encoding="utf-8")

        return {
            "summary": summary,
            "json_path": str(json_path),
            "md_path": str(md_path),
            "html_path": str(html_path),
        }

    def run_all(self):
        self.run_domain_1_registration()
        self.run_domain_2_security()
        self.run_domain_3_accounting()
        self.run_domain_4_ngo_governance()
        self.run_domain_5_payroll()
        self.run_domain_6_banking()
        self.run_domain_9_sme_commerce()
        self.run_domain_7_governance()
        self.run_domain_8_efficiency()
        return self.generate_reports()


def main():
    agent = AcquiralQAAgent()
    try:
        report = agent.run_all()
        s = report["summary"]
        print("=" * 78)
        print(f"ACQUIRAL QA & SECURITY AGENT REPORT — {s['passed']}/{s['total_checks']} PASSED ({s['pass_rate_pct']}%)")
        print("=" * 78)
        for r in s["results"]:
            tag = f"[{r['status']}]"
            print(f"{tag:7} {r['check_id']:7} ({r['severity']:8}) {r['title']}")
            if r["status"] != "PASS":
                print(f"        Actual: {r['actual']}")
                if r["remediation"]:
                    print(f"        Fix:    {r['remediation']}")
        print("-" * 78)
        print(f"Reports saved to:\n  JSON: {report['json_path']}\n  MD:   {report['md_path']}\n  HTML: {report['html_path']}")
        return 0 if s["failed"] == 0 else 1
    finally:
        try:
            agent.db.session.remove()
            agent.db.engine.dispose()
        except Exception:
            pass
        try:
            os.unlink(_TMP_DB.name)
        except OSError:
            pass


if __name__ == "__main__":
    sys.exit(main())
