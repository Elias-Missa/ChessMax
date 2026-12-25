"""The one place a training mode asks for an opponent move.

``server.maia.best_move`` returns ``(uci, engine_name)``. The Endgame Arena once
treated that pair as the move itself: parsing failed, a broad ``except`` ate the
error, and the "Maia" opponent played the first legal move on the list. So the
pair is unpacked here, once, and every way of *not* getting a move is logged.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass

import chess

logger = logging.getLogger(__name__)

# (fen, maia_rating) -> (uci or None, engine name). Same shape as
# ``server.maia.best_move``; test fakes must return the pair too.
MoveSelector = Callable[[str, int], tuple[str | None, str]]


class OpponentUnavailable(RuntimeError):
    """No engine produced a legal move. The caller should let the user retry."""


@dataclass(frozen=True)
class OpponentMove:
    move: chess.Move
    engine: str
    rating: int

    @property
    def uci(self) -> str:
        return self.move.uci()


def opponent_move(selector: MoveSelector, board: chess.Board, rating: int) -> OpponentMove:
    """Ask ``selector`` for a move and return it only if it is legal.

    Raises :class:`OpponentUnavailable` instead of inventing a move: a game that
    pauses with an error is honest, a random opponent wearing Maia's name is not.
    """

    try:
        reply = selector(board.fen(), rating)
    except Exception as exc:  # noqa: BLE001 — reported, never swallowed
        logger.exception("opponent engine failed at %s", board.fen())
        raise OpponentUnavailable("The opponent engine is not responding") from exc
    if not isinstance(reply, tuple) or len(reply) != 2:
        raise TypeError(f"move selector must return (uci, engine), got {reply!r}")

    uci, engine = reply
    try:
        move = chess.Move.from_uci(uci) if uci else None
    except ValueError:
        move = None
    if move is None or move not in board.legal_moves:
        logger.error("opponent engine %s returned %r at %s", engine, uci, board.fen())
        raise OpponentUnavailable("The opponent engine returned no legal move")
    if engine != "maia":
        logger.info("opponent fallback: %s played for Maia %s", engine, rating)
    return OpponentMove(move=move, engine=str(engine), rating=int(rating))


__all__ = ["MoveSelector", "OpponentMove", "OpponentUnavailable", "opponent_move"]
