"""How far a player's repertoire should reach, and whose win rates it shows."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from statistics import median
from typing import Any

from core.opening_book import OpeningBookConstants
from pipeline.lichess_explorer import RATING_BUCKETS, rating_band

#: Goals to choose from: cover what comes up once in this many games.
GOALS = (25, 50, 100, 200, 400)


@dataclass(frozen=True)
class Settings:
    goal: int
    rating: int | None          # on Lichess's scale
    chosen_rating: int | None   # what the player set by hand
    band: tuple[int, int]

    def as_dict(self) -> dict[str, Any]:
        return {
            "goal": self.goal, "goals": list(GOALS), "rating": self.rating,
            "chosen_rating": self.chosen_rating, "band": list(self.band),
            "ratings": list(RATING_BUCKETS[1:]),
        }


def load_settings(
    connection: sqlite3.Connection, user_id: int, constants: OpeningBookConstants | None = None
) -> Settings:
    constants = constants or OpeningBookConstants.load()
    row = connection.execute(
        "SELECT goal, rating FROM opening_settings WHERE user_id = ?", (user_id,)
    ).fetchone()
    chosen = int(row["rating"]) if row and row["rating"] is not None else None
    rating = chosen if chosen is not None else playing_rating(connection, user_id, constants)
    goal = int(row["goal"]) if row and row["goal"] else constants.goal_for(rating)
    return Settings(goal=goal, rating=rating, chosen_rating=chosen, band=rating_band(rating))


def save_settings(
    connection: sqlite3.Connection, user_id: int, *, goal: int | None, rating: int | None
) -> None:
    with connection:
        connection.execute(
            "INSERT INTO opening_settings (user_id, goal, rating) VALUES (?, ?, ?) "
            "ON CONFLICT (user_id) DO UPDATE SET goal = excluded.goal, rating = excluded.rating",
            (user_id, goal, rating),
        )


def playing_rating(
    connection: sqlite3.Connection, user_id: int, constants: OpeningBookConstants
) -> int | None:
    """The middle of the player's last ratings in games, on Lichess's scale."""

    rows = connection.execute(
        """
        SELECT g.source, CASE r.user_color WHEN 'white' THEN g.white_rating
                                           ELSE g.black_rating END AS rating
        FROM best_reviews r JOIN games g ON g.game_id = r.game_id
        WHERE r.user_id = ? ORDER BY COALESCE(g.played_at, r.created_at) DESC LIMIT 20
        """,
        (user_id,),
    ).fetchall()
    ratings = [
        constants.lichess_rating(int(row["rating"])) if row["source"] == "chesscom"
        else int(row["rating"])
        for row in rows if row["rating"]
    ]
    return round(median(ratings)) if ratings else None


__all__ = ["GOALS", "Settings", "load_settings", "playing_rating", "save_settings"]
