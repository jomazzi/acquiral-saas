"""
Local Development Server for Acquiral.
Enables instant browser testing at http://127.0.0.1:5000 with zero external setup.
"""
import os
import sys
import unittest.mock as mock

# 1. Use local SQLite database if no PostgreSQL URL is provided
if not os.environ.get("DATABASE_URL") or "postgresql" in os.environ.get("DATABASE_URL", ""):
    db_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "acquiral_dev.db")
    os.environ["DATABASE_URL"] = f"sqlite:///{db_path}"

# 2. Safe lightweight mocks for optional export/reporting packages if not installed locally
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
        try:
            __import__(mod)
        except ImportError:
            sys.modules[mod] = mock.MagicMock()

from app import create_app
from app.extensions import db
from app.models.tenant import Organization, User
from app.models.accounting import Project, Account, Funder
from app.models.banking import ReconciliationDifference
from app.models.purchasing import Vendor, PurchaseOrder, POLine, POAuditTrail, next_po_number
from datetime import date, datetime

app = create_app()

def seed_local_demo_data():
    """Seeds a ready-to-test organization, team with limits, project, and accounts."""
    with app.app_context():
        db.create_all()

        org = Organization.query.filter_by(slug="health-action").first()
        if not org:
            print("Seeding demo tenant and accounts for local browser testing...")
            org = Organization(name="Health Action Initiative", slug="health-action", billing_status="comped")
            db.session.add(org)
            db.session.commit()

            # Seed Users across all approval tiers
            admin = User(
                organization_id=org.id, username="admin", full_name="System Administrator",
                role="admin", email="admin@acquiral.local"
            )
            admin.set_password("password123")

            director = User(
                organization_id=org.id, username="director", full_name="Dr. David Director",
                role="director", email="director@acquiral.local"
            )
            director.set_password("password123")

            finance_mgr = User(
                organization_id=org.id, username="finance_mgr", full_name="Fatima Finance Manager",
                role="finance_manager", approval_limit=1_000_000.0, email="finance@acquiral.local"
            )
            finance_mgr.set_password("password123")

            prog_officer = User(
                organization_id=org.id, username="program_officer", full_name="Peter Program Officer",
                role="program_officer", approval_limit=0.0, email="officer@acquiral.local"
            )
            prog_officer.set_password("password123")

            db.session.add_all([admin, director, finance_mgr, prog_officer])

            # Seed Chart of Accounts
            accounts = [
                Account(organization_id=org.id, code="1000", name="Cash on Hand", type="Asset", is_cash_or_bank=True),
                Account(organization_id=org.id, code="1010", name="First Bank - Grant Account", type="Asset", is_cash_or_bank=True),
                Account(organization_id=org.id, code="2000", name="Accounts Payable", type="Liability"),
                Account(organization_id=org.id, code="5100", name="Medical Supplies & Kits", type="Expense"),
                Account(organization_id=org.id, code="5200", name="Logistics & Vehicle Fuel", type="Expense"),
                Account(organization_id=org.id, code="5300", name="Community Training Workshops", type="Expense"),
                Account(organization_id=org.id, code="SUS-118", name="Suspense Account", type="Liability"),
            ]
            db.session.add_all(accounts)

            # Seed Funder & Project
            funder = Funder(organization_id=org.id, name="Global Health Alliance")
            db.session.add(funder)
            db.session.flush()

            project = Project(
                organization_id=org.id,
                name="Maternal & Child Health Grant 2026",
                funder_id=funder.id,
                budget=5_000_000.0,  # ₦5,000,000.00
                start_date=date(2026, 1, 1),
                end_date=date(2026, 12, 31),
            )
            db.session.add(project)

            # Seed Vendor
            vendor = Vendor(
                organization_id=org.id,
                name="Apex Pharmaceuticals & Logistics Ltd",
                email="orders@apexpharma.ng",
                phone="+234 803 123 4567",
            )
            db.session.add(vendor)
            db.session.commit()
            print("Demo tenant seeded successfully!")
        else:
            print("Demo tenant already exists in local database.")

if __name__ == "__main__":
    seed_local_demo_data()
    port = int(os.environ.get("PORT", 5000))
    print("\n" + "=" * 70)
    print(f"Acquiral Local Dev Server running at http://127.0.0.1:{port}/")
    print("Pre-seeded test credentials (password: password123 for all):")
    print("  - Admin:           admin")
    print("  - Program Officer: program_officer")
    print("  - Finance Manager: finance_mgr  (Approval Limit: ₦1,000,000.00)")
    print("  - Director:        director     (Executive Approval)")
    print("=" * 70 + "\n")

    try:
        from waitress import serve
        serve(app, host="127.0.0.1", port=port)
    except ImportError:
        app.run(host="127.0.0.1", port=port, debug=False)
