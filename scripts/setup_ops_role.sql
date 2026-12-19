-- Grants for the ops console's database role. Run as postgres, once per
-- database, after migrations (safe to re-run):
--   sudo -u postgres psql -d acquiraldb < scripts/setup_ops_role.sql
-- Create the role once per server first (see deployment steps).
-- Strict least-privilege: acquiral_ops gets NO access to journals, accounts,
-- payroll, invoices, bills, bank data, fixed assets, narrative reports,
-- attachments, or user password hashes.
\set ON_ERROR_STOP on

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'acquiral_ops') THEN
        RAISE EXCEPTION 'Role acquiral_ops does not exist: create it first.';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'acquiral_ops' AND (rolsuper OR rolbypassrls)) THEN
        RAISE EXCEPTION 'acquiral_ops must not be a superuser or have BYPASSRLS.';
    END IF;
END $$;

REVOKE ALL ON ALL TABLES IN SCHEMA public FROM acquiral_ops;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM acquiral_ops;
GRANT USAGE ON SCHEMA public TO acquiral_ops;

-- Organisations: account/billing/referral metadata only (no financial data)
GRANT SELECT (id, name, slug, created_at, active, is_demo, country, base_currency, org_type,
              billing_status, billing_email, plan_key, plan_interval, plan_currency,
              trial_ends_at, current_period_end,
              paystack_customer_code, paystack_subscription_code,
              paddle_customer_id, paddle_subscription_id,
              referral_code, wallet_credit_minor)
    ON organizations TO acquiral_ops;
GRANT UPDATE (active, org_type, billing_status, plan_key, plan_interval, plan_currency,
              trial_ends_at, current_period_end, wallet_credit_minor)
    ON organizations TO acquiral_ops;

-- Users: account status/role/verification only (NEVER password_hash)
GRANT SELECT (id, organization_id, username, full_name, role, active, email, email_verified,
              terms_accepted_at, terms_version)
    ON users TO acquiral_ops;
GRANT UPDATE (active, email_verified, role) ON users TO acquiral_ops;

-- Subscription payments: read across tenants + insert manual/bank-transfer activations
GRANT SELECT, INSERT ON subscription_payments TO acquiral_ops;
DROP POLICY IF EXISTS ops_read ON subscription_payments;
CREATE POLICY ops_read ON subscription_payments FOR SELECT TO acquiral_ops USING (true);
DROP POLICY IF EXISTS ops_insert ON subscription_payments;
CREATE POLICY ops_insert ON subscription_payments FOR INSERT TO acquiral_ops WITH CHECK (true);

-- System & Ops tables
GRANT SELECT ON alembic_version TO acquiral_ops;
GRANT SELECT, UPDATE ON ops_admins TO acquiral_ops;
GRANT SELECT, INSERT ON ops_audit_log TO acquiral_ops;
GRANT USAGE ON SEQUENCE ops_audit_log_id_seq TO acquiral_ops;

-- Pricing, taxes, campaigns & bonus months
GRANT SELECT ON price_list, tax_settings, campaigns TO acquiral_ops;
GRANT UPDATE (amount_minor, discount_bp, updated_at, updated_by) ON price_list TO acquiral_ops;
GRANT UPDATE (vat_bp, enabled, sellable, updated_at, updated_by) ON tax_settings TO acquiral_ops;
GRANT INSERT ON campaigns TO acquiral_ops;
GRANT UPDATE (active) ON campaigns TO acquiral_ops;
GRANT SELECT, INSERT ON bonuses TO acquiral_ops;
GRANT UPDATE (active) ON bonuses TO acquiral_ops;

-- Refer & Earn: referrals, wallet ledger refunds, and payout approvals
GRANT SELECT ON referrals TO acquiral_ops;
GRANT SELECT ON referral_payout_requests TO acquiral_ops;
GRANT UPDATE (status, payout_reference, admin_notes, processed_by, processed_at)
    ON referral_payout_requests TO acquiral_ops;
GRANT SELECT, INSERT ON wallet_credit_transactions TO acquiral_ops;
