"""What half of the practice goes to: one skill, for two weeks.

Three questions decide what the player does next. The first two choose the skill
here; the third orders the cards inside a session (``server/today.py``).

1. **What does it cost?** Every mistake in the player's latest games belongs to
   exactly one skill, so the costs add up to what was given away in all.
2. **Is it within reach?** The model of human play behind findability says how
   often players of this rating find the move, and how often players
   ``STEP`` points above them do. The gap is what there is to learn next. What
   almost nobody at either level finds has no gap, and can wait.
3. **Is it about to be forgotten?** The practice schedule knows.

The cost is counted, not judged: it says what happened in these games. Whether
one skill costs *more* than another is a comparison, and is judged the way every
other one is (``server/evidence.py``).

Without the human model the second question has no answer. The cost decides alone
then, and the page says so.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

import chess

from core.evaluation import win_prob_cp
from core.grading import MISTAKE_MIN
from core.phases import phase_of
from server.evidence import CLEAR, jackknife, with_levels
from server.findings import tactics_of

logger = logging.getLogger("server.chooser")

PolicyFn = Callable[[str, int, list[chess.Move]], dict[chess.Move, float]]


@dataclass(frozen=True)
class Area:
    #: As in "Focus: what your opponent threatens".
    name: str
    #: As in "Mistakes of this kind: ...".
    about: str
    #: The one thing to take into the next game.
    rule: str
    #: What a new player picks when asked what to get better at.
    goal: str


#: Keys are those of ``skills.SKILLS``, so that what was practised and what
#: changed in the games can be laid side by side.
AREAS: dict[str, Area] = {
    "allowed": Area(
        "what your opponent threatens", "your move let a tactic through",
        "Before you play a move, look at every check, capture and threat the other side would have after it.",
        "Stop losing pieces",
    ),
    "found": Area(
        "your own chances", "you had a tactic and played something else",
        "Before you settle on a move, look at every check, capture and threat you have yourself.",
        "Spot more tactics",
    ),
    "opening": Area(
        "your openings", "a worse move in the opening, with no tactic behind it",
        "Until your pieces are out and your king is safe, move each piece once if you can.",
        "Come out of the opening well",
    ),
    "quiet": Area(
        "quiet positions", "a worse move in the middlegame, with no tactic behind it",
        "When nothing is happening, find your worst-placed piece and give it a better square.",
        "Know what to do when nothing is happening",
    ),
    "endgame": Area(
        "endgames", "a worse move in an endgame, with no tactic behind it",
        "Before you trade the last pieces, check whose king and pawns will be faster.",
        "Win more endgames",
    ),
}
DEFAULT = "allowed"
_BY_PHASE = {"opening": "opening", "middlegame": "quiet", "endgame": "endgame"}

#: How long one focus lasts. PLACEHOLDER: long enough to see the same idea come
#: back after a week, short enough not to be bored of it.
LASTS = timedelta(days=14)
#: The latest games that are counted. PLACEHOLDER: about a month of regular play.
GAMES = 60
#: Under this many games the player's wish decides, not the count. PLACEHOLDER.
ENOUGH_GAMES = 10

#: How much stronger the players are that the reach is measured against.
STEP = 200
#: Positions of one skill that need a reach before it counts for the choice. PLACEHOLDER.
ENOUGH_REACH = 5
#: The player's rating has moved this far: ask the model again.
RATING_MOVED = 100
#: Positions asked for in one go. Two short questions each.
REACH_AT_ONCE = 200


# --------------------------------------------------------------------------- #
# Which skill a position belongs to                                            #
# --------------------------------------------------------------------------- #


def of_phase(phase: str) -> str:
    return _BY_PHASE[phase]


def of_board(fen: str) -> str:
    """The skill of a position with no tactic in it."""

    board = chess.Board(fen)
    return of_phase(phase_of(board, ply=board.ply() + 1))


def of_tactic(kind: str | None, fen: str) -> str:
    """The skill of one of the player's mistakes (``threats.SETS``)."""

    return {"allowed": "allowed", "missed": "found"}.get(kind or "") or of_board(fen)


# --------------------------------------------------------------------------- #
# What each skill costs                                                        #
# --------------------------------------------------------------------------- #


def costs(connection: sqlite3.Connection, user_id: int) -> list[dict[str, float]]:
    """Points of winning chances given away by skill, one entry a game, newest first."""

    reviews = [r[0] for r in connection.execute(
        "SELECT r.review_id FROM best_reviews r JOIN games g ON g.game_id = r.game_id "
        "WHERE r.user_id = ? ORDER BY g.played_at DESC, r.review_id LIMIT ?", (user_id, GAMES),
    )]
    out = []
    for review_id in reviews:
        game = dict.fromkeys(AREAS, 0.0)
        for row in connection.execute(
            "SELECT m.delta_w, m.phase, m.detail, n.detail AS answer FROM review_moves m "
            "LEFT JOIN review_moves n ON n.review_id = m.review_id AND n.ply = m.ply + 1 "
            "WHERE m.review_id = ? AND m.is_user_move = 1 AND m.is_book = 0 AND m.delta_w >= ?",
            (review_id, MISTAKE_MIN),
        ):
            detail, answer = (json.loads(d) if d else {} for d in (row["detail"], row["answer"]))
            tactic = next(iter(tactics_of(detail, answer)), None)
            skill = {"allowed": "allowed", "missed": "found"}.get(tactic.kind if tactic else "")
            game[skill or of_phase(row["phase"])] += float(row["delta_w"])
        out.append(game)
    return out


# --------------------------------------------------------------------------- #
# What is within reach                                                         #
# --------------------------------------------------------------------------- #


def rating_of(connection: sqlite3.Connection, user: sqlite3.Row) -> int:
    """The rating of the latest game that had one, else what the player said."""

    row = connection.execute(
        "SELECT r.user_rating FROM best_reviews r JOIN games g ON g.game_id = r.game_id "
        "WHERE r.user_id = ? AND r.user_rating IS NOT NULL ORDER BY g.played_at DESC LIMIT 1",
        (int(user["id"]),),
    ).fetchone()
    return int(row[0] if row else user["rating"])


def _unmeasured(connection: sqlite3.Connection, user_id: int, rating: int, limit: int) -> list[sqlite3.Row]:
    return connection.execute(
        "SELECT id, fen, best_move FROM mistake_puzzles WHERE user_id = ? "
        "AND (reach_rating IS NULL OR ABS(reach_rating - ?) >= ?) ORDER BY id DESC LIMIT ?",
        (user_id, rating, RATING_MOVED, limit),
    ).fetchall()


def needs_reach(connection: sqlite3.Connection, user: sqlite3.Row) -> bool:
    return bool(_unmeasured(connection, int(user["id"]), rating_of(connection, user), 1))


def measure_reach(
    connection: sqlite3.Connection, user: sqlite3.Row, policy: PolicyFn, limit: int = REACH_AT_ONCE
) -> int:
    """Ask the human model about positions it has not seen. Returns how many it answered."""

    rating, done = rating_of(connection, user), 0
    for row in _unmeasured(connection, int(user["id"]), rating, limit):
        board = chess.Board(row["fen"])
        best = chess.Move.from_uci(row["best_move"])
        moves = list(board.legal_moves)
        if best not in moves:
            logger.warning("mistake %s has a best move that is not legal", row["id"])
            continue
        now, higher = (policy(row["fen"], r, moves).get(best) for r in (rating, rating + STEP))
        if now is None or higher is None:
            break  # The model gave nothing; it says why in its own log.
        with connection:
            connection.execute(
                "UPDATE mistake_puzzles SET reach_rating = ?, reach_now = ?, reach_next = ? WHERE id = ?",
                (rating, float(now), float(higher), row["id"]),
            )
        done += 1
    return done


def lost_by(row: sqlite3.Row) -> float:
    """What one of the player's mistakes cost, in points of winning chances."""

    return 100 * max(0.0, win_prob_cp(row["eval_best_cp"]) - win_prob_cp(row["eval_played_cp"]))


def reach(connection: sqlite3.Connection, user_id: int) -> dict[str, dict[str, float]]:
    """By skill: how often its moves are found now and ``STEP`` points higher.

    Weighted by what each mistake cost. Empty for skills with too few positions.
    """

    found: dict[str, list[tuple[float, float, float]]] = {}
    for row in connection.execute(
        "SELECT fen, tactic, eval_best_cp, eval_played_cp, reach_now, reach_next "
        "FROM mistake_puzzles WHERE user_id = ? AND reach_now IS NOT NULL", (user_id,),
    ):
        found.setdefault(of_tactic(row["tactic"], row["fen"]), []).append(
            (lost_by(row), row["reach_now"], row["reach_next"])
        )
    out = {}
    for skill, rows in found.items():
        weight = sum(r[0] for r in rows)
        if len(rows) >= ENOUGH_REACH and weight:
            out[skill] = {
                "now": sum(r[0] * r[1] for r in rows) / weight,
                "next": sum(r[0] * r[2] for r in rows) / weight,
            }
    return out


# --------------------------------------------------------------------------- #
# The choice                                                                   #
# --------------------------------------------------------------------------- #


def weigh(
    games: list[dict[str, float]], reached: dict[str, dict[str, float]]
) -> dict[str, Any]:
    """Every skill with its cost, and the order to work on them.

    With a reach for every skill that costs anything, the order is by what would
    be won back a game by finding these moves as often as players ``STEP`` points
    higher. With gaps in it the costs could not be compared, so they decide alone.
    """

    n = len(games)
    cost = {k: sum(g[k] for g in games) / n for k in AREAS}
    known = [k for k in AREAS if cost[k]]
    use = bool(known) and all(k in reached for k in known)
    worth = {
        k: cost[k] * max(0.0, reached[k]["next"] - reached[k]["now"]) if use and k in reached else cost[k]
        for k in AREAS
    }
    if not any(worth.values()):
        use, worth = False, cost
    order = sorted(AREAS, key=lambda k: (-worth[k], -cost[k]))
    first = order[0]
    others = [k for k in AREAS if k != first]
    compared = [
        jackknife([(g[first] - g[k], 1.0) for g in games], lambda t: t[0] / t[1] if t[1] else None)
        for k in others
    ]
    levels = (
        dict(zip(others, (e.level for e in with_levels([e for e in compared if e])), strict=True))
        if all(compared) else {}
    )
    return {
        "games": n, "cost": {k: round(v, 1) for k, v in cost.items()}, "order": order,
        "reach": {k: {w: round(p, 3) for w, p in v.items()} for k, v in reached.items()} if use else {},
        # The skill that costs most of the others, and whether this one clearly costs more.
        "rival": max(others, key=lambda k: cost[k]),
        "level": levels.get(max(others, key=lambda k: cost[k])),
    }


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _started(row: sqlite3.Row) -> datetime:
    return datetime.strptime(row["started_at"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)


def active(connection: sqlite3.Connection, user_id: int) -> sqlite3.Row | None:
    return connection.execute(
        "SELECT * FROM focuses WHERE user_id = ? AND ended_at IS NULL", (user_id,)
    ).fetchone()


def _begin(
    connection: sqlite3.Connection, user_id: int, skill: str, chosen_by: str, why: dict[str, Any]
) -> sqlite3.Row:
    before = active(connection, user_id)
    with connection:
        if before is not None and not _used(connection, before):
            connection.execute("DELETE FROM focuses WHERE id = ?", (before["id"],))
        connection.execute(
            "UPDATE focuses SET ended_at = ? WHERE user_id = ? AND ended_at IS NULL", (_now(), user_id)
        )
        connection.execute(
            "INSERT INTO focuses (user_id, skill, chosen_by, why, started_at) VALUES (?, ?, ?, ?, ?)",
            (user_id, skill, chosen_by, json.dumps(why), _now()),
        )
    row = active(connection, user_id)
    assert row is not None
    return row


def _used(connection: sqlite3.Connection, focus: sqlite3.Row) -> bool:
    return connection.execute(
        "SELECT 1 FROM session_items WHERE user_id = ? AND part = 'focus' AND done_at >= ? LIMIT 1",
        (focus["user_id"], focus["started_at"]),
    ).fetchone() is not None


def current(connection: sqlite3.Connection, user: sqlite3.Row, goal: str | None = None) -> sqlite3.Row:
    """The focus of now.

    It stays for two weeks. A new one is chosen when they are over, and before
    that when the first real count of the player's games can replace a guess, or
    when nothing has been practised for it yet: the two weeks begin with the
    first session, not with the first look at the page.
    """

    user_id = int(user["id"])
    row = active(connection, user_id)
    guessed = row is not None and row["chosen_by"] in ("goal", "start")
    over = row is None or datetime.now(timezone.utc) - _started(row) >= LASTS
    if row is not None and not over and not guessed:
        if row["chosen_by"] == "player" or _used(connection, row):
            return row
    games = costs(connection, user_id)
    if len(games) >= ENOUGH_GAMES and any(any(g.values()) for g in games):
        why = weigh(games, reach(connection, user_id))
        choice = (why["order"][0], "games", why)
    else:
        choice = (goal, "goal", {"games": len(games)}) if goal in AREAS else (
            DEFAULT, "start", {"games": len(games)})
        # A guess is not made better by making it again.
        over = False
    if row is not None and not over and (row["skill"], row["chosen_by"], json.loads(row["why"])) == choice:
        return row
    return _begin(connection, user_id, *choice)


def set_by_player(connection: sqlite3.Connection, user: sqlite3.Row, skill: str) -> sqlite3.Row:
    """The player's own choice, for two weeks from now."""

    if skill not in AREAS:
        raise ValueError(f"unknown skill: {skill!r}")
    games = costs(connection, int(user["id"]))
    why = weigh(games, reach(connection, int(user["id"]))) if games else {"games": 0}
    return _begin(connection, int(user["id"]), skill, "player", why)


def _points(value: float) -> str:
    return f"{value:.0f}" if value >= 10 else f"{value:.1f}"


def _cost_words(skill: str, why: dict[str, Any]) -> str:
    cost = (why.get("cost") or {}).get(skill)
    n = why["games"]
    span = "your last game" if n == 1 else f"your last {n} games"
    if not cost:
        return f"In {span} this cost you nothing."
    return f"In {span} it cost you {_points(cost)} points of winning chances a game."


def _reach_words(skill: str, why: dict[str, Any]) -> str:
    one = (why.get("reach") or {}).get(skill)
    if one is None:
        return ""
    return (
        f"A model of human play says that players at your rating find {100 * one['now']:.0f} in 100 of "
        f"these moves, and players {STEP} points higher {100 * one['next']:.0f}."
    )


def _compared_words(skill: str, why: dict[str, Any]) -> str:
    rival, cost = why["rival"], why["cost"]
    name = AREAS[rival].name
    if cost[rival] > cost[skill]:
        # Only the reach can put a smaller cost first.
        return f"More was lost on {name}, but the moves there are further out of reach."
    if why.get("level") == CLEAR:
        return "That is clearly more than any other kind of mistake."
    return f"Next is {name}, at {_points(cost[rival])}. That is too close to call, so either would do."


def words(row: sqlite3.Row) -> list[str]:
    """Why this is the focus, in sentences."""

    skill, why, by = row["skill"], json.loads(row["why"]), row["chosen_by"]
    if by == "games":
        return [w for w in (
            _cost_words(skill, why), _compared_words(skill, why), _reach_words(skill, why),
        ) if w]
    few = f"It is a start. Once {ENOUGH_GAMES} of your games are here, they decide."
    if by == "goal":
        return ["You said this is what you want to get better at.", few]
    if by == "start":
        return [few]
    return ["You chose this.", *([_cost_words(skill, why)] if why.get("cost") else [])]


def payload(row: sqlite3.Row) -> dict[str, Any]:
    why = json.loads(row["why"])
    area = AREAS[row["skill"]]
    day = (datetime.now(timezone.utc) - _started(row)).days + 1
    cost = why.get("cost") or {}
    return {
        "skill": row["skill"], "name": area.name, "about": area.about, "rule": area.rule,
        "chosen_by": row["chosen_by"], "why": words(row),
        "cost": cost.get(row["skill"]) or None, "games": why["games"],
        "day": min(day, LASTS.days), "days": LASTS.days,
        "reach_known": bool(why.get("reach")),
        "choices": [
            {"skill": k, "name": AREAS[k].name, "about": AREAS[k].about, "cost": cost.get(k)}
            for k in (why.get("order") or AREAS)
        ],
    }


def goals() -> Iterable[dict[str, str]]:
    return [{"skill": k, "label": a.goal} for k, a in AREAS.items()]


__all__ = [
    "AREAS", "ENOUGH_GAMES", "STEP", "active", "costs", "current", "goals", "lost_by", "measure_reach",
    "needs_reach", "of_board", "of_tactic", "payload", "rating_of", "reach", "set_by_player", "weigh", "words",
]
