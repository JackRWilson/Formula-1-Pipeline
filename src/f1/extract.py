import base64
import html
import json
import logging
import re
from datetime import date, datetime, timedelta, timezone, UTC

import fastf1
import pandas as pd
import requests
from azure.core.exceptions import ResourceNotFoundError
from fastf1.core import Session
from fastf1.exceptions import DataNotLoadedError, RateLimitExceededError
from selenium.common.exceptions import TimeoutException
from selenium.webdriver.common.by import By
from selenium.webdriver.remote.webdriver import WebDriver
from selenium.webdriver.support.ui import WebDriverWait
from sqlalchemy import text
from sqlalchemy.engine import Connection, RowMapping

from f1.helpers.blob_io import (
    download_df_from_blob,
    get_blob_container_client,
    list_blobs,
    upload_df_to_blob,
)
from f1.helpers.browser import (
    create_browser,
    get_date,
    get_track,
    log_progress,
    read_table_rows,
    scrape_url_table,
)
from f1.helpers.constants import (
    CURATED_LOCATION_COORDINATES,
    DATA_START_YEAR,
    F1SITE_MANIFEST_TABLE,
    FASTF1_CACHE_PATH,
    FASTF1_EVENT_TABLE,
    FASTF1_READY_HOURS,
    FASTF1_SESSION_TABLE,
    FASTF1_START_YEAR,
    FORECAST_DAYS,
    FORECAST_TABLE,
    JOLPI_DRIVER_COLUMNS,
    JOLPI_DRIVERS_BLOB_PREFIX,
    JOLPI_DRIVERS_SOURCE,
    JOLPI_DRIVERS_URL,
    MAX_ROUNDS_BLOB,
    OPEN_METEO_URL,
    PHOTON_LOCATION_ALIASES,
    PHOTON_LOCATIONS_BLOB,
    RAW_CONTAINER,
    SESSION_SUFFIXES_BY_SESSION_TYPE,
    SPRINT_SESSION_TYPES,
    SPRINT_START_YEAR,
    WIKIPEDIA_CIRCUITS_BLOB,
    WIKIPEDIA_CIRCUITS_URL,
)
from f1.helpers.utils import (
    clean_circuit_name,
    get_location_data,
)

logger = logging.getLogger(__name__)


class NoSessionDataError(ValueError):
    def __init__(self, message: str, circuit_name: str | None = None) -> None:
        super().__init__(message)
        self.circuit_name = circuit_name


class RaceResultsNotPublishedError(ValueError):
    def __init__(self, message: str, circuit_name: str | None = None) -> None:
        super().__init__(message)
        self.circuit_name = circuit_name


# The first-cell link of every results-index row, read in one script call so a
# re-render cannot leave stale element references.
RACE_LINKS_JS = """
const links = [];
for (const table of document.querySelectorAll('table')) {
  const trs = table.querySelectorAll('tr');
  for (let i = 1; i < trs.length; i++) {
    const cell = trs[i].querySelector('td');
    const link = cell && cell.querySelector('a');
    if (link && link.href) links.push(link.href);
  }
}
return links;
"""


class ExtractF1Site:
    def __init__(self, conn: Connection) -> None:
        self._conn = conn

    def extract(self) -> None:
        logger.info("F1 site extraction started")
        self._ensure_manifest_circuit_column()
        self.discover_sessions()
        self.extract_pending_sessions()
        self.extract_max_rounds()
        logger.info("F1 site extraction finished")

    def _ensure_manifest_circuit_column(self) -> None:
        self._conn.execute(
            text(
                f"alter table {F1SITE_MANIFEST_TABLE} "
                "add column if not exists circuit_name text"
            )
        )
        self._conn.commit()

    def discover_sessions(self) -> None:
        newest_year = datetime.now().year
        years = self._years_to_discover(newest_year)
        if not years:
            logger.info("No seasons need URL discovery")
            return
        logger.info("Discovering F1 session URLs for %s", years)
        browser = create_browser()
        sessions = []

        try:
            for index, year in enumerate(years, start=1):
                index_url = f"https://www.formula1.com/en/results/{year}/races"
                browser.get(index_url)
                read_table_rows(browser)  # waits for the results table to render

                round_number = 0
                for race_url in browser.execute_script(RACE_LINKS_JS) or []:
                    round_number += 1
                    for session in self._expand_race_url_to_session_urls(
                        race_url, year
                    ):
                        sessions.append({**session, "round_number": round_number})

                logger.info(
                    "Found %d races on the %d results index", round_number, year
                )
                log_progress(index, len(years), label="Discovering seasons")
        finally:
            browser.quit()

        if sessions:
            self._conn.execute(
                text(f"""
                    insert into {F1SITE_MANIFEST_TABLE}
                        (url, year, round_number, session_type, status)
                    values
                        (:url, :year, :round_number, :session_type, 'pending')
                    on conflict (url) do nothing
                    """),
                sessions,
            )
            self._conn.commit()
        logger.info(
            "Discovered %d session URLs (new ones added to the manifest as pending)",
            len(sessions),
        )

    def _years_to_discover(self, newest_year: int) -> list[int]:
        """Seasons whose results index must be read for new race URLs.

        A past season's races are all listed once it is over, so a season already
        in the manifest is skipped. The current and previous season are always
        re-read: the previous one may have been discovered before it ended.
        """
        known = set(
            self._conn.execute(
                text(f"select distinct year from {F1SITE_MANIFEST_TABLE}")
            ).scalars()
        )
        years = [
            year
            for year in range(2001, newest_year + 1)
            if year not in known or year >= newest_year - 1
        ]
        logger.info(
            "%d season(s) already discovered; re-reading %s",
            len(set(range(2001, newest_year + 1)) - set(years)),
            years,
        )
        return years

    def extract_pending_sessions(self) -> None:
        """Scrape pending or failed session pages and update their manifest status.

        Pages of rounds more than three days ahead of race day are left alone.
        """
        sessions = (
            self._conn.execute(
                text(f"""
                select m.url, m.year, m.round_number, m.session_type
                from {F1SITE_MANIFEST_TABLE} m
                left join {FASTF1_EVENT_TABLE} e
                    on e.season_year = m.year and e.round_number = m.round_number
                where m.status in ('pending', 'failed')
                    and (
                        e.event_date is null
                        or e.event_date <= now() + interval '3 days'
                    )
                order by m.year, m.round_number, m.session_type
                """)
            )
            .mappings()
            .all()
        )
        if not sessions:
            logger.info("No pending F1 session pages to scrape")
            return

        logger.info("Scraping %d pending/failed F1 session pages", len(sessions))
        browser = create_browser()
        failures = []
        unavailable = 0
        not_published = 0
        try:
            for index, session in enumerate(sessions, start=1):
                try:
                    data = self._scrape_session(session, browser)
                    circuit_name = self._get_page_circuit_name(data, browser)
                    blob_name = self._blob_name(session)
                    content_sha256 = upload_df_to_blob(data, RAW_CONTAINER, blob_name)
                    self._conn.execute(
                        text(f"""
                            update {F1SITE_MANIFEST_TABLE}
                            set status = :status,
                                circuit_name = coalesce(:circuit_name, circuit_name),
                                blob_name = :blob_name,
                                content_sha256 = :content_sha256,
                                scraped_at = now()
                            where url = :url
                            """),
                        {
                            "url": session["url"],
                            "status": self._scraped_status(session),
                            "circuit_name": circuit_name,
                            "blob_name": blob_name,
                            "content_sha256": content_sha256,
                        },
                    )
                    self._conn.commit()
                    logger.info(
                        "Scraped %s %s round %s: %d rows -> %s",
                        session["year"],
                        session["session_type"],
                        session["round_number"],
                        len(data),
                        blob_name,
                    )
                except NoSessionDataError as error:
                    self._conn.rollback()
                    if self._round_is_over(session):
                        status = "unavailable"
                        unavailable += 1
                    else:
                        status = "pending"
                        not_published += 1
                    logger.info(
                        "No data for %s; marked %s (%s)", session["url"], status, error
                    )
                    self._conn.execute(
                        text(f"""
                            update {F1SITE_MANIFEST_TABLE}
                            set status = :status,
                                circuit_name = coalesce(:circuit_name, circuit_name),
                                blob_name = null,
                                content_sha256 = null,
                                scraped_at = null
                            where url = :url
                            """),
                        {
                            "url": session["url"],
                            "status": status,
                            "circuit_name": error.circuit_name,
                        },
                    )
                    self._conn.commit()
                except Exception as error:
                    self._conn.rollback()
                    failures.append(session["url"])
                    logger.warning(
                        "Failed to scrape %s (%s: %s); it stays retryable",
                        session["url"],
                        type(error).__name__,
                        error,
                    )
                    self._conn.execute(
                        text(f"""
                            update {F1SITE_MANIFEST_TABLE}
                            set status = 'failed',
                                circuit_name = coalesce(:circuit_name, circuit_name),
                                blob_name = null,
                                content_sha256 = null,
                                scraped_at = null
                            where url = :url
                            """),
                        {
                            "url": session["url"],
                            "circuit_name": getattr(error, "circuit_name", None),
                        },
                    )
                    self._conn.commit()
                log_progress(index, len(sessions), label="Scraping F1 sessions")
        finally:
            browser.quit()

        logger.info(
            "F1 session scrape finished: %d succeeded, %d unavailable, "
            "%d not published yet, %d failed",
            len(sessions) - unavailable - not_published - len(failures),
            unavailable,
            not_published,
            len(failures),
        )
        if failures:
            logger.warning(
                "%d URL(s) failed; their manifest entries remain retryable. "
                "Run the scraper again to retry them: %s",
                len(failures),
                failures[:10],
            )

    def _scraped_status(self, session: RowMapping) -> str:
        if session["session_type"] == "starting-grid" and not self._round_is_over(
            session
        ):
            return "pending"
        return "success"

    def _round_is_over(self, session: RowMapping) -> bool:
        """Whether the race result is in, so this round's pages are final."""
        if session["year"] < date.today().year:
            return True
        return bool(
            self._conn.execute(
                text(f"""
                select exists (
                    select 1 from {F1SITE_MANIFEST_TABLE}
                    where year = :year
                        and round_number = :round_number
                        and session_type = 'race-result'
                        and status = 'success'
                )
                """),
                {"year": session["year"], "round_number": session["round_number"]},
            ).scalar()
        )

    @staticmethod
    def _get_page_circuit_name(data: pd.DataFrame, browser: WebDriver) -> str | None:
        if "circuit_name" in data.columns:
            names = (
                data["circuit_name"]
                .dropna()
                .astype(str)
                .str.strip()
                .loc[lambda values: values.ne("")]
                .unique()
            )
            if len(names) > 1:
                raise ValueError(
                    f"Page contains multiple circuit names: {names.tolist()}"
                )
            if len(names) == 1:
                return names[0]
        return get_track(browser)[0]

    def _scrape_session(self, session: RowMapping, browser: WebDriver) -> pd.DataFrame:
        session_type = session["session_type"]
        year = session["year"]

        if session_type == "race-result" and year < 2018:
            min_col = max_col = 7
            col_idx_map = {
                "date": get_date,
                "driver_name": 2,
                "team_name": 3,
                "position": 0,
                "points": 6,
            }
            page_lvl_cols = ["date"]
        elif session_type == "race-result":
            min_col = max_col = 7
            col_idx_map = {
                "race_id": lambda current_browser: (
                    current_browser.find_element(By.ID, "content-dropdown").text
                    + "_"
                    + current_browser.current_url.split("/")[5]
                ),
                "driver_name": 2,
                "date": get_date,
                "race_name": lambda current_browser: (
                    current_browser.find_element(By.ID, "content-dropdown").text
                ),
                "circuit_name": lambda current_browser: get_track(current_browser)[0],
                "city": lambda current_browser: get_track(current_browser)[1],
                "team_name": 3,
                "year": lambda _: year,
                "race_url": lambda current_browser: current_browser.current_url,
                "end_position": 0,
                "points": 6,
                "laps_completed": 4,
            }
            page_lvl_cols = [
                "race_id",
                "date",
                "race_name",
                "circuit_name",
                "city",
                "year",
                "race_url",
            ]
        elif session_type == "pit-stop-summary" and 2016 <= year <= 2017:
            min_col = max_col = 8
            col_idx_map = {
                "date": get_date,
                "driver_name": 2,
                "team_name": 3,
                "stop_number": 0,
                "stop_lap": 4,
                "pits_time": 6,
            }
            page_lvl_cols = ["date"]
        elif session_type == "pit-stop-summary" and year >= 2018:
            min_col = max_col = 8
            col_idx_map = {
                "race_id": lambda current_browser: (
                    current_browser.find_element(By.ID, "content-dropdown").text
                    + "_"
                    + current_browser.current_url.split("/")[5]
                ),
                "driver_name": 2,
                "team_name": 3,
                "stop_number": 0,
                "stop_lap": 4,
                "pits_time": 6,
            }
            page_lvl_cols = ["race_id"]
        elif session_type == "practice/0" and year == 2020:
            min_col = max_col = 6
            col_idx_map = {
                "race_id": lambda current_browser: (
                    current_browser.find_element(By.ID, "content-dropdown").text
                    + "_"
                    + current_browser.current_url.split("/")[5]
                ),
                "driver_name": 2,
                "team_name": 3,
                "session_type": lambda _: "practice/0",
                "lap_time": 4,
                "lap_count": 5,
                "position": 0,
            }
            page_lvl_cols = ["race_id", "session_type"]
        elif (
            session_type in ("practice/1", "practice/2", "practice/3")
            and year >= DATA_START_YEAR
        ):
            min_col = max_col = 6
            col_idx_map = {
                "race_id": lambda current_browser: (
                    current_browser.find_element(By.ID, "content-dropdown").text
                    + "_"
                    + current_browser.current_url.split("/")[5]
                ),
                "driver_name": 2,
                "team_name": 3,
                "session_type": lambda current_browser: "/".join(
                    current_browser.current_url.split("/")[9:11]
                ),
                "lap_time": 4,
                "lap_count": 5,
                "position": 0,
            }
            page_lvl_cols = ["race_id", "session_type"]
        elif session_type in ("qualifying", "sprint-qualifying") and year >= (
            SPRINT_START_YEAR
            if session_type == "sprint-qualifying"
            else DATA_START_YEAR
        ):
            min_col = max_col = 8
            col_idx_map = {
                "race_id": lambda current_browser: (
                    current_browser.find_element(By.ID, "content-dropdown").text
                    + "_"
                    + current_browser.current_url.split("/")[5]
                ),
                "driver_name": 2,
                "team_name": 3,
                "q1_time": 4,
                "q2_time": 5,
                "q3_time": 6,
                "qual_position": 0,
                "qual_laps": 7,
                "session_type": lambda _: session_type,
            }
            page_lvl_cols = ["race_id", "session_type"]
        elif session_type in ("starting-grid", "sprint-grid") and year >= (
            SPRINT_START_YEAR if session_type == "sprint-grid" else DATA_START_YEAR
        ):
            min_col = 4
            max_col = 5
            col_idx_map = {
                "race_id": lambda current_browser: (
                    current_browser.find_element(By.ID, "content-dropdown").text
                    + "_"
                    + current_browser.current_url.split("/")[5]
                ),
                "driver_name": 2,
                "team_name": 3,
                "start_position": 0,
                "session_type": lambda _: session_type,
            }
            page_lvl_cols = ["race_id", "session_type"]
        elif session_type == "sprint-results" and year >= SPRINT_START_YEAR:
            min_col = max_col = 7
            col_idx_map = {
                "race_id": lambda current_browser: (
                    current_browser.find_element(By.ID, "content-dropdown").text
                    + "_"
                    + current_browser.current_url.split("/")[5]
                ),
                "driver_name": 2,
                "team_name": 3,
                "session_type": lambda _: "sprint",
                "sprint_position": 0,
                "laps_completed": 4,
                "time": 5,
                "points": 6,
            }
            page_lvl_cols = ["race_id", "session_type"]
        elif session_type == "fastest-laps" and year >= DATA_START_YEAR:
            min_col = max_col = 8
            col_idx_map = {
                "race_id": lambda current_browser: (
                    current_browser.find_element(By.ID, "content-dropdown").text
                    + "_"
                    + current_browser.current_url.split("/")[5]
                ),
                "driver_name": 2,
                "team_name": 3,
                "fastest_lap_time": 6,
                "lap_number": 4,
            }
            page_lvl_cols = ["race_id"]
        else:
            raise ValueError(f"No parser configured for {session_type!r} in {year}")

        data = scrape_url_table(
            urls=[session["url"]],
            min_col=min_col,
            max_col=max_col,
            col_idx_map=col_idx_map,
            page_lvl_cols=page_lvl_cols,
            browser=browser,
            show_progress=False,
            raise_on_error=True,
        )
        if not isinstance(data, pd.DataFrame) or data.empty:
            if not self._page_has_result_rows(browser):
                circuit_name, _ = get_track(browser)
                if session_type != "race-result":
                    raise NoSessionDataError(
                        f"No result rows are listed for {session_type}",
                        circuit_name,
                    )
                raise RaceResultsNotPublishedError(
                    "The required race-result page has no result rows",
                    circuit_name,
                )
            raise ValueError("The page did not contain any rows matching its parser")
        driver_codes = self.extract_driver_codes(
            browser, min_col=min_col, max_col=max_col
        )
        if len(driver_codes) != len(data):
            raise ValueError(
                "Driver-code rows do not match parsed session rows "
                f"({len(driver_codes)} != {len(data)})"
            )
        data["driver_code"] = driver_codes
        return data

    @staticmethod
    def _expand_race_url_to_session_urls(race_url: str, year: int) -> list[dict]:
        base_url = race_url.rsplit("/", 1)[0]
        session_types = [
            session_type
            for session_type, first_year in SESSION_SUFFIXES_BY_SESSION_TYPE.items()
            if year >= first_year
        ]
        if year >= DATA_START_YEAR:
            if year == 2020 and "/emilia-romagna/" in race_url:
                session_types.append("practice/0")
            else:
                session_types.extend(("practice/1", "practice/2", "practice/3"))
            session_types.extend(("qualifying", "starting-grid", "fastest-laps"))
        if year >= SPRINT_START_YEAR:
            session_types.extend(SPRINT_SESSION_TYPES)

        sessions = [
            {
                "url": f"{base_url}/{session_type}",
                "year": year,
                "session_type": session_type,
            }
            for session_type in session_types
        ]
        return sessions

    @staticmethod
    def _page_has_result_rows(browser: WebDriver) -> bool:
        return any(
            len(row["cells"]) >= 3 and any(row["cells"])
            for row in read_table_rows(browser)
        )

    @staticmethod
    def _blob_name(session: RowMapping) -> str:
        return (
            f"{session['session_type']}/{session['year']}/"
            f"{session['round_number']:02d}.parquet"
        )

    @staticmethod
    def extract_driver_codes(browser: WebDriver, min_col: int, max_col: int) -> list:
        return [
            row["code"]
            for row in read_table_rows(browser)
            if min_col <= len(row["cells"]) <= max_col
        ]

    @staticmethod
    def _stored_max_rounds() -> dict[int, int]:
        try:
            stored = download_df_from_blob(RAW_CONTAINER, MAX_ROUNDS_BLOB)
        except ResourceNotFoundError:
            return {}
        return {
            int(year): int(rounds)
            for year, rounds in zip(stored["year"], stored["max_rounds"])
        }

    @staticmethod
    def _count_season_rounds(browser: WebDriver, year: int) -> int:
        """Distinct, not called-off round numbers on the season page (0 if none render).

        Reads the rendered text in one script call: the page's HTML says "Round 1"
        and only CSS shows it as "ROUND 1", so XPath text() matching finds nothing.
        """
        browser.get(f"https://www.formula1.com/en/racing/{year}")
        script = (
            "return Array.from(document.querySelectorAll("
            f"'a[href*=\"/racing/{year}/\"]'), a => a.innerText);"
        )
        try:
            card_texts = WebDriverWait(browser, 10).until(
                lambda driver: (
                    [
                        card
                        for card in driver.execute_script(script)
                        if re.match(r"\s*ROUND\s+\d+", card.upper())
                    ]
                    or False
                )
            )
        except TimeoutException:
            return 0
        rounds = set()
        for card in card_texts:
            upper = card.upper()
            if "CALLED OFF" in upper:
                continue
            rounds.add(int(re.match(r"\s*ROUND\s+(\d+)", upper).group(1)))
        return len(rounds)

    def extract_max_rounds(self) -> None:
        current_year = date.today().year
        years = range(DATA_START_YEAR, current_year + 1)
        stored = self._stored_max_rounds()
        # A finished season's round count never changes: reuse it once it is known.
        to_fetch = [
            year
            for year in years
            if year >= current_year - 1 or stored.get(year, 0) <= 0
        ]
        logger.info(
            "Counting scheduled rounds: reusing %d stored season(s), reading %s",
            len(years) - len(to_fetch),
            to_fetch,
        )
        max_rounds = {year: stored[year] for year in years if year not in to_fetch}
        if to_fetch:
            browser = create_browser()
            try:
                for index, year in enumerate(to_fetch, start=1):
                    count = self._count_season_rounds(browser, year)
                    if count:
                        logger.info("%d has %d scheduled rounds", year, count)
                    else:
                        logger.warning(
                            "Found no rounds on the %d season page; keeping the "
                            "stored count (%s)",
                            year,
                            stored.get(year, 0),
                        )
                        count = stored.get(year, 0)
                    max_rounds[year] = count
                    log_progress(index, len(to_fetch), label="Counting rounds")
            finally:
                browser.quit()
        max_rounds = [{"year": year, "max_rounds": max_rounds[year]} for year in years]

        upload_df_to_blob(
            pd.DataFrame(max_rounds),
            container_name=RAW_CONTAINER,
            blob_name=MAX_ROUNDS_BLOB,
        )
        logger.info("Stored round counts in %s", MAX_ROUNDS_BLOB)


class ExtractFastF1:
    def __init__(self, conn: Connection) -> None:
        self._conn = conn

    def extract(self) -> list[dict[str, object]]:
        logger.info("FastF1 extraction started (cache: %s)", FASTF1_CACHE_PATH)
        sessions = self.discover_sessions()
        self.extract_pending_sessions()
        logger.info("FastF1 extraction finished")
        return sessions

    def discover_sessions(self) -> list[dict]:
        FASTF1_CACHE_PATH.mkdir(parents=True, exist_ok=True)
        fastf1.Cache.configure(cache_dir=str(FASTF1_CACHE_PATH))
        logging.getLogger("fastf1").setLevel(logging.CRITICAL)
        # Next season's calendar is out long before its first race
        newest_year = date.today().year + 1
        logger.info(
            "Discovering FastF1 event schedules for %d-%d",
            FASTF1_START_YEAR,
            newest_year,
        )
        event_records = []
        session_records = []

        for year in range(FASTF1_START_YEAR, newest_year + 1):
            schedule = fastf1.get_event_schedule(year, include_testing=False)
            events, sessions = self._schedule_records(schedule, year)
            if not events:
                events = self._f1_site_events(year)
            event_records.extend(events)
            session_records.extend(sessions)
            logger.info(
                "FastF1 %d schedule: %d events, %d sessions",
                year,
                len(events),
                len(sessions),
            )
            log_progress(
                year - FASTF1_START_YEAR + 1,
                newest_year - FASTF1_START_YEAR + 1,
                label="FastF1 schedules",
            )

        if event_records:
            self._conn.execute(
                text(f"""
                    insert into {FASTF1_EVENT_TABLE} (
                        season_year, round_number, event_name, official_event_name,
                        country, location, event_date, event_format, f1_api_support
                    )
                    values (
                        :season_year, :round_number, :event_name, :official_event_name,
                        :country, :location, :event_date, :event_format, :f1_api_support
                    )
                    on conflict (season_year, round_number) do update set
                        event_name = excluded.event_name,
                        official_event_name = excluded.official_event_name,
                        country = excluded.country,
                        location = excluded.location,
                        event_date = excluded.event_date,
                        event_format = excluded.event_format,
                        f1_api_support = excluded.f1_api_support,
                        updated_at = now()
                    """),
                event_records,
            )
        if session_records:
            self._conn.execute(
                text(f"""
                    insert into {FASTF1_SESSION_TABLE} (
                        season_year, round_number, session_number, session_name,
                        session_start_local, session_start_utc, session_timezone,
                        status
                    )
                    values (
                        :season_year, :round_number, :session_number, :session_name,
                        :session_start_local, :session_start_utc, :session_timezone,
                        'pending'
                    )
                    on conflict (season_year, round_number, session_number) do update set
                        session_name = excluded.session_name,
                        session_start_local = excluded.session_start_local,
                        session_start_utc = excluded.session_start_utc,
                        session_timezone = excluded.session_timezone
                    """),
                session_records,
            )
            self._conn.execute(
                text(f"""
                update {FASTF1_SESSION_TABLE} s
                set status = case
                    when e.f1_api_support then 'pending'
                    else 'unavailable'
                end
                from {FASTF1_EVENT_TABLE} e
                where e.season_year = s.season_year
                    and e.round_number = s.round_number
                    and s.status in ('pending', 'failed', 'unavailable')
                    and (
                        (e.f1_api_support and s.status = 'unavailable')
                        or (not e.f1_api_support and s.status in ('pending', 'failed'))
                    )
                """)
            )
        self._conn.commit()
        logger.info(
            "Discovered %d FastF1 events and %d sessions",
            len(event_records),
            len(session_records),
        )
        return session_records

    @classmethod
    def _f1_site_events(cls, year: int) -> list[dict]:
        """Rounds on the F1 site's calendar, for a season FastF1 does not have yet.

        Once FastF1 publishes the season, its schedule overwrites these rows.
        """
        url = f"https://www.formula1.com/en/racing/{year}"
        try:
            response = requests.get(url, timeout=30)
            response.raise_for_status()
        except requests.RequestException as error:
            logger.warning("Could not read the %d calendar: %s", year, error)
            return []
        response.encoding = "utf-8"
        events = cls._parse_calendar(response.text, year)
        logger.info("Read %d rounds from the F1 site's %d calendar", len(events), year)
        return events

    @staticmethod
    def _parse_calendar(page: str, year: int) -> list[dict]:
        """Read the round cards: "Round 6", "Miami", official name, "30 Apr - 02 May".

        Testing has a card without a round number. The banner on top may call it
        "Round 1", but banner cards have no official name, so they are skipped.
        """
        cards = re.findall(
            rf'(<a\b[^>]*href="[^"]*/racing/{year}/[^"]*"[^>]*>)(.*?)</a>', page, re.S
        )
        events = {}
        for tag, card in cards:
            card = re.sub(r"<!--.*?-->", "", card, flags=re.S)
            parts = [html.unescape(part).strip() for part in re.split(r"<[^>]+>", card)]
            parts = [part for part in parts if part]
            round_match = (
                re.fullmatch(r"round (\d+)", parts[0].lower()) if parts else None
            )
            name_index = next(
                (i for i, part in enumerate(parts) if part.startswith("FORMULA 1 ")),
                None,
            )
            if (
                not round_match
                or name_index is None
                or "called off" in " ".join(parts).lower()
            ):
                continue
            dates = " ".join(parts[name_index + 1 :])
            last_day = re.search(r"-\s*(\d{1,2}) ([A-Za-z]{3})", dates)
            if not last_day:
                raise ValueError(f"No dates on the {year} calendar card: {parts}")
            round_number = int(round_match.group(1))
            events[round_number] = {
                "season_year": year,
                "round_number": round_number,
                "event_name": f"{parts[name_index - 1]} Grand Prix",
                "official_event_name": parts[name_index],
                "country": None,
                "location": ExtractFastF1._card_location(tag),
                "event_date": datetime.strptime(
                    f"{last_day.group(1)} {last_day.group(2)} {year} +0000",
                    "%d %b %Y %z",
                ),
                "event_format": None,
                "f1_api_support": False,
            }
        return list(events.values())

    @staticmethod
    def _card_location(tag: str) -> str | None:
        """Track location ("Silverstone") from the card's base64 click-tracking data."""
        context = re.search(r'data-f1rd-a7s-context="([^"]+)"', tag)
        if not context:
            return None
        try:
            track = json.loads(base64.b64decode(context.group(1))).get("trackName")
        except ValueError:
            return None
        return "Sakhir" if track == "Bahrain" else track

    @classmethod
    def _schedule_records(
        cls, schedule: pd.DataFrame, year: int
    ) -> tuple[list[dict], list[dict]]:
        event_records = []
        session_records = []
        for _, event in schedule.iterrows():
            round_number = int(event["RoundNumber"])
            if round_number <= 0:
                continue
            event_name = cls._string_or_none(event.get("EventName"))
            if not event_name:
                raise ValueError(
                    f"FastF1 schedule has no event name for {year} round {round_number}"
                )
            api_support = event.get("F1ApiSupport", False)
            event_records.append(
                {
                    "season_year": year,
                    "round_number": round_number,
                    "event_name": event_name,
                    "official_event_name": cls._string_or_none(
                        event.get("OfficialEventName")
                    ),
                    "country": cls._string_or_none(event.get("Country")),
                    "location": cls._string_or_none(event.get("Location")),
                    "event_date": cls._datetime_or_none(event.get("EventDate")),
                    "event_format": cls._string_or_none(event.get("EventFormat")),
                    "f1_api_support": (
                        bool(api_support) if not cls._is_missing(api_support) else False
                    ),
                }
            )
            for session_number in range(1, 6):
                session_name = cls._string_or_none(
                    event.get(f"Session{session_number}")
                )
                if not session_name:
                    continue
                local_start = event.get(f"Session{session_number}Date")
                session_records.append(
                    {
                        "season_year": year,
                        "round_number": round_number,
                        "session_number": session_number,
                        "session_name": session_name,
                        "session_start_local": cls._datetime_or_none(local_start),
                        "session_start_utc": cls._datetime_or_none(
                            event.get(f"Session{session_number}DateUtc")
                        ),
                        "session_timezone": cls._timezone_or_none(local_start),
                    }
                )
        return event_records, session_records

    @staticmethod
    def _is_missing(value: object) -> bool:
        if value is None:
            return True
        try:
            return bool(pd.isna(value))
        except (TypeError, ValueError):
            return False

    @classmethod
    def _string_or_none(cls, value: object) -> str:
        if cls._is_missing(value):
            return None
        value = str(value).strip()
        return value or None

    @classmethod
    def _datetime_or_none(cls, value: object) -> datetime:
        if cls._is_missing(value):
            return None
        timestamp = pd.Timestamp(value)
        if timestamp.tzinfo is None:
            timestamp = timestamp.tz_localize("UTC")
        return timestamp.to_pydatetime()

    @classmethod
    def _timezone_or_none(cls, value: object) -> str:
        if cls._is_missing(value):
            return None
        timestamp = pd.Timestamp(value)
        return str(timestamp.tzinfo) if timestamp.tzinfo else None

    def extract_pending_sessions(self) -> None:
        sessions = (
            self._conn.execute(
                text(f"""
                select s.season_year, s.round_number, s.session_number,
                    s.session_name, e.event_name, e.f1_api_support
                from {FASTF1_SESSION_TABLE} s
                join {FASTF1_EVENT_TABLE} e using (season_year, round_number)
                where s.status in ('pending', 'failed')
                    and e.f1_api_support
                    and (
                        coalesce(
                            s.session_start_utc,
                            s.session_start_local,
                            e.event_date
                        ) is null
                        or coalesce(
                            s.session_start_utc,
                            s.session_start_local,
                            e.event_date
                        ) <= now() - make_interval(hours => :ready_hours)
                    )
                order by s.season_year, s.round_number, s.session_number
                """),
                {"ready_hours": FASTF1_READY_HOURS},
            )
            .mappings()
            .all()
        )
        if not sessions:
            logger.info("No pending FastF1 sessions to extract")
            return

        logger.info("Extracting %d pending/failed FastF1 sessions", len(sessions))
        failures = []
        rate_limited = False
        for index, session_info in enumerate(sessions, start=1):
            try:
                self._extract_session(session_info)
            except RateLimitExceededError as error:
                self._conn.rollback()
                rate_limited = True
                logger.warning(
                    "FastF1 rate limit reached while extracting %s %s %s; "
                    "leaving this and remaining sessions pending.",
                    session_info["season_year"],
                    session_info["event_name"],
                    session_info["session_name"],
                )
                logger.debug("FastF1 rate-limit details: %s", error)
                log_progress(index, len(sessions), label="FastF1 sessions")
                break
            except Exception as error:
                self._conn.rollback()
                failures.append((session_info, error))
                logger.warning(
                    "FastF1 %s %s %s failed (%s); marked failed for retry",
                    session_info["season_year"],
                    session_info["event_name"],
                    session_info["session_name"],
                    type(error).__name__,
                )
                self._conn.execute(
                    text(f"""
                        update {FASTF1_SESSION_TABLE}
                        set status = 'failed',
                            laps_blob_name = null,
                            weather_blob_name = null,
                            messages_blob_name = null,
                            scraped_at = null
                        where season_year = :season_year
                            and round_number = :round_number
                            and session_number = :session_number
                        """),
                    {
                        "season_year": session_info["season_year"],
                        "round_number": session_info["round_number"],
                        "session_number": session_info["session_number"],
                    },
                )
                self._conn.commit()
            log_progress(index, len(sessions), label="FastF1 sessions")

        if rate_limited:
            logger.warning(
                "FastF1 rate limit reached. Remaining sessions are still pending "
                "and can be resumed on a later run."
            )
        if failures:
            logger.warning(
                "%d FastF1 session(s) failed; they will be retried", len(failures)
            )
            for session_info, error in failures:
                logger.error(
                    "FastF1 extraction failed for %s %s %s: %s",
                    session_info["season_year"],
                    session_info["event_name"],
                    session_info["session_name"],
                    error,
                )

    def _extract_session(self, session_info: RowMapping) -> None:
        session = fastf1.get_session(
            session_info["season_year"],
            session_info["event_name"],
            session_info["session_name"],
        )
        logger.info(
            "Loading FastF1 %s %s %s",
            session_info["season_year"],
            session_info["event_name"],
            session_info["session_name"],
        )
        session.load(laps=True, telemetry=False, weather=True, messages=True)

        frames = {
            data_type: self._get_loaded_frame(session, property_name)
            for data_type, property_name in (
                ("laps", "laps"),
                ("weather", "weather_data"),
                ("messages", "race_control_messages"),
            )
        }
        laps = frames["laps"]
        results = self._get_loaded_frame(session, "results")
        if not laps.empty:
            frames["laps"] = self._attach_driver_names_to_laps(laps, results)

        blob_names = {}
        for data_type, frame in frames.items():
            if not isinstance(frame, pd.DataFrame) or frame.empty:
                blob_names[f"{data_type}_blob_name"] = None
                continue
            data = frame.copy()
            data["season_year"] = session_info["season_year"]
            data["round_number"] = session_info["round_number"]
            data["event_name"] = session_info["event_name"]
            data["session_name"] = session_info["session_name"]
            blob_name = self._blob_name(session_info, data_type)
            upload_df_to_blob(data, RAW_CONTAINER, blob_name)
            blob_names[f"{data_type}_blob_name"] = blob_name

        has_data = any(blob_names.values())
        if has_data and blob_names["laps_blob_name"] is None:
            logger.warning(
                "FastF1 returned no laps for %s %s %s, only other data",
                session_info["season_year"],
                session_info["event_name"],
                session_info["session_name"],
            )
        logger.info(
            "FastF1 %s %s %s: %s",
            session_info["season_year"],
            session_info["event_name"],
            session_info["session_name"],
            ", ".join(
                f"{name}={len(frame) if isinstance(frame, pd.DataFrame) else 0} rows"
                for name, frame in frames.items()
            )
            if has_data
            else "no data (marked no_data)",
        )
        self._conn.execute(
            text(f"""
                update {FASTF1_SESSION_TABLE}
                set status = :status,
                    laps_blob_name = :laps_blob_name,
                    weather_blob_name = :weather_blob_name,
                    messages_blob_name = :messages_blob_name,
                    scraped_at = now()
                where season_year = :season_year
                    and round_number = :round_number
                    and session_number = :session_number
                """),
            {
                **session_info,
                "season_year": session_info["season_year"],
                "round_number": session_info["round_number"],
                "session_number": session_info["session_number"],
                **blob_names,
                "status": "success" if has_data else "no_data",
            },
        )
        self._conn.commit()
        del session

    @staticmethod
    def _get_loaded_frame(session: Session, property_name: str) -> pd.DataFrame:
        try:
            return getattr(session, property_name)
        except DataNotLoadedError:
            return pd.DataFrame()

    @staticmethod
    def _attach_driver_names_to_laps(
        laps: pd.DataFrame, results: pd.DataFrame
    ) -> pd.DataFrame:
        required_result_columns = {"DriverNumber", "FullName"}
        missing = required_result_columns.difference(results.columns)
        if missing:
            raise ValueError(
                f"FastF1 results are missing driver identity columns: {sorted(missing)}"
            )
        if "DriverNumber" not in laps.columns:
            raise ValueError("FastF1 laps are missing DriverNumber")

        driver_names = results[["DriverNumber", "FullName"]].copy()
        driver_names["DriverNumber"] = driver_names["DriverNumber"].astype(str)
        if driver_names["DriverNumber"].duplicated().any():
            raise ValueError("FastF1 results contain duplicate driver numbers")
        name_by_number = driver_names.set_index("DriverNumber")["FullName"]
        laps = laps.copy()
        laps["DriverNumber"] = laps["DriverNumber"].astype(str)
        laps["DriverName"] = laps["DriverNumber"].map(name_by_number)
        logger.info(
            "Attached result names to %d laps for %d drivers",
            len(laps),
            laps["DriverNumber"].nunique(),
        )
        if laps["DriverName"].isna().any():
            missing_numbers = (
                laps.loc[laps["DriverName"].isna(), "DriverNumber"]
                .drop_duplicates()
                .tolist()
            )
            raise ValueError(
                "FastF1 laps have no matching result name for driver numbers: "
                f"{missing_numbers[:10]}"
            )
        return laps

    @staticmethod
    def _blob_name(session_info: RowMapping, data_type: str) -> str:
        event_slug = re.sub(
            r"[^a-z0-9]+", "-", session_info["event_name"].lower()
        ).strip("-")
        session_slug = re.sub(
            r"[^a-z0-9]+", "-", session_info["session_name"].lower()
        ).strip("-")
        return (
            f"fastf1/{session_info['season_year']}/"
            f"{session_info['round_number']:02d}-{event_slug}/"
            f"{session_slug}_{data_type}.parquet"
        )


class ExtractJolpiDrivers:
    def extract(self) -> None:
        current_year = date.today().year
        container = get_blob_container_client(RAW_CONTAINER)
        existing_blobs = set(list_blobs(container, JOLPI_DRIVERS_SOURCE)["blob_name"])
        extracted_years = []

        logger.info(
            "Extracting Jolpi driver metadata for %d-%d", DATA_START_YEAR, current_year
        )
        years = range(DATA_START_YEAR, current_year + 1)
        for year in years:
            blob_name = self._blob_name(year)
            if year < current_year and blob_name in existing_blobs:
                cached = download_df_from_blob(RAW_CONTAINER, blob_name)
                self._validate_cached_data(cached, blob_name)
                logger.info("Using cached Jolpi driver metadata for %s", year)
                continue

            drivers = self._fetch_year(year)
            upload_df_to_blob(drivers, RAW_CONTAINER, blob_name)
            extracted_years.append(year)
            logger.info("Stored %s Jolpi drivers for %s", len(drivers), year)

        logger.info(
            "Jolpi driver metadata complete; refreshed %d season(s): %s",
            len(extracted_years),
            extracted_years,
        )

    @classmethod
    def _fetch_year(cls, year: int) -> pd.DataFrame:
        logger.info("Fetching Jolpi drivers for %d", year)
        response = requests.get(
            JOLPI_DRIVERS_URL,
            params={"year": year},
            timeout=(5, 30),
        )
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            raise ValueError(f"Jolpi returned an invalid driver response for {year}")

        metadata = payload.get("metadata")
        if not isinstance(metadata, dict):
            raise ValueError(f"Jolpi response for {year} is missing metadata")
        total_pages = metadata.get("total_pages")
        if total_pages != 1:
            raise ValueError(
                f"Jolpi returned {total_pages!r} pages for {year}; "
                "expected one page for the season driver list"
            )

        rows = []
        for driver in payload["data"]:
            if not isinstance(driver, dict):
                raise ValueError(f"Jolpi returned an invalid driver record for {year}")
            if not driver.get("id"):
                raise ValueError(f"Jolpi driver record for {year} is missing an id")

            rows.append(
                {
                    "season_year": year,
                    "source_driver_id": driver["id"],
                    "driver_code": driver.get("abbreviation"),
                    "first_name": driver.get("given_name"),
                    "last_name": driver.get("family_name"),
                    "nationality": driver.get("nationality"),
                    "country_code": driver.get("country_code"),
                    "date_of_birth": driver.get("date_of_birth"),
                }
            )

        if not rows:
            raise ValueError(f"Jolpi returned no drivers for {year}")
        drivers = pd.DataFrame(rows, columns=JOLPI_DRIVER_COLUMNS)
        dob = pd.to_datetime(drivers["date_of_birth"], errors="raise")
        drivers["date_of_birth"] = dob.dt.date.where(dob.notna(), None)
        return drivers

    @staticmethod
    def _validate_cached_data(data: pd.DataFrame, blob_name: str) -> None:
        if not isinstance(data, pd.DataFrame):
            raise TypeError(f"Cached Jolpi blob {blob_name!r} is not a DataFrame")
        missing_columns = set(JOLPI_DRIVER_COLUMNS).difference(data.columns)
        if missing_columns or data.empty:
            raise ValueError(
                f"Cached Jolpi blob {blob_name!r} is invalid "
                f"(missing columns: {sorted(missing_columns)}, empty: {data.empty})"
            )

    @staticmethod
    def _blob_name(year: int) -> str:
        return f"{JOLPI_DRIVERS_BLOB_PREFIX}/{year}.parquet"


class ExtractOpenMeteo:
    """Forecasts for the coming sessions. Each run adds rows, so older ones are kept."""

    def __init__(self, conn: Connection) -> None:
        self._conn = conn

    def extract(self) -> int:
        if self._event_without_times():
            logger.info("The next race has no session times yet: reading the calendar")
            ExtractFastF1(self._conn).discover_sessions()
        sessions = self._coming_sessions()
        forecast_at = datetime.now(UTC)
        rows = []
        for (season, round_number), group in sessions.groupby(["season_year", "round"]):
            place = group.iloc[0]
            if pd.isna(place["latitude"]) or pd.isna(place["longitude"]):
                logger.warning(
                    "No coordinates for %s round %s: no forecast", season, round_number
                )
                continue
            hours = self._fetch(place["latitude"], place["longitude"])
            for session in group.itertuples(index=False):
                forecast = self._summarize(
                    hours, session.session_start, session.session_type
                )
                if forecast:
                    rows.append(
                        {
                            "season_year": season,
                            "round": round_number,
                            "session_type": session.session_type,
                            "forecast_at": forecast_at,
                            "session_start": session.session_start,
                            **forecast,
                        }
                    )
        if rows:
            self._conn.execute(
                text(f"""
                    insert into {FORECAST_TABLE} (
                        season_year, round, session_type, forecast_at, session_start,
                        rain_probability, precipitation_mm, air_temp, wind_kmh
                    )
                    values (
                        :season_year, :round, :session_type, :forecast_at,
                        :session_start, :rain_probability, :precipitation_mm,
                        :air_temp, :wind_kmh
                    )
                """),
                rows,
            )
        self._conn.commit()
        logger.info("Stored forecasts for %d coming session(s)", len(rows))
        return len(rows)

    def _event_without_times(self) -> bool:
        return self._conn.execute(
            text(f"""
                select exists (
                    select from {FASTF1_EVENT_TABLE} e
                    where e.event_date between now() and now() + :ahead
                        and not exists (
                            select from {FASTF1_SESSION_TABLE} s
                            where s.season_year = e.season_year
                                and s.round_number = e.round_number
                                and s.session_start_utc is not null
                        )
                )
            """),
            {"ahead": timedelta(days=FORECAST_DAYS)},
        ).scalar_one()

    def _coming_sessions(self) -> pd.DataFrame:
        # An upcoming round may have no race row yet: use the circuit last raced there
        sessions = pd.read_sql(
            text(f"""
                select s.season_year, s.round_number as round, s.session_name,
                    s.session_start_utc as session_start,
                    l.latitude::float as latitude, l.longitude::float as longitude
                from {FASTF1_SESSION_TABLE} s
                join {FASTF1_EVENT_TABLE} e using (season_year, round_number)
                left join lateral (
                    select r.circuit_id
                    from formula_one.race r
                    join {FASTF1_EVENT_TABLE} p
                        on p.season_year = r.season_year and p.round_number = r.round
                    where p.location = e.location and r.circuit_id is not null
                    order by r.season_year = e.season_year and r.round = e.round_number
                        desc, r.season_year desc, r.round desc
                    limit 1
                ) last_race on true
                left join formula_one.circuit c using (circuit_id)
                left join formula_one.location l using (location_id)
                where s.session_start_utc between now() and now() + :ahead
                order by s.session_start_utc
            """),
            self._conn,
            params={"ahead": timedelta(days=FORECAST_DAYS)},
        )
        sessions["session_type"] = (
            sessions["session_name"]
            .str.lower()
            .str.replace(" ", "_")
            .replace("sprint_shootout", "sprint_qualifying")
        )
        return sessions

    @staticmethod
    def _fetch(latitude: float, longitude: float) -> pd.DataFrame:
        response = requests.get(
            OPEN_METEO_URL,
            params={
                "latitude": latitude,
                "longitude": longitude,
                "hourly": "precipitation_probability,precipitation,"
                "temperature_2m,wind_speed_10m",
                "forecast_days": FORECAST_DAYS,
                "timezone": "UTC",
            },
            timeout=(5, 30),
        )
        response.raise_for_status()
        hours = pd.DataFrame(response.json()["hourly"])
        return hours.set_index(pd.to_datetime(hours.pop("time"), utc=True))

    @staticmethod
    def _summarize(
        hours: pd.DataFrame, start: datetime, session_type: str
    ) -> dict | None:
        """The forecast over a session, or None if it doesn't reach that far."""
        end = start + timedelta(hours=2 if session_type == "race" else 1)
        during = hours[
            (hours.index > start) & (hours.index < end + timedelta(hours=1))
        ].dropna(subset=["temperature_2m"])
        if during.empty or during.index[-1] < end:
            return None
        chance = during["precipitation_probability"].max()
        return {
            "rain_probability": None if pd.isna(chance) else int(chance),
            "precipitation_mm": round(float(during["precipitation"].sum()), 2),
            "air_temp": round(float(during["temperature_2m"].mean()), 1),
            "wind_kmh": round(float(during["wind_speed_10m"].mean()), 1),
        }


class ExtractWikipedia:
    def extract(self) -> pd.DataFrame:
        logger.info("Scraping circuits from Wikipedia: %s", WIKIPEDIA_CIRCUITS_URL)
        circuits = scrape_url_table(
            urls=[WIKIPEDIA_CIRCUITS_URL],
            min_col=11,
            max_col=11,
            col_idx_map={
                "name": 0,
                "type": 2,
                "direction": 3,
                "location": 4,
                "country": 5,
                "length": 6,
                "turns": 7,
                "gp": 8,
                "seasons": 9,
                "gps_held": 10,
            },
            raise_on_error=True,
        )
        if not isinstance(circuits, pd.DataFrame) or circuits.empty:
            raise ValueError("Wikipedia returned no circuit rows")

        upload_df_to_blob(circuits, RAW_CONTAINER, WIKIPEDIA_CIRCUITS_BLOB)
        logger.info(
            "Scraped %d circuit rows from Wikipedia -> %s",
            len(circuits),
            WIKIPEDIA_CIRCUITS_BLOB,
        )
        return circuits


class ExtractPhoton:
    def extract(self, circuits: pd.DataFrame) -> pd.DataFrame:
        required_columns = {"name", "location", "country"}
        missing_columns = required_columns.difference(circuits.columns)
        if missing_columns:
            raise ValueError(
                "Circuit data is missing columns required for location lookup: "
                f"{sorted(missing_columns)}"
            )

        circuits = circuits.copy()
        circuits["cleaned_place"] = circuits["name"].apply(clean_circuit_name)
        circuits = circuits.drop_duplicates(subset=["cleaned_place"])
        existing_locations = self._load_existing_locations()
        if {"latitude", "longitude"}.issubset(existing_locations.columns):
            has_coordinates = (
                existing_locations["latitude"].notna()
                & existing_locations["longitude"].notna()
            )
            existing_locations = existing_locations.loc[has_coordinates].copy()
        else:
            existing_locations = existing_locations.iloc[0:0].copy()
        known_places = set(existing_locations["cleaned_name"].dropna())
        pending = circuits[~circuits["cleaned_place"].isin(known_places)]

        logger.info(
            "Locations: %d circuits already have coordinates, %d to look up",
            len(circuits) - len(pending),
            len(pending),
        )
        new_locations = []
        failures = {"no_coords": [], "no_elev": [], "error": []}
        for index, (_, circuit) in enumerate(pending.iterrows(), start=1):
            place = circuit["cleaned_place"]
            coordinates = CURATED_LOCATION_COORDINATES.get(place)
            if coordinates is not None:
                logger.info("Using curated coordinates for %s", place)
                result = {
                    "latitude": coordinates[0],
                    "longitude": coordinates[1],
                    "elevation": None,
                }
            else:
                lookup_name = PHOTON_LOCATION_ALIASES.get(place, place)
                result = get_location_data(
                    lookup_name,
                    circuit["location"],
                    circuit["country"],
                )
            if isinstance(result, dict):
                new_locations.append(
                    {
                        "original_name": circuit["name"],
                        "cleaned_name": place,
                        "city": circuit["location"],
                        "country": circuit["country"],
                        "latitude": result.get("latitude"),
                        "longitude": result.get("longitude"),
                        "elevation": result.get("elevation"),
                    }
                )
            elif result in failures:
                failures[result].append(place)
                logger.warning("Location lookup for %s returned %s", place, result)
            else:
                raise ValueError(
                    f"Location lookup returned an unexpected result for {place!r}: "
                    f"{result!r}"
                )
            log_progress(index, len(pending), label="Location lookups")

        new_locations_df = pd.DataFrame(new_locations)
        location_frames = [
            frame for frame in (existing_locations, new_locations_df) if not frame.empty
        ]
        locations = (
            pd.concat(location_frames, ignore_index=True)
            if location_frames
            else existing_locations
        )
        if not locations.empty:
            locations = locations.drop_duplicates(
                subset=["cleaned_name"], keep="last"
            ).reset_index(drop=True)
        upload_df_to_blob(locations, RAW_CONTAINER, PHOTON_LOCATIONS_BLOB)
        for failure, places in failures.items():
            if places:
                logger.warning(
                    "%s location lookup(s) returned %s: %s",
                    len(places),
                    failure,
                    ", ".join(places),
                )
        logger.info(
            "Stored %d new location rows (%d total) -> %s",
            len(new_locations),
            len(locations),
            PHOTON_LOCATIONS_BLOB,
        )
        return locations

    @staticmethod
    def _load_existing_locations() -> pd.DataFrame:
        try:
            locations = download_df_from_blob(RAW_CONTAINER, PHOTON_LOCATIONS_BLOB)
        except ResourceNotFoundError:
            logger.info("No existing %s blob; starting fresh", PHOTON_LOCATIONS_BLOB)
            return pd.DataFrame(
                columns=[
                    "original_name",
                    "cleaned_name",
                    "city",
                    "country",
                    "latitude",
                    "longitude",
                    "elevation",
                ]
            )
        if "cleaned_name" not in locations.columns:
            raise ValueError(
                f"Existing {PHOTON_LOCATIONS_BLOB} is missing the cleaned_name column"
            )
        return locations
