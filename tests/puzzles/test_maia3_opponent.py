"""Opponents above 1900 are Maia-3 at that Elo; 1900 and below stay Maia-1."""

from __future__ import annotations

import chess
import pytest

from server import maia

START_FEN = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"


class FakeMaia3:
    def __init__(self) -> None:
        self.calls: list[int] = []

    def __call__(self, fen: str, rating: int, moves: list[chess.Move]) -> dict[chess.Move, float]:
        self.calls.append(rating)
        return {move: (1.0 if move.uci() == "e2e4" else 0.0) for move in moves}


@pytest.fixture
def fake_maia3(monkeypatch: pytest.MonkeyPatch) -> FakeMaia3:
    fake = FakeMaia3()
    monkeypatch.setattr(maia, "_maia3_policy", lambda: fake)
    monkeypatch.setattr(maia, "_maia3_installed", lambda: True)
    return fake


def test_ratings_keep_maia1_and_add_maia3_rungs() -> None:
    assert maia.MAIA1_RATINGS == (1100, 1300, 1500, 1700, 1900)
    assert maia.MAIA3_RATINGS == (2000, 2100, 2200, 2300, 2400, 2500, 2600)
    assert set(maia.FALLBACK_SPREAD_CP) == set(maia.MAIA_RATINGS)
    assert maia.normalize_maia_rating(2240) == 2200
    assert maia.normalize_maia_rating(3000) == 2600
    assert maia.normalize_maia_rating(1820) == 1900


def test_high_rating_plays_maia3_at_that_elo(fake_maia3: FakeMaia3) -> None:
    move, engine = maia.best_move(START_FEN, 2400)

    assert (move, engine) == ("e2e4", "maia")
    assert fake_maia3.calls == [2400]


def test_maia3_failure_falls_back_to_stockfish(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(maia, "_maia3_installed", lambda: True)
    monkeypatch.setattr(maia, "_maia3_policy", lambda: (lambda fen, rating, moves: {}))
    monkeypatch.setattr(
        maia, "analyze", lambda fen, depth, multipv: {"top_moves": [{"move": "d2d4", "eval": 30}]}
    )

    assert maia.best_move(START_FEN, 2600) == ("d2d4", "stockfish")


def test_policy_top_k_stays_on_maia1_nets() -> None:
    assert maia.MaiaPolicyEngine(net=2500)._rating == 1900
