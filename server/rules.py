"""One rule for the next games, and whether it was kept (``core/rules.py``).

A rule that nobody looks at again is a good intention. This one stays for ``LASTS``
games. After each of them the page says how often its moment came up, how often it
went without a mistake, and how often the player took their time. Then it gets a
result, and the next rule begins.

Two things are compared with the games before the rule, judged together
(``server/evidence.py``):

* **Took their time**: at least as long as for the other moves of the same game. It is
  the sign that a rule is used, and the only one that shows within ``LASTS`` games.
  It is not a merit in itself: in the test games quick moves were not the worse ones.
* **Mistakes at these moments.** This is what the rule is for, but about 100 games on
  each side are needed before a third fewer would show, so the page says "too early"
  for a long time.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Iterable, Sequence
from datetime import datetime, timezone
from statistics import median
from typing import Any

import chess

from core.clocks import low_clock_seconds
from core.grading import MISTAKE_MIN
from core.rules import RULES, moments
from server import chooser
from server.evidence import CLEAR, Estimate, compare_rates, with_levels

logger = logging.getLogger("server.rules")

#: Raise this when a moment is found differently, and stored games are read again.
VERSION = 1
#: Games a rule stays before it is judged, once. Simulated by drawing 60 and 20 of the
#: 300 test games: a player who takes their time 30 percentage points more often is seen
#: in 77 to 100% of the cases, with 20 points in 34 to 85%, depending on the rule. When
#: nothing changed, one of the four possible claims is made in about 5%.
LASTS = 20
#: Games from before the rule that it is compared with. PLACEHOLDER: about a month.
BEFORE = 60
#: Under this many games there is no before, and no rule is begun. PLACEHOLDER.
ENOUGH = 10
#: Timed moves outside the moments that say what the player's usual time is. PLACEHOLDER.
ENOUGH_TIMES = 5
EXAMPLES = 3

_DATED = "length(g.played_at) > 10 AND g.time_class IS NOT NULL"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


# --------------------------------------------------------------------------- #
# Reading one game                                                             #
# --------------------------------------------------------------------------- #


def read(rows: Sequence[sqlite3.Row], time_control: str | None) -> dict[str, dict[str, Any]]:
    """``{rule: {times, right, timed, slow, wrong}}`` for the player's moves in one game.

    ``wrong`` holds the half-moves that were mistakes. ``timed`` counts the moments
    with a known time, short of time left out: there nobody has a choice.
    """

    low, seen = low_clock_seconds(time_control), []
    last: chess.Move | None = None
    before: chess.Board | None = None
    for row in rows:
        detail = json.loads(row["detail"]) if row["detail"] else {}
        if not detail.get("fen_before") or not detail.get("move_uci"):
            last = before = None
            continue
        board = chess.Board(detail["fen_before"])
        if row["is_user_move"] and not row["is_book"] and row["delta_w"] is not None and board.legal_moves.count() > 1:
            took = last.to_square if last and before and before.is_capture(last) else None
            clock, spent = row["clock_remaining"], row["time_spent"]
            seen.append((
                row["ply"], row["delta_w"] >= MISTAKE_MIN,
                spent if spent is not None and (clock is None or clock >= low) else None, moments(board, took),
            ))
        last, before = chess.Move.from_uci(detail["move_uci"]), board
    out = {}
    for key in RULES:
        there = [m for m in seen if key in m[3]]
        if not there:
            continue
        others = [m[2] for m in seen if key not in m[3] and m[2] is not None]
        usual = max(0.5, median(others)) if len(others) >= ENOUGH_TIMES else None
        times = [m[2] for m in there if m[2] is not None] if usual is not None else []
        out[key] = {
            "times": len(there), "right": sum(not m[1] for m in there),
            "timed": len(times), "slow": sum(t >= usual for t in times),
            "wrong": [m[0] for m in there if m[1]],
        }
    return out


def _facts(connection: sqlite3.Connection, games: Iterable[sqlite3.Row]) -> list[dict[str, Any]]:
    """The games with what was read from them. A review that changed is read again."""

    out, fresh = [], []
    for game in games:
        stamp = f"{VERSION}:{game['grading_version'] or ''}:{game['updated_at'] or ''}"
        kept = connection.execute(
            "SELECT facts FROM rule_facts WHERE review_id = ? AND stamp = ?", (game["review_id"], stamp)
        ).fetchone()
        if kept is None:
            rows = connection.execute(
                "SELECT ply, is_user_move, is_book, delta_w, time_spent, clock_remaining, detail "
                "FROM review_moves WHERE review_id = ? ORDER BY ply", (game["review_id"],),
            ).fetchall()
            try:
                facts = read(rows, game["time_control"])
            except (KeyError, TypeError, ValueError):
                # An old or partial review. It is noted as empty, so it is not tried again.
                logger.warning("no rules read from review %s", game["review_id"], exc_info=True)
                facts = {}
            fresh.append((game["review_id"], stamp, json.dumps(facts, separators=(",", ":"))))
        else:
            facts = json.loads(kept[0])
        out.append({"game_id": game["game_id"], "played_at": game["played_at"], "facts": facts})
    if fresh:
        with connection:
            connection.executemany(
                "INSERT OR REPLACE INTO rule_facts (review_id, stamp, facts) VALUES (?, ?, ?)", fresh
            )
    return out


def _games(
    connection: sqlite3.Connection, user_id: int, where: str, params: Sequence[Any], order: str, limit: int
) -> list[sqlite3.Row]:
    return connection.execute(
        "SELECT r.review_id, r.game_id, r.grading_version, r.updated_at, g.time_control, g.time_class, g.played_at "
        "FROM best_reviews r JOIN games g ON g.game_id = r.game_id "
        f"WHERE r.user_id = ? AND {_DATED} AND {where} ORDER BY datetime(g.played_at) {order}, r.review_id LIMIT ?",
        (user_id, *params, limit),
    ).fetchall()


def _speed(connection: sqlite3.Connection, user_id: int, since: str | None = None) -> str | None:
    """The speed played most, among the games since then or, without any, all of them."""

    for start in ([since] if since else []) + [""]:
        row = connection.execute(
            "SELECT g.time_class FROM best_reviews r JOIN games g ON g.game_id = r.game_id "
            f"WHERE r.user_id = ? AND {_DATED} AND datetime(g.played_at) > ? "
            "GROUP BY g.time_class ORDER BY COUNT(*) DESC, g.time_class LIMIT 1", (user_id, start),
        ).fetchone()
        if row is not None:
            return str(row[0])
    return None


# --------------------------------------------------------------------------- #
# Which rule                                                                   #
# --------------------------------------------------------------------------- #


def active(connection: sqlite3.Connection, user_id: int) -> sqlite3.Row | None:
    return connection.execute(
        "SELECT * FROM rules WHERE user_id = ? AND ended_at IS NULL", (user_id,)
    ).fetchone()


def _next(connection: sqlite3.Connection, user_id: int) -> str:
    """The rule not had for longest, one that fits the focus first."""

    focus = chooser.active(connection, user_id)
    skill = focus["skill"] if focus is not None else chooser.DEFAULT
    had = dict(connection.execute(
        "SELECT rule, MAX(id) FROM rules WHERE user_id = ? GROUP BY rule", (user_id,)
    ).fetchall())
    return min(RULES, key=lambda k: (had.get(k, 0) > 0, RULES[k].skill != skill, had.get(k, 0)))


def _begin(connection: sqlite3.Connection, user_id: int, key: str) -> sqlite3.Row:
    with connection:
        connection.execute(
            "INSERT OR IGNORE INTO rules (user_id, rule, games, started_at) VALUES (?, ?, ?, ?)",
            (user_id, key, LASTS, _now()),
        )
    row = active(connection, user_id)
    assert row is not None
    return row


def current(connection: sqlite3.Connection, user_id: int) -> sqlite3.Row | None:
    """The rule being kept; begins one. ``None`` while there are too few games to compare with."""

    row = active(connection, user_id)
    if row is not None:
        return row
    n = connection.execute(
        "SELECT COUNT(*) FROM best_reviews r JOIN games g ON g.game_id = r.game_id "
        f"WHERE r.user_id = ? AND {_DATED}", (user_id,),
    ).fetchone()[0]
    return _begin(connection, user_id, _next(connection, user_id)) if n >= ENOUGH else None


def text(connection: sqlite3.Connection, user_id: int) -> str | None:
    """What to take into the next game, or ``None`` without a rule."""

    row = current(connection, user_id)
    return None if row is None else RULES[str(row["rule"])].text


def change(connection: sqlite3.Connection, user_id: int, key: str | None = None) -> None:
    """End the rule with its result and begin another. ``KeyError`` for one that does not exist."""

    if key is not None and key not in RULES:
        raise KeyError(key)
    row = active(connection, user_id)
    if row is not None:
        if row["rule"] == key:
            return
        kept = _count(connection, row)
        with connection:
            if kept["games"]:
                connection.execute(
                    "UPDATE rules SET ended_at = ?, result = ? WHERE id = ?", (_now(), json.dumps(kept), row["id"])
                )
            else:
                # No game was played with it: it never began.
                connection.execute("DELETE FROM rules WHERE id = ?", (row["id"],))
        if key is None and not kept["games"]:
            key = next(k for k in RULES if k != row["rule"])
    _begin(connection, user_id, key or _next(connection, user_id))


def keep(connection: sqlite3.Connection, user_id: int) -> None:
    """``LASTS`` more games with the same rule, once it has its result."""

    row = active(connection, user_id)
    if row is not None and _count(connection, row)["done"]:
        with connection:
            connection.execute("UPDATE rules SET games = games + ? WHERE id = ?", (LASTS, row["id"]))


# --------------------------------------------------------------------------- #
# How it went                                                                  #
# --------------------------------------------------------------------------- #


def _sum(games: Sequence[dict[str, Any]], key: str) -> dict[str, Any]:
    some = [g["facts"][key] for g in games if key in g["facts"]]
    return {"games": len(games), **{k: sum(s[k] for s in some) for k in ("times", "right", "timed", "slow")}}


def _count(connection: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    """The games with this rule and before it, all of one speed."""

    user_id, key = int(row["user_id"]), str(row["rule"])
    speed = _speed(connection, user_id, row["started_at"])
    where = "g.time_class = ? AND datetime(g.played_at) {} ?"
    since = _facts(connection, _games(
        connection, user_id, where.format(">"), (speed, row["started_at"]), "ASC", int(row["games"])))
    earlier = _facts(connection, _games(
        connection, user_id, where.format("<="), (speed, row["started_at"]), "DESC", BEFORE))
    wrong = [
        {"game_id": g["game_id"], "ply": ply}
        for g in reversed(since) for ply in g["facts"].get(key, {}).get("wrong", [])
    ]
    done = len(since) >= int(row["games"])
    return {
        **_sum(since, key), "needed": int(row["games"]), "speed": speed, "done": done,
        "before": _sum(earlier, key) if len(earlier) >= ENOUGH else None, "examples": wrong[:EXAMPLES],
        "verdict": _judge(since, earlier, key) if done else None,
    }


def _judge(since: list[dict[str, Any]], earlier: list[dict[str, Any]], key: str) -> dict[str, Any]:
    """Whether the player takes their time there more often, and errs less often."""

    def rows(games: list[dict[str, Any]], what: str) -> list[tuple[float, float]]:
        some = [g["facts"][key] for g in games if key in g["facts"]]
        return [(s["slow"], s["timed"]) if what == "slow" else (s["times"] - s["right"], s["times"]) for s in some]

    found: dict[str, Estimate] = {}
    if len(earlier) >= ENOUGH:
        for what in ("slow", "wrong"):
            estimate = compare_rates(rows(since, what), rows(earlier, what))
            if estimate is not None:
                found[what] = estimate
    judged = dict(zip(found, with_levels(list(found.values())), strict=True))
    return {
        what: None if what not in judged else {
            "level": judged[what].level,
            "change": "same" if judged[what].level != CLEAR else "more" if judged[what].value > 0 else "fewer",
        }
        for what in ("slow", "wrong")
    }


def in_game(connection: sqlite3.Connection, user_id: int, game_id: str) -> dict[str, Any] | None:
    """The rule and how it went in one game. No counts when the game is from before the rule."""

    row = current(connection, user_id)
    if row is None:
        return None
    key = str(row["rule"])
    games = _facts(connection, _games(
        connection, user_id, "r.game_id = ? AND datetime(g.played_at) > ?", (game_id, row["started_at"]), "ASC", 1))
    kept = games[0]["facts"].get(key) if games else None
    return {
        "name": RULES[key].name, "text": RULES[key].text,
        "game": None if not games else {k: kept[k] if kept else 0 for k in ("times", "right", "timed", "slow")},
    }


def _words(key: str) -> dict[str, str]:
    rule = RULES[key]
    return {"key": key, "name": rule.name, "text": rule.text, "moment": rule.moment}


def state(connection: sqlite3.Connection, user_id: int) -> dict[str, Any]:
    """The rule, its games so far, and the rules before it."""

    row = current(connection, user_id)
    past = connection.execute(
        "SELECT rule, started_at, ended_at, result FROM rules WHERE user_id = ? AND ended_at IS NOT NULL "
        "ORDER BY id DESC LIMIT 10", (user_id,),
    ).fetchall()
    return {
        "rule": None if row is None else {
            **_words(str(row["rule"])), "since": f"{row['started_at'].replace(' ', 'T')}Z", **_count(connection, row),
        },
        "minimum": ENOUGH, "choices": [_words(k) for k in RULES],
        "past": [
            {**_words(p["rule"]), "ended": f"{p['ended_at'].replace(' ', 'T')}Z", **json.loads(p["result"])} for p in past
        ],
    }


__all__ = ["ENOUGH", "LASTS", "active", "change", "current", "in_game", "keep", "read", "state", "text"]
