"""add starting grid table

Revision ID: c93e5f10ab27
Revises: a4c1d7e2b905
Create Date: 2026-12-26
"""

from alembic import op

revision = "c93e5f10ab27"
down_revision = "a4c1d7e2b905"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        create table formula_one.starting_grid (
            race_id text not null references formula_one.race (race_id),
            driver_id integer not null references formula_one.driver (driver_id),
            constructor_id integer references formula_one.constructor (constructor_id),
            session_type text not null,
            starting_position smallint not null check (starting_position > 0),
            primary key (race_id, driver_id, session_type)
        )
    """)


def downgrade() -> None:
    op.execute("drop table formula_one.starting_grid")
