"""Bring a player's new games in and review them.

Used by an Insights run (a window the player asked for) and by automatic sync
(whatever was played since last time). One game that cannot be analysed is
noted and skipped; it never costs the player the rest.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from pipeline import ingest
from server import game_identity
from server.reviews import (
    analyze_and_store,
    create_pending_review,
    find_review,
    mark_review_error,
    regrade_review,
    upsert_game,
)

logger = logging.getLogger("server.game_sync")

#: First sync of an account looks back this far; Insights can go further.
FIRST_SYNC_DAYS = 30
#: Sites publish a game a little after it ends, so each sync overlaps the last.
OVERLAP = timedelta(hours=12)
MAX_SYNC_GAMES = 50
MAX_FETCH = 1600
#: Failing on every one of the first few games means no engine, not a bad game.
MAX_FAILED_AT_START = 3


@dataclass
class Reviewed:
    review_ids: list[str] = field(default_factory=list)
    new_ids: list[str] = field(default_factory=list)
    game_ids: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)


def _best_complete(
    connection: sqlite3.Connection, user_id: int, game_id: str
) -> sqlite3.Row | None:
    for tier in ("full", "shallow"):
        row = find_review(connection, user_id=user_id, game_id=game_id, depth_tier=tier)
        if row is not None and row["status"] == "complete":
            return row
    return None


def review_games(
    connection: sqlite3.Connection,
    *,
    user_id: int,
    source: str,
    games: ingest.Games,
    engine: Any,
    on_game: Callable[[int, str, dict[str, Any], Reviewed], None] | None = None,
    is_cancelled: Callable[[], bool] = lambda: False,
) -> Reviewed:
    """Quick-review every game that has no finished review yet."""

    out = Reviewed()
    for index, (pgn, meta) in enumerate(games):
        if is_cancelled():
            break
        game_id = ""
        review_id = None
        try:
            game_id = game_identity.resolve_game_id(source=source, pgn=pgn, meta=meta, user_id=user_id)
            upsert_game(connection, game_id=game_id, source=source, pgn=pgn, meta=meta)
            color = meta.get("user_color") or "white"
            known = _best_complete(connection, user_id, game_id)
            if known is not None:
                if known["user_color"] != color:
                    regrade_review(connection, str(known["review_id"]), user_color=color)
                out.review_ids.append(str(known["review_id"]))
            else:
                rating = _int_or_none(meta.get("user_rating"))
                review_id = create_pending_review(
                    connection, user_id=user_id, game_id=game_id, user_color=color,
                    depth_tier="shallow", user_rating=rating,
                )
                analyze_and_store(
                    connection, review_id=review_id, pgn=pgn, user_color=color,
                    depth_tier="shallow", engine=engine, user_rating=rating,
                )
                out.review_ids.append(review_id)
                out.new_ids.append(review_id)
            out.game_ids.append(game_id)
        except Exception as exc:  # noqa: BLE001 — one odd game must not end the run
            logger.exception("could not review game %s", game_id or index)
            connection.rollback()
            if review_id is not None:
                mark_review_error(connection, review_id, repr(exc))
            out.failed.append(game_id)
            if len(out.failed) >= MAX_FAILED_AT_START and not out.review_ids:
                raise
        if on_game is not None:
            on_game(index, game_id, meta, out)
    return out


def _int_or_none(value: Any) -> int | None:
    try:
        return None if value is None else int(value)
    except (TypeError, ValueError):
        return None


# --------------------------------------------------------------------------- #
# Automatic sync                                                               #
# --------------------------------------------------------------------------- #

HANDLE_COLUMN = {"chesscom": "chesscom_username", "lichess": "lichess_username"}


def linked(user: sqlite3.Row) -> dict[str, str]:
    return {
        source: str(user[column])
        for source, column in HANDLE_COLUMN.items()
        if str(user[column] or "").strip()
    }


def state(connection: sqlite3.Connection, user: sqlite3.Row) -> list[dict[str, Any]]:
    rows = {
        r["source"]: dict(r)
        for r in connection.execute(
            "SELECT * FROM sync_state WHERE user_id = ?", (int(user["id"]),)
        )
    }
    out = []
    for source, handle in linked(user).items():
        row = rows.get(source) or {}
        same = row.get("handle") == handle
        out.append({
            "source": source,
            "name": ingest.SOURCE_NAMES[source],
            "handle": handle,
            "status": row.get("status", "idle") if same else "idle",
            "last_synced_at": row.get("last_synced_at") if same else None,
            "new_games": int(row.get("new_games") or 0) if same else 0,
            "done": int(row.get("done") or 0) if same else 0,
            "total": int(row.get("total") or 0) if same else 0,
            "detail": row.get("detail") if same else None,
        })
    return out


def _save(connection: sqlite3.Connection, user_id: int, source: str, **fields: Any) -> None:
    names = list(fields)
    connection.execute(
        f"INSERT INTO sync_state (user_id, source, {', '.join(names)}) "
        f"VALUES (?, ?, {', '.join('?' for _ in names)}) "
        "ON CONFLICT (user_id, source) DO UPDATE SET "
        + ", ".join(f"{n} = excluded.{n}" for n in names),
        (user_id, source, *fields.values()),
    )
    connection.commit()


def sync_account(
    connection: sqlite3.Connection,
    *,
    user_id: int,
    source: str,
    handle: str,
    engine: Any,
    fetch_json: Any = None,
    fetch_text: Any = None,
) -> Reviewed:
    """Fetch and review games finished since the last sync of this account."""

    row = connection.execute(
        "SELECT handle, last_synced_at, status FROM sync_state WHERE user_id = ? AND source = ?",
        (user_id, source),
    ).fetchone()
    started = datetime.now(timezone.utc)
    since = started - timedelta(days=FIRST_SYNC_DAYS)
    same = row is not None and row["handle"] == handle
    checkpoint = row["last_synced_at"] if same else None
    if checkpoint:
        since = datetime.fromisoformat(str(checkpoint)) - OVERLAP
    _save(
        connection, user_id, source, handle=handle, status="running", detail=None,
        new_games=0, done=0, total=0, last_synced_at=checkpoint,
    )
    try:
        # Both providers return the newest games first. Expand the requested
        # window before reviewing anything so the oldest games cannot fall out.
        limit = MAX_SYNC_GAMES
        while True:
            games, capped = ingest.collect(
                source, handle, since, max_games=limit,
                fetch_json=fetch_json, fetch_text=fetch_text,
            )
            if not capped or limit >= MAX_FETCH:
                break
            limit = min(limit * 2, MAX_FETCH)
        _save(connection, user_id, source, handle=handle, total=len(games))
        result = review_games(
            connection, user_id=user_id, source=source, games=games, engine=engine,
            on_game=lambda i, _g, _m, out: _save(
                connection, user_id, source, handle=handle,
                done=i + 1, new_games=len(out.new_ids),
            ),
        )
        from server.insights_metrics import practice_from_reviews

        # A prior interruption can leave finished reviews without their cards.
        # The puzzle store deduplicates previously saved positions.
        retry = same and row["status"] != "idle"
        practice_ids = result.review_ids if retry else result.new_ids
        for start in range(0, len(practice_ids), MAX_SYNC_GAMES):
            practice_from_reviews(
                connection, user_id=user_id, username=handle, source=source,
                review_ids=practice_ids[start:start + MAX_SYNC_GAMES],
            )
        if capped or result.failed:
            detail = (f"Only the latest {limit} games were fetched." if capped
                      else f"{len(result.failed)} games could not be reviewed.")
            _save(connection, user_id, source, handle=handle, status="error",
                  detail=detail + " The sync date has not advanced.")
            return result
    except Exception as exc:
        detail = (
            str(exc) if isinstance(exc, ingest.IngestError)
            else "The games could not be reviewed. The server log has the reason."
        )
        connection.rollback()
        _save(connection, user_id, source, handle=handle, status="error", detail=detail)
        raise
    _save(
        connection, user_id, source, handle=handle, status="idle",
        last_synced_at=started.isoformat(timespec="seconds"),
    )
    return result


__all__ = [
    "HANDLE_COLUMN", "Reviewed", "linked", "review_games", "state", "sync_account",
]
