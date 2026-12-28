"""Is this move safe? A position, a move, and one question.

The check a player should make before every move, asked on moves really played
in the player's games, by either side. A move is

* ``unsafe`` when it was a mistake and the best answer won material or mated
  (``findings.tactics_of``, the reading the report uses);
* ``safe`` when it cost at most a "good" move's worth and the answer won nothing.

Moves in between are left out: "bad but loses nothing" has no fair answer here.
Safe moves are picked where something *looks* wrong, a piece that can be taken
for instance, or the answer could be read off the kind of move.

With no games to draw on, an engine makes questions from the puzzle bank.
"""

from __future__ import annotations

import json
import logging
import random
import sqlite3
from collections.abc import Callable, Sequence
from typing import Any

import chess

from core.coach import does
from core.grading import GOOD_MAX, MISTAKE_MIN
from server import threats
from server.findings import tactics_of
from server.position_bank import random_positions
from server.tries import note

logger = logging.getLogger("server.safe_moves")

AnalysisFn = Callable[..., Any]

#: Games read at a time when the pool runs low.
GAMES_AT_ONCE = 12
#: Safe moves kept from one game, so a clean game cannot fill the pool.
SAFE_PER_GAME = 4
#: Fewer unseen questions than this of either kind, and more games are read.
POOL_LOW = 6
#: How far back the player's own figures look.
RECENT = 40
#: A side this close to lost or won, in winning chances, has nothing to check.
DECIDED = 0.08
BANK_DEPTH = 10


# --------------------------------------------------------------------------- #
# Making questions                                                             #
# --------------------------------------------------------------------------- #


def _looks_risky(board: chess.Board, move: chess.Move) -> bool:
    """Whether a player has a reason to look twice at a move that is fine."""

    if board.is_capture(move) or board.gives_check(move):
        return True
    after = board.copy(stack=False)
    after.push(move)
    mover = board.turn
    return any(
        after.is_attacked_by(not mover, square)
        for kind in (chess.KNIGHT, chess.BISHOP, chess.ROOK, chess.QUEEN)
        for square in after.pieces(kind, mover)
    )


def _askable(detail: dict[str, Any], row: sqlite3.Row) -> chess.Board | None:
    if row["is_book"] or row["delta_w"] is None or not detail.get("fen_before"):
        return None
    if row["win_prob"] is not None and not DECIDED < float(row["win_prob"]) < 1 - DECIDED:
        return None
    board = chess.Board(str(detail["fen_before"]))
    # In check, or with hardly a choice, there is no decision to practise.
    return None if board.is_check() or board.legal_moves.count() < 8 else board


def from_review(rows: Sequence[sqlite3.Row]) -> list[dict[str, Any]]:
    """The questions one reviewed game has to offer."""

    details = [json.loads(r["detail"]) if r["detail"] else {} for r in rows]
    unsafe, safe = [], []
    for row, detail, after in zip(rows, details, details[1:]):
        board = _askable(detail, row)
        uci = str(detail.get("move_uci") or "")
        if board is None or not uci or not after.get("top_lines"):
            continue
        item = {
            "ply": int(row["ply"]), "fen": board.fen(), "move": uci, "mine": bool(row["is_user_move"]),
        }
        loss = float(row["delta_w"])
        if loss >= MISTAKE_MIN:
            for tactic in tactics_of(detail, after):
                if tactic.kind == threats.ALLOWED:
                    reply = threats.answer_uci(detail, tactic.line)
                    unsafe.append({**item, "reply": reply, "safe": False})
        elif loss <= GOOD_MAX and _looks_risky(board, chess.Move.from_uci(uci)):
            reply = threats.line_uci(after.get("fen_before"), after["top_lines"][0])
            if not threats.wins(str(after["fen_before"]), reply, threats.taken(board.fen(), uci)):
                volatility = float(row["volatility"] or 0.0)
                safe.append({**item, "reply": reply, "safe": True, "volatility": volatility})
    safe.sort(key=lambda i: -i["volatility"])
    return unsafe + safe[:SAFE_PER_GAME]


def _add(connection: sqlite3.Connection, user_id: int, ref: str, item: dict[str, Any]) -> None:
    connection.execute(
        "INSERT OR IGNORE INTO safe_moves (user_id, ref, game_id, ply, mine, fen, move, reply, safe) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            user_id, ref, item.get("game_id"), item.get("ply"), item.get("mine"), item["fen"],
            item["move"], " ".join(item["reply"]), int(item["safe"]),
        ),
    )


def read_games(connection: sqlite3.Connection, user_id: int, limit: int = GAMES_AT_ONCE) -> int:
    """Take questions from the newest reviewed games not read yet. Returns how many games."""

    reviews = connection.execute(
        "SELECT r.review_id, r.game_id FROM best_reviews r JOIN games g ON g.game_id = r.game_id "
        "WHERE r.user_id = ? AND r.status = 'complete' AND NOT EXISTS ("
        "  SELECT 1 FROM safe_games s WHERE s.user_id = r.user_id AND s.game_id = r.game_id) "
        "ORDER BY g.played_at DESC LIMIT ?", (user_id, limit),
    ).fetchall()
    for review in reviews:
        rows = connection.execute(
            "SELECT ply, is_user_move, is_book, win_prob, delta_w, volatility, detail "
            "FROM review_moves WHERE review_id = ? ORDER BY ply", (review["review_id"],),
        ).fetchall()
        try:
            items = from_review(rows)
        except (ValueError, KeyError, TypeError):
            logger.warning("no safe-move questions from %s", review["game_id"], exc_info=True)
            items = []
        with connection:
            for item in items:
                _add(connection, user_id, f"{review['game_id']}:{item['ply']}",
                     {**item, "game_id": review["game_id"]})
            connection.execute(
                "INSERT OR IGNORE INTO safe_games (user_id, game_id) VALUES (?, ?)",
                (user_id, review["game_id"]),
            )
    return len(reviews)


def from_bank(
    connection: sqlite3.Connection, user_id: int, analyzer: AnalysisFn, want_safe: bool,
    rng: random.Random | None = None,
) -> int | None:
    """One question from a puzzle position, its moves judged by the engine now."""

    rng = rng or random.Random()
    for position in random_positions(connection, limit=3, rng=rng):
        board = chess.Board(str(position["fen"]))
        if board.is_check() or board.legal_moves.count() < 8:
            continue
        top = analyzer(board.fen(), depth=BANK_DEPTH, multipv=3).get("top_moves") or []
        good = [str(m["move"]) for m in top]
        if want_safe:
            moves = good[:1]
        else:
            legal = [m for m in board.legal_moves if m.uci() not in good and _looks_risky(board, m)]
            rng.shuffle(legal)
            # A piece put where it can be taken loses more often than anything else.
            legal.sort(key=lambda m: not board.is_attacked_by(not board.turn, m.to_square))
            moves = [m.uci() for m in legal[:8]]
        for uci in moves:
            after = board.copy(stack=False)
            after.push_uci(uci)
            if after.is_game_over():
                continue
            lines = analyzer(after.fen(), depth=BANK_DEPTH, multipv=1).get("top_moves") or []
            if not lines:
                continue
            reply = [str(m) for m in lines[0].get("pv") or [lines[0]["move"]]]
            wins = threats.wins(after.fen(), reply, threats.taken(board.fen(), uci))
            if wins == want_safe:
                continue
            ref = f"bank:{position['id']}:{uci}"
            with connection:
                _add(connection, user_id, ref, {
                    "fen": board.fen(), "move": uci, "reply": reply, "safe": want_safe,
                })
            return int(connection.execute(
                "SELECT id FROM safe_moves WHERE user_id = ? AND ref = ?", (user_id, ref)
            ).fetchone()[0])
    return None


# --------------------------------------------------------------------------- #
# Asking                                                                       #
# --------------------------------------------------------------------------- #

_UNSEEN = "NOT EXISTS (SELECT 1 FROM safe_answers a WHERE a.safe_move_id = m.id)"


def _unseen(connection: sqlite3.Connection, user_id: int, safe: bool) -> int:
    return int(connection.execute(
        f"SELECT COUNT(*) FROM safe_moves m WHERE m.user_id = ? AND m.safe = ? "
        f"AND m.game_id IS NOT NULL AND {_UNSEEN}", (user_id, int(safe)),
    ).fetchone()[0])


def pick(
    connection: sqlite3.Connection, user_id: int, analyzer: AnalysisFn | None,
    rng: random.Random | None = None,
) -> sqlite3.Row | None:
    """The next question. Safe or not is a coin toss, so there is nothing to count on."""

    rng = rng or random.Random()
    while min(_unseen(connection, user_id, s) for s in (True, False)) < POOL_LOW:
        if not read_games(connection, user_id):
            break
    want = rng.random() < 0.5
    last = connection.execute(
        "SELECT safe_move_id FROM safe_answers WHERE user_id = ? ORDER BY id DESC LIMIT 1", (user_id,)
    ).fetchone()
    skip = int(last[0]) if last else 0
    for safe in (want, not want):
        # One got wrong comes back after a day, in one question out of three.
        missed = connection.execute(
            "SELECT m.* FROM safe_moves m JOIN safe_answers a ON a.id = ("
            "  SELECT MAX(id) FROM safe_answers WHERE safe_move_id = m.id) "
            "WHERE m.user_id = ? AND m.safe = ? AND a.correct = 0 "
            "AND a.answered_at < datetime('now', '-1 day') ORDER BY a.id LIMIT 1",
            (user_id, int(safe)),
        ).fetchone()
        if missed is not None and rng.random() < 1 / 3:
            return missed
        fresh = connection.execute(
            f"SELECT m.* FROM safe_moves m WHERE m.user_id = ? AND m.safe = ? AND {_UNSEEN} "
            "ORDER BY m.id DESC LIMIT 12", (user_id, int(safe)),
        ).fetchall()
        if fresh:
            return rng.choice(fresh)
        if missed is not None:
            return missed
        if analyzer is not None:
            try:
                made = from_bank(connection, user_id, analyzer, safe, rng)
            except (RuntimeError, OSError, ValueError):
                logger.warning("could not make a safe-move question", exc_info=True)
                made = None
            if made is not None:
                return get(connection, user_id, made)
    # Everything has been seen: the one seen longest ago.
    return connection.execute(
        "SELECT m.* FROM safe_moves m WHERE m.user_id = ? AND m.id != ? "
        "ORDER BY (SELECT MAX(id) FROM safe_answers WHERE safe_move_id = m.id) LIMIT 1",
        (user_id, skip),
    ).fetchone()


def get(connection: sqlite3.Connection, user_id: int, move_id: int) -> sqlite3.Row | None:
    return connection.execute(
        "SELECT * FROM safe_moves WHERE id = ? AND user_id = ?", (int(move_id), user_id)
    ).fetchone()


def _after(row: sqlite3.Row) -> chess.Board:
    board = chess.Board(row["fen"])
    board.push_uci(row["move"])
    return board


def asked(row: sqlite3.Row) -> dict[str, Any]:
    """The question. Whose move it was would be a hint, so it comes with the answer."""

    board = chess.Board(row["fen"])
    return {
        "id": int(row["id"]), "fen": row["fen"], "move_uci": row["move"],
        "move_san": board.san(board.parse_uci(row["move"])),
        "side_to_move": "w" if board.turn else "b",
    }


def answer(
    connection: sqlite3.Connection, user_id: int, row: sqlite3.Row, said_safe: bool,
    seconds: float | None,
) -> dict[str, Any]:
    safe = bool(row["safe"])
    after = _after(row)
    with connection:
        if connection.execute(
            "SELECT 1 FROM safe_answers WHERE safe_move_id = ? LIMIT 1", (row["id"],)
        ).fetchone() is None:
            note(
                connection, user_id, skill="allowed", source="safe", fen=after.fen(),
                correct=said_safe == safe, seconds=seconds,
            )
        connection.execute(
            "INSERT INTO safe_answers (user_id, safe_move_id, said_safe, correct, seconds) "
            "VALUES (?, ?, ?, ?, ?)",
            (user_id, row["id"], int(said_safe), int(said_safe == safe), seconds),
        )
    line = str(row["reply"] or "").split()
    sans = threats.line_san(after.fen(), line)
    game = None if not row["game_id"] else connection.execute(
        "SELECT g.white_name, g.black_name, r.user_color FROM best_reviews r "
        "JOIN games g ON g.game_id = r.game_id WHERE r.user_id = ? AND r.game_id = ?",
        (user_id, row["game_id"]),
    ).fetchone()
    # Asked to prove it, the player has not been shown the answer yet.
    prove = not safe and not said_safe and bool(sans)
    return {
        "correct": said_safe == safe, "safe": safe, "prove": prove, "fen_after": after.fen(),
        **({} if prove else {"line_uci": line[:len(sans)], "says": says(row)}),
        "game": None if game is None else {
            "game_id": row["game_id"], "ply": int(row["ply"]), "mine": bool(row["mine"]),
            "opponent": game["black_name" if game["user_color"] == "white" else "white_name"],
        },
        "summary": summary(connection, user_id),
    }


def says(row: sqlite3.Row) -> str:
    after = _after(row)
    sans = threats.line_san(after.fen(), str(row["reply"] or "").split())
    if row["safe"]:
        lost = "Nothing is lost in the end." if sans and "x" in sans[0] else "Nothing is lost."
        return f"{lost} The best answer is {sans[0]}." if sans else lost
    said = does(chess.Board(row["fen"]), sans, chess.Move.from_uci(row["move"]))
    return said or f"The answer is {sans[0]}."


def prove(
    connection: sqlite3.Connection, user_id: int, row: sqlite3.Row, move: str | None,
    analyzer: AnalysisFn | None,
) -> dict[str, Any]:
    """Whether ``move`` is a good reason for calling the move unsafe.

    ``None`` asks to be shown, and counts as not found.
    """

    after, line = _after(row), str(row["reply"] or "").split()
    played = after.parse_uci(move) if move else None  # ValueError when it is not legal
    right = move == line[0]
    if played is not None and not right:
        board = after.copy(stack=False)
        board.push(played)
        pv: list[str] = []
        if not board.is_game_over() and analyzer is not None:
            top = analyzer(board.fen(), depth=threats.DEPTH, multipv=1).get("top_moves") or []
            pv = [str(m) for m in top[0].get("pv") or [top[0]["move"]]] if top else []
        if board.is_game_over() or pv:
            right = threats.wins(after.fen(), [move, *pv], threats.taken(row["fen"], row["move"]))
    with connection:
        connection.execute(
            "UPDATE safe_answers SET proved = ? WHERE id = ("
            "SELECT MAX(id) FROM safe_answers WHERE safe_move_id = ? AND user_id = ?)",
            (int(right), row["id"], user_id),
        )
    sans = threats.line_san(after.fen(), line)
    return {
        "right": right, "same": move == line[0], "line_uci": line[:len(sans)], "says": says(row),
        "summary": summary(connection, user_id),
    }


def summary(connection: sqlite3.Connection, user_id: int) -> dict[str, Any]:
    """The last answers, told apart by what the move was: missing a bad move and
    refusing a good one are different habits."""

    rows = connection.execute(
        "SELECT m.safe, a.correct, a.seconds FROM safe_answers a "
        "JOIN safe_moves m ON m.id = a.safe_move_id WHERE a.user_id = ? ORDER BY a.id DESC LIMIT ?",
        (user_id, RECENT),
    ).fetchall()
    out: dict[str, Any] = {}
    for name, safe in (("unsafe", 0), ("safe", 1)):
        mine = [r for r in rows if r["safe"] == safe]
        out[name] = {"asked": len(mine), "right": sum(r["correct"] for r in mine)}
    streak = 0
    for row in rows:
        if not row["correct"]:
            break
        streak += 1
    return {**out, "streak": streak}


__all__ = [
    "answer", "asked", "from_bank", "from_review", "get", "pick", "prove", "read_games", "summary",
]
