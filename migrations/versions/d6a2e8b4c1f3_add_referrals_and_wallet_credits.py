"""Add Acquiral Refer & Earn tables (referrals, wallet_credit_transactions,
referral_payout_requests) and Organization referral_code + wallet_credit_minor.

Revision ID: d6a2e8b4c1f3
Revises: c5f9a3d2e8b1
Create Date: 2026-12-14 00:34:00.000000
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "d6a2e8b4c1f3"
down_revision = "c5f9a3d2e8b1"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("organizations", schema=None) as batch_op:
        batch_op.add_column(sa.Column("referral_code", sa.String(length=24), nullable=True))
        batch_op.add_column(
            sa.Column("wallet_credit_minor", sa.BigInteger(), nullable=False, server_default=sa.text("0"))
        )
        batch_op.create_index("ix_organizations_referral_code", ["referral_code"], unique=True)

    op.create_table(
        "referrals",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("referrer_org_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("referrer_user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("referred_org_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("referral_code_used", sa.String(length=24), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="pending_verification"),
        sa.Column("signup_bonus_minor", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
        sa.Column("signup_bonus_currency", sa.String(length=3), nullable=False, server_default="NGN"),
        sa.Column("welcome_credit_minor", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
        sa.Column("welcome_credit_currency", sa.String(length=3), nullable=False, server_default="NGN"),
        sa.Column("conversion_commission_minor", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
        sa.Column("conversion_commission_currency", sa.String(length=3), nullable=True),
        sa.Column("subscription_payment_ref", sa.String(length=100), nullable=True),
        sa.Column("qualified_at", sa.DateTime(), nullable=True),
        sa.Column("converted_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now()),
        sa.UniqueConstraint("referred_org_id", name="uq_referrals_referred_org_id"),
    )
    op.create_index("ix_referrals_referrer_org_id", "referrals", ["referrer_org_id"])

    op.create_table(
        "wallet_credit_transactions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("referral_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("referrals.id"), nullable=True),
        sa.Column("entry_type", sa.String(length=32), nullable=False),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False, server_default="NGN"),
        sa.Column("description", sa.String(length=255), nullable=False),
        sa.Column("reference_key", sa.String(length=120), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now()),
        sa.UniqueConstraint("reference_key", name="uq_wallet_credit_txn_ref_key"),
    )
    op.create_index("ix_wallet_credit_transactions_organization_id", "wallet_credit_transactions", ["organization_id"])

    op.create_table(
        "referral_payout_requests",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("requested_by_user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False, server_default="NGN"),
        sa.Column("bank_name", sa.String(length=120), nullable=False),
        sa.Column("account_name", sa.String(length=150), nullable=False),
        sa.Column("account_number", sa.String(length=80), nullable=False),
        sa.Column("routing_or_sort_code", sa.String(length=60), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="pending"),
        sa.Column("payout_reference", sa.String(length=120), nullable=True),
        sa.Column("admin_notes", sa.String(length=255), nullable=True),
        sa.Column("processed_by", sa.String(length=80), nullable=True),
        sa.Column("processed_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now()),
    )
    op.create_index("ix_referral_payout_requests_organization_id", "referral_payout_requests", ["organization_id"])


def downgrade():
    op.drop_index("ix_referral_payout_requests_organization_id", table_name="referral_payout_requests")
    op.drop_table("referral_payout_requests")
    op.drop_index("ix_wallet_credit_transactions_organization_id", table_name="wallet_credit_transactions")
    op.drop_table("wallet_credit_transactions")
    op.drop_index("ix_referrals_referrer_org_id", table_name="referrals")
    op.drop_table("referrals")
    with op.batch_alter_table("organizations", schema=None) as batch_op:
        batch_op.drop_index("ix_organizations_referral_code")
        batch_op.drop_column("wallet_credit_minor")
        batch_op.drop_column("referral_code")
