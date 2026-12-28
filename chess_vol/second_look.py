"""A second look at each mistake: both of its lines searched again and played out.

The first search shares its time among several lines, and each stops wherever the
search did, often in the middle of an exchange. Here one more search follows the
better move, and one the answer to the move played, until nothing has been taken
for a while. ``core.coach.reasons`` then names only what both looks show.

Measured on 408 mistakes from 300 quick reviews: 47% get a reason, and 93% of the
reasons hold when they are searched again to depth 17. Without the second look only
11% can have one. Depths 12, 14 and 16 did equally well after a quick review, at
150, 270 and 640 ms a mistake (``docs/guide/measurement.md``).
"""

from __future__ import annotations

import queue
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import chess

from chess_vol.game_review import seen
from core.coach import reasons
from core.evaluation import win_prob_cp
from core.grading import GOOD_MAX, MISTAKE_MIN
from core.lines import quiet_points, replay
from core.volatility import EngineLike, TopLine, _build_top_lines, info_to_cp

if TYPE_CHECKING:
    from chess_vol.analyze import PlyResult

#: A line is done with this many half-moves, the last ``CALM`` without a capture.
LENGTH, CALM = 10, 4
#: Shorter searches that finish a line when the first one has stopped too early.
FINISHES = 3
#: Half-moves from which on two positions are worth comparing, and how many pairs
#: are tried. PLACEHOLDER: after two moves each the plans begin to show.
COMPARE_FROM, COMPARE_TRIES = 4, 3


@dataclass(frozen=True)
class Look:
    depth: int
    #: Points from which a move that lost them is looked at again.
    least: float
    #: Whether a mistake without a reason gets two positions to compare.
    compares: bool


#: A quick review has no time for more than its mistakes: about 0.8 s a game. A
#: full one takes minutes, so inaccuracies and the comparisons hardly count there.
QUICK = Look(depth=12, least=MISTAKE_MIN, compares=False)
FULL = Look(depth=16, least=GOOD_MAX, compares=True)


def wanted(depth: int) -> Look:
    """The second look that fits a review of this depth."""

    return QUICK if depth < 14 else FULL


def look_again(
    plies: Sequence[PlyResult], losses: Sequence[float | None], engines: Sequence[EngineLike], look: Look
) -> None:
    """Fill in ``again`` where a move lost enough and has none, on all ``engines`` at once."""

    waiting = [
        index for index, (ply, loss) in enumerate(zip(plies, losses, strict=True))
        if loss is not None and loss >= look.least and ply.again is None
    ]

    def run(engine: EngineLike, index: int) -> None:
        ply, after = plies[index], plies[index + 1] if index + 1 < len(plies) else None
        if after is None and ply.answer is None:
            ply.answer = answer_to(engine, ply.fen_after, look.depth)[1]
        best = ply.volatility.top_lines[:1]
        reply = after.volatility.top_lines[:1] if after is not None else [ply.answer] if ply.answer else []
        ply.again = (
            play_out(engine, ply.fen_before, best[0].uci, look.depth) if best else [],
            play_out(engine, ply.fen_after, reply[0].uci, look.depth) if reply else [],
        )
        loss = losses[index]
        if look.compares and loss >= MISTAKE_MIN and not reasons(
            ply.fen_before, ply.move_uci, seen(plies, index), loss
        ):
            ply.positions = compare(engine, ply, look.depth)

    if len(engines) == 1:
        for index in waiting:
            run(engines[0], index)
        return
    free: queue.Queue[EngineLike] = queue.Queue()
    for engine in engines:
        free.put(engine)

    def borrow(index: int) -> None:
        engine = free.get()
        try:
            run(engine, index)
        finally:
            free.put(engine)

    with ThreadPoolExecutor(max_workers=len(engines)) as executor:
        list(executor.map(borrow, waiting))


def answer_to(engine: EngineLike, fen: str, depth: int) -> tuple[int | None, TopLine | None]:
    """The best move in ``fen``: its score for the side to move, and its line."""

    board = chess.Board(fen)
    infos = [] if board.is_game_over() else engine.analyse(board, depth=depth, multipv=1)
    if not infos:
        return None, None
    value = info_to_cp(infos[0], board.turn)
    return value, next(iter(_build_top_lines(board, [(value, infos[0])])), None)


def play_out(engine: EngineLike, fen: str, first: str, depth: int) -> list[str]:
    """The line that starts with ``first``, in SAN, up to a quiet end."""

    board = chess.Board(fen)
    line: list[str] = []
    calm = 0

    def done() -> bool:
        return board.is_game_over() or (len(line) >= LENGTH and calm >= CALM)

    def play(moves: Sequence[chess.Move]) -> None:
        nonlocal calm
        for move in moves:
            if done() or move not in board.legal_moves:
                return
            calm = 0 if board.is_capture(move) or move.promotion else calm + 1
            line.append(board.san(move))
            board.push(move)

    play([chess.Move.from_uci(first)])
    for search in (depth, *[min(depth - 2, 12)] * FINISHES):
        if done():
            break
        length = len(line)
        infos = engine.analyse(board, depth=search, multipv=1)
        play((infos[0].get("pv") or []) if infos else [])
        if len(line) == length:
            break
    return line


def compare(engine: EngineLike, ply: PlyResult, depth: int) -> dict[str, Any] | None:
    """Where the better move and the move played lead after equally many moves.

    ``{"kind": "positions", "moves", "better", "played"}``, each with ``fen``,
    ``line`` and ``chance``, the winning chances of the player who moved. Only a
    pair that is as far apart as a mistake is kept: the lines get less exact with
    every move, and at the end of one in five the better move is hardly ahead.
    """

    board = chess.Board(ply.fen_before)
    side = board.turn
    better, reply = ply.again or ([], [])
    lines = {
        "better": replay(board, better),
        "played": replay(board, [ply.san, *reply]),
    }
    quiet = [{p.at for p in quiet_points(board, line, side)} for line in lines.values()]
    for moves in sorted(n for n in quiet[0] & quiet[1] if n >= COMPARE_FROM)[:COMPARE_TRIES]:
        found: dict[str, Any] = {"kind": "positions", "moves": moves}
        for name, line in lines.items():
            reached, sans = board.copy(stack=False), []
            for move in line[:moves]:
                sans.append(reached.san(move))
                reached.push(move)
            if reached.is_game_over():
                return None
            infos = engine.analyse(reached, depth=depth, multipv=1)
            if not infos:
                return None
            found[name] = {
                "fen": reached.fen(), "line": sans,
                "chance": round(win_prob_cp(info_to_cp(infos[0], side)), 3),
            }
        if 100 * (found["better"]["chance"] - found["played"]["chance"]) >= MISTAKE_MIN:
            return found
    return None


__all__ = ["FULL", "QUICK", "Look", "answer_to", "compare", "look_again", "play_out", "wanted"]
