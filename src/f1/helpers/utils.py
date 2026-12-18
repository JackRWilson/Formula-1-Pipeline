import logging
import re
import unicodedata
from pathlib import Path

import numpy as np
import pandas as pd
import requests
from dotenv import load_dotenv
from numpy.typing import NDArray
from sklearn.linear_model import LinearRegression

logger = logging.getLogger(__name__)


load_dotenv()


def aggregate_columns(
    df: pd.DataFrame,
    columns: list | None = None,
    boolean_columns: list | None = None,
    string_columns: list | None = None,
) -> pd.DataFrame:
    """
    Aggregation function that returns mean, min, max, and std values for numeric columns,
    boolean aggregation for True/False columns, and the first value for string columns.

    Parameters
    ----------
    df : pd.DataFrame
        Input DataFrame
    columns : list
        List of numeric column names to aggregate. If None, aggregates all numeric columns.
    boolean_columns : list
        List of boolean column names to check for any True values.
    string_columns : list
        List of string column names to extract (just takes first value).

    Returns
    -------
    pd.DataFrame
        Aggregated statistics for the specified columns with a single row
    """
    agg = {}

    # Handle numeric columns
    if columns is None:
        # Get all numeric columns if none specified
        columns = df.select_dtypes(include=[np.number]).columns.tolist()

    for col in columns:
        if col in df.columns:
            agg[f"{col}_mean"] = df[col].mean()
            agg[f"{col}_min"] = df[col].min()
            agg[f"{col}_max"] = df[col].max()
            agg[f"{col}_std"] = df[col].std()

    # Handle boolean columns
    if boolean_columns is not None:
        for col in boolean_columns:
            if col in df.columns:
                agg[f"{col}_any"] = bool(df[col].any())
                agg[f"{col}_mean"] = df[col].mean()

    # Handle string columns
    if string_columns is not None:
        for col in string_columns:
            if col in df.columns:
                agg[col] = df[col].iloc[0]

    return pd.DataFrame([agg])


def get_location_data(place: str, city: str, country: str) -> dict:
    """
    Get latitude, longitude, and elevation for a location.

    Parameters
    ----------
    place : str
        The name of the place/landmark
    city : str
        The city name
    country : str
        The country name

    Returns
    -------
    dict
        A dictionary with keys 'latitude', 'longitude', and 'elevation'
        Returns 'no_coords' if location is not found
        Returns 'no_elevation' if elevation is not found
        Returns 'error' if an error occurs

    """

    try:
        query = f"{place}, {city}, {country}"

        url = "https://photon.komoot.io/api/"

        params = {"q": query, "limit": 5, "lang": "en"}

        headers = {"User-Agent": "F1DataPipeline/1.0"}

        response_raw = requests.get(url, params=params, headers=headers, timeout=15)

        response_raw.raise_for_status()
        response = response_raw.json()

        features = response.get("features", [])

        if not features:
            return "no_coords"

        # Inspect all returned results
        for feature in features:
            coords = feature.get("geometry", {}).get("coordinates")

            if coords and len(coords) >= 2:
                lon, lat = coords

                # Get elevation
                elevation_url = "https://api.open-elevation.com/api/v1/lookup"

                elevation_raw = requests.get(
                    elevation_url, params={"locations": f"{lat},{lon}"}, timeout=15
                )

                elevation_raw.raise_for_status()
                elevation_response = elevation_raw.json()

                elevation = elevation_response["results"][0]["elevation"]

                return {"latitude": lat, "longitude": lon, "elevation": elevation}

        return "no_coords"

    except requests.exceptions.RequestException:
        return "error"
    except (KeyError, IndexError, TypeError, ValueError):
        return "error"


def get_degradation_rate(lap_times: NDArray, lap_numbers: NDArray) -> float:
    """
    Calculates the degradation rate of tyres based on a linear regression
    """
    valid_mask = ~np.isnan(lap_times)
    clean_lap_times = lap_times[valid_mask]
    clean_lap_numbers = lap_numbers[valid_mask]

    if len(clean_lap_times) > 3:
        X = np.array(clean_lap_numbers).reshape(-1, 1)
        y = np.array(clean_lap_times)
        model = LinearRegression().fit(X, y)
        return model.coef_[0]
    return np.nan


def compute_compound_stats(comp_data: pd.DataFrame, compound: str) -> dict:
    """
    Calculate tyre compound statistics for a specific compount
    """
    if comp_data.empty:
        return {
            f"avg_pace_{compound.lower()}": np.nan,
            f"std_pace_{compound.lower()}": np.nan,
            f"laps_on_{compound.lower()}": 0,
            f"deg_rate_{compound.lower()}": np.nan,
        }
    lap_times = comp_data["LapTime"].values
    lap_numbers = comp_data["LapNumber"].values
    return {
        f"avg_pace_{compound.lower()}": np.nanmean(lap_times),
        f"std_pace_{compound.lower()}": np.nanstd(lap_times),
        f"laps_on_{compound.lower()}": len(lap_times),
        f"deg_rate_{compound.lower()}": get_degradation_rate(lap_times, lap_numbers),
    }


def convert_position(row: pd.Series, prev_position: int | None = None) -> int:
    """
    Converts position to numeric, or changes classification to a number
    """
    try:
        return int(row["position"])
    except (ValueError, TypeError):
        if prev_position is not None:
            return prev_position + 1
        else:
            return 1


def clean_circuit_name(name: str) -> str:
    """
    Clean circuit name to remove special characters while keeping letters, spaces, hyphens, and international letters with accents
    """
    if not isinstance(name, str):
        return name

    # Normalize to NFKC to standardize Unicode characters
    name = unicodedata.normalize("NFKC", name)

    # Remove daggers and asterisks
    name = name.replace("†", "").replace("*", "")

    # Keep only letters (including international), spaces, and hyphens
    cleaned = "".join(char for char in name if char.isalpha() or char in (" ", "-"))

    # Replace multiple spaces or hyphens with a single space
    cleaned = re.sub(r"\s+", " ", cleaned)
    cleaned = cleaned.strip()

    return cleaned
