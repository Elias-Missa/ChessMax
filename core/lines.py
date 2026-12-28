"""What a line of moves wins, read only where nothing is left to take.

An engine's line stops where its search did, often in the middle of an exchange,
so its last position says little. A line is read at its *quiet* points instead:
nobody is in check and the next move takes nothing. What counts is the earliest
gain that stays to the end, because the moves after it are rarely forced.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, replace

import chess

#: In pawns, most valuable first. A new queen is a pawn that became one.
_WORTH = {
    "queen": 9, "new queen": 8, "rook": 5, "new rook": 4, "knight": 3, "bishop": 3,
    "new knight": 2, "new bishop": 2, "pawn": 1,
}
_NUMBERS = ("no", "a", "two", "three", "four", "five", "six", "seven", "eight")


@dataclass(frozen=True)
class Balance:
    """The material at one quiet point of a line, for one side."""

    #: Half-moves played to get there.
    at: int
    won: tuple[str, ...]
    lost: tuple[str, ...]
    #: Half-moves until a gain that lasts is down to exactly this (``lasting``).
    until: int = 0

    @property
    def points(self) -> int:
        return sum(_WORTH[p] for p in self.won) - sum(_WORTH[p] for p in self.lost)

    @property
    def is_new(self) -> bool:
        """Whether all that is won is a pawn that became a piece."""

        return all(p.startswith("new ") for p in self.won)

    def turned(self) -> Balance:
        """The same for the other side."""

        return replace(self, won=self.lost, lost=self.won)

    def __str__(self) -> str:
        """As in "a rook for a knight"."""

        return _words(self.won) + (f" for {_words(self.lost)}" if self.lost else "")


def replay(board: chess.Board, sans: Sequence[str]) -> list[chess.Move]:
    """The moves of a line, as far as they can be played."""

    scratch, out = board.copy(stack=False), []
    for san in sans:
        try:
            move = scratch.parse_san(san)
        except ValueError:
            break
        out.append(move)
        scratch.push(move)
    return out


def quiet_points(
    board: chess.Board, moves: Sequence[chess.Move], side: chess.Color,
    *, paid: chess.Square | None = None,
) -> list[Balance]:
    """What ``side`` has won and lost at every quiet point of the line.

    ``paid`` is where a piece stands that has just taken something: taking it back
    evens the trade and wins nothing.
    """

    scratch = board.copy(stack=False)
    scratch.promoted = chess.BB_EMPTY
    gone: dict[chess.Color, Counter[str]] = {chess.WHITE: Counter(), chess.BLACK: Counter()}
    out: list[Balance] = []
    net: tuple[tuple[str, ...], tuple[str, ...]] | None = (), ()
    for index, move in enumerate(moves):
        mover = scratch.turn
        if _is_loud(scratch, move):
            net = None
        if move.to_square == paid:
            paid = None
        elif scratch.is_capture(move):
            if scratch.promoted & chess.BB_SQUARES[move.to_square]:
                # A new queen that is taken again was only ever a pawn.
                gone[not mover][f"new {_name(scratch, move.to_square)}"] -= 1
                gone[mover]["pawn"] += 1
            else:
                gone[mover][_name(scratch, move.to_square)] += 1
        if move.from_square == paid:
            paid = None
        if move.promotion:
            gone[mover][f"new {chess.piece_name(move.promotion)}"] += 1
        scratch.push(move)
        if scratch.is_check():
            continue
        if index + 1 < len(moves):
            loud = _is_loud(scratch, moves[index + 1])
        else:
            # The line ends here: is there still something to take back?
            loud = any(scratch.generate_legal_captures(to_mask=chess.BB_SQUARES[move.to_square]))
        if not loud:
            net = net or _net(gone[side], gone[not side])
            out.append(Balance(index + 1, *net))
    return out


def lasting(
    points: Sequence[Balance], *, least: int = 1, within: int | None = None
) -> Balance | None:
    """The earliest gain of at least ``least`` pawns that is never given back.

    ``at`` says when it stood for the first time. The pieces are those of the moment
    it was smallest, and ``until`` says when that was.
    """

    kept = low = None
    for point in reversed(points):
        if point.points < least:
            break
        low = point if low is None or point.points <= low.points else low
        kept = replace(low, at=point.at, until=low.at)
    return kept if kept is not None and (within is None or kept.at <= within) else None


def at_end(points: Sequence[Balance], within: int) -> Balance | None:
    """The last quiet point among the first ``within`` half-moves."""

    return next((p for p in reversed(points) if p.at <= within), None)


def _is_loud(board: chess.Board, move: chess.Move) -> bool:
    return board.is_capture(move) or move.promotion is not None


def _name(board: chess.Board, square: chess.Square) -> str:
    # Taken in passing: the pawn stands next to the square, not on it.
    return chess.piece_name(board.piece_type_at(square) or chess.PAWN)


def _net(won: Counter[str], lost: Counter[str]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Equal pieces cancel out, and a knight equals a bishop."""

    won, lost = won - lost, lost - won
    minor = min(won["knight"] + won["bishop"], lost["knight"] + lost["bishop"])
    return _without(won, minor), _without(lost, minor)


def _without(pieces: Counter[str], minor: int) -> tuple[str, ...]:
    left = pieces.copy()
    for name in ("bishop", "knight"):
        taken = min(minor, left[name])
        left[name] -= taken
        minor -= taken
    return tuple(name for name in _WORTH for _ in range(left[name]))


def _words(pieces: Sequence[str]) -> str:
    counted = Counter(pieces)
    parts = [
        f"{_NUMBERS[n]} {name}{'s' if n > 1 else ''}" for name, n in counted.items()
    ]
    return " and ".join(p for p in (", ".join(parts[:-1]), *parts[-1:]) if p)


__all__ = ["Balance", "at_end", "lasting", "quiet_points", "replay"]
