import logging
import time
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext

import pandas as pd
from sqlalchemy import text
from sqlalchemy.engine import Connection

from f1.extract import (
    ExtractF1Site,
    ExtractFastF1,
    ExtractJolpiDrivers,
    ExtractOpenMeteo,
    ExtractPhoton,
    ExtractWikipedia,
)
from f1.helpers.blob_io import download_df_from_blob
from f1.helpers.constants import (
    F1SITE_MANIFEST_TABLE,
    FASTF1_EVENT_TABLE,
    RAW_CONTAINER,
    WIKIPEDIA_CIRCUITS_BLOB,
)
from f1.lineup import update_lineup
from f1.load import LoadDatabase
from f1.transform import (
    TransformCircuit,
    TransformConstructor,
    TransformDriver,
    TransformDriverSessionTirePerformance,
    TransformLocation,
    TransformPitStops,
    TransformPracticeResult,
    TransformQualResult,
    TransformRace,
    TransformRaceControlSummary,
    TransformRaceResult,
    TransformSeason,
    TransformStartingGrid,
    TransformWeatherSummary,
)

logger = logging.getLogger(__name__)

pd.set_option("display.max_columns", None)
pd.set_option("display.width", 1000)


class ETLProcessor:
    def __init__(self, conn: Connection) -> None:
        self._conn = conn

    def process(
        self, record: Callable[[str], AbstractContextManager] = nullcontext
    ) -> None:
        """Run every step in order, each inside `record(step name)`."""
        started = time.perf_counter()
        logger.info("ETL started")
        logger.info("===== Phase 1/3: extract =====")
        phase_start = time.perf_counter()
        for step in (
            "extract_f1_site",
            "extract_circuits",
            "extract_locations",
            "extract_fastf1",
            "extract_drivers",
        ):
            with record(step):
                getattr(self, step)()
        logger.info("Extract finished in %.1fs", time.perf_counter() - phase_start)

        with record("transform_and_load"):
            self.transform_and_load()
        with record("extract_forecast"):
            self.extract_forecast()
        with record("update_lineup"):
            self.update_lineup()
        logger.info("ETL complete in %.1fs", time.perf_counter() - started)

    # Each step is one Airflow task
    # They hand data over through blob storage and the manifest tables so any of them can be retried alone
    def extract_f1_site(self) -> None:
        ExtractF1Site(self._conn).extract()

    def extract_circuits(self) -> None:
        ExtractWikipedia().extract()

    def extract_locations(self) -> None:
        """Needs the blob written by extract_circuits."""
        ExtractPhoton().extract(
            download_df_from_blob(RAW_CONTAINER, WIKIPEDIA_CIRCUITS_BLOB)
        )

    def extract_fastf1(self) -> None:
        ExtractFastF1(self._conn).extract()

    def extract_drivers(self) -> None:
        ExtractJolpiDrivers().extract()

    def extract_forecast(self) -> None:
        """Uses the circuits already in the database, so it can run without the others."""
        ExtractOpenMeteo(self._conn).extract()

    def update_lineup(self) -> None:
        """Predict again if a driver was signed, as `predict` only runs on race weekends."""
        from f1.predictions.run import predict_upcoming

        if update_lineup(self._conn):
            predict_upcoming(self._conn)
        self._conn.commit()

    def transform_and_load(self) -> None:
        started = time.perf_counter()
        logger.info("===== Phase 2/3: transform =====")
        phase_start = time.perf_counter()

        season_df = TransformSeason(self._conn).transform()
        circuit_df = TransformCircuit().transform()
        location_df = TransformLocation().transform(circuit_df)
        constructor_df = TransformConstructor().transform()
        driver_df = TransformDriver().transform()
        event_schedule_df = pd.read_sql(
            text(f"""
                select season_year, round_number, event_name, country, location, event_date
                from {FASTF1_EVENT_TABLE}
            """),
            self._conn,
        )
        event_circuits_df = pd.read_sql(
            text(f"""
                select year as season_year, round_number, circuit_name
                from {F1SITE_MANIFEST_TABLE}
                where circuit_name is not null
            """),
            self._conn,
        )
        race_df = TransformRace().transform(
            circuit_df, event_schedule_df, event_circuits_df
        )
        race_result_df = TransformRaceResult().transform()
        starting_grid_df = TransformStartingGrid().transform()
        practice_result_df = TransformPracticeResult().transform()
        qualifying = TransformQualResult()
        qualifying_result_df = qualifying.add_absent_drivers(
            qualifying.transform(), starting_grid_df, race_result_df
        )
        pit_stop_df = TransformPitStops().transform()
        weather_summary_df = TransformWeatherSummary().transform()
        race_control_summary_df = TransformRaceControlSummary().transform()
        tire_performance_df = TransformDriverSessionTirePerformance().transform()
        logger.info("Transform finished in %.1fs", time.perf_counter() - phase_start)

        logger.info("===== Phase 3/3: load =====")
        phase_start = time.perf_counter()

        report = LoadDatabase(self._conn).load(
            season=season_df,
            locations=location_df,
            circuits=circuit_df,
            constructors=constructor_df,
            drivers=driver_df,
            races=race_df,
            race_results=race_result_df,
            starting_grids=starting_grid_df,
            practice_results=practice_result_df,
            qualifying_results=qualifying_result_df,
            pit_stops=pit_stop_df,
            weather_summary=weather_summary_df,
            race_control_summary=race_control_summary_df,
            tire_performance=tire_performance_df,
        )
        # Commit what loaded then raise so the run still reports failure
        self._conn.commit()
        logger.info(
            "Committed loaded tables; load finished in %.1fs",
            time.perf_counter() - phase_start,
        )
        if report.problems:
            logger.error(
                "Load finished with %d table problem(s) after %.1fs",
                len(report.problems),
                time.perf_counter() - started,
            )
        report.raise_if_failed()
