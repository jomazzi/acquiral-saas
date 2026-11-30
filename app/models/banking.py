import uuid
from sqlalchemy.dialects.postgresql import UUID
from app.extensions import db
from app.models.tenant import TenantScopedMixin

BANK_TXN_STATUSES = ["unmatched", "matched", "ignored"]
DIFF_STATUSES = ["pending_approval", "approved_posted", "rejected"]


def get_or_create_suspense_account(organization_id):
    """Retrieves or creates the default suspense account SUS-118 for variance bookings."""
    from app.models.accounting import Account
    acc = Account.query.filter_by(organization_id=organization_id, code="SUS-118").first()
    if not acc:
        acc = Account.query.filter(Account.organization_id == organization_id, Account.name.ilike("%suspense%")).first()
    if not acc:
        acc = Account(
            organization_id=organization_id,
            code="SUS-118",
            name="Suspense Account",
            type="Liability",
            active=True,
        )
        db.session.add(acc)
        db.session.flush()
    return acc


class ReconciliationDifference(TenantScopedMixin, db.Model):
    """Tracks bank reconciliation variances between the statement balance
    and general ledger, enforcing strict segregation of duties (SoD) and
    mandatory documented explanation before posting to suspense (SUS-118)."""
    __tablename__ = "reconciliation_differences"
    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    bank_account_id = db.Column(UUID(as_uuid=True), db.ForeignKey("accounts.id"), nullable=False)
    statement_balance = db.Column(db.Float, nullable=False)
    ledger_balance = db.Column(db.Float, nullable=False)
    difference_amount = db.Column(db.Float, nullable=False)
    suspense_account_id = db.Column(UUID(as_uuid=True), db.ForeignKey("accounts.id"), nullable=False)
    explanation = db.Column(db.Text, nullable=False)
    status = db.Column(db.String(30), default="pending_approval", nullable=False)

    preparer_id = db.Column(UUID(as_uuid=True), db.ForeignKey("users.id"), nullable=False)
    approver_id = db.Column(UUID(as_uuid=True), db.ForeignKey("users.id"), nullable=True)
    created_at = db.Column(db.DateTime, server_default=db.func.now())
    approved_at = db.Column(db.DateTime, nullable=True)
    journal_entry_id = db.Column(UUID(as_uuid=True), db.ForeignKey("journal_entries.id"), nullable=True)

    bank_account = db.relationship("Account", foreign_keys=[bank_account_id])
    suspense_account = db.relationship("Account", foreign_keys=[suspense_account_id])
    preparer = db.relationship("User", foreign_keys=[preparer_id])
    approver = db.relationship("User", foreign_keys=[approver_id])
    journal_entry = db.relationship("JournalEntry", foreign_keys=[journal_entry_id])


class BankStatementImport(TenantScopedMixin, db.Model):
    """One uploaded statement file. Kept mainly as an audit trail -- who
    imported what file, when, against which account -- and as the parent
    for the BankTransaction rows it produced."""
    __tablename__ = "bank_statement_imports"
    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    bank_account_id = db.Column(UUID(as_uuid=True), db.ForeignKey("accounts.id"), nullable=False)
    original_filename = db.Column(db.String(255), nullable=False)
    imported_by = db.Column(UUID(as_uuid=True), db.ForeignKey("users.id"), nullable=True)
    imported_at = db.Column(db.DateTime, server_default=db.func.now())
    row_count = db.Column(db.Integer, default=0)

    bank_account = db.relationship("Account")
    transactions = db.relationship("BankTransaction", backref="import_batch", cascade="all, delete-orphan", lazy=True)


class BankTransaction(TenantScopedMixin, db.Model):
    """A single line from an imported bank statement. `amount` is SIGNED:
    positive = money in (deposit/credit), negative = money out
    (withdrawal/debit) -- matching the sign convention the parser and the
    matching UI both use.

    Reconciliation never edits the journal transaction it matches to --
    it only records the link (`matched_journal_line_id`), or, for a bank
    line with no existing journal entry yet (bank charges, an unrecorded
    deposit), creates a brand-new journal entry and links to the new
    line it produces. Either way the journal stays the single source of
    truth for the books; this table is a reconciliation index over it."""
    __tablename__ = "bank_transactions"
    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    import_id = db.Column(UUID(as_uuid=True), db.ForeignKey("bank_statement_imports.id"), nullable=False)
    bank_account_id = db.Column(UUID(as_uuid=True), db.ForeignKey("accounts.id"), nullable=False)
    txn_date = db.Column(db.Date, nullable=False)
    description = db.Column(db.String(500))
    amount = db.Column(db.Float, nullable=False)
    status = db.Column(db.String(20), default="unmatched")  # unmatched | matched | ignored
    matched_journal_line_id = db.Column(UUID(as_uuid=True), db.ForeignKey("journal_lines.id"), nullable=True, unique=True)

    bank_account = db.relationship("Account")
    matched_journal_line = db.relationship("JournalLine")

    @property
    def is_deposit(self):
        return self.amount > 0
