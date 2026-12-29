"""Keep a history of pipeline runs in formula_one.pipeline_step.

Airflow's own history lives in its container and is lost when that is recreated.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine


@contextmanager
def record_step(
    engine: Engine, run_id: str, run_type: str, step: str
) -> Iterator[None]:
    """Store when a step started, finished and whether it worked. A retry replaces it."""
    row = {
        "run_id": run_id,
        "run_type": run_type,
        "step": step,
        "status": "running",
        "started_at": datetime.now(UTC),
        "finished_at": None,
    }
    _save(engine, row)
    status = "failed"
    try:
        yield
        status = "success"
    finally:
        finished = datetime.now(UTC)
        _save(engine, {**row, "status": status, "finished_at": finished})


def run_completed(conn: Connection, run_id: str) -> bool:
    """Whether a run got through its last steps, which need all the others."""
    query = """
        select count(*) = 3 from formula_one.pipeline_step
        where run_id = :run_id and status = 'success'
            and step in ('predict', 'extract_forecast', 'update_lineup')
    """
    return conn.execute(text(query), {"run_id": run_id}).scalar_one()


def _save(engine: Engine, row: dict) -> None:
    with engine.begin() as conn:
        table = conn.execute(text("select to_regclass('formula_one.pipeline_step')"))
        if table.scalar() is None:
            return
        conn.execute(
            text("""
                insert into formula_one.pipeline_step
                    (run_id, run_type, step, status, started_at, finished_at)
                values (:run_id, :run_type, :step, :status, :started_at, :finished_at)
                on conflict (run_id, step) do update set
                    status = excluded.status,
                    started_at = excluded.started_at,
                    finished_at = excluded.finished_at
            """),
            row,
        )
