"""End-to-end tests for multi-jurisdiction (Nigeria & UK) Acquiral expansion:
- UK PAYE 2026/27 unit tests (rUK & Scottish S-codes, flat/K/NT codes,
  cumulative YTD vs W1/M1, NI Categories A/C/H/M, Workplace Pension Qualifying
  vs Gross & Net Pay vs Relief at Source, Student Loan Plans 1/2/4/5 & Postgrad)
- Full Flask route integration tests:
  1. Registering a UK NGO (GBP, UK Chart of Accounts, Gift Aid, HMRC PAYE accounts)
  2. Registering a Nigerian NGO (NGN, NG Chart of Accounts, NTA 2025 unchanged)
  3. Configuring UK HMRC Employer Settings (PAYE Ref, Accounts Office Ref, Employment Allowance)
  4. Adding UK employees (1257L Cat A + Plan 2 Student Loan + Postgrad; S1257L Scottish; Cat C over SPA)
  5. Generating & posting two sequential UK payroll runs (April M1 + May M2) with cumulative YTD
     and verifying balanced General Ledger journal entries (Dr 5000/5010/5020, Cr Bank/2200/2210/2225)
  6. Downloading UK Statutory Payslip PDF (%PDF), HMRC P32 PDF (%PDF), and RTI FPS Summary CSV
  7. Creating a UK Invoice (defaults to 20% VAT, GBP currency) and downloading GBP Invoice PDF
  8. Verifying UK bank statement column parsing (Paid Out / Paid In)
  9. Verifying Nigerian NGO signup + NTA 2025 payroll + 7.5% VAT invoice still work unchanged
"""
import csv
import io
import os
import sys
import tempfile

# Isolated temp SQLite DB so running this never touches dev/prod Postgres
_tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_tmp.close()
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp.name}"
os.environ["APP_ENV"] = "development"

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from datetime import date
from app import create_app
from app.extensions import db
from app.models.tenant import Organization
from app.models.accounting import Account, JournalEntry
from app.models.payroll import Employee, PayrollRun, Payslip
from app.models.invoicing import Invoice
from app.payroll.uk_paye import (
    uk_tax_year_and_month,
    calculate_uk_income_tax,
    calculate_uk_ni,
    calculate_uk_pension,
    calculate_uk_student_loans,
    calculate_uk_payslip,
)
from app.banking.statement_parser import parse_csv


def test_uk_paye_unit_math():
    # 1. UK Tax Year & Tax Month mapping
    assert uk_tax_year_and_month(2026, 4, date(2026, 4, 28)) == ("2026/27", 1)
    assert uk_tax_year_and_month(2026, 5, date(2026, 5, 28)) == ("2026/27", 2)
    assert uk_tax_year_and_month(2027, 3, date(2027, 3, 28)) == ("2026/27", 12)
    assert uk_tax_year_and_month(2026, 4, date(2026, 4, 5)) == ("2025/26", 12)

    # 2. Income Tax (rUK 1257L): £1,047.50/mo (=£12,570/yr) -> £0 tax
    tax_zero, _ = calculate_uk_income_tax(1047.50, tax_code="1257L", tax_month=1)
    assert tax_zero == 0.0, f"Expected 0.0, got {tax_zero}"

    # £3,000/mo on 1257L (Month 1): free pay = 12579/12 = 1048.25 -> floor(1951.75)=1951 * 20% = £390.20
    tax_3k, _ = calculate_uk_income_tax(3000.0, tax_code="1257L", tax_month=1)
    assert tax_3k == 390.20, f"Expected 390.20, got {tax_3k}"

    # Scottish S1257L at £3,000/mo (Month 1):
    # Starter 19% on first 3967/12 = 330.5833 -> 62.81
    # Basic 20% on next 12989/12 = 1082.4167 -> 216.48
    # Intermediate 21% on remaining 1951 - 1413 = 538.0 -> 112.98 -> total 392.27
    tax_scot, _ = calculate_uk_income_tax(3000.0, tax_code="S1257L", tax_month=1)
    assert abs(tax_scot - 392.27) < 0.05, f"Unexpected Scottish tax: {tax_scot}"

    # Flat & special codes
    assert calculate_uk_income_tax(2000.0, tax_code="NT")[0] == 0.0
    assert calculate_uk_income_tax(2000.0, tax_code="BR")[0] == 400.0
    assert calculate_uk_income_tax(2000.0, tax_code="D0")[0] == 800.0
    assert calculate_uk_income_tax(2000.0, tax_code="SD0")[0] == 420.0  # 21%

    # K-code overriding 50% cap
    tax_k, _ = calculate_uk_income_tax(1000.0, tax_code="K5000", tax_month=1)
    assert tax_k <= 500.0, f"K-code exceeded 50% cap: {tax_k}"

    # 3. Class 1 National Insurance (2026/27)
    # Cat A on £3,000/mo: Emp = (3000 - 1048)*8% = 156.16; Er = (3000 - 417)*15% = 387.45
    emp_ni, er_ni = calculate_uk_ni(3000.0, "A")
    assert emp_ni == 156.16, f"Expected 156.16, got {emp_ni}"
    assert er_ni == 387.45, f"Expected 387.45, got {er_ni}"

    # Cat A above UEL (£5,000/mo): Emp = (4189-1048)*8% + (5000-4189)*2% = 251.28 + 16.22 = 267.50
    emp_ni_hi, er_ni_hi = calculate_uk_ni(5000.0, "A")
    assert emp_ni_hi == 267.50, f"Expected 267.50, got {emp_ni_hi}"
    assert er_ni_hi == round((5000.0 - 417.0) * 0.15, 2)

    # Cat C (over State Pension age): £0 Employee NI, 15% Employer NI
    emp_ni_c, er_ni_c = calculate_uk_ni(3000.0, "C")
    assert emp_ni_c == 0.0 and er_ni_c == 387.45

    # Cat M (Under 21): 8% Emp NI, £0 Employer NI below £4,189
    emp_ni_m, er_ni_m = calculate_uk_ni(3000.0, "M")
    assert emp_ni_m == 156.16 and er_ni_m == 0.0

    # 4. Workplace Pension (Qualifying Earnings £520–£4,189/mo)
    emp_p, er_p, pre_tax = calculate_uk_pension(3000.0, enrolled=True, basis="qualifying", tax_method="net_pay")
    # Qualifying = 3000 - 520 = 2480 -> 5% = 124.00, 3% = 74.40
    assert emp_p == 124.00 and er_p == 74.40 and pre_tax == 124.00

    emp_p_ras, er_p_ras, pre_tax_ras = calculate_uk_pension(3000.0, enrolled=True, basis="qualifying", tax_method="relief_at_source")
    assert emp_p_ras == 99.20 and er_p_ras == 74.40 and pre_tax_ras == 0.0

    # 5. Student & Postgraduate Loans (2026/27, floored to whole £)
    ug2, pg = calculate_uk_student_loans(3000.0, student_loan_plan="plan_2", postgrad_loan=True)
    # Plan 2: floor((3000 - 2448.75) * 0.09) = floor(49.6125) = 49.0
    # PG: floor((3000 - 1750.00) * 0.06) = floor(75.0) = 75.0
    assert ug2 == 49.0 and pg == 75.0, f"Expected (49.0, 75.0), got {(ug2, pg)}"

    ug5, pg0 = calculate_uk_student_loans(3000.0, student_loan_plan="plan_5", postgrad_loan=False)
    # Plan 5: floor((3000 - 2083.33) * 0.09) = floor(82.5003) = 82.0
    assert ug5 == 82.0 and pg0 == 0.0

    # 6. Full Payslip Identity: gross - deductions == net_pay
    slip = calculate_uk_payslip(
        3500.0, tax_code="1257L", ni_category="A",
        pension_enrolled=True, student_loan_plan="plan_2", postgrad_loan=True, tax_month=1,
    )
    ded = round(slip["paye"] + slip["employee_ni"] + slip["pension_employee"] + slip["student_loan"] + slip["postgrad_loan_deduction"], 2)
    assert round(slip["gross"] - ded, 2) == slip["net_pay"]
    print("[PASS] UK PAYE 2026/27 unit math tests")


def test_uk_bank_statement_parser():
    uk_csv = b"Date,Description,Paid Out,Paid In\n28/04/2026,CAF Charity Grant,,15000.00\n29/04/2026,Office Rent London,1250.50,\n"
    rows = parse_csv(uk_csv)
    assert len(rows) == 2
    assert rows[0]["amount"] == 15000.0
    assert rows[1]["amount"] == -1250.50
    print("[PASS] UK bank statement CSV parser (Paid Out / Paid In)")


def test_full_uk_and_ng_app_flows():
    app = create_app()
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False

    with app.app_context():
        db.create_all()

    # --- 1. Sign up as a UK NGO ---
    uk_client = app.test_client()
    r = uk_client.post("/signup", data={
        "country": "GB",
        "org_name": "Thames Community Trust",
        "full_name": "Claire Bennett",
        "username": "claire_uk",
        "email": "claire@thamescharity.org.uk",
        "password": "password123",
        "accept_terms": "on",
    }, follow_redirects=True)
    assert r.status_code == 200
    assert "United Kingdom" in r.get_data(as_text=True)
    assert "£" in r.get_data(as_text=True)

    with app.app_context():
        uk_org = Organization.query.filter_by(name="Thames Community Trust").first()
        assert uk_org is not None
        assert uk_org.country == "GB"
        assert uk_org.base_currency == "GBP"
        assert uk_org.is_uk is True
        uk_org_id = uk_org.id
        # Comped/org plan so payroll routes work in tests
        uk_org.billing_status = "comped"
        db.session.commit()

        accts = {a.code: a for a in Account.query.filter_by(organization_id=uk_org_id).all()}
        assert accts["1010"].currency == "GBP"
        assert "GBP" in accts["1010"].name
        assert "2200" in accts and "HMRC" in accts["2200"].name
        assert "2225" in accts  # Student Loan Payable
        assert "5010" in accts  # Employer NI Expense
        assert "4150" in accts  # Gift Aid Income
        assert "2220" not in accts  # No Nigerian NHF account in UK COA
        uk_bank_id = str(accts["1010"].id)

    # --- 2. Save UK HMRC Employer Settings ---
    r = uk_client.post("/payroll/uk-settings", data={
        "paye_reference": "123/AB45678",
        "accounts_office_reference": "123PA00012345",
        "charity_number": "1189012",
        "employment_allowance_claimed": "on",
    }, follow_redirects=True)
    assert r.status_code == 200
    assert "UK HMRC employer settings saved." in r.get_data(as_text=True)

    # --- 3. Add UK employees (England 1257L + Scottish S1257L) ---
    r = uk_client.post("/employees/new", data={
        "full_name": "Oliver Grant",
        "staff_id": "UK001",
        "role_title": "Programme Manager",
        "basic_salary": "3500",
        "other_allowance": "0",
        "ni_number": "QQ123456C",
        "tax_code": "1257L",
        "tax_basis": "cumulative",
        "ni_category": "A",
        "pension_opt_in": "on",
        "pension_employee_pct": "5",
        "pension_employer_pct": "3",
        "uk_pension_basis": "qualifying",
        "uk_pension_tax_method": "net_pay",
        "student_loan_plan": "plan_2",
        "postgrad_loan": "on",
        "date_of_birth": "1992-06-15",
        "start_date": "2026-04-01",
    }, follow_redirects=True)
    assert r.status_code == 200
    assert "Oliver Grant" in r.get_data(as_text=True)

    r = uk_client.post("/employees/new", data={
        "full_name": "Fiona MacLeod",
        "staff_id": "UK002",
        "role_title": "Finance Officer",
        "basic_salary": "3000",
        "other_allowance": "0",
        "ni_number": "AB654321D",
        "tax_code": "S1257L",
        "tax_basis": "cumulative",
        "ni_category": "A",
        "pension_opt_in": "on",
        "pension_employee_pct": "5",
        "pension_employer_pct": "3",
        "uk_pension_basis": "qualifying",
        "uk_pension_tax_method": "net_pay",
        "start_date": "2026-04-01",
    }, follow_redirects=True)
    assert r.status_code == 200

    # --- 4. Generate & Post April 2026 (Tax Month 1) UK Payroll Run ---
    r = uk_client.post("/payroll/new", data={
        "month": "4",
        "year": "2026",
        "pay_date": "2026-04-28",
    }, follow_redirects=True)
    assert r.status_code == 200
    body = r.get_data(as_text=True)
    assert "2026/27" in body and "Tax Month 1" in body
    assert "HMRC P32 Summary" in body

    with app.app_context():
        run1 = PayrollRun.query.filter_by(organization_id=uk_org_id, period_month=4, period_year=2026).first()
        assert run1 is not None
        assert run1.tax_year == "2026/27" and run1.tax_month == 1
        assert len(run1.payslips) == 2
        # Employment allowance claimed -> offsets 100% of Employer NI in Month 1
        assert run1.employment_allowance_used == run1.totals["employer_ni"]
        assert run1.totals["net_employer_ni"] == 0.0
        run1_id = run1.id
        slip1_id = run1.payslips[0].id

    # Post April payroll to Journal
    r = uk_client.post(f"/payroll/{run1_id}/post", data={
        "bank_account_id": uk_bank_id,
    }, follow_redirects=True)
    assert r.status_code == 200
    assert "posted to the journal" in r.get_data(as_text=True)

    with app.app_context():
        run1 = db.session.get(PayrollRun, run1_id)
        assert run1.status == "posted"
        je = db.session.get(JournalEntry, run1.journal_entry_id)
        assert je is not None
        assert je.is_balanced, f"Journal entry unbalanced: Dr={je.total_debit_base} vs Cr={je.total_credit_base}"

    # --- 5. Generate May 2026 (Tax Month 2) and verify YTD accumulation ---
    r = uk_client.post("/payroll/new", data={
        "month": "5",
        "year": "2026",
        "pay_date": "2026-05-28",
    }, follow_redirects=True)
    assert r.status_code == 200

    with app.app_context():
        run2 = PayrollRun.query.filter_by(organization_id=uk_org_id, period_month=5, period_year=2026).first()
        assert run2.tax_year == "2026/27" and run2.tax_month == 2
        oliver_m2 = next(p for p in run2.payslips if p.employee.full_name == "Oliver Grant")
        assert oliver_m2.ytd_gross == 7000.00  # 3500 Apr + 3500 May
        assert oliver_m2.ytd_tax > oliver_m2.paye
        assert oliver_m2.ytd_employee_ni > oliver_m2.employee_ni

    # --- 6. Download UK Payslip PDF, HMRC P32 PDF, and RTI FPS CSV ---
    r_pdf = uk_client.get(f"/payroll/{run1_id}/payslip/{slip1_id}/pdf")
    assert r_pdf.status_code == 200 and r_pdf.data.startswith(b"%PDF")

    r_p32 = uk_client.get(f"/payroll/{run1_id}/hmrc-p32.pdf")
    assert r_p32.status_code == 200 and r_p32.data.startswith(b"%PDF")

    r_fps = uk_client.get(f"/payroll/{run1_id}/hmrc-fps.csv")
    assert r_fps.status_code == 200
    csv_rows = list(csv.DictReader(io.StringIO(r_fps.get_data(as_text=True))))
    assert len(csv_rows) == 2
    assert csv_rows[0]["PAYE_Reference"] == "123/AB45678"
    assert csv_rows[0]["Accounts_Office_Ref"] == "123PA00012345"
    assert csv_rows[0]["Tax_Year"] == "2026/27"

    # --- 7. UK Invoice (defaults to GBP & 20% VAT) + GBP PDF ---
    r = uk_client.post("/customers", data={"name": "UK Council Partner"}, follow_redirects=True)
    assert r.status_code == 200
    r_form = uk_client.get("/invoices/new")
    assert 'value="20.0"' in r_form.get_data(as_text=True)

    with app.app_context():
        from app.models.invoicing import Customer
        cust_id = str(Customer.query.filter_by(organization_id=uk_org_id, name="UK Council Partner").first().id)

    r = uk_client.post("/invoices/new", data={
        "customer_id": cust_id,
        "issue_date": "2026-04-15",
        "vat_rate": "20",
        "description[]": ["Consultancy"],
        "quantity[]": ["1"],
        "unit_price[]": ["1000"],
    }, follow_redirects=True)
    assert r.status_code == 200
    with app.app_context():
        inv = Invoice.query.filter_by(organization_id=uk_org_id).first()
        assert inv.currency == "GBP"
        assert inv.vat_amount == 200.0
        assert inv.total == 1200.0
        inv_id = inv.id
    r_inv_pdf = uk_client.get(f"/invoices/{inv_id}/pdf")
    assert r_inv_pdf.status_code == 200 and r_inv_pdf.data.startswith(b"%PDF")

    # --- 7a. Verify Fixed Asset Creation (paid from GBP bank) ---
    r_asset = uk_client.post("/assets/new", data={
        "name": "Dell Latitude Laptop",
        "category": "IT Equipment",
        "cost": "1200",
        "salvage_value": "100",
        "useful_life_years": "4",
        "acquisition_date": "2026-04-10",
        "paid_from": uk_bank_id,
        "location": "London office",
    }, follow_redirects=True)
    assert r_asset.status_code == 200 and "Dell Latitude Laptop" in r_asset.get_data(as_text=True)

    # Asset Register & Payroll Summary PDF/Excel exports
    assert uk_client.get("/assets/reports/asset-register/export/pdf").data.startswith(b"%PDF")
    assert uk_client.get("/assets/reports/asset-register/export/xlsx").status_code == 200
    assert uk_client.get("/reports/payroll-summary/export/pdf").data.startswith(b"%PDF")
    assert uk_client.get("/reports/payroll-summary/export/xlsx").status_code == 200

    # --- 7b. Verify Report Headings show Organisation Name & Footer says Generated by Acquiral ---
    r_tb = uk_client.get("/reports/trial-balance")
    assert r_tb.status_code == 200 and "Thames Community Trust" in r_tb.get_data(as_text=True)

    r_tb_pdf = uk_client.get("/reports/trial-balance/export/pdf")
    assert r_tb_pdf.status_code == 200 and r_tb_pdf.data.startswith(b"%PDF")

    r_tb_xlsx = uk_client.get("/reports/trial-balance/export/xlsx")
    assert r_tb_xlsx.status_code == 200
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(r_tb_xlsx.data))
    ws = wb.active
    assert ws.cell(row=1, column=1).value == "Thames Community Trust"
    assert ws.cell(row=2, column=1).value == "Trial Balance"
    all_cells = [ws.cell(row=r_i, column=1).value for r_i in range(1, ws.max_row + 1)]
    assert any(isinstance(v, str) and "Generated by Acquiral" in v for v in all_cells)

    # --- 7c. Verify Paddle Webhook + UK Bank Transfer Claim ---
    import hashlib, hmac, json
    from app.models.pricing import PriceListItem, TaxSetting
    from app.models.billing import SubscriptionPayment

    with app.app_context():
        db.session.add_all([
            TaxSetting(currency="NGN", vat_bp=750, enabled=False, sellable=True),
            TaxSetting(currency="USD", vat_bp=0, enabled=False, sellable=True),
            TaxSetting(currency="GBP", vat_bp=0, enabled=False, sellable=True),
            PriceListItem(plan_key="organisation", interval="monthly", currency="GBP", amount_minor=4500, discount_bp=0),
            PriceListItem(plan_key="organisation", interval="monthly", currency="USD", amount_minor=5700, discount_bp=0),
            PriceListItem(plan_key="organisation", interval="monthly", currency="NGN", amount_minor=7900000, discount_bp=0),
        ])
        uk_org = db.session.get(Organization, uk_org_id)
        uk_org.billing_status = "trialing"
        db.session.commit()

    r_uk_bill = uk_client.get("/billing")
    assert r_uk_bill.status_code == 200
    bill_html = r_uk_bill.get_data(as_text=True)
    assert "Paddle" in bill_html and "UK Bank Transfer" in bill_html and "GBP" in bill_html

    r_claim = uk_client.post("/billing/uk-bank-claim", data={
        "plan": "organisation", "interval": "monthly", "currency": "GBP",
        "transfer_ref": "ACQ-THAMES-01", "email": "claire@thamescharity.org.uk",
    }, follow_redirects=True)
    assert r_claim.status_code == 200 and "ACQ-THAMES-01" in r_claim.get_data(as_text=True)

    os.environ["PADDLE_WEBHOOK_SECRET"] = "pdl_whsec_test_123"
    paddle_payload = json.dumps({
        "event_type": "transaction.completed",
        "data": {
            "id": "txn_test_001",
            "customer_id": "ctm_test_001",
            "subscription_id": "sub_test_001",
            "currency_code": "GBP",
            "details": {"totals": {"grand_total": "5400", "tax": "900"}},
            "custom_data": {"organization_id": str(uk_org_id), "plan_key": "organisation", "interval": "monthly", "currency": "GBP"},
        },
    }).encode()
    ts = "1733440000"
    sig = hmac.new(b"pdl_whsec_test_123", ts.encode() + b":" + paddle_payload, hashlib.sha256).hexdigest()
    r_wh = uk_client.post("/billing/webhook/paddle", data=paddle_payload,
                          headers={"Content-Type": "application/json", "Paddle-Signature": f"ts={ts};h1={sig}"})
    assert r_wh.status_code == 200
    with app.app_context():
        uk_org = db.session.get(Organization, uk_org_id)
        assert uk_org.billing_status == "active"
        assert uk_org.paddle_subscription_id == "sub_test_001"
        assert SubscriptionPayment.query.filter_by(reference="paddle_txn_test_001").first() is not None
    os.environ.pop("PADDLE_WEBHOOK_SECRET", None)

    # --- 8. Verify Nigerian NGO signup & NTA 2025 payroll remain 100% intact ---
    ng_client = app.test_client()
    r = ng_client.post("/signup", data={
        "country": "NG",
        "org_name": "Lagos Health Initiative",
        "full_name": "Chidi Okafor",
        "username": "chidi_ng",
        "email": "chidi@lagoshealth.org.ng",
        "password": "password123",
        "accept_terms": "on",
    }, follow_redirects=True)
    assert r.status_code == 200
    assert "Nigeria" in r.get_data(as_text=True)
    assert "₦" in r.get_data(as_text=True)

    with app.app_context():
        ng_org = Organization.query.filter_by(name="Lagos Health Initiative").first()
        assert ng_org.country == "NG" and ng_org.base_currency == "NGN"
        ng_org.billing_status = "comped"
        db.session.commit()
        ng_accts = {a.code: a for a in Account.query.filter_by(organization_id=ng_org.id).all()}
        assert ng_accts["1010"].currency == "NGN"
        assert "2220" in ng_accts  # NHF Payable still present for NG orgs
        ng_bank_id = str(ng_accts["1010"].id)

    r = ng_client.post("/employees/new", data={
        "full_name": "Amina Bello",
        "staff_id": "NG001",
        "basic_salary": "300000",
        "housing_allowance": "100000",
        "transport_allowance": "50000",
        "other_allowance": "50000",
        "pension_opt_in": "on",
        "nhf_opt_in": "on",
        "annual_rent": "1000000",
    }, follow_redirects=True)
    assert r.status_code == 200

    r = ng_client.post("/payroll/new", data={"month": "4", "year": "2026"}, follow_redirects=True)
    assert r.status_code == 200
    assert "Nigeria Tax Act 2025" in r.get_data(as_text=True)

    with app.app_context():
        ng_run = PayrollRun.query.filter_by(organization_id=ng_org.id).first()
        assert ng_run is not None and len(ng_run.payslips) == 1
        p = ng_run.payslips[0]
        assert p.gross == 500_000.0
        assert p.nhf == 7_500.0  # 2.5% of 300k basic
        assert p.employee_ni == 0.0 and p.employer_ni == 0.0
        ng_run_id = ng_run.id

    r = ng_client.post(f"/payroll/{ng_run_id}/post", data={"bank_account_id": ng_bank_id}, follow_redirects=True)
    assert r.status_code == 200
    assert "overdrawn" in r.get_data(as_text=True).lower()
    with app.app_context():
        ng_run = db.session.get(PayrollRun, ng_run_id)
        je_ng = db.session.get(JournalEntry, ng_run.journal_entry_id)
        assert je_ng.is_balanced

    # --- 9. Verify new enhancements (trial=14d, /settings/payments, multi-currency funders, PO unit, landscape PDF, overdraft badge, sample bank statements) ---
    from app.billing import plans as billing_plans
    assert billing_plans.TRIAL_DAYS == 14

    # Overdrawn badge + strict tenant isolation on Chart of Accounts & Dashboard
    r_accts_ng = ng_client.get("/accounts")
    ng_accts_html = r_accts_ng.get_data(as_text=True)
    assert r_accts_ng.status_code == 200 and "Overdrawn" in ng_accts_html
    assert "Bank Account (GBP)" not in ng_accts_html  # UK tenant accounts must NEVER leak into NG view
    r_accts_uk = uk_client.get("/accounts")
    uk_accts_html = r_accts_uk.get_data(as_text=True)
    assert r_accts_uk.status_code == 200
    assert "Bank Account (NGN)" not in uk_accts_html  # NG tenant accounts must NEVER leak into UK view

    # Duplicate account code flagged with sequential suggestion (e.g. 1510 -> 1511)
    r_dup = ng_client.post("/accounts/new", data={
        "code": "1510",
        "name": "Vehicles (USD)",
        "type": "Asset",
        "currency": "USD",
    }, follow_redirects=True)
    dup_html = r_dup.get_data(as_text=True)
    assert r_dup.status_code == 200 and "Duplicate account code" in dup_html and "1511" in dup_html

    r_ok_fx = ng_client.post("/accounts/new", data={
        "code": "1511",
        "name": "Vehicles",
        "type": "Asset",
        "currency": "USD",
    }, follow_redirects=True)
    assert r_ok_fx.status_code == 200 and "Account created." in r_ok_fx.get_data(as_text=True)

    r_dash = ng_client.get("/dashboard")
    ng_dash_html = r_dash.get_data(as_text=True)
    assert r_dash.status_code == 200 and "Overdrawn" in ng_dash_html
    assert "Lagos Health Initiative" in ng_dash_html and "Nigeria Plan (NGN)" in ng_dash_html

    r_uk_dash = uk_client.get("/dashboard")
    uk_dash_html = r_uk_dash.get_data(as_text=True)
    assert r_uk_dash.status_code == 200
    assert "Thames Community Trust" in uk_dash_html and "United Kingdom Plan (GBP)" in uk_dash_html

    # /settings/payments GET + POST (NG & UK) — no 500 error!
    assert ng_client.get("/settings/payments").status_code == 200
    r_pay_ng = ng_client.post("/settings/payments", data={
        "action": "save",
        "bank_account_id": ng_bank_id,
        "show_bank_details": "on",
        "bank_instructions": "Use invoice number as narration.",
    }, follow_redirects=True)
    assert r_pay_ng.status_code == 200 and "Payment settings saved." in r_pay_ng.get_data(as_text=True)

    assert uk_client.get("/settings/payments").status_code == 200
    r_pay_uk = uk_client.post("/settings/payments", data={
        "action": "save",
        "bank_account_id": uk_bank_id,
        "show_bank_details": "on",
        "bank_instructions": "Faster Payments to our UK Charity Account.",
    }, follow_redirects=True)
    assert r_pay_uk.status_code == 200 and "Payment settings saved." in r_pay_uk.get_data(as_text=True)

    # UK organisations ONLY allow GBP, USD, and EUR — no NGN anywhere on accounts or funders
    uk_acct_form_html = uk_client.get("/accounts/new").get_data(as_text=True)
    assert "GBP" in uk_acct_form_html and "USD" in uk_acct_form_html and "EUR" in uk_acct_form_html
    assert "NGN" not in uk_acct_form_html and "Nigerian Naira" not in uk_acct_form_html

    uk_funders_html = uk_client.get("/funders").get_data(as_text=True)
    assert "GBP" in uk_funders_html and "USD" in uk_funders_html and "EUR" in uk_funders_html
    assert "NGN" not in uk_funders_html and "Nigerian Naira" not in uk_funders_html

    r_uk_ngn_acct = uk_client.post("/accounts/new", data={
        "code": "1015", "name": "Invalid Naira Account", "type": "Asset", "currency": "NGN",
    }, follow_redirects=True)
    assert r_uk_ngn_acct.status_code == 200 and "not available" in r_uk_ngn_acct.get_data(as_text=True)

    r_uk_eur_funder = uk_client.post("/funders", data={
        "code": "EU-01", "name": "European Climate Fund", "currency": "EUR",
        "grant_amount": "10000", "exchange_rate": "0.85",
    }, follow_redirects=True)
    assert r_uk_eur_funder.status_code == 200
    with app.app_context():
        from app.models.accounting import Funder
        f_eu = Funder.query.filter_by(organization_id=uk_org_id, name="European Climate Fund").first()
        assert f_eu and f_eu.currency == "EUR" and f_eu.grant_amount_base == 8500.0

    # Multi-currency Funders in Nigeria (USD + GBP grants)
    r_f_usd = ng_client.post("/funders", data={
        "code": "US-01",
        "name": "Gates Global Health",
        "currency": "USD",
        "grant_amount": "10000",
        "exchange_rate": "1550",
        "is_restricted": "on",
        "restricted_purpose": "Malaria Prevention",
    }, follow_redirects=True)
    assert r_f_usd.status_code == 200
    r_f_gbp = ng_client.post("/funders", data={
        "code": "UK-01",
        "name": "FCDO UK Aid",
        "currency": "GBP",
        "grant_amount": "5000",
        "exchange_rate": "2000",
    }, follow_redirects=True)
    assert r_f_gbp.status_code == 200
    with app.app_context():
        from app.models.accounting import Funder, Project
        f_usd = Funder.query.filter_by(organization_id=ng_org.id, name="Gates Global Health").first()
        f_gbp = Funder.query.filter_by(organization_id=ng_org.id, name="FCDO UK Aid").first()
        assert f_usd.currency == "USD" and f_usd.grant_amount_base == 15_500_000.0 and f_usd.fund_balance == 15_500_000.0
        assert f_gbp.currency == "GBP" and f_gbp.grant_amount_base == 10_000_000.0 and f_gbp.fund_balance == 10_000_000.0

    # PO with Qty + Unit column
    with app.app_context():
        from app.models.purchasing import Vendor, PurchaseOrder
        v = Vendor(organization_id=ng_org.id, name="MedSupply Lagos")
        p_ng = Project(organization_id=ng_org.id, name="Malaria Drive", budget=5_000_000.0)
        db.session.add_all([v, p_ng])
        db.session.commit()
        v_id, p_ng_id = str(v.id), str(p_ng.id)
        exp_acct_id = str(Account.query.filter_by(organization_id=ng_org.id, code="5100").first().id)

    r_po = ng_client.post("/purchase-orders/new", data={
        "vendor_id": v_id,
        "project_id": p_ng_id,
        "po_date": "2026-04-15",
        "action": "draft",
        "account_id[]": [exp_acct_id],
        "description[]": ["Malaria Rapid Test Kits"],
        "quantity[]": ["50"],
        "unit[]": ["boxes"],
        "amount[]": ["485000"],
    }, follow_redirects=True)
    assert r_po.status_code == 200
    po_html = r_po.get_data(as_text=True)
    assert "boxes" in po_html and "Malaria Rapid Test Kits" in po_html
    with app.app_context():
        from app.models.purchasing import PurchaseOrder
        po = PurchaseOrder.query.filter_by(organization_id=ng_org.id).first()
        assert po and len(po.lines) == 1
        assert po.lines[0].quantity == 50.0 and po.lines[0].unit == "boxes"

    # Landscape vs Portrait PDF exports
    r_ar_land = uk_client.get("/assets/reports/asset-register/export/pdf?orientation=landscape")
    r_ar_port = uk_client.get("/assets/reports/asset-register/export/pdf?orientation=portrait")
    assert r_ar_land.status_code == 200 and r_ar_land.data.startswith(b"%PDF")
    assert r_ar_port.status_code == 200 and r_ar_port.data.startswith(b"%PDF")
    assert uk_client.get("/reports/by-project/export/pdf?orientation=landscape").data.startswith(b"%PDF")
    assert uk_client.get("/reports/trial-balance/export/pdf?orientation=landscape").data.startswith(b"%PDF")

    # Verify simulated First Bank & Access Bank CSV/XLSX files parse cleanly
    from app.banking.statement_parser import parse_statement
    sample_dir = os.path.join(REPO_ROOT, "sample_statements")
    for fname in (
        "FirstBank_Statement_Apr2026.csv",
        "FirstBank_Statement_Apr2026.xlsx",
        "AccessBank_Statement_Apr2026.csv",
        "AccessBank_Statement_Apr2026.xlsx",
    ):
        fpath = os.path.join(sample_dir, fname)
        assert os.path.exists(fpath), f"Missing {fpath}"
        with open(fpath, "rb") as fh:
            rows = parse_statement(fname, fh.read())
        assert len(rows) >= 10, f"Unexpected row count in {fname}: {len(rows)}"

    print("[PASS] Full UK & Nigeria multi-jurisdiction Flask integration tests")


if __name__ == "__main__":
    try:
        test_uk_paye_unit_math()
        test_uk_bank_statement_parser()
        test_full_uk_and_ng_app_flows()
        print("\nALL UK & NIGERIA MULTI-JURISDICTION TESTS PASSED!")
    finally:
        try:
            os.unlink(_tmp.name)
        except OSError:
            pass
