"""add pipeline step history

Revision ID: d17a4be20c63
Revises: c93e5f10ab27
Create Date: 2026-12-26
"""

from alembic import op

revision = "d17a4be20c63"
down_revision = "c93e5f10ab27"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        create table formula_one.pipeline_step (
            run_id text not null,
            run_type text not null,
            step text not null,
            status text not null check (status in ('running', 'success', 'failed')),
            started_at timestamptz not null,
            finished_at timestamptz,
            primary key (run_id, step)
        )
    """)


def downgrade() -> None:
    op.execute("drop table formula_one.pipeline_step")
