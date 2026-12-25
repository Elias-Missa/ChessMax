"""Heuristic tactic tags + missed_tactics metric."""

from __future__ import annotations

import json

import chess

from server.insights_metrics import _compute_missed_tactics
from server.tactic_tags import tag_tactics


def test_fork_tag_on_knight_fork() -> None:
    # Ne6-c7 forks king on e8 and rook on a8
    board = chess.Board("r3k3/8/4N3/8/8/8/8/4K3 w - - 0 1")
    tags = tag_tactics(board, "e6c7")
    assert "fork" in tags


def test_pin_tag() -> None:
    # Ra1-e1 pins Ne7 to the king on the e-file
    before = chess.Board("4k3/4n3/8/8/8/8/8/R6K w - - 0 1")
    tags = tag_tactics(before, "a1e1")
    assert "pin" in tags


def test_no_tags_for_quiet_developing_move() -> None:
    board = chess.Board()
    tags = tag_tactics(board, "g1f3")
    assert tags == []


def test_missed_tactics_crosses_findability() -> None:
    moves_by_review = {
        "r1": [
            {
                "is_user_move": 1,
                "tactic_tags": json.dumps(["fork", "pin"]),
                "findability": 75,
                "delta_w": 20.0,
            },
            {
                "is_user_move": 1,
                "tactic_tags": json.dumps(["fork"]),
                "findability": 40,
                "delta_w": 12.0,
            },
            {
                "is_user_move": 0,
                "tactic_tags": json.dumps(["skewer"]),
                "findability": 90,
                "delta_w": 5.0,
            },
        ]
    }
    out = _compute_missed_tactics(moves_by_review)
    tags = {row["tag"]: row for row in out["tags"]}
    assert tags["fork"]["n"] == 2
    assert tags["fork"]["high_findability_n"] == 1
    assert tags["pin"]["n"] == 1
    assert "skewer" not in tags


def test_a_defended_equal_piece_is_not_a_fork_target() -> None:
    # Nd5 attacks a knight and a bishop, both defended: a fine move, not a fork.
    board = chess.Board("r2qk3/pp3p2/1n2pb2/8/8/2N5/8/4K3 w - - 0 1")
    assert "fork" not in tag_tactics(board, "c3e4")


def test_the_main_line_can_disprove_a_fork() -> None:
    board = chess.Board("r3k3/8/4N3/8/8/8/8/4K3 w - - 0 1")
    won = ["e6c7", "e8d7", "c7a8", "d7d6"]
    nothing = ["e6c7", "e8d7", "e1e2", "d7c7"]
    assert "fork" in tag_tactics(board, "e6c7", pv_uci=won)
    assert "fork" not in tag_tactics(board, "e6c7", pv_uci=nothing)


def test_back_rank_needs_the_main_line_to_mate() -> None:
    board = chess.Board("r5k1/5ppp/8/8/8/8/3R1PPP/3R2K1 w - - 0 1")
    assert "back_rank" not in tag_tactics(board, "d2d8")
    line = ["d2d8", "a8d8", "d1d8"]
    assert "back_rank" in tag_tactics(board, "d2d8", pv_uci=line)


def test_alternative_moves_are_not_read_as_a_line() -> None:
    """The second entry is a reply, so the engine's second choice must not fit."""

    board = chess.Board("6k1/5ppp/8/8/8/8/5PPP/1Q1R2K1 w - - 0 1")
    # Two alternatives for White: b1b8 cannot answer d1d2.
    assert "back_rank" not in tag_tactics(board, "d1d2", pv_uci=["d1d2", "b1b8"])


def test_overloaded_defender_follows_the_line() -> None:
    # The black queen guards both rooks. Rxd8+ Qxd8, Qxa5 wins one of them.
    board = chess.Board("3r2k1/2q2ppp/8/r7/8/8/Q4PPP/3R2K1 w - - 0 1")
    tags = tag_tactics(board, "d1d8", pv_uci=["d1d8", "c7d8", "a2a5", "d8a5"])
    assert "overloaded_defender" not in tags  # the queen still guards a5 from d8
    board = chess.Board("3r2k1/2q2ppp/8/8/2b5/8/2Q2PPP/3R2K1 w - - 0 1")
    tags = tag_tactics(board, "d1d8", pv_uci=["d1d8", "c7d8", "c2c4", "h7h6"])
    assert "overloaded_defender" in tags
    assert "deflection" not in tags


def test_an_in_between_move_needs_the_recapture_to_follow() -> None:
    # Black just took on c3. Rd8+ first, then bxc3.
    board = chess.Board("6k1/5pp1/7p/8/8/2n5/1P3PPP/3R2K1 w - - 0 1")
    line = ["d1d8", "g8h7", "b2c3", "h7g6"]
    assert "zwischenzug" in tag_tactics(board, "d1d8", last_uci="b5c3", pv_uci=line)
    assert "zwischenzug" not in tag_tactics(board, "d1d8", pv_uci=line)
