"""Per-camera recording schedule (always | trading_hours)

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-16 03:00:00
"""
from alembic import op
import sqlalchemy as sa

revision = '0007'
down_revision = '0006'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('cameras', sa.Column('record_schedule', sa.String(length=20), server_default='always', nullable=False))
    op.create_check_constraint('ck_camera_record_schedule', 'cameras', "record_schedule in ('always','trading_hours')")


def downgrade() -> None:
    op.drop_constraint('ck_camera_record_schedule', 'cameras', type_='check')
    op.drop_column('cameras', 'record_schedule')
