import pytest

from aiostudiolive.taper import MAX_DB, MIN_DB, db_to_position, position_to_db


def test_unity_matches_24r_main_fader() -> None:
    # The reference 24R reports its main fader at unity as 0.7466
    assert position_to_db(0.7466) == pytest.approx(0.0, abs=0.1)


@pytest.mark.parametrize("db", [-80, -60, -40, -23.8, -12.9, -10, -1, 0, 5, 10])
def test_roundtrip(db: float) -> None:
    assert position_to_db(db_to_position(db)) == pytest.approx(db, abs=1e-6)


def test_bounds() -> None:
    assert db_to_position(-200) == 0.0
    assert db_to_position(float("nan")) == 0.0
    assert db_to_position(50) == 1.0
    assert position_to_db(-1) == MIN_DB
    assert position_to_db(2) == MAX_DB


def test_monotonic() -> None:
    pts = [position_to_db(i / 1000) for i in range(1001)]
    assert pts == sorted(pts)
