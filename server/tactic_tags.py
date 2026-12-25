"""Name the tactic behind a missed best move, from the board and its main line.

``pv_uci`` is the engine's **main line** (best move, reply, follow-up ...). The
sequence tags (deflection, overloaded defender, in-between move, back rank) are
only given when that line actually plays them out; without a line they are never
guessed. The shape tags (fork, pin, skewer, discovered attack) are read from
the board, and dropped when a long enough line shows that nothing was won.
"""

from __future__ import annotations

import chess

TAG_ORDER = (
    "fork",
    "pin",
    "skewer",
    "discovered_attack",
    "back_rank",
    "overloaded_defender",
    "zwischenzug",
    "deflection",
)

_VALUE = {
    chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5, chess.QUEEN: 9,
    chess.KING: 100,
}
#: Plies of the main line needed before "nothing was won" means anything.
_PROOF_PLIES = 3
#: Material, in pawns, that a tactic has to win to count as one.
_MIN_GAIN = 2


def tag_tactics(
    board_before: chess.Board,
    best_uci: str | None,
    *,
    last_uci: str | None = None,
    pv_uci: list[str] | None = None,
) -> list[str]:
    """Zero or more tags for the best move from ``board_before``.

    ``last_uci`` is the opponent's previous move, needed only to recognise an
    in-between move.
    """

    if not best_uci:
        return []
    try:
        move = chess.Move.from_uci(best_uci)
    except ValueError:
        return []
    if move not in board_before.legal_moves:
        return []

    line = _legal_line(board_before, move, pv_uci or [])
    after = board_before.copy(stack=False)
    after.push(move)

    shapes = {
        "fork": _is_fork(after, move.to_square),
        "pin": _is_pin(board_before, after),
        "skewer": _is_skewer(after, move.to_square),
        "discovered_attack": _is_discovered(board_before, after, move),
    }
    if len(line) >= _PROOF_PLIES and not _line_wins(board_before, line):
        shapes = dict.fromkeys(shapes, False)

    found = {
        **shapes,
        "back_rank": _is_back_rank(board_before, line),
        "overloaded_defender": _is_overload(board_before, line),
        "zwischenzug": _is_zwischenzug(board_before, line, last_uci),
        "deflection": _is_deflection(board_before, line),
    }
    # The narrower name wins when one line fits both.
    if found["overloaded_defender"]:
        found["deflection"] = False
    return [tag for tag in TAG_ORDER if found[tag]]


def _legal_line(
    board: chess.Board, move: chess.Move, pv_uci: list[str]
) -> list[chess.Move]:
    """The main line from ``move`` on, cut at the first move that does not fit."""

    line = [move]
    if not pv_uci or pv_uci[0] != move.uci():
        return line
    scratch = board.copy(stack=False)
    scratch.push(move)
    for uci in pv_uci[1:]:
        try:
            reply = chess.Move.from_uci(uci)
        except ValueError:
            break
        if reply not in scratch.legal_moves:
            break
        line.append(reply)
        scratch.push(reply)
    return line


def _balance(board: chess.Board, color: chess.Color) -> int:
    return sum(
        value * (len(board.pieces(kind, color)) - len(board.pieces(kind, not color)))
        for kind, value in _VALUE.items()
        if kind != chess.KING
    )


def _line_wins(board: chess.Board, line: list[chess.Move]) -> bool:
    """Does the line end in mate or a clear material gain for the side to move?"""

    scratch = board.copy()
    for move in line:
        scratch.push(move)
    if scratch.is_checkmate():
        return scratch.turn != board.turn
    # A line that stops on our own capture hides the recapture, so count from
    # the last position in which the opponent has already answered.
    if len(line) % 2 == 1:
        scratch.pop()
    return _balance(scratch, board.turn) - _balance(board, board.turn) >= _MIN_GAIN


def _is_safe(board: chess.Board, square: chess.Square) -> bool:
    """Can the piece on ``square`` stay there without being won?"""

    piece = board.piece_at(square)
    if piece is None:
        return False
    attackers = board.attackers(not piece.color, square)
    if not attackers:
        return True
    cheapest = min(_VALUE[board.piece_type_at(a) or chess.KING] for a in attackers)
    guarded = bool(board.attackers(piece.color, square))
    return guarded and cheapest >= _VALUE[piece.piece_type]


def _is_fork(after: chess.Board, square: chess.Square) -> bool:
    """One piece attacking two targets it would gladly take, and staying safe."""

    piece = after.piece_at(square)
    if piece is None or not _is_safe(after, square):
        return False
    targets = 0
    for sq in after.attacks(square):
        victim = after.piece_at(sq)
        if victim is None or victim.color == piece.color or victim.piece_type == chess.PAWN:
            continue
        worth_more = _VALUE[victim.piece_type] > _VALUE[piece.piece_type]
        loose = not after.is_attacked_by(victim.color, sq)
        if victim.piece_type == chess.KING or worth_more or loose:
            targets += 1
    return targets >= 2


def _pinned(board: chess.Board, color: chess.Color) -> set[chess.Square]:
    return {
        sq
        for sq in chess.scan_forward(board.occupied_co[color] & ~board.kings)
        if board.piece_type_at(sq) != chess.PAWN and board.is_pinned(color, sq)
    }


def _is_pin(before: chess.Board, after: chess.Board) -> bool:
    """The move puts a new absolute pin on an enemy piece (pawns do not count)."""

    enemy = after.turn
    return bool(_pinned(after, enemy) - _pinned(before, enemy))


def _is_skewer(after: chess.Board, square: chess.Square) -> bool:
    """A check, or an attack on the queen, with a loose or bigger piece behind."""

    piece = after.piece_at(square)
    if piece is None or piece.piece_type not in (chess.BISHOP, chess.ROOK, chess.QUEEN):
        return False
    if not _is_safe(after, square):
        return False
    for front in after.attacks(square):
        victim = after.piece_at(front)
        if victim is None or victim.color == piece.color:
            continue
        if victim.piece_type not in (chess.KING, chess.QUEEN):
            continue
        if _VALUE[victim.piece_type] <= _VALUE[piece.piece_type]:
            continue
        ray = chess.SquareSet.ray(square, front)
        df = _sign(chess.square_file(front) - chess.square_file(square))
        dr = _sign(chess.square_rank(front) - chess.square_rank(square))
        file, rank = chess.square_file(front) + df, chess.square_rank(front) + dr
        while 0 <= file <= 7 and 0 <= rank <= 7:
            behind = chess.square(file, rank)
            if behind not in ray:
                break
            hidden = after.piece_at(behind)
            if hidden is not None:
                if hidden.color == piece.color or hidden.piece_type == chess.PAWN:
                    break
                return (
                    _VALUE[hidden.piece_type] > _VALUE[piece.piece_type]
                    or victim.piece_type == chess.KING
                )
            file, rank = file + df, rank + dr
    return False


def _sign(value: int) -> int:
    return (value > 0) - (value < 0)


def _is_discovered(before: chess.Board, after: chess.Board, move: chess.Move) -> bool:
    """Moving one piece opens another's line onto the king, queen or a loose piece."""

    us = before.turn
    if before.is_castling(move):
        return False
    sliders = before.bishops | before.rooks | before.queens
    for square in chess.scan_forward(sliders & before.occupied_co[us]):
        if square == move.from_square:
            continue
        opened = after.attacks(square) & ~before.attacks(square)
        for target in opened:
            # Only lines through the square the mover left count.
            if move.from_square not in chess.SquareSet.between(square, target):
                continue
            victim = after.piece_at(target)
            if victim is None or victim.color == us or victim.piece_type == chess.PAWN:
                continue
            if (
                victim.piece_type == chess.KING
                or _VALUE[victim.piece_type] > _VALUE[before.piece_type_at(square) or chess.PAWN]
                or not after.is_attacked_by(victim.color, target)
            ):
                return True
    return False


def _is_back_rank(board: chess.Board, line: list[chess.Move]) -> bool:
    """The line mates a king shut in on its first rank by its own pieces."""

    us, them = board.turn, not board.turn
    scratch = board.copy(stack=False)
    for move in line:
        scratch.push(move)
    if not scratch.is_checkmate() or scratch.turn != them:
        return False
    king = scratch.king(them)
    back = 0 if them == chess.WHITE else 7
    if king is None or chess.square_rank(king) != back:
        return False
    heavy = any(
        chess.square_rank(sq) == back
        and scratch.piece_type_at(sq) in (chess.ROOK, chess.QUEEN)
        for sq in scratch.checkers()
    )
    own_wall = any(
        abs(chess.square_file(sq) - chess.square_file(king)) <= 1
        and scratch.color_at(sq) == them
        for sq in chess.scan_forward(chess.BB_RANKS[1 if them == chess.WHITE else 6])
    )
    return heavy and own_wall and us != scratch.turn


def _followed_up(
    board: chess.Board, line: list[chess.Move]
) -> tuple[chess.Square, chess.Square] | None:
    """``(defender, target)`` when the line drags a guard off what it guarded.

    Our move, a reply by some enemy piece, then our capture of something that
    piece was guarding and no longer does.
    """

    if len(line) < _PROOF_PLIES:
        return None
    _, reply, capture = line[:3]
    defender = reply.from_square
    mover = board.piece_at(defender)
    if mover is None or mover.color == board.turn:
        return None
    victim = board.piece_at(capture.to_square)
    if victim is None or victim.color == board.turn or capture.to_square == reply.to_square:
        return None
    if capture.to_square not in board.attacks(defender):
        return None
    scratch = board.copy(stack=False)
    scratch.push(line[0])
    scratch.push(reply)
    if capture.to_square in scratch.attacks(reply.to_square):
        return None
    return defender, capture.to_square


def _is_overload(board: chess.Board, line: list[chess.Move]) -> bool:
    """One guard, two jobs: we take the first thing it guards, then the second."""

    found = _followed_up(board, line)
    if found is None or not board.is_capture(line[0]):
        return False
    defender, _ = found
    first = line[0].to_square
    return first in board.attacks(defender) and line[1].to_square == first


def _is_deflection(board: chess.Board, line: list[chess.Move]) -> bool:
    """The first move forces a guard away, by giving something up or with check."""

    if _followed_up(board, line) is None:
        return False
    after = board.copy(stack=False)
    after.push(line[0])
    taken = line[1].to_square == line[0].to_square
    return taken or after.is_check()


def _is_zwischenzug(
    board: chess.Board, line: list[chess.Move], last_uci: str | None
) -> bool:
    """A recapture was there, but a forcing move comes first and the recapture after."""

    if not last_uci or len(line) < _PROOF_PLIES:
        return False
    try:
        square = chess.Move.from_uci(last_uci).to_square
    except ValueError:
        return False
    if line[0].to_square == square or line[2].to_square != square:
        return False
    if not any(m.to_square == square for m in board.legal_moves if board.is_capture(m)):
        return False
    after = board.copy(stack=False)
    after.push(line[0])
    return after.is_check() or board.is_capture(line[0])


__all__ = ["TAG_ORDER", "tag_tactics"]
