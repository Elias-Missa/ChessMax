"""When to remind a player, and of what.

Two reminders, each off until asked for: the daily check-in at a time the player
chose, and the look back once they have stopped playing. ``due`` decides from the
database and the clock alone; ``run`` is the loop that asks it every minute.

A reminder is written down before it is sent. If the server stops in between it
is lost, which is better than arriving twice.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from server import daily, db, debrief, push, when

logger = logging.getLogger("server.reminders")

EVERY_SECONDS = 60
#: A daily reminder that could not go out on time still may, for this long.
DAILY_GRACE = timedelta(hours=2)
#: Nobody wants to be stopped between two games, or told about yesterday's.
AFTER_GAME = (timedelta(minutes=20), timedelta(hours=6))
AFTER_GAME_A_DAY = 2
#: No reminder about a game at night, in the player's own time.
QUIET = (22, 8)
#: How often a player who asked for it has new games looked for.
SYNC_EVERY = timedelta(minutes=30)
KEEP_SENT_DAYS = 30

_ENDED = {"won": "You won", "lost": "You lost", "drew": "You drew"}


def settings(connection: sqlite3.Connection, user_id: int) -> dict[str, Any]:
    row = connection.execute(
        "SELECT daily_at, after_game FROM reminder_settings WHERE user_id = ?", (user_id,)
    ).fetchone()
    return {"daily_at": row["daily_at"] if row else None, "after_game": bool(row and row["after_game"])}


def save_settings(
    connection: sqlite3.Connection, user_id: int, daily_at: str | None, after_game: bool
) -> None:
    with connection:
        connection.execute(
            "INSERT INTO reminder_settings (user_id, daily_at, after_game) VALUES (?, ?, ?) "
            "ON CONFLICT (user_id) DO UPDATE SET daily_at = excluded.daily_at, after_game = excluded.after_game",
            (user_id, daily_at, int(after_game)),
        )


def devices(connection: sqlite3.Connection, user_id: int) -> list[sqlite3.Row]:
    return connection.execute(
        "SELECT * FROM push_devices WHERE user_id = ? ORDER BY id", (user_id,)
    ).fetchall()


def add_device(
    connection: sqlite3.Connection, user_id: int, *, endpoint: str, p256dh: str, auth: str,
    origin: str, label: str,
) -> None:
    """Remember a device. One browser belongs to whoever turned reminders on last."""

    push.check_device(endpoint, p256dh, auth)
    with connection:
        connection.execute(
            "INSERT INTO push_devices (user_id, endpoint, p256dh, auth, origin, label) "
            "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (endpoint) DO UPDATE SET "
            "user_id = excluded.user_id, p256dh = excluded.p256dh, auth = excluded.auth, "
            "origin = excluded.origin, label = excluded.label",
            (user_id, endpoint, p256dh, auth, origin, label),
        )


# --------------------------------------------------------------------------- #
# What is due                                                                  #
# --------------------------------------------------------------------------- #


def _daily(
    connection: sqlite3.Connection, user_id: int, at: str, local: datetime
) -> dict[str, str] | None:
    hour, minute = (int(p) for p in at.split(":"))
    planned = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if not timedelta(0) <= local - planned < DAILY_GRACE:
        return None
    day = local.date().isoformat()
    if connection.execute(
        "SELECT 1 FROM daily_sessions WHERE user_id = ? AND day = ? AND completed_at IS NOT NULL",
        (user_id, day),
    ).fetchone():
        return None
    run = int(daily.streaks(connection, user_id, day)["current"])
    return {
        "kind": "daily", "ref": day, "title": "Time for today’s chess", "url": "/daily",
        "body": f"{run} days in a row so far." if run > 1 else "A short session is waiting for you.",
    }


def _after_game(
    connection: sqlite3.Connection, user_id: int, now: datetime, local: datetime
) -> dict[str, str] | None:
    if local.hour >= QUIET[0] or local.hour < QUIET[1]:
        return None
    game = next(iter(debrief.waiting(connection, user_id, 1)), None)
    if game is None:
        return None
    newest = connection.execute(
        "SELECT MAX(g.played_at) FROM best_reviews r JOIN games g ON g.game_id = r.game_id "
        "WHERE r.user_id = ?", (user_id,),
    ).fetchone()[0]
    # A later game without mistakes still means the player was at the board.
    played, last = when.parse(game["played_at"]), when.parse(newest)
    if played is None or last is None or now - last < AFTER_GAME[0] or now - played > AFTER_GAME[1]:
        return None
    if connection.execute(
        "SELECT 1 FROM debriefs WHERE user_id = ? AND game_id = ?", (user_id, game["game_id"])
    ).fetchone():
        return None  # already opened
    if connection.execute(
        "SELECT COUNT(*) FROM reminders_sent WHERE user_id = ? AND kind = 'game' "
        "AND sent_at >= datetime(?, '-1 day')", (user_id, when.iso(now)),
    ).fetchone()[0] >= AFTER_GAME_A_DAY:
        return None
    many = game["moments"]
    return {
        "kind": "game", "ref": game["game_id"], "title": "Two minutes on your last game?",
        "url": f"/training/debrief?game={game['game_id']}",
        "body": f"{_ENDED.get(game['outcome'], 'You played')} against {game['opponent'] or 'an opponent'}. "
        f"{'One move' if many == 1 else f'{many} moves'} mattered most.",
    }


def due(connection: sqlite3.Connection, user: sqlite3.Row, now: datetime) -> list[dict[str, str]]:
    """The reminders this player should get now and has not had yet."""

    user_id, wanted = int(user["id"]), settings(connection, int(user["id"]))
    local = now.astimezone(when.zone(user["timezone"]))
    found = [
        _daily(connection, user_id, wanted["daily_at"], local) if wanted["daily_at"] else None,
        _after_game(connection, user_id, now, local) if wanted["after_game"] else None,
    ]
    return [
        m for m in found if m is not None and connection.execute(
            "SELECT 1 FROM reminders_sent WHERE user_id = ? AND kind = ? AND ref = ?",
            (user_id, m["kind"], m["ref"]),
        ).fetchone() is None
    ]


# --------------------------------------------------------------------------- #
# Sending                                                                      #
# --------------------------------------------------------------------------- #


def _claim(connection: sqlite3.Connection, user_id: int, message: dict[str, str], now: datetime) -> bool:
    """``False`` when another process has already taken this one."""

    with connection:
        return connection.execute(
            "INSERT OR IGNORE INTO reminders_sent (user_id, kind, ref, sent_at) VALUES (?, ?, ?, datetime(?))",
            (user_id, message["kind"], message["ref"], when.iso(now)),
        ).rowcount == 1


def send_to(connection: sqlite3.Connection, user_id: int, message: dict[str, str]) -> int:
    """How many of the player's devices took the message."""

    shown = {k: message[k] for k in ("title", "body", "url")} | {"tag": message.get("kind", "test")}
    return sum(push.send(connection, d, shown) for d in devices(connection, user_id))


def tick(
    connection: sqlite3.Connection, now: datetime, sync: Callable[[int, timedelta], Any] | None = None
) -> int:
    """One round over everybody with a device. Returns the reminders sent."""

    users = connection.execute(
        "SELECT * FROM users WHERE id IN (SELECT user_id FROM push_devices)"
    ).fetchall()
    sent = 0
    for user in users:
        user_id = int(user["id"])
        try:
            local = now.astimezone(when.zone(user["timezone"]))
            if (
                sync is not None and settings(connection, user_id)["after_game"]
                and QUIET[1] <= local.hour < QUIET[0]
            ):
                sync(user_id, SYNC_EVERY)
            for message in due(connection, user, now):
                if _claim(connection, user_id, message, now) and send_to(connection, user_id, message):
                    sent += 1
        except Exception:  # noqa: BLE001 — one player's trouble must not silence the rest
            logger.exception("reminders for user %s failed", user_id)
            connection.rollback()
    with connection:
        connection.execute(
            "DELETE FROM reminders_sent WHERE sent_at < datetime(?, ?)",
            (when.iso(now), f"-{KEEP_SENT_DAYS} days"),
        )
    return sent


def run(
    db_path: str | Path | None, stop: threading.Event, sync: Callable[[int, timedelta], Any] | None = None
) -> None:
    """The background loop, until ``stop`` is set."""

    while not stop.wait(EVERY_SECONDS):
        connection = None
        try:
            connection = db.connect(db_path)
            tick(connection, datetime.now(timezone.utc), sync)
        except Exception:  # noqa: BLE001 — try again next minute
            logger.exception("the reminder round failed")
        finally:
            if connection is not None:
                connection.close()


__all__ = ["add_device", "devices", "due", "run", "save_settings", "send_to", "settings", "tick"]
