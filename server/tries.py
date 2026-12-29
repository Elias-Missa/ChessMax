"""The first answer to every board the player had never seen, by skill.

A card that is remembered says something about memory. Only a new board says
something about the skill, and only once, so it is written down the first time.
Kept from every place that shows new boards, for the day somebody asks whether
practice helped.
"""

from __future__ import annotations

import sqlite3

from server.when import iso
from datetime import datetime, timezone

SOURCES = ("session", "followup", "feed", "safe", "forced", "twin", "thinking")


def board_of(fen: str) -> str:
    """The same for one board however it was reached: pieces, side to move, castling."""

    return " ".join(str(fen).split()[:3])


def note(
    connection: sqlite3.Connection, user_id: int, *, skill: str, source: str, fen: str,
    correct: bool, rating: int | None = None, seconds: float | None = None,
) -> None:
    """Keep this answer unless the board was answered before. Does not commit."""

    connection.execute(
        "INSERT OR IGNORE INTO first_tries "
        "(user_id, skill, source, board, rating, correct, seconds, answered_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (user_id, skill, source, board_of(fen), rating, int(correct), seconds,
         iso(datetime.now(timezone.utc))),
    )


__all__ = ["SOURCES", "board_of", "note"]
