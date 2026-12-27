import json

import numpy as np
import pandas as pd

from f1.retention.model import build_retention_page


def seasons(years):
    """Drivers in the top half of the championship stay, the others leave."""
    data = pd.DataFrame(
        [{"year": year, "season_rank": rank} for year in years for rank in range(1, 21)]
    )
    stayed = data["season_rank"] <= 10
    latest = data["year"] == max(years)
    return data.assign(
        first="A",
        last=data["season_rank"].astype(str),
        team="Haas",
        team_rank=5,
        grid_vs_teammate=0.5,
        race_vs_teammate=0.5,
        age=25.0,
        races=20,
        next_team=None,
        outcome=pd.Series(np.where(stayed, "stayed", "left")).mask(latest),
        retained=stayed.astype(float).mask(latest),
    )


def test_page_has_chances_rates_and_record():
    page = json.loads(json.dumps(build_retention_page(seasons([2018, 2019, 2020, 2021]))))

    assert page["seasons"]["2019"][0]["chance"] is None  # before the first prediction
    latest = page["seasons"]["2021"]
    assert latest[0]["last"] == "1" and latest[0]["chance"] > 0.5 > latest[-1]["chance"]
    assert latest[0]["outcome"] is None
    assert page["groups"][0]["rows"][0] == {"name": "1st to 5th", "stayed": 15, "drivers": 15}
    assert page["record"] == {"since": 2020, "drivers": 20, "correct": 20, "stayed": 10}


def test_chances_ignore_later_seasons():
    data = seasons([2018, 2019, 2020, 2021])
    changed = data.copy()
    changed.loc[changed["year"] == 2020, "retained"] = 1.0

    before, after = (build_retention_page(d)["seasons"]["2020"] for d in (data, changed))
    assert [row["chance"] for row in before] == [row["chance"] for row in after]
