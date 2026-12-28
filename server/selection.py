"""Puzzle selection.

Mix (spec §Selection):
- No openings selected: 50% tactical / 50% quiet.
- Openings selected:    40% general-tactical / 20% opening-tactical / 40% quiet.

Quiet positions are opening-agnostic; opening flavor comes from Lichess's tagged
puzzle pool only. A part of the general-tactical puzzles is chosen by the ideas
the player misses (``server/focus.py``), at the same level as the rest.
"""

from __future__ import annotations

import random
import sqlite3
from collections.abc import Sequence
from typing import Literal

from server import ideas
from server.focus import Focus
from server.position_bank import random_positions
from server.puzzle_rating import RERATE_AFTER_DAYS

RATING_BAND = 200
# Ratings of mined quiet positions are estimates, so their band is wider.
QUIET_BAND = 300

Bucket = Literal["tactical_general", "tactical_opening", "quiet"]
FALLBACK_ORDER: tuple[Bucket, ...] = ("tactical_general", "quiet", "tactical_opening")


def select_next_position(
    connection: sqlite3.Connection,
    user_id: int,
    user_rating: int,
    selected_openings: Sequence[str] | None = None,
    rng: random.Random | None = None,
    *,
    ratings: dict[str, int] | None = None,
    exclude: int | None = None,
    focus: Focus | None = None,
) -> sqlite3.Row | None:
    """Pick one position, falling back to other buckets if the preferred one is empty."""

    rng = rng or random.Random()
    openings = [o for o in (selected_openings or []) if o]

    preferred = roll_bucket(rng, has_openings=bool(openings))
    order = [preferred, *[b for b in FALLBACK_ORDER if b != preferred]]

    # Near the player's level first; a thin bank then falls back to any rating,
    # because an off-level puzzle beats "no positions available".
    for any_rating in (False, True):
        for bucket in order:
            kind = "quiet" if bucket == "quiet" else "tactical"
            level = (ratings or {}).get(kind, user_rating)
            # Whichever way a general tactic came up, a bank without quiet positions included.
            idea = focus.roll(rng) if focus and bucket == "tactical_general" and not any_rating else None
            row = None if idea is None else select_from_bucket(
                connection, user_id, level, bucket, openings, rng, exclude=exclude, idea=idea,
            )
            row = row or select_from_bucket(
                connection, user_id, level, bucket, openings, rng,
                any_rating=any_rating, exclude=exclude,
            )
            if row is not None:
                return row
    # The bank may be smaller than the exclusion window. Fall back to
    # the least recently attempted eligible puzzle, preserving opening choices.
    recent = connection.execute(
        "SELECT p.*, MAX(a.id) AS last_attempt FROM "
        "(SELECT id, position_id FROM attempts WHERE user_id = ? "
        " ORDER BY timestamp DESC, id DESC LIMIT 50) a JOIN positions p ON p.id = a.position_id "
        "GROUP BY p.id ORDER BY last_attempt", (user_id,),
    )
    return next((p for p in recent if p["id"] != exclude and
                 (p["classification"] == "quiet" or p["opening_tag"] is None
                  or p["opening_tag"] in openings)), None)


def roll_bucket(rng: random.Random, has_openings: bool) -> Bucket:
    r = rng.random()
    if not has_openings:
        return "tactical_general" if r < 0.5 else "quiet"
    if r < 0.4:
        return "tactical_general"
    if r < 0.6:
        return "tactical_opening"
    return "quiet"


def select_from_bucket(
    connection: sqlite3.Connection,
    user_id: int,
    user_rating: int,
    bucket: Bucket,
    selected_openings: Sequence[str],
    rng: random.Random | None = None,
    *,
    any_rating: bool = False,
    exclude: int | None = None,
    idea: str | None = None,
) -> sqlite3.Row | None:
    if bucket == "tactical_opening" and not selected_openings:
        return None

    where: list[str] = []
    params: list[object] = []

    if bucket == "quiet":
        where.append("classification = 'quiet'")
    else:
        where.append("classification = 'tactical'")
        if bucket == "tactical_opening":
            placeholders = ",".join("?" for _ in selected_openings)
            where.append(f"opening_tag IN ({placeholders})")
            params.extend(selected_openings)
        else:
            where.append("opening_tag IS NULL")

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
        classification="quiet" if bucket == "quiet" else "tactical",
    )
    return rows[0] if rows else None
