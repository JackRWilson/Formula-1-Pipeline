import json

import pandas as pd
import pytest

from f1.retention.data import CONTRACTS_PATH, add_contracts

HEADER = "season_year,first_name,last_name,contract_until,confirmed,note,source\n"


def test_contracts_are_matched_by_season_and_name(tmp_path, caplog):
    path = tmp_path / "contracts.csv"
    path.write_text(HEADER + "2026,A,One,2028,yes,,https://a.b\n2026,No,Body,2027,no,,\n")
    drivers = pd.DataFrame(
        {"year": [2025, 2026, 2026], "first": ["A", "A", "B"], "last": ["One", "One", "Two"]}
    )

    rows = json.loads(add_contracts(drivers, path).to_json(orient="records"))

    assert [row["contract_until"] for row in rows] == [None, 2028, None]
    assert rows[1]["contract_confirmed"] is True
    assert rows[1]["contract_source"] == "https://a.b"
    assert "Body" in caplog.text


def test_the_list_has_one_valid_row_per_driver():
    contracts = pd.read_csv(CONTRACTS_PATH)

    assert not contracts.duplicated(["season_year", "first_name", "last_name"]).any()
    assert (contracts["contract_until"] >= contracts["season_year"]).all()
    assert set(contracts["confirmed"]) <= {"yes", "no"}
    assert contracts["source"].str.startswith("http").all()


def test_a_driver_listed_twice_is_an_error(tmp_path):
    path = tmp_path / "contracts.csv"
    path.write_text(HEADER + "2026,A,One,2028,yes,,\n2026,A,One,2027,no,,\n")
    drivers = pd.DataFrame({"year": [2026], "first": ["A"], "last": ["One"]})

    with pytest.raises(pd.errors.MergeError):
        add_contracts(drivers, path)
