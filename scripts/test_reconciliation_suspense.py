"""
Test Suite for TC-D-03 / DEF-001:
Reconciliation difference posted to suspense without review.
Validates:
1. Block posting to suspense if explanation is empty.
2. Enforce dual-control segregation of duties (preparer cannot self-approve).
3. Independent approver sign-off posts balanced JournalEntry to SUS-118.
"""
import os
import sys
import unittest.mock as mock
from datetime import date, datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["DATABASE_URL"] = "sqlite:///:memory:"

for mod in [
    "flask_migrate",
    "reportlab",
    "reportlab.lib",
    "reportlab.lib.colors",
    "reportlab.lib.pagesizes",
    "reportlab.lib.units",
    "reportlab.platypus",
    "reportlab.lib.styles",
    "openpyxl",
    "openpyxl.styles",
    "openpyxl.utils",
    "pdfplumber",
    "cryptography",
    "cryptography.fernet",
    "psycopg2",
    "psycopg2.extras",
]:
    if mod not in sys.modules:
        sys.modules[mod] = mock.MagicMock()

from app import create_app
from app.extensions import db
from app.models.tenant import Organization, User
from app.models.accounting import Account, JournalEntry, JournalLine
from app.models.banking import ReconciliationDifference, get_or_create_suspense_account

app = create_app()
app.config["TESTING"] = True
app.config["WTF_CSRF_ENABLED"] = False

print("\n" + "=" * 75)
print("TEST SUITE: TC-D-03 / DEF-001 — RECONCILIATION DIFFERENCES & SUSPENSE CONTROLS")
print("=" * 75)

with app.app_context():
    db.create_all()

    # Setup Tenant and Users
    org = Organization(name="African Sentinel Health", slug="ash-ngo")
    db.session.add(org)
    db.session.commit()

    preparer = User(
        organization_id=org.id, username="preparer_paul", full_name="Paul Preparer",
        role="program_officer", approval_limit=0.0
    )
    preparer.set_password("pass123")

    finance_mgr = User(
        organization_id=org.id, username="fm_fatima", full_name="Fatima Finance Manager",
        role="finance_manager", approval_limit=1_000_000.0
    )
    finance_mgr.set_password("pass123")

    admin = User(
        organization_id=org.id, username="admin_alice", full_name="Alice Admin",
        role="admin", approval_limit=0.0
    )
    admin.set_password("pass123")

    db.session.add_all([preparer, finance_mgr, admin])

    # Setup Bank Account and Suspense Account
    bank_account = Account(
        organization_id=org.id, code="1010", name="Zenith Operational Account",
        type="Asset", is_cash_or_bank=True
    )
    suspense_account = get_or_create_suspense_account(org.id)
    db.session.add(bank_account)
    db.session.commit()

    assert suspense_account.code == "SUS-118", f"Expected suspense account code SUS-118, got {suspense_account.code}"
    print("  ✓ Organization, dual-control users, bank account and SUS-118 initialized.")

    # Seed baseline ledger balance: 12,384,500.00
    ledger_target = 12_384_500.00
    capital_acc = Account(organization_id=org.id, code="3000", name="Capital Fund", type="Equity")
    db.session.add(capital_acc)
    db.session.flush()

    initial_line_bank = JournalLine(organization_id=org.id, account_id=bank_account.id, debit=ledger_target, credit=0, description="Opening Balance")
    initial_line_cap = JournalLine(organization_id=org.id, account_id=capital_acc.id, debit=0, credit=ledger_target, description="Opening Balance")
    init_entry = JournalEntry(
        organization_id=org.id, entry_date=date.today(), memo="Opening balance",
        source="manual", created_by=admin.id, lines=[initial_line_bank, initial_line_cap]
    )
    db.session.add(init_entry)
    db.session.commit()

    # Verify ledger balance calculation
    all_lines = JournalLine.query.filter_by(account_id=bank_account.id).all()
    ledger_balance = round(sum(l.debit - l.credit for l in all_lines), 2)
    assert ledger_balance == 12_384_500.00, f"Expected ledger balance 12,384,500.00, got {ledger_balance}"
    print(f"  ✓ Bank Ledger Balance verified: ₦{ledger_balance:,.2f}")

    # Calculation Basis from DEF-001: Statement balance 12,480,900.00 - ledger balance 12,384,500.00 = 96,400.00
    statement_balance = 12_480_900.00
    difference = round(statement_balance - ledger_balance, 2)
    assert difference == 96_400.00, f"Expected difference 96,400.00, got {difference}"
    print(f"  ✓ Reconciliation Difference verified: ₦{difference:,.2f} (Statement ₦{statement_balance:,.2f} - Ledger ₦{ledger_balance:,.2f})")

    # -----------------------------------------------------------------------
    # TEST 1: Posting without explanation is blocked
    # -----------------------------------------------------------------------
    print("\n[TEST 1] Verifying that posting difference without explanation is blocked...")
    client = app.test_client()

    def login(username, password="pass123"):
        client.get("/logout")
        return client.post("/login", data={"username": username, "password": password}, follow_redirects=True)

    # Login as preparer
    login("preparer_paul")

    resp = client.post(
        f"/banking/{bank_account.id}/post-difference-suspense",
        data={
            "statement_balance": statement_balance,
            "ledger_balance": ledger_balance,
            "explanation": "   ",  # whitespace only
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    # Must flash requirement error
    assert b"The system requires a documented explanation and approval before a difference is posted." in resp.data
    # Verify no suspense record was posted to general ledger
    suspense_lines = JournalLine.query.filter_by(account_id=suspense_account.id).all()
    assert len(suspense_lines) == 0, "No journal line should exist in SUS-118"
    print("  ✓ Posting to suspense blocked when explanation is empty.")

    # -----------------------------------------------------------------------
    # TEST 2: Posting with explanation stages for dual-control approval
    # -----------------------------------------------------------------------
    print("\n[TEST 2] Submitting difference with documented explanation...")
    resp = client.post(
        f"/banking/{bank_account.id}/post-difference-suspense",
        data={
            "statement_balance": statement_balance,
            "ledger_balance": ledger_balance,
            "explanation": "Deposit credit difference under investigation with Zenith Bank branch operations.",
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert b"recorded with documented explanation" in resp.data

    diff_rec = ReconciliationDifference.query.filter_by(bank_account_id=bank_account.id).first()
    assert diff_rec is not None
    assert diff_rec.status == "pending_approval"
    assert diff_rec.difference_amount == 96_400.00
    assert diff_rec.preparer_id == preparer.id
    # Suspense account must not have posted yet
    assert len(JournalLine.query.filter_by(account_id=suspense_account.id).all()) == 0
    print("  ✓ Variance recorded in pending_approval state; direct posting to SUS-118 blocked.")

    # -----------------------------------------------------------------------
    # TEST 3: Segregation of Duties - Preparer cannot approve their own submission
    # -----------------------------------------------------------------------
    print("\n[TEST 3] Enforcing Segregation of Duties (preparer self-approval rejection)...")
    resp_self_approve = client.post(
        f"/banking/suspense/{diff_rec.id}/approve",
        follow_redirects=True,
    )
    assert resp_self_approve.status_code == 200
    assert b"Dual control violation: Preparer cannot approve their own reconciliation difference" in resp_self_approve.data
    assert diff_rec.status == "pending_approval"
    print("  ✓ Preparer self-approval rejected under dual control rules.")

    # -----------------------------------------------------------------------
    # TEST 4: Independent Approver signs off and difference posts to SUS-118
    # -----------------------------------------------------------------------
    print("\n[TEST 4] Independent Reviewer sign-off and posting to SUS-118...")
    # Switch session to Finance Manager (independent reviewer)
    login("fm_fatima")

    resp_approve = client.post(
        f"/banking/suspense/{diff_rec.id}/approve",
        follow_redirects=True,
    )
    assert resp_approve.status_code == 200
    assert b"approved by independent reviewer" in resp_approve.data
    assert b"posted to SUS-118" in resp_approve.data

    # Verify database state after approval
    db.session.refresh(diff_rec)
    assert diff_rec.status == "approved_posted"
    assert diff_rec.approver_id == finance_mgr.id
    assert diff_rec.approved_at is not None
    assert diff_rec.journal_entry_id is not None

    entry = JournalEntry.query.get(diff_rec.journal_entry_id)
    assert entry is not None
    assert len(entry.lines) == 2
    assert entry.reference == "REC-SUS-118"

    # Verify balanced entry: Statement > Ledger (+96,400.00) -> Debit Bank 96,400, Credit SUS-118 96,400
    bank_post = [l for l in entry.lines if l.account_id == bank_account.id][0]
    suspense_post = [l for l in entry.lines if l.account_id == suspense_account.id][0]
    assert bank_post.debit == 96_400.00 and bank_post.credit == 0.0
    assert suspense_post.credit == 96_400.00 and suspense_post.debit == 0.0
    print("  ✓ Balanced journal entry created in General Ledger:")
    print(f"      Dr Bank (1010): ₦{bank_post.debit:,.2f}")
    print(f"      Cr Suspense (SUS-118): ₦{suspense_post.credit:,.2f}")

    # Re-calculate ledger balance
    all_lines_updated = JournalLine.query.filter_by(account_id=bank_account.id).all()
    new_ledger_balance = round(sum(l.debit - l.credit for l in all_lines_updated), 2)
    assert new_ledger_balance == statement_balance == 12_480_900.00
    print(f"  ✓ Updated Bank Ledger Balance now matches Statement Balance: ₦{new_ledger_balance:,.2f}")

    print("\n" + "=" * 75)
    print("ALL TESTS PASSED: TC-D-03 / DEF-001 RESOLUTION VERIFIED!")
    print("=" * 75 + "\n")
