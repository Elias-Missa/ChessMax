"""One cached reading of a stored PGN.

The repertoire, the drill, the opening tree and the reports all walk the same
games. Parsing one takes about 3 ms, so a page over 500 games spent more than a
second reading PGNs it had read a moment before.
"""

from __future__ import annotations

import io
import logging
from dataclasses import dataclass
from functools import lru_cache

import chess
import chess.pgn

from core.repertoire import position_key

logger = logging.getLogger(__name__)

#: Games kept in memory, a few kilobytes each.
KEPT = 4096


@dataclass(frozen=True)
class Mainline:
    start_fen: str
    moves: tuple[str, ...]

    @property
    def from_start(self) -> bool:
        return self.start_fen == chess.STARTING_FEN


@lru_cache(maxsize=KEPT)
def mainline(pgn: str) -> Mainline | None:
    """The legal mainline moves of ``pgn``, or ``None`` when it cannot be read.

    Archives hold the odd malformed game; one of those is not an error here.
    """

    if not pgn.strip():
        return None
    try:
        game = chess.pgn.read_game(io.StringIO(pgn))
        if game is None:
            return None
        board = game.board()
    except (ValueError, RuntimeError):
        logger.debug("skipping a PGN that cannot be read", exc_info=True)
        return None
    start = board.fen()
    moves: list[str] = []
    for move in game.mainline_moves():
        if move not in board.legal_moves:
            break
        moves.append(move.uci())
        board.push(move)
    return Mainline(start, tuple(moves))


@lru_cache(maxsize=KEPT)
def position_keys(pgn: str, max_plies: int) -> tuple[str, ...]:
    """The key of every position reached, from the start to ``max_plies`` moves in."""

    line = mainline(pgn)
    if line is None:
        return ()
    board = chess.Board(line.start_fen)
    keys = [position_key(board.fen())]
    for uci in line.moves[:max_plies]:
        board.push_uci(uci)
        keys.append(position_key(board.fen()))
    return tuple(keys)


__all__ = ["Mainline", "mainline", "position_keys"]
