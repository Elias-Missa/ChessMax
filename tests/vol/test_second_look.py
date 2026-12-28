"""The second look: lines played on to a quiet end, for the moves that cost something."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import chess
import pytest

from chess_vol.analyze import analyze_pgn
from chess_vol.second_look import FULL, QUICK, Look, compare, look_again, play_out, wanted

from .conftest import FakeEngine, make_info

START = chess.STARTING_FEN
QUIET = "Nf3 Nf6 Nc3 Nc6 Bb5 Bb4 O-O O-O d3 d6 Bg5 Bg4".split()


def line_from(fen: str, sans: list[str]) -> list[chess.Move]:
    board, out = chess.Board(fen), []
    for san in sans:
        out.append(board.push_san(san))
    return out


def lines(book: dict[str, list[str]], cp: int = 0) -> FakeEngine:
    """An engine that knows a line from some positions and nothing about others."""

    def produce(board: chess.Board, depth: int, multipv: int) -> list[dict[str, Any]]:
        sans = book.get(board.fen())
        return [make_info(cp=cp, pv=line_from(board.fen(), sans), turn=board.turn)] if sans else []

    return FakeEngine(producer=produce)


def reached(fen: str, sans: list[str]) -> str:
    board = chess.Board(fen)
    for move in line_from(fen, sans):
        board.push(move)
    return board.fen()


def test_a_line_is_searched_from_after_its_first_move_and_ends_when_it_is_quiet() -> None:
    engine = lines({reached(START, ["e4"]): ["e5", *QUIET]})
    line = play_out(engine, START, "e2e4", depth=12)
    assert line == ["e4", "e5", *QUIET[:8]]  # ten half-moves, and nothing was taken
    assert engine.calls == [(reached(START, ["e4"]), 12, 1)]


def test_a_line_that_stops_in_an_exchange_is_searched_on() -> None:
    first = "e5 Nf3 Nc6 Bb5 a6 Bxc6 dxc6 Nxe5 Qd4 Nf3".split()
    then = "Qxe4+ Qe2 Qxe2+ Kxe2 Bg4 d3 Nf6 Be3 O-O-O".split()
    middle = reached(START, ["e4", *first])
    engine = lines({reached(START, ["e4"]): first, middle: then})
    line = play_out(engine, START, "e2e4", depth=16)
    assert line == ["e4", *first, *then[:8]]  # four calm half-moves after Kxe2
    assert [depth for _, depth, _ in engine.calls] == [16, 12]


def test_a_line_ends_with_the_game_or_when_the_engine_has_nothing_to_add() -> None:
    mate = "rnbqkbnr/pppp1ppp/8/4p3/6P1/5P2/PPPPP2P/RNBQKBNR b KQkq - 0 2"
    assert play_out(lines({}), mate, "d8h4", depth=12) == ["Qh4#"]
    engine = lines({})
    assert play_out(engine, START, "e2e4", depth=12) == ["e4"]
    assert engine.call_count == 1


def test_a_quick_review_looks_again_at_mistakes_and_a_full_one_at_inaccuracies() -> None:
    assert (wanted(10), wanted(18)) == (QUICK, FULL)
    assert QUICK.least > FULL.least and QUICK.depth < FULL.depth
    assert not QUICK.compares and FULL.compares


def ply(fen: str, san: str, best: str | None, *, answer: str | None = None, again: Any = None) -> Any:
    board = chess.Board(fen)

    def top(board: chess.Board, move: str | None) -> list[Any]:
        return [SimpleNamespace(
            uci=board.parse_san(move).uci(), pv_san=[move], mate=None, eval_cp=0,
        )] if move else []

    move = board.parse_san(san)
    after = board.copy(stack=False)
    after.push(move)
    return SimpleNamespace(
        fen_before=fen, fen_after=after.fen(), san=san, move_uci=move.uci(), eval_cp=0,
        volatility=SimpleNamespace(top_lines=top(board, best)),
        answer=next(iter(top(after, answer)), None), again=again, positions=None,
    )


@pytest.mark.parametrize("engines", [1, 3])
def test_only_moves_that_lost_enough_and_were_not_looked_at_yet(engines: int) -> None:
    done = (["Nf3"], ["Nf6"])
    plies = [
        ply(START, "e4", "d4"),
        ply(reached(START, ["e4"]), "e5", "c5"),
        ply(reached(START, ["e4", "e5"]), "Ke2", "Nf3", again=done),
        ply(reached(START, ["e4", "e5", "Ke2"]), "Ke7", "Nf6"),
        ply(reached(START, ["e4", "e5", "Ke2", "Ke7"]), "a3", "Nf3", answer="d5"),
    ]
    pool = [lines({}) for _ in range(engines)]
    look_again(plies, [12.0, 4.0, 40.0, None, 30.0], pool, Look(12, least=10, compares=False))
    # The answer to a move is the next ply's best line; the last move carries its own.
    assert [p.again for p in plies] == [(["d4"], ["c5"]), None, done, None, (["Nf3"], ["d5"])]


def test_the_last_move_is_explained_with_its_own_answer() -> None:
    pgn = '[Result "*"]\n\n1. e4 e5 2. Nf3 Qh4 *\n'
    end = reached(START, ["e4", "e5", "Nf3", "Qh4"])

    def produce(board: chess.Board, depth: int, multipv: int) -> list[dict[str, Any]]:
        if board.fen() == end:
            return [make_info(cp=900, pv=line_from(end, ["Nxh4", "Nf6"]), turn=board.turn)]
        if board.fen() == reached(end, ["Nxh4"]):
            return [make_info(cp=-900, pv=line_from(board.fen(), ["Nf6", "Nc3"]), turn=board.turn)]
        best = {"w": "Nf3", "b": "Nc6"}["w" if board.turn else "b"]
        move = next((m for m in board.legal_moves if board.san(m) == best), next(iter(board.legal_moves)))
        return [make_info(cp=0, pv=[move], turn=board.turn)]

    last = analyze_pgn(pgn, FakeEngine(producer=produce), depth=10, multipv=3)[-1]
    assert last.answer is not None and last.answer.san == "Nxh4"
    assert last.review is not None and last.review.classification == "blunder"
    assert last.review.coach.startswith("It leaves the queen on h4 undefended: Nxh4. Nc6 was better.")


class TestCompare:
    """Two positions to choose between, for a mistake that has no short reason."""

    BETTER = "Nf3 Nc6 Bb5 a6 Ba4 Nf6".split()
    PLAYED = "Ke2 Nf6 d3 Nc6 Nf3 d6".split()
    FEN = reached(START, ["e4", "e5"])

    def compare(self, chances: dict[int, tuple[int, int]]) -> tuple[Any, FakeEngine]:
        """``chances`` maps half-moves to White's score after the better and the played line."""

        def produce(board: chess.Board, depth: int, multipv: int) -> list[dict[str, Any]]:
            for moves, scores in chances.items():
                for line, white in zip((self.BETTER, self.PLAYED), scores, strict=True):
                    if board.fen() == reached(self.FEN, line[:moves]):
                        return [make_info(cp=white if board.turn else -white, turn=board.turn)]
            raise AssertionError(f"not a position to compare: {board.fen()}")

        move = ply(self.FEN, "Ke2", "Nf3", again=(self.BETTER, self.PLAYED[1:]))
        engine = FakeEngine(producer=produce)
        return compare(engine, move, depth=16), engine

    def test_both_lines_are_followed_for_the_same_number_of_moves(self) -> None:
        found, _ = self.compare({4: (60, -200)})
        assert (found["kind"], found["moves"]) == ("positions", 4)
        assert found["better"]["line"] == self.BETTER[:4]
        assert found["played"]["line"] == self.PLAYED[:4]
        assert found["better"]["fen"] == reached(self.FEN, self.BETTER[:4])
        # The chances are those of the player who moved.
        assert found["better"]["chance"] > 0.5 > found["played"]["chance"]

    def test_a_pair_that_is_not_as_far_apart_as_a_mistake_is_passed_over(self) -> None:
        found, engine = self.compare({4: (30, 0), 5: (30, 10), 6: (100, -200)})
        assert found["moves"] == 6
        assert {depth for _, depth, _ in engine.calls} == {16}
        assert self.compare({4: (30, 0), 5: (30, 10), 6: (0, 20)})[0] is None
