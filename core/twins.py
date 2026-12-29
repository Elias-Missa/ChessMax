"""Twin positions: the same tempting move, right on one board and wrong on the other.

A puzzle teaches that there is always something to find. In a twin the opponent's
last move was another sensible one, and the move that won now loses something.
Telling the two apart is what a game asks for.

Pure rules. Whoever calls brings the engine: the script that makes the bundled
pairs, and ``server/twins.py`` for the player's own games.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass

import chess

from core.coach import is_tactic, read_line, taken_by
from core.grading import GOOD_MAX, MISTAKE_MIN

#: ``(fen, lines)`` to ``[(move, winning chance 0-1 for the side to move, line)]``, best first.
Search = Callable[[str, int], Sequence[tuple[str, float, Sequence[str]]]]

#: More right answers than this, and finding one proves nothing.
MOST_REPLIES = 3
#: After the move the side that played it: not worse where it works, not better where it
#: fails. A move that is a mistake and still wins would only confuse.
WORKS_FROM, FAILS_TO = 0.55, 0.5


@dataclass(frozen=True)
class Twin:
    """``before`` is the board with the opponent to move; ``works`` and ``fails`` are its two moves."""

    before: str
    move: str
    works: str
    works_line: tuple[str, ...]
    fails: str
    fails_line: tuple[str, ...]
    replies: tuple[str, ...]
    #: Winning chances the move costs where it fails, in points.
    loss: int


def after(fen: str, *moves: str) -> chess.Board:
    board = chess.Board(fen)
    for uci in moves:
        board.push_uci(uci)
    return board


def wins(board: chess.Board, line: Iterable[str], taken: int = 0) -> bool:
    """Whether a line mates or wins material. ``taken`` is what the move before it took."""

    scratch, sans = board.copy(stack=False), []
    for uci in line:
        move = chess.Move.from_uci(uci)
        if move not in scratch.legal_moves:
            break
        sans.append(scratch.san(move))
        scratch.push(move)
    return is_tactic(read_line(board, sans, taken))


def tempting(board: chess.Board, move: chess.Move, last: chess.Move) -> bool:
    """A capture or a check that catches the eye. Taking back is no decision."""

    if board.is_capture(move):
        return move.to_square != last.to_square
    return board.gives_check(move)


def twin_of(
    before: str, last: str, line: Sequence[str], others: Iterable[str], search: Search
) -> Twin | None:
    """The twin of a tactic, or ``None``.

    ``line`` wins after ``last``. ``others`` are sensible moves the opponent had
    instead; the first one after which the same move fails makes the twin.
    """

    works = after(before, last)
    move = chess.Move.from_uci(line[0])
    if works.is_check() or not tempting(works, move, chess.Move.from_uci(last)):
        return None
    if not wins(works, line, taken_by(chess.Board(before), chess.Move.from_uci(last))):
        return None
    top = search(works.fen(), 1)
    if not top or top[0][0] != move.uci() or top[0][1] < WORKS_FROM:
        return None
    for other in others:
        if other == last:
            continue
        board = after(before, other)
        if board.is_check() or move not in board.legal_moves or not tempting(board, move, chess.Move.from_uci(other)):
            continue
        reached = after(board.fen(), move.uci())
        if reached.is_game_over():
            continue
        answers = search(reached.fen(), MOST_REPLIES + 1)
        chance = 1 - answers[0][1]
        if chance > FAILS_TO:
            continue
        loss = 100 * (search(board.fen(), 1)[0][1] - chance)
        good = [a[0] for a in answers if 100 * (answers[0][1] - a[1]) <= GOOD_MAX]
        if loss < MISTAKE_MIN or len(good) > MOST_REPLIES:
            continue
        if not wins(reached, answers[0][2], taken_by(board, move)):
            continue
        return Twin(
            before, move.uci(), last, tuple(line), other, (move.uci(), *answers[0][2]), tuple(good), round(loss),
        )
    return None


__all__ = ["FAILS_TO", "MOST_REPLIES", "WORKS_FROM", "Search", "Twin", "after", "tempting", "twin_of", "wins"]
