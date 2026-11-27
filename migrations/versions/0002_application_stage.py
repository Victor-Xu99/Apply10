"""Add a stage to each application.

Revision ID: 0002
Revises: 0001
"""
from alembic import op
import sqlalchemy as sa

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("applications") as batch:
        batch.add_column(sa.Column("stage", sa.String(length=20), nullable=False, server_default="applied"))


def downgrade() -> None:
    with op.batch_alter_table("applications") as batch:
        batch.drop_column("stage")
