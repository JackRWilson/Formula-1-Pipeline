from f1.predictions.accuracy import build_accuracy_page


def drivers(*names: str, **extra) -> list[dict]:
    return [
        {"position": i, "first": "A", "last": name, "team": "T", "grid": i, **extra}
        for i, name in enumerate(names, 1)
    ]


def race(round_number: int, predictions: dict, results: list[dict]) -> dict:
    return {
        "season": 2026,
        "round": round_number,
        "name": f"Race {round_number}",
        "is_backtest": round_number == 1,
        "predictions": {"race": predictions} if predictions else {},
        "results": {"race": results} if results else {},
    }


def rates(page: dict, title: str) -> dict:
    [group] = [group for group in page["groups"] if group["title"] == title]
    return {row["name"]: (row["right"], row["total"]) for row in group["rows"]}


def test_races_are_compared_with_their_last_prediction():
    first = race(
        1,
        {
            "post_qualifying": drivers("One", "Two", "Four", win=0.7),
            "pre_weekend": drivers("Two", "One", "Three", win=0.3),
        },
        drivers("One", "Two", "Three"),
    )
    second = race(2, {"pre_weekend": drivers("One", "Two", "Six", win=0.3)}, drivers("Six", "Five", "Four"))
    second["results"]["race"][0]["grid"] = 4
    second["results"]["race"].append({"position": None, "first": "A", "last": "One"})
    upcoming = race(3, {"pre_weekend": drivers("One", "Two", "Six", win=0.3)}, [])
    unpredicted = race(4, {}, drivers("One", "Two", "Three"))

    page = build_accuracy_page({2026: [first, second, upcoming, unpredicted]})

    rows = page["seasons"]["2026"]
    assert [(row["round"], row["right"], row["podium"]) for row in rows] == [
        (1, True, 2),
        (2, False, 1),
    ]
    assert rates(page, "Race winner") == {
        "Before the weekend": (0, 2),
        "After qualifying": (1, 1),
        "First on the grid": (1, 2),
    }
    assert rates(page, "Drivers on the podium")["Before the weekend"] == (4, 6)
    assert rates(page, "Favourite's chance of winning") == {
        "Under 40%": (0, 1),
        "Over 60%": (1, 1),
    }
    assert page["replayed"] == [2026]


def test_no_finished_races():
    assert build_accuracy_page({2027: [race(1, {}, [])]})["seasons"] == {}
