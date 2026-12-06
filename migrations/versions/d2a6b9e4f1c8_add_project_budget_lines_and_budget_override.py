"""add project_budget_lines table and project_expenses.is_budget_override column

Revision ID: d2a6b9e4f1c8
Revises: c9f1a8d2e5b7
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "d2a6b9e4f1c8"
down_revision = "c9f1a8d2e5b7"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    insp = sa.inspect(bind)
    tables = set(insp.get_table_names())

    if "project_budget_lines" not in tables:
        op.create_table(
            "project_budget_lines",
            sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
            sa.Column("organization_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id"), nullable=False),
            sa.Column("project_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("projects.id"), nullable=False),
            sa.Column("account_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("accounts.id"), nullable=False),
            sa.Column("allocated_amount", sa.Float(), nullable=False, server_default=sa.text("0.0")),
            sa.UniqueConstraint("project_id", "account_id", name="uq_project_budget_line_proj_acct"),
        )
        op.create_index("ix_project_budget_lines_organization_id", "project_budget_lines", ["organization_id"])

    if "project_expenses" in tables:
        pe_cols = {c["name"] for c in insp.get_columns("project_expenses")}
        if "is_budget_override" not in pe_cols:
            op.add_column(
                "project_expenses",
                sa.Column("is_budget_override", sa.Boolean(), nullable=False, server_default=sa.text("false")),
            )


def downgrade():
    bind = op.get_bind()
    insp = sa.inspect(bind)
    tables = set(insp.get_table_names())

    if "project_expenses" in tables:
        pe_cols = {c["name"] for c in insp.get_columns("project_expenses")}
        if "is_budget_override" in pe_cols:
            op.drop_column("project_expenses", "is_budget_override")

    if "project_budget_lines" in tables:
        op.drop_index("ix_project_budget_lines_organization_id", table_name="project_budget_lines")
        op.drop_table("project_budget_lines")
