"""Attacks on the king and tactical themes, by their shape on the board.

A pattern is decided by the board and the winning line, not by the puzzle's tags alone,
so that a lesson about the bishop on h7 only holds boards with a bishop on h7. Every
pattern is looked at from the attacker, always as White walking up the board; `Attack`
turns the board for that.

Used by ``scripts/generate_attack_lessons.py``. The lessons themselves are in
``constants/attack_lessons.json``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

import chess

VALUE = {
    chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5, chess.QUEEN: 9, chess.KING: 100,
}
_MINOR = (chess.KNIGHT, chess.BISHOP)
_CORNER = (chess.G8, chess.H8)


@dataclass
class Attack:
    """A board with the attacker to move as White, the winning line and Lichess's themes."""

    board: chess.Board
    line: list[chess.Move]
    themes: frozenset[str] = frozenset()
    #: The board before each of the attacker's moves.
    boards: list[chess.Board] = field(init=False)

    def __post_init__(self) -> None:
        self.boards, board = [], self.board.copy(stack=False)
        for ply, move in enumerate(self.line):
            if ply % 2 == 0:
                self.boards.append(board.copy(stack=False))
            board.push(move)
        self.end = board

    @property
    def mine(self) -> list[tuple[chess.Board, chess.Move]]:
        return list(zip(self.boards, self.line[::2]))

    @property
    def first(self) -> chess.Move:
        return self.line[0]

    @property
    def king(self) -> int:
        king = self.board.king(chess.BLACK)
        assert king is not None
        return king

    def kind(self, square: int | None = None) -> int | None:
        return self.board.piece_type_at(self.first.from_square if square is None else square)

    def taken(self) -> int | None:
        return self.board.piece_type_at(self.first.to_square)

    def gives_up(self) -> bool:
        """The first move puts more on a square than it takes there, and it can be taken."""

        piece, won = self.kind(), self.taken()
        after = self.board.copy(stack=False)
        after.push(self.first)
        return (
            piece is not None and VALUE[piece] > (VALUE[won] if won else 0)
            and any(m.to_square == self.first.to_square for m in after.legal_moves)
        )

    def unmasks(self) -> bool:
        """The first move only uncovers a line: the next one takes the queen with another piece."""

        if len(self.line) < 3:
            return False
        then = self.line[2]
        return (
            self.boards[1].piece_type_at(then.to_square) == chess.QUEEN and then.to_square != self.line[1].to_square
            and then.from_square != self.first.to_square
        )

    @property
    def men(self) -> int:
        return chess.popcount(self.board.occupied)

    @property
    def queens(self) -> bool:
        return bool(self.board.pieces(chess.QUEEN, chess.WHITE))


def seen_by_attacker(fen: str, line: Iterable[str], themes: Iterable[str] = ()) -> Attack:
    board = chess.Board(fen)
    moves = [chess.Move.from_uci(uci) for uci in line]
    if board.turn == chess.BLACK:
        board = board.mirror()
        moves = [
            chess.Move(chess.square_mirror(m.from_square), chess.square_mirror(m.to_square), m.promotion)
            for m in moves
        ]
    return Attack(board, moves, frozenset(themes))


# --------------------------------------------------------------------------- #
# Attacks on the king                                                          #
# --------------------------------------------------------------------------- #


def _castled(a: Attack) -> bool:
    return a.king in _CORNER


def _on_h7(a: Attack) -> bool:
    return a.king == chess.G8 and a.kind() == chess.BISHOP and a.first.to_square == chess.H7 \
        and a.taken() == chess.PAWN and a.gives_up()


def _greek_gift(a: Attack) -> bool:
    """The king is really attacked after the bishop: a knight on g5, or the queen checks."""

    return _on_h7(a) and any(
        (b.piece_type_at(m.from_square) == chess.KNIGHT and m.to_square == chess.G5)
        or (b.piece_type_at(m.from_square) == chess.QUEEN and b.gives_check(m) and chess.square_file(m.to_square) == 7)
        for b, m in a.mine[1:]
    )


def _king_takes(a: Attack) -> bool:
    return a.line[1] == chess.Move(chess.G8, chess.H7)


def _greek_knight(a: Attack) -> bool:
    return _greek_gift(a) and len(a.mine) >= 3 and _king_takes(a) and a.line[2].to_square == chess.G5 \
        and any(b.piece_type_at(m.from_square) == chess.QUEEN for b, m in a.mine[2:])


def _greek_queen(a: Attack) -> bool:
    return _greek_gift(a) and _king_takes(a) \
        and a.boards[1].piece_type_at(a.line[2].from_square) == chess.QUEEN and a.boards[1].gives_check(a.line[2])


def _f7(a: Attack) -> bool:
    return (
        a.first.to_square == chess.F7 and a.taken() == chess.PAWN and a.kind() in (*_MINOR, chess.QUEEN, chess.ROOK)
        and a.king in (chess.E8, chess.G8, chess.H8, chess.F8, chess.D8) and a.queens
        and a.men >= 20 and not a.unmasks()
    )


def _f7_bishop(a: Attack) -> bool:
    return _f7(a) and a.king == chess.E8 and a.kind() == chess.BISHOP


def _f7_knight(a: Attack) -> bool:
    return _f7(a) and a.kind() == chess.KNIGHT and a.board.piece_type_at(chess.D8) == chess.QUEEN \
        and a.board.piece_type_at(chess.H8) == chess.ROOK


def _f7_queen(a: Attack) -> bool:
    return _f7(a) and a.kind() == chess.QUEEN and any(
        a.board.piece_type_at(s) in _MINOR for s in a.board.attackers(chess.WHITE, chess.F7)
    )


def _helped(a: Attack, helper: int) -> bool:
    """The queen mates next to a castled king, guarded by ``helper``."""

    if not a.end.is_checkmate() or not a.mine:
        return False
    board, last = a.mine[-1]
    king = board.king(chess.BLACK)
    if board.piece_type_at(last.from_square) != chess.QUEEN or king is None or chess.square_rank(king) < 6:
        return False
    if chess.square_distance(last.to_square, king) != 1 or chess.square_file(king) < 5:
        return False
    if last.to_square not in (chess.G7, chess.H7):
        return False
    guards = [s for s in a.end.attackers(chess.WHITE, last.to_square)]
    return bool(guards) and all(a.end.piece_type_at(s) == helper for s in guards)


def _h_file(a: Attack) -> bool:
    if not _castled(a) or any(chess.square_file(p) == 7 for p in a.board.pieces(chess.PAWN, chess.WHITE)):
        return False
    rooks = [r for r in a.board.pieces(chess.ROOK, chess.WHITE) if chess.square_file(r) == 7]
    return bool(rooks) and any(
        b.piece_type_at(m.from_square) in (chess.ROOK, chess.QUEEN) and m.to_square in (chess.H7, chess.H8)
        and b.gives_check(m) for b, m in a.mine
    )


def _h_file_sacrifice(a: Attack) -> bool:
    return _h_file(a) and a.kind() == chess.ROOK and a.first.to_square in (chess.H7, chess.H8) and a.gives_up()


def _rook_lift(a: Attack) -> bool:
    if not _castled(a):
        return False
    return any(
        b.piece_type_at(m.from_square) == chess.ROOK and chess.square_rank(m.from_square) == chess.square_rank(m.to_square)
        and 2 <= chess.square_rank(m.from_square) <= 4 and chess.square_file(m.to_square) >= 6
        and chess.square_file(m.from_square) < 6 for b, m in a.mine
    )


def _shelter(a: Attack) -> bool:
    """A piece is given for a pawn right in front of the castled king."""

    return (
        _castled(a) and a.taken() == chess.PAWN and a.kind() in (*_MINOR, chess.ROOK, chess.QUEEN) and a.gives_up()
        and a.first.to_square in (chess.G7, chess.H6, chess.G6, chess.F6) and a.queens
        and chess.square_distance(a.first.to_square, a.king) <= 2 and not a.unmasks()
    )


def _shelter_on(a: Attack, square: int) -> bool:
    return _shelter(a) and a.first.to_square == square


def _centre_king(a: Attack) -> bool:
    """A sacrifice against a king that never castled."""

    return (
        a.king in (chess.E8, chess.D8) and a.queens and a.gives_up() and a.first.to_square != chess.F7
        and a.men >= 20 and bool({"opening", "middlegame"} & a.themes) and not a.unmasks()
        and (a.board.is_capture(a.first) or a.board.gives_check(a.first))
    )


def _centre_e6(a: Attack) -> bool:
    return _centre_king(a) and a.first.to_square in (chess.E6, chess.D7, chess.E7) and a.taken() == chess.PAWN


def _centre_e_file(a: Attack) -> bool:
    """A rook goes in with check on a centre file, and is taken."""

    return _centre_king(a) and a.kind() == chess.ROOK and a.board.gives_check(a.first) \
        and chess.square_file(a.first.to_square) in (3, 4) and a.line[1].to_square == a.first.to_square


def _opposite(a: Attack) -> bool:
    mine = a.board.king(chess.WHITE)
    assert mine is not None
    return chess.square_file(mine) <= 2 and chess.square_rank(mine) <= 1 and _castled(a) and a.queens \
        and a.men >= 18


def _pawn_storm(a: Attack) -> bool:
    """Castled on opposite sides, and a pawn or a piece breaks in on the king's files."""

    return _opposite(a) and not a.unmasks() and chess.square_file(a.first.to_square) >= 5 and chess.square_rank(a.first.to_square) >= 4 \
        and bool({"kingsideAttack", "mate", "sacrifice", "crushing"} & a.themes)


def _storm_pawn(a: Attack) -> bool:
    return _pawn_storm(a) and a.kind() == chess.PAWN


def _storm_piece(a: Attack) -> bool:
    return _pawn_storm(a) and a.kind() != chess.PAWN and a.gives_up()


def _exchange(a: Attack) -> bool:
    """A rook for a knight or bishop, and more comes back."""

    return a.kind() == chess.ROOK and a.taken() in _MINOR and a.gives_up() and a.queens \
        and a.men >= 16 and not a.unmasks()


def _exchange_c(a: Attack) -> bool:
    return _exchange(a) and chess.square_file(a.first.to_square) == 2


def _exchange_king(a: Attack) -> bool:
    return _exchange(a) and chess.square_distance(a.first.to_square, a.king) <= 2


def _smothered(a: Attack) -> bool:
    if not a.end.is_checkmate() or "smotheredMate" not in a.themes:
        return False
    board, last = a.mine[-1]
    return board.piece_type_at(last.from_square) == chess.KNIGHT


def _smothered_queen(a: Attack) -> bool:
    """The queen is given on g8, so that a rook has to stand in the king's way."""

    return _smothered(a) and any(
        b.piece_type_at(m.from_square) == chess.QUEEN and m.to_square == chess.G8 for b, m in a.mine
    )


# --------------------------------------------------------------------------- #
# Tactical themes                                                              #
# --------------------------------------------------------------------------- #


def _theme(*names: str) -> Callable[[Attack], bool]:
    wanted = frozenset(names)
    return lambda a: bool(wanted & a.themes)


def _fork(a: Attack, piece: int | None = None) -> bool:
    """One of the moves attacks two things worth more than itself, or left alone."""

    if "fork" not in a.themes or "mate" in a.themes:
        return False
    for b, m in a.mine[:2]:
        kind = b.piece_type_at(m.from_square)
        if kind is None or (piece is not None and kind != piece) or m.promotion:
            continue
        after = b.copy(stack=False)
        after.push(m)
        hit = [
            s for s in after.attacks(m.to_square) & after.occupied_co[chess.BLACK]
            if VALUE[after.piece_type_at(s) or 1] > VALUE[kind]
            or (after.piece_type_at(s) != chess.PAWN and not after.attackers(chess.BLACK, s))
        ]
        if len(hit) >= 2:
            return True
    return False


def _pinned(a: Attack) -> bool:
    """A piece is pinned to its king when a move of the line uses it."""

    if "pin" not in a.themes or "mate" in a.themes:
        return False
    for b, m in a.mine:
        after = b.copy(stack=False)
        after.push(m)
        if _pins(after):
            return True
    return False


def _pins(board: chess.Board) -> bool:
    return any(
        board.piece_type_at(s) not in (chess.PAWN, chess.KING) and board.is_pinned(chess.BLACK, s)
        for s in chess.SquareSet(board.occupied_co[chess.BLACK])
    )


def _pin_made(a: Attack) -> bool:
    if not _pinned(a):
        return False
    before, after = a.board, a.board.copy(stack=False)
    after.push(a.first)
    return not _pins(before) and _pins(after) and a.kind() in (chess.BISHOP, chess.ROOK, chess.QUEEN)


def _pin_used(a: Attack) -> bool:
    """A pinned piece was the guard: something is taken that it seemed to protect."""

    if not _pinned(a) or not a.board.is_capture(a.first):
        return False
    return any(
        a.board.is_pinned(chess.BLACK, s) and a.board.piece_type_at(s) != chess.KING
        for s in a.board.attackers(chess.BLACK, a.first.to_square)
    )


def _pin_attacked(a: Attack) -> bool:
    """A pinned piece cannot leave, so a pawn or a lesser piece goes for it."""

    if not _pinned(a) or a.board.is_capture(a.first):
        return False
    after = a.board.copy(stack=False)
    after.push(a.first)
    return any(
        a.board.is_pinned(chess.BLACK, s) and VALUE[a.board.piece_type_at(s) or 1] >= VALUE[a.kind() or 1]
        for s in after.attacks(a.first.to_square) & after.occupied_co[chess.BLACK]
    )


def _double_check(a: Attack) -> bool:
    after = a.board.copy(stack=False)
    after.push(a.first)
    return len(after.checkers()) >= 2


def _discovered(a: Attack) -> bool:
    return bool({"discoveredAttack", "discoveredCheck", "doubleCheck"} & a.themes)


def _discovered_check(a: Attack) -> bool:
    after = a.board.copy(stack=False)
    after.push(a.first)
    return _discovered(a) and len(after.checkers()) == 1 and a.first.to_square not in after.checkers()


#: Lesson, or lesson and step -> whether a board shows it.
ATTACKS: dict[str, Callable[[Attack], bool]] = {
    "greek_gift": _greek_gift, "f7": _f7,
    "helper": lambda a: any(_helped(a, k) for k in (chess.BISHOP, chess.KNIGHT, chess.PAWN)),
    "h_file": _h_file, "rook_lift": _rook_lift, "shelter": _shelter, "centre_king": _centre_king,
    "pawn_storm": _pawn_storm, "exchange": _exchange, "smothered": _smothered,
}
THEMES: dict[str, Callable[[Attack], bool]] = {
    "fork": _fork, "pin": _pinned, "skewer": _theme("skewer"), "discovered": _discovered,
    "deflection": _theme("deflection", "attraction"), "defender": _theme("capturingDefender"),
    "back_rank": _theme("backRankMate"), "trapped": _theme("trappedPiece"),
    "in_between": _theme("intermezzo"), "quiet": _theme("quietMove"), "defence": _theme("defensiveMove"),
}
#: The boards a lesson's reading is made of.
STEPS: dict[str, Callable[[Attack], bool]] = {
    "greek_gift.knight": _greek_knight, "greek_gift.queen": _greek_queen,
    "greek_gift.trick": lambda a: _on_h7(a) and a.unmasks(),
    "f7.bishop": _f7_bishop, "f7.knight": _f7_knight, "f7.queen": _f7_queen,
    "helper.bishop": lambda a: _helped(a, chess.BISHOP), "helper.knight": lambda a: _helped(a, chess.KNIGHT),
    "helper.pawn": lambda a: _helped(a, chess.PAWN),
    "h_file.mate": lambda a: _h_file(a) and a.end.is_checkmate() and not _h_file_sacrifice(a),
    "h_file.sacrifice": lambda a: _h_file_sacrifice(a) and a.end.is_checkmate(),
    "rook_lift.mate": lambda a: _rook_lift(a) and a.end.is_checkmate(),
    "rook_lift.after": lambda a: _rook_lift(a) and a.gives_up(),
    "shelter.h6": lambda a: _shelter_on(a, chess.H6), "shelter.g7": lambda a: _shelter_on(a, chess.G7),
    "shelter.g6": lambda a: _shelter_on(a, chess.G6),
    "centre_king.e6": _centre_e6, "centre_king.file": _centre_e_file,
    "pawn_storm.pawn": _storm_pawn, "pawn_storm.piece": _storm_piece,
    "exchange.c": _exchange_c, "exchange.king": _exchange_king,
    "smothered.queen": _smothered_queen, "smothered.plain": lambda a: _smothered(a) and not _smothered_queen(a),
    "fork.knight": lambda a: _fork(a, chess.KNIGHT), "fork.queen": lambda a: _fork(a, chess.QUEEN),
    "fork.pawn": lambda a: _fork(a, chess.PAWN),
    "pin.make": _pin_made, "pin.use": _pin_used, "pin.attack": _pin_attacked,
    "skewer.king": lambda a: "skewer" in a.themes and a.board.gives_check(a.first),
    "skewer.queen": lambda a: "skewer" in a.themes and not a.board.gives_check(a.first),
    "discovered.check": _discovered_check, "discovered.double": lambda a: _discovered(a) and _double_check(a),
    "discovered.attack": lambda a: "discoveredAttack" in a.themes and not a.board.is_check()
    and not {"discoveredCheck", "doubleCheck", "mate"} & a.themes,
    "deflection.away": lambda a: "deflection" in a.themes and a.gives_up(),
    "deflection.onto": lambda a: "attraction" in a.themes and a.gives_up() and a.board.gives_check(a.first),
    "defender.take": lambda a: "capturingDefender" in a.themes and a.board.is_capture(a.first),
    "back_rank.plain": lambda a: "backRankMate" in a.themes and len(a.mine) == 1,
    "back_rank.force": lambda a: "backRankMate" in a.themes and len(a.mine) == 2 and a.gives_up(),
    "trapped.queen": lambda a: "trappedPiece" in a.themes and "mate" not in a.themes
    and not a.board.is_capture(a.first) and _wins(a, chess.QUEEN),
    "trapped.piece": lambda a: "trappedPiece" in a.themes and "mate" not in a.themes
    and not a.board.is_capture(a.first) and not _wins(a, chess.QUEEN),
    "in_between.check": lambda a: "intermezzo" in a.themes and a.board.gives_check(a.first),
    "in_between.threat": lambda a: "intermezzo" in a.themes and not a.board.gives_check(a.first),
    "quiet.mate": lambda a: "quietMove" in a.themes and "mate" in a.themes and _calm(a),
    "quiet.win": lambda a: "quietMove" in a.themes and "mate" not in a.themes and _calm(a),
    "defence.hold": lambda a: "defensiveMove" in a.themes and not a.board.is_check() and _calm(a),
    "defence.check": lambda a: "defensiveMove" in a.themes and a.board.is_check(),
}


def _calm(a: Attack) -> bool:
    return not a.board.is_capture(a.first) and not a.board.gives_check(a.first)


def _wins(a: Attack, kind: int) -> bool:
    return any(b.piece_type_at(m.to_square) == kind for b, m in a.mine)


#: Fewer men than this and a board is no picture of a real game any more.
FULL = 18
#: Ideas that belong to emptier boards as well.
_EMPTIER = {"h_file": 14, "smothered": 14, "back_rank": 12, "helper": 16, "rook_lift": 16}


def for_reading(key: str, attack: Attack) -> bool:
    """Whether a board is full enough to stand in a text."""

    return attack.men >= _EMPTIER.get(key.partition(".")[0], FULL)


def patterns(attack: Attack) -> list[str]:
    """Every attack on the king this line shows."""

    return [key for key, shown in ATTACKS.items() if shown(attack)]


__all__ = ["ATTACKS", "Attack", "STEPS", "THEMES", "for_reading", "patterns", "seen_by_attacker"]
