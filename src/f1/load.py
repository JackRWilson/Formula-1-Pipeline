from __future__ import annotations

import logging
import time
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field

import pandas as pd
from sqlalchemy import MetaData, Table, text, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import Connection

logger = logging.getLogger(__name__)

SCHEMA = "formula_one"
BATCH_SIZE = 1000

COLUMNS: dict[str, list[str]] = {
    "location": ["city", "country", "latitude", "longitude", "elevation_m"],
    "circuit": [
        "circuit_name",
        "circuit_type",
        "direction",
        "location_id",
        "length_km",
        "turns",
    ],
    "driver": [
        "first_name",
        "last_name",
        "driver_code",
        "nationality",
        "country_code",
        "date_of_birth",
    ],
    "race": [
        "race_id",
        "season_year",
        "round",
        "circuit_id",
        "race_name",
        "race_date",
        "source_url",
    ],
    "race_result": [
        "race_id",
        "driver_id",
        "constructor_id",
        "session_type",
        "finish_position",
        "result_status",
        "points",
        "laps_completed",
        "starting_position",
        "fastest_lap_seconds",
        "fastest_lap_number",
    ],
    "starting_grid": [
        "race_id",
        "driver_id",
        "constructor_id",
        "session_type",
        "starting_position",
    ],
    "practice_result": [
        "race_id",
        "driver_id",
        "constructor_id",
        "session_type",
        "best_lap_seconds",
        "lap_count",
        "session_position",
    ],
    "qualifying_result": [
        "race_id",
        "driver_id",
        "constructor_id",
        "session_type",
        "q1_seconds",
        "q2_seconds",
        "q3_seconds",
        "qualifying_position",
        "qualifying_laps",
        "qualifying_status",
    ],
    "pit_stop": [
        "race_id",
        "driver_id",
        "constructor_id",
        "stop_number",
        "stop_lap",
        "pit_duration_seconds",
    ],
    "weather_summary": [
        "race_id",
        "session_type",
        "air_temp",
        "humidity",
        "pressure",
        "rainfall",
        "track_temp",
        "wind_speed",
    ],
    "race_control_summary": [
        "race_id",
        "session_type",
        "blue_flag_count",
        "yellow_flag_count",
        "double_yellow_flag_count",
        "red_flag_count",
        "vsc_count",
        "vsc_laps",
        "safety_car_count",
        "safety_car_laps",
    ],
    "driver_session_tire_performance": [
        "race_id",
        "driver_id",
        "session_type",
        "tire_compound",
        "lap_count",
        "avg_pace_seconds",
        "std_pace_seconds",
        "degradation_rate",
    ],
}


def normalize_name(value: object) -> str:
    """'Nico Hülkenberg' / 'nico  hulkenberg ' -> 'nico hulkenberg'."""
    if pd.isna(value):
        return ""
    decomposed = unicodedata.normalize("NFKD", str(value))
    no_accents = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join(no_accents.casefold().split())


def resolve_fk(
    df: pd.DataFrame,
    id_table: pd.DataFrame,
    keys: list[str],
    id_column: str,
) -> pd.DataFrame:
    """Attach `id_column` to `df` by matching `keys`; raise if any row can't match."""
    id_table = id_table[[*keys, id_column]].dropna(subset=keys)
    if id_table.duplicated(keys).any():
        raise ValueError(f"Lookup for {keys} is not unique")
    merged = df.merge(id_table, on=keys, how="left", validate="many_to_one")
    missing = merged[id_column].isna()
    logger.info(
        "Resolved %s for %d of %d rows using %s",
        id_column,
        len(merged) - int(missing.sum()),
        len(merged),
        keys,
    )
    if missing.any():
        unmatched = merged.loc[missing, keys].drop_duplicates().to_dict("records")
        raise ValueError(
            f"{int(missing.sum())} rows failed to resolve {id_column} "
            f"using {keys}: {unmatched[:10]}"
        )
    return merged


def name_tokens(value: object) -> frozenset[str]:
    """Order-free set of accent-stripped, lowercase words in a name."""
    return frozenset(normalize_name(value).split())


def names_compatible(left: frozenset[str], right: frozenset[str]) -> bool:
    """True when every word of the shorter name appears in the longer one.

    {"guanyu", "zhou"}            vs {"zhou", "guanyu"}             -> True (order)
    {"kimi", "antonelli"}         vs {"andrea", "kimi", "antonelli"} -> True (extra word)
    {"nico", "hulkenberg"}        vs {"nico", "rosberg"}            -> False
    """
    return bool(left) and bool(right) and (left <= right or right <= left)


# Tables whose rows point at race_id
RACE_CHILD_TABLES = (
    "race_result",
    "starting_grid",
    "practice_result",
    "qualifying_result",
    "pit_stop",
    "weather_summary",
    "race_control_summary",
    "driver_session_tire_performance",
)


class TableWriter:
    def __init__(self, conn: Connection) -> None:
        self._conn = conn
        self._tables: dict[str, Table] = {}  # reflection cache

    def _table(self, table_name: str) -> Table:
        if table_name not in self._tables:
            self._tables[table_name] = Table(
                table_name, MetaData(), schema=SCHEMA, autoload_with=self._conn
            )
        return self._tables[table_name]

    def read(self, table_name: str, cols: list[str]) -> pd.DataFrame:
        # table/column names come from this codebase, never from user input
        sql = f"select {', '.join(cols)} from {SCHEMA}.{table_name}"
        return pd.read_sql(text(sql), self._conn)

    def delete_matching(
        self, df: pd.DataFrame, table_name: str, keys: tuple[str, ...]
    ) -> int:
        """Delete rows whose `keys` values appear in df (e.g. whole sessions)."""
        if df.empty:
            return 0
        table = self._table(table_name)
        key_values = [
            tuple(row)
            for row in df[list(keys)].drop_duplicates().itertuples(index=False)
        ]
        deleted = 0
        for offset in range(0, len(key_values), BATCH_SIZE):
            batch = key_values[offset : offset + BATCH_SIZE]
            statement = table.delete().where(
                tuple_(*(table.c[key] for key in keys)).in_(batch)
            )
            deleted += self._conn.execute(statement).rowcount
        logger.info(
            "%s: cleared %d existing rows for %d %s group(s) before reloading them",
            table_name,
            deleted,
            len(key_values),
            "/".join(keys),
        )
        return deleted

    def upsert(
        self, df: pd.DataFrame, table_name: str, conflict_cols: list[str]
    ) -> int:
        if df.empty:
            logger.warning("Nothing to upsert into %s (empty frame)", table_name)
            return 0

        duplicates = df.loc[df.duplicated(subset=conflict_cols, keep=False)]
        if (
            not duplicates.empty
            and duplicates.drop_duplicates().duplicated(subset=conflict_cols).any()
        ):
            raise ValueError(f"Conflicting rows for {table_name} key {conflict_cols}")
        before = len(df)
        df = df.drop_duplicates(subset=conflict_cols, keep="last")
        if len(df) != before:
            logger.info(
                "%s: dropped %d identical duplicate rows", table_name, before - len(df)
            )

        values = df.astype(object).where(pd.notna(df), None).to_dict(orient="records")
        table = self._table(table_name)
        update_cols = [col for col in df.columns if col not in conflict_cols]
        batches = (len(values) + BATCH_SIZE - 1) // BATCH_SIZE
        logger.info(
            "Upserting %d rows into %s on %s in %d batch(es) (%s)",
            len(values),
            table_name,
            conflict_cols,
            batches,
            "update on conflict" if update_cols else "skip on conflict",
        )

        for offset in range(0, len(values), BATCH_SIZE):
            statement = insert(table).values(values[offset : offset + BATCH_SIZE])
            if update_cols:
                statement = statement.on_conflict_do_update(
                    index_elements=conflict_cols,
                    set_={col: getattr(statement.excluded, col) for col in update_cols},
                )
            else:
                statement = statement.on_conflict_do_nothing(
                    index_elements=conflict_cols
                )
            self._conn.execute(statement)
        return len(df)


class IdResolver:
    def __init__(self, writer: TableWriter) -> None:
        self._writer = writer

    def with_race_id(self, df: pd.DataFrame) -> pd.DataFrame:
        race_ids = self._writer.read("race", ["race_id", "season_year", "round"])
        return resolve_fk(df, race_ids, ["season_year", "round"], "race_id")

    def with_published_race_id(self, df: pd.DataFrame) -> pd.DataFrame:
        """Like with_race_id, but skip (and log) rounds newer than the latest race
        row of their season: FastF1 can have a session before the F1 site does.
        Gaps inside a season still fail."""
        race_ids = self._writer.read("race", ["race_id", "season_year", "round"])
        latest = race_ids.groupby("season_year")["round"].max()
        season_latest = df["season_year"].map(latest)
        unpublished = season_latest.isna() | (df["round"] > season_latest)
        if unpublished.any():
            logger.warning(
                "Skipping %d rows for races not loaded yet: %s",
                int(unpublished.sum()),
                df.loc[unpublished, ["season_year", "round"]]
                .drop_duplicates()
                .to_dict("records"),
            )
        return resolve_fk(
            df.loc[~unpublished], race_ids, ["season_year", "round"], "race_id"
        )

    def _drivers(self) -> pd.DataFrame:
        drivers = self._writer.read(
            "driver", ["first_name", "last_name", "driver_code", "driver_id"]
        )
        drivers["name_tokens"] = (
            drivers["first_name"].fillna("") + " " + drivers["last_name"].fillna("")
        ).map(name_tokens)
        return drivers

    def _attach_driver_ids(
        self, df: pd.DataFrame, drivers: pd.DataFrame
    ) -> pd.DataFrame:
        """Add driver_id (NaN where no single driver matches); never raises."""
        pairs = (
            df[["driver_name", "driver_code"]].drop_duplicates().reset_index(drop=True)
        )
        pairs["driver_id"] = pd.array(
            [
                self._pick_driver_id(drivers, name, code)
                for name, code in zip(pairs["driver_name"], pairs["driver_code"])
            ],
            dtype="Int64",
        )
        return df.merge(
            pairs,
            on=["driver_name", "driver_code"],
            how="left",
            validate="many_to_one",
        )

    def with_driver_id(self, df: pd.DataFrame) -> pd.DataFrame:
        merged = self._attach_driver_ids(df, self._drivers())
        logger.info(
            "Resolved driver_id for %d of %d rows",
            int(merged["driver_id"].notna().sum()),
            len(merged),
        )
        unresolved = merged.loc[
            merged["driver_id"].isna(), ["driver_name", "driver_code"]
        ].drop_duplicates()
        if not unresolved.empty:
            raise ValueError(
                f"{len(unresolved)} driver(s) could not be matched to one driver row: "
                f"{unresolved.to_dict('records')[:10]}"
            )
        return merged

    def with_tire_driver_id(self, df: pd.DataFrame) -> pd.DataFrame:
        """Resolve FastF1 tire rows, whose lap codes are unreliable.

        FastF1's names come from the official session results, keyed by car number,
        and agree with the F1 site. Its lap codes do not: whole FP1 sessions carry
        another series' abbreviations (Hungary 2023: Leclerc's #16 is "BRO"), and
        some drivers have FastF1-only codes (Mick Schumacher SCH vs MSC, Arthur
        Leclerc LEL vs LEC). So:

        1. Match by name; the code only breaks ties between same-named drivers.
        2. Rows without a name (FastF1 "None None") take the driver that the same
           car number resolved to elsewhere in that race weekend, but only if that
           driver has the row's code.
        3. Practice 1 rows still unmatched are logged and skipped. Unmatched rows
           in any other session still fail the load.
        """
        drivers = self._drivers()
        pairs = (
            df[["driver_name", "driver_code"]].drop_duplicates().reset_index(drop=True)
        )
        pairs["driver_id"] = pd.array(
            [
                self._pick_driver_id_by_name(drivers, name, code)
                for name, code in zip(pairs["driver_name"], pairs["driver_code"])
            ],
            dtype="Int64",
        )
        df = df.merge(
            pairs, on=["driver_name", "driver_code"], how="left", validate="many_to_one"
        )

        known = (
            df.dropna(subset=["driver_id"])
            .groupby(["race_id", "driver_number"])["driver_id"]
            .agg(lambda ids: ids.iloc[0] if ids.nunique() == 1 else pd.NA)
            .dropna()
            .rename("number_driver_id")
            .reset_index()
        )
        df = df.merge(known, on=["race_id", "driver_number"], how="left")
        code_by_id = drivers.set_index("driver_id")["driver_code"]
        fallback = (
            df["driver_id"].isna()
            & df["driver_name"].isna()
            & df["number_driver_id"].notna()
            & (df["number_driver_id"].map(code_by_id) == df["driver_code"])
        )
        df.loc[fallback, "driver_id"] = df.loc[fallback, "number_driver_id"]
        if fallback.any():
            logger.info(
                "Matched %d unnamed tire rows by car number within the race weekend",
                int(fallback.sum()),
            )
        df = df.drop(columns="number_driver_id")

        unresolved = df["driver_id"].isna()
        skip = unresolved & df["session_type"].eq("practice_1")
        if skip.any():
            skipped = (
                df.loc[
                    skip,
                    ["race_id", "driver_number", "driver_name", "driver_code"],
                ]
                .drop_duplicates()
                .to_dict("records")
            )
            logger.warning(
                "Skipping %d practice_1 tire rows with no unique driver match: %s",
                int(skip.sum()),
                skipped,
            )
        if (unresolved & ~skip).any():
            identity = ["race_id", "session_type", "driver_name", "driver_code"]
            remaining = (
                df.loc[unresolved & ~skip, identity]
                .drop_duplicates()
                .to_dict("records")
            )
            raise ValueError(
                f"{len(remaining)} tire driver(s) could not be matched to one driver "
                f"row: {remaining[:10]}"
            )

        resolved = df.loc[~skip].copy()
        logger.info(
            "Resolved driver_id for %d tire rows (%d skipped)",
            len(resolved),
            int(skip.sum()),
        )
        resolved["driver_id"] = resolved["driver_id"].astype("int64")
        self._log_code_mismatches(resolved, code_by_id)
        self._check_number_conflicts(
            resolved, keys=["race_id", "session_type", "driver_number"]
        )
        return resolved

    @staticmethod
    def _log_code_mismatches(resolved: pd.DataFrame, code_by_id: pd.Series) -> None:
        matched_code = resolved["driver_id"].map(code_by_id)
        differs = resolved["driver_code"].notna() & (
            resolved["driver_code"] != matched_code
        )
        if not differs.any():
            return
        examples = (
            resolved.loc[
                differs, ["race_id", "session_type", "driver_name", "driver_code"]
            ]
            .assign(driver_table_code=matched_code[differs])
            .drop_duplicates()
        )
        logger.info(
            "%d tire rows (%d driver-sessions) were matched by name although "
            "FastF1's lap code differs from the driver's code; first ones: %s",
            int(differs.sum()),
            len(examples),
            examples.head(10).to_dict("records"),
        )

    @staticmethod
    def _pick_driver_id_by_name(
        drivers: pd.DataFrame, driver_name: object, driver_code: object
    ) -> int | None:
        """Name first; if several drivers share the name, break the tie by code."""
        wanted = name_tokens(driver_name)
        if not wanted:
            return None
        matches = drivers[
            drivers["name_tokens"].map(lambda other: names_compatible(wanted, other))
        ]
        if len(matches) > 1:
            matches = matches[matches["driver_code"] == driver_code]
        return matches["driver_id"].iloc[0] if len(matches) == 1 else None

    @staticmethod
    def _check_number_conflicts(
        lookup: pd.DataFrame, keys: list[str] | None = None
    ) -> None:
        keys = keys or ["race_id", "driver_number"]
        conflicts = lookup.groupby(keys)["driver_id"].nunique()
        conflicts = conflicts[conflicts > 1]
        if not conflicts.empty:
            raise ValueError(
                "Race driver numbers map to multiple drivers: "
                f"{conflicts.index.tolist()[:10]}"
            )

    @staticmethod
    def _pick_driver_id(
        drivers: pd.DataFrame, driver_name: object, driver_code: object
    ) -> int | None:
        """Code first; if the code is shared by several drivers, break the tie by name."""
        candidates = drivers[drivers["driver_code"] == driver_code]
        if candidates.empty:
            return None
        if len(candidates) == 1:
            return candidates["driver_id"].iloc[0]

        wanted = name_tokens(driver_name)
        matches = candidates[
            candidates["name_tokens"].map(lambda other: names_compatible(wanted, other))
        ]
        return matches["driver_id"].iloc[0] if len(matches) == 1 else None

    def with_people_ids(self, df: pd.DataFrame) -> pd.DataFrame:
        df = self.with_driver_id(df)
        constructor_ids = self._writer.read(
            "constructor", ["constructor_name", "constructor_id"]
        )
        return resolve_fk(df, constructor_ids, ["constructor_name"], "constructor_id")

    def race_driver_lookup(self, *people_frames: pd.DataFrame) -> pd.DataFrame:
        parts = [
            self.with_driver_id(frame)[["race_id", "driver_number", "driver_id"]]
            for frame in people_frames
            if not frame.empty
        ]
        if not parts:
            return pd.DataFrame(columns=["race_id", "driver_number", "driver_id"])

        lookup = pd.concat(parts, ignore_index=True).drop_duplicates()
        self._check_number_conflicts(lookup)
        return lookup


@dataclass
class Step:
    table: str
    conflict_cols: list[str]
    build: Callable[[], pd.DataFrame]  # produces the frame to upsert (may join ids)
    requires: tuple[str, ...] = ()  # tables that must have loaded first
    # If set, existing rows sharing these key values with the new frame are deleted
    # first, so rows that no longer exist (e.g. a driver fixed in a later run) go.
    replace_by: tuple[str, ...] = ()


@dataclass
class StepResult:
    status: str  # "loaded" | "failed" | "skipped"
    rows: int = 0
    detail: str = ""


@dataclass
class LoadReport:
    results: dict[str, StepResult] = field(default_factory=dict)

    @property
    def row_counts(self) -> dict[str, int]:
        return {t: r.rows for t, r in self.results.items() if r.status == "loaded"}

    @property
    def problems(self) -> dict[str, StepResult]:
        return {t: r for t, r in self.results.items() if r.status != "loaded"}

    def raise_if_failed(self) -> None:
        if self.problems:
            lines = [f"{t}: {r.status} ({r.detail})" for t, r in self.problems.items()]
            raise RuntimeError("Some tables did not load:\n" + "\n".join(lines))


class LoadDatabase:
    """Load dimension and fact dataframes in FK order, one table at a time."""

    def __init__(self, conn: Connection) -> None:
        self._conn = conn
        self._writer = TableWriter(conn)
        self._ids = IdResolver(self._writer)

    def load(
        self,
        *,
        season: pd.DataFrame,
        locations: pd.DataFrame,
        circuits: pd.DataFrame,
        constructors: pd.DataFrame,
        drivers: pd.DataFrame,
        races: pd.DataFrame,
        race_results: pd.DataFrame,
        starting_grids: pd.DataFrame,
        practice_results: pd.DataFrame,
        qualifying_results: pd.DataFrame,
        pit_stops: pd.DataFrame,
        weather_summary: pd.DataFrame,
        race_control_summary: pd.DataFrame,
        tire_performance: pd.DataFrame,
    ) -> LoadReport:
        ids = self._ids

        def circuit_rows() -> pd.DataFrame:
            location_ids = self._writer.read(
                "location", ["city", "country", "location_id"]
            )
            joined = resolve_fk(
                circuits.rename(
                    columns={"location_city": "city", "location_country": "country"}
                ),
                location_ids,
                ["city", "country"],
                "location_id",
            )
            return joined[COLUMNS["circuit"]]

        def race_rows() -> pd.DataFrame:
            circuit_ids = self._writer.read("circuit", ["circuit_name", "circuit_id"])
            joined = resolve_fk(races, circuit_ids, ["circuit_name"], "circuit_id")
            rows = joined[COLUMNS["race"]]
            self._rename_changed_races(rows)
            return rows

        def tire_rows() -> pd.DataFrame:
            with_race = ids.with_published_race_id(tire_performance)
            joined = ids.with_tire_driver_id(with_race)
            return joined[COLUMNS["driver_session_tire_performance"]]

        people_keys = ["race_id", "driver_id", "session_type"]
        steps = [
            Step("season", ["season_year"], lambda: season),
            Step(
                "location",
                ["city", "country"],
                lambda: locations[COLUMNS["location"]],
            ),
            Step("circuit", ["circuit_name"], circuit_rows, ("location",)),
            Step(
                "constructor",
                ["constructor_name"],
                lambda: constructors[["constructor_name"]],
            ),
            Step(
                "driver",
                ["first_name", "last_name", "driver_code"],
                lambda: drivers[COLUMNS["driver"]],
            ),
            Step("race", ["race_id"], race_rows, ("season", "circuit")),
            Step(
                "race_result",
                people_keys,
                lambda: ids.with_people_ids(race_results)[COLUMNS["race_result"]],
                ("race", "driver", "constructor"),
            ),
            Step(
                "starting_grid",
                people_keys,
                lambda: ids.with_people_ids(starting_grids)[COLUMNS["starting_grid"]],
                ("race", "driver", "constructor"),
                replace_by=("race_id", "session_type"),
            ),
            Step(
                "practice_result",
                people_keys,
                lambda: ids.with_people_ids(practice_results)[
                    COLUMNS["practice_result"]
                ],
                ("race", "driver", "constructor"),
            ),
            Step(
                "qualifying_result",
                people_keys,
                lambda: ids.with_people_ids(qualifying_results)[
                    COLUMNS["qualifying_result"]
                ],
                ("race", "driver", "constructor"),
            ),
            Step(
                "pit_stop",
                ["race_id", "driver_id", "stop_number"],
                lambda: ids.with_people_ids(pit_stops)[COLUMNS["pit_stop"]],
                ("race", "driver", "constructor"),
            ),
            Step(
                "weather_summary",
                ["race_id", "session_type"],
                lambda: ids.with_published_race_id(weather_summary)[
                    COLUMNS["weather_summary"]
                ],
                ("race",),
            ),
            Step(
                "race_control_summary",
                ["race_id", "session_type"],
                lambda: ids.with_published_race_id(race_control_summary)[
                    COLUMNS["race_control_summary"]
                ],
                ("race",),
            ),
            Step(
                "driver_session_tire_performance",
                ["race_id", "driver_id", "session_type", "tire_compound"],
                tire_rows,
                ("race", "driver"),
                replace_by=("race_id", "session_type"),
            ),
        ]

        logger.info(
            "Loading %d tables in FK order: %s",
            len(steps),
            [step.table for step in steps],
        )
        report = LoadReport()
        for step in steps:
            report.results[step.table] = self._run_step(step, report)

        loaded = report.row_counts
        logger.info(
            "Load finished: %d loaded, %d failed, %d skipped; %d rows total",
            len(loaded),
            sum(r.status == "failed" for r in report.results.values()),
            sum(r.status == "skipped" for r in report.results.values()),
            sum(loaded.values()),
        )
        for table, result in report.results.items():
            if result.status == "loaded":
                logger.info("  %-32s loaded  %8d rows", table, result.rows)
            elif result.status == "failed":
                logger.error("  %-32s FAILED  %s", table, result.detail)
            else:
                logger.warning("  %-32s skipped %s", table, result.detail)
        return report

    def _rename_changed_races(self, races: pd.DataFrame) -> None:
        """Move rounds stored under another race_id over to their new one.

        A round loaded mid-weekend is named after the FastF1 event ("Las Vegas
        Grand Prix_2026"); its published result uses the F1 site's name ("Las
        Vegas_2026"). (season_year, round) is unique, so the old row has to make way.
        """
        stored = self._writer.read("race", ["race_id", "season_year", "round"])
        changed = races.merge(
            stored, on=["season_year", "round"], suffixes=("", "_stored")
        )
        changed = changed[changed["race_id"] != changed["race_id_stored"]]
        for row in changed.itertuples(index=False):
            ids = {"old": row.race_id_stored, "new": row.race_id}
            logger.info("Renaming race %(old)s to %(new)s", ids)
            self._conn.execute(
                text(f"update {SCHEMA}.race set round = null where race_id = :old"),
                ids,
            )
            self._writer.upsert(
                races[races["race_id"] == row.race_id], "race", ["race_id"]
            )
            for table in RACE_CHILD_TABLES:
                self._conn.execute(
                    text(
                        f"update {SCHEMA}.{table} set race_id = :new "
                        "where race_id = :old"
                    ),
                    ids,
                )
            self._conn.execute(
                text(f"delete from {SCHEMA}.race where race_id = :old"), ids
            )

    def _run_step(self, step: Step, report: LoadReport) -> StepResult:
        blocked = [t for t in step.requires if report.results[t].status != "loaded"]
        if blocked:
            logger.warning("Skipping %s: needs %s", step.table, blocked)
            return StepResult("skipped", detail=f"needs {', '.join(blocked)}")

        logger.info("Loading %s...", step.table)
        start = time.perf_counter()
        try:
            with self._conn.begin_nested():
                frame = step.build()
                if step.replace_by:
                    self._writer.delete_matching(frame, step.table, step.replace_by)
                rows = self._writer.upsert(frame, step.table, step.conflict_cols)
        except Exception as exc:  # noqa: BLE001
            logger.exception("Loading %s failed", step.table)
            return StepResult("failed", detail=f"{type(exc).__name__}: {exc}")

        logger.info(
            "Loaded %s (%d rows) in %.1fs",
            step.table,
            rows,
            time.perf_counter() - start,
        )
        return StepResult("loaded", rows=rows)
