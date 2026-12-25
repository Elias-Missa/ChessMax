"""Guess the Elo: how its games are made. The duel itself is in test_duels.py."""

from __future__ import annotations

import random

import chess

from server import guess_elo


def _uniform_policy(fen: str, elo: int, moves: list[chess.Move]) -> dict[chess.Move, float]:
    if not moves:
        return {}
    p = 1.0 / len(moves)
    return {m: p for m in moves}


def test_generate_elo_game_produces_valid_pgn() -> None:
    rng = random.Random(3)
    pgn, plies = guess_elo.generate_elo_game(_uniform_policy, 1500, rng=rng, max_plies=20)
    assert plies > 0
    moves = guess_elo.game_moves_san(pgn)
    assert len(moves) == plies
    # The PGN must be replayable.
    import io
    import chess.pgn

    game = chess.pgn.read_game(io.StringIO(pgn))
    assert game is not None
    board = game.board()
    for mv in game.mainline_moves():
        assert mv in board.legal_moves
        board.push(mv)


# --------------------------------------------------------------------------- #
# Duel flow + matchmaking (in-memory DB)                                        #
# --------------------------------------------------------------------------- #


def test_a_generated_game_does_not_name_its_rating() -> None:
    pgn, _ = guess_elo.generate_elo_game(_uniform_policy, 1700, rng=random.Random(1), max_plies=8)
    assert "1700" not in pgn and "Maia" not in pgn


def test_more_ratings_than_five() -> None:
    assert len(guess_elo.ratings_for(object())) == 9
