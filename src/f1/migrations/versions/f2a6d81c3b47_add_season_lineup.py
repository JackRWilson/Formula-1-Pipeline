"""add the drivers signed for the next season

Revision ID: f2a6d81c3b47
Revises: e5b82c9a7d14
Create Date: 2026-12-28
"""

from alembic import op

revision = "f2a6d81c3b47"
down_revision = "e5b82c9a7d14"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # driver_id is empty for a newcomer the other sources don't list yet
    op.execute("""
        create table formula_one.season_lineup (
            season_year smallint not null,
            driver_name text not null,
            constructor_id integer not null
                references formula_one.constructor (constructor_id),
            driver_id integer references formula_one.driver (driver_id),
            updated_at timestamptz not null default now(),
            primary key (season_year, driver_name)
        )
    """)


def downgrade() -> None:
    op.execute("drop table formula_one.season_lineup")
