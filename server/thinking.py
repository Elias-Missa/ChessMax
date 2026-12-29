"""Show your thinking: list the moves, play one, expect an answer, say how sure you are.

The games show which mistakes a player makes, not at which step they were made.
Here every step is asked for, on boards the player has not seen, and ``core/thinking.py``
names the one that broke. Over many boards the usual one can be named too, with a
level of certainty from ``server/evidence.py``.

All of it is judged from the bundled boards, so no engine is needed.
"""

from __future__ import annotations

import json
import random
import sqlite3
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import chess

from core import thinking as rules
from server import evidence, ideas, practice, puzzle_rating
from server.tries import board_of, note

BUNDLED = Path(__file__).resolve().parents[1] / "core" / "constants" / "thinking_positions.json"
KINDS = ("found", "allowed", "quiet")
#: Boards to choose between, nearest to the player's rating first.
NEAREST = 8
#: What the figures look at: habits change, so not further back than this.
RECENT = 150
#: Misses before a cause can be named at all. PLACEHOLDER.
ENOUGH = 12


@dataclass(frozen=True)
class Cause:
    name: str
    #: What to do about it in a game.
    rule: str


CAUSES = {
    rules.UNSEEN: Cause(
        "the right move was not on your list",
        "Before you compare moves, look once at every check, every capture and every threat.",
    ),
    rules.REPLY: Cause(
        "you did not expect the answer",
        "Before you play a move, find the best answer to it as if you sat on the other side.",
    ),
    rules.JUDGED: Cause(
        "you had the right move and chose another",
        "When two moves look good, play both one move further in your head before you choose.",
    ),
}


#: Said afterwards: what kind of board it was, and where it is from.
ABOUT = {
    "found": "There was a tactic on this board. It is from a Lichess puzzle.",
    "allowed": "A tempting move fails on this board. It is made from a Lichess puzzle.",
    "quiet": "There was nothing to win on this board, only a good quiet move. It is from a tournament game on Lichess.",
}


@lru_cache(maxsize=1)
def bundled() -> dict[str, dict[str, Any]]:
    return {b["id"]: b for b in json.loads(BUNDLED.read_text(encoding="utf-8"))["boards"]}


# --------------------------------------------------------------------------- #
# Asking                                                                       #
# --------------------------------------------------------------------------- #


def get(connection: sqlite3.Connection, user_id: int, board_id: int) -> sqlite3.Row | None:
    return connection.execute(
        "SELECT * FROM thinking WHERE id = ? AND user_id = ?", (int(board_id), int(user_id))
    ).fetchone()


def pick(
    connection: sqlite3.Connection, user: sqlite3.Row, *, seen: set[str] | None = None,
    rng: random.Random | None = None,
) -> sqlite3.Row | None:
    """The board shown and not answered yet, or a new one. ``None`` when all were seen."""

    rng, user_id = rng or random.Random(), int(user["id"])
    waiting = connection.execute(
        "SELECT * FROM thinking WHERE user_id = ? AND right IS NULL ORDER BY id LIMIT 1", (user_id,)
    ).fetchone()
    if waiting is not None:
        return waiting
    used = {row[0] for row in connection.execute("SELECT ref FROM thinking WHERE user_id = ?", (user_id,))}
    left = [b for b in bundled().values() if b["id"] not in used and board_of(b["fen"]) not in (seen or set())]
    if not left:
        return None
    # The kind by chance: whether there is something to find is part of the question.
    kind = rng.choice(sorted({b["kind"] for b in left}))
    some = [b for b in left if b["kind"] == kind]
    if kind != "quiet":
        rating = puzzle_rating.load(connection, user)[puzzle_rating.TACTICAL].rating
        some = sorted(some, key=lambda b: abs(b["rating"] - rating))[:NEAREST]
    one = rng.choice(some)
    with connection:
        made = connection.execute(
            "INSERT INTO thinking (user_id, ref, kind, fen) VALUES (?, ?, ?, ?) RETURNING *",
            (user_id, one["id"], one["kind"], one["fen"]),
        ).fetchone()
    return made


def asked(row: sqlite3.Row) -> dict[str, Any]:
    """The board. Nothing says whether there is a tactic on it."""

    return {
        "id": int(row["id"]), "fen": row["fen"], "last_uci": bundled()[row["ref"]]["last"],
        "side_to_move": str(row["fen"]).split()[1], "most": rules.MOST_LISTED,
    }


# --------------------------------------------------------------------------- #
# Answers                                                                      #
# --------------------------------------------------------------------------- #


def answer(
    connection: sqlite3.Connection, user_id: int, row: sqlite3.Row, *, listed: Sequence[str], chosen: str,
    reply: str | None, sure: str, seconds: float | None,
) -> dict[str, Any]:
    """Judge every step. ``ValueError`` when one is missing or not legal."""

    if row["right"] is not None:
        raise ValueError("This board is already answered.")
    if sure not in rules.SURE:
        raise ValueError("Say how sure you are.")
    board, one = chess.Board(row["fen"]), bundled()[row["ref"]]
    moves, listed = rules.read(one["moves"]), list(dict.fromkeys(listed))
    v = rules.verdict(row["fen"], moves, listed, chosen, reply)
    with connection:
        connection.execute(
            "UPDATE thinking SET listed = ?, chosen = ?, reply = ?, sure = ?, right = ?, on_list = ?, "
            "expected = ?, cause = ?, seconds = ?, answered_at = CURRENT_TIMESTAMP WHERE id = ?",
            (" ".join(listed), chosen, reply, sure, int(v.right), int(v.listed),
             None if v.expected is None else int(v.expected), v.cause, seconds, row["id"]),
        )
        note(
            connection, user_id, skill=row["kind"], source="thinking", fen=row["fen"], correct=v.right,
            rating=one["rating"], seconds=seconds,
        )
    if v.cause:
        practice.add_missed(
            connection, user_id, f"thinking:{row['ref']}", row["fen"], ideas.lesson_line(row["fen"], one["line"]),
            "A board where you showed your thinking", accepted=one["keeps"],
        )
    after = board.copy()
    after.push_uci(chosen)
    replies = moves[chosen].replies
    line, scratch = [], board.copy()
    for uci in one["line"]:
        line.append(scratch.san(chess.Move.from_uci(uci)))
        scratch.push_uci(uci)
    return {
        "right": v.right, "close": v.close, "on_list": v.listed, "expected": v.expected, "cause": v.cause, "sure": sure,
        "chosen_uci": chosen, "chosen_san": board.san(chess.Move.from_uci(chosen)), "loss": moves[chosen].loss,
        "best_uci": one["line"][0], "best_san": line[0], "line_uci": one["line"], "line_san": line,
        "reply_uci": replies[0] if replies else None,
        "reply_san": after.san(chess.Move.from_uci(replies[0])) if replies else None,
        "listed": [
            {"uci": uci, "san": board.san(chess.Move.from_uci(uci)), "loss": moves[uci].loss} for uci in listed
        ],
        "rule": CAUSES[v.cause].rule if v.cause else None, "about": ABOUT[row["kind"]],
        "summary": summary(connection, user_id),
    }


# --------------------------------------------------------------------------- #
# What usually breaks                                                          #
# --------------------------------------------------------------------------- #


def usual(causes: Sequence[str]) -> tuple[str | None, str]:
    """``(the most common cause, how sure that is)`` over the misses, one cause each."""

    count = Counter(causes)
    if len(causes) < ENOUGH:
        return None, evidence.EARLY
    order = sorted(rules.CAUSES, key=lambda c: -count[c])
    # Every pair is compared, or the lead of whichever comes out on top would look too sure.
    pairs = [(a, b) for i, a in enumerate(order) for b in order[i + 1:]]
    found = evidence.with_levels([
        evidence.jackknife([[(c == a) - (c == b)] for c in causes], lambda totals: totals[0]) or
        evidence.Estimate(0, 1, 1.0, len(causes))
        for a, b in pairs
    ])
    return order[0], found[0].level


def summary(connection: sqlite3.Connection, user_id: int) -> dict[str, Any]:
    rows = connection.execute(
        "SELECT right, on_list, expected, cause, sure FROM thinking "
        "WHERE user_id = ? AND right IS NOT NULL ORDER BY id DESC LIMIT ?", (user_id, RECENT),
    ).fetchall()
    causes = [r["cause"] for r in rows if r["cause"]]
    cause, level = usual(causes)
    judged = [r for r in rows if r["expected"] is not None]
    return {
        "asked": len(rows), "right": sum(r["right"] for r in rows),
        "close": sum(not r["right"] and not r["cause"] for r in rows),
        "causes": [{"key": k, "name": c.name, "times": causes.count(k)} for k, c in CAUSES.items()],
        "usual": None if cause is None or level == evidence.EARLY else {
            "key": cause, "name": CAUSES[cause].name, "rule": CAUSES[cause].rule, "level": level,
        },
        "expected": {"asked": len(judged), "right": sum(r["expected"] for r in judged)},
        "sure": {
            key: {"asked": len(some), "right": sum(r["right"] for r in some)}
            for key in rules.SURE for some in [[r for r in rows if r["sure"] == key]]
        },
    }


def habit(connection: sqlite3.Connection, user_id: int) -> str | None:
    """The cause a session may act on: only one that is clear."""

    found = summary(connection, user_id)["usual"]
    return found["key"] if found and found["level"] == evidence.CLEAR else None


__all__ = ["CAUSES", "KINDS", "answer", "asked", "bundled", "get", "habit", "pick", "summary", "usual"]
