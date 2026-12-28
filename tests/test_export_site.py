import json
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

from f1.export_site import build_seasons, write_site_data


def race(round_number: int) -> dict:
    return {
        "season": 2026,
        "round": round_number,
        "name": f"Race {round_number}",
        "start": date(2026, 3, round_number),
        "date": date(2026, 3, round_number + 2),
        "circuit": "Circuit",
        "city": "City",
        "country": "Country",
    }


def result(position: int | None, last: str) -> dict:
    return {
        "season": 2026,
        "round": 1,
        "session": "race",
        "position": position,
        "status": "CLAS" if position else "NC",
        "first": "A",
        "last": last,
        "team": "Team",
    }


class ExportSiteTests(unittest.TestCase):
    def test_writes_podium_for_finished_races_only(self):
        results = [result(1, "One"), result(2, "Two"), result(3, "Three")]
        results += [result(4, "Four"), result(None, "Out")]
        for row, fastest in zip(results, (90.0, 91.0, 92.0, 140.0, None)):
            row["fastest"] = fastest
        prediction = {
            "season": 2026,
            "round": 2,
            "session": "race",
            "stage": "pre_weekend",
            "position": 1,
            "is_backtest": False,
            "first": "A",
            "last": "One",
            "team": "Team",
            "win": 0.5,
            "podium": 0.8,
            "top10": 0.9,
        }
        seasons = build_seasons([race(1), race(2)], results, [prediction])

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            stale = path / "2026" / "9.json"
            stale.parent.mkdir()
            stale.write_text("{}")
            write_site_data(seasons, path)
            first, second = json.loads((path / "2026.json").read_text("utf-8"))
            detail = json.loads((path / "2026" / "2.json").read_text("utf-8"))

            self.assertFalse(stale.exists())
        self.assertEqual([d["last"] for d in first["podium"]], ["One", "Two", "Three"])
        self.assertFalse(first["has_prediction"])
        self.assertEqual(second["podium"], [])
        # an upcoming race takes the lap time last seen at its circuit
        self.assertEqual([first["lap"], second["lap"]], [91.5, 91.5])
        self.assertTrue(second["has_prediction"])
        drivers = detail["predictions"]["race"]["pre_weekend"]
        self.assertEqual(drivers[0]["win"], 0.5)
        self.assertFalse(detail["is_backtest"])
        self.assertEqual(detail["results"], {})

    def test_forecasts_are_in_session_order(self):
        weather = {"season": 2026, "round": 1, "rain": 60, "temp": 20.0, "wind": 9.0}
        forecasts = [
            {**weather, "session": "race", "start": datetime(2026, 3, 3, 14)},
            {**weather, "session": "qualifying", "start": datetime(2026, 3, 2, 14)},
        ]
        first, second = build_seasons([race(1), race(2)], [], [], forecasts)[2026]

        self.assertEqual(
            [row["session"] for row in first["forecast"]], ["qualifying", "race"]
        )
        self.assertNotIn("season", first["forecast"][0])
        self.assertEqual(second["forecast"], [])


if __name__ == "__main__":
    unittest.main()
