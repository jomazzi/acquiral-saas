"""add UK jurisdiction fields on organizations and UK PAYE columns on payroll tables

Revision ID: c9f1a8d2e5b7
Revises: b8e2d1c7f4a5
"""
from alembic import op
import sqlalchemy as sa

revision = "c9f1a8d2e5b7"
down_revision = "b8e2d1c7f4a5"
branch_labels = None
depends_on = None


def upgrade():
    # --- organizations: jurisdiction, base currency, UK HMRC employer fields ---
    op.add_column("organizations", sa.Column("country", sa.String(2), nullable=False, server_default="NG"))
    op.add_column("organizations", sa.Column("base_currency", sa.String(3), nullable=False, server_default="NGN"))
    op.add_column("organizations", sa.Column("paye_reference", sa.String(30), nullable=True))
    op.add_column("organizations", sa.Column("accounts_office_reference", sa.String(30), nullable=True))
    op.add_column("organizations", sa.Column("charity_number", sa.String(30), nullable=True))
    op.add_column(
        "organizations",
        sa.Column("employment_allowance_claimed", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    op.add_column("organizations", sa.Column("paddle_customer_id", sa.String(80), nullable=True))
    op.add_column("organizations", sa.Column("paddle_subscription_id", sa.String(80), nullable=True))
    op.create_index("ix_organizations_paddle_customer_id", "organizations", ["paddle_customer_id"])
    op.create_index("ix_organizations_paddle_subscription_id", "organizations", ["paddle_subscription_id"])

    # --- employees: UK PAYE fields ---
    op.add_column("employees", sa.Column("ni_number", sa.String(20), nullable=True))
    op.add_column("employees", sa.Column("tax_code", sa.String(20), nullable=False, server_default="1257L"))
    op.add_column("employees", sa.Column("tax_basis", sa.String(15), nullable=False, server_default="cumulative"))
    op.add_column("employees", sa.Column("ni_category", sa.String(5), nullable=False, server_default="A"))
    op.add_column("employees", sa.Column("student_loan_plan", sa.String(15), nullable=True))
    op.add_column(
        "employees",
        sa.Column("postgrad_loan", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    op.add_column("employees", sa.Column("pension_employee_pct", sa.Float(), nullable=True))
    op.add_column("employees", sa.Column("pension_employer_pct", sa.Float(), nullable=True))
    op.add_column("employees", sa.Column("uk_pension_basis", sa.String(20), nullable=False, server_default="qualifying"))
    op.add_column("employees", sa.Column("uk_pension_tax_method", sa.String(20), nullable=False, server_default="net_pay"))
    op.add_column("employees", sa.Column("date_of_birth", sa.Date(), nullable=True))

    # --- payroll_runs: UK tax year / tax month / payday / Employment Allowance ---
    op.add_column("payroll_runs", sa.Column("tax_year", sa.String(10), nullable=True))
    op.add_column("payroll_runs", sa.Column("tax_month", sa.Integer(), nullable=True))
    op.add_column("payroll_runs", sa.Column("pay_date", sa.Date(), nullable=True))
    op.add_column(
        "payroll_runs",
        sa.Column("employment_allowance_used", sa.Float(), nullable=False, server_default=sa.text("0.0")),
    )

    # --- payslips: UK NI, student loan, tax code snapshot, YTD figures ---
    op.add_column("payslips", sa.Column("employee_ni", sa.Float(), nullable=False, server_default=sa.text("0.0")))
    op.add_column("payslips", sa.Column("employer_ni", sa.Float(), nullable=False, server_default=sa.text("0.0")))
    op.add_column("payslips", sa.Column("student_loan", sa.Float(), nullable=False, server_default=sa.text("0.0")))
    op.add_column("payslips", sa.Column("postgrad_loan_deduction", sa.Float(), nullable=False, server_default=sa.text("0.0")))
    op.add_column("payslips", sa.Column("tax_code_used", sa.String(20), nullable=True))
    op.add_column("payslips", sa.Column("ni_category_used", sa.String(5), nullable=True))
    op.add_column("payslips", sa.Column("taxable_pay", sa.Float(), nullable=False, server_default=sa.text("0.0")))
    op.add_column("payslips", sa.Column("ytd_gross", sa.Float(), nullable=False, server_default=sa.text("0.0")))
    op.add_column("payslips", sa.Column("ytd_tax", sa.Float(), nullable=False, server_default=sa.text("0.0")))
    op.add_column("payslips", sa.Column("ytd_employee_ni", sa.Float(), nullable=False, server_default=sa.text("0.0")))
    op.add_column("payslips", sa.Column("ytd_employer_ni", sa.Float(), nullable=False, server_default=sa.text("0.0")))
    op.add_column("payslips", sa.Column("ytd_pension_employee", sa.Float(), nullable=False, server_default=sa.text("0.0")))
    op.add_column("payslips", sa.Column("ytd_student_loan", sa.Float(), nullable=False, server_default=sa.text("0.0")))

    # --- funders: multi-currency grant allocations (NGN, USD, GBP, EUR) ---
    op.add_column("funders", sa.Column("currency", sa.String(3), nullable=False, server_default="NGN"))
    op.add_column("funders", sa.Column("exchange_rate", sa.Float(), nullable=False, server_default=sa.text("1.0")))

    # --- po_lines: quantity, unit, unit_price for itemized PO lines ---
    op.add_column("po_lines", sa.Column("quantity", sa.Float(), nullable=False, server_default=sa.text("1.0")))
    op.add_column("po_lines", sa.Column("unit", sa.String(40), nullable=True))
    op.add_column("po_lines", sa.Column("unit_price", sa.Float(), nullable=True))

    # --- Seed GBP pricing & tax_settings for UK subscribers (Paddle / UK bank transfer) ---
    op.execute(
        "INSERT INTO tax_settings (currency, vat_bp, enabled, sellable) "
        "VALUES ('GBP', 0, false, true) ON CONFLICT (currency) DO NOTHING"
    )
    op.execute(
        "INSERT INTO price_list (plan_key, interval, currency, amount_minor, discount_bp) VALUES "
        "('starter', 'monthly', 'GBP', 3500, 0), "
        "('starter', 'annual', 'GBP', 42000, 1500), "
        "('organisation', 'monthly', 'GBP', 4500, 0), "
        "('organisation', 'annual', 'GBP', 54000, 1500) "
        "ON CONFLICT (plan_key, interval, currency) DO NOTHING"
    )


def downgrade():
    for col in ["unit_price", "unit", "quantity"]:
        op.drop_column("po_lines", col)
    for col in ["exchange_rate", "currency"]:
        op.drop_column("funders", col)

    for col in [
        "ytd_student_loan", "ytd_pension_employee", "ytd_employer_ni",
        "ytd_employee_ni", "ytd_tax", "ytd_gross", "taxable_pay",
        "ni_category_used", "tax_code_used", "postgrad_loan_deduction",
        "student_loan", "employer_ni", "employee_ni",
    ]:
        op.drop_column("payslips", col)

    for col in ["employment_allowance_used", "pay_date", "tax_month", "tax_year"]:
        op.drop_column("payroll_runs", col)

    for col in [
        "date_of_birth", "uk_pension_tax_method", "uk_pension_basis",
        "pension_employer_pct", "pension_employee_pct", "postgrad_loan",
        "student_loan_plan", "ni_category", "tax_basis", "tax_code", "ni_number",
    ]:
        op.drop_column("employees", col)

    op.drop_index("ix_organizations_paddle_subscription_id", table_name="organizations")
    op.drop_index("ix_organizations_paddle_customer_id", table_name="organizations")
    for col in [
        "paddle_subscription_id", "paddle_customer_id",
        "employment_allowance_claimed", "charity_number",
        "accounts_office_reference", "paye_reference", "base_currency", "country",
    ]:
        op.drop_column("organizations", col)
