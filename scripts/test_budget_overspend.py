"""
Acceptance Test Suite for TC-C-02 / DEF-003:
Budget alert fires after the expense has posted.
Validates:
1. Budget line starts with 400,000.00 remaining (1,000,000 allocated - 600,000 spent).
2. Submitting an expense of 620,000.00 (220,000.00 over budget) via
   Projects -> Expenses -> New expense is blocked BEFORE posting; no GL entry
   is created and remaining budget stays 400,000.00.
3. Escalating with override justification stages pending_override_approval
   without posting; remaining budget stays 400,000.00.
4. Preparer cannot self-approve override; independent reviewer rejection leaves
   remaining budget at 400,000.00.
5. Manual Journal Entry attempting the 620,000.00 overspend is also blocked
   before posting.
6. Valid expense <= 400,000.00 posts cleanly.
"""
import os
import sys
import unittest.mock as mock
from datetime import date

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
from app.models.accounting import (
    Account, Funder, Project, ProjectBudgetLine, JournalEntry, JournalLine, ProjectExpense
)

app = create_app()
app.config["TESTING"] = True
app.config["WTF_CSRF_ENABLED"] = False

print("\n" + "=" * 75)
print("TEST SUITE: TC-C-02 / DEF-003 — PRE-POSTING BUDGET OVERSPEND CONTROL")
print("=" * 75)

with app.app_context():
    db.create_all()

    org = Organization(name="Civic Impact Fund", slug="cif-ngo")
    db.session.add(org)
    db.session.commit()

    preparer = User(
        organization_id=org.id, username="po_peter", full_name="Peter Program Officer",
        role="program_officer", approval_limit=0.0
    )
    preparer.set_password("pass123")

    finance_mgr = User(
        organization_id=org.id, username="fm_fatima", full_name="Fatima Finance Manager",
        role="finance_manager", approval_limit=1_000_000.0
    )
    finance_mgr.set_password("pass123")
    db.session.add_all([preparer, finance_mgr])

    bank_acc = Account(organization_id=org.id, code="1010", name="Bank Account", type="Asset", is_cash_or_bank=True)
    exp_acc = Account(organization_id=org.id, code="5200", name="Travel & Transport", type="Expense")
    db.session.add_all([bank_acc, exp_acc])
    db.session.flush()

    project = Project(
        organization_id=org.id,
        name="Rural Health Outreach",
        budget=1_000_000.00,
    )
    db.session.add(project)
    db.session.flush()

    budget_line = ProjectBudgetLine(
        organization_id=org.id,
        project_id=project.id,
        account_id=exp_acc.id,
        allocated_amount=1_000_000.00,
    )
    db.session.add(budget_line)

    # Spend 600,000.00 initially so exactly 400,000.00 remains
    prior_je = JournalEntry(
        organization_id=org.id,
        entry_date=date.today(),
        memo="Prior field transport",
        source="manual",
        created_by=finance_mgr.id,
        lines=[
            JournalLine(organization_id=org.id, account_id=exp_acc.id, project_id=project.id, debit=600_000.00, credit=0.0),
            JournalLine(organization_id=org.id, account_id=bank_acc.id, project_id=project.id, debit=0.0, credit=600_000.00),
        ],
    )
    db.session.add(prior_je)
    db.session.commit()

    assert budget_line.remaining_amount == 400_000.00
    assert project.available_budget == 400_000.00
    print(f"  ✓ Budget line initialized: Allocated ₦1,000,000.00, Spent ₦600,000.00, Remaining ₦{budget_line.remaining_amount:,.2f}")

    client = app.test_client()

    def login(username, password="pass123"):
        client.get("/logout")
        return client.post("/login", data={"username": username, "password": password}, follow_redirects=True)

    login("po_peter")

    # -----------------------------------------------------------------------
    # TEST 1: Submitting 620,000.00 (220,000.00 over budget) is BLOCKED BEFORE posting
    # -----------------------------------------------------------------------
    print("\n[TEST 1] Submitting ₦620,000.00 expense on line with ₦400,000.00 remaining (no override)...")
    resp = client.post(
        "/projects/expenses/new",
        data={
            "project_id": str(project.id),
            "expense_account_id": str(exp_acc.id),
            "payment_account_id": str(bank_acc.id),
            "expense_date": date.today().isoformat(),
            "amount": "620000.00",
            "description": "Fleet vehicle charter",
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert b"Blocked (Requirement C-02)" in resp.data
    assert b"220,000.00" in resp.data
    assert ProjectExpense.query.count() == 0
    db.session.expire_all()
    assert budget_line.remaining_amount == 400_000.00
    assert project.available_budget == 400_000.00
    print(f"  ✓ Expense prevented before posting (₦220,000.00 over budget). Remaining stays ₦{budget_line.remaining_amount:,.2f}")

    # -----------------------------------------------------------------------
    # TEST 2: Escalating with documented justification stages without posting
    # -----------------------------------------------------------------------
    print("\n[TEST 2] Escalating overspend with documented override justification...")
    resp_esc = client.post(
        "/projects/expenses/new",
        data={
            "project_id": str(project.id),
            "expense_account_id": str(exp_acc.id),
            "payment_account_id": str(bank_acc.id),
            "expense_date": date.today().isoformat(),
            "amount": "620000.00",
            "description": "Emergency vaccine transport",
            "request_override": "on",
            "override_reason": "Emergency outbreak logistics requiring budget reallocation approval.",
        },
        follow_redirects=True,
    )
    assert resp_esc.status_code == 200
    assert b"Expense escalated for independent override approval" in resp_esc.data
    exp_rec = ProjectExpense.query.first()
    assert exp_rec is not None
    assert exp_rec.status == "pending_override_approval"
    assert exp_rec.is_budget_override is True
    assert exp_rec.journal_entry_id is None
    db.session.expire_all()
    assert budget_line.remaining_amount == 400_000.00
    print(f"  ✓ Escalated to pending_override_approval; GL untouched. Remaining stays ₦{budget_line.remaining_amount:,.2f}")

    # -----------------------------------------------------------------------
    # TEST 3: Preparer cannot self-approve; reviewer rejection leaves budget intact
    # -----------------------------------------------------------------------
    print("\n[TEST 3] Enforcing Segregation of Duties & independent rejection...")
    resp_self = client.post(f"/projects/expenses/{exp_rec.id}/approve-override", follow_redirects=True)
    assert b"Dual control violation" in resp_self.data

    login("fm_fatima")
    resp_rej = client.post(f"/projects/expenses/{exp_rec.id}/reject-override", follow_redirects=True)
    assert resp_rej.status_code == 200
    db.session.expire_all()
    exp_rec = db.session.get(ProjectExpense, exp_rec.id)
    assert exp_rec.status == "rejected"
    assert exp_rec.journal_entry_id is None
    assert budget_line.remaining_amount == 400_000.00
    print(f"  ✓ Rejected by independent reviewer. Remaining budget unchanged: ₦{budget_line.remaining_amount:,.2f}")

    # -----------------------------------------------------------------------
    # TEST 4: Manual Journal Entry attempting 620,000.00 overspend is blocked
    # -----------------------------------------------------------------------
    print("\n[TEST 4] Verifying manual Journal Entry also blocks overspend before posting...")
    resp_je = client.post(
        "/journal/new",
        data={
            "entry_date": date.today().isoformat(),
            "memo": "Direct journal overspend attempt",
            "account_id[]": [str(exp_acc.id), str(bank_acc.id)],
            "project_id[]": [str(project.id), ""],
            "funder_id[]": ["", ""],
            "debit[]": ["620000.00", "0"],
            "credit[]": ["0", "620000.00"],
            "exchange_rate[]": ["1", "1"],
            "description[]": ["Bypass attempt", "Bank"],
        },
        follow_redirects=True,
    )
    assert resp_je.status_code == 200
    assert b"Blocked (Requirement C-02)" in resp_je.data
    db.session.expire_all()
    assert budget_line.remaining_amount == 400_000.00
    print(f"  ✓ Manual journal overspend blocked before posting. Remaining stays ₦{budget_line.remaining_amount:,.2f}")

    # -----------------------------------------------------------------------
    # TEST 5: Valid expense within 400,000.00 remaining posts cleanly
    # -----------------------------------------------------------------------
    print("\n[TEST 5] Posting valid expense of ₦350,000.00 (within ₦400,000.00 remaining)...")
    resp_ok = client.post(
        "/projects/expenses/new",
        data={
            "project_id": str(project.id),
            "expense_account_id": str(exp_acc.id),
            "payment_account_id": str(bank_acc.id),
            "expense_date": date.today().isoformat(),
            "amount": "350000.00",
            "description": "Approved fuel & transport",
        },
        follow_redirects=True,
    )
    assert resp_ok.status_code == 200
    assert b"Project expense posted to the journal" in resp_ok.data
    db.session.expire_all()
    assert budget_line.remaining_amount == 50_000.00
    print(f"  ✓ Valid expense posted cleanly. Remaining budget updated to ₦{budget_line.remaining_amount:,.2f}")

    print("\n" + "=" * 75)
    print("ALL TESTS PASSED: TC-C-02 / DEF-003 RESOLUTION VERIFIED!")
    print("=" * 75 + "\n")
