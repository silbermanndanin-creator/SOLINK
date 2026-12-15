"""Widen pos_import_jobs.status to fit 'completed_with_errors'.

Revision ID: 0003
Revises: 0002
"""
import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("pos_import_jobs", "status", type_=sa.String(30), existing_nullable=False)


def downgrade() -> None:
    op.alter_column("pos_import_jobs", "status", type_=sa.String(20), existing_nullable=False)
