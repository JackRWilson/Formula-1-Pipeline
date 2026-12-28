"""Predict qualifying and race order, with probabilities from simulated weekends.

Two small ridge regressions turn features into an expected result per driver. The
size of their past errors then drives a simulation of the session, which gives every
driver a chance of finishing in each position. When qualifying has not happened yet,
the race simulation starts from the simulated qualifying orders. Once it has, a third
model that only looks at who wins adjusts the chances at the front.

Settings were chosen on 2019-2023; `run.py --evaluate 2024 2025 2026` scores the rest.
"""

from dataclasses import dataclass

import numpy as np
import pandas as pd
from scipy.optimize import minimize
from sklearn.linear_model import LogisticRegression, Ridge
from sklearn.pipeline import Pipeline, make_pipeline
from sklearn.preprocessing import StandardScaler

from f1.predictions.features import (
    FORM,
    FRONT_RUNNER,
    KEY,
    PRACTICE,
    RACE_PACE,
    RACE_PRACTICE,
)

STAGES = ("pre_weekend", "post_practice", "post_qualifying")
QUALIFYING_FEATURES = {"pre_weekend": FORM, "post_practice": FORM + PRACTICE}
RACE_FEATURES = {
    "pre_weekend": FORM,
    "post_practice": FORM + PRACTICE + RACE_PRACTICE,
    "post_qualifying": FORM + PRACTICE + RACE_PRACTICE + RACE_PACE,
}
WINNER_FEATURES = ["grid", "grid_log", *RACE_PACE, *FRONT_RUNNER]
SEASON_HALFLIFE = 2  # a season this many years back counts half
SIMULATIONS = 10_000
RACE_NOISE = 0.85
BASE_DNF_RATE = 0.12
DNF_FEATURES = ["driver_dnf_form", "team_dnf_form", "grid"]


@dataclass
class ResultModel:
    """A fitted regression plus how far off it usually is at each predicted value."""

    pipeline: Pipeline
    columns: list[str]
    error_slope: float
    error_base: float
    error_floor: float

    @classmethod
    def fit(
        cls, rows: pd.DataFrame, columns: list[str], target: pd.Series, season: int
    ) -> "ResultModel":
        known = target.notna()
        x, y = rows.loc[known, columns], target[known]
        weights = 0.5 ** ((season - rows.loc[known, "season_year"]) / SEASON_HALFLIFE)
        pipeline = make_pipeline(StandardScaler(), Ridge(alpha=10))
        pipeline.fit(x, y, ridge__sample_weight=weights)
        fitted = pipeline.predict(x)
        errors = y - fitted
        slope, base = np.polyfit(fitted, errors.abs(), 1, w=np.sqrt(weights))
        return cls(pipeline, columns, slope, base, 0.3 * errors.std())

    def predict(self, rows: pd.DataFrame) -> np.ndarray:
        return self.pipeline.predict(rows[self.columns])

    def spread(self, expected: np.ndarray) -> np.ndarray:
        # sqrt(pi / 2) turns a mean absolute error into a standard deviation.
        mean_error = self.error_slope * expected + self.error_base
        return np.maximum(mean_error, self.error_floor) * np.sqrt(np.pi / 2)

    def effect(self, column: str) -> tuple[float, float, float]:
        """Coefficient, mean and scale of one feature."""
        scaler, ridge = self.pipeline[0], self.pipeline[1]
        i = self.columns.index(column)
        return ridge.coef_[i], scaler.mean_[i], scaler.scale_[i]


def winner_chances(
    history: pd.DataFrame, entries: pd.DataFrame, season: int
) -> np.ndarray:
    """Chance of each entry winning, from a conditional logit on past winners.

    Every past race is one choice between its starters, so it learns what sets a winner
    apart from the others on that grid. It needs `grid_log` on both frames.
    """
    raced = history[history["race_order"].notna()]
    mean, scale = raced[WINNER_FEATURES].mean(), raced[WINNER_FEATURES].std() + 1e-9
    races = []
    for (year, _), race in raced.groupby(KEY):
        features = ((race[WINNER_FEATURES] - mean) / scale).to_numpy(dtype=float)
        winner = race["race_order"].to_numpy(dtype=float).argmin()
        races.append((0.5 ** ((season - year) / 3), features, winner))

    def loss(weights: np.ndarray) -> tuple[float, np.ndarray]:
        total, gradient = 5 * weights @ weights, 10 * weights
        for importance, features, winner in races:
            chances = _softmax(features @ weights)
            total -= importance * np.log(chances[winner] + 1e-300)
            gradient = gradient - importance * (features[winner] - chances @ features)
        return total, gradient

    start = np.zeros(len(WINNER_FEATURES))
    weights = minimize(loss, start, jac=True, method="L-BFGS-B").x
    current = ((entries[WINNER_FEATURES] - mean) / scale).to_numpy(dtype=float)
    return _softmax(current @ weights)


def dnf_chances(
    history: pd.DataFrame, entries: pd.DataFrame, season: int
) -> np.ndarray:
    """Chance of each entry retiring: mostly higher for cars that start further back."""
    raced = history[history["dnf"].notna()]
    weights = 0.5 ** ((season - raced["season_year"]) / SEASON_HALFLIFE)
    model = make_pipeline(StandardScaler(), LogisticRegression(C=0.1))
    model.fit(
        raced[DNF_FEATURES], raced["dnf"], logisticregression__sample_weight=weights
    )
    return model.predict_proba(entries[DNF_FEATURES])[:, 1]


def _softmax(values: np.ndarray) -> np.ndarray:
    exponent = np.exp(values - values.max())
    return exponent / exponent.sum()


def _positions(scores: np.ndarray) -> np.ndarray:
    """Finishing positions (1 = lowest score) for each simulated session."""
    return scores.argsort(axis=1).argsort(axis=1) + 1


def _log_grid(grid: np.ndarray | pd.Series, size: int | pd.Series):
    # Losing one place costs more at the front than in the midfield.
    return np.log(grid * (size - 1) + 2)


def predict_round(
    history: pd.DataFrame, entries: pd.DataFrame, stage: str, seed: int = 0
) -> pd.DataFrame:
    """Predict one round from `history`, which must only hold earlier rounds."""
    if stage not in STAGES:
        raise ValueError(f"Unknown prediction stage: {stage}")
    rng = np.random.default_rng(seed)
    entries = entries.reset_index(drop=True)
    season, size = int(entries["season_year"].iloc[0]), len(entries)
    shape = (SIMULATIONS, size)
    outputs = []

    if stage == "post_qualifying":
        grid = np.tile(entries["grid"].to_numpy(dtype=float), (SIMULATIONS, 1))
    else:
        model = ResultModel.fit(
            history, QUALIFYING_FEATURES[stage], history["quali_rank"], season
        )
        expected = model.predict(entries)
        positions = _positions(
            expected + rng.normal(size=shape) * model.spread(expected)
        )
        outputs.append(_summarize(entries, positions, "qualifying"))
        grid = (positions - 1) / (size - 1)

    past = history.assign(
        grid_log=_log_grid(
            history["grid"],
            history.groupby(["season_year", "round"])["driver_id"].transform("count"),
        )
    )
    model = ResultModel.fit(
        past,
        [*RACE_FEATURES[stage], "grid", "grid_log"],
        np.log(past["finish_position"].astype(float) + 1),
        season,
    )
    # The model is linear, so each simulated grid just shifts the expected result.
    expected = np.tile(
        model.predict(entries.assign(grid=0.0, grid_log=0.0)), (SIMULATIONS, 1)
    )
    for column, values in (("grid", grid), ("grid_log", _log_grid(grid, size))):
        coefficient, _, scale = model.effect(column)
        expected += coefficient * values / scale
    dnf_rate = (
        0.3 * entries["driver_dnf_form"]
        + 0.3 * entries["team_dnf_form"]
        + 0.4 * BASE_DNF_RATE
    ).clip(0.03, 0.4)
    scores = expected + rng.normal(size=shape) * model.spread(expected) * RACE_NOISE
    scores += np.where(rng.random(shape) < dnf_rate.to_numpy(), 100, 0)
    positions = _positions(scores)
    weights = None
    if stage == "post_qualifying":
        entries = entries.assign(grid_log=_log_grid(entries["grid"], size))
        simulated = (positions == 1).mean(axis=0)
        target = (simulated + winner_chances(past, entries, season)) / 2
        # Count each simulated race more or less by who won it, so that the podium and
        # position chances stay consistent with the adjusted win chances.
        ratio = np.divide(target, simulated, out=np.zeros(size), where=simulated > 0)
        weights = ratio[(positions == 1).argmax(axis=1)]
        weights = weights / weights.sum()
    race = _summarize(entries, positions, "race", weights)
    expected_grid = entries.assign(grid=grid.mean(axis=0))
    race["dnf_probability"] = dnf_chances(past, expected_grid, season).round(4)
    outputs.append(race)
    return pd.concat(outputs, ignore_index=True).assign(stage=stage)


def _summarize(
    entries: pd.DataFrame,
    positions: np.ndarray,
    session_type: str,
    weights: np.ndarray | None = None,
) -> pd.DataFrame:
    count, size = positions.shape
    if weights is None:
        weights = np.full(count, 1 / count)
    chances = np.stack([weights @ (positions == p) for p in range(1, size + 1)], 1)
    expected = weights @ positions
    # The favourite is shown first even if their average result is not the best one
    # (e.g. a fast driver in an unreliable car).
    order = expected.copy()
    order[chances[:, 0].argmax()] = 0
    out = entries[["season_year", "round", "driver_id", "team"]].copy()
    out["session_type"] = session_type
    out["predicted_position"] = order.argsort(kind="stable").argsort() + 1
    out["expected_position"] = expected.round(2)
    out["win_probability"] = chances[:, 0].round(4)
    out["podium_probability"] = chances[:, :3].sum(axis=1).round(4)
    out["top10_probability"] = chances[:, :10].sum(axis=1).round(4)
    out["dnf_probability"] = np.nan
    out["position_probabilities"] = [row.round(4).tolist() for row in chances]
    return out
