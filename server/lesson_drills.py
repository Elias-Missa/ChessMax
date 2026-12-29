"""Drills: one board after another from a lesson, or from all that fit the player's openings.

No score to beat and no end. A board that was missed comes back after a few others, then
boards never seen, then the one seen longest ago. A lesson that is not finished keeps
enough boards back for its two tests.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from core import courses
from core.lessons import board_of
from server import lessons, practice

#: Every lesson that fits the player's openings, mixed.
MINE = "mine"
#: Boards in between before a missed one comes back. PLACEHOLDER.
BETWEEN = 4
#: Boards an unfinished lesson keeps for its tests.
KEPT = 2 * lessons.ASKED


def _keys(connection: sqlite3.Connection, user_id: int, key: str) -> list[str]:
    if key != MINE:
        courses.catalog()[key]
        return [key]
    return [k for k in lessons.mine(connection, user_id) if courses.catalog()[k]["kind"] != "attack"]


def _asked(connection: sqlite3.Connection, user_id: int, keys: list[str]) -> list[sqlite3.Row]:
    marks = ",".join("?" * len(keys))
    return connection.execute(
        f"SELECT * FROM lesson_drills WHERE user_id = ? AND lesson IN ({marks}) ORDER BY id DESC", (user_id, *keys),
    ).fetchall()


def next_board(connection: sqlite3.Connection, user_id: int, key: str) -> dict[str, Any] | None:
    """The next board of a drill. ``KeyError`` for an unknown lesson."""

    keys = _keys(connection, user_id, key)
    if not keys:
        return None
    asked = _asked(connection, user_id, keys)
    latest: dict[str, tuple[int, sqlite3.Row]] = {}
    for ago, row in enumerate(asked):
        latest.setdefault(row["board"], (ago, row))
    missed = [(ago, row) for ago, row in latest.values() if not row["correct"] and ago >= BETWEEN]
    if missed:
        return _shown(max(missed, key=lambda one: one[0])[1]["board"], connection, user_id, key)
    done = {row[0] for row in connection.execute(
        "SELECT DISTINCT lesson FROM lesson_runs WHERE user_id = ? AND finished_at IS NOT NULL", (user_id,)
    )}
    # Lessons take turns, the one asked longest ago first.
    turns = {k: next((ago for ago, row in enumerate(asked) if row["lesson"] == k), len(asked)) for k in keys}
    for one in sorted(keys, key=lambda k: (-turns[k], keys.index(k))):
        fresh = lessons.unseen(connection, user_id, one)[0 if one in done else KEPT:]
        if fresh:
            return _shown(board_of(fresh[0]["fen"]), connection, user_id, key)
    if not latest:
        return None
    return _shown(max(latest.values(), key=lambda one: one[0])[1]["board"], connection, user_id, key)


def _shown(board: str, connection: sqlite3.Connection, user_id: int, key: str) -> dict[str, Any] | None:
    question = courses.question_at(board)
    if question is None:
        return None
    return {"fen": question["fen"], "drill": key, "score": score(connection, user_id, key)}


def score(connection: sqlite3.Connection, user_id: int, key: str) -> dict[str, int]:
    keys = _keys(connection, user_id, key)
    rows = _asked(connection, user_id, keys) if keys else []
    return {"asked": len(rows), "right": sum(row["correct"] for row in rows)}


def answer(
    connection: sqlite3.Connection, user_id: int, key: str, fen: str, move: str, so_far: list[str],
) -> dict[str, Any]:
    """Judge a move. ``KeyError`` when no lesson has this board."""

    board = board_of(fen)
    of, question = next((
        (one, q) for one in _keys(connection, user_id, key) for q in courses.questions(one) if board_of(q["fen"]) == board
    ), (None, None))
    if of is None or question is None:
        raise KeyError(fen)
    result = lessons.judged(question, so_far, move)
    if result["status"] == "continue":
        return result
    lesson = courses.catalog()[of]
    with connection:
        connection.execute(
            "INSERT INTO lesson_drills (user_id, lesson, board, move, correct, answered_at) VALUES (?, ?, ?, ?, ?, ?)",
            (user_id, lesson["key"], board_of(question["fen"]), move, int(result["correct"]), practice.now_text()),
        )
    return {
        **result, "lesson": {"key": lesson["key"], "name": lesson["name"], "rule": lesson["rule"]},
        "score": score(connection, user_id, key),
    }


__all__ = ["MINE", "answer", "next_board", "score"]
