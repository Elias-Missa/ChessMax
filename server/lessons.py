"""Endgame lessons: a short test, the idea, a tournament game, playing it, the test again.

The test before and the test after take different positions from the same pool, in an
order that is the player's own, so the two are equally hard on average and nothing can
be remembered from one to the other. That is what lets the result mean something. After
a night, boards of a finished lesson turn up in the daily session (:func:`later_board`),
which shows whether it stayed.

Questions, their right moves and the best replies were made from the endgame tables
(``core/lessons.py``). Playing it out needs a judge while it happens
(``server/tablebase.py``).
"""

from __future__ import annotations

import io
import logging
import random
import sqlite3
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any

import chess
import chess.pgn

from core import lessons
from server import practice

logger = logging.getLogger("server.lessons")

STEPS = ("before", "idea", "game", "play", "after", "done")
#: Questions in each test. Few, because the test before must not feel like an exam.
ASKED = 3
#: Before a finished lesson's board comes back.
REST = timedelta(hours=12)
#: A lesson's boards come back at most once in this time.
EVERY = timedelta(hours=20)
#: The player's games looked at, newest first.
OWN_GAMES = 300
#: Raise this when the shapes in ``core/lessons.py`` change, and games are read again.
VERSION = 1
#: Replies tried out when the opponent looks for the hardest one to meet.
TRIED_REPLIES = 3

Judge = Callable[[str], dict[str, Any] | None]


def _now() -> str:
    return practice.now_text()


def _ago(span: timedelta) -> str:
    return (datetime.now(timezone.utc) - span).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


# --------------------------------------------------------------------------- #
# The player's own games                                                       #
# --------------------------------------------------------------------------- #


def _reached(pgn: str, color: str) -> dict[str, int]:
    """The lessons this game came to with the player on the lesson's side, and when."""

    game = chess.pgn.read_game(io.StringIO(pgn))
    out: dict[str, int] = {}
    if game is None:
        return out
    board, me = game.board(), chess.WHITE if color == "white" else chess.BLACK
    for ply, move in enumerate(game.mainline_moves(), 1):
        board.push(move)
        if board.turn != me:
            continue
        end = lessons.ending(board)
        for key in lessons.about(board) if end else []:
            if end is not None and end.strong_to_move == lessons.ASKS[key][0]:
                out.setdefault(key, ply)
    return out


def read_own_games(connection: sqlite3.Connection, user_id: int) -> None:
    """Note the endings of every recent reviewed game that has none noted."""

    rows = connection.execute(
        "SELECT g.game_id, g.pgn, r.user_color FROM best_reviews r JOIN games g ON g.game_id = r.game_id "
        "WHERE r.user_id = ? AND r.user_color IN ('white', 'black') AND NOT EXISTS ("
        " SELECT 1 FROM game_endings e WHERE e.game_id = g.game_id AND e.color = r.user_color AND e.version = ?) "
        "ORDER BY g.played_at DESC LIMIT ?", (user_id, VERSION, OWN_GAMES),
    ).fetchall()
    with connection:
        for row in rows:
            try:
                found = _reached(row["pgn"], row["user_color"])
            except ValueError:
                logger.warning("no endings read from %s", row["game_id"], exc_info=True)
                found = {}
            connection.execute(
                "DELETE FROM game_endings WHERE game_id = ? AND color = ?", (row["game_id"], row["user_color"])
            )
            connection.executemany(
                "INSERT INTO game_endings (game_id, color, lesson, ply, version) VALUES (?, ?, ?, ?, ?)",
                [(row["game_id"], row["user_color"], key, ply, VERSION) for key, ply in found.items()]
                or [(row["game_id"], row["user_color"], None, None, VERSION)],
            )


def own_games(connection: sqlite3.Connection, user_id: int) -> dict[str, list[dict[str, Any]]]:
    """By lesson, the player's games that came to its ending, newest first."""

    read_own_games(connection, user_id)
    out: dict[str, list[dict[str, Any]]] = {}
    for row in connection.execute(
        "SELECT e.lesson, e.ply, g.game_id, g.result, g.white_name, g.black_name, r.user_color "
        "FROM best_reviews r JOIN games g ON g.game_id = r.game_id "
        "JOIN game_endings e ON e.game_id = r.game_id AND e.color = r.user_color "
        "WHERE r.user_id = ? AND e.lesson IS NOT NULL ORDER BY g.played_at DESC", (user_id,),
    ):
        white = row["user_color"] == "white"
        out.setdefault(row["lesson"], []).append({
            "game_id": row["game_id"], "ply": row["ply"],
            "opponent": row["black_name" if white else "white_name"],
            "score": {"1-0": "won" if white else "lost", "0-1": "lost" if white else "won",
                      "1/2-1/2": "drew"}.get(row["result"]),
        })
    return out


# --------------------------------------------------------------------------- #
# Runs                                                                         #
# --------------------------------------------------------------------------- #


def run_of(connection: sqlite3.Connection, user_id: int, run_id: int) -> sqlite3.Row | None:
    return connection.execute(
        "SELECT * FROM lesson_runs WHERE id = ? AND user_id = ?", (int(run_id), user_id)
    ).fetchone()


def open_run(connection: sqlite3.Connection, user_id: int, key: str) -> sqlite3.Row:
    """The unfinished run of this lesson, or a new one. ``KeyError`` for an unknown lesson."""

    lessons.lessons()[key]
    row = connection.execute(
        "SELECT * FROM lesson_runs WHERE user_id = ? AND lesson = ? AND finished_at IS NULL "
        "ORDER BY id DESC LIMIT 1", (user_id, key),
    ).fetchone()
    if row is not None:
        return row
    step = "before" if _next_question(connection, user_id, key) else "idea"
    with connection:
        return connection.execute(
            "INSERT INTO lesson_runs (user_id, lesson, step, started_at) VALUES (?, ?, ?, ?) RETURNING *",
            (user_id, key, step, _now()),
        ).fetchone()


def _tally(connection: sqlite3.Connection, run_id: int, part: str) -> dict[str, int]:
    row = connection.execute(
        "SELECT COUNT(*), COALESCE(SUM(correct), 0) FROM lesson_answers WHERE run_id = ? AND part = ?",
        (run_id, part),
    ).fetchone()
    return {"asked": int(row[0]), "right": int(row[1])}


def _later(connection: sqlite3.Connection, user_id: int, key: str) -> dict[str, int]:
    row = connection.execute(
        "SELECT COUNT(solved), COALESCE(SUM(solved), 0) FROM idea_followups "
        "WHERE user_id = ? AND source = 'lesson' AND ref = ?", (user_id, f"lesson:{key}"),
    ).fetchone()
    return {"asked": int(row[0]), "right": int(row[1])}


def _next_question(connection: sqlite3.Connection, user_id: int, key: str) -> dict[str, Any] | None:
    """The first board in the player's own order that was never asked."""

    seen = {row[0] for row in connection.execute(
        "SELECT board FROM lesson_answers WHERE user_id = :u "
        "UNION SELECT fen FROM idea_followups WHERE user_id = :u AND source = 'lesson'", {"u": user_id},
    )}
    seen = {lessons.board_of(board) for board in seen}
    order = list(lessons.questions(key))
    random.Random(f"{user_id}:{key}").shuffle(order)
    return next((q for q in order if lessons.board_of(q["fen"]) not in seen), None)


def _words(key: str) -> dict[str, Any]:
    lesson = lessons.lessons()[key]
    return {k: lesson.get(k) for k in ("key", "name", "goal", "rule")}


def _steps(key: str) -> list[dict[str, Any]]:
    """What the reading shows, with every right move where the player is asked."""

    out = []
    for step in lessons.lessons()[key]["steps"]:
        board = chess.Board(step["fen"])
        moves, line = [], board.copy()
        for san in step.get("moves", "").split():
            moves.append(line.parse_san(san).uci())
            line.push_uci(moves[-1])
        out.append({
            "text": step.get("text") or step["ask"], "fen": step["fen"], "moves": moves,
            "marks": step.get("marks", []), "ask": "ask" in step, "after": step.get("after"),
            "keeps": lessons.checked()[lessons.board_of(step["fen"])].get("keeps"),
            "best": board.parse_san(step["best"]).uci() if "best" in step else None,
            "wrong": board.parse_san(step["wrong"]).uci() if "wrong" in step else None,
        })
    return out


def _color(key: str) -> str:
    """Whose eyes the lesson is seen through."""

    return "white" if chess.Board(lessons.lessons()[key]["drill"]["fen"]).turn else "black"


def state(connection: sqlite3.Connection, user_id: int, run: sqlite3.Row) -> dict[str, Any]:
    """What the page needs for the step the run is at."""

    key, step = run["lesson"], run["step"]
    out: dict[str, Any] = {
        "run": int(run["id"]), "step": step, "lesson": _words(key), "color": _color(key),
        "before": _tally(connection, run["id"], "before"), "after": _tally(connection, run["id"], "after"),
        "later": _later(connection, user_id, key), "slips": run["slips"],
    }
    if step in ("before", "after"):
        question = _next_question(connection, user_id, key)
        if question is None:
            return state(connection, user_id, _to(connection, run, STEPS[STEPS.index(step) + 1]))
        out["question"] = {
            "number": out[step]["asked"] + 1, "of": ASKED, "fen": question["fen"],
        }
    elif step == "idea":
        out["reading"] = {"steps": _steps(key), "quote": lessons.lessons()[key].get("quote")}
        seen = lessons.seen(key)
        out["seen"] = {**seen, "side": "strong" if lessons.ASKS[key][0] else "weak"}
        out["own"] = own_games(connection, user_id).get(key, [])[:3]
    elif step == "game":
        out["game"] = {**lessons.game(key), "note": lessons.lessons()[key]["game"]["note"]}
    elif step == "play":
        out["drill"] = {k: lessons.lessons()[key]["drill"].get(k) for k in ("fen", "goal", "moves", "text")}
    return out


def _to(connection: sqlite3.Connection, run: sqlite3.Row, step: str) -> sqlite3.Row:
    if step in ("before", "after") and not _next_question(connection, run["user_id"], run["lesson"]):
        step = "done"
    with connection:
        return connection.execute(
            "UPDATE lesson_runs SET step = ?, finished_at = ? WHERE id = ? RETURNING *",
            (step, _now() if step == "done" else None, run["id"]),
        ).fetchone()


def go_on(connection: sqlite3.Connection, run: sqlite3.Row, done: str, slips: int | None = None) -> sqlite3.Row:
    """Close the reading, the game or the exercise. Harmless when it is closed already."""

    if run["step"] != done or done not in ("idea", "game", "play"):
        return run
    if done == "play":
        with connection:
            connection.execute("UPDATE lesson_runs SET slips = ? WHERE id = ?", (slips, run["id"]))
    return _to(connection, run, STEPS[STEPS.index(done) + 1])


def answer(connection: sqlite3.Connection, user_id: int, run: sqlite3.Row, move: str) -> dict[str, Any]:
    """Judge one answer of a test. ``ValueError`` when nothing is asked, or it is not legal."""

    part, key = run["step"], run["lesson"]
    question = _next_question(connection, user_id, key) if part in ("before", "after") else None
    if question is None:
        raise ValueError("Nothing is asked here.")
    board = chess.Board(question["fen"])
    tried = board.parse_uci(move)
    right = tried.uci() in question["keeps"]
    with connection:
        connection.execute(
            "INSERT INTO lesson_answers (run_id, user_id, lesson, part, board, move, correct, answered_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (run["id"], user_id, key, part, lessons.board_of(question["fen"]), tried.uci(), int(right), _now()),
        )
    # Missed before the lesson is what the lesson is for. Missed after it comes back.
    if part == "after" and not right:
        practice.add_missed(
            connection, user_id, f"lesson:{lessons.board_of(question['fen'])}", question["fen"],
            [question["best"]], lessons.lessons()[key]["name"], accepted=question["keeps"],
        )
    asked = _tally(connection, run["id"], part)["asked"]
    if asked >= ASKED or not _next_question(connection, user_id, key):
        run = _to(connection, run, STEPS[STEPS.index(part) + 1])
    return {
        **judged(question, board, tried), "correct": right, "state": state(connection, user_id, run),
    }


def judged(question: dict[str, Any], board: chess.Board, tried: chess.Move) -> dict[str, Any]:
    """What the tables know about one move of a stored question."""

    reply = question["replies"].get(tried.uci())
    after = board.copy()
    played_san = after.san(tried)
    after.push(tried)
    best = chess.Move.from_uci(question["best"])
    return {
        "result": question["result"], "played_san": played_san, "best_uci": best.uci(),
        "best_san": board.san(best), "others": len(question["keeps"]) - 1,
        "reply_uci": reply, "reply_san": after.san(chess.Move.from_uci(reply)) if reply else None,
        "stalemate": after.is_stalemate(),
    }


# --------------------------------------------------------------------------- #
# Playing it out                                                               #
# --------------------------------------------------------------------------- #


class NoJudge(RuntimeError):
    """Neither the tables nor Stockfish can say what a move is worth."""


def _ask(judge: Judge, board: chess.Board) -> dict[str, Any]:
    answer_ = judge(board.fen())
    if answer_ is None:
        raise NoJudge("Neither the endgame tables nor Stockfish could be reached.")
    return answer_


def _reply(judge: Judge, board: chess.Board, now: dict[str, Any]) -> chess.Move:
    """The opponent's move: what holds out longest, or gives the player most to get wrong."""

    kept = [m for m in now["moves"] if m["result"] == now["result"]]
    if now["result"] != 0:
        known = [m for m in kept if m["distance"] is not None]
        if not known:
            return chess.Move.from_uci(kept[0]["uci"])
        pick = min if now["result"] > 0 else max
        return chess.Move.from_uci(pick(known, key=lambda m: (m["distance"], m["uci"]))["uci"])

    def presses(m: dict[str, Any]) -> tuple[bool, bool, int, str]:
        move = chess.Move.from_uci(m["uci"])
        after = board.copy()
        after.push(move)
        theirs = board.king(board.turn)
        near = chess.square_distance(move.to_square, board.king(not board.turn) or 0) if move.from_square == theirs else 8
        # Something new first: no board twice, then pawns forward, then the king closer.
        return after.is_repetition(2), board.piece_type_at(move.from_square) != chess.PAWN, near, m["uci"]

    def safe(m: dict[str, Any]) -> tuple[bool, float]:
        after = board.copy()
        after.push(chess.Move.from_uci(m["uci"]))
        if after.is_game_over() or not after.legal_moves.count():
            return True, 1.0
        then = _ask(judge, after)
        good = sum(x["result"] >= then["result"] for x in then["moves"])
        return after.is_repetition(2), good / max(1, len(then["moves"]))

    return chess.Move.from_uci(min(sorted(kept, key=presses)[:TRIED_REPLIES], key=safe)["uci"])


def _quickest(moves: list[dict[str, Any]]) -> str:
    """The move that ends it soonest. Stockfish gives no distance, but its best move first."""

    known = [m for m in moves if m["distance"] is not None]
    return str(min(known, key=lambda m: (m["distance"], m["uci"]))["uci"] if known else moves[0]["uci"])


def _reached_goal(drill: dict[str, Any], board: chess.Board, me: chess.Color, mine: int) -> bool:
    if board.is_checkmate():
        return board.turn != me
    if drill["goal"] == "hold":
        return board.is_game_over(claim_draw=True) or mine >= drill["moves"]
    if drill["goal"] == "take":
        return not board.pieces(chess.PAWN, not me)
    heavy = board.pieces(chess.QUEEN, me) | board.pieces(chess.ROOK, me)
    if heavy and board.occupied_co[not me] == board.kings & board.occupied_co[not me]:
        return True  # a bare king: mating it is not what this is about
    started = chess.Board(drill["fen"])
    return any(
        len(board.pieces(kind, me)) > len(started.pieces(kind, me)) for kind in (chess.QUEEN, chess.ROOK)
    )


def play(key: str, moves: list[str], judge: Judge) -> dict[str, Any]:
    """Judge the last move of the exercise and answer it.

    ``moves`` is everything played since its first position, the player's move last.
    ``drawn`` is a won ending that went round in circles.
    ``slip`` comes with the reply that punishes it, and the player takes it back.
    ``ValueError`` for an illegal move, :class:`NoJudge` when nobody can say.
    """

    drill = lessons.lessons()[key]["drill"]
    board = chess.Board(drill["fen"])
    me = board.turn
    if len(moves) % 2 == 0:
        raise ValueError("It is not your move.")
    for uci in moves[:-1]:
        board.push(board.parse_uci(uci))
    now = _ask(judge, board)
    tried = board.parse_uci(moves[-1])
    worth = next((m["result"] for m in now["moves"] if m["uci"] == tried.uci()), None)
    if worth is None:
        raise NoJudge("This move could not be judged.")
    out: dict[str, Any] = {"source": now["source"], "played_san": board.san(tried), "reply_uci": None}
    kept = [m for m in now["moves"] if m["result"] == now["result"]]
    before = board.copy()
    board.push(tried)

    def answered() -> dict[str, Any]:
        reply = _reply(judge, board, _ask(judge, board))
        san = board.san(reply)
        board.push(reply)
        return {"reply_uci": reply.uci(), "reply_san": san}

    if worth < now["result"]:
        best = _quickest(kept)
        return {
            **out, "status": "slip", "now": {0: "draw", -1: "loss"}[worth],
            **({} if board.is_game_over() else answered()),
            "best_uci": best, "best_san": before.san(chess.Move.from_uci(best)),
        }
    mine = (len(moves) + 1) // 2
    # A draw is held whatever comes next. A win has to survive the reply.
    if board.is_checkmate() or (drill["goal"] == "hold" and _reached_goal(drill, board, me, mine)):
        return {**out, "status": "done", "fen": board.fen(), "moves": mine}
    out.update(answered())
    if drill["goal"] != "hold" and (board.halfmove_clock >= 100 or board.is_repetition(3)):
        # The tables call it won for ever; over the board the opponent has a draw now.
        return {**out, "status": "drawn", "fen": board.fen(), "moves": mine}
    reached = _reached_goal(drill, board, me, mine)
    still = now["result"] == 0 or board.is_game_over() or _ask(judge, board)["result"] == 1
    return {**out, "status": "done" if reached and still else "continue", "fen": board.fen(), "moves": mine}


# --------------------------------------------------------------------------- #
# Which lesson, and what stayed                                                #
# --------------------------------------------------------------------------- #


def _done(connection: sqlite3.Connection, user_id: int) -> dict[str, sqlite3.Row]:
    """The last finished run of each lesson."""

    return {row["lesson"]: row for row in connection.execute(
        "SELECT * FROM lesson_runs WHERE user_id = ? AND finished_at IS NOT NULL ORDER BY id", (user_id,)
    ) if row["lesson"] in lessons.lessons()}


def next_key(connection: sqlite3.Connection, user_id: int) -> str | None:
    """The lesson to take now: one that was begun, or the one whose ending the
    player's own games reach most, or the next in order."""

    done = _done(connection, user_id)
    begun = connection.execute(
        "SELECT lesson FROM lesson_runs WHERE user_id = ? AND finished_at IS NULL ORDER BY id DESC", (user_id,)
    ).fetchall()
    left = [key for key in lessons.lessons() if key not in done]
    for row in begun:
        if row["lesson"] in left:
            return str(row["lesson"])
    if not left:
        return None
    own = own_games(connection, user_id)
    return max(left, key=lambda key: (len(own.get(key, [])), -left.index(key)))


def overview(connection: sqlite3.Connection, user_id: int) -> dict[str, Any]:
    """Every lesson, with the last result."""

    done, own = _done(connection, user_id), own_games(connection, user_id)
    begun = {row[0] for row in connection.execute(
        "SELECT lesson FROM lesson_runs WHERE user_id = ? AND finished_at IS NULL", (user_id,)
    )}
    out = []
    for key in lessons.lessons():
        run = done.get(key)
        out.append({
            **_words(key), "color": _color(key), "fen": lessons.lessons()[key]["drill"]["fen"], "own": len(own.get(key, [])), "seen": lessons.seen(key), "begun": key in begun,
            "done": run is not None,
            "before": _tally(connection, run["id"], "before") if run else None,
            "after": _tally(connection, run["id"], "after") if run else None,
            "later": _later(connection, user_id, key),
        })
    return {"lessons": out}


def later_board(connection: sqlite3.Connection, user_id: int) -> dict[str, Any] | None:
    """A board of a lesson finished before last night, in the form of a new position
    (``server/followups.py``); of the lesson asked about least."""

    rested = [key for key, run in _done(connection, user_id).items() if run["finished_at"] <= _ago(REST)]
    lately = {row[0] for row in connection.execute(
        "SELECT ref FROM idea_followups WHERE user_id = ? AND source = 'lesson' AND created_at > ?",
        (user_id, _ago(EVERY)),
    )}
    waiting = [key for key in rested if f"lesson:{key}" not in lately]
    for key in sorted(waiting, key=lambda k: _later(connection, user_id, k)["asked"]):
        question = _next_question(connection, user_id, key)
        if question is not None:
            return {
                "source": "lesson", "ref": f"lesson:{key}", "fen": question["fen"], "line": question["best"],
                "last_move": None, "rating": None,
            }
    return None


def name_of(ref: str) -> str | None:
    """The lesson a later board belongs to, by the ``ref`` it was kept under."""

    lesson = lessons.lessons().get(str(ref).removeprefix("lesson:"))
    return lesson["name"] if lesson else None


__all__ = [
    "ASKED", "NoJudge", "answer", "go_on", "judged", "later_board", "name_of", "next_key", "open_run",
    "overview", "own_games", "play", "run_of", "state",
]
