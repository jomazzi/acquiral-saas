"""
Acceptance Test Suite for TC-B-01 / DEF-002:
Restricted fund chargeable to an unrestricted project.
Validates:
1. Fund G-04 restricted to Water and Sanitation starts with balance 7,400,000.00.
2. Coding a 480,000.00 expense from G-04 to the unrestricted Education project
   via Projects -> Expenses -> New expense is blocked (no override) and balance stays 7,400,000.00.
3. Requesting an override escalates the expense to pending_override_approval without
   posting to GL; balance stays 7,400,000.00.
4. Preparer cannot self-approve override (Segregation of Duties).
5. Independent reviewer rejecting override leaves fund balance at 7,400,000.00.
6. Manual journal posting with mismatched fund/project is also blocked.
7. Valid expense coded to a matching Water and Sanitation project posts cleanly.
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
from app.models.accounting import Account, Funder, Project, JournalEntry, JournalLine, ProjectExpense

app = create_app()
app.config["TESTING"] = True
app.config["WTF_CSRF_ENABLED"] = False

print("\n" + "=" * 75)
print("TEST SUITE: TC-B-01 / DEF-002 — RESTRICTED FUND PURPOSE ENFORCEMENT")
print("=" * 75)

with app.app_context():
    db.create_all()

    org = Organization(name="Sentinel Civic Action", slug="sca-ngo")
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
    exp_acc = Account(organization_id=org.id, code="5100", name="Program Activities", type="Expense")
    income_acc = Account(organization_id=org.id, code="4000", name="Grant Income", type="Income")
    db.session.add_all([bank_acc, exp_acc, income_acc])
    db.session.flush()

    # Grant G-04 restricted to Water and Sanitation with 7,400,000.00 balance
    fund_g04 = Funder(
        organization_id=org.id,
        code="G-04",
        name="WASH Grant G-04",
        is_restricted=True,
        restricted_purpose="Water and Sanitation",
        grant_amount=0.0,
    )
    db.session.add(fund_g04)
    db.session.flush()

    # Receipt of 7,400,000.00 credited to Grant Income for G-04
    receipt_entry = JournalEntry(
        organization_id=org.id,
        entry_date=date.today(),
        memo="Grant G-04 Tranche 1",
        source="manual",
        created_by=finance_mgr.id,
        lines=[
            JournalLine(organization_id=org.id, account_id=bank_acc.id, funder_id=fund_g04.id, debit=7_400_000.00, credit=0.0),
            JournalLine(organization_id=org.id, account_id=income_acc.id, funder_id=fund_g04.id, debit=0.0, credit=7_400_000.00),
        ],
    )
    db.session.add(receipt_entry)

    # Unrestricted Education project & matching Water & Sanitation project
    edu_project = Project(
        organization_id=org.id,
        name="Education Project",
        funder_id=None,
        purpose="Education",
        is_restricted=False,
        budget=2_000_000.00,
    )
    wash_project = Project(
        organization_id=org.id,
        name="Community Borehole WASH Project",
        funder_id=fund_g04.id,
        purpose="Water & Sanitation",
        is_restricted=True,
        budget=7_400_000.00,
    )
    db.session.add_all([edu_project, wash_project])
    db.session.commit()

    assert fund_g04.fund_balance == 7_400_000.00
    print(f"  ✓ Grant G-04 initialized (Restricted: '{fund_g04.restricted_purpose}', Balance: ₦{fund_g04.fund_balance:,.2f})")

    client = app.test_client()

    def login(username, password="pass123"):
        client.get("/logout")
        return client.post("/login", data={"username": username, "password": password}, follow_redirects=True)

    login("po_peter")

    # -----------------------------------------------------------------------
    # TEST 1: Attempting 480,000.00 expense from G-04 against Education Project is BLOCKED
    # -----------------------------------------------------------------------
    print("\n[TEST 1] Submitting ₦480,000.00 from G-04 against unrestricted Education Project (no override)...")
    resp = client.post(
        "/projects/expenses/new",
        data={
            "funder_id": str(fund_g04.id),
            "project_id": str(edu_project.id),
            "expense_account_id": str(exp_acc.id),
            "payment_account_id": str(bank_acc.id),
            "expense_date": date.today().isoformat(),
            "amount": "480000.00",
            "description": "School desks purchase",
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert b"Blocked (Requirement B-01)" in resp.data
    assert b"Water and Sanitation" in resp.data
    assert ProjectExpense.query.count() == 0
    db.session.expire_all()
    assert fund_g04.fund_balance == 7_400_000.00
    print(f"  ✓ Charge blocked before posting. G-04 fund balance unchanged: ₦{fund_g04.fund_balance:,.2f}")

    # -----------------------------------------------------------------------
    # TEST 2: Escalating with override justification stages pending_override_approval (balance unchanged)
    # -----------------------------------------------------------------------
    print("\n[TEST 2] Escalating expense with documented override justification...")
    resp_esc = client.post(
        "/projects/expenses/new",
        data={
            "funder_id": str(fund_g04.id),
            "project_id": str(edu_project.id),
            "expense_account_id": str(exp_acc.id),
            "payment_account_id": str(bank_acc.id),
            "expense_date": date.today().isoformat(),
            "amount": "480000.00",
            "description": "School sanitation & handwashing stations",
            "request_override": "on",
            "override_reason": "Emergency donor addendum requested for school hygiene stations.",
        },
        follow_redirects=True,
    )
    assert resp_esc.status_code == 200
    assert b"Expense escalated for independent override approval" in resp_esc.data
    exp_rec = ProjectExpense.query.first()
    assert exp_rec is not None
    assert exp_rec.status == "pending_override_approval"
    assert exp_rec.journal_entry_id is None
    db.session.expire_all()
    assert fund_g04.fund_balance == 7_400_000.00
    print(f"  ✓ Escalated to pending_override_approval; GL untouched. G-04 balance: ₦{fund_g04.fund_balance:,.2f}")

    # -----------------------------------------------------------------------
    # TEST 3: Preparer cannot self-approve override (Segregation of Duties)
    # -----------------------------------------------------------------------
    print("\n[TEST 3] Enforcing Segregation of Duties on override approval...")
    resp_self = client.post(f"/projects/expenses/{exp_rec.id}/approve-override", follow_redirects=True)
    assert resp_self.status_code == 200
    assert b"Dual control violation" in resp_self.data
    db.session.expire_all()
    assert exp_rec.status == "pending_override_approval"
    assert fund_g04.fund_balance == 7_400_000.00
    print("  ✓ Self-approval blocked; G-04 balance remains ₦7,400,000.00.")

    # -----------------------------------------------------------------------
    # TEST 4: Independent reviewer rejects override -> permanently unposted, balance 7,400,000.00
    # -----------------------------------------------------------------------
    print("\n[TEST 4] Independent reviewer rejects unauthorized override...")
    login("fm_fatima")
    resp_rej = client.post(f"/projects/expenses/{exp_rec.id}/reject-override", follow_redirects=True)
    assert resp_rej.status_code == 200
    assert b"Restricted fund override rejected" in resp_rej.data
    db.session.expire_all()
    exp_rec = db.session.get(ProjectExpense, exp_rec.id)
    assert exp_rec.status == "rejected"
    assert exp_rec.journal_entry_id is None
    assert fund_g04.fund_balance == 7_400_000.00
    print(f"  ✓ Override rejected. G-04 fund balance verified: ₦{fund_g04.fund_balance:,.2f}")

    # -----------------------------------------------------------------------
    # TEST 5: Manual Journal Entry coding G-04 to Education Project is also blocked
    # -----------------------------------------------------------------------
    print("\n[TEST 5] Verifying manual Journal Entry also blocks restricted fund mismatch...")
    resp_je = client.post(
        "/journal/new",
        data={
            "entry_date": date.today().isoformat(),
            "memo": "Direct journal attempt",
            "account_id[]": [str(exp_acc.id), str(bank_acc.id)],
            "project_id[]": [str(edu_project.id), ""],
            "funder_id[]": [str(fund_g04.id), str(fund_g04.id)],
            "debit[]": ["480000.00", "0"],
            "credit[]": ["0", "480000.00"],
            "exchange_rate[]": ["1", "1"],
            "description[]": ["Bypass attempt", "Bank"],
        },
        follow_redirects=True,
    )
    assert resp_je.status_code == 200
    assert b"Blocked (Requirement B-01)" in resp_je.data
    db.session.expire_all()
    assert fund_g04.fund_balance == 7_400_000.00
    print(f"  ✓ Manual journal bypass blocked. G-04 balance remains ₦{fund_g04.fund_balance:,.2f}")

    # -----------------------------------------------------------------------
    # TEST 6: Valid expense coded to matching Water & Sanitation project posts cleanly
    # -----------------------------------------------------------------------
    print("\n[TEST 6] Posting valid expense against matching Water & Sanitation project...")
    resp_ok = client.post(
        "/projects/expenses/new",
        data={
            "funder_id": str(fund_g04.id),
            "project_id": str(wash_project.id),
            "expense_account_id": str(exp_acc.id),
            "payment_account_id": str(bank_acc.id),
            "expense_date": date.today().isoformat(),
            "amount": "480000.00",
            "description": "Borehole pump installation",
        },
        follow_redirects=True,
    )
    assert resp_ok.status_code == 200
    assert b"Project expense posted to the journal" in resp_ok.data
    db.session.expire_all()
    assert fund_g04.fund_balance == 6_920_000.00
    print(f"  ✓ Matching purpose expense posted cleanly. Updated G-04 balance: ₦{fund_g04.fund_balance:,.2f}")

    print("\n" + "=" * 75)
    print("ALL TESTS PASSED: TC-B-01 / DEF-002 RESOLUTION VERIFIED!")
    print("=" * 75 + "\n")
