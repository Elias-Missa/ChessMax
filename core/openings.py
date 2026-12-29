"""Named openings and book positions, from the public-domain Lichess list.

A position is "in book" when it lies on the way to a named line, by any move
order. That is wider than a move-sequence match, which called every
transposition a novelty, and far wider than the ten hard-coded lines it
replaced.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import chess

_DATA_PATH = Path(__file__).resolve().parent / "constants" / "openings.tsv"


@dataclass(frozen=True)
class Opening:
    eco: str
    name: str
    moves: tuple[str, ...]


def book_key(board: chess.Board) -> str:
    """Pieces, side to move, castling and a *usable* en-passant square."""

    return board.epd()


@lru_cache(maxsize=1)
def _load() -> tuple[frozenset[str], dict[str, Opening]]:
    positions: set[str] = set()
    named: dict[str, Opening] = {}
    # Lines share long prefixes, so each distinct prefix is replayed once.
    boards: dict[tuple[str, ...], chess.Board] = {(): chess.Board()}
    with open(_DATA_PATH, encoding="utf-8") as handle:
        for line in handle:
            if line.startswith("#") or not line.strip():
                continue
            eco, name, moves_text = line.rstrip("\n").split("\t")
            moves = tuple(moves_text.split())
            for length in range(1, len(moves) + 1):
                prefix = moves[:length]
                if prefix in boards:
                    continue
                board = boards[prefix[:-1]].copy(stack=False)
                board.push_uci(prefix[-1])
                boards[prefix] = board
                positions.add(book_key(board))
            key = book_key(boards[moves])
            known = named.get(key)
            if known is None or len(moves) < len(known.moves):
                named[key] = Opening(eco, name, moves)
    return frozenset(positions), named


def is_book(board_after: chess.Board) -> bool:
    """Is the position a move led to still on a named line?"""

    return book_key(board_after) in _load()[0]


def opening_at(board: chess.Board) -> Opening | None:
    return _load()[1].get(book_key(board))


def all_openings() -> list[Opening]:
    return list(_load()[1].values())


def named_position(key: str) -> Opening | None:
    """The opening of a position given by its key (``core.repertoire.position_key``)."""

    return _load()[1].get(key)


def family(name: str) -> str:
    """``Sicilian Defense`` of ``Sicilian Defense: Najdorf Variation, English Attack``."""

    return name.partition(":")[0].strip()


def variation(name: str) -> str:
    """``Sicilian Defense: Najdorf Variation`` of the same name."""

    first, _, rest = name.partition(":")
    return f"{first}: {rest.split(',')[0].strip()}" if rest else first


def tag(name: str) -> str:
    """The name as Lichess writes it on its puzzles: ``Sicilian_Defense_Najdorf_Variation``."""

    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    kept = "".join(c for c in plain if c.isalnum() or c in " -_")
    return "_".join(kept.split())


def opening_for(moves: Iterable[str]) -> Opening | None:
    """The most specific opening the moves reached, or ``None``."""

    board = chess.Board()
    found: Opening | None = None
    for uci in moves:
        try:
            board.push_uci(uci)
        except ValueError:
            break
        # Two quiet plies can pass between named positions, so keep looking.
        found = opening_at(board) or found
    return found
