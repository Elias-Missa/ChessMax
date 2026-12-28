"""Which ideas the puzzle feed should show more often: the ones this player misses.

Two things are read. How often an idea was missed or allowed in the player's own
games, or missed in a puzzle, and how often puzzles with it are missed on the
first try. An idea that goes wrong in games but is always solved in the feed is
asked less, and old mistakes fade, so the mix follows the player.

The rest of the feed stays random on purpose. Always knowing that a fork is there
is not how a game asks, and an idea nobody has tested yet would never come up.
"""

from __future__ import annotations

import random
import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timezone
from functools import lru_cache

from server import ideas

#: At most this part of the tactical puzzles is chosen by idea. PLACEHOLDER.
MOST = 0.5
#: With this many misses (faded ones count for less) it is half of ``MOST``. A
#: player with two known mistakes should not get the same two ideas all day.
#: PLACEHOLDER.
ENOUGH = 10
#: Days until a miss counts half. PLACEHOLDER.
HALF_LIFE = 60
#: First tries read for the success rate, newest first.
ANSWERS = 200


@dataclass(frozen=True)
class Focus:
    #: Part of the tactical puzzles to choose by idea, 0 to ``MOST``.
    share: float
    #: Key of ``ideas.IDEAS`` -> how much of that part it gets. Adds up to 1.
    weights: dict[str, float]

    def roll(self, rng: random.Random) -> str | None:
        """An idea to look for now, or ``None`` for a random puzzle."""

        if not self.weights or rng.random() >= self.share:
            return None
        left = rng.random()
        for idea, weight in self.weights.items():
            left -= weight
            if left < 0:
                return idea
        return next(iter(self.weights))


@lru_cache(maxsize=8192)
def _idea(fen: str, line: str) -> str | None:
    """Reading a line takes a millisecond, and the same puzzles are read each time."""

    return ideas.idea_of(fen, line.split())


def idea_of_puzzle(position: sqlite3.Row) -> str | None:
    """The idea of a tactical puzzle; ``None`` for a quiet position or an unnamed one."""

    if position["classification"] != "tactical" or not position["solution_moves"]:
        return None
    return _idea(position["fen"], position["solution_moves"])


def of(connection: sqlite3.Connection, user_id: int, *, today: date | None = None) -> Focus:
    today = today or datetime.now(timezone.utc).date()
    missed: dict[str, float] = defaultdict(float)
    tries: dict[str, list[int]] = defaultdict(lambda: [0, 0])

    def fades(day: str) -> float:
        try:
            age = (today - date.fromisoformat(str(day)[:10])).days
        except ValueError:
            age = HALF_LIFE  # A game with no known date.
        return 0.5 ** (max(age, 0) / HALF_LIFE)

    ideas.name_stored(connection, user_id)
    for idea, day in connection.execute(
        "SELECT idea, COALESCE(game_date, created_at) FROM mistake_puzzles "
        "WHERE user_id = ? AND idea IS NOT NULL AND idea != ''", (user_id,),
    ):
        missed[idea] += fades(day)
    for idea, solved, day in _answers(connection, user_id):
        tries[idea][0] += 1
        if not solved:
            tries[idea][1] += 1
            missed[idea] += fades(day)

    # One miss and one hit are added, so a single answer does not decide.
    need = {
        idea: amount * (tries[idea][1] + 1) / (tries[idea][0] + 2)
        for idea, amount in missed.items() if idea in ideas.IDEAS
    }
    total = sum(need.values())
    if not total:
        return Focus(0.0, {})
    known = sum(missed.values())
    ordered = sorted(need.items(), key=lambda item: (-item[1], item[0]))
    return Focus(MOST * known / (known + ENOUGH), {idea: n / total for idea, n in ordered})


def _answers(connection: sqlite3.Connection, user_id: int) -> list[tuple[str, bool, str]]:
    """First tries where the player was not told what to look for, or was only told
    it is the idea of a mistake they had just remembered."""

    out = []
    for row in connection.execute(
        "SELECT p.fen, p.solution_moves, a.solved, a.grade, a.timestamp FROM attempts a "
        "JOIN positions p ON p.id = a.position_id WHERE a.user_id = ? AND a.rated = 1 "
        "AND p.classification = 'tactical' AND p.solution_moves IS NOT NULL "
        "ORDER BY a.id DESC LIMIT ?", (user_id, ANSWERS),
    ):
        idea = _idea(row["fen"], row["solution_moves"])
        if idea and row["solved"] is not None:
            out.append((idea, bool(row["solved"]), row["timestamp"]))
    out.extend((r[0], bool(r[1]), r[2]) for r in connection.execute(
        "SELECT idea, solved, answered_at FROM idea_followups WHERE user_id = ? "
        "AND solved IS NOT NULL ORDER BY id DESC LIMIT ?", (user_id, ANSWERS),
    ))
    return out


def in_games(connection: sqlite3.Connection, user_id: int, idea: str) -> int:
    """How many mistakes from the player's games have this idea."""

    return int(connection.execute(
        "SELECT COUNT(*) FROM mistake_puzzles WHERE user_id = ? AND idea = ?", (user_id, idea)
    ).fetchone()[0])


__all__ = ["Focus", "idea_of_puzzle", "in_games", "of"]
