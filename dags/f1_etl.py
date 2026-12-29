"""F1 ETL: every 3 hours during race weekends, the same steps as src/f1/main.py,
then predictions for the upcoming rounds and an update of the website.

The schedule fires every 3 hours all year, but `is_race_weekend` skips the ETL unless
an event is on; the weather forecast and next season's line-up are always updated. Manually triggered runs always
go ahead.

Each step's outcome is stored in formula_one.pipeline_step for the website's Pipeline
page. When one fails, or there was no event, `publish_status` still updates the website.

Project code is imported inside the tasks to keep DAG parsing fast.
"""

import logging
import os
from contextlib import contextmanager
from datetime import timedelta

import pendulum
from airflow.sdk import Connection, dag, get_current_context, task

logger = logging.getLogger(__name__)

POSTGRES_CONN_ID = "formula_one_pg"


@contextmanager
def f1_engine():
    from sqlalchemy import create_engine
    from sqlalchemy.engine import URL

    from f1.helpers.logging_setup import count_problems, quiet_noisy_loggers

    quiet_noisy_loggers()
    connection = Connection.get(POSTGRES_CONN_ID)
    engine = create_engine(
        URL.create(
            "postgresql+psycopg",
            username=connection.login,
            password=connection.password,
            host=connection.host,
            port=connection.port,
            database=connection.schema,
            query={"options": "-c search_path=formula_one"},
        )
    )
    try:
        with count_problems():
            yield engine
    finally:
        engine.dispose()


@contextmanager
def f1_step():
    """An engine for a pipeline step whose outcome is recorded under its task's name."""
    from f1.run_log import record_step

    context = get_current_context()
    run = context["dag_run"]
    with f1_engine() as engine:
        if run.run_id.startswith("__airflow_temporary_run"):
            yield engine
            return
        run_type = getattr(run.run_type, "value", run.run_type)
        with record_step(engine, run.run_id, run_type, context["ti"].task_id):
            yield engine


def publish() -> None:
    """Update the local copy of the website (site/data), then the public one."""
    from f1.export_site import SITE_DATA_PATH, export_site
    from f1.publish_site import publish_site

    with f1_engine() as engine, engine.connect() as conn:
        export_site(conn)
    token = os.environ.get("SITE_GITHUB_TOKEN")
    if token:
        publish_site(SITE_DATA_PATH, token)
    else:
        logger.warning(
            "SITE_GITHUB_TOKEN is not set in .env: only site/data is updated"
        )


def run_etl_step(step: str) -> None:
    """Call one ETLProcessor method with its own database connection."""
    from f1.etl import ETLProcessor

    with f1_step() as engine, engine.connect() as conn:
        getattr(ETLProcessor(conn), step)()


@dag(
    schedule="0 */3 * * *",
    start_date=pendulum.datetime(2026, 1, 1, tz="UTC"),
    catchup=False,
    max_active_runs=1,
    default_args={
        "retries": 2,
        "retry_delay": timedelta(minutes=5),
        "execution_timeout": timedelta(hours=3),
    },
    tags=["f1"],
    doc_md=__doc__,
)
def f1_etl():
    @task.short_circuit(ignore_downstream_trigger_rules=False)
    def is_race_weekend(dag_run=None) -> bool:
        from f1.schedule import current_race_weekend

        if dag_run.run_type == "manual":
            logger.info("Triggered manually: running regardless of the calendar")
            return True
        with f1_step():
            event = current_race_weekend(pendulum.now("UTC"))
        logger.info("Race weekend: %s", event or "none, skipping")
        return event is not None

    @task
    def migrate() -> None:
        from f1.migrate import upgrade_to_head

        with f1_step() as engine:
            upgrade_to_head(engine)

    @task
    def extract_f1_site() -> None:
        run_etl_step("extract_f1_site")

    @task
    def extract_circuits() -> None:
        run_etl_step("extract_circuits")

    @task
    def extract_locations() -> None:
        run_etl_step("extract_locations")

    @task
    def extract_fastf1() -> None:
        run_etl_step("extract_fastf1")

    @task
    def extract_drivers() -> None:
        run_etl_step("extract_drivers")

    @task
    def extract_forecast() -> None:
        run_etl_step("extract_forecast")

    @task
    def update_lineup() -> None:
        run_etl_step("update_lineup")

    # only runs once every extract has succeeded
    @task
    def transform_and_load() -> None:
        run_etl_step("transform_and_load")

    @task
    def predict() -> None:
        from f1.predictions.run import predict_upcoming

        with f1_step() as engine, engine.connect() as conn:
            predict_upcoming(conn)

    @task
    def publish_site() -> None:
        publish()

    # For runs that never reach publish_site. A failed run still counts as failed
    @task(trigger_rule="all_done")
    def publish_status(dag_run=None) -> None:
        from airflow.sdk.exceptions import AirflowSkipException

        from f1.run_log import run_completed

        with f1_engine() as engine, engine.connect() as conn:
            completed = run_completed(conn, dag_run.run_id)
        if completed:
            raise AirflowSkipException("Every step succeeded: publish_site does it")
        publish()

    migrated = migrate()
    circuits, locations = extract_circuits(), extract_locations()
    extracts = [extract_f1_site(), extract_fastf1(), extract_drivers(), locations]
    load = transform_and_load()
    predicted = predict()
    weekend, forecast = is_race_weekend(), extract_forecast()
    lineup = update_lineup()
    migrated >> [weekend, forecast, lineup]
    weekend >> circuits >> locations
    weekend >> extracts[:3]
    extracts >> load >> predicted
    [predicted, forecast, lineup] >> publish_site()
    # Not `weekend` itself: it skips the tasks directly after it
    steps = [migrated, forecast, lineup, circuits, *extracts, load, predicted]
    steps >> publish_status()


f1_etl()
