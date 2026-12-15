"""Database-level guards: transaction_events, exception_reviews and audit_logs are append-only.

UPDATE and DELETE are rejected unless the session has explicitly opted in with
`SET LOCAL storevision.allow_purge = 'on'` (used only by retention enforcement and demo reset;
cascading FK SET NULL from a purge counts as an UPDATE).

Revision ID: 0002
Revises: 0001
"""
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

TABLES = ("transaction_events", "audit_logs", "exception_reviews")


def upgrade() -> None:
    op.execute("""
    CREATE OR REPLACE FUNCTION sv_append_only_guard() RETURNS trigger AS $$
    BEGIN
      IF coalesce(current_setting('storevision.allow_purge', true), 'off') <> 'on' THEN
        RAISE EXCEPTION '% is append-only: % requires an authorised purge', TG_TABLE_NAME, TG_OP;
      END IF;
      IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
      RETURN NEW;
    END; $$ LANGUAGE plpgsql;
    """)
    for t in TABLES:
        op.execute(f"CREATE TRIGGER trg_{t}_append_only BEFORE UPDATE OR DELETE ON {t} "
                   f"FOR EACH ROW EXECUTE FUNCTION sv_append_only_guard();")


def downgrade() -> None:
    for t in TABLES:
        op.execute(f"DROP TRIGGER IF EXISTS trg_{t}_append_only ON {t};")
    op.execute("DROP FUNCTION IF EXISTS sv_append_only_guard();")
