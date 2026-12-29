"""Twin positions: the same tempting move, right on one board and wrong on the other.

The player sees one of the two, says whether the move works, and proves it. Then
both boards are shown, because the difference between them is the lesson.

Pairs come from the player's own games when an engine is there to judge them, and
from a bundled set (``core/constants/twin_positions.json``). ``core/twins.py`` has
the rules for what makes a pair.
"""

from __future__ import annotations

import json
import logging
import random
import sqlite3
import time
from collections.abc import Callable, Sequence
from functools import lru_cache
from pathlib import Path
from typing import Any

import chess

from core import twins as rules
from core.coach import does
from core.evaluation import win_prob_cp
from core.grading import GOOD_MAX
from server import evidence, practice, puzzle_rating, threats
from server.tries import board_of, note

logger = logging.getLogger("server.twins")

AnalysisFn = Callable[..., Any]

BUNDLED = Path(__file__).resolve().parents[1] / "core" / "constants" / "twin_positions.json"
WORKS, FAILS = "works", "fails"
#: How deep the player's own games are looked at, how many tactics of one game are
#: tried, and how long all of it may take while the player waits.
DEPTH, FROM_A_GAME, SECONDS = 12, 3, 3.0
#: Around the player's puzzle rating: bundled ones to choose between, nearest first.
NEAREST = 8
#: A missed one comes back after a day, in one question out of this many.
AGAIN_EVERY = 3
#: The player's figures: the last ones, and how many first tries make a "before".
RECENT, STRETCH = 40, 30


@lru_cache(maxsize=1)
def bundled() -> list[dict[str, Any]]:
    return json.loads(BUNDLED.read_text(encoding="utf-8"))["pairs"]


# --------------------------------------------------------------------------- #
# Pairs                                                                        #
# --------------------------------------------------------------------------- #


def _keep(connection: sqlite3.Connection, user_id: int, ref: str, pair: dict[str, Any], **of_game: Any) -> int:
    """Store a pair. ``pair`` has the bundled shape."""

    boards = {side: rules.after(pair["before"], pair[side]).fen() for side in (WORKS, FAILS)}
    with connection:
        connection.execute(
            "INSERT OR IGNORE INTO twins (user_id, ref, game_id, ply, mine, rating, before_fen, move, "
            "works_last, works_fen, works_line, fails_last, fails_fen, fails_line, replies) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (user_id, ref, of_game.get("game_id"), of_game.get("ply"), of_game.get("mine"), pair.get("rating"),
             pair["before"], pair["move"], pair[WORKS], boards[WORKS], pair["works_line"],
             pair[FAILS], boards[FAILS], pair["fails_line"], pair["replies"]),
        )
    return int(connection.execute(
        "SELECT id FROM twins WHERE user_id = ? AND ref = ?", (user_id, ref)
    ).fetchone()[0])


def candidates(rows: Sequence[sqlite3.Row]) -> list[dict[str, Any]]:
    """Tactics of a reviewed game with the sensible moves the other side had before them."""

    details = [json.loads(r["detail"]) if r["detail"] else {} for r in rows]
    out = []
    for row, before, detail in zip(rows[1:], details, details[1:]):
        top, earlier = detail.get("top_lines") or [], before.get("top_lines") or []
        if row["is_book"] or not top or not earlier or not before.get("move_uci") or not before.get("fen_before"):
            continue
        line = threats.line_uci(detail.get("fen_before"), top[0])
        chances = [win_prob_cp(x["eval_cp"]) if x.get("eval_cp") is not None else None for x in earlier]
        others = [
            str(x["uci"]) for x, chance in zip(earlier, chances)
            if x.get("uci") and chance is not None and chances[0] is not None
            and 100 * (chances[0] - chance) <= GOOD_MAX and x["uci"] != before["move_uci"]
        ]
        if line and others and rules.wins(
            chess.Board(detail["fen_before"]), line, threats.taken(before["fen_before"], before["move_uci"])
        ):
            out.append({
                "ply": int(row["ply"]), "mine": int(bool(row["is_user_move"])), "before": before["fen_before"],
                "last": before["move_uci"], "line": line, "others": others,
            })
    return out


def _searcher(analyzer: AnalysisFn) -> rules.Search:
    def search(fen: str, lines: int) -> list[tuple[str, float, list[str]]]:
        top = analyzer(fen, depth=DEPTH, multipv=lines).get("top_moves") or []
        return [(str(m["move"]), win_prob_cp(m["eval"]), [str(u) for u in m.get("pv") or [m["move"]]]) for m in top]

    return search


def from_games(
    connection: sqlite3.Connection, user_id: int, analyzer: AnalysisFn, rng: random.Random
) -> int | None:
    """Look through the newest reviewed games not read yet, until one gives a pair."""

    began, search = time.monotonic(), _searcher(analyzer)
    while time.monotonic() - began < SECONDS:
        review = connection.execute(
            "SELECT r.review_id, r.game_id FROM best_reviews r JOIN games g ON g.game_id = r.game_id "
            "WHERE r.user_id = ? AND r.status = 'complete' AND NOT EXISTS ("
            "  SELECT 1 FROM twin_games t WHERE t.user_id = r.user_id AND t.game_id = r.game_id) "
            "ORDER BY g.played_at DESC LIMIT 1", (user_id,),
        ).fetchone()
        if review is None:
            return None
        rows = connection.execute(
            "SELECT ply, is_user_move, is_book, detail FROM review_moves WHERE review_id = ? ORDER BY ply",
            (review["review_id"],),
        ).fetchall()
        made = None
        try:
            some = candidates(rows)
            for one in rng.sample(some, min(FROM_A_GAME, len(some))):
                twin = rules.twin_of(one["before"], one["last"], one["line"], one["others"], search)
                if twin is not None:
                    made = _keep(connection, user_id, f"{review['game_id']}:{one['ply']}", {
                        "before": twin.before, "move": twin.move, WORKS: twin.works, FAILS: twin.fails,
                        "works_line": " ".join(twin.works_line), "fails_line": " ".join(twin.fails_line),
                        "replies": " ".join(twin.replies),
                    }, game_id=review["game_id"], ply=one["ply"], mine=one["mine"])
                    break
        except (ValueError, KeyError, TypeError):
            logger.warning("no twin from %s", review["game_id"], exc_info=True)
        with connection:
            connection.execute(
                "INSERT OR IGNORE INTO twin_games (user_id, game_id) VALUES (?, ?)", (user_id, review["game_id"])
            )
        if made is not None:
            return made
    return None


def _from_set(
    connection: sqlite3.Connection, user: sqlite3.Row, seen: set[str], rng: random.Random
) -> int | None:
    rating = puzzle_rating.load(connection, user)[puzzle_rating.TACTICAL].rating
    used = {row[0] for row in connection.execute("SELECT ref FROM twins WHERE user_id = ?", (user["id"],))}
    left = [
        p for p in bundled() if f"lichess:{p['id']}" not in used
        and not any(board_of(rules.after(p["before"], p[side]).fen()) in seen for side in (WORKS, FAILS))
    ]
    if not left:
        return None
    left.sort(key=lambda p: abs(p["rating"] - rating))
    pair = rng.choice(left[:NEAREST])
    return _keep(connection, int(user["id"]), f"lichess:{pair['id']}", pair)


# --------------------------------------------------------------------------- #
# Asking                                                                       #
# --------------------------------------------------------------------------- #


#: Right so far, and the proof is still to come.
_OPEN = "correct = 1 AND asks_proof = 1 AND proved IS NULL"


def get(connection: sqlite3.Connection, user_id: int, twin_id: int) -> sqlite3.Row | None:
    return connection.execute(
        "SELECT * FROM twins WHERE id = ? AND user_id = ?", (int(twin_id), int(user_id))
    ).fetchone()


def pick(
    connection: sqlite3.Connection, user: sqlite3.Row, analyzer: AnalysisFn | None, *,
    seen: set[str] | None = None, fresh: bool = False, rng: random.Random | None = None,
) -> sqlite3.Row | None:
    """The next pair, one side of it chosen by a coin. ``fresh`` leaves out those seen before."""

    rng, user_id = rng or random.Random(), int(user["id"])
    waiting = connection.execute(
        "SELECT * FROM twins t WHERE user_id = ? AND side IS NOT NULL "
        f"AND (NOT EXISTS (SELECT 1 FROM twin_answers WHERE twin_id = t.id) OR EXISTS ("
        f"  SELECT 1 FROM twin_answers WHERE twin_id = t.id AND {_OPEN})) ORDER BY id LIMIT 1", (user_id,),
    ).fetchone()
    if waiting is not None:
        # Shown and not answered: another one would let the player pass on hard ones.
        return waiting
    if not fresh and rng.random() < 1 / AGAIN_EVERY:
        missed = _missed(connection, user_id)
        if missed is not None:
            return _show(connection, missed, rng)
    made = None
    # Own games and the bundled set take turns: own ones are few and say the most.
    if analyzer is not None and rng.random() < 0.5:
        try:
            made = from_games(connection, user_id, analyzer, rng)
        except (RuntimeError, OSError):
            logger.warning("could not look for twins in the games", exc_info=True)
    if made is None:
        made = _from_set(connection, user, seen or set(), rng)
    row = get(connection, user_id, made) if made is not None else None if fresh else (
        _missed(connection, user_id) or connection.execute(
            "SELECT t.* FROM twins t WHERE user_id = ? ORDER BY "
            "(SELECT MAX(id) FROM twin_answers WHERE twin_id = t.id) LIMIT 1", (user_id,)
        ).fetchone()
    )
    return None if row is None else _show(connection, row, rng)


def _missed(connection: sqlite3.Connection, user_id: int) -> sqlite3.Row | None:
    return connection.execute(
        "SELECT t.* FROM twins t JOIN twin_answers a ON a.id = ("
        "  SELECT MAX(id) FROM twin_answers WHERE twin_id = t.id) "
        "WHERE t.user_id = ? AND (a.correct = 0 OR a.proved = 0) "
        "AND a.answered_at < datetime('now', '-1 day') ORDER BY a.id LIMIT 1", (user_id,),
    ).fetchone()


def _show(connection: sqlite3.Connection, row: sqlite3.Row, rng: random.Random) -> sqlite3.Row:
    with connection:
        connection.execute(
            "UPDATE twins SET side = ? WHERE id = ?", (rng.choice((WORKS, FAILS)), row["id"])
        )
    shown = get(connection, row["user_id"], row["id"])
    assert shown is not None
    return shown


def asked(connection: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    """One of the boards. That it has a twin is known, which one this is is not.

    ``proving`` is for a page that was left between the answer and its proof.
    """

    given = last_answer(connection, row["id"])
    proving = None
    if given is not None and _open(given):
        line = str(row[f"{row['side']}_line"]).split()
        proving = {"works": row["side"] == WORKS, "reply_uci": line[1] if row["side"] == WORKS else None}
    board = chess.Board(row[f"{row['side']}_fen"])
    return {
        "id": int(row["id"]), "fen": board.fen(), "last_uci": row[f"{row['side']}_last"],
        "move_uci": row["move"], "move_san": board.san(chess.Move.from_uci(row["move"])),
        "side_to_move": "w" if board.turn else "b", "proving": proving,
    }


# --------------------------------------------------------------------------- #
# Answers                                                                      #
# --------------------------------------------------------------------------- #


def last_answer(connection: sqlite3.Connection, twin_id: int) -> sqlite3.Row | None:
    return connection.execute(
        "SELECT * FROM twin_answers WHERE twin_id = ? ORDER BY id DESC LIMIT 1", (int(twin_id),)
    ).fetchone()


def _open(given: sqlite3.Row) -> bool:
    return bool(given["correct"] and given["asks_proof"]) and given["proved"] is None


def result(connection: sqlite3.Connection, twin_id: int) -> bool | None:
    """Whether the last answer was right and proved. ``None`` while it is not decided."""

    row = last_answer(connection, twin_id)
    if row is None or _open(row):
        return None
    return bool(row["correct"]) and row["proved"] != 0


def answer(
    connection: sqlite3.Connection, user_id: int, row: sqlite3.Row, said_works: bool, seconds: float | None
) -> dict[str, Any]:
    side, before = str(row["side"]), last_answer(connection, row["id"])
    if before is not None and _open(before):
        raise ValueError("Prove your answer first.")
    correct = said_works == (side == WORKS)
    line = str(row[f"{side}_line"]).split()
    # A move that ends it at once needs no more proof than itself.
    prove = correct and (side == FAILS or len(line) >= 3)
    with connection:
        connection.execute(
            "INSERT INTO twin_answers (user_id, twin_id, side, said_works, correct, asks_proof, seconds, first) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (user_id, row["id"], side, int(said_works), int(correct), int(prove), seconds, int(before is None)),
        )
        if not prove:
            _note(connection, user_id, row, correct, seconds, before is None)
    out: dict[str, Any] = {"correct": correct, "works": side == WORKS, "prove": prove}
    if prove:
        # Where the move works, the answer to it is played and the player goes on.
        return {**out, "reply_uci": line[1] if side == WORKS else None, "summary": summary(connection, user_id)}
    return {**out, **shown(connection, user_id, row)}


def prove(
    connection: sqlite3.Connection, user_id: int, row: sqlite3.Row, move: str | None, analyzer: AnalysisFn | None
) -> dict[str, Any]:
    """The next move of the line that wins, or the answer that refutes. ``None`` gives up."""

    side, given = str(row["side"]), last_answer(connection, row["id"])
    if given is None or not _open(given):
        raise ValueError("There is nothing to prove.")
    line = str(row[f"{side}_line"]).split()
    step = 2 if side == WORKS else 1
    right = False
    if move is not None:
        accepted = str(row["replies"]).split() if side == FAILS else []
        if move in accepted:
            right = True
        else:
            board = rules.after(row[f"{side}_fen"], *line[:step])
            right = practice.play_line(board.fen(), line[step:step + 1], 0, move, analyzer)["status"] == "solved"
    with connection:
        connection.execute("UPDATE twin_answers SET proved = ? WHERE id = ?", (int(right), given["id"]))
        _note(connection, user_id, row, right, given["seconds"], bool(given["first"]))
    return {"right": right, "works": side == WORKS, **shown(connection, user_id, row)}


def _note(
    connection: sqlite3.Connection, user_id: int, row: sqlite3.Row, right: bool, seconds: float | None, first: bool
) -> None:
    if first:
        note(
            connection, user_id, skill="found" if row["side"] == WORKS else "allowed", source="twin",
            fen=row[f"{row['side']}_fen"], correct=right, rating=row["rating"], seconds=seconds,
        )


def shown(connection: sqlite3.Connection, user_id: int, row: sqlite3.Row) -> dict[str, Any]:
    """Both boards, and what the move does on each."""

    before, both = chess.Board(row["before_fen"]), {}
    for side in (WORKS, FAILS):
        board, line = chess.Board(row[f"{side}_fen"]), str(row[f"{side}_line"]).split()
        sans, move = threats.line_san(board.fen(), line), chess.Move.from_uci(row["move"])
        if side == WORKS:
            says = does(board, sans) or f"{sans[0]} wins material."
        else:
            says = does(board, sans[1:], move) or f"The answer is {sans[1]}."
        last = chess.Move.from_uci(row[f"{side}_last"])
        both[side] = {
            "fen": board.fen(), "last_uci": last.uci(), "last_san": before.san(last), "line_uci": line, "says": says,
        }
    game = None if not row["game_id"] else connection.execute(
        "SELECT g.white_name, g.black_name, r.user_color FROM best_reviews r "
        "JOIN games g ON g.game_id = r.game_id WHERE r.user_id = ? AND r.game_id = ?", (user_id, row["game_id"]),
    ).fetchone()
    return {
        "both": both, "summary": summary(connection, user_id),
        "game": None if game is None else {
            "game_id": row["game_id"], "ply": int(row["ply"]), "mine": bool(row["mine"]),
            "opponent": game["black_name" if game["user_color"] == "white" else "white_name"],
        },
    }


# --------------------------------------------------------------------------- #
# The player's figures                                                         #
# --------------------------------------------------------------------------- #


def summary(connection: sqlite3.Connection, user_id: int) -> dict[str, Any]:
    """The last answers by which board it was, and first tries then and now."""

    rows = connection.execute(
        "SELECT side, correct AND COALESCE(proved, 1) AS right, first FROM twin_answers WHERE user_id = ? "
        f"AND NOT ({_OPEN}) ORDER BY id DESC", (user_id,),
    ).fetchall()
    out: dict[str, Any] = {}
    for side in (WORKS, FAILS):
        mine = [r for r in rows[:RECENT] if r["side"] == side]
        out[side] = {"asked": len(mine), "right": sum(r["right"] for r in mine)}
    return {**out, "progress": progress([int(r["right"]) for r in reversed(rows) if r["first"]])}


def progress(first_tries: Sequence[int]) -> dict[str, Any]:
    """The first ``STRETCH`` new boards against the last, oldest first."""

    if len(first_tries) < 2 * STRETCH:
        return {"tries": len(first_tries), "needed": 2 * STRETCH, "level": None}
    then, now = first_tries[:STRETCH], first_tries[-STRETCH:]
    found = evidence.compare_groups(now, then)
    level = evidence.with_levels([found])[0].level if found else evidence.EARLY
    return {
        "tries": len(first_tries), "needed": 2 * STRETCH, "level": level, "each": STRETCH,
        "then": sum(then), "now": sum(now),
    }


__all__ = [
    "FAILS", "WORKS", "answer", "asked", "bundled", "candidates", "from_games", "get", "pick", "progress", "prove",
    "result", "summary",
]
