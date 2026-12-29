"""Endgame lessons: which endings each is about, and what the exact tables say.

``constants/lessons.json`` holds the texts, written by hand. ``lesson_positions.json``
is made by ``scripts/generate_lesson_positions.py``, which asks the endgame tables
about every position in both files, so nothing here needs an engine: a question is
stored with every move that keeps its result.

An ending is looked at from the side with more, called ``strong``, which is always
walking up the board; :func:`fits` turns the board for that.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

import chess

_CONSTANTS = Path(__file__).resolve().parent / "constants"
#: The letters of a side's pieces, in the order the tables are named by.
_ORDER = (chess.QUEEN, chess.ROOK, chess.BISHOP, chess.KNIGHT, chess.PAWN)
#: More men than this and it is none of the lessons' endings.
MOST_MEN = 5


@cache
def lessons() -> dict[str, dict[str, Any]]:
    """The lessons by key, in the order they are learned."""

    data = json.loads((_CONSTANTS / "lessons.json").read_text(encoding="utf-8"))
    return {one["key"]: one for one in data["lessons"]}


@cache
def _made() -> dict[str, Any]:
    return json.loads((_CONSTANTS / "lesson_positions.json").read_text(encoding="utf-8"))


def questions(key: str) -> list[dict[str, Any]]:
    """Positions to ask about: ``fen``, ``result`` for the side to move, ``keeps``."""

    return _made()["questions"][key]


def game(key: str) -> dict[str, Any]:
    """The tournament game that shows the lesson."""

    return _made()["games"][key]


def checked() -> dict[str, dict[str, Any]]:
    """What the tables said about every position in the texts, by board."""

    return _made()["checked"]


def seen(key: str) -> dict[str, int]:
    """In how many tournament games the task came up, and how many threw it away."""

    return _made()["seen"][key]


def board_of(fen: str) -> str:
    return " ".join(str(fen).split()[:3])


@cache
def _by_board() -> dict[str, dict[str, Any]]:
    return {
        board_of(q["fen"]): {**q, "lesson": key} for key, some in _made()["questions"].items() for q in some
    }


def question_at(fen: str) -> dict[str, Any] | None:
    """The stored question on this board. It knows every right move."""

    return _by_board().get(board_of(fen))


# --------------------------------------------------------------------------- #
# Which ending is it?                                                          #
# --------------------------------------------------------------------------- #


def _letters(board: chess.Board, color: chess.Color) -> str:
    return "K" + "".join(
        chess.piece_symbol(kind).upper() * len(board.pieces(kind, color)) for kind in _ORDER
    )


@dataclass(frozen=True)
class Ending:
    """A board with the strong side as White, walking up."""

    board: chess.Board
    material: str
    strong_to_move: bool

    @property
    def pawns(self) -> list[int]:
        return sorted(self.board.pieces(chess.PAWN, chess.WHITE))

    @property
    def their_pawns(self) -> list[int]:
        return sorted(self.board.pieces(chess.PAWN, chess.BLACK))

    @property
    def king(self) -> int:
        king = self.board.king(chess.WHITE)
        assert king is not None
        return king

    @property
    def their_king(self) -> int:
        king = self.board.king(chess.BLACK)
        assert king is not None
        return king


#: Every material the lessons know, strong side first.
MATERIAL = {
    "front": "KPvK", "opposition": "KPvK", "race": "KPvKP", "outside": "KPPvKP", "corner": "KBPvK",
    "bridge": "KRPvKR", "third_rank": "KRPvKR", "cut_off": "KRPvKR", "queen_pawn": "KQvKP",
    "rook_pawn": "KRvKP",
}


def ending(board: chess.Board) -> Ending | None:
    if chess.popcount(board.occupied) > MOST_MEN:
        return None
    white, black = _letters(board, chess.WHITE), _letters(board, chess.BLACK)
    known = set(MATERIAL.values())
    if f"{white}v{black}" in known:
        return Ending(board, f"{white}v{black}", board.turn == chess.WHITE)
    if f"{black}v{white}" in known:
        return Ending(board.mirror(), f"{black}v{white}", board.turn == chess.BLACK)
    return None


def _file(square: int) -> int:
    return chess.square_file(square)


def _rank(square: int) -> int:
    """1 to 8, as a player says it."""

    return chess.square_rank(square) + 1


def _edge(square: int) -> bool:
    return _file(square) in (0, 7)


def _passed(pawn: int, against: list[int], up: bool) -> bool:
    return not any(
        abs(_file(p) - _file(pawn)) <= 1 and ((_rank(p) > _rank(pawn)) if up else (_rank(p) < _rank(pawn)))
        for p in against
    )


def about(board: chess.Board) -> list[str]:
    """The lessons this board belongs to, whoever is to move."""

    e = ending(board)
    if e is None:
        return []
    keys = [key for key, material in MATERIAL.items() if material == e.material]
    return [key for key in keys if _SHAPE[key](e)]


def _race(e: Ending) -> bool:
    mine, theirs = e.pawns[0], e.their_pawns[0]
    return _passed(mine, [theirs], True) and _passed(theirs, [mine], False)


def _outside(e: Ending) -> bool:
    """One passed pawn far from the other two, which face each other."""

    theirs = e.their_pawns[0]
    far = [p for p in e.pawns if abs(_file(p) - _file(theirs)) >= 3 and _passed(p, [theirs], True)]
    near = [p for p in e.pawns if abs(_file(p) - _file(theirs)) <= 1 and _rank(p) < _rank(theirs)]
    return len(far) == 1 and len(near) == 1


def _corner(e: Ending) -> bool:
    """A rook's pawn whose last square the bishop cannot reach."""

    pawn, bishop = e.pawns[0], next(iter(e.board.pieces(chess.BISHOP, chess.WHITE)))
    last = chess.square(_file(pawn), 7)
    return _edge(pawn) and bool(chess.BB_SQUARES[last] & chess.BB_LIGHT_SQUARES) != bool(
        chess.BB_SQUARES[bishop] & chess.BB_LIGHT_SQUARES
    )


def _bridge(e: Ending) -> bool:
    """The pawn is one step from the end and its own king is in the way."""

    pawn = e.pawns[0]
    return _rank(pawn) == 7 and not _edge(pawn) and e.king == chess.square(_file(pawn), 7)


def _third_rank(e: Ending) -> bool:
    """The defending king is in front of a pawn that has not reached the sixth rank."""

    pawn = e.pawns[0]
    return (
        _rank(pawn) <= 5 and abs(_file(e.their_king) - _file(pawn)) <= 1 and _rank(e.their_king) >= 7
        and _rank(e.king) <= 6
    )


def _cut_off(e: Ending) -> bool:
    """The defending king is a file or more away from a pawn it would like to stop."""

    pawn = e.pawns[0]
    return not _edge(pawn) and 3 <= _rank(pawn) <= 6 and abs(_file(e.their_king) - _file(pawn)) >= 2


_SHAPE = {
    "front": lambda e: not _edge(e.pawns[0]) and e.strong_to_move,
    "opposition": lambda e: not _edge(e.pawns[0]) and not e.strong_to_move,
    "race": _race,
    "outside": _outside,
    "corner": _corner,
    "bridge": _bridge,
    "third_rank": _third_rank,
    "cut_off": _cut_off,
    "queen_pawn": lambda e: _rank(e.their_pawns[0]) == 2,
    "rook_pawn": lambda e: _rank(e.their_pawns[0]) <= 4,
}

#: Who is asked, and for which result (from the side to move).
ASKS = {
    "front": (True, ("win",)), "opposition": (False, ("draw",)), "race": (True, ("win", "draw")),
    "outside": (True, ("win",)), "corner": (False, ("draw",)), "bridge": (True, ("win",)),
    "third_rank": (False, ("draw",)), "cut_off": (True, ("win",)), "queen_pawn": (True, ("win",)),
    "rook_pawn": (True, ("win",)),
}


def asks(key: str, board: chess.Board, result: str) -> bool:
    """Whether this board can be a question of the lesson."""

    if key not in about(board):
        return False
    e = ending(board)
    strong, results = ASKS[key]
    return e is not None and e.strong_to_move == strong and result in results


def same_board(fen: str) -> str:
    """One name for a board, its mirror image and the same with colours swapped."""

    board = chess.Board(fen)
    if board.turn == chess.BLACK:
        board = board.mirror()
    return min(board_of(board.fen()), board_of(board.transform(chess.flip_horizontal).fen()))


__all__ = [
    "ASKS", "MATERIAL", "about", "asks", "board_of", "checked", "ending", "game", "lessons",
    "question_at", "questions", "same_board", "seen",
]
