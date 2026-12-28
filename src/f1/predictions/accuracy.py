"""Compare past race predictions with the results, for the website's Accuracy page."""

STAGES = {
    "pre_weekend": "Before the weekend",
    "post_practice": "After practice",
    "post_qualifying": "After qualifying",
}
# The win chance given to the favourite
CONFIDENCE = [
    ("Under 40%", 0, 0.4),
    ("40 to 60%", 0.4, 0.6),
    ("Over 60%", 0.6, 1.01),
]


def build_accuracy_page(seasons: dict[int, list[dict]]) -> dict:
    """Finished races by season, and how often the predictions were right.

    A race counts with its last prediction, except where the stages are compared.
    """
    races = [
        race
        for _, season in sorted(seasons.items())
        for race in season
        if _podium(race) and _stages(race, "race")
    ]
    compared = [(race, _compare(race)) for race in races]
    by_season: dict[str, list[dict]] = {}
    for race, row in compared:
        by_season.setdefault(str(race["season"]), []).append(row)

    return {
        "seasons": by_season,
        "groups": [
            _group("Race winner", _by_stage(races, "race", 1) + [_pole_sitter(races)]),
            _group("Drivers on the podium", _by_stage(races, "race", 3)),
            _group("Pole position", _by_stage(races, "qualifying", 1)),
            _group(
                "Favourite's chance of winning",
                [
                    (
                        name,
                        [
                            row["right"]
                            for _, row in compared
                            if low <= row["favourite"]["win"] < high
                        ],
                    )
                    for name, low, high in CONFIDENCE
                ],
            ),
            _group(
                "Race winner by season",
                [
                    (season, [row["right"] for row in rows])
                    for season, rows in by_season.items()
                ],
            ),
        ],
        "replayed": sorted({race["season"] for race in races if race["is_backtest"]}),
    }


def _stages(race: dict, session: str) -> dict[str, list[dict]]:
    """The predictions of a session, from first to last."""
    made = race["predictions"].get(session, {})
    return {stage: made[stage] for stage in STAGES if stage in made}


def _podium(race: dict, session: str = "race") -> list[dict]:
    return _first(race["results"].get(session, []), 3)


def _first(rows: list[dict], count: int) -> list[dict]:
    placed = [row for row in rows if row["position"] and row["position"] <= count]
    return sorted(placed, key=lambda row: row["position"])


def _names(rows: list[dict]) -> set[tuple[str, str]]:
    return {(row["first"], row["last"]) for row in rows}


def _compare(race: dict) -> dict:
    *_, predicted = _stages(race, "race").values()
    favourite, winner = _first(predicted, 1)[0], _podium(race)[0]
    return {
        "round": race["round"],
        "name": race["name"],
        "favourite": {k: favourite[k] for k in ("first", "last", "team", "win")},
        "winner": {k: winner[k] for k in ("first", "last", "team")},
        "right": _names([favourite]) == _names([winner]),
        "podium": len(_names(_first(predicted, 3)) & _names(_podium(race))),
    }


def _by_stage(
    races: list[dict], session: str, places: int
) -> list[tuple[str, list[bool]]]:
    """For each stage, whether each driver predicted in the first places got there."""
    rows = []
    for stage, name in STAGES.items():
        hits = []
        for race in races:
            predicted = race["predictions"].get(session, {}).get(stage)
            actual = _names(_first(race["results"].get(session, []), places))
            if predicted and actual:
                expected = _names(_first(predicted, places))
                hits += [driver in actual for driver in expected]
        rows.append((name, hits))
    return rows


def _pole_sitter(races: list[dict]) -> tuple[str, list[bool]]:
    winners = [_podium(race)[0] for race in races]
    return "First on the grid", [winner.get("grid") == 1 for winner in winners]


def _group(title: str, rows: list[tuple[str, list[bool]]]) -> dict:
    return {
        "title": title,
        "rows": [
            {"name": name, "right": sum(hits), "total": len(hits)}
            for name, hits in rows
            if hits
        ],
    }
