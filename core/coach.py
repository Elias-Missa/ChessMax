"""One plain sentence about a move: what it allowed, or what was there instead.

Everything said here is read from the board and from lines the engine already
returned. Nothing is guessed: when neither line wins material or mates, the text
only names the better move and how far the winning chances fell.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import chess

_NAMES = {
    chess.PAWN: "pawn", chess.KNIGHT: "knight", chess.BISHOP: "bishop",
    chess.ROOK: "rook", chess.QUEEN: "queen",
}
_VALUE = {
    chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5, chess.QUEEN: 9,
    chess.KING: 0,
}
_TAG_NAMES = {
    "fork": "a fork", "pin": "a pin", "skewer": "a skewer",
    "discovered_attack": "a discovered attack", "back_rank": "a weak back rank",
    "overloaded_defender": "an overloaded defender", "zwischenzug": "an in-between move",
    "deflection": "a deflection",
}
#: Material, in pawns, below which a line is not worth calling a win.
MIN_GAIN = 2


@dataclass(frozen=True)
class LineFacts:
    """What a line of moves does for the side that starts it."""

    first: str
    mate_in: int | None
    gain: int
    #: Piece type and square of the first piece the line takes.
    takes: tuple[chess.PieceType, chess.Square] | None
    undefended: bool


def taken_by(board: chess.Board, move: chess.Move) -> int:
    """Pawns' worth of material ``move`` wins on the spot, before any answer."""

    after = board.copy(stack=False)
    after.push(move)
    return _balance(after, board.turn) - _balance(board, board.turn)


def read_line(board: chess.Board, sans: Sequence[str], taken: int = 0) -> LineFacts | None:
    """Play ``sans`` and count. ``None`` when the first move is not legal here.

    ``taken`` is what the move just before the line took (``taken_by``). Without
    it, taking back in an even trade reads as winning a piece.
    """

    scratch = board.copy(stack=False)
    side = board.turn
    start = _balance(board, side)
    gain, takes, undefended, played = -taken, None, False, 0
    for san in sans:
        try:
            move = scratch.parse_san(san)
        except ValueError:
            break
        if scratch.turn == side and takes is None:
            piece = scratch.piece_at(move.to_square)
            if piece is not None:
                takes = (piece.piece_type, move.to_square)
                undefended = not scratch.is_attacked_by(not side, move.to_square)
        scratch.push(move)
        played += 1
        if scratch.is_checkmate():
            mate = (played + 1) // 2 if scratch.turn != side else None
            return LineFacts(sans[0], mate, gain, takes, undefended)
        # Count only after the other side has had its chance to take back.
        if scratch.turn == side:
            gain = _balance(scratch, side) - start - taken
    return LineFacts(sans[0], None, gain, takes, undefended) if played else None


def is_tactic(facts: LineFacts | None) -> bool:
    """Whether a line mates or wins material."""

    return facts is not None and (facts.mate_in is not None or facts.gain >= MIN_GAIN)


def _balance(board: chess.Board, side: chess.Color) -> int:
    return sum(
        value * (len(board.pieces(kind, side)) - len(board.pieces(kind, not side)))
        for kind, value in _VALUE.items()
    )


def _amount(points: int) -> str:
    return {2: "two pawns", 3: "a piece", 4: "a piece and a pawn", 5: "a rook"}.get(
        points, "a queen" if 8 <= points <= 10 else "a lot of material"
    )


def allowed(board_after: chess.Board, reply: Sequence[str], taken: int = 0) -> str | None:
    """What the opponent's best answer does. ``board_after`` has them to move."""

    facts = read_line(board_after, reply, taken)
    if facts is None:
        return None
    if facts.mate_in:
        return (
            f"It allows {facts.first}, which is mate." if facts.mate_in == 1
            else f"It allows mate in {facts.mate_in}, starting with {facts.first}."
        )
    if facts.gain < MIN_GAIN or facts.takes is None:
        return None
    kind, square = facts.takes
    if facts.undefended and board_after.piece_type_at(square) == kind and "x" in facts.first:
        return f"It leaves the {_NAMES[kind]} on {chess.square_name(square)} undefended: {facts.first}."
    return f"It lets {facts.first} win {_amount(facts.gain)}."


def does(board: chess.Board, line: Sequence[str], taken: int = 0) -> str | None:
    """What a tactical line does, for whoever is to move: "Nxe5 wins a piece."."""

    facts = read_line(board, line, taken)
    if not is_tactic(facts):
        return None
    if facts.mate_in:
        return f"{facts.first} is mate" + (f" in {facts.mate_in}." if facts.mate_in > 1 else ".")
    return f"{facts.first} wins {_amount(facts.gain)}."


def missed(board: chess.Board, best: Sequence[str], tags: Sequence[str] = ()) -> str | None:
    """What the best move would have done. ``board`` is before the move."""

    facts = read_line(board, best)
    if facts is None:
        return None
    if facts.mate_in:
        return f"{facts.first} was mate" + (f" in {facts.mate_in}." if facts.mate_in > 1 else ".")
    if facts.gain >= MIN_GAIN:
        how = next((_TAG_NAMES[t] for t in tags if t in _TAG_NAMES), None)
        return f"{facts.first} would win {_amount(facts.gain)}" + (f" with {how}." if how else ".")
    return None


def explain(
    fen: str,
    move_uci: str,
    label: str,
    *,
    before: float,
    after: float,
    best_line: Sequence[str] = (),
    reply_line: Sequence[str] = (),
    tags: Sequence[str] = (),
) -> str:
    """The coach line for one move. ``before``/``after`` are win chances, 0 to 1."""

    fixed = {
        "book": "A known opening move.",
        "brilliant": "A sacrifice that works.",
        "great": "The only move that keeps the game going your way.",
        "best": "The best move here.",
        "excellent": "As good as the best move.",
    }
    if label in fixed:
        return fixed[label]
    board = chess.Board(fen)
    drop = f"Winning chances went from {before * 100:.0f}% to {after * 100:.0f}%."
    better = f"{best_line[0]} was better." if best_line else ""
    if label == "good":
        return f"A solid move. {best_line[0]} was slightly better." if best_line else "A solid move."

    board_after = board.copy(stack=False)
    board_after.push_uci(move_uci)
    bad = allowed(board_after, reply_line, taken_by(board, chess.Move.from_uci(move_uci)))
    good = missed(board, best_line, tags)
    parts = [bad, good or better, drop] if bad else [good or better, drop]
    return " ".join(p for p in parts if p)


__all__ = ["LineFacts", "allowed", "does", "explain", "is_tactic", "missed", "read_line", "taken_by"]
