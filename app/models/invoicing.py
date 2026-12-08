import uuid
from datetime import date

from sqlalchemy.dialects.postgresql import UUID
from app.extensions import db
from app.models.tenant import TenantScopedMixin

INVOICE_STATUSES = ["draft", "sent", "partial", "paid", "void"]
QUOTE_STATUSES = ["draft", "sent", "accepted", "declined", "invoiced"]
ITEM_TYPES = ["service", "product"]

# Nigeria's standard VAT rate. Kept as a per-invoice field (not a
# constant) so an org can zero it out for VAT-exempt income if needed,
# rather than baking 7.5% in as the only option.
DEFAULT_VAT_RATE = 7.5


class Customer(TenantScopedMixin, db.Model):
    """A commercial/service client Acquiral invoices -- deliberately
    separate from Funder (which represents a donor/grantor an NGO's
    project income comes from, tracked via journal entries + projects,
    not invoices)."""
    __tablename__ = "customers"
    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name = db.Column(db.String(150), nullable=False)
    email = db.Column(db.String(150))
    phone = db.Column(db.String(50))
    address = db.Column(db.Text)
    notes = db.Column(db.Text)
    active = db.Column(db.Boolean, default=True)

    invoices = db.relationship("Invoice", backref="customer", lazy=True)

    __table_args__ = (db.UniqueConstraint("organization_id", "name", name="uq_customer_org_name"),)


class Invoice(TenantScopedMixin, db.Model):
    __tablename__ = "invoices"
    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    invoice_number = db.Column(db.String(30), nullable=False)
    customer_id = db.Column(UUID(as_uuid=True), db.ForeignKey("customers.id"), nullable=False)
    issue_date = db.Column(db.Date, nullable=False, default=date.today)
    due_date = db.Column(db.Date)
    currency = db.Column(db.String(3), default="NGN")
    vat_rate = db.Column(db.Float, default=DEFAULT_VAT_RATE)
    status = db.Column(db.String(20), default="draft")
    notes = db.Column(db.Text)
    created_at = db.Column(db.DateTime, server_default=db.func.now())
    created_by = db.Column(UUID(as_uuid=True), db.ForeignKey("users.id"), nullable=True)

    # Set when the invoice is sent (posts Dr Accounts Receivable / Cr
    # Service Income + VAT Payable) and when payment is recorded (posts
    # Dr Bank or Cash / Cr Accounts Receivable). Kept separate so a paid
    # invoice's audit trail shows both postings distinctly, the same way
    # payroll_runs.journal_entry_id works for a single posting.
    sent_journal_entry_id = db.Column(UUID(as_uuid=True), db.ForeignKey("journal_entries.id"), nullable=True)
    payment_journal_entry_id = db.Column(UUID(as_uuid=True), db.ForeignKey("journal_entries.id"), nullable=True)
    paid_date = db.Column(db.Date)

    lines = db.relationship("InvoiceLine", backref="invoice", cascade="all, delete-orphan", lazy=True)
    settlements = db.relationship(
        "InvoiceSettlement", backref="invoice", cascade="all, delete-orphan",
        order_by="InvoiceSettlement.payment_date.asc(), InvoiceSettlement.created_at.asc()", lazy=True,
    )
    credit_notes = db.relationship(
        "CreditNote", backref="invoice",
        order_by="CreditNote.issue_date.asc()", lazy=True,
    )

    __table_args__ = (db.UniqueConstraint("organization_id", "invoice_number", name="uq_invoice_org_number"),)

    @property
    def subtotal(self):
        return round(sum(l.amount for l in self.lines), 2)

    @property
    def vat_amount(self):
        return round(self.subtotal * (self.vat_rate or 0) / 100, 2)

    @property
    def total(self):
        return round(self.subtotal + self.vat_amount, 2)

    @property
    def amount_settled(self):
        return round(sum((s.amount or 0.0) for s in self.settlements), 2)

    @property
    def credit_applied(self):
        return round(sum((c.total or 0.0) for c in self.credit_notes if c.status == "issued"), 2)

    @property
    def amount_paid(self):
        if self.settlements or self.credit_notes:
            return round(self.amount_settled + self.credit_applied, 2)
        return self.total if self.status == "paid" else 0.0

    @property
    def balance_due(self):
        if self.status == "void":
            return 0.0
        return max(0.0, round(self.total - self.amount_paid, 2))

    @property
    def is_overdue(self):
        return self.status in ("sent", "partial") and self.balance_due > 0 and self.due_date and self.due_date < date.today()


class InvoiceLine(TenantScopedMixin, db.Model):
    __tablename__ = "invoice_lines"
    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    invoice_id = db.Column(UUID(as_uuid=True), db.ForeignKey("invoices.id"), nullable=False)
    description = db.Column(db.String(300), nullable=False)
    quantity = db.Column(db.Float, default=1.0)
    unit_price = db.Column(db.Float, default=0.0)

    @property
    def amount(self):
        return round((self.quantity or 0) * (self.unit_price or 0), 2)


def next_invoice_number(organization_id):
    """Sequential per-org invoice numbers (INV-0001, INV-0002, ...).
    Counts existing invoices for this org rather than keeping a separate
    counter row -- simple and correct for this app's usage pattern (one
    admin/small team creating invoices interactively, not high-concurrency
    batch creation), with the UniqueConstraint above as a backstop against
    a genuine race."""
    count = Invoice.query.filter_by(organization_id=organization_id).count()
    return f"INV-{count + 1:04d}"


class InvoiceSettlement(TenantScopedMixin, db.Model):
    """Records a partial or full payment received against an Invoice."""
    __tablename__ = "invoice_settlements"
    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    invoice_id = db.Column(UUID(as_uuid=True), db.ForeignKey("invoices.id"), nullable=False)
    payment_date = db.Column(db.Date, nullable=False, default=date.today)
    amount = db.Column(db.Float, nullable=False)
    bank_account_id = db.Column(UUID(as_uuid=True), db.ForeignKey("accounts.id"), nullable=False)
    exchange_rate = db.Column(db.Float, default=1.0, nullable=False)
    reference = db.Column(db.String(100))
    notes = db.Column(db.String(300))
    journal_entry_id = db.Column(UUID(as_uuid=True), db.ForeignKey("journal_entries.id"), nullable=True)
    created_by = db.Column(UUID(as_uuid=True), db.ForeignKey("users.id"), nullable=True)
    created_at = db.Column(db.DateTime, server_default=db.func.now())

    bank_account = db.relationship("Account")


class CatalogItem(TenantScopedMixin, db.Model):
    """Reusable Products & Services catalog item for Quotes, Invoices, POs, and Bills."""
    __tablename__ = "catalog_items"
    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    sku = db.Column(db.String(40), nullable=True)
    name = db.Column(db.String(150), nullable=False)
    item_type = db.Column(db.String(20), nullable=False, default="service")  # 'service' | 'product'
    description = db.Column(db.String(300))
    unit = db.Column(db.String(40), nullable=True)
    sale_price = db.Column(db.Float, default=0.0, nullable=False)
    cost_price = db.Column(db.Float, default=0.0, nullable=False)
    income_account_id = db.Column(UUID(as_uuid=True), db.ForeignKey("accounts.id"), nullable=True)
    expense_account_id = db.Column(UUID(as_uuid=True), db.ForeignKey("accounts.id"), nullable=True)
    default_vat_rate = db.Column(db.Float, nullable=True)
    active = db.Column(db.Boolean, default=True, nullable=False)

    income_account = db.relationship("Account", foreign_keys=[income_account_id])
    expense_account = db.relationship("Account", foreign_keys=[expense_account_id])

    __table_args__ = (db.UniqueConstraint("organization_id", "name", name="uq_catalog_item_org_name"),)


class Quote(TenantScopedMixin, db.Model):
    """Sales Quote / Estimate that can be sent to a customer and converted into an Invoice."""
    __tablename__ = "quotes"
    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    quote_number = db.Column(db.String(30), nullable=False)
    customer_id = db.Column(UUID(as_uuid=True), db.ForeignKey("customers.id"), nullable=False)
    quote_date = db.Column(db.Date, nullable=False, default=date.today)
    valid_until = db.Column(db.Date)
    currency = db.Column(db.String(3), default="NGN")
    vat_rate = db.Column(db.Float, default=DEFAULT_VAT_RATE)
    status = db.Column(db.String(20), default="draft", nullable=False)
    notes = db.Column(db.Text)
    converted_invoice_id = db.Column(UUID(as_uuid=True), db.ForeignKey("invoices.id"), nullable=True)
    created_at = db.Column(db.DateTime, server_default=db.func.now())
    created_by = db.Column(UUID(as_uuid=True), db.ForeignKey("users.id"), nullable=True)

    customer = db.relationship("Customer")
    converted_invoice = db.relationship("Invoice", foreign_keys=[converted_invoice_id])
    lines = db.relationship("QuoteLine", backref="quote", cascade="all, delete-orphan", lazy=True)

    __table_args__ = (db.UniqueConstraint("organization_id", "quote_number", name="uq_quote_org_number"),)

    @property
    def subtotal(self):
        return round(sum(l.amount for l in self.lines), 2)

    @property
    def vat_amount(self):
        return round(self.subtotal * (self.vat_rate or 0) / 100, 2)

    @property
    def total(self):
        return round(self.subtotal + self.vat_amount, 2)


class QuoteLine(TenantScopedMixin, db.Model):
    __tablename__ = "quote_lines"
    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    quote_id = db.Column(UUID(as_uuid=True), db.ForeignKey("quotes.id"), nullable=False)
    description = db.Column(db.String(300), nullable=False)
    unit = db.Column(db.String(40), nullable=True)
    quantity = db.Column(db.Float, default=1.0)
    unit_price = db.Column(db.Float, default=0.0)

    @property
    def amount(self):
        return round((self.quantity or 0) * (self.unit_price or 0), 2)


def next_quote_number(organization_id):
    count = Quote.query.filter_by(organization_id=organization_id).count()
    return f"QT-{count + 1:04d}"


class CreditNote(TenantScopedMixin, db.Model):
    """Customer Credit Note that cleanly reverses revenue (+ VAT) and reduces Accounts Receivable."""
    __tablename__ = "credit_notes"
    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    credit_note_number = db.Column(db.String(30), nullable=False)
    invoice_id = db.Column(UUID(as_uuid=True), db.ForeignKey("invoices.id"), nullable=False)
    customer_id = db.Column(UUID(as_uuid=True), db.ForeignKey("customers.id"), nullable=False)
    issue_date = db.Column(db.Date, nullable=False, default=date.today)
    reason = db.Column(db.String(300), nullable=False)
    currency = db.Column(db.String(3), default="NGN")
    subtotal = db.Column(db.Float, nullable=False, default=0.0)
    vat_rate = db.Column(db.Float, nullable=False, default=0.0)
    vat_amount = db.Column(db.Float, nullable=False, default=0.0)
    total = db.Column(db.Float, nullable=False, default=0.0)
    status = db.Column(db.String(20), nullable=False, default="issued")
    journal_entry_id = db.Column(UUID(as_uuid=True), db.ForeignKey("journal_entries.id"), nullable=True)
    created_at = db.Column(db.DateTime, server_default=db.func.now())
    created_by = db.Column(UUID(as_uuid=True), db.ForeignKey("users.id"), nullable=True)

    customer = db.relationship("Customer")

    __table_args__ = (db.UniqueConstraint("organization_id", "credit_note_number", name="uq_credit_note_org_number"),)


def next_credit_note_number(organization_id):
    count = CreditNote.query.filter_by(organization_id=organization_id).count()
    return f"CN-{count + 1:04d}"


RECURRING_FREQUENCIES = ("weekly", "monthly", "quarterly", "annually")


def _add_months(d: date, months: int) -> date:
    """Adds `months` calendar months to date `d`, clamping day to month end."""
    import calendar
    month_idx = (d.month - 1) + months
    year = d.year + month_idx // 12
    month = (month_idx % 12) + 1
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(d.day, last_day))


class RecurringTemplate(TenantScopedMixin, db.Model):
    """Schedule template that generates recurring Customer Invoices or Vendor Bills."""
    __tablename__ = "recurring_templates"
    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name = db.Column(db.String(150), nullable=False)
    template_type = db.Column(db.String(20), nullable=False, default="invoice")  # 'invoice' | 'bill'
    customer_id = db.Column(UUID(as_uuid=True), db.ForeignKey("customers.id"), nullable=True)
    vendor_id = db.Column(UUID(as_uuid=True), db.ForeignKey("vendors.id"), nullable=True)
    frequency = db.Column(db.String(20), nullable=False, default="monthly")
    next_run_date = db.Column(db.Date, nullable=False, default=date.today)
    end_date = db.Column(db.Date, nullable=True)
    due_days = db.Column(db.Integer, nullable=False, default=30)
    vat_rate = db.Column(db.Float, nullable=False, default=0.0)
    currency = db.Column(db.String(3), default="NGN")
    lines_json = db.Column(db.Text, nullable=False, default="[]")
    notes = db.Column(db.Text, nullable=True)
    auto_post = db.Column(db.Boolean, nullable=False, default=False)
    active = db.Column(db.Boolean, nullable=False, default=True)
    runs_count = db.Column(db.Integer, nullable=False, default=0)
    last_run_at = db.Column(db.DateTime, nullable=True)
    created_by = db.Column(UUID(as_uuid=True), db.ForeignKey("users.id"), nullable=True)
    created_at = db.Column(db.DateTime, server_default=db.func.now())

    customer = db.relationship("Customer")
    vendor = db.relationship("Vendor")

    @property
    def parsed_lines(self):
        import json
        try:
            return json.loads(self.lines_json or "[]")
        except Exception:
            return []

    @property
    def estimated_total(self):
        lines = self.parsed_lines
        if self.template_type == "bill":
            return round(sum(float(l.get("amount") or 0) for l in lines), 2)
        sub = sum(float(l.get("quantity") or 0) * float(l.get("unit_price") or 0) for l in lines)
        return round(sub * (1.0 + (self.vat_rate or 0.0) / 100.0), 2)

    @property
    def is_due(self):
        if not self.active:
            return False
        if self.end_date and self.next_run_date > self.end_date:
            return False
        return self.next_run_date <= date.today()

    def advance_next_date(self):
        from datetime import timedelta
        if self.frequency == "weekly":
            nxt = self.next_run_date + timedelta(days=7)
        elif self.frequency == "quarterly":
            nxt = _add_months(self.next_run_date, 3)
        elif self.frequency == "annually":
            nxt = _add_months(self.next_run_date, 12)
        else:
            nxt = _add_months(self.next_run_date, 1)
        self.next_run_date = nxt
        if self.end_date and self.next_run_date > self.end_date:
            self.active = False
