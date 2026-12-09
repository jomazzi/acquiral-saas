"""Add show_mivon_welcome preference to users table.

Revision ID: c5f9a3d2e8b1
Revises: b4e8f2c1a9d6
Create Date: 2026-12-09 11:02:00.000000
"""
from alembic import op
import sqlalchemy as sa


revision = "c5f9a3d2e8b1"
down_revision = "b4e8f2c1a9d6"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("users", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "show_mivon_welcome",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("true"),
            )
        )


def downgrade():
    with op.batch_alter_table("users", schema=None) as batch_op:
        batch_op.drop_column("show_mivon_welcome")
