"""What the Training page shows before a mode is chosen."""

from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import APIRouter, Depends

from server import debrief, king_safety, practice
from server.deps import current_user, get_connection

#: mode -> count, successes and the newest time, all for one player.
_RESULTS = {
    "evalhold": "SELECT COUNT(*), SUM(passed), MAX(timestamp) FROM hold_results "
    "WHERE mode = 'evalhold' AND user_id = ?",
    "defense": "SELECT COUNT(*), SUM(passed), MAX(timestamp) FROM hold_results "
    "WHERE mode = 'defense' AND user_id = ?",
    "endgame": "SELECT COUNT(*), SUM(passed), MAX(created_at) FROM endgame_results "
    "WHERE user_id = ?",
    "forced": "SELECT COUNT(*), SUM(passed), MAX(timestamp) FROM forced_attempts "
    "WHERE user_id = ?",
    "guess": "SELECT COUNT(*), SUM(ABS(guessed_eval_cp - actual_eval_cp) <= 100), "
    "MAX(timestamp) FROM guess_attempts WHERE user_id = ?",
    "mistakes": "SELECT COUNT(*), SUM(r.remembered), MAX(r.answered_at) "
    "FROM practice_reviews r JOIN practice_cards c ON c.id = r.card_id "
    "WHERE c.kind = 'mistake' AND r.user_id = ?",
    "threats": "SELECT COUNT(*), SUM(r.remembered), MAX(r.answered_at) "
    "FROM practice_reviews r JOIN practice_cards c ON c.id = r.card_id "
    "JOIN mistake_puzzles m ON c.ref = CAST(m.id AS TEXT) "
    "WHERE c.kind = 'mistake' AND m.tactic = 'allowed' AND r.user_id = ?",
    "safe": "SELECT COUNT(*), SUM(correct), MAX(answered_at) FROM safe_answers WHERE user_id = ?",
    "twins": "SELECT COUNT(*), SUM(correct AND COALESCE(proved, 1)), MAX(answered_at) FROM twin_answers WHERE user_id = ?",
    "thinking": "SELECT COUNT(*), SUM(right), MAX(answered_at) FROM thinking WHERE right IS NOT NULL AND user_id = ?",
    "debrief": "SELECT COUNT(*), SUM(found), MAX(answered_at) FROM debrief_moments "
    "WHERE user_id = ? AND reason IS NOT NULL",
    "lessons": "SELECT COUNT(*), SUM(correct), MAX(answered_at) FROM lesson_answers WHERE part = 'after' AND user_id = ?",
    "plans": "SELECT COUNT(*), SUM(good), MAX(answered_at) FROM plan_answers WHERE user_id = ?",
    "practice": "SELECT COUNT(*), SUM(remembered), MAX(answered_at) "
    "FROM practice_reviews WHERE user_id = ?",
    "playout": "SELECT COUNT(*), SUM(result = 'win'), MAX(timestamp) FROM playouts "
    "WHERE result != 'ended' AND user_id = ?",
}

def learning(connection: sqlite3.Connection, user_id: int) -> dict[str, Any]:
    """First tries on game decisions and recall after a week apart are distinct.

    Recall counts only cards the player was asked, not feed misses or moves of games.
    """
    decisions = connection.execute(
        "SELECT COUNT(found), SUM(found) FROM debrief_moments WHERE user_id = ? "
        "AND answered_at >= datetime('now', '-30 days')", (user_id,),
    ).fetchone()
    recall = connection.execute(
        "SELECT COUNT(*), SUM(remembered) FROM practice_reviews WHERE user_id = ? "
        "AND source = 'practice' AND elapsed_days >= 7 AND datetime(answered_at) >= datetime('now', '-30 days')",
        (user_id,),
    ).fetchone()
    last = connection.execute(
        "SELECT reason FROM debrief_moments WHERE user_id = ? AND reason IS NOT NULL "
        "AND answered_at >= datetime('now', '-30 days') ORDER BY answered_at DESC, id DESC LIMIT 1",
        (user_id,),
    ).fetchone()
    reason = last[0] if last else None
    return {
        "decisions": {"total": decisions[0], "correct": decisions[1]},
        "recall": {"total": recall[0], "correct": recall[1]},
        "cue": None if reason not in debrief.ADVICE else {
            "reason": debrief.REASONS[reason], "habit": debrief.ADVICE[reason][0],
        },
    }


def build_training_router() -> APIRouter:
    router = APIRouter(prefix="/api/training")

    @router.get("")
    def overview(
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        user_id = int(user["id"])
        practice.sync_mistakes(connection, user_id)
        practice.sync_repertoire(connection, user_id)
        modes = {}
        for mode, query in _RESULTS.items():
            total, passed, last = connection.execute(query, (user_id,)).fetchone()
            modes[mode] = {"total": int(total), "passed": int(passed or 0), "last_at": last}
        return {
            "modes": modes,
            "learning": learning(connection, user_id),
            "sample_fen": king_safety.EXAMPLES["bishop"][0],
            "queue": practice.summary(connection, user_id),
        }

    return router


__all__ = ["build_training_router"]
