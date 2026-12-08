"""End-to-end verification for Milestone 1:
  1. SME / Business workspace mode (UK GBP & Nigeria NGN): COA, UI terminology, optional-project POs
  2. Accounting Period Lock (closing date enforcement on journals, assets, invoices, bills, payroll)
  3. Full-system Immutable SHA-256 Audit Trail (role access, filters, exports, tamper detection)
  4. Administrator Full-Access Backup (.zip download, password gate, tenant isolation, redaction, SHA-256 verifier)
"""
import io
import json
import os
import sys
import tempfile
import zipfile

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)

_tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_tmp.close()
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp.name}"
os.environ["APP_ENV"] = "development"
os.environ.pop("PAYSTACK_SECRET_KEY", None)
os.environ.pop("MAIL_SERVER", None)

from app import create_app
from app.extensions import db
from app.governance.backup import verify_backup_zip
from app.models.accounting import Account, JournalEntry
from app.models.audit import AuditLog, verify_org_audit_chain
from app.models.purchasing import PurchaseOrder, Vendor
from app.models.tenant import Organization, User


def run_tests():
    app = create_app()
    app.config["TESTING"] = True
    with app.app_context():
        db.create_all()

    # 1. UK SME signup
    uk_sme = app.test_client()
    r = uk_sme.post("/signup", data={
        "country": "GB",
        "org_type": "sme",
        "org_name": "Brighton Digital Ltd",
        "full_name": "Hannah Cole",
        "username": "hannah_sme",
        "email": "hannah@brightondigital.co.uk",
        "password": "password123",
        "accept_terms": "on",
    }, follow_redirects=True)
    assert r.status_code == 200
    dash_html = r.get_data(as_text=True)
    assert "Brighton Digital Ltd" in dash_html
    assert "United Kingdom Plan (GBP)" in dash_html
    assert "SME / Business" in dash_html
    assert "Profit &amp; Loss (P&amp;L)" in dash_html
    assert "Jobs / Cost Centres" in dash_html
    assert ">Funders<" not in dash_html  # Funders nav hidden for SMEs

    with app.app_context():
        org_uk = Organization.query.filter_by(name="Brighton Digital Ltd").first()
        assert org_uk.is_uk and org_uk.is_sme and org_uk.currency_code == "GBP"
        org_uk_id = org_uk.id
        accts_uk = {a.code: a for a in Account.query.filter_by(organization_id=org_uk_id).all()}
        assert "5050" in accts_uk and "Cost of Goods Sold" in accts_uk["5050"].name
        assert "1300" in accts_uk and "Inventory" in accts_uk["1300"].name
        assert "1250" in accts_uk and "Input VAT" in accts_uk["1250"].name
        assert "3100" in accts_uk and "Retained Earnings" in accts_uk["3100"].name
        assert "4000" in accts_uk and "Sales Revenue" in accts_uk["4000"].name
        uk_bank_id = str(accts_uk["1010"].id)
        uk_sales_id = str(accts_uk["4000"].id)
        uk_cogs_id = str(accts_uk["5050"].id)

    # P&L and Statement of Financial Position SME headings
    pnl_html = uk_sme.get("/reports/income-statement").get_data(as_text=True)
    assert "Profit &amp; Loss (P&amp;L)" in pnl_html and "Net Profit / (Loss)" in pnl_html
    bs_html = uk_sme.get("/reports/balance-sheet").get_data(as_text=True)
    assert "Statement of Financial Position" in bs_html
    assert "Owner&#39;s Equity &amp; Retained Earnings" in bs_html or "Owner's Equity &amp; Retained Earnings" in bs_html

    # Registration anti-spam & password policy checks
    spam_client = app.test_client()
    r_hp = spam_client.post("/signup", data={
        "country": "NG", "org_type": "sme", "org_name": "Spam Bot Org",
        "full_name": "Bot", "username": "spambot", "email": "bot@example.com",
        "password": "password123", "accept_terms": "on", "website": "http://spam.example",
    })
    assert "Unable to complete signup" in r_hp.get_data(as_text=True)
    r_disp = spam_client.post("/signup", data={
        "country": "NG", "org_type": "sme", "org_name": "Temp Mail Org",
        "full_name": "Temp", "username": "tempuser", "email": "abc@mailinator.com",
        "password": "password123", "accept_terms": "on",
    })
    assert "disposable addresses are not accepted" in r_disp.get_data(as_text=True)
    r_weak = spam_client.post("/signup", data={
        "country": "NG", "org_type": "sme", "org_name": "Weak Pw Org",
        "full_name": "Weak", "username": "weakuser", "email": "weak@realorg.org",
        "password": "onlyletters", "accept_terms": "on",
    })
    assert "letter and one number" in r_weak.get_data(as_text=True)

    # SME Purchase Order WITHOUT requiring any Project/Grant!
    with app.app_context():
        v = Vendor(organization_id=org_uk_id, name="UK Cloud Host Ltd")
        db.session.add(v)
        db.session.commit()
        v_id = str(v.id)
    r_po = uk_sme.post("/purchase-orders/new", data={
        "vendor_id": v_id,
        "project_id": "",
        "po_date": "2026-04-12",
        "action": "submit",
        "account_id[]": [uk_cogs_id],
        "description[]": ["Dedicated Cloud Hosting"],
        "quantity[]": ["12"],
        "unit[]": ["months"],
        "amount[]": ["2400"],
    }, follow_redirects=True)
    assert r_po.status_code == 200 and "submitted for Finance Review" in r_po.get_data(as_text=True)
    with app.app_context():
        po = PurchaseOrder.query.filter_by(organization_id=org_uk_id).first()
        assert po is not None and po.project_id is None and po.total == 2400.0

    # 2. Nigeria SME signup (verify WHT & NGN SME COA)
    ng_sme = app.test_client()
    r_ng = ng_sme.post("/signup", data={
        "country": "NG",
        "org_type": "sme",
        "org_name": "Eko Logistics Ltd",
        "full_name": "Tunde Adeyemi",
        "username": "tunde_sme",
        "email": "tunde@ekologistics.ng",
        "password": "password123",
        "accept_terms": "on",
    }, follow_redirects=True)
    assert r_ng.status_code == 200
    assert "Nigeria Plan (NGN)" in r_ng.get_data(as_text=True)
    with app.app_context():
        org_ng = Organization.query.filter_by(name="Eko Logistics Ltd").first()
        assert org_ng.is_nigeria and org_ng.is_sme and org_ng.currency_code == "NGN"
        accts_ng = {a.code: a for a in Account.query.filter_by(organization_id=org_ng.id).all()}
        assert "1260" in accts_ng and "Withholding Tax" in accts_ng["1260"].name
        assert "2240" in accts_ng and "Withholding Tax" in accts_ng["2240"].name
        assert "5050" in accts_ng

    # 3. Accounting Period Lock enforcement
    r_lock = uk_sme.post("/settings/governance/period-lock", data={
        "action": "set",
        "books_locked_until": "2026-03-31",
    }, follow_redirects=True)
    assert r_lock.status_code == 200 and "locked through 31 Mar 2026" in r_lock.get_data(as_text=True)

    # Blocked journal on locked date (2026-03-15)
    r_je_blocked = uk_sme.post("/journal/new", data={
        "entry_date": "2026-03-15",
        "memo": "Backdated sale",
        "account_id[]": [uk_bank_id, uk_sales_id],
        "project_id[]": ["", ""],
        "funder_id[]": ["", ""],
        "debit[]": ["1000", "0"],
        "credit[]": ["0", "1000"],
        "exchange_rate[]": ["1", "1"],
        "description[]": ["Cash", "Sale"],
    }, follow_redirects=True)
    assert "Accounting period locked" in r_je_blocked.get_data(as_text=True)
    with app.app_context():
        assert JournalEntry.query.filter_by(organization_id=org_uk_id).count() == 0

    # Allowed journal after lock date (2026-04-10)
    r_je_ok = uk_sme.post("/journal/new", data={
        "entry_date": "2026-04-10",
        "memo": "April client sale",
        "account_id[]": [uk_bank_id, uk_sales_id],
        "project_id[]": ["", ""],
        "funder_id[]": ["", ""],
        "debit[]": ["5000", "0"],
        "credit[]": ["0", "5000"],
        "exchange_rate[]": ["1", "1"],
        "description[]": ["Deposit", "Sales"],
    }, follow_redirects=True)
    assert "Journal entry posted." in r_je_ok.get_data(as_text=True)
    with app.app_context():
        assert JournalEntry.query.filter_by(organization_id=org_uk_id).count() == 1

    # 4. Role Access Control on Audit Trail & Governance/Backup
    with app.app_context():
        auditor = User(organization_id=org_uk_id, username="aud_uk", full_name="Sam Auditor", role="auditor")
        auditor.set_password("password123")
        staff = User(organization_id=org_uk_id, username="staff_uk", full_name="Pat Staff", role="user")
        staff.set_password("password123")
        db.session.add_all([auditor, staff])
        db.session.commit()

    aud_client = app.test_client()
    aud_client.post("/login", data={"username": "aud_uk", "password": "password123"})
    assert aud_client.get("/audit-trail").status_code == 200
    assert aud_client.get("/settings/governance").status_code == 403  # Admin-only

    staff_client = app.test_client()
    staff_client.post("/login", data={"username": "staff_uk", "password": "password123"})
    assert staff_client.get("/audit-trail").status_code == 403
    assert staff_client.get("/settings/governance").status_code == 403

    # 5. Admin Backup ZIP download + Password gate + Tenant Isolation + SHA-256 Verification
    r_bad_pw = uk_sme.post("/settings/governance/backup/download", data={"admin_password": "wrong"}, follow_redirects=True)
    assert "Incorrect password" in r_bad_pw.get_data(as_text=True)

    r_zip = uk_sme.post("/settings/governance/backup/download", data={"admin_password": "password123"})
    assert r_zip.status_code == 200 and r_zip.mimetype == "application/zip"
    zip_bytes = r_zip.data

    ok, msg, manifest = verify_backup_zip(zip_bytes)
    assert ok, msg
    assert manifest["organization_name"] == "Brighton Digital Ltd"
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        names = set(zf.namelist())
        assert "manifest.json" in names and "data.json" in names
        assert "spreadsheets/Accounting_and_GL.xlsx" in names
        assert "spreadsheets/Sales_and_Purchasing.xlsx" in names
        assert "spreadsheets/Payroll_Assets_Audit.xlsx" in names
        snap = json.loads(zf.read("data.json").decode("utf-8"))
        # Strict tenant isolation: zero rows from Eko Logistics Ltd!
        assert all(u["username"] != "tunde_sme" for u in snap["tables"]["users"])
        assert all("password_hash" not in u for u in snap["tables"]["users"])

    # Verify via HTTP upload
    r_ver = uk_sme.post(
        "/settings/governance/backup/verify",
        data={"backup_file": (io.BytesIO(zip_bytes), "backup.zip")},
        content_type="multipart/form-data",
    )
    assert r_ver.status_code == 200 and "Valid Backup Archive" in r_ver.get_data(as_text=True)

    # Tampered backup ZIP MUST fail SHA-256 check!
    tampered_buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zin, zipfile.ZipFile(tampered_buf, "w") as zout:
        for item in zin.infolist():
            content = zin.read(item.filename)
            if item.filename == "data.json":
                content = content + b" "
            zout.writestr(item, content)
    ok_bad, msg_bad, _ = verify_backup_zip(tampered_buf.getvalue())
    assert not ok_bad and "SHA-256 mismatch" in msg_bad

    # 6. Audit Trail view, exports, and SHA-256 tamper detection
    r_at = uk_sme.get("/audit-trail")
    at_html = r_at.get_data(as_text=True)
    assert r_at.status_code == 200 and "cryptographically intact" in at_html
    assert "backup_downloaded" in at_html and "period_locked" in at_html and "journal_posted" in at_html
    assert uk_sme.get("/audit-trail/export/csv").status_code == 200
    assert uk_sme.get("/audit-trail/export/xlsx").status_code == 200
    assert uk_sme.get("/audit-trail/export/pdf").data.startswith(b"%PDF")

    with app.app_context():
        valid, cnt, vmsg = verify_org_audit_chain(org_uk_id)
        assert valid and cnt >= 5, f"Expected valid chain, got: {valid}, {cnt}, {vmsg}"
        # Simulate direct DB tampering -> chain verification MUST catch it!
        first_log = AuditLog.query.filter_by(organization_id=org_uk_id).first()
        first_log.details = "TAMPERED BY ATTACKER"
        db.session.commit()
        valid2, _, vmsg2 = verify_org_audit_chain(org_uk_id)
        assert not valid2 and "Tampering detected" in vmsg2

    print("[PASS] All SME mode, Period Lock, SHA-256 Audit Trail, and Admin Backup tests passed!")


if __name__ == "__main__":
    try:
        run_tests()
    finally:
        try:
            os.unlink(_tmp.name)
        except OSError:
            pass
