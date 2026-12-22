"""One duel engine for both guessing games.

Two players get the same item and guess a hidden number; the closest wins.
"Guess the Elo" and "Guess the Eval" differ only in what the item is and what
unit the number is in, so everything else lives here, once: scoring, the waiting
room, deadlines, solo rounds, the daily challenge and the record.

The waiting room is a table rather than a dict, so it survives a restart and
works with more than one server process.
"""

from __future__ import annotations

import hashlib
import math
import random
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

BOT_WAIT_SECONDS = 6.0
# A searching page polls every 1.5 s. One that stopped polling has left.
WAIT_STALE_SECONDS = 10.0
RECENT_LIMIT = 10
LEADERBOARD_LIMIT = 20

DUEL = "duel"
SOLO = "solo"
DAILY = "daily"


@dataclass(frozen=True)
class DuelKind:
    """What one guessing game needs beyond the shared machinery."""

    key: str                  # 'elo' | 'eval'; also the waiting-room partition
    duels: str                # table of duels
    pool: str                 # table of items
    item_column: str          # duels.<item_column> -> pool.id
    truth_column: str         # hidden number, same name on both tables
    seconds: int
    guess_min: int
    guess_max: int
    points_scale: float       # error at which a guess is worth 37 points
    bot_sigma: float
    bot_step: int
    playable: str             # SQL condition an item must meet
    describe: Callable[[sqlite3.Row], dict[str, Any]]   # what the player may see
    reveal: Callable[[sqlite3.Row], dict[str, Any]]     # extra detail once done
    empty_message: str


# --------------------------------------------------------------------------- #
# Scoring                                                                     #
# --------------------------------------------------------------------------- #


def clamp(kind: DuelKind, value: float) -> int:
    return max(kind.guess_min, min(kind.guess_max, int(round(value))))


def points(kind: DuelKind, truth: int, guess: int | None) -> int:
    """0-100 for one guess, decaying smoothly with the error."""

    if guess is None:
        return 0
    return round(100.0 * math.exp(-abs(int(truth) - int(guess)) / kind.points_scale))


def decide_winner(truth: int, guess_a: int | None, guess_b: int | None) -> str:
    """``"a"``, ``"b"`` or ``"draw"``. No guess loses to any guess."""

    if guess_a is None or guess_b is None:
        if guess_a == guess_b:
            return "draw"
        return "b" if guess_a is None else "a"
    error_a, error_b = abs(truth - guess_a), abs(truth - guess_b)
    if error_a == error_b:
        return "draw"
    return "a" if error_a < error_b else "b"


def bot_guess(kind: DuelKind, truth: int, rng: random.Random) -> int:
    """Competitive but beatable: the truth plus noise."""

    step = kind.bot_step
    return clamp(kind, round(rng.gauss(truth, kind.bot_sigma) / step) * step)


# --------------------------------------------------------------------------- #
# Items                                                                       #
# --------------------------------------------------------------------------- #


def pool_size(conn: sqlite3.Connection, kind: DuelKind) -> int:
    return int(
        conn.execute(f"SELECT COUNT(*) FROM {kind.pool} WHERE {kind.playable}").fetchone()[0]
    )


def pick_item(
    conn: sqlite3.Connection, kind: DuelKind, players: tuple[int, ...] = ()
) -> sqlite3.Row | None:
    """An item none of the players has seen, or else the one seen longest ago."""

    marks = ", ".join("?" for _ in players) or "NULL"
    return conn.execute(
        f"""
        SELECT pool.*, (
            SELECT MAX(d.id) FROM {kind.duels} d
            WHERE d.{kind.item_column} = pool.id
              AND (d.player_a IN ({marks}) OR d.player_b IN ({marks}))
        ) AS last_seen
        FROM {kind.pool} pool
        WHERE {kind.playable}
        ORDER BY last_seen IS NOT NULL, last_seen, RANDOM()
        LIMIT 1
        """,
        (*players, *players),
    ).fetchone()


def daily_item(conn: sqlite3.Connection, kind: DuelKind, day: str) -> sqlite3.Row | None:
    """The same item for everyone on ``day``.

    The first request of the day fixes it, so growing the pool at noon cannot
    split the leaderboard over two different items.
    """

    row = conn.execute(
        "SELECT item_id FROM duel_daily WHERE kind = ? AND day = ?", (kind.key, day)
    ).fetchone()
    if row is None:
        ids = [
            int(r[0])
            for r in conn.execute(
                f"SELECT id FROM {kind.pool} WHERE {kind.playable} ORDER BY id"
            )
        ]
        if not ids:
            return None
        seed = int.from_bytes(hashlib.sha256(f"{kind.key}:{day}".encode()).digest()[:8], "big")
        conn.execute(
            "INSERT OR IGNORE INTO duel_daily (kind, day, item_id) VALUES (?, ?, ?)",
            (kind.key, day, ids[seed % len(ids)]),
        )
        conn.commit()
        row = conn.execute(
            "SELECT item_id FROM duel_daily WHERE kind = ? AND day = ?", (kind.key, day)
        ).fetchone()
    return conn.execute(f"SELECT * FROM {kind.pool} WHERE id = ?", (row[0],)).fetchone()


# --------------------------------------------------------------------------- #
# Duels                                                                       #
# --------------------------------------------------------------------------- #


def create(
    conn: sqlite3.Connection,
    kind: DuelKind,
    item: sqlite3.Row,
    *,
    player_a: int,
    player_b: int | None = None,
    is_bot: bool = False,
    mode: str = DUEL,
    day: str | None = None,
    now: float,
    rng: random.Random | None = None,
) -> int:
    truth = int(item[kind.truth_column])
    cursor = conn.execute(
        f"""
        INSERT INTO {kind.duels}
            ({kind.item_column}, {kind.truth_column}, player_a, player_b, is_bot, guess_b,
             started_ts, deadline_ts, status, mode, day)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)
        """,
        (
            int(item["id"]), truth, player_a, player_b, int(is_bot),
            bot_guess(kind, truth, rng or random.Random()) if is_bot else None,
            now, int(now + kind.seconds), mode, day,
        ),
    )
    return int(cursor.lastrowid)


def get(conn: sqlite3.Connection, kind: DuelKind, duel_id: int) -> sqlite3.Row | None:
    return conn.execute(f"SELECT * FROM {kind.duels} WHERE id = ?", (int(duel_id),)).fetchone()


def active_for(
    conn: sqlite3.Connection, kind: DuelKind, user_id: int, now: float
) -> sqlite3.Row | None:
    """The round this player is in, if its clock is still running."""

    rows = conn.execute(
        f"""
        SELECT * FROM {kind.duels}
        WHERE status = 'active' AND (player_a = ? OR player_b = ?)
        ORDER BY id DESC
        """,
        (user_id, user_id),
    ).fetchall()
    for row in rows:
        if resolve(conn, kind, row, now)["status"] == "active":
            return row
    return None


def side_of(duel: sqlite3.Row, user_id: int) -> str | None:
    if int(duel["player_a"]) == int(user_id):
        return "a"
    if duel["player_b"] is not None and int(duel["player_b"]) == int(user_id):
        return "b"
    return None


def submit(
    conn: sqlite3.Connection,
    kind: DuelKind,
    duel: sqlite3.Row,
    side: str,
    guess: float,
    now: float,
) -> sqlite3.Row:
    """Record one guess. The first one counts, even when two arrive together."""

    conn.execute(
        f"UPDATE {kind.duels} SET guess_{side} = ?, guessed_{side}_ts = ? "
        f"WHERE id = ? AND guess_{side} IS NULL AND status = 'active'",
        (clamp(kind, guess), now, int(duel["id"])),
    )
    conn.commit()
    return resolve(conn, kind, get(conn, kind, int(duel["id"])), now)


def resolve(
    conn: sqlite3.Connection, kind: DuelKind, duel: sqlite3.Row, now: float
) -> sqlite3.Row:
    """Finish the round once every guess is in or the clock has run out."""

    if duel["status"] != "active":
        return duel
    against = duel["is_bot"] or duel["player_b"] is not None
    waiting = duel["guess_a"] is None or (against and duel["guess_b"] is None)
    if waiting and now < int(duel["deadline_ts"]):
        return duel
    winner = (
        decide_winner(int(duel[kind.truth_column]), duel["guess_a"], duel["guess_b"])
        if against
        else None
    )
    conn.execute(
        f"UPDATE {kind.duels} SET status = 'done', winner = ? WHERE id = ? AND status = 'active'",
        (winner, int(duel["id"])),
    )
    conn.commit()
    return get(conn, kind, int(duel["id"]))


# --------------------------------------------------------------------------- #
# Matchmaking                                                                 #
# --------------------------------------------------------------------------- #


def leave_queue(conn: sqlite3.Connection, kind: DuelKind, user_id: int) -> None:
    conn.execute(
        "DELETE FROM duel_queue WHERE kind = ? AND user_id = ?", (kind.key, int(user_id))
    )
    conn.commit()


def find_match(
    conn: sqlite3.Connection,
    kind: DuelKind,
    user_id: int,
    *,
    now: float | None = None,
    rng: random.Random | None = None,
) -> sqlite3.Row | None:
    """This player's duel, or ``None`` while they are still searching.

    Pairs with whoever has waited longest. After :data:`BOT_WAIT_SECONDS` alone,
    a clearly labelled bot steps in so there is always something to play.
    """

    now = time.time() if now is None else now
    user_id = int(user_id)
    active = active_for(conn, kind, user_id, now)
    if active is not None:
        leave_queue(conn, kind, user_id)
        return active

    # One writer at a time: two people arriving together must not both claim
    # the same opponent, in this process or in another.
    conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            "DELETE FROM duel_queue WHERE kind = ? AND last_seen < ?",
            (kind.key, now - WAIT_STALE_SECONDS),
        )
        # Someone may have paired with this player since the check above.
        duel = conn.execute(
            f"SELECT * FROM {kind.duels} WHERE status = 'active' "
            "AND (player_a = ? OR player_b = ?) ORDER BY id DESC LIMIT 1",
            (user_id, user_id),
        ).fetchone()
        if duel is not None:
            conn.commit()
            return duel

        opponent = conn.execute(
            "SELECT user_id FROM duel_queue WHERE kind = ? AND user_id != ? "
            "ORDER BY since LIMIT 1",
            (kind.key, user_id),
        ).fetchone()
        conn.execute(
            "INSERT INTO duel_queue (kind, user_id, since, last_seen) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (kind, user_id) DO UPDATE SET last_seen = excluded.last_seen",
            (kind.key, user_id, now, now),
        )
        since = float(conn.execute(
            "SELECT since FROM duel_queue WHERE kind = ? AND user_id = ?", (kind.key, user_id)
        ).fetchone()[0])

        if opponent is None and now - since < BOT_WAIT_SECONDS:
            conn.commit()
            return None

        rival = None if opponent is None else int(opponent[0])
        players = (user_id,) if rival is None else (user_id, rival)
        item = pick_item(conn, kind, players)
        if item is None:
            conn.commit()
            return None
        duel_id = create(
            conn, kind, item,
            player_a=user_id if rival is None else rival,
            player_b=None if rival is None else user_id,
            is_bot=rival is None, now=now, rng=rng,
        )
        conn.executemany(
            "DELETE FROM duel_queue WHERE kind = ? AND user_id = ?",
            [(kind.key, player) for player in players],
        )
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return get(conn, kind, duel_id)


def start_solo(
    conn: sqlite3.Connection, kind: DuelKind, user_id: int, now: float
) -> sqlite3.Row | None:
    active = active_for(conn, kind, user_id, now)
    if active is not None:
        return active
    item = pick_item(conn, kind, (user_id,))
    if item is None:
        return None
    duel_id = create(conn, kind, item, player_a=user_id, mode=SOLO, now=now)
    conn.commit()
    return get(conn, kind, duel_id)


def start_daily(
    conn: sqlite3.Connection, kind: DuelKind, user_id: int, day: str, now: float
) -> sqlite3.Row | None:
    """Today's shared item, once per player. Asking again returns that round."""

    existing = _daily_round(conn, kind, user_id, day)
    if existing is None:
        item = daily_item(conn, kind, day)
        if item is None:
            return None
        try:
            create(conn, kind, item, player_a=user_id, mode=DAILY, day=day, now=now)
            conn.commit()
        except sqlite3.IntegrityError:  # two tabs at once; the first one stands
            conn.rollback()
        existing = _daily_round(conn, kind, user_id, day)
    return resolve(conn, kind, existing, now)


def _daily_round(
    conn: sqlite3.Connection, kind: DuelKind, user_id: int, day: str
) -> sqlite3.Row | None:
    return conn.execute(
        f"SELECT * FROM {kind.duels} WHERE mode = 'daily' AND day = ? AND player_a = ?",
        (day, user_id),
    ).fetchone()


def leaderboard(
    conn: sqlite3.Connection, kind: DuelKind, day: str, user_id: int
) -> list[dict[str, Any]]:
    """Closest first, then fastest. Players appear under a neutral name."""

    rows = conn.execute(
        f"""
        SELECT d.player_a, d.guess_a, d.{kind.truth_column} AS truth,
               d.guessed_a_ts - d.started_ts AS seconds
        FROM {kind.duels} d
        WHERE d.mode = 'daily' AND d.day = ? AND d.status = 'done' AND d.guess_a IS NOT NULL
        ORDER BY ABS(d.guess_a - d.{kind.truth_column}), seconds
        LIMIT ?
        """,
        (day, LEADERBOARD_LIMIT),
    ).fetchall()
    return [
        {
            "rank": rank,
            "you": int(row["player_a"]) == user_id,
            "name": "You" if int(row["player_a"]) == user_id else f"Player {row['player_a']}",
            "error": abs(int(row["guess_a"]) - int(row["truth"])),
            "points": points(kind, int(row["truth"]), row["guess_a"]),
            "seconds": round(float(row["seconds"] or 0), 1),
        }
        for rank, row in enumerate(rows, start=1)
    ]


# --------------------------------------------------------------------------- #
# What the player sees                                                        #
# --------------------------------------------------------------------------- #


def _opponent_name(duel: sqlite3.Row) -> str | None:
    if duel["is_bot"]:
        return "Practice bot"
    return "Opponent" if duel["player_b"] is not None else None


def public(
    conn: sqlite3.Connection, kind: DuelKind, duel: sqlite3.Row, user_id: int
) -> dict[str, Any]:
    """The duel as its participant may see it.

    The answer, and anything that names it, appears only once the duel is done.
    """

    side = side_of(duel, user_id)
    item = conn.execute(
        f"SELECT * FROM {kind.pool} WHERE id = ?", (int(duel[kind.item_column]),)
    ).fetchone()
    mine, theirs = (
        (duel["guess_a"], duel["guess_b"]) if side == "a" else (duel["guess_b"], duel["guess_a"])
    )
    payload: dict[str, Any] = {
        "duel_id": int(duel["id"]),
        "mode": duel["mode"],
        "you": side,
        "status": duel["status"],
        "deadline_ts": int(duel["deadline_ts"]),
        "seconds_left": max(0.0, round(int(duel["deadline_ts"]) - time.time(), 1)),
        "is_bot": bool(duel["is_bot"]),
        "opponent": _opponent_name(duel),
        "your_guess": mine,
        "opponent_guessed": theirs is not None,
        "guess_min": kind.guess_min,
        "guess_max": kind.guess_max,
        **kind.describe(item),
    }
    if duel["status"] == "done":
        truth = int(duel[kind.truth_column])
        payload.update({
            kind.truth_column: truth,
            "truth": truth,
            "opponent_guess": theirs,
            "winner": duel["winner"],
            "outcome": _outcome(duel, side),
            "error": None if mine is None else abs(mine - truth),
            "your_points": points(kind, truth, mine),
            "opponent_points": points(kind, truth, theirs),
            **kind.reveal(item),
        })
    return payload


def _outcome(duel: sqlite3.Row, side: str | None) -> str | None:
    if duel["winner"] is None:
        return None
    if duel["winner"] == "draw":
        return "draw"
    return "win" if duel["winner"] == side else "loss"


def record(conn: sqlite3.Connection, kind: DuelKind, user_id: int) -> dict[str, Any]:
    """Wins over people, bot games on their own line, error and recent rounds."""

    rows = conn.execute(
        f"""
        SELECT * FROM {kind.duels}
        WHERE status = 'done' AND (player_a = ? OR player_b = ?)
        ORDER BY id DESC
        """,
        (user_id, user_id),
    ).fetchall()
    tally = {
        who: {"wins": 0, "losses": 0, "draws": 0, "played": 0} for who in ("people", "bots")
    }
    errors: list[int] = []
    recent: list[dict[str, Any]] = []
    for row in rows:
        side = side_of(row, user_id)
        guess = row[f"guess_{side}"]
        truth = int(row[kind.truth_column])
        outcome = _outcome(row, side)
        if outcome is not None:
            bucket = tally["bots" if row["is_bot"] else "people"]
            bucket["played"] += 1
            bucket[{"win": "wins", "loss": "losses", "draw": "draws"}[outcome]] += 1
        if guess is not None:
            errors.append(abs(int(guess) - truth))
        if len(recent) < RECENT_LIMIT:
            recent.append({
                "duel_id": int(row["id"]), "mode": row["mode"], "is_bot": bool(row["is_bot"]),
                "outcome": outcome, "guess": guess, "truth": truth,
                "points": points(kind, truth, guess), "played_at": row["created_at"],
            })
    return {
        **tally["people"],
        "bots": tally["bots"],
        "rounds": len(rows),
        "average_error": round(sum(errors) / len(errors)) if errors else None,
        "recent": recent,
    }


__all__ = [
    "BOT_WAIT_SECONDS", "DAILY", "DUEL", "DuelKind", "SOLO", "WAIT_STALE_SECONDS",
    "active_for", "bot_guess", "clamp", "create", "daily_item", "decide_winner",
    "find_match", "get", "leaderboard", "leave_queue", "pick_item", "points",
    "pool_size", "public", "record", "resolve", "side_of", "start_daily",
    "start_solo", "submit",
]
