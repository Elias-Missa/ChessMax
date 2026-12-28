"""One plain sentence about a move: what it allowed, or what was there instead.

Everything said here is read from the board and from lines the engine returned.
Nothing is guessed: a mistake gets a reason only when its lines prove one
(``reasons``). When they do not, the text says that there is no short reason.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace

import chess

from core.evaluation import clamp_mate_cp, win_prob_cp
from core.lines import Balance, at_end, lasting, quiet_points, replay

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
#: Material, in pawns, from which a line is a tactic. The report, the skills and
#: the practice cards count from here; a reason can be a single pawn.
MIN_GAIN = 2


# --------------------------------------------------------------------------- #
# Reading one line                                                             #
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class LineFacts:
    """What a line of moves does for the side that starts it."""

    first: str
    mate_in: int | None
    gain: int


def taken_by(board: chess.Board, move: chess.Move) -> int:
    """Pawns' worth of material ``move`` wins on the spot, before any answer."""

    after = board.copy(stack=False)
    after.push(move)
    return material(after, board.turn) - material(board, board.turn)


def read_line(board: chess.Board, sans: Sequence[str], taken: int = 0) -> LineFacts | None:
    """Play ``sans`` and count. ``None`` when the first move is not legal here.

    ``taken`` is what the move just before the line took (``taken_by``). Without
    it, taking back in an even trade reads as winning a piece.
    """

    scratch = board.copy(stack=False)
    side = board.turn
    start = material(board, side)
    gain, played = -taken, 0
    for san in sans:
        try:
            scratch.push_san(san)
        except ValueError:
            break
        played += 1
        if scratch.is_checkmate():
            return LineFacts(sans[0], (played + 1) // 2 if scratch.turn != side else None, gain)
        # Count only after the other side has had its chance to take back.
        if scratch.turn == side:
            gain = material(scratch, side) - start - taken
    return LineFacts(sans[0], None, gain) if played else None


def is_tactic(facts: LineFacts | None) -> bool:
    """Whether a line mates or wins material."""

    return facts is not None and (facts.mate_in is not None or facts.gain >= MIN_GAIN)


def material(board: chess.Board, side: chess.Color) -> int:
    return sum(
        value * (len(board.pieces(kind, side)) - len(board.pieces(kind, not side)))
        for kind, value in _VALUE.items()
    )


def does(board: chess.Board, line: Sequence[str], played: chess.Move | None = None) -> str | None:
    """What a tactical line does, for whoever starts it: "Nxe5 wins a knight."

    ``played`` is the move on ``board`` that the line answers, when there is one.
    What it took is part of the count.
    """

    start = board.copy(stack=False)
    if played is not None:
        start.push(played)
    facts = read_line(start, line, 0 if played is None else taken_by(board, played))
    if not is_tactic(facts):
        return None
    if facts.mate_in:
        return f"{facts.first} is mate" + (f" in {facts.mate_in}." if facts.mate_in > 1 else ".")
    moves = [*([played] if played else []), *replay(start, line)]
    gain = lasting(quiet_points(board, moves, start.turn), least=MIN_GAIN)
    return f"{facts.first} {_makes(gain)}." if gain else f"{facts.first} wins material."


def _makes(gain: Balance) -> str:
    return f"{'makes' if gain.is_new else 'wins'} {gain}"


# --------------------------------------------------------------------------- #
# Why a move was a mistake                                                     #
# --------------------------------------------------------------------------- #

# Measured together on 408 mistakes: 47% get a reason, 93% of the reasons hold in a
# deeper search, and 3% of harmless moves would get one (docs/guide/measurement.md).
#: Half-moves in which a pawn, or more than a pawn, has to fall to be a reason.
PAWN_WITHIN, MORE_WITHIN = 8, 10
#: The part of the loss that a gain has to be worth to explain it.
SHARE = 1 / 3
#: Half-moves in which castling has to be lost.
CASTLING_WITHIN = 8

ALLOWED, MISSED, CASTLING = "allowed", "missed", "castling"


@dataclass(frozen=True)
class Seen:
    """What the engine showed about one move, in SAN.

    ``best`` starts from the position before the move, ``reply`` from the one after.
    """

    best: Sequence[str] = ()
    reply: Sequence[str] = ()
    #: The better move's score for the player who moved, and the moves to a mate
    #: for whoever starts the line, negative when it is the other side that mates.
    best_cp: int = 0
    best_mate: int | None = None
    reply_mate: int | None = None
    #: Both lines searched again from their first move on and played to a quiet
    #: end (``chess_vol.second_look``). ``None`` when nobody looked again.
    again: tuple[Sequence[str], Sequence[str]] | None = None
    #: The move before it: the position it was played in, and the move.
    last: tuple[str, str] | None = None


@dataclass(frozen=True)
class Reason:
    """Why a move was a mistake, as far as a line proves it."""

    #: ``allowed``: the answer to the move does it. ``missed``: the better move
    #: would have. ``castling``: the king can no longer castle.
    kind: str
    #: The moves that prove it, from the answer or from the better move on.
    line: tuple[str, ...]
    mate_in: int | None = None
    gain: Balance | None = None
    #: What is lost after the better move too, or won by the move played too.
    anyway: Balance | None = None

    @property
    def is_tactic(self) -> bool:
        return self.mate_in is not None or (self.gain is not None and self.gain.points >= MIN_GAIN)


def reasons(fen: str, move_uci: str, seen: Seen, loss: float) -> list[Reason]:
    """What proves that the move cost ``loss`` points, or ``[]``.

    A mate is proved by the engine, and a piece that falls at once by the board.
    Anything later has to be there in both looks: the tail of one line is often
    wrong.
    """

    mates = _mates(seen)
    if mates:
        return mates
    best, reply = seen.again or (seen.best, seen.reply)
    cp = clamp_mate_cp(seen.best_cp, seen.best_mate)
    found = _gains(balances(fen, move_uci, seen.last, best, reply), cp, loss)
    first = (
        balances(fen, move_uci, seen.last, seen.best, seen.reply)
        if seen.again and any(g.at > 1 for _, g, _ in found) else {}
    )
    out = [
        Reason(kind, tuple((reply if kind == ALLOWED else best)[: gain.until + 1]), gain=gain, anyway=anyway)
        for kind, gain, anyway in found
        if (gain.at <= 1 and (seen.again or gain.points >= MIN_GAIN))
        or (first and lasting(first[kind], least=max(1, gain.points - 1)))
    ]
    if out or not seen.again:
        return out
    board, move = chess.Board(fen), chess.Move.from_uci(move_uci)
    after = board.copy(stack=False)
    after.push(move)
    if board.has_castling_rights(board.turn) and all(
        _castles(board, replay(board, better)) and not _castles(board, [move, *replay(after, answer)])
        for better, answer in (seen.again, (seen.best, seen.reply))
    ):
        out.append(Reason(CASTLING, _until_stuck(after, reply)))
    return out


def balances(
    fen: str, move_uci: str, last: tuple[str, str] | None, best: Sequence[str], reply: Sequence[str]
) -> dict[str, list[Balance]]:
    """What the better move wins for the player, and the answer for the opponent.

    ``last`` is the move before, as in ``Seen``. Half-moves are counted from the
    better move and from the answer on.
    """

    board, move = chess.Board(fen), chess.Move.from_uci(move_uci)
    after = board.copy(stack=False)
    after.push(move)
    paid = move.to_square if _evens_a_trade(board, move, last) else None
    answer = quiet_points(board, [move, *replay(after, reply)], not board.turn, paid=paid)
    return {
        MISSED: quiet_points(board, replay(board, best), board.turn, paid=paid),
        ALLOWED: [replace(p, at=p.at - 1) for p in answer],
    }


def _evens_a_trade(board: chess.Board, move: chess.Move, last: tuple[str, str] | None) -> bool:
    """Whether ``move`` takes a piece that has just taken as much or more."""

    lost = _just_lost(last, move.to_square)
    taken = board.piece_type_at(move.to_square)
    return lost is not None and taken is not None and _VALUE[lost] >= _VALUE[taken]


def _just_lost(last: tuple[str, str] | None, square: chess.Square) -> chess.PieceType | None:
    """The piece that the move before took on ``square``."""

    if last is None:
        return None
    board, move = chess.Board(last[0]), chess.Move.from_uci(last[1])
    if move.to_square != square or not board.is_capture(move):
        return None
    return board.piece_type_at(square) or chess.PAWN


def _mates(seen: Seen) -> list[Reason]:
    best_in = _mate_in(seen.best, seen.best_mate)
    reply_in = _mate_in(seen.reply, seen.reply_mate)
    again = seen.again or ((), ())
    # Mated after the better move too, or mating after both: that explains nothing.
    return [
        Reason(kind, tuple(second if second and second[-1].endswith("#") else first), mate_in=mate)
        for kind, first, second, mate, other in (
            (ALLOWED, seen.reply, again[1], reply_in, best_in),
            (MISSED, seen.best, again[0], best_in, reply_in),
        )
        if first and (mate or 0) > 0 and (other or 0) >= 0
    ]


def _mate_in(line: Sequence[str], mate: int | None) -> int | None:
    """Reviews made before the number was stored still show a mate at the line's end."""

    if mate is None and line and line[-1].endswith("#"):
        return (len(line) + 1) // 2 if len(line) % 2 else -(len(line) // 2)
    return mate


def _gains(
    points: dict[str, list[Balance]], cp: int, loss: float
) -> list[tuple[str, Balance, Balance | None]]:
    """The smallest gain that explains the loss, in either line or both.

    Each is compared with the other line: material that goes in both cases, or is
    won in both, is no reason.
    """

    ends = {kind: at_end(points[kind], MORE_WITHIN) for kind in points}
    for least in range(1, 11):
        found, gap = [], 0
        for kind, other in ((ALLOWED, MISSED), (MISSED, ALLOWED)):
            gain = lasting(points[kind], least=least, within=MORE_WITHIN)
            end = ends[other]
            anyway = end.turned() if end is not None and end.points < 0 else None
            net = 0 if gain is None else gain.points - (anyway.points if anyway else 0)
            if net > 0:
                found.append((kind, gain, anyway))
                gap += net
        worth = 100 * (win_prob_cp(cp) - win_prob_cp(cp - 100 * gap))
        if found and worth >= SHARE * loss:
            return [f for f in found if f[1].points > 1 or f[1].at <= PAWN_WITHIN]
    return []


def _castles(board: chess.Board, moves: Sequence[chess.Move]) -> bool:
    """Whether the side to move castles in the line, or still can after it."""

    side, scratch = board.turn, board.copy(stack=False)
    for move in moves[:CASTLING_WITHIN]:
        if scratch.turn == side and scratch.is_castling(move):
            return True
        scratch.push(move)
    return scratch.has_castling_rights(side)


def _until_stuck(after: chess.Board, reply: Sequence[str]) -> tuple[str, ...]:
    """The answer's line up to the move that ends castling."""

    side, scratch = not after.turn, after.copy(stack=False)
    for index, move in enumerate(replay(after, reply)):
        if not scratch.has_castling_rights(side):
            return tuple(reply[:index])
        scratch.push(move)
    return tuple(reply)


# --------------------------------------------------------------------------- #
# Saying it                                                                    #
# --------------------------------------------------------------------------- #

_FIXED = {
    "book": "A known opening move.",
    "brilliant": "A sacrifice that works.",
    "great": "The only move that keeps the game going your way.",
    "best": "The best move here.",
    "excellent": "As good as the best move.",
}


def explain(
    fen: str,
    move_uci: str,
    label: str,
    seen: Seen,
    why: Sequence[Reason] = (),
    *,
    before: float,
    after: float,
    tags: Sequence[str] = (),
) -> str:
    """The coach line for one move. ``before``/``after`` are win chances, 0 to 1.

    ``why`` comes from ``reasons``.
    """

    if label in _FIXED:
        return _FIXED[label]
    better = seen.best[0] if seen.best else None
    if label == "good":
        return f"A solid move. {better} was slightly better." if better else "A solid move."

    board = chess.Board(fen)
    parts = []
    for reason in why:
        if reason.kind == ALLOWED:
            parts.append(_allowed(board, chess.Move.from_uci(move_uci), reason))
        elif reason.kind == MISSED:
            parts.append(_missed(board, reason, tags, seen.last))
        else:
            parts.append("It costs the right to castle.")
    if better and not any(r.kind == MISSED for r in why):
        anyway = next((r.anyway for r in why if r.anyway), None)
        parts.append(
            f"{better} would lose only {anyway}." if anyway
            else f"{better} was better." if why or seen.again is None
            else f"{better} was better, but not for one short reason."
        )
    parts.append(f"Winning chances went from {before * 100:.0f}% to {after * 100:.0f}%.")
    return " ".join(parts)


def _allowed(board: chess.Board, move: chess.Move, reason: Reason) -> str:
    first = reason.line[0]
    if reason.mate_in is not None:
        return (
            f"It allows {first}, which is mate." if reason.mate_in == 1
            else f"It allows mate in {reason.mate_in}, starting with {first}."
        )
    after = board.copy(stack=False)
    after.push(move)
    square = after.parse_san(first).to_square
    piece = after.piece_type_at(square)
    if (
        piece is not None and not after.is_attacked_by(board.turn, square)
        and reason.gain.won == (chess.piece_name(piece),) and not reason.gain.lost
    ):
        return f"It leaves the {reason.gain.won[0]} on {chess.square_name(square)} undefended: {first}."
    return f"It lets {first} {'make' if reason.gain.is_new else 'win'} {reason.gain}."


def _missed(
    board: chess.Board, reason: Reason, tags: Sequence[str], last: tuple[str, str] | None
) -> str:
    first, gain = reason.line[0], reason.gain
    if reason.mate_in is not None:
        return f"{first} was mate" + (f" in {reason.mate_in}." if reason.mate_in > 1 else ".")
    trade = _trade(board, reason, last)
    if trade is not None:
        piece, gain = trade
        if gain is None:
            return f"{first} would win back the {piece}."
    how = next((f" with {_TAG_NAMES[t]}" for t in tags if t in _TAG_NAMES), "")
    only = f", this move only {reason.anyway}" if reason.anyway else ""
    return f"{first} would {'make' if gain.is_new else 'win'} {gain}{how}{only}."


def _trade(
    board: chess.Board, reason: Reason, last: tuple[str, str] | None
) -> tuple[str, Balance | None] | None:
    """Taking back wins a piece only when it is worth more than the one just lost.

    ``(the piece the other side has just taken, what the whole trade wins)``, or
    ``None`` when the better move does not take back.
    """

    moves = replay(board, reason.line)
    lost = _just_lost(last, moves[0].to_square)
    if lost is None:
        return None
    whole = quiet_points(chess.Board(last[0]), [chess.Move.from_uci(last[1]), *moves], board.turn)
    return chess.piece_name(lost), lasting(whole)


def proof(fen: str, move_uci: str, reason: Reason) -> dict[str, object] | None:
    """The moves behind a reason, for a board: ``{"kind": "line", "fen", "line"}``.

    They end where the pieces that the sentence names are won and lost. ``None``
    when that is a single move, which the sentence already names, or when a mate is
    too far off for the line to reach it.
    """

    start = chess.Board(fen)
    if reason.kind != MISSED:
        start.push_uci(move_uci)
    line = reason.line[: reason.gain.until] if reason.gain else reason.line
    if len(line) < 2 or (reason.mate_in and not line[-1].endswith("#")):
        return None
    return {"kind": "line", "fen": start.fen(), "line": list(line)}


__all__ = [
    "ALLOWED", "CASTLING", "MISSED", "LineFacts", "Reason", "Seen", "balances", "does", "explain",
    "is_tactic", "material", "proof", "read_line", "reasons", "taken_by",
]
