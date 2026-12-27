"""Redraw the track outlines in site/tracks.json from the f1-circuits project (MIT).

    python src/f1/update_tracks.py                           # refresh every outline
    python src/f1/update_tracks.py --add "Madring" es-2026   # draw a new circuit too

Circuits on the website without an outline are listed at the end. Their ids are in
https://github.com/bacinger/f1-circuits.
"""

import argparse
import json
import logging
import math
import sys
from pathlib import Path

import requests
from sqlalchemy import text
from sqlalchemy.engine import Connection

SRC_ROOT = Path(__file__).resolve().parents[1]
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

logger = logging.getLogger(__name__)

SOURCE_URL = (
    "https://raw.githubusercontent.com/bacinger/f1-circuits/master/f1-circuits.geojson"
)
SITE_PATH = SRC_ROOT.parent / "site"


def draw_track(coordinates: list[list[float]], direction: str | None) -> dict:
    """Outline as an SVG path, at most 300 wide, in the direction cars drive."""
    shrink = math.cos(math.radians(coordinates[0][1]))
    points = [(lon * shrink, -lat) for lon, lat, *_ in coordinates]
    width, height = _size(points)
    if height > width * 1.15:  # tall tracks lie on their side
        points = [(-y, x) for x, y in points]
        width, height = height, width

    left, top = min(x for x, _ in points), min(y for _, y in points)
    scale = 300 / max(width, height * 1.6)
    points = [
        (round((x - left) * scale, 1), round((y - top) * scale, 1)) for x, y in points
    ]
    if points[0] == points[-1]:
        points.pop()

    drawn = "Clockwise" if _is_clockwise(points) else "Anti-clockwise"
    if direction in ("Clockwise", "Anti-clockwise") and direction != drawn:
        points = [points[0], *reversed(points[1:])]
    path = "L".join(f"{x:g} {y:g}" for x, y in points)
    return {
        "w": round(width * scale),
        "h": round(height * scale),
        "d": f"M{path}Z",
    }


def update_tracks(conn: Connection, added: dict[str, str]) -> None:
    path = SITE_PATH / "tracks.json"
    tracks = json.loads(path.read_text(encoding="utf-8"))
    ids = {name: track["id"] for name, track in tracks.items()} | added

    response = requests.get(SOURCE_URL, timeout=30)
    response.raise_for_status()
    outlines = {
        feature["properties"]["id"]: feature["geometry"]["coordinates"]
        for feature in response.json()["features"]
    }
    unknown = sorted(set(ids.values()) - set(outlines))
    if unknown:
        raise SystemExit(f"Not in f1-circuits: {', '.join(unknown)}")

    rows = conn.execute(text("select circuit_name, direction from formula_one.circuit"))
    directions = {name: direction for name, direction in rows}
    redrawn = {
        name: {"id": track_id, **draw_track(outlines[track_id], directions.get(name))}
        for name, track_id in ids.items()
    }
    changed = [name for name in redrawn if redrawn[name] != tracks.get(name)]
    path.write_text(
        json.dumps(redrawn, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    logger.info("%d outlines, changed: %s", len(redrawn), ", ".join(changed) or "none")

    missing = _site_circuits() - set(redrawn)
    if missing:
        logger.warning("No outline yet: %s", ", ".join(sorted(missing)))


def _site_circuits() -> set[str]:
    return {
        race["circuit"]
        for season in (SITE_PATH / "data").glob("[0-9]*.json")
        for race in json.loads(season.read_text(encoding="utf-8"))
        if race["circuit"]
    }


def _size(points: list[tuple[float, float]]) -> tuple[float, float]:
    xs, ys = zip(*points)
    return max(xs) - min(xs), max(ys) - min(ys)


def _is_clockwise(points: list[tuple[float, float]]) -> bool:
    """Whether the enclosed area is positive, with y pointing down as on a screen."""
    following = [*points[1:], points[0]]
    return sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(points, following)) > 0


def main() -> None:
    from dotenv import load_dotenv
    from dynaconf import Dynaconf
    from sqlalchemy import create_engine

    from f1.helpers.logging_setup import configure_logging

    parser = argparse.ArgumentParser(description="Redraw the website's track outlines.")
    parser.add_argument(
        "--add", nargs=2, action="append", default=[], metavar=("CIRCUIT", "ID")
    )
    args = parser.parse_args()
    configure_logging()
    load_dotenv(SRC_ROOT.parent / ".env")
    settings = Dynaconf(envvar_prefix="DB", load_dotenv=True, dotenv_override=True)
    engine = create_engine(settings.ENGINE_URL)
    try:
        with engine.connect() as conn:
            update_tracks(conn, dict(args.add))
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
