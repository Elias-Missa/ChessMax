"""Practising a repertoire line by line.

A session is a set of positions to be asked and the fewest lines that pass
through all of them. The page plays the known moves itself and stops where the
player has to answer, so every question arrives the way it does in a game.

Answers go to the same cards as the practice queue (``server/practice.py``).
"""

from __future__ import annotations

import sqlite3
from typing import Any, Literal

import chess

from core import book_coverage
from core.opening_book import OpeningBookConstants
from core.repertoire import BLACK, WHITE, position_key
from server import book_report, practice, repertoire
from server.openings_build import MINE

Mode = Literal["mix", "due", "learn", "all"]
#: The most one session asks, however much is saved.
MOST = 200


def session(
    connection: sqlite3.Connection,
    user_id: int,
    *,
    mode: Mode = "mix",
    color: str | None = None,
    opening: str | None = None,
    fen: str | None = None,
) -> dict[str, Any]:
    """The lines to play through now. ``fen`` limits it to what follows from there."""

    constants = OpeningBookConstants.load()
    practice.sync_repertoire(connection, user_id)
    runs: list[dict[str, Any]] = []
    waiting = {"due": 0, "new": 0}
    room = constants.session_moves
    sides = [c for c in (WHITE, BLACK) if color in (None, c)]
    picked: list[tuple[float, book_report.Measured, dict[str, Any], str, dict[str, Any]]] = []
    for side in sides:
        measured = book_report.measure(connection, user_id, side, constants)
        cards = book_report.load_cards(connection, user_id, side)
        labels = book_report.labels_of(measured.book)
        scope = (
            book_coverage.under(measured.book.spots, position_key(fen)) if fen
            else set(measured.book.spots)
        )
        for key in scope:
            card, spot = cards.get(key), measured.book.spots[key]
            if card is None or not spot.moves or (opening and labels.get(key) != opening):
                continue
            waiting["due"] += card["due"]
            waiting["new"] += card["new"]
            picked.append((measured.coverage.reach.get(key, 0.0), measured, card, key, labels))

    due = [p for p in picked if p[2]["due"]]
    # Missed last time first, then what comes up most.
    due.sort(key=lambda p: (p[2]["last_correct"] != 0, -p[0], p[2]["due_at"]))
    # A move is learned after the moves that lead to it, so commoner means earlier.
    new = sorted((p for p in picked if p[2]["new"]), key=lambda p: (-p[0], _ply(p), p[3]))
    if mode == "due":
        chosen = due
    elif mode == "learn":
        chosen = new[: constants.session_new]
    elif mode == "all":
        chosen = sorted(picked, key=lambda p: (-p[0], _ply(p), p[3]))
    else:
        chosen = due[:room]
        chosen += new[: min(constants.session_new, room - len(chosen))]
    chosen = chosen[:MOST]

    for side in sides:
        mine = [p for p in chosen if p[1].book.color == side]
        if mine:
            runs += _runs(mine[0][1].book, {p[3]: p[2] for p in mine}, mine[0][4])
    return {
        "mode": mode, "asked": len(chosen), "saved": len(picked), "waiting": waiting, "runs": runs,
    }


def _ply(picked: tuple[float, book_report.Measured, dict[str, Any], str, Any]) -> int:
    return chess.Board(picked[1].book.spots[picked[3]].fen).ply()


def _runs(
    book: book_report.Book, wanted: dict[str, dict[str, Any]], labels: dict[str, str]
) -> list[dict[str, Any]]:
    """The fewest lines, near enough, that pass every wanted position."""

    notes = {(e["fen_key"], e["uci"]): e["note"] for e in book.edges}
    left = {key: 1.0 for key in wanted}
    runs = []
    while left:
        lines = [book_coverage.best_line(book.spots, root, left) for root in book.roots]
        line = max(lines, key=lambda one: sum(1 for key, _ in one if key in left), default=[])
        asked = [key for key, _ in line if key in left]
        if not asked:
            break
        moves = []
        for key, uci in line:
            spot = book.spots[key]
            board = chess.Board(spot.fen)
            moves.append({
                "fen": spot.fen, "uci": uci, "san": board.san(chess.Move.from_uci(uci)),
                "mine": spot.mine, "ask": key in left,
                "new": key in left and wanted[key]["new"],
                "missed": wanted[key]["missed"] if key in left else 0,
                "accepted": [u for u, _ in spot.moves] if spot.mine else [],
                "note": notes.get((key, uci)),
                "last": not book.spots[dict(spot.moves)[uci]].moves,
            })
        runs.append({
            "color": book.color, "opening": labels.get(asked[-1], book_report.OTHER), "moves": moves,
        })
        for key in asked:
            del left[key]
    return runs


def answer(
    connection: sqlite3.Connection,
    user_id: int,
    *,
    color: str,
    fen: str,
    uci: str,
    hinted: bool,
    analyzer: Any,
) -> dict[str, Any] | None:
    """Judge one answer and move its card. ``None`` when nothing is saved there.

    Another good move still counts as a miss while the repertoire goes on from
    here, because the next moves depend on the saved one. Where the line ends,
    a move that is as good costs nothing.
    """

    key = position_key(fen)
    rows = connection.execute(
        """
        SELECT e.uci, e.san, e.note, e.child_key FROM opening_edges e
        JOIN opening_nodes n ON n.id = e.node_id
        WHERE e.user_id = ? AND n.color = ? AND n.fen_key = ? AND e.role = ? ORDER BY e.id
        """,
        (user_id, color, key, MINE),
    ).fetchall()
    if not rows:
        return None
    board = chess.Board(fen)
    move = chess.Move.from_uci(uci)
    if move not in board.legal_moves:
        raise ValueError(f"{uci} is not legal in that position")
    saved = {row["uci"] for row in rows}
    result: dict[str, Any] = {
        "correct": uci in saved, "played_san": board.san(move),
        "expected_uci": rows[0]["uci"], "expected_san": rows[0]["san"], "note": rows[0]["note"],
        "also_good": None,
    }
    if uci not in saved:
        result["also_good"] = practice.near_best(fen, uci, analyzer)
        ends = connection.execute(
            "SELECT 1 FROM opening_edges e JOIN opening_nodes n ON n.id = e.node_id "
            "WHERE e.user_id = ? AND n.color = ? AND n.fen_key = ? LIMIT 1",
            (user_id, color, rows[0]["child_key"]),
        ).fetchone() is None
        if ends and result["also_good"]:
            return {**result, "counted": False, "due_at": None}
    done = repertoire.record_attempt(
        connection, user_id, card_id=f"{color}:{key}", fen=fen, expected_uci=rows[0]["uci"],
        played_uci=uci, correct=uci in saved and not hinted, verdict="book",
    )
    return {**result, "counted": True, "due_at": done["due_at"]}


__all__ = ["MOST", "Mode", "answer", "session"]
