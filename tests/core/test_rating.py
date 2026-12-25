import pytest

from core.rating import Glicko, after_idle, update


def test_glickmans_worked_example() -> None:
    """The paper's own numbers: 1500/200 beats 1400, loses to 1550 and 1700."""

    out = update(Glicko(1500, 200, 0.06), [(1400, 30, 1), (1550, 100, 0), (1700, 300, 0)])
    assert out.rating == pytest.approx(1464.06, abs=0.05)
    assert out.rd == pytest.approx(151.52, abs=0.05)
    assert out.volatility == pytest.approx(0.05999, abs=1e-4)


def test_a_new_player_moves_faster_than_a_settled_one() -> None:
    new = update(Glicko(1500, 350), [(1500, 75, 1)]).rating - 1500
    settled = update(Glicko(1500, 60), [(1500, 75, 1)]).rating - 1500
    assert new > 5 * settled > 0


def test_time_away_adds_doubt_not_points() -> None:
    later = after_idle(Glicko(1700, 60), 365)
    assert later.rating == 1700
    assert 60 < later.rd <= 350
