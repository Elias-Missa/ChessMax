"""Tactics from the player's own games: the ones missed and the ones allowed.

A mistake is ``missed`` when the best move won material or mated, and ``allowed``
when the answer to the move played did (``findings.tactics_of``, the same reading
the report uses). An allowed one asks two things: find it for the opponent, then
play a move that stops it. Which question comes first depends on the board:

* ``threat``: the opponent was already threatening it before the player moved.
  A search of the position with the turn passed over finds the same move.
* ``allows``: the player's own move made it possible. In one real 162-game report
  that was 118 of 175; 45 were threats already and in 12 the player was in check.

Everything is kept on the ``mistake_puzzles`` row, so it is worked out once.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Callable, Sequence
from typing import Any

import chess

from core.coach import does, is_tactic, read_line, taken_by
from server.findings import tactics_of

logger = logging.getLogger("server.threats")

MISSED, ALLOWED, OTHER = "missed", "allowed", "other"
#: What "Your Mistakes" can be limited to.
SETS = (ALLOWED, MISSED, OTHER)
DEPTH = 14

AnalysisFn = Callable[..., Any]


def line_uci(fen: Any, line: dict[str, Any]) -> list[str]:
    """The engine's main line as UCI, as far as it can be replayed."""

    out: list[str] = []
    if fen:
        board = chess.Board(str(fen))
        for san in line.get("pv_san") or []:
            try:
                out.append(board.push_san(san).uci())
            except ValueError:
                break
    return out or ([str(line["uci"])] if line.get("uci") else [])


def line_san(fen: str, line: Sequence[str]) -> list[str]:
    """The other way round, stopping where a move does not fit."""

    board, out = chess.Board(fen), []
    for uci in line:
        try:
            move = board.parse_uci(uci)
        except ValueError:
            break
        out.append(board.san(move))
        board.push(move)
    return out


def of_details(
    detail: dict[str, Any], next_detail: dict[str, Any] | None
) -> tuple[str, list[str]]:
    """``(set, the opponent's line)`` from two neighbouring stored review moves."""

    tactic = next(iter(tactics_of(detail, next_detail)), None)
    if tactic is None or tactic.kind == MISSED:
        return tactic.kind if tactic else OTHER, []
    return ALLOWED, answer_uci(detail, tactic.line)


def answer_uci(detail: dict[str, Any], line: Sequence[str]) -> list[str]:
    """A line that answers a stored move, as UCI."""

    return line_uci(after(detail["fen_before"], detail["move_uci"]), {"pv_san": line})


def _search(fen: str, analyzer: AnalysisFn) -> list[str]:
    top = analyzer(fen, depth=DEPTH, multipv=1).get("top_moves") or []
    return [str(m) for m in top[0].get("pv") or [top[0]["move"]]] if top else []


def wins(fen: str, line: Sequence[str], taken: int = 0) -> bool:
    return is_tactic(read_line(chess.Board(fen), line_san(fen, line), taken))


def taken(fen: str, move: str) -> int:
    return taken_by(chess.Board(fen), chess.Move.from_uci(move))


def by_engine(
    fen: str, move: str, best_line: Sequence[str], analyzer: AnalysisFn
) -> tuple[str, list[str]]:
    """The same reading for a mistake with no stored review."""

    if wins(fen, best_line):
        return MISSED, []
    reached = after(fen, move)
    if chess.Board(reached).is_game_over():
        return OTHER, []
    reply = _search(reached, analyzer)
    return (ALLOWED, reply) if wins(reached, reply, taken(fen, move)) else (OTHER, [])


def after(fen: str, move: str) -> str:
    board = chess.Board(fen)
    board.push_uci(move)
    return board.fen()


def passed(fen: str) -> str | None:
    """The position with the turn passed over. ``None`` in check, where it cannot be."""

    board = chess.Board(fen)
    if board.is_check():
        return None
    board.push(chess.Move.null())
    return board.fen()


def _save(connection: sqlite3.Connection, puzzle_id: int, **fields: Any) -> None:
    with connection:
        connection.execute(
            f"UPDATE mistake_puzzles SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ?",
            (*fields.values(), puzzle_id),
        )


def sort_stored(connection: sqlite3.Connection, user_id: int) -> None:
    """Put mistakes saved before there were sets into theirs, from their reviews.

    One without a stored review waits for an engine (``sort_some``, ``question``).
    """

    rows = connection.execute(
        "SELECT id, fen, game_id, ply_number, solution_moves, best_move FROM mistake_puzzles "
        "WHERE user_id = ? AND tactic IS NULL", (int(user_id),),
    ).fetchall()
    for row in rows:
        if wins(row["fen"], str(row["solution_moves"] or row["best_move"]).split()):
            _save(connection, row["id"], tactic=MISSED)
            continue
        details = _review_details(connection, user_id, row)
        if details is not None:
            kind, line = of_details(*details)
            _save(connection, row["id"], tactic=kind, threat=" ".join(line) or None)


def sort_some(
    connection: sqlite3.Connection, user_id: int, analyzer: AnalysisFn | None, limit: int = 10
) -> None:
    """Sort the newest that no review could, a few at a time: each takes two short
    searches, and the player is waiting for the set to open."""

    if analyzer is None:
        return
    for row in connection.execute(
        "SELECT * FROM mistake_puzzles WHERE user_id = ? AND tactic IS NULL "
        "ORDER BY id DESC LIMIT ?", (int(user_id), limit),
    ).fetchall():
        try:
            _work_out(connection, row, analyzer)
        except (RuntimeError, OSError, ValueError):
            logger.warning("could not sort mistake %s", row["id"], exc_info=True)
            return


def _review_details(
    connection: sqlite3.Connection, user_id: int, row: sqlite3.Row
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    game = str(row["game_id"] or "")
    if not game:
        return None
    # A scan stores the site's own id and counts from 0; a report does neither.
    moves = connection.execute(
        "SELECT m.detail FROM review_moves m JOIN best_reviews r ON r.review_id = m.review_id "
        "WHERE r.user_id = ? AND r.game_id IN (?, ?, ?) AND m.ply BETWEEN ? AND ? ORDER BY m.ply",
        (user_id, game, f"chesscom:{game}", f"lichess:{game}",
         int(row["ply_number"]), int(row["ply_number"]) + 2),
    ).fetchall()
    details = [json.loads(m["detail"]) if m["detail"] else {} for m in moves]
    for detail, after in zip(details, details[1:]):
        if detail.get("fen_before") == row["fen"] and after.get("top_lines"):
            return detail, after
    return None


def question(
    connection: sqlite3.Connection, puzzle_id: int, analyzer: AnalysisFn | None
) -> dict[str, Any] | None:
    """What to ask before the move itself, or ``None``. Holds the answer (``line``)."""

    row = connection.execute(
        "SELECT * FROM mistake_puzzles WHERE id = ?", (int(puzzle_id),)
    ).fetchone()
    if row is None:
        return None
    if analyzer is not None and (
        row["tactic"] is None or (row["tactic"] == ALLOWED and row["standing"] is None)
    ):
        try:
            _work_out(connection, row, analyzer)
        except (RuntimeError, OSError, ValueError):
            logger.warning("could not look for the threat in mistake %s", puzzle_id, exc_info=True)
        row = connection.execute(
            "SELECT * FROM mistake_puzzles WHERE id = ?", (int(puzzle_id),)
        ).fetchone()
    if row["tactic"] != ALLOWED or not row["threat"]:
        return None
    if row["standing"]:
        form, line = "threat", str(row["standing"]).split()
        fen = start = passed(row["fen"])
        played = None
    else:
        form, line = "allows", str(row["threat"]).split()
        fen, start = after(row["fen"], row["user_actual_move"]), row["fen"]
        played = chess.Move.from_uci(row["user_actual_move"])
    sans = line_san(fen, line) if fen else []
    if not sans:
        return None
    return {
        "form": form, "fen": fen, "line": line[:len(sans)],
        "says": does(chess.Board(start), sans, played),
        "move_uci": row["user_actual_move"],
        "move_san": line_san(row["fen"], [row["user_actual_move"]])[0],
    }


def _work_out(connection: sqlite3.Connection, row: sqlite3.Row, analyzer: AnalysisFn) -> None:
    kind, threat = row["tactic"], str(row["threat"] or "").split()
    if kind is None:
        kind, threat = by_engine(
            row["fen"], row["user_actual_move"],
            str(row["solution_moves"] or row["best_move"]).split(), analyzer,
        )
    standing = None
    if kind == ALLOWED and threat:
        waiting = passed(row["fen"])
        line = _search(waiting, analyzer) if waiting else []
        standing = " ".join(line) if line[:1] == threat[:1] and wins(waiting, line) else ""
    _save(connection, row["id"], tactic=kind, threat=" ".join(threat) or None, standing=standing)


def ask_payload(asked: dict[str, Any] | None) -> dict[str, Any] | None:
    """The question without its answer."""

    if asked is None:
        return None
    out = {k: asked[k] for k in ("form", "fen")}
    # Before a standing threat the player's own move is still a secret.
    return out if asked["form"] == "threat" else {
        **out, "move_uci": asked["move_uci"], "move_san": asked["move_san"],
    }


__all__ = [
    "ALLOWED", "MISSED", "OTHER", "SETS", "after", "answer_uci", "ask_payload", "by_engine", "line_san", "line_uci",
    "of_details", "passed", "question", "sort_some", "sort_stored", "taken", "wins",
]
