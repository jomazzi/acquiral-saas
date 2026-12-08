"""add SME mode (org_type), accounting period lock (books_locked_until), optional PO project_id, and audit_logs table

Revision ID: e5c3a7d1b9f2
Revises: d2a6b9e4f1c8
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "e5c3a7d1b9f2"
down_revision = "d2a6b9e4f1c8"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    insp = sa.inspect(bind)
    tables = set(insp.get_table_names())

    org_cols = {c["name"] for c in insp.get_columns("organizations")}
    if "org_type" not in org_cols:
        op.add_column(
            "organizations",
            sa.Column("org_type", sa.String(10), nullable=False, server_default="ngo"),
        )
    if "books_locked_until" not in org_cols:
        op.add_column(
            "organizations",
            sa.Column("books_locked_until", sa.Date(), nullable=True),
        )

    if "purchase_orders" in tables:
        op.alter_column("purchase_orders", "project_id", existing_type=postgresql.UUID(as_uuid=True), nullable=True)

    if "audit_logs" not in tables:
        op.create_table(
            "audit_logs",
            sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
            sa.Column("organization_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id"), nullable=False),
            sa.Column("seq", sa.Integer(), nullable=False, server_default=sa.text("1")),
            sa.Column("timestamp", sa.DateTime(), nullable=False),
            sa.Column("user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("username", sa.String(80), nullable=True),
            sa.Column("user_role", sa.String(30), nullable=True),
            sa.Column("ip_address", sa.String(64), nullable=True),
            sa.Column("module", sa.String(40), nullable=False),
            sa.Column("action", sa.String(50), nullable=False),
            sa.Column("entity_type", sa.String(60), nullable=True),
            sa.Column("entity_id", sa.String(80), nullable=True),
            sa.Column("entity_label", sa.String(200), nullable=True),
            sa.Column("details", sa.Text(), nullable=True),
            sa.Column("changes_json", sa.Text(), nullable=True),
            sa.Column("previous_hash", sa.String(64), nullable=False),
            sa.Column("current_hash", sa.String(64), nullable=False),
        )
        op.create_index("ix_audit_logs_organization_id", "audit_logs", ["organization_id"])
        op.create_index("ix_audit_logs_timestamp", "audit_logs", ["timestamp"])
        op.create_index("ix_audit_logs_module", "audit_logs", ["module"])
        op.create_index("ix_audit_logs_action", "audit_logs", ["action"])


def downgrade():
    bind = op.get_bind()
    insp = sa.inspect(bind)
    tables = set(insp.get_table_names())

    if "audit_logs" in tables:
        op.drop_index("ix_audit_logs_action", table_name="audit_logs")
        op.drop_index("ix_audit_logs_module", table_name="audit_logs")
        op.drop_index("ix_audit_logs_timestamp", table_name="audit_logs")
        op.drop_index("ix_audit_logs_organization_id", table_name="audit_logs")
        op.drop_table("audit_logs")

    org_cols = {c["name"] for c in insp.get_columns("organizations")}
    if "books_locked_until" in org_cols:
        op.drop_column("organizations", "books_locked_until")
    if "org_type" in org_cols:
        op.drop_column("organizations", "org_type")
