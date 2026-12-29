"""Predict which drivers keep their seat, and collect what the website shows about it."""

import json

import pandas as pd
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

FEATURES = [
    "season_rank",
    "team_rank",
    "grid_vs_teammate",
    "race_vs_teammate",
    "age",
    "races",
]
FIRST_PREDICTED = 2020
# Shown next to the chances, not used by the model
EXTRA_COLUMNS = [
    "contract_until",
    "contract_confirmed",
    "contract_note",
    "contract_source",
    "signed",
    "signed_team",
]

GROUPS = {
    "Championship position": (
        "season_rank",
        [0, 5, 10, 15, 99],
        ["1st to 5th", "6th to 10th", "11th to 15th", "16th or lower"],
    ),
    "Races finished ahead of teammate": (
        "race_vs_teammate",
        [-1, 0.35, 0.5, 0.65, 1],
        ["Up to 35%", "35 to 50%", "50 to 65%", "Over 65%"],
    ),
    "Age at the end of the season": (
        "age",
        [0, 23, 27, 32, 99],
        ["Under 23", "23 to 26", "27 to 31", "32 or older"],
    ),
}


def add_chances(data: pd.DataFrame) -> pd.DataFrame:
    """Add each driver's chance of staying, learned from the earlier seasons only."""
    data = data.assign(chance=float("nan"))
    for season in range(FIRST_PREDICTED, data["year"].max() + 1):
        past, current = data["year"] < season, data["year"] == season
        model = make_pipeline(StandardScaler(), LogisticRegression(C=0.1))
        model.fit(data.loc[past, FEATURES], data.loc[past, "retained"])
        chance = model.predict_proba(data.loc[current, FEATURES])[:, 1]
        data.loc[current, "chance"] = chance
    return data


def build_retention_page(data: pd.DataFrame) -> dict:
    """The website's retention data: drivers by season, stay rates and track record."""
    data = add_chances(data).sort_values(["chance", "last"], ascending=[False, True])
    known = data[data["outcome"].notna()]
    groups = [
        _stay_rates(
            title,
            known,
            pd.cut(known[column], edges, labels=names, right=column != "age"),
        )
        for title, (column, edges, names) in GROUPS.items()
    ]
    groups.append(_stay_rates("Season", known, known["year"]))

    tested = known[known["chance"].notna()]
    columns = ["first", "last", "team", "season_rank", "chance", "outcome", "next_team"]
    columns += [column for column in EXTRA_COLUMNS if column in data]
    return {
        "seasons": {
            str(year): json.loads(drivers[columns].to_json(orient="records"))
            for year, drivers in data.groupby("year")
        },
        "groups": groups,
        "record": {
            "since": FIRST_PREDICTED,
            "drivers": len(tested),
            "correct": int(((tested["chance"] > 0.5) == tested["retained"]).sum()),
            "stayed": int(tested["retained"].sum()),
        },
    }


def _stay_rates(title: str, known: pd.DataFrame, group: pd.Series) -> dict:
    rates = known.groupby(group, observed=True)["retained"].agg(["sum", "size"])
    return {
        "title": title,
        "rows": [
            {"name": str(name), "stayed": int(stayed), "drivers": int(size)}
            for name, stayed, size in rates.itertuples()
        ],
    }
