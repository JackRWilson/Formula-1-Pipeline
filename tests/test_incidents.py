import pandas as pd
import pytest

from f1.predictions.incidents import add_expectations


def incidents():
    """Twelve races: Calm never has a yellow flag, Wild always has ten."""
    return pd.DataFrame(
        [
            {
                "season": 2025,
                "round": number,
                "circuit": "Wild" if number % 2 else "Calm",
                "session": session,
                "yellow": 10 if number % 2 else 0,
                "red": 1,
                "safety_car": 0,
                "virtual_safety_car": 1,
                "first_lap": 1 if session == "race" else None,
            }
            for number in range(1, 13)
            for session in ("qualifying", "race")
        ]
    )


def expected(round_number, circuit, sessions=("qualifying", "race")):
    schedule = pd.DataFrame(
        [{"season": 2025, "round": round_number, "session": s} for s in sessions]
    )
    race = {"round": round_number, "circuit": circuit}
    add_expectations({2025: [race]}, incidents(), schedule)
    return race["expected"]


def test_yellow_flags_depend_on_the_circuit_and_the_rest_does_not():
    wild, calm = expected(13, "Wild"), expected(13, "Calm")

    assert wild["sessions"][0]["yellow"] > 6 > 4 > calm["sessions"][0]["yellow"]
    assert wild["race"] == calm["race"]
    assert wild["race"] == {
        "safety_car": 0,
        "virtual_safety_car": 1,
        "first_lap": 1,
    }


def test_a_new_circuit_gets_the_average():
    assert expected(13, "New")["sessions"][0]["yellow"] == pytest.approx(5, abs=0.2)


def test_only_earlier_rounds_and_planned_sessions_count():
    assert expected(5, "Wild") is None
    assert [s["session"] for s in expected(13, "Wild", ["race"])["sessions"]] == [
        "race"
    ]
