"""Keep the drivers signed for the next season, from the entry list on Wikipedia.

Wikipedia adds drivers as teams announce them, long before the other sources list the
season. Only the season after the last finished one is read, and only until its first
race: from then on the results say who drives where.
"""

import logging
import re

import pandas as pd
import requests
from sqlalchemy import text
from sqlalchemy.engine import Connection

from f1.helpers.constants import LINEUP_TABLE, WIKIPEDIA_API_URL
from f1.load import name_tokens, names_compatible

logger = logging.getLogger(__name__)

DRIVERS_CELL = 5  # entrant, constructor, chassis, power unit, numbers, drivers
NOTE = re.compile(r"\{\{(?:efn|refn|#tag)(?:[^{}]|\{\{[^{}]*\}\})*\}\}", re.I)
REFERENCE = re.compile(r"<ref[^>]*/>|<ref.*?</ref>|<!--.*?-->", re.S)
FLAG = re.compile(r"\{\{flag[^{}]*\}\}", re.I)
LINK = re.compile(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]")
UNKNOWN = re.compile(r"^(tb[acd]|to be .*|vacant|–|—|-)?$", re.I)


def update_lineup(conn: Connection) -> bool:
    """Store the next season's line-up. True if it changed; the caller commits."""
    season = _season_to_read(conn)
    if season is None:
        logger.info("The next season has started: its line-up is no longer updated")
        return False
    page = _fetch(season)
    if page is None:
        logger.info("Wikipedia has no page for the %d season yet", season)
        return False

    teams = dict(
        conn.execute(
            text("select constructor_name, constructor_id from formula_one.constructor")
        ).all()
    )
    drivers = pd.read_sql(
        text("select driver_id, first_name, last_name from formula_one.driver"), conn
    )
    lineup = {
        (name, teams[team], find_driver(name, drivers))
        for name, team in parse_entries(page, list(teams))
    }
    stored = {
        tuple(row)
        for row in conn.execute(
            text(f"""
                select driver_name, constructor_id, driver_id from {LINEUP_TABLE}
                where season_year = :season
            """),
            {"season": season},
        )
    }
    if lineup == stored:
        logger.info("The %d line-up is unchanged (%d drivers)", season, len(stored))
        return False
    # Teams don't disappear from the list: something is wrong with the page
    lost = {row[1] for row in stored} - {row[1] for row in lineup}
    if not lineup or lost:
        raise ValueError(
            f"Read {len(lineup)} drivers for {season} and {len(lost)} stored team(s) "
            "are missing: keeping the stored line-up"
        )
    unmatched = sorted(name for name, _, driver_id in lineup if driver_id is None)
    if unmatched:
        logger.warning(
            "Not in the driver table, so without predictions: %s", ", ".join(unmatched)
        )
    conn.execute(
        text(f"delete from {LINEUP_TABLE} where season_year = :season"),
        {"season": season},
    )
    conn.execute(
        text(f"""
            insert into {LINEUP_TABLE}
                (season_year, driver_name, constructor_id, driver_id)
            values (:season, :name, :team, :driver)
        """),
        [
            {"season": season, "name": name, "team": team, "driver": driver}
            for name, team, driver in lineup
        ],
    )
    logger.info("Stored the %d line-up: %d drivers", season, len(lineup))
    return True


def load_lineup(conn: Connection) -> pd.DataFrame:
    """Every stored line-up: season_year, driver_name, driver_id and team."""
    lineup = pd.read_sql(
        text(f"""
            select season_year, driver_name, driver_id, constructor_name as team
            from {LINEUP_TABLE} join formula_one.constructor using (constructor_id)
            order by season_year, team, driver_name
        """),
        conn,
    )
    return lineup.astype({"driver_id": "Int64"})


def parse_entries(page: str, teams: list[str]) -> list[tuple[str, str]]:
    """(driver, team) for each driver in the entry table of a season's page source."""
    start = page.find("{|", page.find("== Entries"))
    table = NOTE.sub("", REFERENCE.sub("", page[start:]))
    table = table[: table.find("\n|}")]
    entries = {}
    for row in re.split(r"\n\|-", table):
        cells = re.split(r"\n[|!](?![-}+])", row)[1:]
        if len(cells) <= DRIVERS_CELL or not LINK.search(cells[1]):
            continue
        chassis = LINK.search(cells[1]).group(1)  # the engine is the second link
        # "Atlassian Williams" is Williams; the longest name wins if several fit
        team = max((t for t in teams if t in chassis), key=len, default=None)
        names = [_driver_name(part) for part in re.split(r"<br\s*/?>", cells[DRIVERS_CELL])]
        if team is None:
            if any(names):
                logger.warning("Unknown team in the entry list: %s", chassis)
            continue
        entries.update({name: team for name in names if name})
    return list(entries.items())


def find_driver(name: str, drivers: pd.DataFrame) -> int | None:
    """The driver with this name, however it is written: Kimi or Andrea Kimi Antonelli."""
    wanted = name_tokens(name)
    ids = [
        row.driver_id
        for row in drivers.itertuples(index=False)
        if names_compatible(wanted, name_tokens(f"{row.first_name} {row.last_name}"))
    ]
    return int(ids[0]) if len(ids) == 1 else None


def _driver_name(cell: str) -> str | None:
    if re.search(r"\|\s*TB[ACD]\b", cell):  # {{Abbreviation|TBA|To be announced}}
        return None
    cell = LINK.sub(r"\1", FLAG.sub("", cell))
    cell = re.sub(r"\{\{\w+\||[{}']{2,}|<[^>]*>", "", cell)
    # What is left of a cell's formatting: nowrap|Name
    name = " ".join(cell.split("|")[-1].split())
    return None if UNKNOWN.match(name) else name


def _season_to_read(conn: Connection) -> int | None:
    return conn.execute(
        text("""
            select season_year + 1 from (
                select max(season_year) as season_year
                from formula_one.season where is_complete
            ) finished
            where not exists (
                select from formula_one.race_result
                join formula_one.race r using (race_id)
                where r.season_year > finished.season_year
            )
        """)
    ).scalar()


def _fetch(season: int) -> str | None:
    response = requests.get(
        WIKIPEDIA_API_URL,
        params={
            "action": "parse",
            "page": f"{season} Formula One World Championship",
            "prop": "wikitext",
            "redirects": 1,
            "format": "json",
            "formatversion": 2,
        },
        headers={"User-Agent": "f1-lineup-reader/1.0"},
        timeout=(5, 30),
    )
    response.raise_for_status()
    answer = response.json()
    if "error" in answer:
        if answer["error"]["code"] == "missingtitle":
            return None
        raise ValueError(f"Wikipedia: {answer['error']['info']}")
    return answer["parse"]["wikitext"]
