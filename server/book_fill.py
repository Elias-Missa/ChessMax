"""Fill the biggest gaps of a repertoire, one move at a time.

Each step answers the likeliest position that has no move yet. The move the
player already makes there wins if the engine has nothing against it: a
repertoire built from habits is half learned before it is practised. Otherwise
it is the best-ranked candidate that is sound.

Nothing is guessed. Without an engine and without opening statistics there is
no reason to prefer a move, and the step says so instead of picking one.
"""

from __future__ import annotations

import sqlite3
from typing import Any

import chess

from core.opening_book import OpeningBookConstants
from server import book_report, openings_build
from server.openings_build import AnalyzeFn, moves_of_line

#: Centipawns a move may be behind the engine's best and still be chosen.
#: PLACEHOLDER: about what a gambit played on purpose costs.
SOUND_CP = 60
#: How often the player must have made a move for it to count as a habit.
HABIT_GAMES = 2


def step(
    connection: sqlite3.Connection,
    user_id: int,
    color: str,
    *,
    analyze_fn: AnalyzeFn | None,
    fen: str | None = None,
    allow_network: bool = True,
) -> dict[str, Any]:
    """Answer one gap. ``fen`` keeps to what follows from there.

    Returns ``added`` with the move and why, or ``stopped`` with the reason.
    """

    constants = OpeningBookConstants.load()
    measured = book_report.measure(connection, user_id, color, constants)
    # Ask until there is something to answer, or nobody left to ask.
    for _ in range(5 if allow_network else 0):
        if not book_report.look_up(measured, 2) or measured.coverage.gaps or not measured.coverage.ask:
            break
    gaps = measured.coverage.gaps
    if fen:
        inside = book_report.book_coverage.under(
            measured.book.spots, book_report.position_key(fen)
        ) | {book_report.position_key(fen)}
        gaps = [g for g in gaps if g.key in inside]
    if not gaps:
        unknown = measured.coverage.ask or (color == "black" and not measured.book.edges)
        return {
            "added": None,
            "stopped": "unknown" if unknown else "complete",
            "message": "There are no opening statistics to go on, so nobody knows which replies come next."
            if unknown else "Every reply that comes up often enough has an answer.",
        }
    gap = book_report.gap_payload(measured, gaps[0])
    choice = _choose(connection, user_id, gap["fen"], color, measured, analyze_fn, allow_network)
    if choice is None:
        return {
            "added": None, "stopped": "no_evidence", "gap": gap,
            "message": "No engine and no opening statistics here, so there is nothing to choose a move by.",
        }
    path = [*gap["path"], choice["uci"]]
    spot = measured.book.spots.get(gaps[0].key)
    start = chess.STARTING_FEN
    if spot is not None and not _legal_from_start(path):
        # A chapter that began from its own position has no way from the start.
        start, path = spot.fen, [u for u in (gaps[0].uci, choice["uci"]) if u]
    saved = openings_build.add_moves(
        connection, user_id, color=color, moves=moves_of_line(start, path)
    )
    return {
        "added": {**choice, "path": gap["path"], "chance": gap["chance"], "opening": gap["opening"]},
        "edge_ids": [s["edge_id"] for s in saved if s["new"]], "stopped": None,
    }


def _legal_from_start(path: list[str]) -> bool:
    board = chess.Board()
    for uci in path:
        if chess.Move.from_uci(uci) not in board.legal_moves:
            return False
        board.push_uci(uci)
    return True


def _choose(
    connection: sqlite3.Connection, user_id: int, fen: str, color: str,
    measured: book_report.Measured, analyze_fn: AnalyzeFn | None, allow_network: bool,
) -> dict[str, Any] | None:
    found = openings_build.candidates_for(
        connection, fen, user_id=user_id, color=color, analyze_fn=analyze_fn,
        allow_network=allow_network,
    )
    rows = found["candidates"]
    checked = any(r["loss_cp"] is not None for r in rows)
    sound = [r for r in rows if not checked or (r["loss_cp"] is not None and r["loss_cp"] <= SOUND_CP)]
    key = found["fen_key"]
    habits = measured.own.moves.get(key)
    if habits:
        uci, times = habits.most_common(1)[0]
        kept = next((r for r in sound if r["uci"] == uci), None)
        if times >= HABIT_GAMES and checked and not kept and all(r["uci"] != uci or r["loss_cp"] is None for r in rows):
            # The engine lists only its first few choices; ask about this one.
            value = openings_build.evals_for(connection, fen, [uci], analyze_fn).get(uci)
            best = max(r["eval_cp"] for r in rows if r["eval_cp"] is not None)
            if value is not None and best - value <= SOUND_CP:
                kept = {"eval_cp": value, "peer_score": None}
        if times >= HABIT_GAMES and (kept or not checked):
            board = chess.Board(fen)
            return {
                "uci": uci, "san": board.san(chess.Move.from_uci(uci)),
                "eval_cp": kept["eval_cp"] if kept else None, "peer_score": kept["peer_score"] if kept else None,
                "why": f"You already play it: {times} of your games.",
            }
    known = [r for r in sound if checked or r["master_games"] or r["peer_games"]]
    if not known:
        return None
    best = next((r for r in known if not r["obscure"] and not r["low_sample"]), known[0])
    reasons = [
        words for words, true in (
            ("the engine's first choice", best["loss_cp"] == 0),
            ("the masters' main move", best["master_share"] >= 0.4),
            ("scores best at your level", best["signals"]["results"] is True),
        ) if true
    ]
    return {
        **{k: best[k] for k in ("uci", "san", "eval_cp", "peer_score")},
        "why": (", ".join(reasons).capitalize() + ".") if reasons
        else "Sound, and played often enough to be worth knowing.",
    }


__all__ = ["HABIT_GAMES", "SOUND_CP", "step"]
