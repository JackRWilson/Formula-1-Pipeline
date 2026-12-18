import unittest
from unittest.mock import Mock, patch

import pandas as pd

from f1.extract import ExtractF1Site, RaceResultsNotPublishedError


class ExtractF1SiteCircuitTests(unittest.TestCase):
    @patch("f1.extract.get_track", return_value=("Yas Marina Circuit", "Abu Dhabi"))
    @patch.object(ExtractF1Site, "_page_has_result_rows", return_value=False)
    @patch("f1.extract.scrape_url_table", return_value=pd.DataFrame())
    def test_race_page_without_results_still_captures_circuit(
        self, _, __, get_track
    ):
        session = {
            "session_type": "race-result",
            "year": 2026,
            "url": "https://example.test/2026/race-result",
        }

        with self.assertRaises(RaceResultsNotPublishedError) as raised:
            ExtractF1Site(None)._scrape_session(session, Mock())

        self.assertEqual(raised.exception.circuit_name, "Yas Marina Circuit")
        get_track.assert_called_once()

    @patch("f1.extract.get_track", return_value=("Yas Marina Circuit", "Abu Dhabi"))
    def test_page_circuit_name_falls_back_to_page_header(self, get_track):
        circuit = ExtractF1Site._get_page_circuit_name(pd.DataFrame(), Mock())

        self.assertEqual(circuit, "Yas Marina Circuit")
        get_track.assert_called_once()


if __name__ == "__main__":
    unittest.main()
