from __future__ import annotations

import chess
import pytest

from core.lines import Balance, at_end, lasting, quiet_points, replay


def read(fen: str, *sans: str) -> list[Balance]:
    board = chess.Board(fen)
    return quiet_points(board, replay(board, sans), board.turn)


RUY_LOPEZ = "r1bqkbnr/1ppp1ppp/p1n5/1B2p3/4P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 0 4"


def test_the_middle_of_an_exchange_says_nothing() -> None:
    assert read(RUY_LOPEZ, "Bxc6") == []  # it can be taken back
    even = read(RUY_LOPEZ, "Bxc6", "dxc6")
    assert [(p.at, p.points, p.won, p.lost) for p in even] == [(2, 0, (), ())]


@pytest.mark.parametrize(("fen", "line", "words"), [
    ("5rk1/8/6N1/8/8/8/8/4K3 w - - 0 1", ("Nxf8", "Kxf8"), "a rook for a knight"),
    ("4k3/8/8/3pP3/8/8/8/4K3 w - d6 0 2", ("exd6",), "a pawn"),  # taken in passing
    ("r3k3/8/8/1N6/8/8/8/4K3 w - - 0 1", ("Nc7+", "Kd7", "Nxa8"), "a rook"),
    ("4k3/pp6/8/N7/8/8/8/R3K3 w - - 0 1", ("Nxb7", "Kd7", "Rxa7"), "two pawns"),
    ("8/P7/8/8/8/8/7k/2K5 w - - 0 1", ("a8=Q",), "a new queen"),
])
def test_what_was_won_is_named_as_it_stands_on_the_board(fen: str, line: tuple[str, ...], words: str) -> None:
    assert str(read(fen, *line)[-1]) == words


def test_a_new_queen_that_is_taken_again_was_only_a_pawn() -> None:
    end = read("7r/P7/8/8/8/8/7k/2K5 w - - 0 1", "a8=Q", "Rxa8")[-1]
    assert (end.won, end.lost, end.points) == ((), ("pawn",), -1)
    assert str(end.turned()) == "a pawn"


def test_taking_back_a_piece_that_has_just_taken_wins_nothing() -> None:
    board = chess.Board(RUY_LOPEZ)
    board.push_san("Bxc6")
    back, away = replay(board, ("dxc6", "Nxe5")), replay(board, ("h6", "Bxb7", "Bxb7"))
    assert str(quiet_points(board, back, chess.BLACK, paid=chess.C6)[-1].turned()) == "a pawn"
    # Once it has moved on, it is a piece like any other.
    assert str(quiet_points(board, away, chess.BLACK, paid=chess.C6)[-1]) == "a bishop for a pawn"


def test_a_check_is_not_a_quiet_moment() -> None:
    assert [p.at for p in read("r3k3/8/8/1N6/8/8/8/4K3 w - - 0 1", "Nc7+", "Kd7", "Nxa8", "Kc8")] == [3, 4]


def test_only_a_gain_that_stays_counts_from_where_it_first_stood() -> None:
    line = [
        Balance(1, ("knight",), ()), Balance(3, (), ()), Balance(5, ("rook",), ()),
        Balance(8, ("rook",), ("pawn",)), Balance(9, ("rook",), ()),
    ]
    assert lasting(line) == Balance(5, ("rook",), ("pawn",), until=8)
    assert lasting(line, least=5) == Balance(9, ("rook",), (), until=9)
    assert lasting(line, within=4) is None
    assert at_end(line, 4) == line[1] and at_end(line, 0) is None
