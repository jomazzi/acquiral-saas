import uuid
from datetime import date, datetime

from flask import Blueprint, render_template, request, redirect, url_for, flash
from flask_login import login_required, current_user

from app.extensions import db
from app.models.accounting import Account, JournalEntry, JournalLine
from app.models.banking import (
    BankStatementImport,
    BankTransaction,
    ReconciliationDifference,
    get_or_create_suspense_account,
)
from app.banking.statement_parser import parse_statement, StatementParseError

banking_bp = Blueprint("banking", __name__, url_prefix="/banking")


def _parse_uuid(val):
    if not val:
        return None
    if isinstance(val, uuid.UUID):
        return val
    try:
        return uuid.UUID(str(val))
    except (ValueError, AttributeError, TypeError):
        return None


@banking_bp.route("/")
@login_required
def bank_accounts():
    """Landing page: one row per cash/bank account with its unmatched
    transaction count, so the user picks which account's statement to
    import or reconcile."""
    accounts = Account.query.filter_by(is_cash_or_bank=True, active=True).order_by(Account.code).all()
    counts = {}
    for a in accounts:
        counts[a.id] = BankTransaction.query.filter_by(bank_account_id=a.id, status="unmatched").count()
    return render_template("banking/accounts.html", accounts=accounts, counts=counts)


@banking_bp.route("/<uuid:account_id>/import", methods=["GET", "POST"])
@login_required
def import_statement(account_id):
    account = Account.query.filter_by(id=account_id, is_cash_or_bank=True).first_or_404()

    if request.method == "POST":
        f = request.files.get("statement_file")
        if not f or not f.filename:
            flash("Choose a CSV, Excel, or PDF statement file to upload.", "error")
            return redirect(url_for("banking.import_statement", account_id=account_id))

        try:
            rows = parse_statement(f.filename, f.read())
        except StatementParseError as e:
            flash(str(e), "error")
            return redirect(url_for("banking.import_statement", account_id=account_id))

        batch = BankStatementImport(
            organization_id=current_user.organization_id,
            bank_account_id=account.id, original_filename=f.filename,
            imported_by=current_user.id, row_count=len(rows),
        )
        db.session.add(batch)
        db.session.flush()

        for r in rows:
            db.session.add(BankTransaction(
                organization_id=current_user.organization_id,
                import_id=batch.id, bank_account_id=account.id,
                txn_date=r["date"], description=r["description"], amount=r["amount"],
                status="unmatched",
            ))
        db.session.commit()
        flash(f"Imported {len(rows)} transaction(s) from {f.filename}.", "success")
        return redirect(url_for("banking.reconcile", account_id=account_id))

    return render_template("banking/import_form.html", account=account)


@banking_bp.route("/<uuid:account_id>/reconcile")
@login_required
def reconcile(account_id):
    account = Account.query.filter_by(id=account_id, is_cash_or_bank=True).first_or_404()
    unmatched = (BankTransaction.query.filter_by(bank_account_id=account_id, status="unmatched")
                 .order_by(BankTransaction.txn_date).all())
    matched = (BankTransaction.query.filter_by(bank_account_id=account_id, status="matched")
               .order_by(BankTransaction.txn_date.desc()).limit(25).all())
    ignored_count = BankTransaction.query.filter_by(bank_account_id=account_id, status="ignored").count()

    # Journal lines against this account not yet linked to any bank
    # transaction -- candidates the user can match an unmatched bank row
    # against, instead of creating a brand-new journal entry for it.
    already_matched_ids = [
        bt.matched_journal_line_id for bt in
        BankTransaction.query.filter(BankTransaction.matched_journal_line_id.isnot(None)).all()
    ]
    candidates_q = JournalLine.query.filter_by(account_id=account_id)
    if already_matched_ids:
        candidates_q = candidates_q.filter(~JournalLine.id.in_(already_matched_ids))
    candidate_lines = candidates_q.order_by(JournalLine.id.desc()).all()

    # Non-bank accounts, for the "create a new journal entry" side of a
    # match (e.g. bank charges, an unrecorded deposit).
    other_accounts = Account.query.filter(Account.id != account_id, Account.active.is_(True)) \
        .order_by(Account.code).all()

    # General ledger balance for this bank account (Assets: debit increases, credit decreases)
    all_lines = JournalLine.query.filter_by(account_id=account_id).all()
    ledger_balance = round(sum((l.debit or 0.0) - (l.credit or 0.0) for l in all_lines), 2)

    # Statement balance (can be provided via query param, e.g. from entered statement, or calculated from imported transactions)
    stmt_param = request.args.get("statement_balance")
    if stmt_param is not None:
        try:
            statement_balance = round(float(stmt_param), 2)
        except (ValueError, TypeError):
            statement_balance = ledger_balance
    else:
        # Default: sum of transactions or ledger balance
        all_txns = BankTransaction.query.filter_by(bank_account_id=account_id).all()
        if all_txns:
            statement_balance = round(sum(t.amount for t in all_txns), 2)
        else:
            statement_balance = ledger_balance

    reconciliation_difference = round(statement_balance - ledger_balance, 2)
    suspense_account = get_or_create_suspense_account(current_user.organization_id)

    pending_differences = (
        ReconciliationDifference.query.filter_by(bank_account_id=account_id, status="pending_approval")
        .order_by(ReconciliationDifference.created_at.desc())
        .all()
    )
    recent_differences = (
        ReconciliationDifference.query.filter(
            ReconciliationDifference.bank_account_id == account_id,
            ReconciliationDifference.status != "pending_approval"
        )
        .order_by(ReconciliationDifference.created_at.desc())
        .limit(10)
        .all()
    )

    return render_template(
        "banking/reconcile.html",
        account=account,
        unmatched=unmatched,
        matched=matched,
        ignored_count=ignored_count,
        candidate_lines=candidate_lines,
        other_accounts=other_accounts,
        ledger_balance=ledger_balance,
        statement_balance=statement_balance,
        reconciliation_difference=reconciliation_difference,
        suspense_account=suspense_account,
        pending_differences=pending_differences,
        recent_differences=recent_differences,
    )


@banking_bp.route("/<uuid:account_id>/post-difference-suspense", methods=["POST"])
@login_required
def post_difference_suspense(account_id):
    """Post difference to suspense: Enforces Requirement D-03 / DEF-001.
    Blocks posting to suspense unless a documented explanation is provided,
    and stages the variance for dual-control approval (preparer cannot self-approve)."""
    account = Account.query.filter_by(id=account_id, is_cash_or_bank=True).first_or_404()

    try:
        statement_balance = round(float(request.form.get("statement_balance", 0.0)), 2)
        ledger_balance = round(float(request.form.get("ledger_balance", 0.0)), 2)
    except (ValueError, TypeError):
        flash("Invalid statement or ledger balance.", "error")
        return redirect(url_for("banking.reconcile", account_id=account_id))

    diff_val = round(statement_balance - ledger_balance, 2)
    if diff_val == 0:
        flash("Reconciliation difference is zero. No variance to post to suspense.", "info")
        return redirect(url_for("banking.reconcile", account_id=account_id))

    explanation = request.form.get("explanation", "").strip()

    # DEF-001 / Requirement D-03: Block posting to suspense until an explanation is entered
    if not explanation:
        flash("The system requires a documented explanation and approval before a difference is posted.", "error")
        return redirect(url_for("banking.reconcile", account_id=account_id, statement_balance=statement_balance))

    suspense_acc = get_or_create_suspense_account(current_user.organization_id)

    # Record the reconciliation difference in pending_approval status.
    # Direct posting to suspense without dual-control review is blocked.
    diff = ReconciliationDifference(
        organization_id=current_user.organization_id,
        bank_account_id=account.id,
        statement_balance=statement_balance,
        ledger_balance=ledger_balance,
        difference_amount=diff_val,
        suspense_account_id=suspense_acc.id,
        explanation=explanation,
        preparer_id=current_user.id,
        status="pending_approval",
    )
    db.session.add(diff)
    db.session.commit()

    flash(
        f"Reconciliation difference of {account.symbol}{diff_val:,.2f} recorded with documented explanation. "
        "Per Requirement D-03, posting to suspense SUS-118 is blocked until an approver other than the preparer signs off.",
        "warning",
    )
    return redirect(url_for("banking.reconcile", account_id=account_id, statement_balance=statement_balance))


@banking_bp.route("/suspense/<uuid:diff_id>/approve", methods=["POST"])
@login_required
def approve_suspense_difference(diff_id):
    """Dual-control sign-off: Approver must be distinct from preparer."""
    diff = ReconciliationDifference.query.filter_by(id=diff_id).first_or_404()

    if diff.status != "pending_approval":
        flash("This reconciliation difference is not pending review.", "error")
        return redirect(url_for("banking.reconcile", account_id=diff.bank_account_id))

    # DEF-001 Segregation of Duties: Block if approver is the preparer
    if diff.preparer_id == current_user.id:
        flash("Dual control violation: Preparer cannot approve their own reconciliation difference. An independent approver must sign off.", "error")
        return redirect(url_for("banking.reconcile", account_id=diff.bank_account_id))

    if not (current_user.is_finance_manager or current_user.is_director or current_user.is_admin):
        flash("Unauthorized: Only an independent reviewer (Finance Manager, Director, or Admin) can sign off on reconciliation differences.", "error")
        return redirect(url_for("banking.reconcile", account_id=diff.bank_account_id))

    org_id = current_user.organization_id
    amt = abs(diff.difference_amount)
    memo = f"Reconciliation variance posted to SUS-118 — {diff.explanation}"

    # If statement > ledger (diff > 0): Debit Bank, Credit Suspense
    # If statement < ledger (diff < 0): Credit Bank, Debit Suspense
    if diff.difference_amount > 0:
        bank_line = JournalLine(organization_id=org_id, account_id=diff.bank_account_id, debit=amt, credit=0, description=memo)
        suspense_line = JournalLine(organization_id=org_id, account_id=diff.suspense_account_id, debit=0, credit=amt, description=memo)
    else:
        bank_line = JournalLine(organization_id=org_id, account_id=diff.bank_account_id, debit=0, credit=amt, description=memo)
        suspense_line = JournalLine(organization_id=org_id, account_id=diff.suspense_account_id, debit=amt, credit=0, description=memo)

    entry = JournalEntry(
        organization_id=org_id,
        entry_date=date.today(),
        memo=memo,
        reference="REC-SUS-118",
        source="reconciliation_suspense",
        created_by=diff.preparer_id,
        lines=[bank_line, suspense_line],
    )
    db.session.add(entry)
    db.session.flush()

    diff.status = "approved_posted"
    diff.approver_id = current_user.id
    diff.approved_at = datetime.utcnow()
    diff.journal_entry_id = entry.id
    db.session.commit()

    flash(
        f"Reconciliation difference of {amt:,.2f} approved by independent reviewer {current_user.full_name or current_user.username} and posted to SUS-118.",
        "success",
    )
    return redirect(url_for("banking.reconcile", account_id=diff.bank_account_id))


@banking_bp.route("/suspense/<uuid:diff_id>/reject", methods=["POST"])
@login_required
def reject_suspense_difference(diff_id):
    """Rejection of suspense variance posting."""
    diff = ReconciliationDifference.query.filter_by(id=diff_id).first_or_404()

    if diff.preparer_id == current_user.id:
        flash("Dual control violation: Preparer cannot reject their own submission.", "error")
        return redirect(url_for("banking.reconcile", account_id=diff.bank_account_id))

    if not (current_user.is_finance_manager or current_user.is_director or current_user.is_admin):
        flash("Unauthorized: Only an independent reviewer can reject reconciliation differences.", "error")
        return redirect(url_for("banking.reconcile", account_id=diff.bank_account_id))

    diff.status = "rejected"
    diff.approver_id = current_user.id
    diff.approved_at = datetime.utcnow()
    db.session.commit()

    flash("Reconciliation difference submission was rejected.", "info")
    return redirect(url_for("banking.reconcile", account_id=diff.bank_account_id))


@banking_bp.route("/transactions/<uuid:txn_id>/match-existing", methods=["POST"])
@login_required
def match_existing(txn_id):
    """Links an unmatched bank transaction to an EXISTING, already-posted
    journal line for the same account (e.g. a payment already recorded
    manually before the statement arrived) -- no new journal entry, just
    the reconciliation link."""
    txn = BankTransaction.query.filter_by(id=txn_id).first_or_404()
    if txn.status != "unmatched":
        flash("This transaction is no longer unmatched.", "error")
        return redirect(url_for("banking.reconcile", account_id=txn.bank_account_id))

    line_id = _parse_uuid(request.form.get("journal_line_id"))
    line = JournalLine.query.filter_by(id=line_id, account_id=txn.bank_account_id).first() if line_id else None
    if not line:
        flash("Choose a journal line to match against.", "error")
        return redirect(url_for("banking.reconcile", account_id=txn.bank_account_id))
    if BankTransaction.query.filter_by(matched_journal_line_id=line.id).first():
        flash("That journal line is already matched to another transaction.", "error")
        return redirect(url_for("banking.reconcile", account_id=txn.bank_account_id))

    txn.matched_journal_line_id = line.id
    txn.status = "matched"
    db.session.commit()
    flash("Matched to the existing journal entry.", "success")
    return redirect(url_for("banking.reconcile", account_id=txn.bank_account_id))


@banking_bp.route("/transactions/<uuid:txn_id>/match-new", methods=["POST"])
@login_required
def match_new(txn_id):
    """Creates a brand-new journal entry from a bank transaction that has
    no existing counterpart in the books yet (bank charges, interest,
    an unrecorded deposit) and matches the bank line to the bank-side
    JournalLine it just created. A deposit (amount > 0) debits the bank
    account and credits the chosen contra account; a withdrawal (amount
    < 0) credits the bank account and debits the contra account."""
    txn = BankTransaction.query.filter_by(id=txn_id).first_or_404()
    if txn.status != "unmatched":
        flash("This transaction is no longer unmatched.", "error")
        return redirect(url_for("banking.reconcile", account_id=txn.bank_account_id))

    contra_id = _parse_uuid(request.form.get("contra_account_id"))
    contra_account = Account.query.filter_by(id=contra_id).first() if contra_id else None
    if not contra_account:
        flash("Choose which account this transaction affects.", "error")
        return redirect(url_for("banking.reconcile", account_id=txn.bank_account_id))

    memo = request.form.get("memo", "").strip() or txn.description
    org_id = current_user.organization_id
    amount = abs(txn.amount)

    if txn.amount > 0:
        bank_line = JournalLine(organization_id=org_id, account_id=txn.bank_account_id, debit=amount, credit=0, description=memo)
        contra_line = JournalLine(organization_id=org_id, account_id=contra_account.id, debit=0, credit=amount, description=memo)
    else:
        bank_line = JournalLine(organization_id=org_id, account_id=txn.bank_account_id, debit=0, credit=amount, description=memo)
        contra_line = JournalLine(organization_id=org_id, account_id=contra_account.id, debit=amount, credit=0, description=memo)

    entry = JournalEntry(
        organization_id=org_id, entry_date=txn.txn_date, memo=memo,
        reference=None, source="bank_reconciliation", created_by=current_user.id,
        lines=[bank_line, contra_line],
    )
    db.session.add(entry)
    db.session.flush()

    txn.matched_journal_line_id = bank_line.id
    txn.status = "matched"
    db.session.commit()
    flash("Posted a new journal entry and matched it to this transaction.", "success")
    return redirect(url_for("banking.reconcile", account_id=txn.bank_account_id))


@banking_bp.route("/transactions/<uuid:txn_id>/ignore", methods=["POST"])
@login_required
def ignore_txn(txn_id):
    """For duplicate rows, or statement lines that don't belong in the
    books at all (e.g. an informational balance line the parser
    mistakenly picked up)."""
    txn = BankTransaction.query.filter_by(id=txn_id).first_or_404()
    if txn.status == "unmatched":
        txn.status = "ignored"
        db.session.commit()
        flash("Transaction ignored.", "success")
    return redirect(url_for("banking.reconcile", account_id=txn.bank_account_id))


@banking_bp.route("/transactions/<uuid:txn_id>/unmatch", methods=["POST"])
@login_required
def unmatch_txn(txn_id):
    """Undo a match or an ignore, WITHOUT touching any journal entry that
    may have been created -- reconciliation links can be freely undone;
    real accounting entries are reversed through the Journal, not by
    deleting them here."""
    txn = BankTransaction.query.filter_by(id=txn_id).first_or_404()
    txn.matched_journal_line_id = None
    txn.status = "unmatched"
    db.session.commit()
    flash("Transaction returned to unmatched.", "success")
    return redirect(url_for("banking.reconcile", account_id=txn.bank_account_id))
