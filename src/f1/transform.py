import logging
import re
import unicodedata

import numpy as np
import pandas as pd
from rapidfuzz import fuzz, process
from sklearn.linear_model import LinearRegression
from sqlalchemy import text
from sqlalchemy.engine import Connection

from f1.helpers.blob_io import (
    get_blob,
    get_blob_container_client,
    list_blobs,
    load_blobs,
    require_columns,
)
from f1.helpers.constants import (
    BASIC_FLAGS,
    CIRCUIT_FUZZY_SCORE_CUTOFF,
    CIRCUIT_GENERIC_WORDS,
    COMPOUND_MAPPING_2018,
    CURATED_CIRCUITS_PATH,
    DATA_START_YEAR,
    F1SITE_MANIFEST_TABLE,
    FASTEST_LAP_FOLDERS,
    FASTF1_SESSION_KEYS,
    FASTF1_SOURCE,
    JOLPI_DRIVER_COLUMNS,
    JOLPI_DRIVERS_SOURCE,
    LAP_TIME_QUANTILE_CUTOFF,
    MAX_ROUNDS_BLOB,
    MIN_LAPS_FOR_DEGRADATION,
    PHOTON_LOCATIONS_BLOB,
    PIT_STOP_FOLDERS,
    PRACTICE_FOLDERS,
    QUALIFYING_FOLDERS,
    RACE_RESULT_FOLDERS,
    RAW_CONTAINER,
    SC_COLS,
    SESSION_RESULT_FOLDERS,
    SESSION_SOURCE,
    SPRINT_GRID_FOLDERS,
    SPRINT_QUALIFYING_FOLDERS,
    SPRINT_RESULT_FOLDERS,
    STARTING_GRID_FOLDERS,
    TIRE_COMPOUNDS,
    TIRE_GROUP_KEYS,
    WIKIPEDIA_CIRCUITS_BLOB,
)
from f1.helpers.constructor_mapping import constructor_mapping
from f1.helpers.lap_times import parse_lap_strings
from f1.helpers.logging_setup import log_step
from f1.helpers.text import normalize_text, normalized_key
from f1.helpers.utils import clean_circuit_name

logger = logging.getLogger(__name__)

_LOCATION_COLUMNS = [
    "city",
    "country",
    "latitude",
    "longitude",
    "elevation_m",
]

_SESSION_TYPE_ALIASES = {
    "fp1": "practice_1",
    "practice_1": "practice_1",
    "fp2": "practice_2",
    "practice_2": "practice_2",
    "fp3": "practice_3",
    "practice_3": "practice_3",
    "practice_0": "practice_1",  # Imola 2020 had one session; FastF1 calls it FP1
    "qualifying": "qualifying",
    "sprint_qualifying": "sprint_qualifying",
    "sprint_shootout": "sprint_qualifying",
    "sprint": "sprint",
    "sprint_grid": "sprint",
    "race": "race",
    "starting_grid": "race",
}


def _normalize_session_types(session_types: pd.Series) -> pd.Series:
    source = (
        session_types.astype("string")
        .str.strip()
        .str.casefold()
        .str.replace(r"[\s\-/]+", "_", regex=True)
    )
    normalized = source.map(_SESSION_TYPE_ALIASES)
    unknown = source.notna() & normalized.isna()
    if unknown.any():
        values = source.loc[unknown].unique().tolist()
        raise ValueError(f"Unrecognized session types: {values}")
    return normalized.astype("string")


class TransformSeason:
    def __init__(self, conn: Connection) -> None:
        self._conn = conn

    @log_step()
    def transform(self) -> pd.DataFrame:
        data = get_blob(MAX_ROUNDS_BLOB)
        require_columns(data, {"year", "max_rounds"}, MAX_ROUNDS_BLOB)
        return self._get_complete_bool(data)

    def _get_complete_bool(self, data: pd.DataFrame) -> pd.DataFrame:
        completed = (
            self._conn.execute(
                text(f"""
                select year,
                    count(distinct round_number) as completed_rounds,
                    max(round_number) as last_completed_round
                from {F1SITE_MANIFEST_TABLE}
                where status = 'success'
                    and blob_name is not null
                    and session_type = 'race-result'
                    and year >= :start_year
                group by year
                """),
                {"start_year": DATA_START_YEAR},
            )
            .mappings()
            .all()
        )
        completed = pd.DataFrame(
            completed,
            columns=["year", "completed_rounds", "last_completed_round"],
        )
        season_data = data.merge(completed, on="year", how="left")
        season_data["is_complete"] = (
            season_data["max_rounds"].gt(0)
            & season_data["completed_rounds"].eq(season_data["max_rounds"])
            & season_data["last_completed_round"].eq(season_data["max_rounds"])
        )
        for row in season_data.itertuples(index=False):
            logger.info(
                "Season %s: %s/%s race results scraped -> %s",
                row.year,
                0 if pd.isna(row.completed_rounds) else int(row.completed_rounds),
                row.max_rounds,
                "complete" if row.is_complete else "in progress",
            )
        return season_data[["year", "is_complete"]].rename(
            columns={"year": "season_year"}
        )


class TransformLocation:
    @log_step()
    def transform(self, circuits: pd.DataFrame = None) -> pd.DataFrame:
        data = get_blob(PHOTON_LOCATIONS_BLOB)
        require_columns(
            data,
            {
                "cleaned_name",
                "city",
                "country",
                "latitude",
                "longitude",
                "elevation",
            },
            PHOTON_LOCATIONS_BLOB,
        )
        data = data.copy()
        data["_venue_key"] = data["cleaned_name"].map(normalized_key)

        if circuits is not None:
            require_columns(circuits, {"location_source_name"}, "circuit data")
            used_venues = {
                key
                for key in circuits["location_source_name"].map(normalized_key)
                if key is not None
            }
            before = len(data)
            data = data[data["_venue_key"].isin(used_venues)]
            logger.info(
                "Kept %d of %d Photon locations used by circuits", len(data), before
            )

        data["city"] = data["city"].map(normalize_text)
        data["country"] = data["country"].map(normalize_text)
        data["latitude"] = pd.to_numeric(data["latitude"], errors="raise")
        data["longitude"] = pd.to_numeric(data["longitude"], errors="raise")
        data["elevation_m"] = pd.to_numeric(data["elevation"], errors="coerce")
        before = len(data)
        data = data.dropna(subset=["city", "country", "latitude", "longitude"])
        if len(data) != before:
            logger.warning(
                "Dropped %d locations missing city, country or coordinates",
                before - len(data),
            )
        missing_elevation = int(data["elevation_m"].isna().sum())
        if missing_elevation:
            logger.info("%d locations have no elevation", missing_elevation)

        if not data["latitude"].between(-90, 90).all():
            raise ValueError("Location latitude must be between -90 and 90")
        if not data["longitude"].between(-180, 180).all():
            raise ValueError("Location longitude must be between -180 and 180")
        data[["latitude", "longitude"]] = data[["latitude", "longitude"]].round(6)

        key_columns = ["city", "country"]
        conflicts = data.groupby(key_columns, dropna=False).agg(
            latitude_count=("latitude", "nunique"),
            longitude_count=("longitude", "nunique"),
            elevation_count=("elevation_m", "nunique"),
        )
        conflicts = conflicts[
            (conflicts["latitude_count"] > 1)
            | (conflicts["longitude_count"] > 1)
            | (conflicts["elevation_count"] > 1)
        ]
        if not conflicts.empty:
            raise ValueError(
                "Multiple coordinates found for the same city and country: "
                f"{conflicts.index.tolist()}"
            )

        return data.drop_duplicates(key_columns)[_LOCATION_COLUMNS].reset_index(
            drop=True
        )


class TransformCircuit:
    @log_step()
    def transform(self) -> pd.DataFrame:
        data = get_blob(WIKIPEDIA_CIRCUITS_BLOB)
        required_columns = {
            "name",
            "type",
            "direction",
            "location",
            "country",
            "length",
            "turns",
            "gp",
            "seasons",
        }
        require_columns(data, required_columns, WIKIPEDIA_CIRCUITS_BLOB)

        data = data.copy()
        curated = pd.read_csv(CURATED_CIRCUITS_PATH)
        require_columns(
            curated,
            required_columns | {"location_source_name"},
            str(CURATED_CIRCUITS_PATH),
        )
        logger.info(
            "Circuit sources: %d Wikipedia rows + %d curated rows from %s",
            len(data),
            len(curated),
            CURATED_CIRCUITS_PATH.name,
        )
        data = pd.concat([data, curated], ignore_index=True, sort=False)

        data["_source_name"] = data["name"].map(
            lambda name: clean_circuit_name(normalize_text(name))
        )
        data["_circuit_key"] = data["_source_name"].map(
            lambda name: name.casefold() if isinstance(name, str) and name else None
        )
        data = data.dropna(subset=["_circuit_key"])
        data = data.drop_duplicates("_circuit_key", keep="last")

        if "location_source_name" not in data:
            data["location_source_name"] = None
        data["location_source_name"] = data["location_source_name"].where(
            data["location_source_name"].notna(), data["_source_name"]
        )
        before = len(data)
        data = data[data["seasons"].map(self._has_recent_season)].copy()
        logger.info(
            "Kept %d of %d circuits used in %d or later",
            len(data),
            before,
            DATA_START_YEAR,
        )
        turns = pd.to_numeric(data["turns"], errors="coerce")
        invalid_turns = data["turns"].notna() & turns.isna()
        if invalid_turns.any():
            raise ValueError(
                "Could not parse circuit turn counts: "
                f"{data.loc[invalid_turns, 'turns'].tolist()}"
            )
        if (turns.dropna() < 0).any():
            raise ValueError("Circuit turn counts cannot be negative")

        circuit_data = pd.DataFrame(
            {
                "circuit_name": data["_source_name"],
                "circuit_type": data["type"].map(normalize_text),
                "direction": data["direction"].map(self._normalize_direction),
                "location_city": data["location"].map(normalize_text),
                "location_country": data["country"].map(normalize_text),
                "location_source_name": data["location_source_name"].map(
                    clean_circuit_name
                ),
                "length_km": data["length"].map(self._length_in_km),
                "turns": turns.astype("Int64"),
            }
        )
        circuit_data = circuit_data.drop_duplicates(
            subset=["circuit_name"], keep="last"
        )
        circuit_data = circuit_data.sort_values(
            "circuit_name", kind="stable"
        ).reset_index(drop=True)
        return circuit_data

    @staticmethod
    def _has_recent_season(seasons: object) -> bool:
        if pd.isna(seasons) or not str(seasons).strip():
            return True
        years = [int(year) for year in re.findall(r"\b(?:19|20)\d{2}\b", str(seasons))]
        return not years or max(years) >= DATA_START_YEAR

    @staticmethod
    def _length_in_km(value: object) -> float:
        if pd.isna(value):
            return None
        match = re.search(r"\d+(?:[.,]\d+)?", str(value))
        if match is None:
            raise ValueError(f"Could not parse circuit length from {value!r}")
        length = float(match.group().replace(",", "."))
        if length <= 0:
            raise ValueError(f"Circuit length must be positive, got {value!r}")
        return length

    @staticmethod
    def _normalize_direction(direction: object) -> str:
        direction = normalize_text(direction)
        if direction is None:
            return None
        normalized_directions = {
            "clockwise": "Clockwise",
            "anti-clockwise": "Anti-clockwise",
            "part clockwise and part anti-clockwise (figure of eight)": "Figure eight",
        }
        try:
            return normalized_directions[direction.casefold()]
        except KeyError as exc:
            raise ValueError(f"Unknown circuit direction: {direction!r}") from exc


class TransformConstructor:
    @log_step()
    def transform(self) -> pd.DataFrame:
        teams = self._extract_teams()
        team_aliases = {
            normalize_text(alias).casefold(): name
            for alias, name in constructor_mapping["team_name"].items()
        }
        teams["constructor_name"] = teams["constructor_name"].map(
            lambda name: team_aliases.get(name.casefold(), name)
        )
        logger.info(
            "%d raw team names collapse to %d constructors after aliasing",
            len(teams),
            teams["constructor_name"].nunique(),
        )
        return (
            teams.drop_duplicates(subset=["constructor_name"])
            .sort_values("constructor_name", kind="stable")
            .reset_index(drop=True)
        )

    @staticmethod
    def _extract_teams() -> pd.DataFrame:
        race_results = load_blobs(
            SESSION_SOURCE,
            {"team_name"},
            folders=RACE_RESULT_FOLDERS,
            transform=lambda data: data[["team_name"]],
        )
        team_names = set(
            race_results["team_name"].map(normalize_text).dropna().unique()
        )
        if not team_names:
            raise ValueError("Race-result blobs contained no constructor names")
        return pd.DataFrame({"constructor_name": sorted(team_names)})


class TransformDriver:
    def __init__(self):
        self.DRIVER_COLUMNS = [
            "source_driver_id",
            "first_name",
            "last_name",
            "driver_code",
            "nationality",
            "country_code",
            "date_of_birth",
        ]

    @log_step()
    def transform(self) -> pd.DataFrame:
        jolpi_drivers = self._extract_jolpi_drivers()
        session_pairs = self._extract_session_pairs()

        session_pairs = self._clean_session_pairs(session_pairs)
        self._check_session_name_conflicts(session_pairs)
        drivers = self._latest_jolpi_drivers(jolpi_drivers)

        logger.info(
            "Drivers: %d Jolpi drivers, %d distinct session name/code pairs",
            len(drivers),
            len(session_pairs),
        )

        sessions = self._match_by_name(drivers, session_pairs)
        by_name = int(sessions["source_driver_id"].notna().sum())
        logger.info("Matched %d session drivers to Jolpi by name", by_name)
        sessions = self._match_by_code(drivers, sessions)
        logger.info(
            "Matched %d more session drivers to Jolpi by code",
            int(sessions["source_driver_id"].notna().sum()) - by_name,
        )

        drivers = self._attach_session_codes(drivers, sessions)
        self._check_code_conflicts(drivers)

        session_only = self._session_only_drivers(sessions)
        if not session_only.empty:
            logger.info(
                "%d session-only drivers (not in Jolpi, e.g. FP1 rookies): %s",
                len(session_only),
                (session_only["first_name"] + " " + session_only["last_name"]).tolist(),
            )
        combined = self._combine(drivers, session_only)
        shared = combined[combined["driver_code"].duplicated(keep=False)]
        if not shared.empty:
            logger.info(
                "Driver codes shared by several drivers (resolved by name at load): %s",
                shared.groupby("driver_code")["last_name"].apply(list).to_dict(),
            )
        return combined

    @staticmethod
    def _name_key(series: pd.Series) -> pd.Series:
        cleaned = (
            series.astype("string")
            .map(lambda s: unicodedata.normalize("NFKD", s) if pd.notna(s) else s)
            .str.encode("ascii", errors="ignore")
            .str.decode("ascii")
            .str.casefold()
            .str.replace(r"\s+", " ", regex=True)
            .str.strip()
        )
        return cleaned.map(lambda s: " ".join(sorted(s.split())) if pd.notna(s) else s)

    @staticmethod
    def _extract_jolpi_drivers() -> pd.DataFrame:
        return load_blobs(JOLPI_DRIVERS_SOURCE, set(JOLPI_DRIVER_COLUMNS))

    @staticmethod
    def _extract_session_pairs() -> pd.DataFrame:
        return load_blobs(
            SESSION_SOURCE,
            {"driver_name", "driver_code"},
            folders=SESSION_RESULT_FOLDERS,
            transform=lambda data: data[["driver_name", "driver_code"]],
        )

    def _clean_session_pairs(self, pairs: pd.DataFrame) -> pd.DataFrame:
        pairs = pairs.copy()
        pairs["driver_code"] = pairs["driver_code"].map(normalize_text)
        pairs["driver_name"] = pairs["driver_name"].map(normalize_text)
        pairs = pairs.dropna()
        pairs["_name_key"] = self._name_key(pairs["driver_name"])
        return pairs

    @staticmethod
    def _check_session_name_conflicts(pairs: pd.DataFrame) -> None:
        codes_per_name = pairs.groupby("_name_key")["driver_code"].nunique()
        conflicts = codes_per_name[codes_per_name > 1].index.tolist()
        if conflicts:
            logger.error("Driver names with several codes: %s", conflicts)
            raise ValueError(f"Driver names with several codes: {conflicts}")

    def _latest_jolpi_drivers(self, jolpi_drivers: pd.DataFrame) -> pd.DataFrame:
        data = jolpi_drivers.copy()
        for column in ("first_name", "last_name", "driver_code"):
            data[column] = data[column].map(normalize_text)
        data = data.sort_values("season_year", kind="stable")

        drivers = data.groupby("source_driver_id", as_index=False).last()[
            self.DRIVER_COLUMNS
        ]
        drivers["_name_key"] = self._name_key(
            drivers["first_name"] + " " + drivers["last_name"]
        )
        return drivers

    @staticmethod
    def _match_by_name(
        drivers: pd.DataFrame, session_pairs: pd.DataFrame
    ) -> pd.DataFrame:
        sessions = session_pairs.drop_duplicates("_name_key").reset_index(drop=True)
        name_to_id = drivers.set_index("_name_key")["source_driver_id"]
        sessions["source_driver_id"] = sessions["_name_key"].map(name_to_id)
        return sessions

    @staticmethod
    def _match_by_code(drivers: pd.DataFrame, sessions: pd.DataFrame) -> pd.DataFrame:
        sessions = sessions.copy()
        claimed = sessions["source_driver_id"].dropna()
        free = drivers.loc[
            ~drivers["source_driver_id"].isin(claimed),
            ["source_driver_id", "driver_code", "_name_key"],
        ]
        unmatched = (
            sessions.loc[
                sessions["source_driver_id"].isna(), ["driver_code", "_name_key"]
            ]
            .rename_axis("session_idx")
            .reset_index()
        )
        candidates = free.merge(unmatched, on="driver_code", suffixes=("_j", "_s"))
        if candidates.empty:
            return sessions

        shares_word = candidates.apply(
            lambda r: bool(
                set(r["_name_key_j"].split()) & set(r["_name_key_s"].split())
            ),
            axis=1,
        )
        candidates = candidates[shares_word].drop_duplicates("session_idx", keep=False)
        sessions.loc[candidates["session_idx"], "source_driver_id"] = candidates[
            "source_driver_id"
        ].to_numpy()
        return sessions

    @staticmethod
    def _attach_session_codes(
        drivers: pd.DataFrame, sessions: pd.DataFrame
    ) -> pd.DataFrame:
        matched = (
            sessions.dropna(subset=["source_driver_id"])
            .drop_duplicates("source_driver_id")[["source_driver_id", "driver_code"]]
            .rename(columns={"driver_code": "driver_code_session"})
        )
        drivers = drivers.merge(matched, on="source_driver_id", how="left")
        drivers["driver_code"] = drivers["driver_code"].fillna(
            drivers["driver_code_session"]
        )
        return drivers

    @staticmethod
    def _check_code_conflicts(drivers: pd.DataFrame) -> None:
        clash = drivers[
            drivers["driver_code_session"].notna()
            & (drivers["driver_code"] != drivers["driver_code_session"])
        ]
        if not clash.empty:
            raise ValueError(f"Jolpi and session codes disagree:\n{clash}")

    def _session_only_drivers(self, sessions: pd.DataFrame) -> pd.DataFrame:
        only = sessions[sessions["source_driver_id"].isna()].copy()
        if only.empty:
            return only.reindex(columns=self.DRIVER_COLUMNS)

        parts = only["driver_name"].str.split(" ", n=1, expand=True)
        only["first_name"], only["last_name"] = parts[0], parts[1]
        return only.reindex(columns=self.DRIVER_COLUMNS)

    def _combine(
        self, drivers: pd.DataFrame, session_only: pd.DataFrame
    ) -> pd.DataFrame:
        out = pd.concat(
            [drivers.reindex(columns=self.DRIVER_COLUMNS), session_only],
            ignore_index=True,
        )
        out["date_of_birth"] = pd.to_datetime(out["date_of_birth"], errors="coerce")
        out = out.drop(columns=["source_driver_id"])
        return out.sort_values(["last_name", "first_name"]).reset_index(drop=True)


class TransformRace:
    @log_step()
    def transform(
        self,
        circuit_df: pd.DataFrame,
        event_schedule: pd.DataFrame | None = None,
        event_circuits: pd.DataFrame | None = None,
    ) -> pd.DataFrame:
        races_df = self._extract_races()
        races_df = self._group_race_date(races_df)
        races_df = self._clean_date(races_df)
        if event_schedule is not None:
            races_df = self._append_scheduled_races(
                races_df, event_schedule, event_circuits
            )
            races_df = self._use_site_race_ids(races_df)
        races_df = self._standardize_circuit_names(races_df, circuit_df)
        return races_df

    @staticmethod
    def _append_scheduled_races(
        races_df: pd.DataFrame,
        event_schedule: pd.DataFrame,
        event_circuits: pd.DataFrame | None,
    ) -> pd.DataFrame:
        schedule_columns = {
            "season_year",
            "round_number",
            "event_name",
            "country",
            "location",
            "event_date",
        }
        missing = schedule_columns.difference(event_schedule.columns)
        if missing:
            raise ValueError(
                f"FastF1 event schedule is missing columns: {sorted(missing)}"
            )
        key_columns = ["season_year", "round_number", "event_name"]
        if event_schedule[key_columns].isna().any().any():
            raise ValueError("FastF1 event schedule has null race identity values")
        if event_schedule.duplicated(["season_year", "round_number"]).any():
            raise ValueError("FastF1 event schedule has duplicate season/round keys")
        if event_schedule.empty:
            return races_df

        existing_keys = pd.MultiIndex.from_frame(
            races_df[["season_year", "round"]].drop_duplicates()
        )
        schedule_keys = pd.MultiIndex.from_frame(
            event_schedule[["season_year", "round_number"]]
        )
        scheduled = event_schedule.loc[~schedule_keys.isin(existing_keys)].copy()
        if scheduled.empty:
            return races_df

        if event_circuits is None:
            raise ValueError(
                "F1-site circuit names are required for scheduled race rows"
            )
        circuit_columns = {"season_year", "round_number", "circuit_name"}
        missing_circuit_columns = circuit_columns.difference(event_circuits.columns)
        if missing_circuit_columns:
            raise ValueError(
                "F1-site circuit metadata is missing columns: "
                f"{sorted(missing_circuit_columns)}"
            )

        event_circuits = event_circuits.dropna(
            subset=["season_year", "round_number", "circuit_name"]
        ).copy()
        event_circuits["circuit_name"] = (
            event_circuits["circuit_name"].astype(str).str.strip()
        )
        event_circuits = event_circuits[event_circuits["circuit_name"].ne("")]
        conflicts = event_circuits.groupby(["season_year", "round_number"])[
            "circuit_name"
        ].nunique()
        conflicts = conflicts[conflicts > 1]
        if not conflicts.empty:
            raise ValueError(
                "F1-site pages disagree on scheduled event circuit names: "
                f"{conflicts.index.tolist()[:10]}"
            )
        event_circuits = event_circuits.drop_duplicates(["season_year", "round_number"])
        scheduled = scheduled.merge(
            event_circuits,
            on=["season_year", "round_number"],
            how="left",
            validate="one_to_one",
        )
        # Races the F1 site hasn't published yet (e.g. mid-weekend) are skipped;
        # the next run adds them. Their FastF1 rows are skipped at load time too.
        missing_circuits = scheduled["circuit_name"].isna()
        if missing_circuits.any():
            missing_events = scheduled.loc[
                missing_circuits, ["season_year", "round_number", "event_name"]
            ].to_dict("records")
            logger.warning(
                "Skipping scheduled races the F1 site has no circuit name for yet: %s",
                missing_events,
            )
            scheduled = scheduled.loc[~missing_circuits]
            if scheduled.empty:
                return races_df

        scheduled_races = pd.DataFrame(
            {
                "race_id": (
                    scheduled["event_name"].astype(str).str.strip()
                    + "_"
                    + scheduled["season_year"].astype(str)
                ),
                "season_year": scheduled["season_year"],
                "round": scheduled["round_number"],
                "circuit_name": scheduled["circuit_name"],
                "city": scheduled["location"],
                "country": scheduled["country"],
                "race_name": scheduled["event_name"],
                "race_date": scheduled["event_date"],
                "source_url": None,
            }
        )
        duplicate_ids = scheduled_races.loc[
            scheduled_races["race_id"].duplicated(keep=False), "race_id"
        ].unique()
        existing_ids = scheduled_races.loc[
            scheduled_races["race_id"].isin(races_df["race_id"]), "race_id"
        ].unique()
        if len(duplicate_ids) or len(existing_ids):
            conflicts = sorted(set(duplicate_ids) | set(existing_ids))
            raise ValueError(f"Scheduled race IDs conflict with race rows: {conflicts}")
        logger.info(
            "Added %d scheduled races without results yet: %s",
            len(scheduled_races),
            scheduled_races["race_id"].tolist(),
        )
        return pd.concat([races_df, scheduled_races], ignore_index=True, sort=False)

    @staticmethod
    def _use_site_race_ids(races_df: pd.DataFrame) -> pd.DataFrame:
        """Name races without results as the F1 site does, once it has any session.

        Practice, qualifying and grid rows carry the site's race_id ("Las
        Vegas_2026"), so the race row they refer to must use it too.
        """
        scheduled = races_df.index[races_df["source_url"].isna()]
        if scheduled.empty:
            return races_df
        blobs = list_blobs(get_blob_container_client(RAW_CONTAINER), SESSION_SOURCE)
        races_df = races_df.copy()
        for index in scheduled:
            race = races_df.loc[index]
            sessions = blobs[
                (blobs["year"] == race["season_year"])
                & (blobs["round"] == race["round"])
            ]
            if sessions.empty:
                continue
            race_id = get_blob(sessions["blob_name"].iloc[0])["race_id"].iloc[0]
            races_df.loc[index, "race_id"] = race_id
            races_df.loc[index, "race_name"] = race_id.rpartition("_")[0]
        return races_df

    def _extract_races(self) -> pd.DataFrame:
        return load_blobs(
            SESSION_SOURCE,
            {"race_id", "year", "round"},
            folders=RACE_RESULT_FOLDERS,
            filters={"session": "race-result"},
            add_round=True,
        )

    def _group_race_date(self, races_df: pd.DataFrame) -> pd.DataFrame:
        return (
            races_df.groupby("race_id")[
                [
                    "year",
                    "round",
                    "circuit_name",
                    "city",
                    "race_name",
                    "date",
                    "race_url",
                ]
            ]
            .first()
            .reset_index()
        )

    def _clean_date(self, races_df: pd.DataFrame) -> pd.DataFrame:
        has_range = races_df["date"].str.contains("-", na=False)
        races_df.loc[has_range, "date"] = (
            races_df.loc[has_range, "date"].str.split("-").str[1].str.strip()
        )
        races_df["date"] = pd.to_datetime(
            races_df["date"], format="mixed", errors="coerce"
        )
        missing_dates = int(races_df["date"].isna().sum())
        if missing_dates:
            logger.warning("%d races have no parseable date", missing_dates)
        logger.info(
            "%d races with results across seasons %s-%s",
            len(races_df),
            races_df["year"].min(),
            races_df["year"].max(),
        )
        return (
            races_df.rename(
                columns={
                    "year": "season_year",
                    "date": "race_date",
                    "race_url": "source_url",
                }
            )
            .sort_values(by=["season_year", "round"])
            .reset_index(drop=True)
        )

    def _standardize_circuit_names(
        self, races_df: pd.DataFrame, circuit_df: pd.DataFrame
    ) -> pd.DataFrame:
        circuit_name_map = self._build_circuit_name_map(races_df, circuit_df)

        races_df["circuit_name"] = (
            races_df["circuit_name"]
            .map(circuit_name_map)
            .fillna(races_df["circuit_name"])
        )
        logger.info(
            "Standardized %d race circuit names to %d circuits",
            len(circuit_name_map),
            len(set(circuit_name_map.values())),
        )
        return races_df

    def _build_circuit_name_map(
        self, races_df: pd.DataFrame, circuit_df: pd.DataFrame
    ) -> dict:
        circuit_df_keyed = self._add_circuit_match_keys(circuit_df)

        raw_names = races_df["circuit_name"].dropna().unique().tolist()
        circuit_name_map = {}
        claimed_circuit_keys = set()

        # Exact match on normalized key
        self._match_circuit_names_by_exact_key(
            raw_names, circuit_df_keyed, circuit_name_map, claimed_circuit_keys
        )
        logger.info(
            "Circuit names: %d of %d matched exactly",
            len(circuit_name_map),
            len(raw_names),
        )

        # Fuzzy match, leftovers only
        unresolved_names = [n for n in raw_names if n not in circuit_name_map]
        self._match_circuit_names_by_fuzzy_key(
            unresolved_names, circuit_df_keyed, circuit_name_map, claimed_circuit_keys
        )

        # City fallback, leftovers only
        unresolved_names = [n for n in raw_names if n not in circuit_name_map]
        self._match_circuit_names_by_city(
            unresolved_names,
            races_df,
            circuit_df_keyed,
            circuit_name_map,
            claimed_circuit_keys,
        )

        for name in raw_names:
            if name not in circuit_name_map:
                logger.warning("No circuit match found for race circuit name: %r", name)

        return circuit_name_map

    def _add_circuit_match_keys(self, circuit_df: pd.DataFrame) -> pd.DataFrame:
        circuit_df_keyed = circuit_df.copy()
        circuit_df_keyed["circuit_key"] = circuit_df_keyed["circuit_name"].map(
            self._normalize_circuit_name
        )
        circuit_df_keyed["city_key"] = circuit_df_keyed["location_city"].map(
            self._normalize_city
        )

        duplicated_keys = circuit_df_keyed[
            circuit_df_keyed["circuit_key"].duplicated(keep=False)
        ]
        if not duplicated_keys.empty:
            raise ValueError(
                "Circuit names collapse to the same key; adjust CIRCUIT_GENERIC_WORDS:\n"
                f"{duplicated_keys[['circuit_name', 'circuit_key']]}"
            )
        return circuit_df_keyed

    def _match_circuit_names_by_exact_key(
        self, raw_names, circuit_df_keyed, circuit_name_map, claimed_circuit_keys
    ) -> None:
        canonical_name_by_key = dict(
            zip(circuit_df_keyed["circuit_key"], circuit_df_keyed["circuit_name"])
        )
        for raw_name in raw_names:
            circuit_key = self._normalize_circuit_name(raw_name)
            if circuit_key in canonical_name_by_key:
                circuit_name_map[raw_name] = canonical_name_by_key[circuit_key]
                claimed_circuit_keys.add(circuit_key)

    def _match_circuit_names_by_fuzzy_key(
        self, unresolved_names, circuit_df_keyed, circuit_name_map, claimed_circuit_keys
    ) -> None:
        canonical_name_by_key = dict(
            zip(circuit_df_keyed["circuit_key"], circuit_df_keyed["circuit_name"])
        )
        unclaimed_circuit_keys = set(canonical_name_by_key) - claimed_circuit_keys

        for raw_name in sorted(unresolved_names):
            if not unclaimed_circuit_keys:
                break
            best_match = process.extractOne(
                self._normalize_circuit_name(raw_name),
                list(unclaimed_circuit_keys),
                scorer=fuzz.token_set_ratio,
                score_cutoff=CIRCUIT_FUZZY_SCORE_CUTOFF,
            )
            if best_match is None:
                continue
            matched_key, score, _ = best_match
            circuit_name_map[raw_name] = canonical_name_by_key[matched_key]
            claimed_circuit_keys.add(matched_key)
            unclaimed_circuit_keys.discard(matched_key)
            logger.info(
                "Fuzzy circuit match: %r -> %r (score %.0f)",
                raw_name,
                canonical_name_by_key[matched_key],
                score,
            )

    def _match_circuit_names_by_city(
        self,
        unresolved_names,
        races_df,
        circuit_df_keyed,
        circuit_name_map,
        claimed_circuit_keys,
    ) -> None:
        if not unresolved_names:
            return

        df_unclaimed_circuits = circuit_df_keyed[
            ~circuit_df_keyed["circuit_key"].isin(claimed_circuit_keys)
        ]
        unclaimed_names_by_city_key = df_unclaimed_circuits.groupby("city_key")[
            "circuit_name"
        ].agg(list)

        city_by_raw_name = (
            races_df.dropna(subset=["circuit_name"])
            .groupby("circuit_name")["city"]
            .first()
        )

        for raw_name in unresolved_names:
            city_key = self._normalize_city(city_by_raw_name.get(raw_name))
            candidate_names = unclaimed_names_by_city_key.get(city_key, [])
            if len(candidate_names) == 1:
                circuit_name_map[raw_name] = candidate_names[0]
                claimed_circuit_keys.add(
                    self._normalize_circuit_name(candidate_names[0])
                )
                logger.info(
                    "City circuit match: %r -> %r", raw_name, candidate_names[0]
                )

    @staticmethod
    def _strip_accents(text: str) -> str:
        decomposed = unicodedata.normalize("NFKD", text)
        return "".join(ch for ch in decomposed if not unicodedata.combining(ch))

    def _normalize_circuit_name(self, name: str) -> str:
        text = self._strip_accents(name).lower()
        text = re.sub(r"[^a-z0-9]+", " ", text)
        tokens = [t for t in text.split() if t not in CIRCUIT_GENERIC_WORDS]
        return " ".join(tokens)

    @staticmethod
    def _normalize_city(city) -> str:
        if pd.isna(city):
            return ""
        return " ".join(TransformRace._strip_accents(str(city)).casefold().split())


class TransformRaceResult:
    @log_step()
    def transform(self) -> pd.DataFrame:
        results_df = self._extract_race_results()
        grid_df = self._extract_starting_grid()

        results_df, grid_df = self._consolidate_columns(results_df, grid_df)
        results_df = self._join_starting_grid(results_df, grid_df)
        results_df = self._classify_end_position(results_df)
        results_df = self._normalize_team_names(results_df)
        fastest_df = self._extract_fastest_laps(results_df)
        results_df = self._join_fastest_laps(results_df, fastest_df)

        # Scraped columns arrive as strings; blanks ("") must become NULL, not text.
        for col in ("points", "laps_completed", "starting_position"):
            results_df[col] = pd.to_numeric(
                results_df[col].replace("", np.nan), errors="raise"
            )
        for col in ("laps_completed", "starting_position"):
            results_df[col] = results_df[col].astype("Int64")

        logger.info(
            "Race results by session: %s",
            results_df["session_type"].value_counts().to_dict(),
        )
        logger.info(
            "Race results by status: %s",
            results_df["result_status"].value_counts().to_dict(),
        )
        no_grid = int(results_df["starting_position"].isna().sum())
        if no_grid:
            logger.info("%d results have no starting position (pit lane/DNS)", no_grid)
        return results_df

    def _extract_race_results(self) -> pd.DataFrame:
        race_results = load_blobs(
            SESSION_SOURCE,
            {
                "race_id",
                "year",
                "round",
                "driver_name",
                "driver_code",
                "team_name",
                "end_position",
                "points",
                "laps_completed",
            },
            folders=RACE_RESULT_FOLDERS,
            transform=lambda data: data.assign(session_type="race"),
            add_round=True,
        )
        sprint_results = load_blobs(
            SESSION_SOURCE,
            {
                "race_id",
                "year",
                "round",
                "driver_name",
                "driver_code",
                "team_name",
                "end_position",
                "points",
                "laps_completed",
            },
            folders=SPRINT_RESULT_FOLDERS,
            transform=self._normalize_sprint_results,
            add_year=True,
            add_round=True,
        )
        return pd.concat([race_results, sprint_results], ignore_index=True)

    def _extract_starting_grid(self) -> pd.DataFrame:
        return load_blobs(
            SESSION_SOURCE,
            {
                "race_id",
                "driver_name",
                "team_name",
                "start_position",
                "driver_code",
                "session_type",
            },
            folders=STARTING_GRID_FOLDERS + SPRINT_GRID_FOLDERS,
            transform=self._normalize_grid_session_type,
            add_round=True,
        )

    @staticmethod
    def _normalize_sprint_results(data: pd.DataFrame) -> pd.DataFrame:
        return data.rename(columns={"sprint_position": "end_position"}).assign(
            session_type="sprint"
        )

    @staticmethod
    def _normalize_grid_session_type(data: pd.DataFrame) -> pd.DataFrame:
        return data.assign(session_type=_normalize_session_types(data["session_type"]))

    def _extract_fastest_laps(self, results_df: pd.DataFrame) -> pd.DataFrame:
        race_fastest_laps = load_blobs(
            SESSION_SOURCE,
            {"race_id", "fastest_lap_time", "lap_number", "driver_code", "driver_name"},
            folders=FASTEST_LAP_FOLDERS,
            transform=lambda data: data.assign(session_type="race"),
        )
        race_fastest_laps["fastest_lap_seconds"] = parse_lap_strings(
            race_fastest_laps["fastest_lap_time"]
        )["seconds"]
        race_fastest_laps["fastest_lap_number"] = pd.to_numeric(
            race_fastest_laps["lap_number"]
        ).astype("Int64")
        race_fastest_laps = race_fastest_laps[
            [
                "race_id",
                "driver_code",
                "session_type",
                "fastest_lap_seconds",
                "fastest_lap_number",
            ]
        ]
        sprint_fastest_laps = self._extract_fastf1_sprint_fastest_laps(results_df)
        return pd.concat(
            [race_fastest_laps, sprint_fastest_laps], ignore_index=True
        ).drop_duplicates()

    def _extract_fastf1_sprint_fastest_laps(
        self, results_df: pd.DataFrame
    ) -> pd.DataFrame:
        laps = load_blobs(
            FASTF1_SOURCE,
            {
                "Driver",
                "LapTime",
                "LapNumber",
                "TrackStatus",
                "PitOutTime",
                "PitInTime",
                "IsAccurate",
                "season_year",
                "round_number",
                "session_name",
            },
            filters={"kind": "laps", "session": "sprint"},
        )
        laps = laps.loc[
            laps["session_name"].astype("string").str.casefold().eq("sprint")
        ].copy()
        laps["fastest_lap_seconds"] = pd.to_timedelta(
            laps["LapTime"], errors="coerce"
        ).dt.total_seconds()
        valid_laps = (
            laps["fastest_lap_seconds"].notna()
            & laps["LapNumber"].notna()
            & laps["Driver"].notna()
            & laps["TrackStatus"].astype("string").eq("1")
            & laps["PitOutTime"].isna()
            & laps["PitInTime"].isna()
            & laps["IsAccurate"].fillna(False).astype(bool)
        )
        if "Deleted" in laps.columns:
            valid_laps &= ~laps["Deleted"].fillna(False).astype(bool)
        laps = laps.loc[valid_laps].copy()
        if laps.empty:
            return pd.DataFrame(
                columns=[
                    "race_id",
                    "driver_code",
                    "session_type",
                    "fastest_lap_seconds",
                    "fastest_lap_number",
                ]
            )

        race_ids = results_df[["race_id", "season_year", "round"]].drop_duplicates()
        if race_ids.duplicated(["season_year", "round"]).any():
            raise ValueError("Multiple race IDs found for the same season and round")
        laps = laps.merge(
            race_ids,
            left_on=["season_year", "round_number"],
            right_on=["season_year", "round"],
            how="left",
            validate="many_to_one",
        )
        unmapped = laps["race_id"].isna()
        if unmapped.any():
            event_keys = (
                laps.loc[unmapped, ["season_year", "round_number"]]
                .drop_duplicates()
                .to_dict("records")
            )
            raise ValueError(
                f"Could not map FastF1 sprint laps to race IDs: {event_keys}"
            )

        fastest = (
            laps.sort_values("fastest_lap_seconds", kind="stable")
            .drop_duplicates(["race_id", "Driver"])
            .rename(
                columns={
                    "Driver": "driver_code",
                    "LapNumber": "fastest_lap_number",
                }
            )
        )
        fastest["fastest_lap_number"] = pd.to_numeric(
            fastest["fastest_lap_number"]
        ).astype("Int64")
        fastest["session_type"] = "sprint"
        return fastest[
            [
                "race_id",
                "driver_code",
                "session_type",
                "fastest_lap_seconds",
                "fastest_lap_number",
            ]
        ]

    def _consolidate_columns(
        self, results_df: pd.DataFrame, grid_df: pd.DataFrame
    ) -> pd.DataFrame:
        results_df = results_df[
            [
                "race_id",
                "year",
                "round",
                "driver_name",
                "driver_code",
                "team_name",
                "end_position",
                "points",
                "laps_completed",
                "session_type",
            ]
        ]
        results_df = results_df.rename(
            columns={
                "year": "season_year",
                "end_position": "finish_position",
                "team_name": "constructor_name",
            }
        )

        grid_df = grid_df.rename(
            columns={
                "team_name": "constructor_name",
                "start_position": "starting_position",
            }
        )

        return results_df, grid_df

    def _join_starting_grid(
        self, results_df: pd.DataFrame, grid_df: pd.DataFrame
    ) -> pd.DataFrame:
        return results_df.merge(
            grid_df,
            on=[
                "race_id",
                "round",
                "driver_name",
                "driver_code",
                "constructor_name",
                "session_type",
            ],
            how="left",
        )

    @staticmethod
    def _classify_end_position(results_df: pd.DataFrame) -> pd.DataFrame:
        df = results_df.copy()
        raw = df["finish_position"].astype("string").str.strip().str.upper()
        numeric = pd.to_numeric(raw, errors="coerce")

        status = pd.Series("DNF", index=df.index, dtype="string")
        status.loc[raw.isin(["NC", "DQ"])] = raw
        status.loc[numeric.notna()] = "CLAS"

        df["finish_position"] = numeric.astype("Int64")
        df["result_status"] = status
        return df

    def _normalize_team_names(self, result_df: pd.DataFrame) -> pd.DataFrame:
        team_aliases = {
            normalize_text(alias).casefold(): name
            for alias, name in constructor_mapping["team_name"].items()
        }
        result_df["constructor_name"] = result_df["constructor_name"].map(
            lambda name: team_aliases.get(name.casefold(), name)
        )
        return result_df

    def _join_fastest_laps(
        self, results_df: pd.DataFrame, fastest_df: pd.DataFrame
    ) -> pd.DataFrame:
        return results_df.merge(
            fastest_df,
            on=["race_id", "driver_code", "session_type"],
            how="left",
            validate="one_to_one",
        )


class TransformStartingGrid(TransformRaceResult):
    """The published grids, including those of races that have not been run yet."""

    @log_step()
    def transform(self) -> pd.DataFrame:
        grid_df = self._extract_starting_grid().rename(
            columns={
                "team_name": "constructor_name",
                "start_position": "starting_position",
            }
        )
        grid_df = self._normalize_team_names(grid_df)
        grid_df["starting_position"] = pd.to_numeric(
            grid_df["starting_position"].replace("", np.nan), errors="raise"
        ).astype("Int64")
        return grid_df.dropna(subset=["starting_position"])


class TransformPracticeResult:
    @log_step()
    def transform(self) -> pd.DataFrame:
        practice_df = self._extract_practice_results()
        practice_df = self._best_practice_laps(practice_df)
        practice_df = self._rename_columns(practice_df)
        practice_df = self._normalize_team_names(practice_df)
        return practice_df

    def _extract_practice_results(self) -> pd.DataFrame:
        return load_blobs(
            SESSION_SOURCE,
            {
                "race_id",
                "driver_name",
                "team_name",
                "session_type",
                "lap_time",
                "lap_count",
                "position",
                "round",
                "driver_code",
            },
            folders=PRACTICE_FOLDERS,
            filters={"session": "practice"},
            add_round=True,
        )

    @staticmethod
    def _best_practice_laps(practice_df: pd.DataFrame) -> pd.DataFrame:
        df = practice_df.copy()
        parsed = parse_lap_strings(df["lap_time"])
        keys = ["race_id", "session_type"]

        absolute = parsed["seconds"].where(~parsed["is_gap"])
        base = absolute.groupby([df[k] for k in keys]).transform("min")
        df["lap_seconds"] = (
            parsed["seconds"]
            .where(~parsed["is_gap"], base + parsed["seconds"])
            .round(3)
        )

        base_counts = absolute.notna().groupby([df[k] for k in keys]).sum()
        bad = base_counts[base_counts != 1]
        if not bad.empty:
            raise ValueError(f"Sessions without exactly one base time:\n{bad}")

        df["session_type"] = _normalize_session_types(df["session_type"])
        no_time = int(df["lap_seconds"].isna().sum())
        if no_time:
            logger.info("%d practice entries have no lap time", no_time)
        logger.info(
            "Practice results by session: %s",
            df["session_type"].value_counts().to_dict(),
        )
        df = df.rename(columns={"lap_seconds": "best_lap_seconds"})
        return df.drop(columns=["lap_time", "round"])

    def _rename_columns(self, practice_df: pd.DataFrame) -> pd.DataFrame:
        df = practice_df.rename(
            columns={"team_name": "constructor_name", "position": "session_position"}
        )
        return df

    def _normalize_team_names(self, practice_df: pd.DataFrame) -> pd.DataFrame:
        team_aliases = {
            normalize_text(alias).casefold(): name
            for alias, name in constructor_mapping["team_name"].items()
        }
        practice_df["constructor_name"] = practice_df["constructor_name"].map(
            lambda name: team_aliases.get(name.casefold(), name)
        )
        return practice_df


class TransformQualResult:
    @log_step()
    def transform(self) -> pd.DataFrame:
        qual_df = self._extract_qual_results()
        qual_df = self._convert_time_to_seconds(qual_df)
        qual_df = self._normalize_team_names(qual_df)
        return qual_df

    def add_absent_drivers(
        self,
        qual_df: pd.DataFrame,
        starting_grids: pd.DataFrame,
        race_results: pd.DataFrame,
    ) -> pd.DataFrame:
        """Add drivers who raced but are missing from the F1 site's qualifying page.

        The site leaves out drivers without a classified time. FastF1's laps tell
        who drove anyway (NC) and who never left the garage (DNS).
        """
        columns = [
            "race_id",
            "round",
            "session_type",
            "driver_name",
            "driver_code",
            "constructor_name",
        ]
        entrants = pd.concat(
            [frame[columns] for frame in (starting_grids, race_results)]
        )
        entrants["session_type"] = entrants["session_type"].map(
            {"race": "qualifying", "sprint": "sprint_qualifying"}
        )
        entrants = entrants.drop_duplicates(["race_id", "session_type", "driver_code"])
        known = pd.MultiIndex.from_frame(
            qual_df[["race_id", "session_type", "driver_code"]]
        )
        held = known.droplevel("driver_code").unique()
        absent = entrants[
            pd.MultiIndex.from_frame(entrants[["race_id", "session_type"]]).isin(held)
            & ~pd.MultiIndex.from_frame(
                entrants[["race_id", "session_type", "driver_code"]]
            ).isin(known)
        ].copy()
        if absent.empty:
            return qual_df

        laps = [self._count_fastf1_laps(row) for row in absent.itertuples(index=False)]
        absent["qualifying_laps"] = pd.array(laps, dtype="Int64")
        absent["qualifying_status"] = np.where(
            absent["qualifying_laps"].fillna(0) > 0, "NC", "DNS"
        )
        logger.info(
            "Added %d drivers missing from qualifying: %s",
            len(absent),
            (absent["race_id"] + " " + absent["driver_code"]).tolist(),
        )
        return pd.concat([qual_df, absent.drop(columns="round")], ignore_index=True)

    @staticmethod
    def _count_fastf1_laps(entrant) -> int | None:
        """Laps the driver started in this session, or None without FastF1 data."""
        blobs = list_blobs(get_blob_container_client(RAW_CONTAINER), FASTF1_SOURCE)
        sessions = {
            "qualifying": ["qualifying"],
            "sprint_qualifying": ["sprint-qualifying", "sprint-shootout"],
        }[entrant.session_type]
        blobs = blobs[
            (blobs["year"] == int(entrant.race_id.rpartition("_")[2]))
            & (blobs["round"] == entrant.round)
            & blobs["session"].isin(sessions)
            & (blobs["kind"] == "laps")
        ]
        if blobs.empty:
            return None
        laps = get_blob(blobs["blob_name"].iloc[0])
        # FastF1 has its own codes for some drivers, so the name counts too
        names = laps["DriverName"].map(normalized_key)
        return int(
            (
                laps["Driver"].eq(entrant.driver_code)
                | names.eq(normalized_key(entrant.driver_name))
            ).sum()
        )

    def _extract_qual_results(self) -> pd.DataFrame:
        df = load_blobs(
            SESSION_SOURCE,
            {
                "race_id",
                "driver_name",
                "team_name",
                "q1_time",
                "q2_time",
                "q3_time",
                "qual_position",
                "qual_laps",
                "driver_code",
                "session_type",
            },
            folders=QUALIFYING_FOLDERS + SPRINT_QUALIFYING_FOLDERS,
        )
        df = df.rename(
            columns={
                "team_name": "constructor_name",
                "q1_time": "q1_seconds",
                "q2_time": "q2_seconds",
                "q3_time": "q3_seconds",
                "qual_position": "qualifying_position",
                "qual_laps": "qualifying_laps",
            }
        )
        df["session_type"] = _normalize_session_types(df["session_type"])
        return df

    def _convert_time_to_seconds(self, qual_df: pd.DataFrame) -> pd.DataFrame:
        df = qual_df.copy()
        q_cols = ["q1_seconds", "q2_seconds", "q3_seconds"]

        for col in q_cols:
            parsed = parse_lap_strings(df[col].replace("", np.nan))
            df[col] = parsed["seconds"].round(3)

        raw = df["qualifying_position"].astype("string").str.strip().str.upper()
        position = pd.to_numeric(raw, errors="coerce")
        status = raw.where(position.isna())
        status = status.mask(position.notna(), "CLAS")
        df["qualifying_position"] = position.astype("Int64")
        df["qualifying_status"] = status
        logger.info(
            "Qualifying results by status: %s",
            df["qualifying_status"].value_counts(dropna=False).to_dict(),
        )
        df["qualifying_laps"] = pd.to_numeric(
            df["qualifying_laps"].replace("", np.nan), errors="raise"
        ).astype("Int64")
        return df

    def _normalize_team_names(self, qual_df: pd.DataFrame) -> pd.DataFrame:
        team_aliases = {
            normalize_text(alias).casefold(): name
            for alias, name in constructor_mapping["team_name"].items()
        }
        qual_df["constructor_name"] = qual_df["constructor_name"].map(
            lambda name: team_aliases.get(name.casefold(), name)
        )
        return qual_df


class TransformPitStops:
    @log_step()
    def transform(self) -> pd.DataFrame:
        pits_df = self._extract_pits()
        pits_df = self._normalize_team_names(pits_df)
        return pits_df

    def _extract_pits(self) -> pd.DataFrame:
        df = load_blobs(
            SESSION_SOURCE,
            {
                "race_id",
                "driver_name",
                "team_name",
                "stop_number",
                "stop_lap",
                "pits_time",
                "driver_code",
            },
            folders=PIT_STOP_FOLDERS,
            filters={"session": "pit-stop-summary"},
        )
        df = df.rename(
            columns={
                "team_name": "constructor_name",
                "pits_time": "pit_duration_seconds",
            }
        )
        # Red-flag stops are reported as "M:SS.mmm" (e.g. "24:16.349").
        durations = df["pit_duration_seconds"].replace("", np.nan)
        parsed = parse_lap_strings(durations)["seconds"].round(3)
        unparsed = durations.notna() & parsed.isna()
        if unparsed.any():
            raise ValueError(
                "Unrecognized pit durations: "
                f"{durations[unparsed].unique().tolist()[:10]}"
            )
        long_stops = int((parsed >= 60).sum())
        if long_stops:
            logger.info(
                "%d pit stops are 60s or longer (red-flag stoppages)", long_stops
            )
        df["pit_duration_seconds"] = parsed
        for col in ("stop_number", "stop_lap"):
            df[col] = pd.to_numeric(df[col].replace("", np.nan), errors="raise").astype(
                "Int64"
            )
        return df

    def _normalize_team_names(self, pits_df: pd.DataFrame) -> pd.DataFrame:
        team_aliases = {
            normalize_text(alias).casefold(): name
            for alias, name in constructor_mapping["team_name"].items()
        }
        pits_df["constructor_name"] = pits_df["constructor_name"].map(
            lambda name: team_aliases.get(name.casefold(), name)
        )
        return pits_df


class TransformWeatherSummary:
    @log_step()
    def transform(self) -> pd.DataFrame:
        return self._extract_weather()

    def _extract_weather(self) -> pd.DataFrame:
        df = load_blobs(
            FASTF1_SOURCE,
            {
                "AirTemp",
                "Humidity",
                "Pressure",
                "Rainfall",
                "TrackTemp",
                "WindSpeed",
                "season_year",
                "round_number",
                "session_name",
            },
            filters={"kind": "weather"},
        )
        df = df.rename(
            columns={
                "AirTemp": "air_temp",
                "Humidity": "humidity",
                "Pressure": "pressure",
                "Rainfall": "rainfall",
                "TrackTemp": "track_temp",
                "WindSpeed": "wind_speed",
                "round_number": "round",
                "session_name": "session_type",
            },
        ).drop(columns=["Time", "race_id", "event_name"], errors="ignore")
        df["session_type"] = _normalize_session_types(df["session_type"])
        weather_columns = [
            "air_temp",
            "humidity",
            "pressure",
            "track_temp",
            "wind_speed",
        ]
        for column in weather_columns:
            df[column] = pd.to_numeric(df[column], errors="coerce")
        rainfall = df["rainfall"]
        if not pd.api.types.is_bool_dtype(rainfall.dtype):
            rainfall = (
                rainfall.astype("string")
                .str.strip()
                .str.casefold()
                .map({"true": True, "false": False, "1": True, "0": False})
            )
        invalid_rainfall = df["rainfall"].notna() & rainfall.isna()
        if invalid_rainfall.any():
            invalid_values = df.loc[invalid_rainfall, "rainfall"].unique().tolist()
            raise ValueError(f"Unrecognized rainfall values: {invalid_values}")
        df["rainfall"] = rainfall.fillna(False).astype(bool)
        logger.info(
            "Summarizing %d weather samples (%d with rain)",
            len(df),
            int(df["rainfall"].sum()),
        )
        return df.groupby(["season_year", "round", "session_type"], as_index=False).agg(
            air_temp=("air_temp", "mean"),
            humidity=("humidity", "mean"),
            pressure=("pressure", "mean"),
            rainfall=("rainfall", "any"),
            track_temp=("track_temp", "mean"),
            wind_speed=("wind_speed", "mean"),
        )


class TransformRaceControlSummary:
    @log_step()
    def transform(self) -> pd.DataFrame:
        df = self._extract_messages()
        df = df.assign(flag_norm=self._normalize_flags(df["Flag"]))
        logger.info(
            "Race control: %d messages, flags %s",
            len(df),
            df["flag_norm"].value_counts().to_dict(),
        )

        flag_count_df = self._count_flags(df)
        race_end_lap = self._find_end_lap(df)
        sc_count_df = self._get_safety_car_summary(df, race_end_lap)

        race_control_df = self._agg_columns(flag_count_df, sc_count_df)
        return race_control_df

    def _extract_messages(self) -> pd.DataFrame:
        df = load_blobs(
            FASTF1_SOURCE,
            {
                "Time",
                "Category",
                "Message",
                "Status",
                "Flag",
                "Lap",
                "season_year",
                "round_number",
                "session_name",
            },
            filters={"kind": "messages"},
        )
        df["session_name"] = _normalize_session_types(df["session_name"])
        return df

    @staticmethod
    def _normalize_flags(flags: pd.Series) -> pd.Series:
        return (
            flags.astype("string")
            .fillna("none")
            .str.lower()
            .str.strip()
            .str.replace("_", " ", regex=False)
        )

    @staticmethod
    def _count_flags(df: pd.DataFrame) -> pd.DataFrame:
        flag_cols = [f.lower().strip().replace("_", " ") for f in BASIC_FLAGS]
        counts = pd.crosstab(
            [df[k] for k in FASTF1_SESSION_KEYS],
            df["flag_norm"],
        ).reindex(columns=flag_cols, fill_value=0)
        counts.columns = [f"{c.replace(' ', '_')}_flag_count" for c in counts.columns]
        return counts

    @staticmethod
    def _find_end_lap(df: pd.DataFrame) -> pd.Series:
        is_chq = df["flag_norm"].isin(["chequered", "checkered"])
        g = df.assign(chq_lap=df["Lap"].where(is_chq)).groupby(
            ["season_year", "round_number", "session_name"]
        )
        total_laps = g["Lap"].max()
        race_end_lap = g["chq_lap"].max().fillna(total_laps)
        return race_end_lap

    def _get_safety_car_summary(
        self, df: pd.DataFrame, race_end_lap: pd.Series
    ) -> pd.DataFrame:
        sc = (
            df[df["Category"] == "SafetyCar"]
            .sort_values(["Lap", "Time"], kind="stable")
            .assign(
                kind=lambda d: np.where(
                    d["Message"].str.contains("VIRTUAL", case=False, na=False),
                    "vsc",
                    "sc",
                )
            )
        )
        results = {
            key: self._walk_sc_session(grp, race_end_lap[key])
            for key, grp in sc.groupby(FASTF1_SESSION_KEYS)
        }
        return pd.DataFrame(
            list(results.values()),
            columns=SC_COLS,
            index=pd.MultiIndex.from_tuples(list(results), names=FASTF1_SESSION_KEYS),
        )

    @staticmethod
    def _walk_sc_session(grp: pd.DataFrame, end_lap: int) -> list:
        deployments = {"sc": 0, "vsc": 0}
        laps = {"sc": 0, "vsc": 0}
        open_kind, open_lap = None, None

        for k, status, lap in zip(grp["kind"], grp["Status"], grp["Lap"]):
            if status == "DEPLOYED":
                deployments[k] += 1
                if open_kind is not None:
                    laps[open_kind] += lap - open_lap
                open_kind, open_lap = k, lap
            elif status in ("IN THIS LAP", "ENDING") and k == open_kind:
                laps[k] += lap - open_lap + 1
                open_kind = None

        if open_kind is not None:
            laps[open_kind] += end_lap - open_lap + 1

        return [deployments["sc"], deployments["vsc"], laps["sc"], laps["vsc"]]

    @staticmethod
    def _agg_columns(
        flag_count_df: pd.DataFrame, sc_count_df: pd.DataFrame
    ) -> pd.DataFrame:
        df = flag_count_df.join(sc_count_df)
        df[SC_COLS] = df[SC_COLS].fillna(0).astype(int)
        df = df.reset_index().rename(
            columns={"round_number": "round", "session_name": "session_type"}
        )
        return df


class TransformDriverSessionTirePerformance:
    @log_step()
    def transform(self) -> pd.DataFrame:
        df = self._extract_laps()
        total_laps = len(df)
        df = self._filter_clean_laps(df)
        logger.info(
            "Tire laps: kept %d of %d clean laps (green flag, no pit in/out, accurate)",
            len(df),
            total_laps,
        )
        unnamed = int(df["driver_name"].isna().sum())
        if unnamed:
            logger.warning(
                "%d tire laps have no driver name (FastF1 'None None'); "
                "load matches them by car number",
                unnamed,
            )
        before = len(df)
        df = self._normalize_compounds(df)
        if len(df) != before:
            logger.info("Dropped %d laps on unknown/test compounds", before - len(df))
        before = len(df)
        df = self._drop_slow_outliers(df)
        logger.info(
            "Dropped %d slow outlier laps (above the %.0fth percentile)",
            before - len(df),
            LAP_TIME_QUANTILE_CUTOFF * 100,
        )

        tire_performance_df = self._agg_tire_stats(df)
        return tire_performance_df

    def _extract_laps(self) -> pd.DataFrame:
        df = load_blobs(
            FASTF1_SOURCE,
            {
                "Driver",
                "DriverNumber",
                "DriverName",
                "LapTime",
                "LapNumber",
                "Compound",
                "TrackStatus",
                "PitOutTime",
                "PitInTime",
                "IsAccurate",
                "season_year",
                "round_number",
                "session_name",
            },
            filters={"kind": "laps"},
        )
        missing_identity = df[["DriverNumber", "DriverName"]].isna().any(axis=1)
        if missing_identity.any():
            raise ValueError(
                "FastF1 lap blobs are missing driver identity data; re-extract "
                "the affected sessions"
            )
        df["session_name"] = _normalize_session_types(df["session_name"])
        return df

    @staticmethod
    def _filter_clean_laps(df: pd.DataFrame) -> pd.DataFrame:
        df = df.assign(
            lap_time_seconds=pd.to_timedelta(df["LapTime"]).dt.total_seconds(),
            driver_code=df["Driver"],
            driver_number=df["DriverNumber"].astype(str),
            # FastF1 sometimes builds FullName from missing parts ("None None").
            driver_name=df["DriverName"].mask(
                df["DriverName"]
                .astype("string")
                .str.fullmatch(r"\s*((none|nan)\s*)*", case=False)
                .fillna(True)
            ),
        )
        clean_lap_mask = (
            (df["TrackStatus"] == "1")  # No flags
            & df["PitOutTime"].isna()  # Not an out lap
            & df["PitInTime"].isna()  # Not an in lap
            & df["IsAccurate"].fillna(False).astype(bool)  # Full, accurate lap
            & df["lap_time_seconds"].notna()
        )
        return df.loc[clean_lap_mask]

    @staticmethod
    def _normalize_compounds(df: pd.DataFrame) -> pd.DataFrame:
        compound = df["Compound"].astype(str).str.upper().str.strip()
        remapped_2018 = compound.map(COMPOUND_MAPPING_2018).fillna(compound)
        return df.assign(
            tire_compound=compound.where(df["season_year"] != 2018, remapped_2018)
        ).loc[lambda d: d["tire_compound"].isin(TIRE_COMPOUNDS)]

    @staticmethod
    def _drop_slow_outliers(df: pd.DataFrame) -> pd.DataFrame:
        cutoff = df.groupby([*FASTF1_SESSION_KEYS, "tire_compound"])[
            "lap_time_seconds"
        ].transform(lambda s: s.quantile(LAP_TIME_QUANTILE_CUTOFF))
        return df.loc[df["lap_time_seconds"] <= cutoff]

    def _agg_tire_stats(self, df: pd.DataFrame) -> pd.DataFrame:
        # dropna=False keeps laps whose driver_name is missing; load resolves them.
        grouped = df.groupby(TIRE_GROUP_KEYS, dropna=False)

        stats = grouped.agg(
            lap_count=("lap_time_seconds", "size"),
            avg_pace_seconds=("lap_time_seconds", "mean"),
            std_pace_seconds=("lap_time_seconds", lambda s: s.std(ddof=0)),
        )
        degradation_rate = grouped[["lap_time_seconds", "LapNumber"]].apply(
            lambda g: self._get_degradation_rate(
                g["lap_time_seconds"].to_numpy(dtype=float),
                g["LapNumber"].to_numpy(dtype=float),
            )
        )
        tire_df = stats.assign(degradation_rate=degradation_rate).reset_index()
        tire_df = tire_df.rename(
            columns={"round_number": "round", "session_name": "session_type"}
        ).reset_index(drop=True)
        return tire_df

    @staticmethod
    def _get_degradation_rate(lap_times: np.ndarray, lap_numbers: np.ndarray) -> float:
        valid_mask = ~np.isnan(lap_times)
        clean_lap_times = lap_times[valid_mask]
        clean_lap_numbers = lap_numbers[valid_mask]

        if len(clean_lap_times) < MIN_LAPS_FOR_DEGRADATION:
            return np.nan
        model = LinearRegression().fit(
            clean_lap_numbers.reshape(-1, 1), clean_lap_times
        )
        return float(model.coef_[0])
