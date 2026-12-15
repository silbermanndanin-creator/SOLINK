"""video relay and clips

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-15 22:27:55.560935
"""
from alembic import op
import sqlalchemy as sa


revision = '0004'
down_revision = '0003'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('cameras', sa.Column('enabled', sa.Boolean(), server_default='true', nullable=False))
    op.add_column('saved_clips', sa.Column('duration_seconds', sa.Float(), nullable=True))
    op.add_column('saved_clips', sa.Column('manifest_path', sa.Text(), nullable=True))
    op.add_column('saved_clips', sa.Column('manifest_sha256', sa.String(length=64), nullable=True))
    op.add_column('saved_clips', sa.Column('transaction_id', sa.BigInteger(), nullable=True))
    op.add_column('saved_clips', sa.Column('exception_event_id', sa.BigInteger(), nullable=True))
    op.add_column('saved_clips', sa.Column('title', sa.String(length=200), nullable=True))
    op.create_foreign_key('fk_clip_transaction', 'saved_clips', 'transactions', ['transaction_id'], ['id'], ondelete='SET NULL')
    op.create_foreign_key('fk_clip_exception', 'saved_clips', 'exception_events', ['exception_event_id'], ['id'], ondelete='SET NULL')
    op.add_column('video_segments', sa.Column('complete', sa.Boolean(), server_default='true', nullable=False))
    op.create_unique_constraint('uq_vseg_file_path', 'video_segments', ['file_path'])


def downgrade() -> None:
    op.drop_constraint('uq_vseg_file_path', 'video_segments', type_='unique')
    op.drop_column('video_segments', 'complete')
    op.drop_constraint('fk_clip_exception', 'saved_clips', type_='foreignkey')
    op.drop_constraint('fk_clip_transaction', 'saved_clips', type_='foreignkey')
    op.drop_column('saved_clips', 'title')
    op.drop_column('saved_clips', 'exception_event_id')
    op.drop_column('saved_clips', 'transaction_id')
    op.drop_column('saved_clips', 'manifest_sha256')
    op.drop_column('saved_clips', 'manifest_path')
    op.drop_column('saved_clips', 'duration_seconds')
    op.drop_column('cameras', 'enabled')
