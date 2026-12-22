"""Stored reviews: one per game, graded by version, from the right side."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import chess
import pytest

from server import db, when
from server.reviews import (
    GRADING_VERSION,
    analyze_and_store,
    create_pending_review,
    ensure_graded,
    find_review,
    regrade_review,
    upsert_game,
)
from tests.vol.conftest import FakeEngine, make_info


def _engine() -> FakeEngine:
    """White's a-pawn moves lose the queen's worth; everything else is level."""

    def produce(board: chess.Board, depth: int, multipv: int) -> list[dict[str, Any]]:
        bad = board.piece_at(chess.A4) == chess.Piece.from_symbol("P")
        value = (900 if board.turn == chess.BLACK else -900) if bad else 0
        moves = sorted(board.legal_moves, key=lambda m: m.uci() == "a2a4")[:multipv]
        return [
            make_info(value, multipv=i + 1, pv=[m], turn=board.turn)
            for i, m in enumerate(moves)
        ]

    return FakeEngine(producer=produce)


@pytest.fixture
def connection(tmp_path: Path):
    conn = db.connect(tmp_path / "g.db")
    conn.execute("INSERT INTO users (username) VALUES ('u')")
    conn.commit()
    yield conn
    conn.close()


def _review(connection, pgn: str, color: str, *, game_id: str = "g", tier: str = "shallow") -> str:
    upsert_game(connection, game_id=game_id, source="pgn", pgn=pgn, meta={})
    review_id = create_pending_review(
        connection, user_id=1, game_id=game_id, user_color=color, depth_tier=tier
    )
    analyze_and_store(
        connection, review_id=review_id, pgn=pgn, user_color=color,
        depth_tier=tier, engine=_engine(),
    )
    return review_id


PGN = '[White "a"]\n[Black "b"]\n[Result "0-1"]\n\n1. e4 e5 2. a4 d5 3. h3 h6 0-1'


def _moves(connection, review_id: str) -> list[Any]:
    return connection.execute(
        "SELECT * FROM review_moves WHERE review_id = ? ORDER BY ply", (review_id,)
    ).fetchall()


def test_the_same_game_from_the_other_side(connection) -> None:
    review_id = _review(connection, PGN, "white")
    white = dict(connection.execute("SELECT * FROM reviews").fetchone())
    assert white["loss_type"] == "cliff" and white["total_loss"] > 30

    assert regrade_review(connection, review_id, user_color="black")
    black = dict(connection.execute("SELECT * FROM reviews").fetchone())
    assert black["user_color"] == "black" and black["loss_type"] is None
    assert black["total_loss"] < 1 and black["accuracy"] > white["accuracy"]
    assert [m["is_user_move"] for m in _moves(connection, review_id)] == [0, 1] * 3


def test_black_to_move_first_is_read_from_the_position(connection) -> None:
    fen = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
    pgn = f'[SetUp "1"]\n[FEN "{fen}"]\n[Result "*"]\n\n1... e5 2. a4 d5 *'
    review_id = _review(connection, pgn, "white")
    rows = _moves(connection, review_id)
    assert [m["is_user_move"] for m in rows] == [0, 1, 0]
    assert rows[1]["classification"] == "blunder"


def test_old_grades_are_brought_up_to_date_without_an_engine(connection) -> None:
    review_id = _review(connection, PGN, "white")
    before = [tuple(m)[1:] for m in _moves(connection, review_id)]
    connection.execute("UPDATE reviews SET grading_version = NULL, loss_type = 'bleed'")
    connection.execute("UPDATE review_moves SET classification = 'good', delta_w = 3, phase = 'x'")
    assert ensure_graded(connection, [review_id]) == 1
    assert [tuple(m)[1:] for m in _moves(connection, review_id)] == before
    row = connection.execute("SELECT * FROM reviews").fetchone()
    assert row["grading_version"] == GRADING_VERSION and row["loss_type"] == "cliff"
    assert ensure_graded(connection, [review_id]) == 0


def test_a_game_reviewed_twice_counts_once(connection) -> None:
    _review(connection, PGN, "white")
    full = _review(connection, PGN, "white", tier="full")
    rows = connection.execute("SELECT review_id FROM best_reviews").fetchall()
    assert [r["review_id"] for r in rows] == [full]


def test_stored_details_hold_real_evaluations(connection) -> None:
    review_id = _review(connection, PGN, "white")
    blunder = json.loads(_moves(connection, review_id)[2]["detail"])
    assert blunder["eval_cp"] == 0 and blunder["eval_after_cp"] == -900


def test_a_lost_game_is_named_only_when_lost(connection) -> None:
    won = PGN.replace("0-1", "1-0")
    review_id = _review(connection, won, "white")
    assert find_review(connection, user_id=1, game_id="g", depth_tier="shallow")["loss_type"] is None
    assert review_id


@pytest.mark.parametrize(
    ("meta", "headers", "expected"),
    [
        ({"end_time": 1717243200}, "", "2024-06-01T12:00:00Z"),
        ({"date": "2024-06-01"}, '[EndDate "2024.06.01"]\n[EndTime "12:34:56 GMT+0000"]',
         "2024-06-01T12:34:56Z"),
        ({}, '[UTCDate "2024.06.01"]\n[UTCTime "10:00:00"]\n[EndDate "2024.06.01"]\n'
             '[EndTime "03:34:56 PDT"]', "2024-06-01T10:00:00Z"),
        ({"date": "2024-06-01"}, "", "2024-06-01"),
        ({}, '[Date "????.??.??"]', None),
    ],
)
def test_when_a_game_was_played(meta: dict[str, Any], headers: str, expected: str | None) -> None:
    assert when.played_at(meta, headers) == expected


def test_a_bare_date_has_no_hour() -> None:
    assert when.parse("2024-06-01") is None
    assert when.parse("2024-06-01T12:00:00Z").hour == 12
