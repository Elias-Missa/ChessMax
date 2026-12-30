"""The moments of the rules, on boards small enough to check by eye."""

import chess
import pytest

from core.rules import RULES, moments


@pytest.mark.parametrize("fen, retakes, expected", [
    # Nothing touches anything.
    ("4k3/8/8/8/8/8/4P3/4K3 w - - 0 1", None, set()),
    # The pawn attacks a guarded knight: worth more, so it looks free. Black could take the pawn with it.
    ("4k3/8/4p3/3n4/4P3/8/8/4K3 w - - 0 1", None, {"free"}),
    # Taking back on that square is no decision.
    ("4k3/8/4p3/3n4/4P3/8/8/4K3 w - - 0 1", chess.D5, set()),
    # A rook attacks a guarded pawn: nothing is free.
    ("4k3/2p5/3p4/8/8/8/8/3RK3 w - - 0 1", None, set()),
    # The same pawn without its guard.
    ("4k3/8/3p4/8/8/8/8/3RK3 w - - 0 1", None, {"free"}),
    # Black's rook could take the bishop, and the bishop has a check on b3.
    ("r5k1/8/8/8/B7/8/8/6K1 w - - 0 1", None, {"threatened", "check"}),
])
def test_moments(fen, retakes, expected):
    found = moments(chess.Board(fen), retakes)
    assert expected <= found and found <= expected | {"checked"}, found


def test_a_check_that_only_loses_the_piece_is_no_moment():
    # Bb5+ and Bg6+ are both taken by a pawn. Without the one on h7, Bg6+ stands.
    assert "check" not in moments(chess.Board("4k3/7p/p7/8/8/3B4/8/4K3 w - - 0 1"))
    assert "check" in moments(chess.Board("4k3/8/p7/8/8/3B4/8/4K3 w - - 0 1"))


def test_in_check_only_the_own_chances_count():
    assert not moments(chess.Board("4k3/8/8/8/8/8/4r3/R3K3 w Q - 0 1")) & {"threatened", "checked"}


def test_a_moment_is_the_same_whichever_side_has_it():
    for fen in ("r1bqkbnr/pppp1ppp/2n5/4p3/2B1P3/5Q2/PPPP1PPP/RNB1K1NR b KQkq - 0 3",
                "r2qk2r/ppp2pp1/2n5/3pp1N1/4N3/3PP1p1/PPP1B1P1/R2QR1K1 b kq - 0 1"):
        board = chess.Board(fen)
        assert moments(board) == moments(board.mirror())


def test_the_skills_exist():
    from server.chooser import AREAS

    assert {r.skill for r in RULES.values()} <= set(AREAS)
