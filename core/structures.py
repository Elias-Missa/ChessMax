"""Pawn structures: which one is on the board, and what to do in it.

What to do in a middlegame follows mostly from the pawns, and an opening leads
to the same few structures again and again. The names, the conditions and the
plans are in ``constants/structures.json``; everything there is written with the
structure's owner playing White and is flipped here when Black owns it.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any, Literal

import chess

Side = Literal["with", "against"]
SIDES: tuple[Side, Side] = ("with", "against")

_PATH = Path(__file__).parent / "constants" / "structures.json"
_SQUARE = re.compile(r"\{([a-h]?x?)([a-h])([1-8])\}")


@dataclass(frozen=True, slots=True)
class Found:
    """A structure on the board, and which colour owns it."""

    id: str
    owner: chess.Color

    def side_of(self, color: chess.Color) -> Side:
        return "with" if color == self.owner else "against"

    def color_of(self, side: Side) -> chess.Color:
        return self.owner if side == "with" else not self.owner


@cache
def structures() -> dict[str, dict[str, Any]]:
    data = json.loads(_PATH.read_text(encoding="utf-8"))
    return {s["id"]: s for s in data["structures"]}


@cache
def _tests() -> list[tuple[str, dict[str, Any]]]:
    def squares(names: Iterable[str]) -> int:
        return sum(chess.BB_SQUARES[chess.parse_square(n)] for n in names)

    def files(names: Iterable[str]) -> int:
        return sum(chess.BB_FILES[chess.FILE_NAMES.index(n)] for n in names)

    return [
        (key, {
            "own": squares(s["own"]), "their": squares(s["their"]),
            "own_any": squares(s.get("own_any", ())), "their_any": squares(s.get("their_any", ())),
            "no_own": files(s["no_own"]), "no_their": files(s["no_their"]),
        })
        for key, s in structures().items()
    ]


def find(board: chess.Board) -> Found | None:
    """The structure on the board, read from the pawns alone."""

    white, black = (int(board.pieces(chess.PAWN, c)) for c in (chess.WHITE, chess.BLACK))
    views = (
        (chess.WHITE, white, black),
        (chess.BLACK, chess.flip_vertical(black), chess.flip_vertical(white)),
    )
    for key, t in _tests():
        for owner, own, their in views:
            if (
                own & t["own"] == t["own"] and their & t["their"] == t["their"]
                and not own & t["no_own"] and not their & t["no_their"]
                and (not t["own_any"] or own & t["own_any"])
                and (not t["their_any"] or their & t["their_any"])
            ):
                return Found(key, owner)
    return None


def main_structure(boards: Iterable[chess.Board], least: int = 6) -> Found | None:
    """The structure that was there longest, if any stayed ``least`` positions."""

    seen = Counter(found for b in boards if (found := find(b)) is not None)
    best = seen.most_common(1)
    return best[0][0] if best and best[0][1] >= least else None


def worded(text: str, owner: chess.Color) -> str:
    """``{b5}`` and ``{dark}`` as they are on the board when ``owner`` has the structure."""

    # On a turned board a dark square is a light one.
    text = text.replace("{dark}", "dark" if owner else "light").replace("{light}", "light" if owner else "dark")
    return _SQUARE.sub(
        lambda m: f"{m[1]}{m[2]}{m[3] if owner else 9 - int(m[3])}", text
    )


def describe(key: str, side: Side, owner: chess.Color) -> dict[str, Any]:
    """Name, side and plans in words, with the squares as they are on the board."""

    s = structures()[key]
    part = s[side]
    return {
        "id": key, "name": s["name"], "side": side,
        "label": worded(part["label"], owner),
        "plans": [worded(p["text"], owner) for p in part["plans"]],
    }


def pawns(key: str, owner: chess.Color) -> dict[str, list[str]]:
    """The pawns that make the structure, for a small picture of it."""

    s = structures()[key]

    def turned(names: Iterable[str]) -> list[str]:
        return [n if owner else f"{n[0]}{9 - int(n[1])}" for n in names]

    own, their = turned(s["own"]), turned(s["their"])
    return {"white": own, "black": their} if owner else {"white": their, "black": own}


def plan_of(found: Found, side: Side, board: chess.Board, move: chess.Move) -> int | None:
    """Which of the side's plans a move belongs to, or ``None``.

    ``board`` is before the move. A plan names a target square, so ``Nd5`` is any
    knight to d5 and ``cxd5`` a c-pawn taking there.
    """

    target = move.to_square if found.owner else chess.square_mirror(move.to_square)
    piece = board.piece_type_at(move.from_square)
    name = chess.square_name(target)
    if piece == chess.PAWN:
        if board.is_capture(move):
            name = f"{chess.FILE_NAMES[chess.square_file(move.from_square)]}x{name}"
        names = {name}
    else:
        letter = chess.piece_symbol(piece or chess.KING).upper()
        names = {f"{letter}x{name}"} if board.is_capture(move) else {f"{letter}{name}"}
    for index, plan in enumerate(structures()[found.id][side]["plans"]):
        # "Rfd1" and "Nge2" say which piece for the reader; the square decides.
        listed = {re.sub(r"^([NBRQK])[a-h1-8](?=x?[a-h][1-8]$)", r"\1", m) for m in plan["moves"]}
        if names & listed:
            return index
    return None


__all__ = [
    "Found", "SIDES", "Side", "describe", "find", "main_structure", "pawns", "plan_of", "structures", "worded",
]
