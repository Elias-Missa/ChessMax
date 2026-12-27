"""Tests for stable game identity helpers."""

from __future__ import annotations

from server import game_identity

PGN = """
[Event "Test"]
[White "Alice"]
[Black "Bob"]
[Result "1-0"]

1. e4 e5 2. Nf3 Nc6 3. Bb5 a6 *
"""


def test_chesscom_from_url() -> None:
    assert game_identity.chesscom_game_id(
        "https://www.chess.com/game/live/123456789"
    ) == "chesscom:123456789"


def test_chesscom_from_meta_uuid() -> None:
    assert game_identity.chesscom_game_id({"game_id": "aabbccdd-eeff-0011"}) == (
        "chesscom:aabbccdd-eeff-0011"
    )


def test_pgn_hash_stable() -> None:
    a = game_identity.pgn_san_hash(PGN)
    b = game_identity.pgn_san_hash(PGN.replace("1. e4 e5", "1. e4 {[%clk 0:03:00]} e5"))
    assert a == b
    assert a.startswith("pgn:")


def test_result_from_chesscom() -> None:
    assert (
        game_identity.result_from_chesscom(
            {"white_result": "win", "black_result": "checkmated"}
        )
        == "1-0"
    )
    assert (
        game_identity.result_from_chesscom(
            {"white_result": "resigned", "black_result": "win"}
        )
        == "0-1"
    )


def test_a_chesscom_game_without_an_id_is_identified_by_its_moves() -> None:
    other = PGN.replace("3. Bb5 a6", "3. Bc4 Bc5")
    ids = {
        game_identity.resolve_game_id(source="chesscom", pgn=pgn, meta=meta)
        for pgn in (PGN, other)
        for meta in ({}, {"white_username": "Alice"})
    }
    assert len(ids) == 2
    assert all(i.startswith("pgn:") for i in ids)
    assert game_identity.resolve_game_id(source="lichess", pgn=PGN) in ids


def test_set_up_positions_with_the_same_moves_are_different_games() -> None:
    def game(fen: str) -> str:
        return f'[SetUp "1"]\n[FEN "{fen}"]\n\n1. Kd2 Kd7 *'

    a = game_identity.pgn_san_hash(game("4k3/8/8/8/8/8/4P3/4K3 w - - 0 1"))
    b = game_identity.pgn_san_hash(game("4k3/8/8/8/8/8/3P4/4K3 w - - 0 1").replace("Kd2", "Ke2"))
    c = game_identity.pgn_san_hash(game("4k3/7p/8/8/8/8/4P3/4K3 w - - 0 1"))
    assert len({a, b, c}) == 3


def test_pgn_identity_preserves_clock_data_and_original_owner():
    def key(pgn, uid):
        return game_identity.resolve_game_id(source="pgn", pgn=pgn, user_id=uid)

    clock = PGN.replace("1. e4 e5", "1. e4 {[%clk 0:03:00]} e5")
    assert key(clock, 1) != key(PGN, 1)
    assert key(PGN, 2) != key(PGN, 1)
    assert key(PGN, 2) == key(PGN.replace("\n", "\r\n"), 2)
