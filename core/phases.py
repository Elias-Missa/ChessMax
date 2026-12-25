"""Which phase of the game a position belongs to, read from the board.

The old rule counted moves: everything up to move 10 was "opening" and
everything after move 30 was "endgame", whatever was on the board.

* **Endgame** - the Endgame Arena's own rule, or few enough pieces left:
  at most four besides kings and pawns, or at most six with the queens gone.
* **Opening** - before the endgame, while either side is still developing: more
  than one minor piece at home, or the king uncastled with castling still open.
* **Middlegame** - everything between.

``PHASE_ORDER`` only moves forward: :class:`PhaseTracker` never sends a game
back to the opening because a knight retreated to its first square.
"""

from __future__ import annotations

import chess

from core.endgame import EndgameConstants, is_endgame

OPENING = "opening"
MIDDLEGAME = "middlegame"
ENDGAME = "endgame"
PHASE_ORDER = {OPENING: 0, MIDDLEGAME: 1, ENDGAME: 2}

#: Past this many plies a game has left the opening, developed or not.
OPENING_MAX_PLY = 30
ENDGAME_MAX_PIECES = 4
ENDGAME_MAX_PIECES_WITHOUT_QUEENS = 6

_MINOR_HOMES = {
    chess.WHITE: chess.SquareSet([chess.B1, chess.G1, chess.C1, chess.F1]),
    chess.BLACK: chess.SquareSet([chess.B8, chess.G8, chess.C8, chess.F8]),
}


def _developed(board: chess.Board, color: chess.Color) -> bool:
    minors = board.pieces(chess.KNIGHT, color) | board.pieces(chess.BISHOP, color)
    if len(minors & _MINOR_HOMES[color]) > 1:
        return False
    return not board.has_castling_rights(color)


def _officers(board: chess.Board) -> int:
    return chess.popcount(board.occupied & ~board.pawns & ~board.kings)


def phase_of(
    board: chess.Board,
    *,
    ply: int | None = None,
    constants: EndgameConstants | None = None,
) -> str:
    """Phase of one position. ``ply`` is the 1-based move about to be played."""

    officers = _officers(board)
    if (
        officers <= ENDGAME_MAX_PIECES
        or (officers <= ENDGAME_MAX_PIECES_WITHOUT_QUEENS and not board.queens)
        or is_endgame(board, constants)
    ):
        return ENDGAME
    if ply is not None and ply > OPENING_MAX_PLY:
        return MIDDLEGAME
    if _developed(board, chess.WHITE) and _developed(board, chess.BLACK):
        return MIDDLEGAME
    return OPENING


class PhaseTracker:
    """Phases for consecutive positions of one game, never going backwards."""

    def __init__(self) -> None:
        self._current = OPENING
        self._constants = EndgameConstants.load()

    def at(self, board: chess.Board, ply: int) -> str:
        phase = phase_of(board, ply=ply, constants=self._constants)
        if PHASE_ORDER[phase] > PHASE_ORDER[self._current]:
            self._current = phase
        return self._current
