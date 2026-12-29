"""The endgame lessons: every text can be shown, and every test board can be judged."""

from __future__ import annotations

import chess
import pytest

from core import lessons
from core.positions import check_searchable

KEYS = list(lessons.lessons())


def test_there_are_ten_with_a_game_and_enough_boards_for_both_tests() -> None:
    assert len(KEYS) == 10
    for key in KEYS:
        assert len(lessons.questions(key)) >= 40 and lessons.game(key)["asks"]
        assert 0 < lessons.seen(key)["spoiled"] < lessons.seen(key)["games"]


@pytest.mark.parametrize("key", KEYS)
def test_every_step_can_be_played_and_was_checked(key: str) -> None:
    lesson = lessons.lessons()[key]
    for step in lesson["steps"]:
        board = chess.Board(step["fen"])
        check_searchable(board)
        known = lessons.checked()[lessons.board_of(step["fen"])]
        assert known["result"] == step["result"]
        if "ask" in step:
            assert board.turn == chess.Board(lesson["drill"]["fen"]).turn  # the page shows this side
            assert board.parse_san(step["best"]).uci() in known["keeps"] and step["after"]
        for san in step.get("moves", "").split():
            board.push_san(san)
        assert all(square in chess.SQUARE_NAMES for square in step.get("marks", []))
    assert lesson["drill"]["goal"] in ("queen", "take", "hold")


@pytest.mark.parametrize("key", KEYS)
def test_a_test_board_is_about_its_lesson_and_has_right_and_wrong_moves(key: str) -> None:
    boards = set()
    for question in lessons.questions(key):
        board = chess.Board(question["fen"])
        legal = {move.uci() for move in board.legal_moves}
        assert key in lessons.about(board) and lessons.asks(key, board, question["result"])
        assert question["best"] in question["keeps"] and set(question["keeps"]) < legal
        assert not set(question["replies"]) & set(question["keeps"])
        for move, reply in question["replies"].items():
            after = board.copy()
            after.push_uci(move)
            assert chess.Move.from_uci(reply) in after.legal_moves
        boards.add(lessons.same_board(question["fen"]))
    assert len(boards) == len(lessons.questions(key))  # not even mirrored


@pytest.mark.parametrize("key", KEYS)
def test_no_test_board_is_shown_in_a_lesson(key: str) -> None:
    shown = {lessons.same_board(step["fen"]) for one in lessons.lessons().values() for step in one["steps"]}
    shown |= {lessons.same_board(one["drill"]["fen"]) for one in lessons.lessons().values()}
    game = lessons.game(key)
    board = chess.Board(game["fen"])
    for move in game["moves"]:
        shown.add(lessons.same_board(board.fen()))
        board.push_uci(move)
    assert not shown & {lessons.same_board(q["fen"]) for one in KEYS for q in lessons.questions(one)}


def test_a_mirrored_board_is_the_same_board() -> None:
    fen = "8/8/4k3/4P3/4K3/8/8/8 b - - 0 1"
    board = chess.Board(fen)
    assert lessons.same_board(fen) == lessons.same_board(board.mirror().fen())
    assert lessons.same_board(fen) == lessons.same_board("8/8/3k4/3P4/3K4/8/8/8 b - - 0 1")
    assert lessons.same_board(fen) != lessons.same_board("8/8/4k3/4P3/4K3/8/8/8 w - - 0 1")
    assert lessons.about(chess.Board()) == []
