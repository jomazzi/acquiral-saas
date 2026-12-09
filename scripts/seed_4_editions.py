"""Seed 4 rich Organisation-tier showcase workspaces covering all 4 Acquiral editions:
  1. NGN NGO -> username: admin_ng      | password: password123
  2. NGN SME -> username: admin_ng_sme  | password: password123
  3. UK NGO  -> username: admin_uk_ngo  | password: password123
  4. UK SME  -> username: admin_uk_sme  | password: password123

All data is created via real Flask routes (journal postings, VAT, NTA 2025 / UK HMRC
PAYE payroll, straight-line depreciation, invoices, partial payments, bills, and bank
imports) so every ledger, balance sheet, cash flow, and report reconciles accurately.

Usage:
    PYTHONPATH=. python scripts/seed_4_editions.py
    PYTHONPATH=. python scripts/seed_4_editions.py --reset
"""
import io
import os
import re
import sys
from datetime import datetime, timedelta, timezone

from app import create_app, set_tenant
from app.extensions import db
from app.models.accounting import Account, Funder, JournalEntry, JournalLine, Project
from app.models.assets import FixedAsset
from app.models.banking import BankStatementImport, BankTransaction
from app.models.invoicing import CatalogItem, CreditNote, Customer, Invoice, InvoiceLine, InvoiceSettlement, Quote, QuoteLine, RecurringTemplate
from app.models.payroll import Employee, PayrollRun, Payslip
from app.models.purchasing import Bill, BillLine, BillSettlement, POAuditTrail, POLine, PurchaseOrder, Vendor
from app.models.tenant import Organization, User

PASSWORD = "password123"

EDITIONS = [
    {
        "slug": "showcase-ngn-ngo",
        "org_name": "HopeBridge Foundation Nigeria",
        "username": "admin_ng",
        "full_name": "Adaeze Okafor",
        "email": "adaeze@hopebridge-demo.example",
        "country": "NG",
        "org_type": "ngo",
        "currency": "NGN",
        "theme": "navy_gold",
        "tagline": "RC/IT 84210 · Abuja & Lagos, Nigeria",
        "vat_rate": "7.5",
        "funders": [
            ("Global Health Alliance", "Primary healthcare and WASH donor grants."),
            ("West Africa Education Trust", "Girls STEM and community literacy grants."),
        ],
        "projects": [
            ("Clean Water & WASH Programme — Ogun", "45000000"),
            ("Community Girls STEM Initiative — Abuja", "28000000"),
        ],
        "journals": [
            ("2026-08-05", "Grant tranche 1 — Global Health Alliance", "income", 24000000),
            ("2026-09-10", "Community borehole construction — Phase 1", "expense", 6800000),
            ("2026-10-04", "Grant tranche 1 — West Africa Education Trust", "income", 16500000),
            ("2026-10-18", "Field monitoring & community health outreach", "expense", 2450000),
            ("2026-11-12", "STEM learning kits & teacher stipends", "expense", 3100000),
            ("2026-12-02", "Donor disbursement — Q4 WASH expansion", "income", 12000000),
        ],
        "assets": [
            ("Toyota Hilux 4x4 Field Vehicle", "Vehicles", "28500000", "3500000", "6", "2026-06-15"),
            ("15KVA Solar Inverter System", "Office Equipment", "4800000", "400000", "5", "2026-07-10"),
        ],
        "employees": [
            {"staff_id": "HBF-001", "full_name": "Chiamaka Nwosu", "role_title": "Programmes Director", "basic_salary": "480000", "housing_allowance": "160000", "transport_allowance": "70000", "pension_opt_in": "on", "nhf_opt_in": "on"},
            {"staff_id": "HBF-002", "full_name": "Ibrahim Musa", "role_title": "Grant Finance Manager", "basic_salary": "360000", "housing_allowance": "120000", "transport_allowance": "55000", "pension_opt_in": "on", "nhf_opt_in": "on"},
            {"staff_id": "HBF-003", "full_name": "Folake Adeyemi", "role_title": "M&E Officer", "basic_salary": "280000", "housing_allowance": "95000", "transport_allowance": "45000", "pension_opt_in": "on"},
        ],
        "catalog": [
            ("Grant Compliance Workshop", "SRV-001", "workshop", "950000", "250000"),
            ("Community Impact Assessment", "SRV-002", "project", "1450000", "400000"),
            ("Annual Financial Systems Audit Prep", "SRV-003", "engagement", "1200000", "300000"),
        ],
        "customers": [
            ("Civic Partners West Africa", "finance@civicpartners.example", "0803-410-2200", "14 Aminu Kano Cres, Wuse II, Abuja"),
            ("Sahel Impact Network", "accounts@sahelimpact.example", "0809-880-1122", "22 Adeola Odeku St, Victoria Island, Lagos"),
        ],
        "invoices": [
            ("2026-10-05", "2026-11-04", "Annual Impact Assessment Advisory", 1450000, "paid", 1450000),
            ("2026-11-10", "2026-12-10", "Grant Compliance Training — Cohort 2", 950000, "partial", 500000),
            ("2026-12-03", "2027-01-02", "Q1 Donor Audit Readiness Review", 1200000, "draft", 0),
        ],
        "vendors": [
            ("AquaDrill Engineering Ltd", "billing@aquadrill.example", "0802-555-8801", "Plot 9 Industrial Estate, Ikeja, Lagos"),
            ("SolarGrid Solutions Nigeria", "sales@solargrid.example", "0806-771-4490", "8 Herbert Macaulay Way, Yaba, Lagos"),
        ],
        "bills": [
            ("2026-11-05", "2026-12-05", "Borehole pump servicing & filtration", 1350000, True),
            ("2026-11-22", "2026-12-22", "Quarterly office solar maintenance", 620000, False),
        ],
        "bank_csv": (
            "Date,Description,Debit,Credit\n"
            "2026-12-01,POS - Office Stationery Hub,68500.00,\n"
            "2026-12-04,Transfer - Civic Partners Advisory Fee,,1558750.00\n"
            "2026-12-06,Bank Maintenance & SMS Fee,4500.00,\n"
        ),
    },
    {
        "slug": "showcase-ngn-sme",
        "org_name": "Vanguard Logistics & Tech Ltd",
        "username": "admin_ng_sme",
        "full_name": "Tunde Balogun",
        "email": "tunde@vanguardtech-demo.example",
        "country": "NG",
        "org_type": "sme",
        "currency": "NGN",
        "theme": "ocean_sky",
        "tagline": "RC 1984320 · TIN 21048921-0001 · Victoria Island, Lagos",
        "vat_rate": "7.5",
        "funders": [],
        "projects": [
            ("Lagos Express Fleet Division", "32000000"),
            ("Enterprise Cloud Integration — Q4", "18500000"),
        ],
        "journals": [
            ("2026-08-03", "Shareholder working capital & fleet funding", "income", 18000000),
            ("2026-09-14", "Warehouse lease & cold-chain utilities", "expense", 4200000),
            ("2026-10-08", "Enterprise logistics retainer revenue", "income", 11500000),
            ("2026-10-24", "Fleet diesel & highway maintenance", "expense", 2950000),
            ("2026-11-15", "Cloud software subscriptions & server hosting", "expense", 1850000),
            ("2026-12-01", "Q4 enterprise contract milestone billing", "income", 14200000),
        ],
        "assets": [
            ("Mercedes Sprinter Delivery Van", "Vehicles", "24000000", "3000000", "5", "2026-06-20"),
            ("Enterprise Rack Servers & Routers", "IT Equipment", "6500000", "500000", "4", "2026-07-05"),
        ],
        "employees": [
            {"staff_id": "VLT-001", "full_name": "Kemi Adewale", "role_title": "Operations Manager", "basic_salary": "520000", "housing_allowance": "180000", "transport_allowance": "80000", "pension_opt_in": "on", "nhf_opt_in": "on"},
            {"staff_id": "VLT-002", "full_name": "Chinedu Eze", "role_title": "Lead Systems Engineer", "basic_salary": "450000", "housing_allowance": "140000", "transport_allowance": "65000", "pension_opt_in": "on", "nhf_opt_in": "on"},
            {"staff_id": "VLT-003", "full_name": "Sadiq Bello", "role_title": "Fleet & Billing Coordinator", "basic_salary": "290000", "housing_allowance": "90000", "transport_allowance": "45000", "pension_opt_in": "on"},
        ],
        "catalog": [
            ("Dedicated Last-Mile Fleet Retainer", "LOG-100", "month", "2400000", "1100000"),
            ("ERP & Cloud Infrastructure Setup", "TCH-200", "project", "3500000", "1250000"),
            ("Monthly Managed IT Support", "TCH-210", "month", "850000", "320000"),
        ],
        "customers": [
            ("Meridian Retail Group Plc", "ap@meridianretail.example", "0803-990-1200", "44 Broad Street, Marina, Lagos"),
            ("Kora Foods Distribution", "finance@korafoods.example", "0812-340-7788", "18 Opebi Road, Ikeja, Lagos"),
        ],
        "invoices": [
            ("2026-10-08", "2026-11-07", "Enterprise Cloud Setup — Phase 1", 3500000, "paid", 3500000),
            ("2026-11-12", "2026-12-12", "Dedicated Fleet Retainer — November", 2400000, "partial", 1200000),
            ("2026-12-04", "2027-01-03", "Managed IT Support — December", 850000, "draft", 0),
        ],
        "vendors": [
            ("TotalEnergies Fleet Services", "accounts@fleetenergy.example", "0809-100-4411", "Apapa Expressway, Lagos"),
            ("MainOne Fiber Networks", "billing@fibergrid.example", "0805-882-3310", "Lekki Phase 1, Lagos"),
        ],
        "bills": [
            ("2026-11-08", "2026-12-08", "Monthly fleet fuel cards & servicing", 1480000, True),
            ("2026-11-26", "2026-12-26", "Dedicated enterprise fiber bandwidth", 540000, False),
        ],
        "bank_csv": (
            "Date,Description,Debit,Credit\n"
            "2026-12-02,POS - Expressway Fuel Depot,185000.00,\n"
            "2026-12-05,NIP Transfer - Meridian Retail Settlement,,3762500.00\n"
            "2026-12-07,Account Maintenance Charge,5250.00,\n"
        ),
    },
    {
        "slug": "showcase-uk-ngo",
        "org_name": "Thames Global Relief Trust",
        "username": "admin_uk_ngo",
        "full_name": "Eleanor Vance",
        "email": "eleanor@thamesrelief-demo.example",
        "country": "GB",
        "org_type": "ngo",
        "currency": "GBP",
        "theme": "emerald_slate",
        "tagline": "Charity No. 1194820 · Canary Wharf, London E14",
        "vat_rate": "20.0",
        "paye_ref": "120/TR48291",
        "ao_ref": "120PA00948210",
        "charity_no": "1194820",
        "funders": [
            ("UK Community Aid Foundation", "Restricted UK youth & diaspora resilience grants."),
            ("Commonwealth Health Partnership", "Cross-border maternal health funding (UK & Africa)."),
        ],
        "projects": [
            ("London Youth Digital Academy", "140000"),
            ("Commonwealth Maternal Health Grant", "195000"),
        ],
        "journals": [
            ("2026-08-06", "Restricted grant receipt — UK Community Aid", "income", 85000),
            ("2026-09-12", "Youth digital lab equipment & facilitation", "expense", 19400),
            ("2026-10-03", "Restricted grant — Commonwealth Health Partnership", "income", 110000),
            ("2026-10-20", "Partner clinic medical supplies shipment", "expense", 28500),
            ("2026-11-11", "London office rent & safeguarding training", "expense", 9800),
            ("2026-12-01", "Annual Gala & unrestricted donor appeals", "income", 42000),
        ],
        "assets": [
            ("Mobile Health Diagnostic Van", "Vehicles", "38000", "6000", "6", "2026-06-10"),
            ("Training Academy Laptops (20 units)", "IT Equipment", "16000", "1600", "4", "2026-07-01"),
        ],
        "employees": [
            {"staff_id": "TGR-001", "full_name": "Hannah Patel", "role_title": "Head of Programmes", "basic_salary": "4200", "tax_code": "1257L", "ni_category": "A", "pension_opt_in": "on", "pension_employee_pct": "5", "pension_employer_pct": "3"},
            {"staff_id": "TGR-002", "full_name": "David Osei", "role_title": "Grants Accountant", "basic_salary": "3600", "tax_code": "1257L", "ni_category": "A", "pension_opt_in": "on", "pension_employee_pct": "5", "pension_employer_pct": "3", "student_loan_plan": "plan2"},
            {"staff_id": "TGR-003", "full_name": "Claire Morrison", "role_title": "Donor Relations Officer", "basic_salary": "2950", "tax_code": "S1257L", "ni_category": "A", "pension_opt_in": "on", "pension_employee_pct": "5", "pension_employer_pct": "3"},
        ],
        "catalog": [
            ("Safeguarding & Governance Workshop", "TGR-01", "session", "1800", "450"),
            ("Grant Compliance Advisory", "TGR-02", "day", "950", "250"),
            ("Annual Impact Report Design", "TGR-03", "project", "2400", "700"),
        ],
        "customers": [
            ("Albion Civic Forum", "finance@albionforum.example", "+44 20 7946 0192", "18 Bishopsgate, London EC2N"),
            ("Northern Charities Network", "accounts@northcharities.example", "+44 161 496 0421", "42 King Street, Manchester M2"),
        ],
        "invoices": [
            ("2026-10-10", "2026-11-09", "Safeguarding Governance Workshop", 3600, "paid", 3600),
            ("2026-11-14", "2026-12-14", "Grant Compliance Advisory (3 days)", 2850, "partial", 1500),
            ("2026-12-03", "2027-01-02", "Impact Report Production", 2400, "draft", 0),
        ],
        "vendors": [
            ("Thames Medical Supplies UK", "invoices@thamesmed.example", "+44 20 7946 0884", "Unit 4 Docklands Park, London E16"),
            ("Crown Workspace London", "billing@crownspace.example", "+44 20 7946 0331", "100 Liverpool St, London EC2M"),
        ],
        "bills": [
            ("2026-11-06", "2026-12-06", "Maternal clinic diagnostic kits", 4600, True),
            ("2026-11-24", "2026-12-24", "Quarterly London workspace service charge", 2150, False),
        ],
        "bank_csv": (
            "Date,Description,Paid Out,Paid In\n"
            "2026-12-01,Direct Debit - Crown Workspace Ltd,1450.00,\n"
            "2026-12-04,Faster Payment - Albion Civic Forum,,4320.00\n"
            "2026-12-06,Barclays Business Account Fee,18.50,\n"
        ),
    },
    {
        "slug": "showcase-uk-sme",
        "org_name": "Sterling Advisory Group UK Ltd",
        "username": "admin_uk_sme",
        "full_name": "Oliver Grant",
        "email": "oliver@sterlinguk-demo.example",
        "country": "GB",
        "org_type": "sme",
        "currency": "GBP",
        "theme": "royal_indigo",
        "tagline": "Company No. 12849011 · VAT GB 384 2190 44 · London EC2",
        "vat_rate": "20.0",
        "paye_ref": "475/SA90214",
        "ao_ref": "475PA00811234",
        "charity_no": "",
        "funders": [],
        "projects": [
            ("FinTech Transformation — Client A", "95000"),
            ("UK Tax & CFO Retainers — Q4", "64000"),
        ],
        "journals": [
            ("2026-08-04", "Director capital & retainer receipts", "income", 62000),
            ("2026-09-15", "City office lease & professional indemnity", "expense", 14200),
            ("2026-10-06", "Strategy consulting milestone revenue", "income", 48500),
            ("2026-10-22", "Cloud infrastructure & specialist contractors", "expense", 11800),
            ("2026-11-13", "Client travel, marketing & software licenses", "expense", 6400),
            ("2026-12-02", "Q4 advisory retainers received", "income", 39000),
        ],
        "assets": [
            ("MacBook Pro & Studio Workstations", "IT Equipment", "18500", "2000", "4", "2026-06-15"),
            ("Executive Boardroom AV Suite", "Office Equipment", "9600", "1000", "5", "2026-07-12"),
        ],
        "employees": [
            {"staff_id": "SAG-001", "full_name": "Sophie Bennett", "role_title": "Principal Consultant", "basic_salary": "5400", "tax_code": "1257L", "ni_category": "A", "pension_opt_in": "on", "pension_employee_pct": "5", "pension_employer_pct": "3"},
            {"staff_id": "SAG-002", "full_name": "Marcus Reid", "role_title": "Senior Financial Analyst", "basic_salary": "4100", "tax_code": "1257L", "ni_category": "A", "pension_opt_in": "on", "pension_employee_pct": "5", "pension_employer_pct": "3", "student_loan_plan": "plan2"},
            {"staff_id": "SAG-003", "full_name": "Amara Mensah", "role_title": "Client Operations Lead", "basic_salary": "3250", "tax_code": "1257L", "ni_category": "A", "pension_opt_in": "on", "pension_employee_pct": "5", "pension_employer_pct": "3"},
        ],
        "catalog": [
            ("Fractional CFO Monthly Retainer", "ADV-100", "month", "4500", "1400"),
            ("Systems & Cloud Audit Engagement", "ADV-200", "project", "8200", "2600"),
            ("Board Strategy Workshop", "ADV-300", "day", "1950", "500"),
        ],
        "customers": [
            ("Northstar FinTech Ltd", "accounts@northstarfin.example", "+44 20 7946 0901", "30 St Mary Axe, London EC3A"),
            ("Harbour Logistics PLC", "ap@harbourplc.example", "+44 20 7946 0744", "55 Old Broad Street, London EC2M"),
        ],
        "invoices": [
            ("2026-10-09", "2026-11-08", "Systems & Cloud Audit Engagement", 8200, "paid", 8200),
            ("2026-11-11", "2026-12-11", "Fractional CFO Retainer — November", 4500, "partial", 2500),
            ("2026-12-04", "2027-01-03", "Board Strategy Workshop", 1950, "draft", 0),
        ],
        "vendors": [
            ("AWS Europe Cloud Services", "billing@cloud-eu.example", "+44 20 7946 0110", "1 Principal Place, London EC2A"),
            ("Bishopsgate Serviced Offices", "accounts@bishopsgate.example", "+44 20 7946 0552", "22 Bishopsgate, London EC2N"),
        ],
        "bills": [
            ("2026-11-07", "2026-12-07", "Monthly production cloud hosting", 2850, True),
            ("2026-11-25", "2026-12-25", "Executive office suite lease — December", 3400, False),
        ],
        "bank_csv": (
            "Date,Description,Paid Out,Paid In\n"
            "2026-12-01,Direct Debit - Bishopsgate Offices,3400.00,\n"
            "2026-12-04,Faster Payment - Northstar FinTech Ltd,,9840.00\n"
            "2026-12-07,HSBC Business Banking Fee,24.00,\n"
        ),
    },
]


def find_id(pattern, data):
    m = re.search(pattern, data)
    return m.group(1).decode() if m else None


def wipe_org(app, org):
    set_tenant(org.id)
    for model in [
        BankTransaction, BankStatementImport,
        CreditNote, InvoiceSettlement, InvoiceLine, Invoice,
        QuoteLine, Quote, RecurringTemplate, CatalogItem, Customer,
        BillSettlement, BillLine, Bill, POAuditTrail, POLine, PurchaseOrder, Vendor,
        Payslip, PayrollRun, Employee, FixedAsset,
        JournalLine, JournalEntry, Account, Project, Funder, User,
    ]:
        model.query.filter_by(organization_id=org.id).delete()
    db.session.commit()
    db.session.delete(org)
    db.session.commit()


def seed_edition(app, spec, reset=False):
    with app.app_context():
        # Ensure showcase username doesn't collide with older unrelated empty trial rows
        for stale in User.query.filter_by(username=spec["username"]).all():
            if stale.organization and stale.organization.slug != spec["slug"]:
                stale.username = f"legacy_{spec['username']}_{str(stale.id)[:6]}"
        db.session.commit()

        existing = Organization.query.filter_by(slug=spec["slug"]).first()
        if existing:
            if not reset:
                print(f"[SKIP] {spec['org_name']} ({spec['username']}) already exists (use --reset to rebuild).")
                return
            print(f"[RESET] Removing existing {spec['org_name']}...")
            wipe_org(app, existing)

    c = app.test_client()
    r = c.post(
        "/signup",
        data={
            "org_name": spec["org_name"],
            "country": spec["country"],
            "org_type": spec["org_type"],
            "full_name": spec["full_name"],
            "username": spec["username"],
            "email": spec["email"],
            "password": PASSWORD,
            "accept_terms": "on",
            "form_ts": "0",
        },
        follow_redirects=True,
    )
    assert r.status_code == 200, f"Signup failed for {spec['slug']}: {r.status_code}"

    # Configure Organisation-tier active subscription, verified email, branding, and exact slug
    with app.app_context():
        user = User.query.filter_by(username=spec["username"]).first()
        assert user is not None, f"User {spec['username']} not created!"
        org = user.organization
        org.slug = spec["slug"]
        org.billing_status = "active"
        org.plan_key = "organisation"
        org.plan_interval = "annual"
        org.plan_currency = spec["currency"]
        org.current_period_end = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(days=365)
        org.brand_theme = spec["theme"]
        org.brand_tagline = spec["tagline"]
        if spec.get("paye_ref"):
            org.paye_reference = spec["paye_ref"]
            org.accounts_office_reference = spec.get("ao_ref")
            org.charity_number = spec.get("charity_no") or None
            org.employment_allowance_claimed = True
        user.email_verified = True
        user.show_mivon_welcome = True
        org_id = org.id
        db.session.commit()

    # Log in cleanly so session is active even if signup went to verify_pending
    c.get("/logout", follow_redirects=True)
    r_in = c.post("/login", data={"username": spec["username"], "password": PASSWORD}, follow_redirects=True)
    assert r_in.status_code == 200

    # Funders (NGO only) & Projects / Jobs
    first_funder_id = ""
    for fname, fnotes in spec["funders"]:
        c.post("/funders", data={"name": fname, "notes": fnotes}, follow_redirects=True)
    if spec["funders"]:
        rf = c.get("/funders")
        f_ids = re.findall(rb"/funders/([0-9a-f-]{36})/edit", rf.data)
        first_funder_id = f_ids[0].decode() if f_ids else ""

    for idx, (pname, pbudget) in enumerate(spec["projects"]):
        c.post(
            "/projects",
            data={
                "name": pname,
                "funder_id": first_funder_id if (idx == 0 and first_funder_id) else "",
                "budget": pbudget,
                "start_date": "2026-01-01",
                "end_date": "2026-12-31",
            },
            follow_redirects=True,
        )

    # Fetch key accounts + first project
    with app.app_context():
        set_tenant(org_id)
        bank = Account.query.filter_by(code="1010").first() or Account.query.filter_by(is_cash_or_bank=True).first()
        income_acct = Account.query.filter_by(code="4000").first() or Account.query.filter_by(type="Income").first()
        exp_acct = Account.query.filter_by(code="5100").first() or Account.query.filter_by(type="Expense").first()
        bank_chg_acct = Account.query.filter_by(code="5700").first() or exp_acct
        first_proj = Project.query.order_by(Project.name).first()
        bank_id = str(bank.id)
        income_id = str(income_acct.id)
        exp_id = str(exp_acct.id)
        bank_chg_id = str(bank_chg_acct.id)
        proj_id = str(first_proj.id) if first_proj else ""
        db.session.commit()

    # Post balanced multi-month journal entries
    for jdate, jmemo, jkind, jamt in spec["journals"]:
        if jkind == "income":
            lines = [(bank_id, jamt, 0), (income_id, 0, jamt)]
        else:
            lines = [(exp_id, jamt, 0), (bank_id, 0, jamt)]
        c.post(
            "/journal/new",
            data={
                "entry_date": jdate,
                "memo": jmemo,
                "reference": "",
                "account_id[]": [l[0] for l in lines],
                "project_id[]": [proj_id, proj_id],
                "debit[]": [str(l[1]) for l in lines],
                "credit[]": [str(l[2]) for l in lines],
                "exchange_rate[]": ["1", "1"],
                "description[]": [jmemo, jmemo],
            },
            follow_redirects=True,
        )

    # Fixed Assets + Automated Straight-Line Depreciation
    for aname, acat, acost, asalv, alife, adate in spec["assets"]:
        c.post(
            "/assets/new",
            data={
                "name": aname,
                "category": acat,
                "cost": acost,
                "salvage_value": asalv,
                "useful_life_years": alife,
                "acquisition_date": adate,
                "paid_from": bank_id,
            },
            follow_redirects=True,
        )
    c.post("/assets/run-depreciation", data={"as_of": "2026-11-30"}, follow_redirects=True)

    # Employees & Posted Monthly Payroll Run
    for emp in spec["employees"]:
        c.post("/employees/new", data={**emp, "start_date": "2026-01-01", "project_id": proj_id}, follow_redirects=True)
    rp = c.post("/payroll/new", data={"month": "11", "year": "2026"}, follow_redirects=True)
    run_id = find_id(rb"/payroll/([0-9a-f-]{36})", rp.data)
    if run_id:
        c.post(f"/payroll/{run_id}/post", data={"bank_account_id": bank_id}, follow_redirects=True)

    # Products & Services Catalog
    for cname, sku, unit, sprice, cprice in spec["catalog"]:
        c.post(
            "/catalog",
            data={
                "name": cname,
                "sku": sku,
                "item_type": "service",
                "unit": unit,
                "sale_price": sprice,
                "cost_price": cprice,
                "default_vat_rate": spec["vat_rate"],
                "description": cname,
            },
            follow_redirects=True,
        )

    # Customers, Quote & Invoices (Paid, Partially Paid, Draft)
    for cname, cemail, cphone, caddr in spec["customers"]:
        c.post("/customers", data={"name": cname, "email": cemail, "phone": cphone, "address": caddr}, follow_redirects=True)
    rc = c.get("/customers")
    cust_ids = [m.decode() for m in re.findall(rb"/customers/([0-9a-f-]{36})/edit", rc.data)]
    cust1 = cust_ids[0] if cust_ids else ""
    cust2 = cust_ids[1] if len(cust_ids) > 1 else cust1

    # 1 Branded Quote
    if cust1:
        c.post(
            "/quotes/new",
            data={
                "customer_id": cust1,
                "issue_date": "2026-12-02",
                "expiry_date": "2027-01-01",
                "vat_rate": spec["vat_rate"],
                "notes": "Valid for 30 days. Convert to invoice in one click upon acceptance.",
                "description[]": [spec["catalog"][0][0]],
                "quantity[]": ["1"],
                "unit_price[]": [spec["catalog"][0][3]],
            },
            follow_redirects=True,
        )

    for idx, (idate, ddate, desc, price, target_status, pay_amt) in enumerate(spec["invoices"]):
        cid = cust1 if idx % 2 == 0 else cust2
        ri = c.post(
            "/invoices/new",
            data={
                "customer_id": cid,
                "issue_date": idate,
                "due_date": ddate,
                "vat_rate": spec["vat_rate"],
                "notes": "Net 30. Thank you for your partnership.",
                "description[]": [desc],
                "quantity[]": ["1"],
                "unit_price[]": [str(price)],
            },
            follow_redirects=True,
        )
        inv_id = find_id(rb"/invoices/([0-9a-f-]{36})", ri.data)
        if inv_id and target_status in ("paid", "partial"):
            c.post(f"/invoices/{inv_id}/send", follow_redirects=True)
            pay_data = {"bank_account_id": bank_id, "payment_date": "2026-11-28", "reference": f"PAY-{idx+101}"}
            if target_status == "partial" and pay_amt:
                pay_data["amount"] = str(pay_amt)
            c.post(f"/invoices/{inv_id}/record-payment", data=pay_data, follow_redirects=True)

    # Vendors & Bills (1 approved+paid, 1 approved open for AP Aging)
    for vname, vemail, vphone, vaddr in spec["vendors"]:
        c.post("/vendors", data={"name": vname, "email": vemail, "phone": vphone, "address": vaddr}, follow_redirects=True)
    rv = c.get("/vendors")
    vend_ids = [m.decode() for m in re.findall(rb"/vendors/([0-9a-f-]{36})/edit", rv.data)]
    vend1 = vend_ids[0] if vend_ids else ""
    vend2 = vend_ids[1] if len(vend_ids) > 1 else vend1

    for idx, (bdate, ddate, bdesc, bamt, mark_paid) in enumerate(spec["bills"]):
        vid = vend1 if idx == 0 else vend2
        if not vid:
            continue
        rb = c.post(
            "/bills/new",
            data={
                "vendor_id": vid,
                "bill_date": bdate,
                "due_date": ddate,
                "reference": f"SUP-{idx+201}",
                "notes": "Supplier invoice",
                "description[]": [bdesc],
                "account_id[]": [exp_id],
                "amount[]": [str(bamt)],
            },
            follow_redirects=True,
        )
        bill_id = find_id(rb"/bills/([0-9a-f-]{36})", rb.data)
        if bill_id:
            c.post(f"/bills/{bill_id}/approve", follow_redirects=True)
            if mark_paid:
                c.post(
                    f"/bills/{bill_id}/record-payment",
                    data={"bank_account_id": bank_id, "payment_date": "2026-11-29", "reference": f"BPAY-{idx+201}"},
                    follow_redirects=True,
                )

    # Bank Statement Import (3 lines, match 1 bank fee, leave 2 unmatched for live demo)
    c.post(
        f"/banking/{bank_id}/import",
        data={"statement_file": (io.BytesIO(spec["bank_csv"].encode("utf-8")), f"{spec['slug']}-dec-2026.csv")},
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    rbank = c.get(f"/banking/{bank_id}/reconcile")
    txn_ids = [m.decode() for m in re.findall(rb"/banking/transactions/([0-9a-f-]{36})/ignore", rbank.data)]
    if len(txn_ids) >= 3:
        c.post(
            f"/banking/transactions/{txn_ids[-1]}/match-new",
            data={"contra_account_id": bank_chg_id, "memo": "Monthly bank charges"},
            follow_redirects=True,
        )

    print(f"[OK] Seeded {spec['org_name']} ({spec['country']}/{spec['org_type'].upper()}, Organisation plan) -> login: {spec['username']} / {PASSWORD}")


def main():
    app = create_app()
    app.config["WTF_CSRF_ENABLED"] = False
    app.config["TESTING"] = True
    reset = "--reset" in sys.argv
    for spec in EDITIONS:
        seed_edition(app, spec, reset=reset)
    print("\nAll 4 Organisation-tier showcase workspaces are ready!")


if __name__ == "__main__":
    main()
