"""add prediction table

Revision ID: a4c1d7e2b905
Revises: 63f8e333b416
Create Date: 2026-12-26
"""

from alembic import op

revision = "a4c1d7e2b905"
down_revision = "63f8e333b416"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        create table formula_one.prediction (
            season_year smallint not null,
            round smallint not null check (round > 0),
            stage text not null
                check (stage in ('pre_weekend', 'post_practice', 'post_qualifying')),
            session_type text not null check (session_type in ('qualifying', 'race')),
            driver_id integer not null references formula_one.driver (driver_id),
            constructor_id integer references formula_one.constructor (constructor_id),
            predicted_position smallint not null check (predicted_position > 0),
            expected_position numeric(5, 2) not null,
            win_probability numeric(5, 4) not null,
            podium_probability numeric(5, 4) not null,
            top10_probability numeric(5, 4) not null,
            dnf_probability numeric(5, 4),
            position_probabilities jsonb not null,
            is_backtest boolean not null,
            created_at timestamptz not null default now(),
            primary key (season_year, round, stage, session_type, driver_id)
        )
    """)


def downgrade() -> None:
    op.execute("drop table formula_one.prediction")
