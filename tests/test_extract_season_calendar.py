import base64
import json
import unittest

from f1.extract import ExtractFastF1


def card(*texts: str, path: str = "bahrain") -> str:
    spans = "".join(f"<span>{text}</span>" for text in texts)
    context = base64.b64encode(json.dumps({"trackName": "Bahrain"}).encode()).decode()
    return (
        f'<a data-f1rd-a7s-context="{context}" href="/en/racing/2027/{path}">{spans}</a>'
    )


class SeasonCalendarTests(unittest.TestCase):
    def test_reads_rounds_and_skips_testing_and_banner_cards(self):
        page = "".join(
            [
                card("Round 1", "Bahrain", "24 - 27 Feb", path="pre-season-testing"),
                card("Round 1", "Bahrain", "12 - 14 Mar"),
                card(
                    "Testing",
                    "Bahrain",
                    "FORMULA 1 ARAMCO PRE-SEASON TESTING 2027",
                    "24 - 27 Feb",
                    path="pre-season-testing",
                ),
                card(
                    "Round 1",
                    "Next Race",
                    "Bahrain",
                    "FORMULA 1 GULF AIR BAHRAIN GRAND PRIX 2027",
                    "12 - 14 Mar",
                ),
                card(
                    "Round 2",
                    "Miami",
                    "FORMULA 1 HARD ROCK MIAMI GRAND PRIX 2027",
                    "30 Apr - 02 May",
                ),
                card(
                    "Round 3",
                    "Italy",
                    "FORMULA 1 GRAN PREMIO D&#x27;ITALIA 2027",
                    "03 - 05 Sept",
                ),
            ]
        )

        events = ExtractFastF1._parse_calendar(page, 2027)

        self.assertEqual(
            [
                (e["round_number"], e["event_name"], e["event_date"].date().isoformat())
                for e in events
            ],
            [
                (1, "Bahrain Grand Prix", "2027-03-14"),
                (2, "Miami Grand Prix", "2027-05-02"),
                (3, "Italy Grand Prix", "2027-09-05"),
            ],
        )
        self.assertEqual(events[0]["location"], "Sakhir")
        self.assertEqual(
            events[2]["official_event_name"], "FORMULA 1 GRAN PREMIO D'ITALIA 2027"
        )

    def test_page_without_rounds_gives_no_events(self):
        self.assertEqual(ExtractFastF1._parse_calendar("<p>Not found</p>", 2028), [])


if __name__ == "__main__":
    unittest.main()
