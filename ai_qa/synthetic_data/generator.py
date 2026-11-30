"""
Synthetic Test Data Generator for Acquiral AI-QA System.
Produces realistic, fully isolated test fixtures (Organizations, Users with Limits,
Donors, Projects with Budgets, Chart of Accounts, Vendors, Employees, and Bank Feeds).
STRICT PRIVACY GUARANTEE: Uses 100% synthetic, non-production data.
"""
from datetime import date, timedelta
from typing import Dict, Any

class SyntheticDataGenerator:
    """Generates standardized synthetic payloads and models for UAT test execution."""

    @staticmethod
    def get_organization_fixture() -> Dict[str, Any]:
        return {
            "name": "Social Action QA Test Institute",
            "slug": "social-action-qa-staging",
            "billing_status": "comped",
        }

    @staticmethod
    def get_user_fixtures() -> Dict[str, Dict[str, Any]]:
        return {
            "admin": {
                "username": "qa_admin",
                "full_name": "QA System Administrator",
                "role": "admin",
                "approval_limit": 0.0,
                "password": "qaPassword123!",
                "email": "qa_admin@socialaction-staging.org",
            },
            "director": {
                "username": "qa_director",
                "full_name": "Dr. Amina Executive Director",
                "role": "director",
                "approval_limit": 0.0,
                "password": "qaPassword123!",
                "email": "qa_director@socialaction-staging.org",
            },
            "finance_manager": {
                "username": "qa_financemgr",
                "full_name": "Emeka Finance & Admin Manager",
                "role": "finance_manager",
                "approval_limit": 1_000_000.0, # Delegated limit ₦1M
                "password": "qaPassword123!",
                "email": "qa_finance@socialaction-staging.org",
            },
            "program_officer": {
                "username": "qa_programofficer",
                "full_name": "Zainab Program Officer",
                "role": "program_officer",
                "approval_limit": 0.0,
                "password": "qaPassword123!",
                "email": "qa_officer@socialaction-staging.org",
            },
            "staff": {
                "username": "qa_staff",
                "full_name": "Chidi Field Staff",
                "role": "user",
                "approval_limit": 0.0,
                "password": "qaPassword123!",
                "email": "qa_staff@socialaction-staging.org",
            },
            "auditor": {
                "username": "qa_auditor",
                "full_name": "Independent Institutional Auditor",
                "role": "auditor",
                "approval_limit": 0.0,
                "password": "qaPassword123!",
                "email": "qa_auditor@socialaction-staging.org",
            },
        }

    @staticmethod
    def get_chart_of_accounts() -> list:
        return [
            {"code": "1000", "name": "Cash on Hand", "type": "Asset", "is_cash_or_bank": True},
            {"code": "1010", "name": "Zenith Bank - Grant Account", "type": "Asset", "is_cash_or_bank": True},
            {"code": "1500", "name": "Office Equipment", "type": "Asset", "is_cash_or_bank": False},
            {"code": "1510", "name": "Vehicles", "type": "Asset", "is_cash_or_bank": False},
            {"code": "2000", "name": "Accounts Payable", "type": "Liability", "is_cash_or_bank": False},
            {"code": "2100", "name": "PAYE Tax Withholding Payable", "type": "Liability", "is_cash_or_bank": False},
            {"code": "2110", "name": "Pension Contributions Payable", "type": "Liability", "is_cash_or_bank": False},
            {"code": "2120", "name": "NHF Payable", "type": "Liability", "is_cash_or_bank": False},
            {"code": "3000", "name": "Restricted Grant Reserves", "type": "Equity", "is_cash_or_bank": False},
            {"code": "4000", "name": "Donor Grant Income", "type": "Income", "is_cash_or_bank": False},
            {"code": "5000", "name": "Salaries & Wages", "type": "Expense", "is_cash_or_bank": False},
            {"code": "5010", "name": "Employer Pension Contribution", "type": "Expense", "is_cash_or_bank": False},
            {"code": "5100", "name": "Community Borehole Equipment", "type": "Expense", "is_cash_or_bank": False},
            {"code": "5200", "name": "Logistics & Transport", "type": "Expense", "is_cash_or_bank": False},
            {"code": "5300", "name": "Civic Workshops & Capacity Building", "type": "Expense", "is_cash_or_bank": False},
            {"code": "5400", "name": "Depreciation Expense", "type": "Expense", "is_cash_or_bank": False},
            {"code": "SUS-118", "name": "Suspense Account", "type": "Liability", "is_cash_or_bank": False},
        ]

    @staticmethod
    def get_donor_and_project_fixtures() -> Dict[str, Any]:
        return {
            "funder": {
                "name": "Global Foundation for Social Action",
                "notes": "Restricted multi-year civic accountability grant",
            },
            "projects": [
                {
                    "name": "Clean Water and Community Sanitation 2026",
                    "budget": 10_000_000.0, # ₦10M
                    "start_date": date(2026, 1, 1),
                    "end_date": date(2026, 12, 31),
                },
                {
                    "name": "Civic Rights & Environmental Advocacy",
                    "budget": 6_000_000.0, # ₦6M
                    "start_date": date(2026, 1, 1),
                    "end_date": date(2026, 12, 31),
                },
            ],
            "vendors": [
                {
                    "name": "West Africa Solar & Borehole Solutions Ltd",
                    "email": "procurement@wasolar.ng",
                    "phone": "+234 802 000 1122",
                },
                {
                    "name": "Continental Field Logistics Services",
                    "email": "dispatch@continental-logistics.ng",
                    "phone": "+234 809 333 4455",
                },
            ]
        }

    @staticmethod
    def get_employee_fixtures() -> list:
        """Synthetic employee cases spanning lower, middle, and upper tax thresholds under NTA 2025."""
        return [
            {
                "staff_id": "QA-EMP-001",
                "full_name": "Aliyu Musa (Junior Field Assistant)",
                "role_title": "Field Assistant",
                "basic_salary": 50_000.0,
                "housing_allowance": 20_000.0,
                "transport_allowance": 10_000.0,
                "other_allowance": 0.0,
                "pension_opt_in": True,
                "nhf_opt_in": True,
                "annual_rent": 180_000.0,
                "scenario": "Low-Income Bracket (Within ₦800,000 Zero-Rate Exempt Band)"
            },
            {
                "staff_id": "QA-EMP-002",
                "full_name": "Ngozi Okafor (Finance Officer)",
                "role_title": "Finance Officer",
                "basic_salary": 200_000.0,
                "housing_allowance": 120_000.0,
                "transport_allowance": 60_000.0,
                "other_allowance": 20_000.0,
                "pension_opt_in": True,
                "nhf_opt_in": True,
                "annual_rent": 1_200_000.0,
                "scenario": "Middle-Income Tier (15% Progressive PAYE Band with ₦500k Rent Relief Cap)"
            },
            {
                "staff_id": "QA-EMP-003",
                "full_name": "Tunde Bakare (Senior Technical Director)",
                "role_title": "Technical Director",
                "basic_salary": 800_000.0,
                "housing_allowance": 500_000.0,
                "transport_allowance": 250_000.0,
                "other_allowance": 150_000.0,
                "pension_opt_in": True,
                "nhf_opt_in": False,
                "annual_rent": 3_500_000.0,
                "scenario": "Executive Bracket (18% to 21% Tax Band with Maximum Rent Relief)"
            }
        ]

    @staticmethod
    def get_sample_bank_statement() -> list:
        today = date.today()
        return [
            {"date": (today - timedelta(days=10)).isoformat(), "reference": "TRF/DONOR/GFSA-001", "description": "Global Foundation Grant Tranche 1", "amount": 5_000_000.0, "type": "credit"},
            {"date": (today - timedelta(days=7)).isoformat(), "reference": "CHQ/WASOLAR/9901", "description": "Payment Borehole Solar Kits", "amount": 650_000.0, "type": "debit"},
            {"date": (today - timedelta(days=3)).isoformat(), "reference": "POS/DIESEL/GEN", "description": "Field Generator Fuel", "amount": 85_000.0, "type": "debit"},
            {"date": (today - timedelta(days=1)).isoformat(), "reference": "BNK/CHARGE/STAMP", "description": "Electronic Money Transfer Levy & Stamp", "amount": 1_500.0, "type": "debit"},
        ]
