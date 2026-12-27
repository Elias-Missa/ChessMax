"""Close work that a restart cut off.

Reviews, Insights runs, syncs and mistake scans run on threads inside the server
process. If it stops, their rows stay "running" for ever and the page waits for
ever, so at start-up everything unfinished is marked as interrupted.
"""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path

from server import db

logger = logging.getLogger("server.recovery")

_NOTE = "The server restarted while this was running. Start it again."


def recover_interrupted(connection: sqlite3.Connection) -> int:
    closed = 0
    with connection:
        for statement in (
            "UPDATE reviews SET status = 'error' WHERE status IN ('pending', 'running')",
            # Not "idle": the next sync then also makes the practice cards of games
            # that were reviewed before the restart (server/game_sync.py).
            "UPDATE sync_state SET status = 'interrupted', detail = NULL WHERE status = 'running'",
        ):
            closed += connection.execute(statement).rowcount
        closed += connection.execute(
            "UPDATE insight_runs SET status = 'error', stage = 'error', detail = ? "
            "WHERE status IN ('pending', 'running')",
            (_NOTE,),
        ).rowcount
        closed += connection.execute(
            "UPDATE mistake_runs SET status = 'interrupted', detail = ? WHERE status = 'running'",
            (_NOTE,),
        ).rowcount
    if closed:
        logger.info("closed %d interrupted jobs", closed)
    return closed


def recover_database(path: str | Path | None) -> None:
    """Called once per server start; a broken database must not stop it."""

    try:
        connection = db.connect(path)
    except sqlite3.Error:
        logger.exception("could not check for interrupted jobs")
        return
    try:
        recover_interrupted(connection)
    finally:
        connection.close()


__all__ = ["recover_database", "recover_interrupted"]
