"""Puzzle selection.

Half tactical, half quiet. A part of the tactical ones is chosen by the ideas the
player misses (``server/focus.py``), at the same level as the rest.
"""

from __future__ import annotations

import random
import sqlite3
from typing import Literal

from server import ideas
from server.focus import Focus
from server.position_bank import random_positions
from server.puzzle_rating import RERATE_AFTER_DAYS

RATING_BAND = 200
# Ratings of mined quiet positions are estimates, so their band is wider.
QUIET_BAND = 300

Bucket = Literal["tactical", "quiet"]
BUCKETS: tuple[Bucket, ...] = ("tactical", "quiet")


def select_next_position(
    connection: sqlite3.Connection,
    user_id: int,
    user_rating: int,
    rng: random.Random | None = None,
    *,
    ratings: dict[str, int] | None = None,
    exclude: int | None = None,
    focus: Focus | None = None,
) -> sqlite3.Row | None:
    """Pick one position, falling back to other buckets if the preferred one is empty."""

    rng = rng or random.Random()
    preferred = roll_bucket(rng)
    order = [preferred, *[b for b in BUCKETS if b != preferred]]

    # Near the player's level first; a thin bank then falls back to any rating,
    # because an off-level puzzle beats "no positions available".
    for any_rating in (False, True):
        for bucket in order:
            level = (ratings or {}).get(bucket, user_rating)
            # Whichever way a tactic came up, a bank without quiet positions included.
            idea = focus.roll(rng) if focus and bucket == "tactical" and not any_rating else None
            row = None if idea is None else select_from_bucket(
                connection, user_id, level, bucket, rng, exclude=exclude, idea=idea,
            )
            row = row or select_from_bucket(
                connection, user_id, level, bucket, rng,
                any_rating=any_rating, exclude=exclude,
            )
            if row is not None:
                return row
    # The bank may be smaller than the exclusion window. Fall back to
    # the least recently attempted eligible puzzle.
    recent = connection.execute(
        "SELECT p.*, MAX(a.id) AS last_attempt FROM "
        "(SELECT id, position_id FROM attempts WHERE user_id = ? "
        " ORDER BY timestamp DESC, id DESC LIMIT 50) a JOIN positions p ON p.id = a.position_id "
        "GROUP BY p.id ORDER BY last_attempt", (user_id,),
    )
    return next((p for p in recent if p["id"] != exclude), None)


def roll_bucket(rng: random.Random) -> Bucket:
    return "tactical" if rng.random() < 0.5 else "quiet"


def select_from_bucket(
    connection: sqlite3.Connection,
    user_id: int,
    user_rating: int,
    bucket: Bucket,
    rng: random.Random | None = None,
    *,
    any_rating: bool = False,
    exclude: int | None = None,
    idea: str | None = None,
) -> sqlite3.Row | None:
    where: list[str] = ["classification = ?"]
    params: list[object] = [bucket]

    recent_ids = [
        row["position_id"]
        for row in connection.execute(
            """
            SELECT position_id
            FROM attempts
            WHERE user_id = ?
            ORDER BY timestamp DESC, id DESC
            LIMIT 50
            """,
            (user_id,),
        ).fetchall()
    ]
    if exclude is not None:
        recent_ids.append(exclude)
    if recent_ids:
        placeholders = ",".join("?" for _ in recent_ids)
        where.append(f"id NOT IN ({placeholders})")
        params.extend(recent_ids)

    if not any_rating:
        band = QUIET_BAND if bucket == "quiet" else RATING_BAND
        where.append("rating BETWEEN ? AND ?")
        params.extend([user_rating - band, user_rating + band])
    if idea is not None:
        # A small bank has few puzzles of one idea. Better a random one than a repeat.
        where.append(
            "id NOT IN (SELECT position_id FROM attempts WHERE user_id = ? "
            "AND timestamp > datetime('now', ?))"
        )
        params.extend([user_id, f"-{RERATE_AFTER_DAYS} days"])
        return ideas.in_bank(connection, idea, " AND ".join(where), params, rng=rng)
    rows = random_positions(
        connection, " AND ".join(where), params, rng=rng,
        classification=bucket,
    )
    return rows[0] if rows else None
