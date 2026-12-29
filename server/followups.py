"""After a remembered mistake: a position the player has not seen, with the same idea.

Remembering a board is not the same as seeing the idea in the next game. When a
card from the player's own games is answered right after at least a night, one new
position with its idea follows. It comes from the puzzle bank, or from a small
bundled set when the bank has none. A mistake with no named idea is followed by
nothing, because there would be no telling what "the same" means.

For a tactic the player allowed, the new position is shown from the side it
happens to: the skill is seeing what the opponent has.

A session (``server/today.py``) asks for new positions of a skill the same way,
without a card before them: :func:`for_skill`.

The result is kept and never rated. A miss goes into the practice queue.
"""

from __future__ import annotations

import json
import random
import sqlite3
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any

from core.courses import moves_known
from server import focus, ideas, lessons, practice, puzzle_rating, threats
from server.position_bank import random_positions
from server.tries import board_of, note

BUNDLED = Path(__file__).resolve().parents[1] / "core" / "constants" / "idea_positions.json"

#: The card has to have been away for a night, or getting it right says little.
REST = timedelta(hours=12)
#: One new position a day for an idea, however many mistakes share it.
EVERY = timedelta(hours=20)
#: Around the player's puzzle rating, a little below it: the point is to recognise
#: the idea, not to calculate. Then wider. PLACEHOLDER.
WINDOWS = ((-250, 100), (-600, 300))
AIM = -75
#: How often a session's new board has an idea picked at random. PLACEHOLDER.
ANY_IDEA = 0.25
#: Bundled ones to choose between, nearest in rating.
NEAREST = 5


@lru_cache(maxsize=1)
def bundled() -> dict[str, list[dict[str, Any]]]:
    return {k: v for k, v in json.loads(BUNDLED.read_text(encoding="utf-8")).items() if k != "_comment"}


def seen_boards(connection: sqlite3.Connection, user_id: int) -> set[str]:
    """Every board this player was already asked about."""

    seen = {board_of(row[0]) for row in connection.execute(
        "SELECT fen FROM mistake_puzzles WHERE user_id = :u "
        "UNION SELECT fen FROM practice_cards WHERE user_id = :u "
        "UNION SELECT fen FROM idea_followups WHERE user_id = :u "
        "UNION SELECT fen FROM thinking WHERE user_id = :u "
        "UNION SELECT works_fen FROM twins WHERE user_id = :u UNION SELECT fails_fen FROM twins WHERE user_id = :u "
        "UNION SELECT p.fen FROM attempts a JOIN positions p ON p.id = a.position_id WHERE a.user_id = :u",
        {"u": user_id},
    )}
    # An allowed tactic is first asked on the board after the player's move, or on
    # the one before it with the turn passed over.
    for fen, played in connection.execute(
        "SELECT fen, user_actual_move FROM mistake_puzzles WHERE user_id = ? AND tactic = 'allowed'",
        (user_id,),
    ):
        seen.add(board_of(threats.after(fen, played)))
        passed = threats.passed(fen)
        if passed:
            seen.add(board_of(passed))
    return seen


def idea_of_card(connection: sqlite3.Connection, card: sqlite3.Row) -> tuple[str | None, bool]:
    """``(idea, whether it was the opponent's)`` for a card from the player's games."""

    if card["kind"] == practice.REVIEW:
        return ideas.idea_of(card["fen"], str(card["line"]).split()), False
    if card["kind"] != practice.MISTAKE:
        return None, False
    ideas.name_stored(connection, int(card["user_id"]))
    row = connection.execute(
        "SELECT idea, tactic FROM mistake_puzzles WHERE id = ?", (int(card["ref"]),)
    ).fetchone()
    return (None, False) if row is None else (row["idea"] or None, row["tactic"] == threats.ALLOWED)


def answer_card(
    connection: sqlite3.Connection, user_id: int, card: sqlite3.Row, move: str,
    analyzer: practice.AnalysisFn | None,
) -> dict[str, Any]:
    """``practice.answer``, and once it is decided what the idea was."""

    result = practice.answer(connection, user_id, card, move, analyzer)
    if result["status"] == "continue":
        return result
    if card["kind"] == practice.MISTAKE:
        with connection:
            connection.execute(
                "UPDATE mistake_puzzles SET attempts = attempts + 1, "
                "solved = MAX(solved, ?) WHERE id = ? AND user_id = ?",
                (int(result["status"] == "solved"), int(card["ref"]), user_id),
            )
    idea = idea_of_card(connection, card)[0]
    return {**result, "idea": ideas.IDEAS[idea].name if idea else None}


def offer(
    connection: sqlite3.Connection, user: sqlite3.Row, card: sqlite3.Row,
    *, rng: random.Random | None = None, now: datetime | None = None,
) -> dict[str, Any] | None:
    """The new position to go on with. ``card`` as it was before it was answered right."""

    now = now or datetime.now(timezone.utc)
    if card["last_at"] is None or now - _parse(card["last_at"]) < REST:
        return None
    idea, against = idea_of_card(connection, card)
    user_id = int(user["id"])
    if idea is None or connection.execute(
        "SELECT 1 FROM idea_followups WHERE user_id = ? AND idea = ? AND created_at > ?",
        (user_id, idea, _text(now - EVERY)),
    ).fetchone():
        return None
    seen = seen_boards(connection, user_id)
    rating = puzzle_rating.load(connection, user)[puzzle_rating.TACTICAL].rating
    found = _from_bank(connection, idea, rating, seen, rng) or _from_set(idea, rating, seen, rng)
    if found is None:
        return None
    return payload(_keep(connection, user_id, int(card["id"]), idea, against, found, now))


def _keep(
    connection: sqlite3.Connection, user_id: int, card_id: int, idea: str, against: bool,
    found: dict[str, Any], now: datetime,
) -> sqlite3.Row:
    with connection:
        made = connection.execute(
            "INSERT INTO idea_followups (user_id, card_id, idea, against, source, ref, fen, line, "
            "last_move, rating, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id",
            (user_id, card_id, idea, int(against), found["source"], found["ref"], found["fen"],
             found["line"], found["last_move"], found["rating"], _text(now)),
        ).fetchone()
    row = get(connection, user_id, made[0])
    assert row is not None
    return row


# --------------------------------------------------------------------------- #
# New boards for a skill                                                       #
# --------------------------------------------------------------------------- #

#: Lichess's words for the part of the game a puzzle is from.
_THEME = {"opening": "opening", "endgame": "endgame"}


def for_skill(
    connection: sqlite3.Connection, user: sqlite3.Row, skill: str, *,
    quiet: bool = True, idea: str | None = None, rng: random.Random | None = None,
) -> sqlite3.Row | None:
    """A board the player has never seen that asks for ``skill``, or ``None``.

    ``quiet`` is whether an engine is there to judge a quiet position, where many
    moves are good. ``idea`` is one worth asking for, when the skill has ideas.
    """

    user_id, seen, against = int(user["id"]), seen_boards(connection, int(user["id"])), skill == "allowed"
    ratings = puzzle_rating.load(connection, user)
    rating = ratings[puzzle_rating.TACTICAL].rating
    # What a lesson taught first: only a board of another day shows that it stayed.
    found = lessons.later_board(connection, user_id, skill)
    if found is not None:
        idea = ""
    elif skill in ("allowed", "found"):
        wanted = [idea] if idea else []
        wanted += [i for i in (_wanted(connection, user_id, against, rng), "fork", "hanging") if i]
        for idea in wanted:
            found = _from_bank(connection, idea, rating, seen, rng) or _from_set(idea, rating, seen, rng)
            if found is not None:
                break
    elif skill in _THEME:
        idea, found = "", _any(
            connection, "classification = 'tactical' AND themes LIKE ?", [f"%{_THEME[skill]}%"], rating, seen, rng
        ) or _nearest(
            [e for entries in bundled().values() for e in entries if _THEME[skill] in e["themes"].split(",")],
            rating, seen, rng,
        )
    elif quiet:
        idea, found = "", _any(
            connection, "classification = 'quiet'", [], ratings[puzzle_rating.QUIET].rating, seen, rng
        )
    if found is None:
        return None
    return _keep(connection, user_id, 0, idea or "", against, found, datetime.now(timezone.utc))


def _wanted(
    connection: sqlite3.Connection, user_id: int, against: bool, rng: random.Random | None
) -> str | None:
    """An idea this player lets through (``against``) or misses, the usual ones more often."""

    rng = rng or random.Random()
    if not against:
        weights = focus.of(connection, user_id).weights
    else:
        ideas.name_stored(connection, user_id)
        weights = {row[0]: float(row[1]) for row in connection.execute(
            "SELECT idea, COUNT(*) FROM mistake_puzzles WHERE user_id = ? AND tactic = 'allowed' "
            "AND idea != '' GROUP BY idea ORDER BY idea", (user_id,),
        ) if row[0] in ideas.IDEAS}
    # An idea never missed so far has to be able to come up too.
    if not weights or rng.random() < ANY_IDEA:
        return rng.choice(list(ideas.IDEAS))
    return rng.choices(list(weights), list(weights.values()))[0]


def _any(
    connection: sqlite3.Connection, where: str, params: list[object], rating: float, seen: set[str],
    rng: random.Random | None,
) -> dict[str, Any] | None:
    for low, high in WINDOWS:
        for row in random_positions(
            connection, f"{where} AND rating BETWEEN ? AND ?",
            [*params, round(rating + low), round(rating + high)], limit=ideas.CANDIDATES, rng=rng,
            classification="quiet" if "'quiet'" in where else "tactical",
        ):
            if board_of(row["fen"]) not in seen:
                return _of_bank(row)
    return None


def _parse(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def _text(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _from_bank(
    connection: sqlite3.Connection, idea: str, rating: float, seen: set[str], rng: random.Random | None
) -> dict[str, Any] | None:
    for low, high in WINDOWS:
        row = ideas.in_bank(
            connection, idea, "rating BETWEEN ? AND ?", [round(rating + low), round(rating + high)],
            rng=rng, skip=lambda row: board_of(row["fen"]) in seen,
        )
        if row is not None:
            return _of_bank(row)
    return None


def _of_bank(row: sqlite3.Row) -> dict[str, Any]:
    line = str(row["solution_moves"] or row["best_move"]).split()
    return {
        "source": "bank", "ref": str(row["id"]), "fen": row["fen"], "last_move": None,
        "line": " ".join(ideas.lesson_line(row["fen"], line)), "rating": row["rating"],
    }


def _from_set(
    idea: str, rating: float, seen: set[str], rng: random.Random | None
) -> dict[str, Any] | None:
    return _nearest(bundled().get(idea, []), rating, seen, rng)


def _nearest(
    entries: list[dict[str, Any]], rating: float, seen: set[str], rng: random.Random | None
) -> dict[str, Any] | None:
    left = [e for e in entries if board_of(e["fen"]) not in seen]
    if not left:
        return None
    left.sort(key=lambda e: abs(e["rating"] - (rating + AIM)))
    one = (rng or random).choice(left[:NEAREST])
    return {
        "source": "bundled", "ref": f"lichess:{one['id']}", "fen": one["fen"], "line": one["line"],
        "last_move": one["last"], "rating": one["rating"],
    }


def get(connection: sqlite3.Connection, user_id: int, followup_id: int) -> sqlite3.Row | None:
    return connection.execute(
        "SELECT * FROM idea_followups WHERE id = ? AND user_id = ?", (int(followup_id), int(user_id))
    ).fetchone()


def payload(row: sqlite3.Row) -> dict[str, Any]:
    """What the player sees before answering: no line, and no name for the idea."""

    return {
        "follow_up": int(row["id"]), "fen": row["fen"], "side_to_move": str(row["fen"]).split()[1],
        "against": bool(row["against"]), "last_move_uci": row["last_move"],
        "moves_to_find": (len(str(row["line"]).split()) + 1) // 2,
    }


def begin(connection: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    """The same position from its first move, for a page that lost its place."""

    with connection:
        connection.execute("UPDATE idea_followups SET step = 0 WHERE id = ?", (row["id"],))
    return payload(row)


def skill_of(row: sqlite3.Row) -> str:
    """The skill a new board asked for, a key of ``skills.SKILLS``."""

    return "allowed" if row["against"] else "found"


def answer(
    connection: sqlite3.Connection, user_id: int, row: sqlite3.Row, move_uci: str,
    analyzer: practice.AnalysisFn | None, *, skill: str | None = None, seconds: float | None = None,
) -> dict[str, Any]:
    """Play one move. ``ValueError`` when it is not legal, or the position is done.

    ``skill`` is what a session asked it for; it knows better than the board.
    """

    if row["solved"] is not None:
        raise ValueError("This position is already answered.")
    line = str(row["line"]).split()
    known = moves_known(str(row["fen"])) if row["source"] == "lesson" else None
    played = practice.play_line(
        str(row["fen"]), line, int(row["step"]), move_uci, analyzer,
        accepted=known["keeps"] if known else (), exact=known is not None,
    )
    if played["status"] == "continue":
        with connection:
            connection.execute(
                "UPDATE idea_followups SET step = ? WHERE id = ?", (played["step"], row["id"])
            )
        return played
    solved = played["status"] == "solved"
    with connection:
        connection.execute(
            "UPDATE idea_followups SET solved = ?, move = ?, answered_at = ? WHERE id = ?",
            (int(solved), move_uci, practice.now_text(), row["id"]),
        )
        note(
            connection, user_id, skill=skill or skill_of(row), source="session" if skill else "followup",
            fen=row["fen"], correct=solved, rating=row["rating"], seconds=seconds,
        )
    if not solved:
        practice.add_missed(
            connection, user_id, f"lesson:{board_of(row['fen'])}" if row["source"] == "lesson" else str(row["ref"]), str(row["fen"]), line,
            "A new position with the idea of one of your mistakes" if row["card_id"] else "A new position you missed",
            accepted=known["keeps"] if known else (),
        )
    idea = ideas.IDEAS.get(row["idea"])
    name = idea.name if idea else lessons.name_of(row["ref"]) if row["source"] == "lesson" else None
    return {**played, "idea": name, "queued": not solved}


__all__ = ["answer", "answer_card", "begin", "bundled", "for_skill", "get", "idea_of_card", "offer", "payload", "seen_boards"]
