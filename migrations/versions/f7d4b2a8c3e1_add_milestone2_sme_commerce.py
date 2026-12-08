"""add Milestone 2 SME commerce tables (catalog_items, quotes, quote_lines, invoice_settlements, credit_notes, bill_settlements)

Revision ID: f7d4b2a8c3e1
Revises: e5c3a7d1b9f2
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "f7d4b2a8c3e1"
down_revision = "e5c3a7d1b9f2"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    insp = sa.inspect(bind)
    tables = set(insp.get_table_names())

    if "catalog_items" not in tables:
        op.create_table(
            "catalog_items",
            sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
            sa.Column("organization_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id"), nullable=False),
            sa.Column("sku", sa.String(40), nullable=True),
            sa.Column("name", sa.String(150), nullable=False),
            sa.Column("item_type", sa.String(20), nullable=False, server_default="service"),
            sa.Column("description", sa.String(300), nullable=True),
            sa.Column("unit", sa.String(40), nullable=True),
            sa.Column("sale_price", sa.Float(), nullable=False, server_default=sa.text("0")),
            sa.Column("cost_price", sa.Float(), nullable=False, server_default=sa.text("0")),
            sa.Column("income_account_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("accounts.id"), nullable=True),
            sa.Column("expense_account_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("accounts.id"), nullable=True),
            sa.Column("default_vat_rate", sa.Float(), nullable=True),
            sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.UniqueConstraint("organization_id", "name", name="uq_catalog_item_org_name"),
        )
        op.create_index("ix_catalog_items_organization_id", "catalog_items", ["organization_id"])

    if "quotes" not in tables:
        op.create_table(
            "quotes",
            sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
            sa.Column("organization_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id"), nullable=False),
            sa.Column("quote_number", sa.String(30), nullable=False),
            sa.Column("customer_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("customers.id"), nullable=False),
            sa.Column("quote_date", sa.Date(), nullable=False),
            sa.Column("valid_until", sa.Date(), nullable=True),
            sa.Column("currency", sa.String(3), nullable=True, server_default="NGN"),
            sa.Column("vat_rate", sa.Float(), nullable=True, server_default=sa.text("7.5")),
            sa.Column("status", sa.String(20), nullable=False, server_default="draft"),
            sa.Column("notes", sa.Text(), nullable=True),
            sa.Column("converted_invoice_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("invoices.id"), nullable=True),
            sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=True),
            sa.Column("created_by", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id"), nullable=True),
            sa.UniqueConstraint("organization_id", "quote_number", name="uq_quote_org_number"),
        )
        op.create_index("ix_quotes_organization_id", "quotes", ["organization_id"])

    if "quote_lines" not in tables:
        op.create_table(
            "quote_lines",
            sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
            sa.Column("organization_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id"), nullable=False),
            sa.Column("quote_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("quotes.id"), nullable=False),
            sa.Column("description", sa.String(300), nullable=False),
            sa.Column("unit", sa.String(40), nullable=True),
            sa.Column("quantity", sa.Float(), nullable=True, server_default=sa.text("1")),
            sa.Column("unit_price", sa.Float(), nullable=True, server_default=sa.text("0")),
        )
        op.create_index("ix_quote_lines_organization_id", "quote_lines", ["organization_id"])

    if "invoice_settlements" not in tables:
        op.create_table(
            "invoice_settlements",
            sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
            sa.Column("organization_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id"), nullable=False),
            sa.Column("invoice_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("invoices.id"), nullable=False),
            sa.Column("payment_date", sa.Date(), nullable=False),
            sa.Column("amount", sa.Float(), nullable=False),
            sa.Column("bank_account_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("accounts.id"), nullable=False),
            sa.Column("exchange_rate", sa.Float(), nullable=False, server_default=sa.text("1")),
            sa.Column("reference", sa.String(100), nullable=True),
            sa.Column("notes", sa.String(300), nullable=True),
            sa.Column("journal_entry_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("journal_entries.id"), nullable=True),
            sa.Column("created_by", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=True),
        )
        op.create_index("ix_invoice_settlements_organization_id", "invoice_settlements", ["organization_id"])

    if "credit_notes" not in tables:
        op.create_table(
            "credit_notes",
            sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
            sa.Column("organization_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id"), nullable=False),
            sa.Column("credit_note_number", sa.String(30), nullable=False),
            sa.Column("invoice_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("invoices.id"), nullable=False),
            sa.Column("customer_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("customers.id"), nullable=False),
            sa.Column("issue_date", sa.Date(), nullable=False),
            sa.Column("reason", sa.String(300), nullable=False),
            sa.Column("currency", sa.String(3), nullable=True, server_default="NGN"),
            sa.Column("subtotal", sa.Float(), nullable=False, server_default=sa.text("0")),
            sa.Column("vat_rate", sa.Float(), nullable=False, server_default=sa.text("0")),
            sa.Column("vat_amount", sa.Float(), nullable=False, server_default=sa.text("0")),
            sa.Column("total", sa.Float(), nullable=False, server_default=sa.text("0")),
            sa.Column("status", sa.String(20), nullable=False, server_default="issued"),
            sa.Column("journal_entry_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("journal_entries.id"), nullable=True),
            sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=True),
            sa.Column("created_by", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id"), nullable=True),
            sa.UniqueConstraint("organization_id", "credit_note_number", name="uq_credit_note_org_number"),
        )
        op.create_index("ix_credit_notes_organization_id", "credit_notes", ["organization_id"])

    if "bill_settlements" not in tables:
        op.create_table(
            "bill_settlements",
            sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
            sa.Column("organization_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id"), nullable=False),
            sa.Column("bill_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("bills.id"), nullable=False),
            sa.Column("payment_date", sa.Date(), nullable=False),
            sa.Column("amount", sa.Float(), nullable=False),
            sa.Column("bank_account_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("accounts.id"), nullable=False),
            sa.Column("exchange_rate", sa.Float(), nullable=False, server_default=sa.text("1")),
            sa.Column("reference", sa.String(100), nullable=True),
            sa.Column("notes", sa.String(300), nullable=True),
            sa.Column("journal_entry_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("journal_entries.id"), nullable=True),
            sa.Column("created_by", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=True),
        )
        op.create_index("ix_bill_settlements_organization_id", "bill_settlements", ["organization_id"])


def downgrade():
    bind = op.get_bind()
    insp = sa.inspect(bind)
    tables = set(insp.get_table_names())
    for tbl in ("bill_settlements", "credit_notes", "invoice_settlements", "quote_lines", "quotes", "catalog_items"):
        if tbl in tables:
            op.drop_index(f"ix_{tbl}_organization_id", table_name=tbl)
            op.drop_table(tbl)
