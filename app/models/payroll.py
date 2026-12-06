import uuid
from datetime import date

from sqlalchemy.dialects.postgresql import UUID
from app.extensions import db
from app.models.tenant import TenantScopedMixin

# ---------------------------------------------------------------------------
# Payroll (Nigeria Tax Act 2025 / NTA, effective 1 Jan 2026)
# ---------------------------------------------------------------------------

# Annual chargeable-income bands: (band width in Naira, rate).
# 0% on first 800,000; then progressive 15/18/21/23/25%.
PAYE_BANDS = [
    (800_000, 0.00),
    (2_200_000, 0.15),   # up to 3,000,000
    (9_000_000, 0.18),   # up to 12,000,000
    (13_000_000, 0.21),  # up to 25,000,000
    (25_000_000, 0.23),  # up to 50,000,000
    (float("inf"), 0.25),  # above 50,000,000
]

PENSION_EMPLOYEE_RATE = 0.08
PENSION_EMPLOYER_RATE = 0.10
NHF_RATE = 0.025
RENT_RELIEF_RATE = 0.20
RENT_RELIEF_CAP = 500_000


def compute_annual_paye(chargeable_income):
    tax = 0.0
    remaining = max(chargeable_income, 0)
    for width, rate in PAYE_BANDS:
        if remaining <= 0:
            break
        taxed = min(remaining, width)
        tax += taxed * rate
        remaining -= taxed
    return round(tax, 2)


class Employee(TenantScopedMixin, db.Model):
    __tablename__ = "employees"
    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    staff_id = db.Column(db.String(30))
    full_name = db.Column(db.String(150), nullable=False)
    role_title = db.Column(db.String(150))
    project_id = db.Column(UUID(as_uuid=True), db.ForeignKey("projects.id"), nullable=True)
    basic_salary = db.Column(db.Float, default=0.0)
    housing_allowance = db.Column(db.Float, default=0.0)
    transport_allowance = db.Column(db.Float, default=0.0)
    other_allowance = db.Column(db.Float, default=0.0)
    pension_opt_in = db.Column(db.Boolean, default=True)
    nhf_opt_in = db.Column(db.Boolean, default=False)
    annual_rent = db.Column(db.Float, default=0.0)
    start_date = db.Column(db.Date)
    active = db.Column(db.Boolean, default=True)

    # UK HMRC PAYE fields (ignored for NG tenants)
    ni_number = db.Column(db.String(20), nullable=True)
    tax_code = db.Column(db.String(20), nullable=False, default="1257L", server_default="1257L")
    tax_basis = db.Column(db.String(15), nullable=False, default="cumulative", server_default="cumulative")
    ni_category = db.Column(db.String(5), nullable=False, default="A", server_default="A")
    student_loan_plan = db.Column(db.String(15), nullable=True)
    postgrad_loan = db.Column(db.Boolean, nullable=False, default=False, server_default=db.text("false"))
    pension_employee_pct = db.Column(db.Float, nullable=True)
    pension_employer_pct = db.Column(db.Float, nullable=True)
    uk_pension_basis = db.Column(db.String(20), nullable=False, default="qualifying", server_default="qualifying")
    uk_pension_tax_method = db.Column(db.String(20), nullable=False, default="net_pay", server_default="net_pay")
    date_of_birth = db.Column(db.Date, nullable=True)

    project = db.relationship("Project")

    # staff_id was globally unique in the single-tenant app; here it's
    # unique only within the org (two different NGOs can both use "S001").
    __table_args__ = (db.UniqueConstraint("organization_id", "staff_id", name="uq_employee_org_staffid"),)

    def calc_payslip(self, bonus=0.0, country="NG", tax_month=1, prior_ytd=None):
        """Dispatches to Nigerian NTA 2025 or UK HMRC PAYE (2026/27) based on country."""
        if (country or "NG").upper() == "GB":
            return self.calc_uk_payslip(bonus=bonus, tax_month=tax_month, prior_ytd=prior_ytd)
        return self.calc_ng_payslip(bonus=bonus)

    def calc_ng_payslip(self, bonus=0.0):
        basic = self.basic_salary or 0.0
        housing = self.housing_allowance or 0.0
        transport = self.transport_allowance or 0.0
        other = self.other_allowance or 0.0
        bonus = bonus or 0.0

        gross_monthly = basic + housing + transport + other + bonus
        pensionable_monthly = basic + housing + transport

        pension_employee_m = pensionable_monthly * PENSION_EMPLOYEE_RATE if self.pension_opt_in else 0.0
        pension_employer_m = pensionable_monthly * PENSION_EMPLOYER_RATE if self.pension_opt_in else 0.0
        nhf_m = basic * NHF_RATE if self.nhf_opt_in else 0.0

        annual_gross = gross_monthly * 12
        annual_pension_employee = pension_employee_m * 12
        annual_nhf = nhf_m * 12
        rent_relief = min((self.annual_rent or 0) * RENT_RELIEF_RATE, RENT_RELIEF_CAP)

        chargeable_income = max(annual_gross - annual_pension_employee - annual_nhf - rent_relief, 0)
        annual_paye = compute_annual_paye(chargeable_income)
        monthly_paye = round(annual_paye / 12, 2)

        net_monthly = round(gross_monthly - pension_employee_m - nhf_m - monthly_paye, 2)

        return {
            "gross": round(gross_monthly, 2),
            "pension_employee": round(pension_employee_m, 2),
            "pension_employer": round(pension_employer_m, 2),
            "nhf": round(nhf_m, 2),
            "paye": monthly_paye,
            "net_pay": net_monthly,
            "chargeable_income_annual": round(chargeable_income, 2),
            "employee_ni": 0.0,
            "employer_ni": 0.0,
            "student_loan": 0.0,
            "postgrad_loan_deduction": 0.0,
            "tax_code_used": None,
            "ni_category_used": None,
            "taxable_pay": 0.0,
            "ytd_gross": 0.0,
            "ytd_tax": 0.0,
            "ytd_employee_ni": 0.0,
            "ytd_employer_ni": 0.0,
            "ytd_pension_employee": 0.0,
            "ytd_student_loan": 0.0,
        }

    def calc_uk_payslip(self, bonus=0.0, tax_month=1, prior_ytd=None):
        from app.payroll.uk_paye import calculate_uk_payslip

        basic = self.basic_salary or 0.0
        other = self.other_allowance or 0.0
        bonus = bonus or 0.0
        gross_monthly = basic + other + bonus
        ytd = prior_ytd or {}

        return calculate_uk_payslip(
            gross_monthly,
            tax_code=self.tax_code or "1257L",
            tax_basis=self.tax_basis or "cumulative",
            ni_category=self.ni_category or "A",
            pension_enrolled=bool(self.pension_opt_in),
            pension_employee_pct=self.pension_employee_pct,
            pension_employer_pct=self.pension_employer_pct,
            pension_basis=self.uk_pension_basis or "qualifying",
            pension_tax_method=self.uk_pension_tax_method or "net_pay",
            student_loan_plan=self.student_loan_plan,
            postgrad_loan=bool(self.postgrad_loan),
            tax_month=tax_month,
            ytd_taxable_before=float(ytd.get("taxable_pay", 0.0)),
            ytd_tax_before=float(ytd.get("paye", 0.0)),
            ytd_gross_before=float(ytd.get("gross", 0.0)),
            ytd_emp_ni_before=float(ytd.get("employee_ni", 0.0)),
            ytd_er_ni_before=float(ytd.get("employer_ni", 0.0)),
            ytd_pension_before=float(ytd.get("pension_employee", 0.0)),
            ytd_student_loan_before=float(ytd.get("student_loan", 0.0)),
        )


class PayrollRun(TenantScopedMixin, db.Model):
    __tablename__ = "payroll_runs"
    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    period_month = db.Column(db.Integer, nullable=False)
    period_year = db.Column(db.Integer, nullable=False)
    status = db.Column(db.String(20), default="draft")  # draft / posted
    created_at = db.Column(db.DateTime, server_default=db.func.now())
    journal_entry_id = db.Column(UUID(as_uuid=True), db.ForeignKey("journal_entries.id"), nullable=True)
    bank_account_id = db.Column(UUID(as_uuid=True), db.ForeignKey("accounts.id"), nullable=True)
    exchange_rate = db.Column(db.Float, default=1.0)  # only used if bank_account is non-base currency
    # UK HMRC tax-year metadata
    tax_year = db.Column(db.String(10), nullable=True)
    tax_month = db.Column(db.Integer, nullable=True)
    pay_date = db.Column(db.Date, nullable=True)
    employment_allowance_used = db.Column(db.Float, nullable=False, default=0.0, server_default=db.text("0.0"))

    payslips = db.relationship("Payslip", backref="run", cascade="all, delete-orphan", lazy=True)
    bank_account = db.relationship("Account")

    @property
    def label(self):
        return date(self.period_year, self.period_month, 1).strftime("%B %Y")

    @property
    def totals(self):
        t = _zero_totals()
        for p in self.payslips:
            t["gross"] += p.gross or 0.0
            t["pension_employee"] += p.pension_employee or 0.0
            t["pension_employer"] += p.pension_employer or 0.0
            t["nhf"] += p.nhf or 0.0
            t["paye"] += p.paye or 0.0
            t["employee_ni"] += p.employee_ni or 0.0
            t["employer_ni"] += p.employer_ni or 0.0
            t["student_loan"] += p.student_loan or 0.0
            t["postgrad_loan_deduction"] += p.postgrad_loan_deduction or 0.0
            t["net_pay"] += p.net_pay or 0.0
        ea = self.employment_allowance_used or 0.0
        t["employment_allowance_used"] = round(ea, 2)
        t["net_employer_ni"] = round(max(t["employer_ni"] - ea, 0.0), 2)
        t["total_student_loans"] = round(t["student_loan"] + t["postgrad_loan_deduction"], 2)
        t["hmrc_total_due"] = round(
            t["paye"] + t["employee_ni"] + t["net_employer_ni"] + t["total_student_loans"], 2
        )
        for k in ("gross", "pension_employee", "pension_employer", "nhf", "paye",
                  "employee_ni", "employer_ni", "student_loan", "postgrad_loan_deduction", "net_pay"):
            t[k] = round(t[k], 2)
        return t


def _zero_totals():
    return {
        "gross": 0.0, "pension_employee": 0.0, "pension_employer": 0.0,
        "nhf": 0.0, "paye": 0.0, "employee_ni": 0.0, "employer_ni": 0.0,
        "student_loan": 0.0, "postgrad_loan_deduction": 0.0,
        "total_student_loans": 0.0, "employment_allowance_used": 0.0,
        "net_employer_ni": 0.0, "hmrc_total_due": 0.0, "net_pay": 0.0,
    }


class Payslip(TenantScopedMixin, db.Model):
    __tablename__ = "payslips"
    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    run_id = db.Column(UUID(as_uuid=True), db.ForeignKey("payroll_runs.id"), nullable=False)
    employee_id = db.Column(UUID(as_uuid=True), db.ForeignKey("employees.id"), nullable=False)
    project_id = db.Column(UUID(as_uuid=True), db.ForeignKey("projects.id"), nullable=True)
    bonus = db.Column(db.Float, default=0.0)
    gross = db.Column(db.Float, default=0.0)
    pension_employee = db.Column(db.Float, default=0.0)
    pension_employer = db.Column(db.Float, default=0.0)
    nhf = db.Column(db.Float, default=0.0)
    paye = db.Column(db.Float, default=0.0)
    net_pay = db.Column(db.Float, default=0.0)

    # UK PAYE breakdown & YTD snapshot
    employee_ni = db.Column(db.Float, nullable=False, default=0.0, server_default=db.text("0.0"))
    employer_ni = db.Column(db.Float, nullable=False, default=0.0, server_default=db.text("0.0"))
    student_loan = db.Column(db.Float, nullable=False, default=0.0, server_default=db.text("0.0"))
    postgrad_loan_deduction = db.Column(db.Float, nullable=False, default=0.0, server_default=db.text("0.0"))
    tax_code_used = db.Column(db.String(20), nullable=True)
    ni_category_used = db.Column(db.String(5), nullable=True)
    taxable_pay = db.Column(db.Float, nullable=False, default=0.0, server_default=db.text("0.0"))
    ytd_gross = db.Column(db.Float, nullable=False, default=0.0, server_default=db.text("0.0"))
    ytd_tax = db.Column(db.Float, nullable=False, default=0.0, server_default=db.text("0.0"))
    ytd_employee_ni = db.Column(db.Float, nullable=False, default=0.0, server_default=db.text("0.0"))
    ytd_employer_ni = db.Column(db.Float, nullable=False, default=0.0, server_default=db.text("0.0"))
    ytd_pension_employee = db.Column(db.Float, nullable=False, default=0.0, server_default=db.text("0.0"))
    ytd_student_loan = db.Column(db.Float, nullable=False, default=0.0, server_default=db.text("0.0"))

    employee = db.relationship("Employee")
    project = db.relationship("Project")
