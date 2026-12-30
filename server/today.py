"""Today's session: one queue that says what comes next, until the time is up.

What it asks, in this order:

* **The last game.** Its costliest moments, replayed on the board
  (``server/debrief.py``), when there is a game to look back on.
* **The focus** (``server/chooser.py``), for half of the time: the player's own
  positions of that skill, and new boards that ask for the same.
* **Everything else, mixed.** Cards of other skills that are due, the ones closest
  to being forgotten first, and now and then a new board. Mixed on purpose:
  telling one kind of problem from another is part of the skill. The new ones are
  twins (``server/twins.py``) and boards where the player shows their thinking
  (``server/thinking.py``) as well as positions to solve.

Half is kept by the clock, not by counting positions. Whenever the focus has had
less than half of the time so far, it is asked next.

The time is a target, never a cap. The question on the board is finished, the day
counts, and the player may go on.
"""

from __future__ import annotations

import logging
import random
import sqlite3
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone
from typing import Any

from server import chooser, debrief, followups, ideas, lessons, practice, rules, thinking, threats, twins

logger = logging.getLogger("server.today")

AnalysisFn = Callable[..., Any]

LOOK, FOCUS, MIXED = "look", "focus", "mixed"
CARD, NEW, LESSON, TWIN, THINK = "card", "new", "lesson", "twin", "think"
#: These have a page of their own, and are closed by going on from it.
ELSEWHERE = (LOOK, LESSON, TWIN, THINK)
#: Boards the player has never seen.
FRESH = (NEW, TWIN, THINK)

#: What a new player can choose, in minutes a day.
LENGTHS = (10, 15, 25, 45)
#: A session shorter than this has a lesson every other day only. PLACEHOLDER.
SHORT = 15
#: "Go on" adds this much.
MORE_MINUTES = 5
#: The most one question may add to the clock, and one look back on a game. The page
#: counts only while it is on screen; this is for a page left open. PLACEHOLDER.
MOST_SECONDS = 180
MOST_LOOK_SECONDS = 900
#: Every third mixed question is a board never seen. PLACEHOLDER: enough of them to
#: measure with, and most of the time for what is due.
MIXED_NEW_EVERY = 3
#: What the new boards of the mixed part are, in turn, and how often there is one, by
#: the step where the player's thinking usually breaks (``thinking.habit``). A move not
#: seen is trained by listing moves, a wrong judgement by proving it. PLACEHOLDER.
TURNS: dict[str | None, tuple[int, tuple[str, ...]]] = {
    None: (MIXED_NEW_EVERY, (THINK, TWIN, THINK, NEW)),
    "unseen": (2, (THINK, THINK, TWIN, NEW)),
    "reply": (2, (TWIN, THINK, TWIN, NEW)),
    "judged": (2, (TWIN, THINK, TWIN, NEW)),
}


# --------------------------------------------------------------------------- #
# The day                                                                      #
# --------------------------------------------------------------------------- #


def of_day(connection: sqlite3.Connection, user_id: int, day: str) -> sqlite3.Row | None:
    return connection.execute(
        "SELECT * FROM daily_sessions WHERE user_id = ? AND day = ?", (user_id, day)
    ).fetchone()


def open_day(
    connection: sqlite3.Connection, user: sqlite3.Row, day: str, focus: str
) -> sqlite3.Row:
    """Today's session, made or resumed. A new focus counts at once."""

    user_id = int(user["id"])
    with connection:
        # Two pages opened at once may both get here; only one of them makes the day.
        connection.execute(
            "INSERT OR IGNORE INTO daily_sessions (user_id, day, phases_total) VALUES (?, ?, 1)",
            (user_id, day),
        )
        connection.execute(
            "UPDATE daily_sessions SET minutes = COALESCE(minutes, ?), focus = ?, "
            "started_at = COALESCE(started_at, CURRENT_TIMESTAMP) WHERE user_id = ? AND day = ?",
            (practice.minutes_a_day(user), focus, user_id, day),
        )
    row = of_day(connection, user_id, day)
    assert row is not None
    return row


def set_minutes(connection: sqlite3.Connection, user_id: int, day: str, minutes: int) -> None:
    """A new length counts from today, unless today is already done."""

    with connection:
        connection.execute(
            "UPDATE daily_sessions SET minutes = ? "
            "WHERE user_id = ? AND day = ? AND minutes IS NOT NULL AND completed_at IS NULL",
            (minutes, user_id, day),
        )


def more(connection: sqlite3.Connection, session: sqlite3.Row) -> None:
    """Time for a little more, counted from what was done."""

    spent = clock(connection, session)["seconds"]
    with connection:
        connection.execute(
            "UPDATE daily_sessions SET minutes = ? WHERE id = ?",
            (max(int(session["minutes"]), spent // 60) + MORE_MINUTES, session["id"]),
        )


def clock(connection: sqlite3.Connection, session: sqlite3.Row) -> dict[str, int]:
    """Seconds in all and on the focus, and how many questions were answered."""

    row = connection.execute(
        "SELECT COALESCE(SUM(seconds), 0), COALESCE(SUM(CASE WHEN part = 'focus' THEN seconds END), 0), "
        "SUM(correct IS NOT NULL), COALESCE(SUM(correct), 0), "
        "SUM(kind IN ('new', 'twin', 'think') AND correct IS NOT NULL), "
        "COALESCE(SUM(CASE WHEN kind IN ('new', 'twin', 'think') THEN correct END), 0) "
        "FROM session_items WHERE session_id = ?", (session["id"],),
    ).fetchone()
    keys = ("seconds", "focus_seconds", "answered", "right", "new_answered", "new_right")
    return {k: int(v or 0) for k, v in zip(keys, row, strict=True)}


def state(connection: sqlite3.Connection, session: sqlite3.Row | None) -> dict[str, Any] | None:
    if session is None or session["minutes"] is None:
        return None
    return {
        "day": session["day"], "minutes": int(session["minutes"]),
        "complete": session["completed_at"] is not None, **clock(connection, session),
    }


# --------------------------------------------------------------------------- #
# What to ask next                                                             #
# --------------------------------------------------------------------------- #


def _items(connection: sqlite3.Connection, session: sqlite3.Row) -> list[sqlite3.Row]:
    return connection.execute(
        "SELECT * FROM session_items WHERE session_id = ? ORDER BY id", (session["id"],)
    ).fetchall()


def item(connection: sqlite3.Connection, user_id: int, item_id: int) -> sqlite3.Row | None:
    return connection.execute(
        "SELECT * FROM session_items WHERE id = ? AND user_id = ?", (int(item_id), user_id)
    ).fetchone()


def look_back(connection: sqlite3.Connection, user_id: int) -> dict[str, Any] | None:
    """The game to look back on: for somebody who has never practised here the last
    one they lost, however old it is, and after that the latest one waiting."""

    new = not connection.execute(
        "SELECT 1 FROM session_items WHERE user_id = ? LIMIT 1", (user_id,)
    ).fetchone()
    lost = debrief.last_lost(connection, user_id) if new else None
    return lost or next(iter(debrief.waiting(connection, user_id, 1)), None)


def lesson_today(connection: sqlite3.Connection, session: sqlite3.Row, focus: str) -> str | None:
    """The lesson of this session, for its focus: one a day, and in a short session every other
    day, or nothing would be left for the player's own positions."""

    last = connection.execute(
        "SELECT s.day, i.session_id FROM session_items i JOIN daily_sessions s ON s.id = i.session_id "
        "WHERE i.user_id = ? AND i.kind = ? ORDER BY i.id DESC LIMIT 1", (session["user_id"], LESSON),
    ).fetchone()
    if last is not None:
        away = (date.fromisoformat(session["day"]) - date.fromisoformat(last["day"])).days
        if away < (2 if int(session["minutes"]) < SHORT else 1):
            return None
    return lessons.next_key(connection, int(session["user_id"]), focus)


def add_look(connection: sqlite3.Connection, session: sqlite3.Row, game_id: str) -> None:
    """Look back on this game next."""

    _add(connection, session, LOOK, LOOK, game_id, None)


def _add(
    connection: sqlite3.Connection, session: sqlite3.Row, part: str, kind: str, ref: Any, skill: str | None
) -> sqlite3.Row:
    with connection:
        made = connection.execute(
            "INSERT INTO session_items (session_id, user_id, part, kind, ref, skill) "
            "VALUES (?, ?, ?, ?, ?, ?) RETURNING *",
            (session["id"], session["user_id"], part, kind, str(ref), skill),
        ).fetchone()
    return made


def _waiting_cards(connection: sqlite3.Connection, user_id: int, looked: list[str]) -> list[dict[str, Any]]:
    """Cards to ask today, each with its skill: due ones first, then new ones.

    New ones come in the order of what there is to gain: the widest gap between
    players of this rating and the next, then the costliest. Positions of a game
    just looked back on wait for another day, because nothing is forgotten yet.
    """

    now = practice.now_text()
    out = []
    for row in connection.execute(
        "SELECT c.*, m.tactic, m.eval_best_cp, m.eval_played_cp, m.reach_now, m.reach_next, "
        "m.game_id, p.classification FROM practice_cards c "
        "LEFT JOIN mistake_puzzles m ON c.kind = 'mistake' AND c.ref = CAST(m.id AS TEXT) "
        "LEFT JOIN positions p ON c.kind = 'puzzle' AND c.ref = CAST(p.id AS TEXT) "
        "WHERE c.user_id = ? AND c.retired = 0 AND c.muted = 0 AND c.due_at <= ?", (user_id, now),
    ):
        new = row["last_at"] is None
        if new and any(_of_game(row, game) for game in looked):
            continue
        known = row["kind"] == practice.MISTAKE and row["eval_best_cp"] is not None
        gap = None if row["reach_now"] is None else row["reach_next"] - row["reach_now"]
        lost = chooser.lost_by(row) if known else 0.0
        order = (1, gap is None, -(gap or 0.0), -lost, -row["id"]) if new else (0, row["due_at"], row["id"])
        out.append({"id": row["id"], "skill": _skill(row), "new": new, "order": order})
    out.sort(key=lambda c: c["order"])
    return out


def _of_game(row: sqlite3.Row, game: str) -> bool:
    if row["kind"] == practice.REVIEW:
        return str(row["ref"]).startswith(f"debrief:{game}:")
    # A scan stores the site's own id, a report the full one.
    return bool(row["game_id"]) and str(row["game_id"]).split(":")[-1] == game.split(":")[-1]


def _skill(row: sqlite3.Row) -> str:
    if row["kind"] == practice.REPERTOIRE:
        return "opening"
    if row["kind"] == practice.MISTAKE:
        return chooser.of_tactic(row["tactic"], row["fen"])
    if row["kind"] == practice.PUZZLE:
        if row["classification"] is not None:
            return "quiet" if row["classification"] == "quiet" else "found"
    named = ideas.idea_of(row["fen"], str(row["line"]).split())
    return "found" if named else chooser.of_board(row["fen"])


def _choose(
    connection: sqlite3.Connection, user: sqlite3.Row, session: sqlite3.Row, focus: str,
    analyzer: AnalysisFn | None, *, quiet: bool, rng: random.Random,
) -> sqlite3.Row | None:
    user_id, before = int(user["id"]), _items(connection, session)
    if not any(i["kind"] == LOOK for i in before):
        game = look_back(connection, user_id)
        if game is not None:
            return _add(connection, session, LOOK, LOOK, game["game_id"], None)

    if key := lesson_today(connection, session, focus):
        return _add(connection, session, FOCUS, LESSON, key, focus)

    cards = _waiting_cards(connection, user_id, [i["ref"] for i in before if i["kind"] == LOOK])
    left = practice.new_left(connection, user_id)
    done = clock(connection, session)

    def card(some: list[dict[str, Any]], part: str) -> sqlite3.Row | None:
        if not some:
            return None
        return _add(connection, session, part, CARD, some[0]["id"], some[0]["skill"])

    def board(skills: list[str], part: str, idea: str | None = None) -> sqlite3.Row | None:
        for skill in skills:
            row = followups.for_skill(connection, user, skill, quiet=quiet, idea=idea, rng=rng)
            if row is not None:
                return _add(connection, session, part, NEW, row["id"], skill)
        return None

    # Put off with "Not now": it keeps for another day.
    def put_off(kind: str, row: sqlite3.Row | None) -> bool:
        return row is not None and any((i["kind"], i["ref"]) == (kind, str(row["id"])) for i in before)

    def twin(part: str) -> sqlite3.Row | None:
        row = twins.pick(
            connection, user, analyzer if quiet else None, fresh=True, rng=rng,
            seen=followups.seen_boards(connection, user_id),
        )
        if row is None or put_off(TWIN, row):
            return None
        return _add(connection, session, part, TWIN, row["id"], "found" if row["side"] == twins.WORKS else "allowed")

    def think(part: str) -> sqlite3.Row | None:
        row = thinking.pick(connection, user, seen=followups.seen_boards(connection, user_id), rng=rng)
        if row is None or put_off(THINK, row):
            return None
        return _add(connection, session, part, THINK, row["id"], row["kind"])

    every, turns = TURNS[thinking.habit(connection, user_id)]

    def fresh_board(skills: list[str]) -> sqlite3.Row | None:
        kind = turns[_asked(connection, user_id, MIXED, FRESH) % len(turns)]
        made = twin(MIXED) if kind == TWIN else think(MIXED) if kind == THINK else None
        return made or board(skills, MIXED)

    def of_focus() -> sqlite3.Row | None:
        mine = [i for i in before if i["part"] == FOCUS]
        own = [c for c in cards if c["skill"] == focus and (left or not c["new"])]
        # The player's own position, then the same on a board they have not seen.
        if mine and mine[-1]["kind"] == CARD:
            return board([focus], FOCUS, _idea(connection, user_id, mine[-1])) or card(own, FOCUS)
        # Without one, every other tactic is a twin: seeing that a move fails belongs to both skills.
        if not own and focus in ("found", "allowed") and mine and mine[-1]["kind"] == NEW:
            return twin(FOCUS) or board([focus], FOCUS)
        return card(own, FOCUS) or board([focus], FOCUS)

    def mixed() -> sqlite3.Row | None:
        others = [k for k in chooser.AREAS if k != focus]
        due = [c for c in cards if c["skill"] != focus and not c["new"]]
        # Two of a kind in a row would tell the player what to look for.
        due.sort(key=lambda c: bool(before) and c["skill"] == before[-1]["skill"])
        # One new card of another skill a day; the rest of the limit is the focus's.
        fresh = [c for c in cards if c["skill"] != focus and c["new"]]
        if left < 2 and any(c["skill"] == focus and c["new"] for c in cards):
            fresh = []
        rng.shuffle(others)
        if _asked(connection, user_id, MIXED) % every == every - 1:
            return fresh_board(others) or card(due, MIXED)
        return card(due, MIXED) or (card(fresh, MIXED) if left else None) or fresh_board(others)

    if done["focus_seconds"] * 2 <= done["seconds"]:
        return of_focus() or mixed()
    return mixed() or of_focus()


def _asked(connection: sqlite3.Connection, user_id: int, part: str, kinds: tuple[str, ...] = (CARD, *FRESH)) -> int:
    """Questions of one part so far, of all days: a short session never gets to every kind."""

    return int(connection.execute(
        f"SELECT COUNT(*) FROM session_items WHERE user_id = ? AND part = ? AND kind IN ({', '.join('?' * len(kinds))})",
        (user_id, part, *kinds),
    ).fetchone()[0])


def _idea(connection: sqlite3.Connection, user_id: int, asked: sqlite3.Row) -> str | None:
    card = practice.get_card(connection, user_id, int(asked["ref"]))
    return None if card is None else followups.idea_of_card(connection, card)[0]


def _shown(
    connection: sqlite3.Connection, user_id: int, one: sqlite3.Row, analyzer: AnalysisFn | None
) -> dict[str, Any] | None:
    """What the page needs to ask it, or ``None`` when it is gone."""

    if one["kind"] == LOOK:
        done = connection.execute(
            "SELECT 1 FROM debriefs WHERE user_id = ? AND game_id = ? AND finished_at IS NOT NULL",
            (user_id, one["ref"]),
        ).fetchone()
        return None if done else {"kind": LOOK, "game_id": one["ref"]}
    if one["kind"] == LESSON:
        return {"kind": LESSON, "lesson": one["ref"]}
    if one["kind"] in (TWIN, THINK):
        some = twins if one["kind"] == TWIN else thinking
        gone = some.get(connection, user_id, int(one["ref"])) is None or outcome(connection, one) is not None
        return None if gone else {"kind": one["kind"], "ref": int(one["ref"])}
    if one["kind"] == NEW:
        row = followups.get(connection, user_id, int(one["ref"]))
        if row is None or row["solved"] is not None:
            return None
        # How many moves to find would say that there is a tactic.
        return {"kind": NEW, **followups.begin(connection, row), "moves_to_find": None}
    card = practice.get_card(connection, user_id, int(one["ref"]))
    if card is None or card["muted"] or card["retired"]:
        return None
    # "kind" of a card is what it came from.
    return {**practice.begin(connection, card, analyzer), "from": card["kind"], "kind": CARD}


def next_item(
    connection: sqlite3.Connection, user: sqlite3.Row, session: sqlite3.Row,
    analyzer: AnalysisFn | None, *, quiet: bool = True, rng: random.Random | None = None,
) -> dict[str, Any] | None:
    """The question on the board, or the next one. ``None`` when today is done."""

    user_id = int(user["id"])
    if analyzer is not None:
        threats.sort_some(connection, user_id, analyzer)
    # Something may have gone since it was chosen: a card removed in another tab.
    for _ in range(20):
        one = connection.execute(
            "SELECT * FROM session_items WHERE session_id = ? AND done_at IS NULL ORDER BY id LIMIT 1",
            (session["id"],),
        ).fetchone()
        if one is None:
            if clock(connection, session)["seconds"] >= 60 * int(session["minutes"]):
                break
            one = _choose(
                connection, user, session, str(session["focus"]), analyzer, quiet=quiet, rng=rng or random.Random()
            )
            if one is None:
                break
        shown = _shown(connection, user_id, one, analyzer)
        if shown is not None:
            return {"item": int(one["id"]), "part": one["part"], **shown}
        finish(connection, one, seconds=0, correct=None)
    _complete(connection, session)
    return None


# --------------------------------------------------------------------------- #
# Answers                                                                      #
# --------------------------------------------------------------------------- #


def answer(
    connection: sqlite3.Connection, user_id: int, one: sqlite3.Row, move: str, seconds: float,
    analyzer: AnalysisFn | None,
) -> dict[str, Any]:
    """Play one move. ``ValueError`` when it is not legal, or already answered."""

    if one["done_at"] is not None or one["kind"] in ELSEWHERE:
        raise ValueError("This question is already answered.")
    if one["kind"] == NEW:
        row = followups.get(connection, user_id, int(one["ref"]))
        if row is None:
            raise ValueError("This position is gone.")
        result = followups.answer(
            connection, user_id, row, move, analyzer, skill=one["skill"], seconds=seconds
        )
    else:
        card = practice.get_card(connection, user_id, int(one["ref"]))
        if card is None:
            raise ValueError("This position is gone.")
        result = followups.answer_card(connection, user_id, card, move, analyzer)
    if result["status"] != "continue":
        finish(connection, one, seconds=seconds, correct=result["status"] == "solved")
    return result


def outcome(connection: sqlite3.Connection, one: sqlite3.Row) -> bool | None:
    """How a board with a page of its own was answered. ``None`` while it was not."""

    if one["kind"] == TWIN:
        since = connection.execute(
            "SELECT 1 FROM twin_answers WHERE twin_id = ? AND answered_at >= ?", (int(one["ref"]), one["created_at"])
        ).fetchone()
        return twins.result(connection, int(one["ref"])) if since else None
    if one["kind"] == THINK:
        row = thinking.get(connection, int(one["user_id"]), int(one["ref"]))
        return None if row is None or row["right"] is None else bool(row["right"])
    return None


def skip(connection: sqlite3.Connection, user_id: int, one: sqlite3.Row, seconds: float) -> None:
    if one["done_at"] is None:
        if one["kind"] == CARD:
            practice.skip(connection, user_id, int(one["ref"]))
        finish(connection, one, seconds=seconds, correct=None)


def finish(
    connection: sqlite3.Connection, one: sqlite3.Row, *, seconds: float, correct: bool | None
) -> None:
    """Close a question and add its time to the day. Harmless when done twice."""

    spent = _spent(one, seconds)
    with connection:
        closed = connection.execute(
            "UPDATE session_items SET seconds = ?, correct = ?, done_at = CURRENT_TIMESTAMP "
            "WHERE id = ? AND done_at IS NULL",
            (spent, None if correct is None else int(correct), one["id"]),
        ).rowcount
        if closed:
            connection.execute(
                "UPDATE daily_sessions SET seconds_total = seconds_total + ? WHERE id = ?",
                (spent, one["session_id"]),
            )
    _check_time(connection, one)


def _spent(one: sqlite3.Row, seconds: float) -> int:
    return max(0, min(MOST_LOOK_SECONDS if one["kind"] in (LOOK, LESSON) else MOST_SECONDS, round(seconds)))


def add_time(connection: sqlite3.Connection, one: sqlite3.Row, seconds: float) -> None:
    """Reading what was wrong is practice too, and belongs to the same question."""

    more_time = _spent(one, seconds + one["seconds"]) - one["seconds"]
    if one["done_at"] is None or more_time <= 0:
        return
    with connection:
        connection.execute(
            "UPDATE session_items SET seconds = seconds + ? WHERE id = ?", (more_time, one["id"])
        )
        connection.execute(
            "UPDATE daily_sessions SET seconds_total = seconds_total + ? WHERE id = ?",
            (more_time, one["session_id"]),
        )
    _check_time(connection, one)


def _check_time(connection: sqlite3.Connection, one: sqlite3.Row) -> None:
    session = connection.execute(
        "SELECT * FROM daily_sessions WHERE id = ?", (one["session_id"],)
    ).fetchone()
    if clock(connection, session)["seconds"] >= 60 * int(session["minutes"]):
        _complete(connection, session)


def _complete(connection: sqlite3.Connection, session: sqlite3.Row) -> None:
    """The day counts, unless nothing at all was answered in it."""

    if connection.execute(
        "SELECT 1 FROM session_items WHERE session_id = ? "
        "AND (correct IS NOT NULL OR kind IN ('look', 'lesson') AND seconds > 0) LIMIT 1", (session["id"],),
    ).fetchone():
        with connection:
            connection.execute(
                "UPDATE daily_sessions SET completed_at = COALESCE(completed_at, CURRENT_TIMESTAMP), "
                "phases_done = phases_total WHERE id = ?", (session["id"],),
            )


def ending(connection: sqlite3.Connection, session: sqlite3.Row) -> dict[str, Any]:
    """What was done, and the one thing to take into the next game.

    The rule that is being counted (``server/rules.py``), if there are games enough for
    one. Otherwise what the player said about their last game comes first.
    """

    kept = rules.text(connection, int(session["user_id"]))
    if kept:
        return {**(state(connection, session) or {}), "rule": kept, "because": None, "thinking": None}
    user_id, rule, said = int(session["user_id"]), chooser.AREAS[session["focus"]].rule, None
    usual = thinking.habit(connection, user_id)
    if usual:
        rule = thinking.CAUSES[usual].rule
    for one in _items(connection, session):
        if one["kind"] == LOOK:
            advice = debrief.ending(connection, user_id, one["ref"])["advice"]
            if advice:
                rule, said = advice["habit"], debrief.REASONS[advice["reason"]]
    return {
        **(state(connection, session) or {}), "rule": rule, "because": said,
        "thinking": thinking.CAUSES[usual].name if usual and not said else None,
    }


def since(connection: sqlite3.Connection, user_id: int, days: int = 14) -> dict[str, int]:
    """How the time of the last days was spent."""

    row = connection.execute(
        "SELECT COALESCE(SUM(i.seconds), 0), COALESCE(SUM(CASE WHEN i.part = 'focus' THEN i.seconds END), 0) "
        "FROM session_items i WHERE i.user_id = ? AND i.done_at >= ?",
        (user_id, (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")),
    ).fetchone()
    return {"days": days, "seconds": int(row[0]), "focus_seconds": int(row[1])}


__all__ = [
    "LENGTHS", "add_look", "add_time", "answer", "clock", "ending", "finish", "item", "look_back", "more",
    "next_item", "of_day", "outcome",
    "open_day", "set_minutes", "since", "skip", "state",
]
