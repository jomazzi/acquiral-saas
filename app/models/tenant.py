import re
import uuid
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.ext.declarative import declared_attr
from flask_login import UserMixin
from werkzeug.security import generate_password_hash, check_password_hash

from app.extensions import db


JURISDICTIONS = {
    "NG": {
        "name": "Nigeria",
        "currency": "NGN",
        "currency_symbol": "₦",
        "currency_name": "Nigerian Naira",
        "vat_rate": 7.5,
        "payroll_label": "Nigeria Tax Act 2025 (PAYE, Pension, NHF)",
    },
    "GB": {
        "name": "United Kingdom",
        "currency": "GBP",
        "currency_symbol": "£",
        "currency_name": "British Pound",
        "vat_rate": 20.0,
        "payroll_label": "UK HMRC PAYE (2026/27 Income Tax, NI, Workplace Pension, Student Loans)",
    },
}


ORG_TYPES = {
    "ngo": {
        "label": "NGO / Charity",
        "short": "NGO",
        "description": "Fund & grant accounting, restricted funds, donor reporting, and NGO payroll",
    },
    "sme": {
        "label": "SME / Business",
        "short": "SME",
        "description": "Commercial P&L, invoicing, supplier bills, VAT, payroll, and cost centres",
    },
}


BRAND_THEMES = {
    "navy_gold": {
        "label": "Acquiral Classic (Obsidian & Sunlit Gold)",
        "primary": "#141518",
        "accent": "#F4DE76",
    },
    "emerald_slate": {
        "label": "Emerald Trust (Forest & Emerald)",
        "primary": "#0F3D3E",
        "accent": "#10B981",
    },
    "royal_indigo": {
        "label": "Royal Indigo (Indigo & Amber)",
        "primary": "#1E1B4B",
        "accent": "#F59E0B",
    },
    "burgundy_gold": {
        "label": "Executive Burgundy (Burgundy & Gold)",
        "primary": "#4C1D24",
        "accent": "#D97706",
    },
    "charcoal_teal": {
        "label": "Modern Charcoal (Charcoal & Teal)",
        "primary": "#18181B",
        "accent": "#14B8A6",
    },
    "ocean_sky": {
        "label": "Ocean Corporate (Deep Blue & Sky)",
        "primary": "#0C4A6E",
        "accent": "#0EA5E9",
    },
}

_HEX_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")


def sanitize_hex_color(value, fallback):
    if value and _HEX_RE.match(value.strip()):
        return value.strip().upper()
    return fallback


def _shift_hex(hex_color, factor):
    """Lighten (factor > 1) or darken (factor < 1) a #RRGGBB hex color safely."""
    h = sanitize_hex_color(hex_color, "#081B34").lstrip("#")
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    if factor >= 1.0:
        r = min(255, int(r + (255 - r) * (factor - 1.0)))
        g = min(255, int(g + (255 - g) * (factor - 1.0)))
        b = min(255, int(b + (255 - b) * (factor - 1.0)))
    else:
        r = max(0, int(r * factor))
        g = max(0, int(g * factor))
        b = max(0, int(b * factor))
    return f"#{r:02X}{g:02X}{b:02X}"


class Organization(db.Model):
    """A tenant. Every customer of Acquiral gets one; everything else
    (accounts, employees, journal entries, ...) belongs to exactly one
    Organization via organization_id."""
    __tablename__ = "organizations"
    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name = db.Column(db.String(200), nullable=False)
    slug = db.Column(db.String(100), unique=True, nullable=False)
    created_at = db.Column(db.DateTime, server_default=db.func.now())
    active = db.Column(db.Boolean, default=True)
    # Jurisdiction & reporting currency ('NG'/'NGN' for Nigerian orgs,
    # 'GB'/'GBP' for UK orgs). Existing orgs default to NG/NGN.
    country = db.Column(db.String(2), nullable=False, default="NG", server_default="NG")
    base_currency = db.Column(db.String(3), nullable=False, default="NGN", server_default="NGN")
    # Organisation mode: 'ngo' (NGO / Charity, default) or 'sme' (SME / Commercial Business)
    org_type = db.Column(db.String(10), nullable=False, default="ngo", server_default="ngo")
    # Accounting period lock (closing date): prevents posting/editing/deleting transactions on or before this date
    books_locked_until = db.Column(db.Date, nullable=True)
    # Optional statutory / HMRC employer details (used on UK P32/FPS exports & payslips)
    paye_reference = db.Column(db.String(30), nullable=True)
    accounts_office_reference = db.Column(db.String(30), nullable=True)
    charity_number = db.Column(db.String(30), nullable=True)
    employment_allowance_claimed = db.Column(db.Boolean, nullable=False, default=False, server_default=db.text("false"))
    # A single, shared public demo tenant (see scripts/seed_demo.py) is
    # flagged here rather than detected by name/slug -- app/__init__.py's
    # before_request blocks every non-GET request for a logged-in user
    # whose organization has this set, so a visitor can explore freely
    # but can never mutate the shared demo data (no reset job needed).
    is_demo = db.Column(db.Boolean, default=False, nullable=False)

    # ---- Billing (Paystack subscriptions; see app/billing/) ----
    # Lives on Organization rather than a tenant-scoped table because the
    # webhook has to resolve an org BEFORE any tenant context exists, and
    # organizations is (like users) deliberately not row-secured.
    # billing_status: 'trialing' | 'active' | 'past_due' | 'canceled' | 'comped'
    # ('comped' = never charged: the founding tenant, demo, or anyone
    # granted free access. Existing orgs are migrated to this.)
    billing_status = db.Column(db.String(20), nullable=False, default="trialing")
    billing_email = db.Column(db.String(150))
    plan_key = db.Column(db.String(30))          # 'starter' | 'organisation'
    plan_interval = db.Column(db.String(10))     # 'monthly' | 'annual'
    plan_currency = db.Column(db.String(3))      # 'NGN' | 'USD'
    trial_ends_at = db.Column(db.DateTime)
    current_period_end = db.Column(db.DateTime)
    paystack_customer_code = db.Column(db.String(60), index=True)
    paystack_subscription_code = db.Column(db.String(60), index=True)
    paystack_email_token = db.Column(db.String(100))
    # Paddle Billing v2 (UK subscribers)
    paddle_customer_id = db.Column(db.String(80), index=True)
    paddle_subscription_id = db.Column(db.String(80), index=True)

    # ---- Subscriber Branding & Theme Customization ----
    brand_logo_filename = db.Column(db.String(255), nullable=True)
    brand_theme = db.Column(db.String(30), nullable=False, default="navy_gold", server_default="navy_gold")
    brand_primary_color = db.Column(db.String(7), nullable=True)
    brand_accent_color = db.Column(db.String(7), nullable=True)
    brand_tagline = db.Column(db.String(160), nullable=True)

    # ---- Acquiral Refer & Earn / Wallet Credits ----
    referral_code = db.Column(db.String(24), unique=True, index=True, nullable=True)
    wallet_credit_minor = db.Column(db.BigInteger, nullable=False, default=0, server_default=db.text("0"))

    @property
    def is_uk(self):
        return (self.country or "NG").upper() == "GB"

    @property
    def is_nigeria(self):
        return not self.is_uk

    @property
    def jurisdiction(self):
        return JURISDICTIONS.get((self.country or "NG").upper(), JURISDICTIONS["NG"])

    @property
    def currency_code(self):
        return self.base_currency or self.jurisdiction["currency"]

    @property
    def currency_symbol(self):
        return self.jurisdiction["currency_symbol"] if self.currency_code == self.jurisdiction["currency"] else (
            "£" if self.currency_code == "GBP" else ("₦" if self.currency_code == "NGN" else self.currency_code + " ")
        )

    @property
    def currency_name(self):
        return self.jurisdiction["currency_name"]

    @property
    def default_vat_rate(self):
        return self.jurisdiction["vat_rate"]

    @property
    def is_sme(self):
        return (self.org_type or "ngo").lower() == "sme"

    @property
    def is_ngo(self):
        return not self.is_sme

    @property
    def org_type_label(self):
        return ORG_TYPES.get((self.org_type or "ngo").lower(), ORG_TYPES["ngo"])["label"]

    @property
    def org_type_short(self):
        return ORG_TYPES.get((self.org_type or "ngo").lower(), ORG_TYPES["ngo"])["short"]

    def is_date_locked(self, txn_date):
        """True if books_locked_until is set and txn_date falls on or before the closing date."""
        if not self.books_locked_until or not txn_date:
            return False
        return txn_date <= self.books_locked_until

    def period_lock_error(self, txn_date):
        """Returns a user-facing error message if txn_date is in a locked period, else None."""
        if self.is_date_locked(txn_date):
            return (
                f"Accounting period locked: books are closed through "
                f"{self.books_locked_until.strftime('%d %b %Y')}. "
                f"Entries dated {txn_date.strftime('%d %b %Y')} cannot be posted or modified "
                f"unless an Administrator unlocks the period under Governance & Backup."
            )
        return None

    @property
    def effective_brand_colors(self):
        """Returns strictly validated #RRGGBB CSS palette tokens for this org."""
        theme_key = (self.brand_theme or "navy_gold").lower()
        if theme_key == "custom":
            primary = sanitize_hex_color(self.brand_primary_color, "#081B34")
            accent = sanitize_hex_color(self.brand_accent_color, "#D4A017")
        else:
            preset = BRAND_THEMES.get(theme_key, BRAND_THEMES["navy_gold"])
            primary = preset["primary"]
            accent = preset["accent"]
        is_default = (theme_key == "navy_gold")
        return {
            "theme": theme_key,
            "is_default": is_default,
            "primary": primary,
            "primary_800": _shift_hex(primary, 1.12),
            "primary_700": _shift_hex(primary, 1.24),
            "accent": accent,
            "accent_dark": "#8E6B10" if is_default else _shift_hex(accent, 0.84),
            "accent_soft": "#FAF2CF" if is_default else _shift_hex(accent, 1.85),
        }


USER_ROLES = {
    "admin": "Administrator",
    "director": "Director / Executive Approver",
    "finance_manager": "Finance & Admin Manager",
    "program_officer": "Program Officer",
    "user": "Staff User",
    "auditor": "Auditor (Read-Only)",
}


class User(UserMixin, db.Model):
    """Deliberately NOT row-secured (see scripts/setup_rls.sql for why:
    logging in requires looking up a user to discover their tenant, which
    would be circular if that lookup itself required tenant context to
    already be set). Isolation for this table is enforced explicitly in
    application code instead — every query against User MUST filter by
    organization_id by hand. Grep for `User.query` before adding a route."""
    __tablename__ = "users"
    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id = db.Column(UUID(as_uuid=True), db.ForeignKey("organizations.id"), nullable=False, index=True)
    username = db.Column(db.String(80), nullable=False)
    full_name = db.Column(db.String(150))
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(30), default="user")
    approval_limit = db.Column(db.Float, default=0.0, nullable=False)
    active = db.Column(db.Boolean, default=True)
    email = db.Column(db.String(150), index=True)
    # True by default so existing users and staff created by an admin are never
    # blocked; signup() sets it False when email verification is on.
    email_verified = db.Column(db.Boolean, nullable=False, default=True, server_default=db.text("true"))
    verification_sent_at = db.Column(db.DateTime)
    terms_accepted_at = db.Column(db.DateTime)
    terms_version = db.Column(db.String(20))
    show_mivon_welcome = db.Column(db.Boolean, nullable=False, default=True, server_default=db.text("true"))
    organization = db.relationship("Organization")

    # Username unique WITHIN an org only — two tenants can both have "user1".
    __table_args__ = (db.UniqueConstraint("organization_id", "username", name="uq_user_org_username"),)

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)

    @property
    def is_admin(self):
        return self.role == "admin"

    @property
    def is_director(self):
        return self.role in ("director", "admin")

    @property
    def is_finance_manager(self):
        return self.role in ("finance_manager", "admin")

    @property
    def is_program_officer(self):
        return self.role in ("program_officer", "admin")

    @property
    def is_auditor(self):
        return self.role in ("auditor", "admin")

    @property
    def role_label(self):
        return USER_ROLES.get(self.role, self.role.replace("_", " ").title())

    def can_approve(self, amount: float) -> bool:
        """Determines if this user can approve a purchase order of given amount."""
        if self.role in ("director", "admin"):
            return True
        if self.role == "finance_manager":
            return (self.approval_limit or 0.0) >= amount
        return False

    def get_id(self):
        return str(self.id)


class TenantScopedMixin:
    """Every table using this gets organization_id automatically, and MUST
    also get a matching RLS policy in scripts/setup_rls.sql — the mixin
    alone does not enforce anything; it just adds the column consistently."""

    @declared_attr
    def organization_id(cls):
        return db.Column(UUID(as_uuid=True), db.ForeignKey("organizations.id"), nullable=False, index=True)
