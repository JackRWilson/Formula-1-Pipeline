import pandas as pd
import pytest

import f1.lineup
from f1.lineup import find_driver, parse_entries, update_lineup
from f1.predictions.run import lineup
from f1.retention.data import add_lineup, newcomers

TEAMS = ["Racing Bulls", "Red Bull", "Haas", "Audi", "Williams"]


def row(team, drivers):
    return (
        f"|-\n| <span>{{{{flagg|cnxa|Italy}}}}[[Sponsor]] {team}</span><ref>{{{{cite|a=b\n|c=d}}}}</ref>\n"
        f"! [[{team} F1|Atlassian {team}]]-[[Red Bull Powertrains|Red Bull Ford]]\n"
        f"| {{{{Abbreviation|TBA|To be announced}}}}\n| Ford\n| align=\"center\" | 1<br>2\n| {drivers}\n"
    )


def page(*rows):
    return "Intro {| no |}\n== Entries ==\n{| class=\"wikitable\"\n! Entrant\n! Driver\n" + "".join(rows) + "|}\n[[Not A Driver]]"


def test_names_are_read_however_they_are_written():
    source = page(
        row("Racing Bulls", "{{nowrap|{{flagg|cnxa|A}}[[Liam Lawson]]}}<br/>{{flagicon|B}} [[Arvid Lindblad]]<ref name=x />"),
        row("Haas", "nowrap|{{flagg|cnxa|C}}[[George Russell (racing driver)|George Russell]]{{efn|Not [[Lance Stroll]] {{x|y}}.}}<br>New Driver"),
        row("Audi", "[[Nico Hülkenberg]]<br>{{Abbreviation|TBA|To be announced}}"),
        row("Williams", "TBA<br />"),
    )
    assert parse_entries(source, TEAMS) == [
        ("Liam Lawson", "Racing Bulls"),
        ("Arvid Lindblad", "Racing Bulls"),
        ("George Russell", "Haas"),
        ("New Driver", "Haas"),
        ("Nico Hülkenberg", "Audi"),
    ]


def test_drivers_are_found_by_name():
    drivers = pd.DataFrame(
        [(1, "Andrea Kimi", "Antonelli"), (2, "Rafael", "Camara"), (3, "Carlos", "Sainz"),
         (4, "Charles", "Leclerc"), (5, "Arthur", "Leclerc")],
        columns=["driver_id", "first_name", "last_name"],
    )
    names = ["Kimi Antonelli", "Rafael Câmara", "Carlos Sainz Jr.", "Arthur Leclerc", "Nobody New"]
    assert [find_driver(name, drivers) for name in names] == [1, 2, 3, 5, None]


class FakeConnection:
    """Answers with one stored driver, and fails if anything is written."""

    def execute(self, query, values=None):
        sql = str(query)
        assert not sql.lstrip().startswith(("delete", "insert"))
        if "constructor_name" in sql:
            return FakeResult([("Haas", 10), ("Audi", 20)])
        return FakeResult([("A One", 10, 1)])


class FakeResult(list):
    def all(self):
        return self


@pytest.mark.parametrize("source", ["", page(row("Audi", "[[B Two]]"))])
def test_a_broken_page_does_not_replace_the_line_up(monkeypatch, source):
    monkeypatch.setattr(f1.lineup, "_season_to_read", lambda conn: 2027)
    monkeypatch.setattr(f1.lineup, "_fetch", lambda season: source)
    drivers = pd.DataFrame({"driver_id": [1], "first_name": ["A"], "last_name": ["One"]})
    monkeypatch.setattr(f1.lineup.pd, "read_sql", lambda *args: drivers)
    with pytest.raises(ValueError, match="keeping the stored"):
        update_lineup(FakeConnection())


def entries(*rows):
    data = pd.DataFrame(rows, columns=["season_year", "driver_name", "driver_id", "team"])
    return data.astype({"driver_id": "Int64"})


def frames(year=2026):
    results = pd.DataFrame(
        [(year, 1, i, team, "race", i) for i, team in enumerate(["Kick Sauber", "Haas", "Haas", "Kick Sauber"], 1)],
        columns=["season_year", "round", "driver_id", "team", "session_type", "finish_position"],
    )
    return {"results": results, "practice": results.iloc[:0], "qualifying": results.iloc[:0]}


def test_predictions_use_signed_drivers_and_fill_open_seats():
    signed = entries((2027, "Four", 4, "Audi"), (2027, "Nine", 9, "Haas"), (2027, "New", None, "Haas"))

    drivers = lineup(frames(), 2027, 1, signed)

    # Audi was Kick Sauber and has one open seat; Haas has none, though one is unknown
    assert dict(zip(drivers["driver_id"], drivers["team"])) == {4: "Audi", 9: "Haas", 1: "Kick Sauber"}
    assert set(lineup(frames(), 2027, 1, signed.iloc[:0])["driver_id"]) == {1, 2, 3, 4}
    # once the season has started, the last race counts
    assert set(lineup(frames(2027), 2027, 2, signed)["driver_id"]) == {1, 2, 3, 4}


def test_retention_shows_what_is_announced():
    data = pd.DataFrame(
        {"year": [2025, *[2026] * 5], "driver_id": [1, 1, 2, 3, 4, 5],
         "seat": ["Audi", "Audi", "Audi", "Haas", "Haas", "Williams"]}
    )
    signed = entries((2027, "One", 1, "Audi"), (2027, "Two", 2, "Haas"), (2027, "New", None, "Haas"))

    out = add_lineup(data, signed)

    assert [None if pd.isna(x) else x for x in out["signed"]] == [None, "stayed", "switched", "left", "left", None]
    assert out["signed_team"].iloc[2] == "Haas"
    assert newcomers(data, signed) == [{"name": "New", "team": "Haas"}]
