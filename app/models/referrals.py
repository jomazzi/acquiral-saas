"""Acquiral Refer & Earn models: Referrals, Acquiral Wallet Credits ledger, and Payout Requests.

Deliberately platform-scoped (not PostgreSQL RLS-locked) because referrals link two
separate organisations (referrer_org_id -> referred_org_id) and Ops Admins review
payout requests across organisations. Every tenant-facing query MUST explicitly filter
by organization_id / referrer_org_id.
"""
import uuid
from sqlalchemy.dialects.postgresql import UUID
from app.extensions import db


class Referral(db.Model):
    __tablename__ = "referrals"

    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    referrer_org_id = db.Column(UUID(as_uuid=True), db.ForeignKey("organizations.id"), nullable=False, index=True)
    referrer_user_id = db.Column(UUID(as_uuid=True), db.ForeignKey("users.id"), nullable=True)
    referred_org_id = db.Column(UUID(as_uuid=True), db.ForeignKey("organizations.id"), nullable=False, unique=True)
    referral_code_used = db.Column(db.String(24), nullable=False)
    # 'pending_verification' -> 'qualified' (email verified) -> 'converted' (first paid subscription)
    status = db.Column(db.String(24), nullable=False, default="pending_verification", server_default="pending_verification")

    signup_bonus_minor = db.Column(db.BigInteger, nullable=False, default=0, server_default=db.text("0"))
    signup_bonus_currency = db.Column(db.String(3), nullable=False, default="NGN", server_default="NGN")
    welcome_credit_minor = db.Column(db.BigInteger, nullable=False, default=0, server_default=db.text("0"))
    welcome_credit_currency = db.Column(db.String(3), nullable=False, default="NGN", server_default="NGN")
    conversion_commission_minor = db.Column(db.BigInteger, nullable=False, default=0, server_default=db.text("0"))
    conversion_commission_currency = db.Column(db.String(3), nullable=True)
    subscription_payment_ref = db.Column(db.String(100), nullable=True)

    qualified_at = db.Column(db.DateTime, nullable=True)
    converted_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, server_default=db.func.now())

    referrer_org = db.relationship("Organization", foreign_keys=[referrer_org_id])
    referred_org = db.relationship("Organization", foreign_keys=[referred_org_id])


class WalletCreditTransaction(db.Model):
    __tablename__ = "wallet_credit_transactions"

    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id = db.Column(UUID(as_uuid=True), db.ForeignKey("organizations.id"), nullable=False, index=True)
    referral_id = db.Column(UUID(as_uuid=True), db.ForeignKey("referrals.id"), nullable=True)
    # 'signup_bonus' | 'conversion_commission' | 'welcome_gift' | 'renewal_applied' | 'payout_reserved' | 'payout_refunded' | 'admin_adjustment'
    entry_type = db.Column(db.String(32), nullable=False)
    # Positive for credit added, negative for credit redeemed/reserved
    amount_minor = db.Column(db.BigInteger, nullable=False)
    currency = db.Column(db.String(3), nullable=False, default="NGN", server_default="NGN")
    description = db.Column(db.String(255), nullable=False)
    # Unique idempotency key so duplicate webhooks/verifications can never double-credit
    reference_key = db.Column(db.String(120), unique=True, nullable=True)
    created_at = db.Column(db.DateTime, server_default=db.func.now())

    organization = db.relationship("Organization", foreign_keys=[organization_id])


class ReferralPayoutRequest(db.Model):
    __tablename__ = "referral_payout_requests"

    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id = db.Column(UUID(as_uuid=True), db.ForeignKey("organizations.id"), nullable=False, index=True)
    requested_by_user_id = db.Column(UUID(as_uuid=True), db.ForeignKey("users.id"), nullable=True)
    amount_minor = db.Column(db.BigInteger, nullable=False)
    currency = db.Column(db.String(3), nullable=False, default="NGN", server_default="NGN")
    bank_name = db.Column(db.String(120), nullable=False)
    account_name = db.Column(db.String(150), nullable=False)
    account_number = db.Column(db.String(80), nullable=False)
    routing_or_sort_code = db.Column(db.String(60), nullable=True)
    # 'pending' | 'paid' | 'rejected'
    status = db.Column(db.String(20), nullable=False, default="pending", server_default="pending")
    payout_reference = db.Column(db.String(120), nullable=True)
    admin_notes = db.Column(db.String(255), nullable=True)
    processed_by = db.Column(db.String(80), nullable=True)
    processed_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, server_default=db.func.now())

    organization = db.relationship("Organization", foreign_keys=[organization_id])
