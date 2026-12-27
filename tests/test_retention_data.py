import pandas as pd

from f1.retention.data import build_retention_dataset

# season -> driver -> (team, races)
SEASONS = {
    2020: {1: ("Renault", 6), 2: ("Renault", 6), 3: ("Haas", 6), 4: ("Haas", 6), 5: ("Ferrari", 2)},
    2021: {1: ("Alpine", 6), 2: ("Haas", 6), 4: ("Haas", 2), 5: ("Ferrari", 6)},
}


def results():
    rows = [
        {
            "year": year,
            "round": round_number,
            "session_type": "race",
            "driver_id": driver,
            "first": "Driver",
            "last": str(driver),
            "date_of_birth": "1995-12-31",
            "team": team,
            "starting_position": driver,
            "finish_position": driver,
            "points": float(10 - driver),
        }
        for year, entries in SEASONS.items()
        for driver, (team, races) in entries.items()
        for round_number in range(1, races + 1)
    ]
    sprint = {**rows[0], "session_type": "sprint", "points": 8.0}
    return pd.DataFrame([*rows, sprint])


def test_outcomes_follow_renamed_teams_and_ignore_stand_ins():
    data = build_retention_dataset(results())
    outcome = data[data["year"] == 2020].set_index("driver_id")["outcome"]

    assert outcome.to_dict() == {1: "stayed", 2: "switched", 3: "left", 4: "left"}
    assert data.loc[data["year"] == 2021, ["outcome", "retained"]].isna().all(axis=None)


def test_season_totals():
    first = build_retention_dataset(results()).iloc[0]

    assert (first["races"], first["points"]) == (6, 6 * 9 + 8)  # the sprint adds points only
    assert (first["season_rank"], first["team_rank"]) == (1, 1)
    assert first["race_vs_teammate"] == 1
