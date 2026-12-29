"""Where a player's thinking went wrong on one board. Pure rules, no engine.

Before moving, the player lists the moves worth a look, plays one of them, plays
the answer they expect, and says how sure they are. A mistake then has exactly one cause, the first step that broke:

* ``unseen``: none of the right moves was on the list.
* ``reply``: one was, but another was played, and its answer was not expected.
* ``judged``: one was, the answer was expected, and the move was played all the same.

A move that costs less than a mistake is ``close``: not the best, but nothing broke.
How sure they were is kept beside it. It says whether they stopped too early, not
what they missed.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import chess

from core.grading import MISTAKE_MIN

UNSEEN, REPLY, JUDGED = "unseen", "reply", "judged"
CAUSES = (UNSEEN, REPLY, JUDGED)
#: What a player can say about their own move.
SURE = ("guess", "likely", "sure")
#: More good answers than this, and there is none that had to be expected.
MOST_REPLIES = 3
#: Moves a player may list.
MOST_LISTED = 5


@dataclass(frozen=True)
class Judged:
    """One move: points lost (0 when it is right) and the answers that hold."""

    loss: int
    replies: tuple[str, ...]
    #: False when many answers are as good.
    telling: bool


@dataclass(frozen=True)
class Verdict:
    right: bool
    #: Not right, and no mistake either.
    close: bool
    #: Whether a right move was on the list.
    listed: bool
    #: ``None`` when no single answer had to be expected.
    expected: bool | None
    cause: str | None


def read(text: str) -> dict[str, Judged]:
    """``"e2e4:0:e7e5,c7c5 a2a3:12:*"`` as the script writes it."""

    out = {}
    for one in text.split():
        uci, loss, replies = one.split(":")
        good = tuple(r for r in replies.split(",") if r)
        out[uci] = Judged(int(loss), tuple(r for r in good if r != "*"), bool(good) and "*" not in good)
    return out


def verdict(
    fen: str, moves: Mapping[str, Judged], listed: Sequence[str], chosen: str, reply: str | None
) -> Verdict:
    """``ValueError`` when a move is not legal here, or the one played was not listed."""

    board = chess.Board(fen)
    if not 1 <= len(listed) <= MOST_LISTED or any(uci not in moves for uci in listed):
        raise ValueError("List one to five legal moves.")
    if chosen not in listed:
        raise ValueError("Play one of the moves you listed.")
    board.push_uci(chosen)
    if board.is_game_over():
        reply = None
    elif reply is None or chess.Move.from_uci(reply) not in board.legal_moves:
        raise ValueError("Play the answer you expect.")
    mine = moves[chosen]
    right, close = mine.loss == 0, 0 < mine.loss < MISTAKE_MIN
    seen = any(moves[uci].loss == 0 for uci in listed)
    expected = reply in mine.replies if mine.telling and reply else None
    if right or close:
        cause = None
    elif not seen:
        cause = UNSEEN
    else:
        # With many good answers to it, what went wrong is the judgement.
        cause = REPLY if expected is False else JUDGED
    return Verdict(right, close, seen, expected, cause)


__all__ = ["CAUSES", "JUDGED", "MOST_LISTED", "MOST_REPLIES", "REPLY", "SURE", "UNSEEN", "Judged", "Verdict", "read", "verdict"]
