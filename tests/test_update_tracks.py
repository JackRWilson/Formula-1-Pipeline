import pytest

from f1.update_tracks import draw_track

# Longitude and latitude near the equator, driven clockwise from the north-west corner
SQUARE = [[0, 1], [2, 1], [2, 0], [0, 0], [0, 1]]


@pytest.mark.parametrize(
    ("direction", "path"),
    [
        ("Clockwise", "M0 0L300 0L300 150L0 150Z"),
        ("Anti-clockwise", "M0 0L0 150L300 150L300 0Z"),
        (None, "M0 0L300 0L300 150L0 150Z"),
    ],
)
def test_outline_follows_the_racing_direction(direction, path):
    assert draw_track(SQUARE, direction) == {"w": 300, "h": 150, "d": path}
