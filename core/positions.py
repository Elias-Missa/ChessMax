"""Whether an engine can be asked about a position at all."""

from __future__ import annotations

import chess

#: Stockfish does not refuse these, it crashes, and again on every retry.
#: Other oddities, such as castling rights that do not fit, it survives.
_CRASHES = (
    chess.STATUS_NO_WHITE_KING
    | chess.STATUS_NO_BLACK_KING
    | chess.STATUS_TOO_MANY_KINGS
    | chess.STATUS_PAWNS_ON_BACKRANK
    | chess.STATUS_OPPOSITE_CHECK
)

NOT_LEGAL = "That position is not legal."


def check_searchable(board: chess.Board) -> None:
    """Raise ``ValueError`` for a position that would crash Stockfish."""

    if board.status() & _CRASHES:
        raise ValueError(NOT_LEGAL)
