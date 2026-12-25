"""Puzzle attempts: who may answer which step, what is rated, and the ratings.

Two ratings are kept, because finding a forced win and choosing a sensible quiet
move are different skills. ``users.rating`` stays the one headline number (the
rest of the app sizes opponents by it) and is the certainty-weighted mean.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from core.rating import DEFAULT_RATING, DEFAULT_RD, Glicko, after_idle, update

TACTICAL = "tactical"
QUIET = "quiet"
KINDS = (TACTICAL, QUIET)

# Accounts from before Glicko have one Elo and no deviation. Moderately sure.
LEGACY_RD = 120.0
# Items without a published deviation (mined quiet positions, demo rows).
UNKNOWN_ITEM_RD = 150.0
# Seeing the answer spoils a puzzle for rating until it has had time to fade.
RERATE_AFTER_DAYS = 90
# A mined quiet position has an estimated rating, so it still moves with play.
# Lichess ratings come from thousands of solvers and are left alone.
QUIET_ITEM_K = 10


def load(connection: sqlite3.Connection, user: sqlite3.Row) -> dict[str, Glicko]:
    """Both ratings as of now, seeded from the old single rating if needed."""

    rows = {
        str(row["kind"]): row
        for row in connection.execute(
            "SELECT * FROM puzzle_ratings WHERE user_id = ?", (int(user["id"]),)
        )
    }
    played = connection.execute(
        "SELECT 1 FROM attempts WHERE user_id = ? LIMIT 1", (int(user["id"]),)
    ).fetchone()
    seed = Glicko(float(user["rating"] or DEFAULT_RATING), LEGACY_RD if played else DEFAULT_RD)
    out: dict[str, Glicko] = {}
    for kind in KINDS:
        row = rows.get(kind)
        if row is None:
            out[kind] = seed
            continue
        stored = Glicko(float(row["rating"]), float(row["rd"]), float(row["volatility"]))
        out[kind] = after_idle(stored, _days_since(str(row["updated_at"])))
    return out


def _days_since(stamp: str) -> float:
    try:
        then = datetime.fromisoformat(stamp).replace(tzinfo=timezone.utc)
    except ValueError:
        return 0.0
    return max(0.0, (datetime.now(timezone.utc) - then).total_seconds() / 86400.0)


def combined(ratings: dict[str, Glicko]) -> int:
    weights = {kind: 1.0 / (g.rd * g.rd) for kind, g in ratings.items()}
    total = sum(weights.values())
    return round(sum(ratings[kind].rating * w for kind, w in weights.items()) / total)


def record(
    connection: sqlite3.Connection, user: sqlite3.Row, position: sqlite3.Row, score: int
) -> int:
    """Apply one rated result; returns the new headline rating. Caller commits."""

    ratings = load(connection, user)
    kind = TACTICAL if position["classification"] == TACTICAL else QUIET
    item_rd = float(position["rating_deviation"] or UNKNOWN_ITEM_RD)
    before = ratings[kind]
    # Write both seeds on the first result. Otherwise the untouched one would be
    # re-seeded from a headline number this result has already moved.
    connection.executemany(
        "INSERT OR IGNORE INTO puzzle_ratings (user_id, kind, rating, rd, volatility) "
        "VALUES (?, ?, ?, ?, ?)",
        [(int(user["id"]), k, g.rating, g.rd, g.volatility) for k, g in ratings.items()],
    )
    ratings[kind] = update(before, [(float(position["rating"]), item_rd, float(score))])
    connection.execute(
        """
        INSERT INTO puzzle_ratings (user_id, kind, rating, rd, volatility, games)
        VALUES (?, ?, ?, ?, ?, 1)
        ON CONFLICT (user_id, kind) DO UPDATE SET
            rating = excluded.rating, rd = excluded.rd,
            volatility = excluded.volatility, games = games + 1,
            updated_at = CURRENT_TIMESTAMP
        """,
        (int(user["id"]), kind, ratings[kind].rating, ratings[kind].rd, ratings[kind].volatility),
    )
    headline = combined(ratings)
    connection.execute("UPDATE users SET rating = ? WHERE id = ?", (headline, int(user["id"])))
    if kind == QUIET:
        expected = 1 / (1 + 10 ** ((float(position["rating"]) - before.rating) / 400))
        connection.execute(
            "UPDATE positions SET rating = ? WHERE id = ?",
            (round(float(position["rating"]) + QUIET_ITEM_K * (expected - score)), position["id"]),
        )
    return headline


def is_rated(connection: sqlite3.Connection, user_id: int, position_id: int) -> bool:
    """Only the first answer to a position counts, and only without a hint."""

    row = connection.execute(
        "SELECT EXISTS (SELECT 1 FROM attempts WHERE user_id = ? AND position_id = ? "
        "AND timestamp > datetime('now', ?)) "
        "OR EXISTS (SELECT 1 FROM puzzle_progress WHERE user_id = ? AND position_id = ? "
        "AND hinted = 1)",
        (user_id, position_id, f"-{RERATE_AFTER_DAYS} days", user_id, position_id),
    ).fetchone()
    return not row[0]


def expected_step(connection: sqlite3.Connection, user_id: int, position_id: int) -> int:
    row = connection.execute(
        "SELECT step FROM puzzle_progress WHERE user_id = ? AND position_id = ?",
        (user_id, position_id),
    ).fetchone()
    return 0 if row is None else int(row["step"])


def set_step(connection: sqlite3.Connection, user_id: int, position_id: int, step: int) -> None:
    connection.execute(
        "INSERT INTO puzzle_progress (user_id, position_id, step) VALUES (?, ?, ?) "
        "ON CONFLICT (user_id, position_id) DO UPDATE SET step = excluded.step",
        (user_id, position_id, step),
    )


def mark_hinted(connection: sqlite3.Connection, user_id: int, position_id: int) -> None:
    connection.execute(
        "INSERT INTO puzzle_progress (user_id, position_id, step, hinted) VALUES (?, ?, 0, 1) "
        "ON CONFLICT (user_id, position_id) DO UPDATE SET hinted = 1",
        (user_id, position_id),
    )


def clear_progress(connection: sqlite3.Connection, user_id: int, position_id: int) -> None:
    connection.execute(
        "DELETE FROM puzzle_progress WHERE user_id = ? AND position_id = ?",
        (user_id, position_id),
    )


def summary(connection: sqlite3.Connection, user: sqlite3.Row) -> dict[str, object]:
    ratings = load(connection, user)
    games = {
        str(row["kind"]): int(row["games"])
        for row in connection.execute(
            "SELECT kind, games FROM puzzle_ratings WHERE user_id = ?", (int(user["id"]),)
        )
    }
    return {
        kind: {
            "rating": round(g.rating),
            "deviation": round(g.rd),
            "low": g.interval[0],
            "high": g.interval[1],
            "rated": games.get(kind, 0),
        }
        for kind, g in ratings.items()
    }


__all__ = [
    "QUIET", "TACTICAL", "clear_progress", "combined", "expected_step", "is_rated", "load",
    "mark_hinted", "record", "set_step", "summary",
]
