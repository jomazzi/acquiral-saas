"""Update subscription list prices across NGN/GBP/USD, activate Special Offer
15% off all plans (first year of subscription), and activate +2 free months
bonus on Organisation annual plan.

Revision ID: e7b3f9c2a4d8
Revises: d6a2e8b4c1f3
Create Date: 2026-12-14 12:40:00.000000
"""
from datetime import datetime
from alembic import op
import sqlalchemy as sa


revision = "e7b3f9c2a4d8"
down_revision = "d6a2e8b4c1f3"
branch_labels = None
depends_on = None


NEW_PRICES = [
    # (plan_key, interval, currency, amount_minor, discount_bp)
    ("starter",      "monthly", "NGN",  1_600_000, 0),   # ₦16,000
    ("starter",      "annual",  "NGN", 19_200_000, 0),   # ₦192,000
    ("organisation", "monthly", "NGN",  2_400_000, 0),   # ₦24,000
    ("organisation", "annual",  "NGN", 28_800_000, 0),   # ₦288,000

    ("starter",      "monthly", "GBP",      1_200, 0),   # £12
    ("starter",      "annual",  "GBP",     14_400, 0),   # £144
    ("organisation", "monthly", "GBP",      1_800, 0),   # £18
    ("organisation", "annual",  "GBP",     21_600, 0),   # £216

    ("starter",      "monthly", "USD",      1_200, 0),   # $12
    ("starter",      "annual",  "USD",     14_400, 0),   # $144
    ("organisation", "monthly", "USD",      1_800, 0),   # $18
    ("organisation", "annual",  "USD",     21_600, 0),   # $216
]


def upgrade():
    conn = op.get_bind()
    now = datetime(2026, 12, 1, 0, 0, 0)
    ends = datetime(2027, 12, 31, 23, 59, 59)

    for plan_key, interval, currency, amount_minor, discount_bp in NEW_PRICES:
        updated = conn.execute(
            sa.text(
                "UPDATE price_list SET amount_minor = :amt, discount_bp = :bp, updated_by = 'migration_e7b3f9c2a4d8' "
                "WHERE plan_key = :pk AND interval = :iv AND currency = :cur"
            ),
            {"amt": amount_minor, "bp": discount_bp, "pk": plan_key, "iv": interval, "cur": currency},
        )
        if updated.rowcount == 0:
            conn.execute(
                sa.text(
                    "INSERT INTO price_list (id, plan_key, interval, currency, amount_minor, discount_bp, updated_by) "
                    "VALUES (gen_random_uuid(), :pk, :iv, :cur, :amt, :bp, 'migration_e7b3f9c2a4d8')"
                ),
                {"amt": amount_minor, "bp": discount_bp, "pk": plan_key, "iv": interval, "cur": currency},
            )

    # Activate clean 15% Special Offer campaign across all plans/intervals/currencies (first year of subscription)
    conn.execute(sa.text("UPDATE campaigns SET active = false"))
    conn.execute(
        sa.text(
            "INSERT INTO campaigns (id, name, discount_bp, stacks, plan_key, interval, currency, starts_at, ends_at, active, created_by) "
            "VALUES (gen_random_uuid(), 'Special Offer', 1500, false, NULL, NULL, NULL, :st, :en, true, 'migration_e7b3f9c2a4d8')"
        ),
        {"st": now, "en": ends},
    )

    # Activate +2 free bonus months on Organisation annual plan across all currencies
    conn.execute(sa.text("UPDATE bonuses SET active = false"))
    conn.execute(
        sa.text(
            "INSERT INTO bonuses (id, name, bonus_months, plan_key, interval, currency, starts_at, ends_at, active, created_by) "
            "VALUES (gen_random_uuid(), 'Organisation Plan Bonus', 2, 'organisation', 'annual', NULL, :st, :en, true, 'migration_e7b3f9c2a4d8')"
        ),
        {"st": now, "en": ends},
    )


def downgrade():
    conn = op.get_bind()
    conn.execute(sa.text("DELETE FROM campaigns WHERE created_by = 'migration_e7b3f9c2a4d8'"))
    conn.execute(sa.text("DELETE FROM bonuses WHERE created_by = 'migration_e7b3f9c2a4d8'"))
