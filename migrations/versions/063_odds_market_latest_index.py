"""Index the hot live-ingest lookup for each market's newest odds row."""

from alembic import op


revision = "063_odds_market_latest"
down_revision = "062_doubles_match_obs"
branch_labels = None
depends_on = None


def upgrade():
    # Timescale hypertables reject CREATE INDEX CONCURRENTLY. The table has a
    # small number of chunks, so let Timescale propagate the index per chunk.
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_odds_snapshots_market_time
        ON public.odds_snapshots (market_id, observed_at DESC)
    """)


def downgrade():
    op.execute("DROP INDEX IF EXISTS public.idx_odds_snapshots_market_time")
