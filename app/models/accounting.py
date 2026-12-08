import uuid
from datetime import date
from sqlalchemy import or_
from sqlalchemy.dialects.postgresql import UUID
from app.extensions import db
from app.models.tenant import TenantScopedMixin

ACCOUNT_TYPES = ["Asset", "Liability", "Equity", "Income", "Expense"]
DEBIT_NORMAL = {"Asset", "Expense"}
CREDIT_NORMAL = {"Liability", "Equity", "Income"}

BASE_CURRENCY = "NGN"
CURRENCIES = {
    "NGN": {"symbol": "₦", "name": "Nigerian Naira"},
    "USD": {"symbol": "$", "name": "US Dollar"},
    "EUR": {"symbol": "€", "name": "Euro"},
    "GBP": {"symbol": "£", "name": "British Pound"},
}

UK_CURRENCIES = {
    "GBP": CURRENCIES["GBP"],
    "USD": CURRENCIES["USD"],
    "EUR": CURRENCIES["EUR"],
}


def org_currencies(org=None):
    """Allowed accounting & funder currencies for an organisation:
    UK organisations use GBP, USD, and EUR only (no NGN);
    Nigerian organisations use NGN, USD, EUR, and GBP."""
    if org is None:
        try:
            from flask_login import current_user
            if current_user and getattr(current_user, "is_authenticated", False):
                org = current_user.organization
        except Exception:
            org = None
    if org is not None and org.is_uk:
        return UK_CURRENCIES
    return CURRENCIES


def currency_symbol(code):
    return CURRENCIES.get(code, {}).get("symbol", code + " ")


def current_org_currency(org=None):
    """Returns (currency_code, symbol, currency_name) for the given Organization
    (or flask_login.current_user.organization when omitted), defaulting to NGN."""
    if org is None:
        try:
            from flask_login import current_user
            if current_user and getattr(current_user, "is_authenticated", False):
                org = current_user.organization
        except Exception:
            org = None
    if org is not None:
        code = org.currency_code
        info = CURRENCIES.get(code, {"symbol": code + " ", "name": code})
        return code, info["symbol"], info["name"]
    return BASE_CURRENCY, CURRENCIES[BASE_CURRENCY]["symbol"], CURRENCIES[BASE_CURRENCY]["name"]


class Funder(TenantScopedMixin, db.Model):
    __tablename__ = "funders"
    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    code = db.Column(db.String(30), nullable=True)
    name = db.Column(db.String(150), nullable=False)
    notes = db.Column(db.Text)
    is_restricted = db.Column(db.Boolean, default=False, nullable=False, server_default=db.text("false"))
    restricted_purpose = db.Column(db.String(150), nullable=True)
    grant_amount = db.Column(db.Float, default=0.0, nullable=False, server_default=db.text("0.0"))
    currency = db.Column(db.String(3), nullable=False, default=BASE_CURRENCY, server_default=BASE_CURRENCY)
    exchange_rate = db.Column(db.Float, nullable=False, default=1.0, server_default=db.text("1.0"))
    projects = db.relationship("Project", backref="funder", lazy=True)

    __table_args__ = (db.UniqueConstraint("organization_id", "name", name="uq_funder_org_name"),)

    @property
    def display_label(self):
        return f"{self.code} — {self.name}" if self.code else self.name

    @property
    def symbol(self):
        return currency_symbol(self.currency or BASE_CURRENCY)

    @property
    def grant_amount_base(self):
        """Grant allocation converted into the organisation's base currency."""
        return round((self.grant_amount or 0.0) * (self.exchange_rate or 1.0), 2)

    @property
    def fund_balance(self):
        """Current available balance for this fund (in org base currency):
        initial grant allocation (converted to base currency) plus posted
        grant income minus posted expenses tagged to this fund or its
        assigned projects."""
        project_ids = [p.id for p in self.projects]
        if project_ids:
            lines = JournalLine.query.filter(
                or_(JournalLine.funder_id == self.id, JournalLine.project_id.in_(project_ids))
            ).all()
        else:
            lines = JournalLine.query.filter_by(funder_id=self.id).all()
        income = sum(l.credit_base - l.debit_base for l in lines if l.account and l.account.type == "Income")
        expense = sum(l.debit_base - l.credit_base for l in lines if l.account and l.account.type == "Expense")
        return round(self.grant_amount_base + income - expense, 2)


class Project(TenantScopedMixin, db.Model):
    __tablename__ = "projects"
    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name = db.Column(db.String(150), nullable=False)
    funder_id = db.Column(UUID(as_uuid=True), db.ForeignKey("funders.id"), nullable=True)
    purpose = db.Column(db.String(150), nullable=True)
    is_restricted = db.Column(db.Boolean, default=False, nullable=False, server_default=db.text("false"))
    budget = db.Column(db.Float, default=0.0)
    start_date = db.Column(db.Date)
    end_date = db.Column(db.Date)
    active = db.Column(db.Boolean, default=True)

    @property
    def actual_spent(self):
        """Sum of actual expenses posted to the general ledger for this project."""
        lines = JournalLine.query.filter_by(project_id=self.id).all()
        return round(sum(l.debit_base - l.credit_base for l in lines if l.account and l.account.type == "Expense"), 2)

    @property
    def reserved_funds(self):
        """Sum of committed/encumbered funds in approved POs not yet fulfilled or billed."""
        from app.models.purchasing import PurchaseOrder
        committed_pos = PurchaseOrder.query.filter_by(
            project_id=self.id, status="approved_committed"
        ).all()
        return round(sum(p.amount for p in committed_pos), 2)

    @property
    def available_budget(self):
        """Budget minus actual expenses minus reserved PO funds."""
        return round((self.budget or 0.0) - self.actual_spent - self.reserved_funds, 2)

    def get_budget_summary(self):
        """Complete breakdown of project budget health and utilization percentages."""
        total_budget = float(self.budget or 0.0)
        spent = self.actual_spent
        reserved = self.reserved_funds
        available = self.available_budget
        spent_pct = round((spent / total_budget * 100), 1) if total_budget > 0 else 0.0
        reserved_pct = round((reserved / total_budget * 100), 1) if total_budget > 0 else 0.0
        available_pct = max(0.0, round(100.0 - spent_pct - reserved_pct, 1)) if total_budget > 0 else 0.0
        return {
            "budget": total_budget,
            "actual_spent": spent,
            "reserved_funds": reserved,
            "available_budget": available,
            "spent_pct": min(100.0, spent_pct),
            "reserved_pct": min(100.0, reserved_pct),
            "available_pct": available_pct,
            "is_overspent": available < 0,
        }


class Account(TenantScopedMixin, db.Model):
    __tablename__ = "accounts"
    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    code = db.Column(db.String(20), nullable=False)
    name = db.Column(db.String(150), nullable=False)
    type = db.Column(db.String(20), nullable=False)
    contra = db.Column(db.Boolean, default=False)
    active = db.Column(db.Boolean, default=True)
    currency = db.Column(db.String(3), default=BASE_CURRENCY)
    is_cash_or_bank = db.Column(db.Boolean, default=False)
    # Bank-identifying details, relevant only when is_cash_or_bank is set --
    # shown on the Chart of Accounts and useful for matching a physical
    # bank statement to the right ledger account at a glance. The bank's
    # own name is already part of the account name (e.g. "Zenith Bank -
    # USD Grant Account"), so it isn't duplicated as a separate field.
    account_number = db.Column(db.String(50))
    bank_branch = db.Column(db.String(150))

    # Account codes unique WITHIN an org's chart of accounts only.
    __table_args__ = (db.UniqueConstraint("organization_id", "code", name="uq_account_org_code"),)

    @property
    def normal_side(self):
        base = "debit" if self.type in DEBIT_NORMAL else "credit"
        if self.contra:
            return "credit" if base == "debit" else "debit"
        return base

    @property
    def symbol(self):
        return currency_symbol(self.currency)


def bank_overdraft_warning(account):
    """Returns a user-facing warning if a cash/bank account currently has a
    negative balance, or None when balance >= 0 (or non-bank account)."""
    if not account or not account.is_cash_or_bank:
        return None
    lines = JournalLine.query.filter_by(account_id=account.id).all()
    bal = round(sum((l.debit or 0.0) - (l.credit or 0.0) for l in lines), 2)
    if bal < 0:
        return (
            f"Note: {account.code} {account.name} is now overdrawn ({account.symbol}{bal:,.2f}). "
            f"If funds were received, post a Grant Deposit or Opening Balance journal entry "
            f"(Dr {account.code} / Cr 4000 Grant Income or 3000 Fund Balance)."
        )
    return None


class JournalEntry(TenantScopedMixin, db.Model):
    __tablename__ = "journal_entries"
    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    entry_date = db.Column(db.Date, nullable=False)
    memo = db.Column(db.String(300))
    reference = db.Column(db.String(80))
    source = db.Column(db.String(30), default="manual")
    created_by = db.Column(UUID(as_uuid=True), db.ForeignKey("users.id"), nullable=True)
    created_at = db.Column(db.DateTime, server_default=db.func.now())
    lines = db.relationship("JournalLine", backref="entry", cascade="all, delete-orphan", lazy=True)
    attachments = db.relationship("JournalAttachment", backref="entry", cascade="all, delete-orphan", lazy=True)

    @property
    def total_debit_base(self):
        return round(sum(l.debit_base for l in self.lines), 2)

    @property
    def total_credit_base(self):
        return round(sum(l.credit_base for l in self.lines), 2)

    @property
    def is_balanced(self):
        return round(self.total_debit_base - self.total_credit_base, 2) == 0


class JournalLine(TenantScopedMixin, db.Model):
    """Also tenant-scoped directly, even though it's reachable via its
    JournalEntry — belt-and-braces so RLS protects it even if a query
    reaches it without going through the parent entry."""
    __tablename__ = "journal_lines"
    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    entry_id = db.Column(UUID(as_uuid=True), db.ForeignKey("journal_entries.id"), nullable=False)
    account_id = db.Column(UUID(as_uuid=True), db.ForeignKey("accounts.id"), nullable=False)
    project_id = db.Column(UUID(as_uuid=True), db.ForeignKey("projects.id"), nullable=True)
    funder_id = db.Column(UUID(as_uuid=True), db.ForeignKey("funders.id"), nullable=True)
    debit = db.Column(db.Float, default=0.0)
    credit = db.Column(db.Float, default=0.0)
    exchange_rate = db.Column(db.Float, default=1.0)
    description = db.Column(db.String(300))

    account = db.relationship("Account")
    project = db.relationship("Project")
    funder = db.relationship("Funder")

    @property
    def debit_base(self):
        return round((self.debit or 0) * (self.exchange_rate or 1), 2)

    @property
    def credit_base(self):
        return round((self.credit or 0) * (self.exchange_rate or 1), 2)


class JournalAttachment(TenantScopedMixin, db.Model):
    """Supporting documentation (a receipt, invoice, contract, grant
    letter, etc.) attached to a journal entry -- added so an external
    auditor can find the backing document for a sampled transaction
    inside the app rather than the accountant having to separately dig
    it out of email or a filing cabinet on request.

    The actual file bytes live on disk (see app/attachments.py), named
    by a random UUID rather than the user's original filename -- this
    avoids both filename collisions between organizations sharing a
    disk and path-traversal risk from an attacker-controlled filename.
    original_filename is kept purely for display and for the name the
    browser is offered on download."""
    __tablename__ = "journal_attachments"
    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    entry_id = db.Column(UUID(as_uuid=True), db.ForeignKey("journal_entries.id"), nullable=False)
    stored_filename = db.Column(db.String(64), nullable=False)  # <uuid4>.<ext>, on disk under ATTACHMENTS_DIR/<org_id>/
    original_filename = db.Column(db.String(255), nullable=False)
    content_type = db.Column(db.String(120))
    file_size = db.Column(db.Integer)
    uploaded_by = db.Column(UUID(as_uuid=True), db.ForeignKey("users.id"), nullable=True)
    uploaded_at = db.Column(db.DateTime, server_default=db.func.now())


PROJECT_EXPENSE_STATUSES = [
    "posted",
    "pending_override_approval",
    "approved_override",
    "rejected",
]


def _normalize_purpose(text):
    if not text:
        return ""
    return " ".join(text.strip().lower().replace("&", " and ").split())


def validate_fund_restriction(funder, project):
    """Validates Requirement B-01 / DEF-002:
    Restricted funds cannot be spent outside their approved purpose or on
    unrestricted/mismatched projects without an explicit approved override.

    Returns (is_valid: bool, violation_message: str | None).
    """
    effective_funder = funder or (project.funder if project else None)
    if not effective_funder or not effective_funder.is_restricted:
        return True, None

    fund_label = effective_funder.display_label
    approved_purpose = effective_funder.restricted_purpose or "Restricted Purpose"

    if not project:
        return (
            False,
            f"Restricted fund '{fund_label}' (restricted to '{approved_purpose}') cannot be charged without an assigned restricted project.",
        )

    if project.funder_id is None or not project.is_restricted:
        return (
            False,
            f"Restricted fund '{fund_label}' (restricted to '{approved_purpose}') cannot be charged to unrestricted project '{project.name}'.",
        )

    if project.funder_id != effective_funder.id:
        return (
            False,
            f"Restricted fund '{fund_label}' (restricted to '{approved_purpose}') cannot be charged to project '{project.name}' (funded by another donor).",
        )

    fund_purpose_norm = _normalize_purpose(effective_funder.restricted_purpose)
    proj_purpose_norm = _normalize_purpose(project.purpose)
    if fund_purpose_norm and (not proj_purpose_norm or fund_purpose_norm != proj_purpose_norm):
        return (
            False,
            f"Restricted fund '{fund_label}' is restricted to '{approved_purpose}' and cannot be spent on project '{project.name}' (approved purpose: '{project.purpose or 'Unspecified'}').",
        )

    return True, None


class ProjectBudgetLine(TenantScopedMixin, db.Model):
    """Per-account budget line allocation within a Project, enabling
    pre-posting line-level overspend checks (Requirement C-02 / DEF-003)."""
    __tablename__ = "project_budget_lines"
    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    project_id = db.Column(UUID(as_uuid=True), db.ForeignKey("projects.id"), nullable=False)
    account_id = db.Column(UUID(as_uuid=True), db.ForeignKey("accounts.id"), nullable=False)
    allocated_amount = db.Column(db.Float, default=0.0, nullable=False)

    project = db.relationship("Project", backref=db.backref("budget_lines", cascade="all, delete-orphan", lazy=True))
    account = db.relationship("Account")

    __table_args__ = (db.UniqueConstraint("project_id", "account_id", name="uq_project_budget_line_proj_acct"),)

    @property
    def spent_amount(self):
        lines = JournalLine.query.filter_by(project_id=self.project_id, account_id=self.account_id).all()
        return round(sum(l.debit_base - l.credit_base for l in lines), 2)

    @property
    def reserved_amount(self):
        from app.models.purchasing import PurchaseOrder, POLine
        lines = (
            POLine.query.join(PurchaseOrder, POLine.po_id == PurchaseOrder.id)
            .filter(
                PurchaseOrder.project_id == self.project_id,
                PurchaseOrder.status == "approved_committed",
                POLine.account_id == self.account_id,
            )
            .all()
        )
        return round(sum(l.amount for l in lines), 2)

    @property
    def remaining_amount(self):
        return round((self.allocated_amount or 0.0) - self.spent_amount - self.reserved_amount, 2)


def validate_project_budget(project, account_id, amount, currency_sym=None):
    """Pre-posting budget check (Requirement C-02 / DEF-003):
    Checks line-level ProjectBudgetLine (if configured for project + account)
    and overall project.available_budget BEFORE posting any expense or journal.

    Returns (is_valid: bool, deficit: float, remaining: float | None, message: str | None).
    """
    if not project or amount <= 0:
        return True, 0.0, None, None

    sym = currency_sym or current_org_currency()[1]

    if account_id:
        line = ProjectBudgetLine.query.filter_by(project_id=project.id, account_id=account_id).first()
        if line:
            remaining = line.remaining_amount
            if round(amount - remaining, 2) > 0:
                deficit = round(amount - remaining, 2)
                acct_label = f"{line.account.code} {line.account.name}" if line.account else "Selected line"
                return (
                    False,
                    deficit,
                    remaining,
                    f"Budget line '{acct_label}' on project '{project.name}' has {sym}{remaining:,.2f} remaining. "
                    f"Requested {sym}{amount:,.2f} exceeds budget line by {sym}{deficit:,.2f}.",
                )

    if (project.budget or 0.0) > 0:
        remaining = project.available_budget
        if round(amount - remaining, 2) > 0:
            deficit = round(amount - remaining, 2)
            return (
                False,
                deficit,
                remaining,
                f"Project '{project.name}' has {sym}{remaining:,.2f} available budget remaining. "
                f"Requested {sym}{amount:,.2f} is {sym}{deficit:,.2f} over budget.",
            )

    return True, 0.0, None, None


class ProjectExpense(TenantScopedMixin, db.Model):
    """Tracks direct project expenses and enforces Requirement B-01 / DEF-002
    (fund restrictions) and Requirement C-02 / DEF-003 (pre-posting budget checks)
    before posting to the General Ledger. Non-compliant charges are blocked or
    staged as pending_override_approval until an independent reviewer approves."""
    __tablename__ = "project_expenses"
    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    project_id = db.Column(UUID(as_uuid=True), db.ForeignKey("projects.id"), nullable=False)
    funder_id = db.Column(UUID(as_uuid=True), db.ForeignKey("funders.id"), nullable=True)
    expense_account_id = db.Column(UUID(as_uuid=True), db.ForeignKey("accounts.id"), nullable=False)
    payment_account_id = db.Column(UUID(as_uuid=True), db.ForeignKey("accounts.id"), nullable=False)
    expense_date = db.Column(db.Date, nullable=False, default=date.today)
    amount = db.Column(db.Float, nullable=False)
    description = db.Column(db.String(300), nullable=False)
    reference = db.Column(db.String(80), nullable=True)
    status = db.Column(db.String(30), default="posted", nullable=False)

    is_restriction_override = db.Column(db.Boolean, default=False, nullable=False, server_default=db.text("false"))
    is_budget_override = db.Column(db.Boolean, default=False, nullable=False, server_default=db.text("false"))
    violation_reason = db.Column(db.Text, nullable=True)
    override_reason = db.Column(db.Text, nullable=True)

    preparer_id = db.Column(UUID(as_uuid=True), db.ForeignKey("users.id"), nullable=False)
    approver_id = db.Column(UUID(as_uuid=True), db.ForeignKey("users.id"), nullable=True)
    created_at = db.Column(db.DateTime, server_default=db.func.now())
    approved_at = db.Column(db.DateTime, nullable=True)
    journal_entry_id = db.Column(UUID(as_uuid=True), db.ForeignKey("journal_entries.id"), nullable=True)

    project = db.relationship("Project", foreign_keys=[project_id])
    funder = db.relationship("Funder", foreign_keys=[funder_id])
    expense_account = db.relationship("Account", foreign_keys=[expense_account_id])
    payment_account = db.relationship("Account", foreign_keys=[payment_account_id])
    preparer = db.relationship("User", foreign_keys=[preparer_id])
    approver = db.relationship("User", foreign_keys=[approver_id])
    journal_entry = db.relationship("JournalEntry", foreign_keys=[journal_entry_id])


def seed_default_accounts(organization_id, country="NG", org_type="ngo"):
    is_uk = (country or "NG").upper() == "GB"
    is_sme = (org_type or "ngo").lower() == "sme"
    base_cur = "GBP" if is_uk else BASE_CURRENCY

    if is_sme and is_uk:
        defaults = [
            ("1000", "Petty Cash", "Asset", False, True),
            ("1010", "Business Bank Account (GBP)", "Asset", False, True),
            ("1250", "Input VAT Receivable", "Asset", False, False),
            ("1300", "Inventory / Stock", "Asset", False, False),
            ("1500", "Office Equipment", "Asset", False, False),
            ("1510", "Vehicles", "Asset", False, False),
            ("1520", "Furniture & Fittings", "Asset", False, False),
            ("1530", "IT Equipment", "Asset", False, False),
            ("1540", "Land & Buildings", "Asset", False, False),
            ("1580", "Accumulated Depreciation", "Asset", True, False),
            ("2000", "Accounts Payable", "Liability", False, False),
            ("2100", "Customer Deposits / Unearned Revenue", "Liability", False, False),
            ("2200", "HMRC PAYE & NI Payable", "Liability", False, False),
            ("2210", "Workplace Pension Payable", "Liability", False, False),
            ("2225", "Student Loan Payable", "Liability", False, False),
            ("2230", "VAT Payable", "Liability", False, False),
            ("2300", "Accounts Receivable (Invoices)", "Asset", False, False),
            ("3000", "Share Capital / Owner's Capital", "Equity", False, False),
            ("3100", "Retained Earnings", "Equity", False, False),
            ("3200", "Dividends / Owner's Drawings", "Equity", True, False),
            ("4000", "Sales Revenue", "Income", False, False),
            ("4100", "Consulting & Service Revenue", "Income", False, False),
            ("4200", "Invoice Sales Income", "Income", False, False),
            ("4900", "Other Operating Income", "Income", False, False),
            ("4950", "Realized Exchange Gain", "Income", False, False),
            ("5000", "Salaries & Wages", "Expense", False, False),
            ("5010", "Employer National Insurance", "Expense", False, False),
            ("5020", "Employer Pension Contribution", "Expense", False, False),
            ("5050", "Cost of Goods Sold (COGS)", "Expense", False, False),
            ("5100", "Marketing & Advertising", "Expense", False, False),
            ("5200", "Travel & Transport", "Expense", False, False),
            ("5300", "Professional & Legal Fees", "Expense", False, False),
            ("5400", "Office Rent & Utilities", "Expense", False, False),
            ("5500", "Communications & Software", "Expense", False, False),
            ("5600", "Office Supplies", "Expense", False, False),
            ("5700", "Bank Charges & Merchant Fees", "Expense", False, False),
            ("5850", "Depreciation Expense", "Expense", False, False),
            ("5900", "Other Operating Expenses", "Expense", False, False),
            ("5950", "Realized Exchange Loss", "Expense", False, False),
        ]
    elif is_sme:
        defaults = [
            ("1000", "Petty Cash", "Asset", False, True),
            ("1010", "Business Bank Account (NGN)", "Asset", False, True),
            ("1250", "Input VAT Receivable", "Asset", False, False),
            ("1260", "Withholding Tax (WHT) Receivable", "Asset", False, False),
            ("1300", "Inventory / Stock", "Asset", False, False),
            ("1500", "Office Equipment", "Asset", False, False),
            ("1510", "Vehicles", "Asset", False, False),
            ("1520", "Furniture & Fittings", "Asset", False, False),
            ("1530", "IT Equipment", "Asset", False, False),
            ("1540", "Land & Buildings", "Asset", False, False),
            ("1580", "Accumulated Depreciation", "Asset", True, False),
            ("2000", "Accounts Payable", "Liability", False, False),
            ("2100", "Customer Deposits / Unearned Revenue", "Liability", False, False),
            ("2200", "PAYE Payable", "Liability", False, False),
            ("2210", "Pension Payable", "Liability", False, False),
            ("2220", "NHF Payable", "Liability", False, False),
            ("2230", "VAT Payable", "Liability", False, False),
            ("2240", "Withholding Tax (WHT) Payable", "Liability", False, False),
            ("2300", "Accounts Receivable (Invoices)", "Asset", False, False),
            ("3000", "Share Capital / Owner's Capital", "Equity", False, False),
            ("3100", "Retained Earnings", "Equity", False, False),
            ("3200", "Dividends / Owner's Drawings", "Equity", True, False),
            ("4000", "Sales Revenue", "Income", False, False),
            ("4100", "Consulting & Service Revenue", "Income", False, False),
            ("4200", "Invoice Sales Income", "Income", False, False),
            ("4900", "Other Operating Income", "Income", False, False),
            ("4950", "Realized Exchange Gain", "Income", False, False),
            ("5000", "Salaries & Wages", "Expense", False, False),
            ("5020", "Employer Pension Contribution", "Expense", False, False),
            ("5050", "Cost of Goods Sold (COGS)", "Expense", False, False),
            ("5100", "Marketing & Advertising", "Expense", False, False),
            ("5200", "Travel & Transport", "Expense", False, False),
            ("5300", "Professional & Legal Fees", "Expense", False, False),
            ("5400", "Office Rent, Power & Utilities", "Expense", False, False),
            ("5500", "Communications & Internet", "Expense", False, False),
            ("5600", "Office Supplies", "Expense", False, False),
            ("5700", "Bank Charges & Merchant Fees", "Expense", False, False),
            ("5850", "Depreciation Expense", "Expense", False, False),
            ("5900", "Other Operating Expenses", "Expense", False, False),
            ("5950", "Realized Exchange Loss", "Expense", False, False),
        ]
    elif is_uk:
        defaults = [
            ("1000", "Cash on Hand", "Asset", False, True),
            ("1010", "Bank Account (GBP)", "Asset", False, True),
            ("1200", "Grants Receivable", "Asset", False, False),
            ("1500", "Office Equipment", "Asset", False, False),
            ("1510", "Vehicles", "Asset", False, False),
            ("1520", "Furniture & Fittings", "Asset", False, False),
            ("1530", "IT Equipment", "Asset", False, False),
            ("1540", "Land & Buildings", "Asset", False, False),
            ("1580", "Accumulated Depreciation", "Asset", True, False),
            ("2000", "Accounts Payable", "Liability", False, False),
            ("2100", "Deferred/Unspent Grant Income", "Liability", False, False),
            ("2200", "HMRC PAYE & NI Payable", "Liability", False, False),
            ("2210", "Workplace Pension Payable", "Liability", False, False),
            ("2225", "Student Loan Payable", "Liability", False, False),
            ("2230", "VAT Payable", "Liability", False, False),
            ("2300", "Accounts Receivable (Invoices)", "Asset", False, False),
            ("3000", "Net Assets / Charity Funds", "Equity", False, False),
            ("4000", "Grant Income", "Income", False, False),
            ("4100", "Donation Income", "Income", False, False),
            ("4150", "Gift Aid Income", "Income", False, False),
            ("4200", "Service/Invoice Income", "Income", False, False),
            ("4900", "Other Income", "Income", False, False),
            ("4950", "Realized Exchange Gain", "Income", False, False),
            ("5000", "Salaries & Staff Costs", "Expense", False, False),
            ("5010", "Employer National Insurance", "Expense", False, False),
            ("5020", "Employer Pension Contribution", "Expense", False, False),
            ("5100", "Program Activities", "Expense", False, False),
            ("5200", "Travel & Transport", "Expense", False, False),
            ("5300", "Workshops & Training", "Expense", False, False),
            ("5400", "Office Rent & Utilities", "Expense", False, False),
            ("5500", "Communications & Internet", "Expense", False, False),
            ("5600", "Office Supplies", "Expense", False, False),
            ("5700", "Bank Charges", "Expense", False, False),
            ("5850", "Depreciation Expense", "Expense", False, False),
            ("5900", "Other Expenses", "Expense", False, False),
            ("5950", "Realized Exchange Loss", "Expense", False, False),
        ]
    else:
        defaults = [
            ("1000", "Cash on Hand", "Asset", False, True),
            ("1010", "Bank Account (NGN)", "Asset", False, True),
            ("1200", "Grants Receivable", "Asset", False, False),
            ("1500", "Office Equipment", "Asset", False, False),
            ("1510", "Vehicles", "Asset", False, False),
            ("1520", "Furniture & Fittings", "Asset", False, False),
            ("1530", "IT Equipment", "Asset", False, False),
            ("1540", "Land & Buildings", "Asset", False, False),
            ("1580", "Accumulated Depreciation", "Asset", True, False),
            ("2000", "Accounts Payable", "Liability", False, False),
            ("2100", "Deferred/Unspent Grant Income", "Liability", False, False),
            ("2200", "PAYE Payable", "Liability", False, False),
            ("2210", "Pension Payable", "Liability", False, False),
            ("2220", "NHF Payable", "Liability", False, False),
            ("2230", "VAT Payable", "Liability", False, False),
            ("2300", "Accounts Receivable (Invoices)", "Asset", False, False),
            ("3000", "Net Assets / Fund Balance", "Equity", False, False),
            ("4000", "Grant Income", "Income", False, False),
            ("4100", "Donation Income", "Income", False, False),
            ("4200", "Service/Invoice Income", "Income", False, False),
            ("4900", "Other Income", "Income", False, False),
            ("4950", "Realized Exchange Gain", "Income", False, False),
            ("5000", "Salaries & Staff Costs", "Expense", False, False),
            ("5020", "Employer Pension Contribution", "Expense", False, False),
            ("5100", "Program Activities", "Expense", False, False),
            ("5200", "Travel & Transport", "Expense", False, False),
            ("5300", "Workshops & Training", "Expense", False, False),
            ("5400", "Office Rent & Utilities", "Expense", False, False),
            ("5500", "Communications & Internet", "Expense", False, False),
            ("5600", "Office Supplies", "Expense", False, False),
            ("5700", "Bank Charges", "Expense", False, False),
            ("5850", "Depreciation Expense", "Expense", False, False),
            ("5900", "Other Expenses", "Expense", False, False),
            ("5950", "Realized Exchange Loss", "Expense", False, False),
        ]
    for code, name, type_, contra, is_bank in defaults:
        db.session.add(Account(organization_id=organization_id, code=code, name=name, type=type_,
                                contra=contra, is_cash_or_bank=is_bank, currency=base_cur))
    db.session.commit()
