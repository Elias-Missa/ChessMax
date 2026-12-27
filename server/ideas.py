"""The idea behind a mistake: what its line does, in one name.

A name is only given when the line proves it: it has to win material or mate, and
the shape has to be on the board. A mistake that fits no name has none. The new
positions of ``server/followups.py`` pass the same test, whatever their Lichess
theme says, so "the same idea" means one thing everywhere.

Checked on 4,224 Lichess puzzles from 17 themes: 3,686 got a name, and 86% of those
names were also among the puzzle's own themes. The rest were mostly mates and
captures that Lichess files under another theme.
"""

from __future__ import annotations

import random
import sqlite3
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass

import chess

from core.coach import MIN_GAIN, read_line
from server import threats
from server.position_bank import random_positions
from server.tactic_tags import tag_tactics


@dataclass(frozen=True)
class Idea:
    #: As in "The idea: a fork."
    name: str
    #: Lichess's words for it. They only narrow the search; ``idea_of`` decides.
    themes: tuple[str, ...]


IDEAS: dict[str, Idea] = {
    "mate_1": Idea("mate in one", ("mateIn1",)),
    "back_rank": Idea("mate on the back rank", ("backRankMate",)),
    "mate_2": Idea("mate in two", ("mateIn2",)),
    "mate_3": Idea("a longer mate", ("mateIn3", "mateIn4")),
    "hanging": Idea("a piece left to take", ("hangingPiece",)),
    "fork": Idea("a fork", ("fork",)),
    "pin": Idea("a pin", ("pin",)),
    "skewer": Idea("a skewer", ("skewer",)),
    "discovered_attack": Idea("a discovered attack", ("discoveredAttack",)),
    "overloaded_defender": Idea(
        "an overloaded defender", ("deflection", "capturingDefender"),
    ),
    "removed_defender": Idea("taking the defender", ("capturingDefender",)),
    "deflection": Idea("a deflection", ("deflection", "attraction")),
    "zwischenzug": Idea("an in-between move", ("intermezzo",)),
    "trapped": Idea("a trapped piece", ("trappedPiece",)),
    "promotion": Idea("a pawn that queens", ("promotion", "advancedPawn")),
}

_VALUE = {
    chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5, chess.QUEEN: 9, chess.KING: 100,
}
#: No card asks for more of the player's own moves than this. PLACEHOLDER.
MAX_MOVES = 4
#: Bank puzzles read to find one; the first that proves the idea is taken.
CANDIDATES = 40


# --------------------------------------------------------------------------- #
# Reading a line                                                               #
# --------------------------------------------------------------------------- #


def _legal(board: chess.Board, line: Sequence[str]) -> list[chess.Move]:
    scratch, out = board.copy(stack=False), []
    for uci in line:
        try:
            move = scratch.parse_uci(uci)
        except ValueError:
            break
        out.append(move)
        scratch.push(move)
    return out


def _answered(board: chess.Board, moves: list[chess.Move]) -> list[chess.Move]:
    """The line with a reply at its end, so that its last capture can be counted.

    A puzzle's solution stops on the winning move. The reply is the cheapest way to
    take back, or else a move that changes no material.
    """

    if len(moves) % 2 == 0:
        return moves
    scratch = board.copy(stack=False)
    for move in moves:
        scratch.push(move)
    replies = list(scratch.legal_moves)
    square = moves[-1].to_square
    back = [m for m in replies if m.to_square == square]
    if back:
        reply = min(back, key=lambda m: _VALUE[scratch.piece_type_at(m.from_square) or chess.KING])
        return [*moves, reply]
    calm = [m for m in replies if not scratch.is_capture(m) and not m.promotion]
    return [*moves, *(calm or replies)[:1]]


def _sans(board: chess.Board, moves: Sequence[chess.Move]) -> list[str]:
    scratch, out = board.copy(stack=False), []
    for move in moves:
        out.append(scratch.san(move))
        scratch.push(move)
    return out


def _proved(board: chess.Board, moves: list[chess.Move], taken: int) -> tuple[int, int | None] | None:
    """``(own moves needed, mate in)``, or ``None`` when the line wins nothing.

    Needed is the shortest start of the line after which the gain is there and stays.
    """

    sans = _sans(board, moves)
    whole = read_line(board, sans, taken)
    if whole is None:
        return None
    if whole.mate_in is not None:
        return whole.mate_in, whole.mate_in
    needed = None
    for own in range(len(moves) // 2, 0, -1):
        part = read_line(board, sans[: own * 2], taken)
        if part is None or part.gain < MIN_GAIN:
            break
        needed = own
    return None if needed is None else (needed, None)


def lesson_line(fen: str, line: Sequence[str], taken: int = 0) -> list[str]:
    """The part of an engine line worth asking for: up to where it has won.

    After that the engine only goes on playing. A line that wins nothing is one
    move, because its later moves are rarely the only good ones, and so is one that
    needs more than ``MAX_MOVES``.
    """

    board = chess.Board(fen)
    moves = _legal(board, line)
    proved = _proved(board, _answered(board, moves), taken) if moves else None
    own = 1 if proved is None or proved[0] > MAX_MOVES else proved[0]
    return [str(uci) for uci in line[: own * 2 - 1]]


def idea_of(
    fen: str, line: Sequence[str], *, taken: int = 0, last_uci: str | None = None
) -> str | None:
    """The key in ``IDEAS`` that this line proves, or ``None``.

    ``taken`` is what the move before the line took, as in ``core.coach.read_line``.
    A line that prepares its tactic first is named after the tactic.
    """

    board = chess.Board(fen)
    moves = _answered(board, _legal(board, line))
    proved = _proved(board, moves, taken) if moves else None
    if proved is None:
        return None
    own, mate = proved
    if own > MAX_MOVES:
        return None
    if mate is not None:
        if _on_the_back_rank(board, moves):
            return "back_rank"
        return "mate_1" if mate == 1 else "mate_2" if mate == 2 else "mate_3"
    if any(m.promotion for m in moves[: own * 2 - 1 : 2]):
        return "promotion"
    if own == 1:
        return "hanging" if board.is_capture(moves[0]) else None
    scratch = board.copy(stack=False)
    ucis = [m.uci() for m in moves]
    for at in range(0, own * 2 - 2, 2):
        tags = tag_tactics(scratch, ucis[at], last_uci=ucis[at - 1] if at else last_uci, pv_uci=ucis[at:])
        for tag in _BY_TAG:
            if tag in tags:
                return tag
        if _takes_the_guard(scratch, moves[at:]):
            return "removed_defender"
        if _is_trap(scratch, moves[at:]):
            return "trapped"
        scratch.push(moves[at])
        scratch.push(moves[at + 1])
    return None


#: Which name to give when a move fits several: the one that needs most to be true.
_BY_TAG = (
    "overloaded_defender", "deflection", "zwischenzug", "fork", "skewer", "discovered_attack", "pin",
)


def _on_the_back_rank(board: chess.Board, moves: Sequence[chess.Move]) -> bool:
    """A rook or queen mates along the rank, and the king's own pieces shut it in."""

    end = board.copy(stack=False)
    for move in moves:
        end.push(move)
    king, back = end.king(end.turn), 0 if end.turn == chess.WHITE else 7
    if king is None or chess.square_rank(king) != back:
        return False
    along = any(
        chess.square_rank(sq) == back and end.piece_type_at(sq) in (chess.ROOK, chess.QUEEN)
        for sq in end.checkers()
    )
    front = chess.SquareSet(chess.BB_KING_ATTACKS[king] & chess.BB_RANKS[1 if back == 0 else 6])
    return along and sum(end.color_at(sq) == end.turn for sq in front) >= 2


def _takes_the_guard(board: chess.Board, moves: Sequence[chess.Move]) -> bool:
    """Take a piece, and then what it was guarding."""

    guard, prize = moves[0].to_square, moves[2].to_square
    victim = board.piece_at(prize)
    return (
        guard != prize and board.is_capture(moves[0]) and victim is not None
        and victim.color != board.turn and moves[1].from_square != prize
        and prize in board.attacks(guard)
    )


def _guarded(board: chess.Board, capture: chess.Move) -> bool:
    after = board.copy(stack=False)
    after.push(capture)
    return after.is_attacked_by(after.turn, capture.to_square)


def _is_trap(board: chess.Board, moves: Sequence[chess.Move]) -> bool:
    """A quiet move attacks a piece that has no safe square, and the line takes it."""

    if board.is_capture(moves[0]):
        return False
    after = board.copy(stack=False)
    after.push(moves[0])
    if after.is_check():
        return False
    # Follow the piece that is finally taken back to where it stood.
    square = moves[2].to_square
    if moves[1].to_square == square:
        square = moves[1].from_square
    victim = after.piece_at(square)
    if victim is None or victim.color != after.turn or victim.piece_type in (chess.PAWN, chess.KING):
        return False
    if not _loses(after, square, victim.piece_type):
        return False
    for move in after.legal_moves:
        if move.from_square == square:
            gone = after.copy(stack=False)
            gone.push(move)
            if not _takes_well(gone, move.to_square, victim.piece_type):
                return False
    return True


def _loses(board: chess.Board, square: chess.Square, kind: chess.PieceType) -> bool:
    """Would the side that is not to move win the piece on ``square``?"""

    passed = board.copy(stack=False)
    passed.push(chess.Move.null())
    return _takes_well(passed, square, kind)


def _takes_well(board: chess.Board, square: chess.Square, kind: chess.PieceType) -> bool:
    """Can the side to move take on ``square`` and come out ahead?"""

    for move in board.legal_moves:
        if move.to_square != square:
            continue
        taker = board.piece_type_at(move.from_square) or chess.KING
        if _VALUE[taker] < _VALUE[kind] or not _guarded(board, move):
            return True
    return False


# --------------------------------------------------------------------------- #
# The player's mistakes                                                        #
# --------------------------------------------------------------------------- #


def of_mistake(row: sqlite3.Row) -> str | None:
    """The player's idea in a missed tactic, the opponent's in an allowed one."""

    if row["tactic"] == threats.MISSED:
        return idea_of(row["fen"], str(row["solution_moves"] or row["best_move"]).split())
    if row["tactic"] == threats.ALLOWED and row["threat"]:
        played = row["user_actual_move"]
        return idea_of(
            threats.after(row["fen"], played), str(row["threat"]).split(),
            taken=threats.taken(row["fen"], played), last_uci=played,
        )
    return None


def name_stored(connection: sqlite3.Connection, user_id: int) -> None:
    """Name the mistakes that have none yet. One not sorted into its set waits.

    Stored as '' when there is no idea to name, so it is worked out once.
    """

    rows = connection.execute(
        "SELECT * FROM mistake_puzzles WHERE user_id = ? AND idea IS NULL AND tactic IS NOT NULL",
        (int(user_id),),
    ).fetchall()
    if rows:
        with connection:
            connection.executemany(
                "UPDATE mistake_puzzles SET idea = ? WHERE id = ?",
                [(of_mistake(row) or "", row["id"]) for row in rows],
            )


# --------------------------------------------------------------------------- #
# The puzzle bank                                                              #
# --------------------------------------------------------------------------- #


def in_bank(
    connection: sqlite3.Connection,
    idea: str,
    where: str,
    params: Iterable[object] = (),
    *,
    rng: random.Random | None = None,
    skip: Callable[[sqlite3.Row], bool] = lambda _row: False,
) -> sqlite3.Row | None:
    """A random tactical puzzle with this idea, among those that ``where`` allows.

    A theme only says what somebody called it, so the line has to prove the idea.
    """

    themes = IDEAS[idea].themes
    named = " OR ".join("(',' || REPLACE(themes, ' ', '') || ',') LIKE ?" for _ in themes)
    for row in random_positions(
        connection, f"classification = 'tactical' AND ({where}) AND ({named})",
        [*params, *(f"%,{theme},%" for theme in themes)],
        limit=CANDIDATES, rng=rng, classification="tactical",
    ):
        line = str(row["solution_moves"] or row["best_move"]).split()
        if not skip(row) and idea_of(row["fen"], line) == idea:
            return row
    return None


__all__ = ["IDEAS", "Idea", "idea_of", "in_bank", "lesson_line", "name_stored", "of_mistake"]
