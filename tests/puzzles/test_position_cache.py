"""Zobrist position_cache hit/miss around CachingEngine."""

from __future__ import annotations

from typing import Any

import chess

from server import db
from server.position_cache import CachingEngine, get_features, put_features
from tests.vol.conftest import FakeEngine, make_info


def _producer(board: chess.Board, depth: int, multipv: int) -> list[dict[str, Any]]:
    moves = list(board.legal_moves)[: max(1, multipv)]
    return [
        make_info(50 - i * 10, multipv=i + 1, pv=[m], turn=board.turn)
        for i, m in enumerate(moves)
    ]


def test_put_get_roundtrip(tmp_path) -> None:
    conn = db.connect(tmp_path / "c.db")
    board = chess.Board()
    features = {
        "lines": [
            {"multipv": 1, "cp": 20, "mate": None, "pv": ["e2e4"]},
        ]
    }
    put_features(conn, board, depth=12, multipv=3, features=features)
    got = get_features(conn, board, depth=12, multipv=3)
    assert got == features
    assert get_features(conn, board, depth=14, multipv=3) is None


def test_caching_engine_hit_miss(tmp_path) -> None:
    conn = db.connect(tmp_path / "c.db")
    inner = FakeEngine(producer=_producer)
    cached = CachingEngine(inner, conn)
    board = chess.Board()

    first = cached.analyse(board, depth=10, multipv=2)
    assert cached.misses == 1
    assert cached.hits == 0
    assert len(first) >= 1
    calls = len(inner.calls)

    second = cached.analyse(board, depth=10, multipv=2)
    assert cached.hits == 1
    assert cached.misses == 1
    assert len(inner.calls) == calls  # no second engine call
    assert second[0]["pv"][0].uci() == first[0]["pv"][0].uci()


def test_another_engine_version_does_not_reuse_the_answers(tmp_path) -> None:
    conn = db.connect(tmp_path / "c.db")
    old, new = FakeEngine(producer=_producer), FakeEngine(producer=_producer)
    old.version, new.version = "Stockfish 16", "Stockfish 17"
    CachingEngine(old, conn).analyse(chess.Board(), depth=10, multipv=2)
    upgraded = CachingEngine(new, conn)
    upgraded.analyse(chess.Board(), depth=10, multipv=2)
    assert (upgraded.hits, upgraded.misses) == (0, 1)


def test_draw_clock_and_known_repetitions_are_part_of_the_search(tmp_path):
    conn = db.connect(tmp_path / "clock.db")
    cached = CachingEngine(FakeEngine(producer=_producer), conn)
    rook = chess.Board("7k/8/8/8/8/8/4K3/R7 w - - 0 60")
    cached.analyse(rook)
    rook.halfmove_clock = 99
    cached.analyse(rook)
    assert (cached.hits, cached.misses) == (0, 2)

    game = chess.Board()
    for move in ["g1f3", "g8f6", "f3g1", "f6g8"] * 2:
        game.push_uci(move)
    assert game.is_repetition(3)
    cached.analyse(game)
    cached.analyse(chess.Board(game.fen()))
    assert (cached.hits, cached.misses) == (0, 4)
    cached.analyse(game.copy())
    assert cached.hits == 1

    # A pawn move resets the clock and makes the earlier history irrelevant.
    game.push_uci("e2e4")
    cached.analyse(game)
    cached.analyse(chess.Board(game.fen()))
    assert (cached.hits, cached.misses) == (2, 5)
