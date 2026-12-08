"""add subscriber branding and theme columns to organizations

Revision ID: b4e8f2c1a9d6
Revises: a3b9e1d5c7f4
"""
from alembic import op
import sqlalchemy as sa

revision = "b4e8f2c1a9d6"
down_revision = "a3b9e1d5c7f4"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    insp = sa.inspect(bind)
    cols = {c["name"] for c in insp.get_columns("organizations")}

    if "brand_logo_filename" not in cols:
        op.add_column("organizations", sa.Column("brand_logo_filename", sa.String(255), nullable=True))
    if "brand_theme" not in cols:
        op.add_column("organizations", sa.Column("brand_theme", sa.String(30), nullable=False, server_default="navy_gold"))
    if "brand_primary_color" not in cols:
        op.add_column("organizations", sa.Column("brand_primary_color", sa.String(7), nullable=True))
    if "brand_accent_color" not in cols:
        op.add_column("organizations", sa.Column("brand_accent_color", sa.String(7), nullable=True))
    if "brand_tagline" not in cols:
        op.add_column("organizations", sa.Column("brand_tagline", sa.String(160), nullable=True))


def downgrade():
    bind = op.get_bind()
    insp = sa.inspect(bind)
    cols = {c["name"] for c in insp.get_columns("organizations")}
    for col in ("brand_tagline", "brand_accent_color", "brand_primary_color", "brand_theme", "brand_logo_filename"):
        if col in cols:
            op.drop_column("organizations", col)
