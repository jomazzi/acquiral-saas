"""add recurring_templates table for Milestone 3 recurring invoices and bills

Revision ID: a3b9e1d5c7f4
Revises: f7d4b2a8c3e1
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "a3b9e1d5c7f4"
down_revision = "f7d4b2a8c3e1"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    insp = sa.inspect(bind)
    tables = set(insp.get_table_names())

    if "recurring_templates" not in tables:
        op.create_table(
            "recurring_templates",
            sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
            sa.Column("organization_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id"), nullable=False),
            sa.Column("name", sa.String(150), nullable=False),
            sa.Column("template_type", sa.String(20), nullable=False, server_default="invoice"),
            sa.Column("customer_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("customers.id"), nullable=True),
            sa.Column("vendor_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("vendors.id"), nullable=True),
            sa.Column("frequency", sa.String(20), nullable=False, server_default="monthly"),
            sa.Column("next_run_date", sa.Date(), nullable=False),
            sa.Column("end_date", sa.Date(), nullable=True),
            sa.Column("due_days", sa.Integer(), nullable=False, server_default=sa.text("30")),
            sa.Column("vat_rate", sa.Float(), nullable=False, server_default=sa.text("0")),
            sa.Column("currency", sa.String(3), nullable=True, server_default="NGN"),
            sa.Column("lines_json", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("notes", sa.Text(), nullable=True),
            sa.Column("auto_post", sa.Boolean(), nullable=False, server_default=sa.text("false")),
            sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("runs_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
            sa.Column("last_run_at", sa.DateTime(), nullable=True),
            sa.Column("created_by", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=True),
        )
        op.create_index("ix_recurring_templates_organization_id", "recurring_templates", ["organization_id"])


def downgrade():
    bind = op.get_bind()
    insp = sa.inspect(bind)
    tables = set(insp.get_table_names())
    if "recurring_templates" in tables:
        op.drop_index("ix_recurring_templates_organization_id", table_name="recurring_templates")
        op.drop_table("recurring_templates")
