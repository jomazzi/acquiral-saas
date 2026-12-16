"""Add narrative_reports table for Financial & Narrative Report Studio
(Organisation plan feature — NGO & SME editable Word .docx reports).

Revision ID: f8c4a1d9b3e2
Revises: e7b3f9c2a4d8
Create Date: 2026-12-16 12:05:00.000000
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "f8c4a1d9b3e2"
down_revision = "e7b3f9c2a4d8"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "narrative_reports",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("report_type", sa.String(length=40), nullable=False, server_default="donor_grant"),
        sa.Column("audience", sa.String(length=150), nullable=True),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("project_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("projects.id"), nullable=True),
        sa.Column("funder_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("funders.id"), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="draft"),
        sa.Column("include_income_statement", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("include_balance_sheet", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("include_cash_flow", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("include_project_summary", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("executive_summary", sa.Text(), nullable=True),
        sa.Column("activities_achievements", sa.Text(), nullable=True),
        sa.Column("financial_commentary", sa.Text(), nullable=True),
        sa.Column("challenges_risks", sa.Text(), nullable=True),
        sa.Column("governance_compliance", sa.Text(), nullable=True),
        sa.Column("outlook_next_steps", sa.Text(), nullable=True),
        sa.Column("kpis_json", sa.Text(), nullable=True),
        sa.Column("prepared_by", sa.String(length=120), nullable=True),
        sa.Column("prepared_title", sa.String(length=120), nullable=True),
        sa.Column("approved_by", sa.String(length=120), nullable=True),
        sa.Column("approved_title", sa.String(length=120), nullable=True),
        sa.Column("created_by_user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("finalized_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_narrative_reports_organization_id", "narrative_reports", ["organization_id"])
    op.create_index("ix_narrative_reports_period_end", "narrative_reports", ["period_end"])


def downgrade():
    op.drop_index("ix_narrative_reports_period_end", table_name="narrative_reports")
    op.drop_index("ix_narrative_reports_organization_id", table_name="narrative_reports")
    op.drop_table("narrative_reports")
