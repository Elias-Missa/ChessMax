"""Lessons: a short test, the idea, a tournament game, playing it, the test again.

What each lesson says and asks comes from ``core/courses.py``, in one form for
endings, pawn structures, attacks, tactical themes and openings. Not every lesson has
a game and an exercise.

The test before and the test after take different positions from the same pool, in an
order that is the player's own, so the two are equally hard on average and nothing can
be remembered from one to the other. That is what lets the result mean something. After
a night, boards of a finished lesson turn up in the daily session (:func:`later_board`),
which shows whether it stayed.

Every question knows its right moves. Playing it out needs a judge while it happens:
the endgame tables (``server/tablebase.py``), or Stockfish for a pawn structure.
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

from core import courses, lessons, openings
from core.evaluation import win_prob_cp
from core.grading import INACCURACY_MAX
from server import plans, practice

logger = logging.getLogger("server.lessons")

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

#: Stockfish's depth when a structure is played on.
PLAY_DEPTH = 14
#: The player's openings: from this many games, or in the repertoire.
PLAYED_OFTEN = 3
#: Lessons listed under "For your openings", of each kind.
MOST_MINE = {"opening": 6, "structure": 6, "attack": 4}
#: Raise this when names of openings change, and games are read again.
OPENINGS_VERSION = 1
#: Lessons for each focus of the day. A tactic let through is met by seeing it first.
OF_FOCUS = {
    "endgame": ("ending",), "quiet": ("structure",), "opening": ("opening",), "found": ("theme", "attack"),
}

Judge = Callable[[str], dict[str, Any] | None]
Analyzer = Callable[..., dict[str, Any]]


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


def _name_openings(connection: sqlite3.Connection, user_id: int) -> None:
    """Note the opening of every recent reviewed game that has none noted."""

    rows = connection.execute(
        "SELECT g.game_id, g.pgn FROM best_reviews r JOIN games g ON g.game_id = r.game_id "
        "LEFT JOIN game_openings o ON o.game_id = g.game_id "
        "WHERE r.user_id = ? AND COALESCE(o.version, 0) != ? ORDER BY g.played_at DESC LIMIT ?",
        (user_id, OPENINGS_VERSION, OWN_GAMES),
    ).fetchall()
    noted = []
    for row in rows:
        game = chess.pgn.read_game(io.StringIO(row["pgn"]))
        moves = [m.uci() for m in game.mainline_moves()][:24] if game and "FEN" not in game.headers else []
        found = openings.opening_for(moves)
        noted.append((row["game_id"], found.name if found else None, OPENINGS_VERSION))
    with connection:
        connection.executemany("INSERT OR REPLACE INTO game_openings (game_id, name, version) VALUES (?, ?, ?)", noted)


def own_openings(connection: sqlite3.Connection, user_id: int) -> dict[tuple[str, str], dict[str, Any]]:
    """The openings the player gets, by ``(name, colour)``: in how many games, and
    whether the repertoire has them. Most played first."""

    _name_openings(connection, user_id)
    out: dict[tuple[str, str], dict[str, Any]] = {}

    def entry(name: str, color: str) -> dict[str, Any]:
        return out.setdefault((openings.variation(name), color), {"games": 0, "repertoire": False})

    for row in connection.execute(
        "SELECT o.name, r.user_color, COUNT(*) AS n FROM best_reviews r "
        "JOIN game_openings o ON o.game_id = r.game_id "
        "WHERE r.user_id = ? AND o.name IS NOT NULL AND r.user_color IN ('white', 'black') "
        "GROUP BY o.name, r.user_color", (user_id,),
    ):
        entry(row["name"], row["user_color"])["games"] += int(row["n"])
    for row in connection.execute(
        "SELECT DISTINCT fen, color FROM opening_nodes WHERE user_id = ?", (user_id,)
    ):
        named = openings.opening_at(chess.Board(row["fen"]))
        if named:
            entry(named.name, row["color"])["repertoire"] = True
    return dict(sorted(out.items(), key=lambda kv: (-kv[1]["games"], not kv[1]["repertoire"], kv[0])))


def mine(connection: sqlite3.Connection, user_id: int) -> dict[str, dict[str, Any]]:
    """Lessons that belong to the player's openings and games, best match first, with
    the reason: ``games`` it came up in, or the ``opening`` it comes from."""

    known = {
        place: one for place, one in own_openings(connection, user_id).items()
        if one["games"] >= PLAYED_OFTEN or one["repertoire"]
    }
    found: dict[str, dict[str, dict[str, Any]]] = {kind: {} for kind in MOST_MINE}
    for (name, color), one in known.items():
        # A rare line has no lesson of its own, but its opening may.
        key = next((k for n in (name, openings.family(name))
                    if (k := courses.opening_key(n, color)) in courses.catalog()), None)
        if key:
            there = found["opening"].setdefault(key, {"games": 0, "repertoire": False})
            there["games"] += one["games"]
            there["repertoire"] |= one["repertoire"]
    for (structure, side), one in plans.own_structures(connection, user_id)["found"].items():
        found["structure"][courses.plan_key(structure, side)] = {"games": one["games"]}
    # What the openings lead to elsewhere, for a repertoire that was not played yet.
    likely: dict[str, tuple[float, str]] = {}
    for (name, color), one in known.items():
        for structure, owner, share in courses.leads_to(name):
            key = courses.plan_key(structure, "with" if owner == color else "against")
            if key not in found["structure"]:
                likely[key] = max(likely.get(key, (0.0, "")), (share * max(1, one["games"]), name))
    for key, (_, name) in sorted(likely.items(), key=lambda kv: -kv[1][0]):
        found["structure"][key] = {"opening": name}
    families = {(openings.family(name), color): one["games"] for (name, color), one in known.items()}
    for key in courses.of_kind("attack"):
        for name, color, times in (courses.often(key) or {})["openings"]:
            if (name, color) in families and key not in found["attack"]:
                found["attack"][key] = {"opening": name, "times": times}
    found["attack"] = dict(sorted(found["attack"].items(), key=lambda kv: -kv[1]["times"]))
    out: dict[str, dict[str, Any]] = {}
    for kind, most in MOST_MINE.items():
        some = found[kind]
        if kind != "attack":
            some = dict(sorted(some.items(), key=lambda kv: -kv[1].get("games", 0)))
        out.update(list(some.items())[:most])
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

    courses.catalog()[key]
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


def _seen(connection: sqlite3.Connection, user_id: int) -> set[str]:
    return {lessons.board_of(row[0]) for row in connection.execute(
        "SELECT board FROM lesson_answers WHERE user_id = :u UNION SELECT board FROM lesson_drills WHERE user_id = :u "
        "UNION SELECT fen FROM idea_followups WHERE user_id = :u AND source = 'lesson'", {"u": user_id},
    )}


def unseen(connection: sqlite3.Connection, user_id: int, key: str) -> list[dict[str, Any]]:
    """The boards never asked, in the player's own order. For an attack or a theme those
    from the player's openings come first."""

    seen = _seen(connection, user_id)
    order = list(courses.questions(key))
    random.Random(f"{user_id}:{key}").shuffle(order)
    if courses.catalog()[key]["kind"] in ("attack", "theme"):
        ours = {openings.family(name) for name, _ in own_openings(connection, user_id)}
        order.sort(key=lambda q: not any(openings.family(name) in ours for name in q["openings"]))
    return [q for q in order if lessons.board_of(q["fen"]) not in seen]


def _next_question(connection: sqlite3.Connection, user_id: int, key: str) -> dict[str, Any] | None:
    return next(iter(unseen(connection, user_id, key)), None)


def _words(key: str) -> dict[str, Any]:
    lesson = courses.catalog()[key]
    return {k: lesson.get(k) for k in ("key", "kind", "name", "goal", "rule", "about", "parts", "color", "structure", "side")}


def state(connection: sqlite3.Connection, user_id: int, run: sqlite3.Row) -> dict[str, Any]:
    """What the page needs for the step the run is at."""

    key, step = run["lesson"], run["step"]
    out: dict[str, Any] = {
        "run": int(run["id"]), "step": step, "lesson": _words(key), "color": courses.catalog()[key]["color"],
        "before": _tally(connection, run["id"], "before"), "after": _tally(connection, run["id"], "after"),
        "later": _later(connection, user_id, key), "slips": run["slips"],
    }
    if step in ("before", "after"):
        question = _next_question(connection, user_id, key)
        if question is None:
            return state(connection, user_id, _to(connection, run, _following(key, step)))
        out["question"] = {
            "number": out[step]["asked"] + 1, "of": ASKED, "fen": question["fen"],
        }
    elif step == "idea":
        out["reading"] = {"steps": courses.steps(key), "quote": courses.quote(key)}
        out["often"] = courses.often(key)
        out["own"] = _own(connection, user_id, key)
    elif step == "game":
        out["game"] = courses.game(key)
    elif step == "play":
        out["drill"] = courses.drill(key)
    return out


def _own(connection: sqlite3.Connection, user_id: int, key: str) -> list[dict[str, Any]]:
    """The player's latest games this lesson is about."""

    lesson = courses.catalog()[key]
    if lesson["kind"] == "ending":
        return own_games(connection, user_id).get(key, [])[:3]
    if lesson["kind"] == "structure":
        found = plans.own_structures(connection, user_id)["found"].get((lesson["structure"], lesson["side"]))
        return [{**one, "score": None} for one in found["examples"]] if found else []
    return []


def _following(key: str, step: str) -> str:
    parts = [*courses.catalog()[key]["parts"], "done"]
    return parts[parts.index(step) + 1]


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
    return _to(connection, run, _following(run["lesson"], done))


def answer(
    connection: sqlite3.Connection, user_id: int, run: sqlite3.Row, move: str, so_far: list[str] | None = None,
) -> dict[str, Any]:
    """Judge one answer of a test. ``ValueError`` when nothing is asked, or it is not legal.

    ``so_far`` are the moves already played on this board, when it asks for a whole line.
    """

    part, key = run["step"], run["lesson"]
    question = _next_question(connection, user_id, key) if part in ("before", "after") else None
    if question is None:
        raise ValueError("Nothing is asked here.")
    result = judged(question, so_far or [], move)
    if result["status"] == "continue":
        return result
    right = result["correct"]
    with connection:
        connection.execute(
            "INSERT INTO lesson_answers (run_id, user_id, lesson, part, board, move, correct, answered_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (run["id"], user_id, key, part, lessons.board_of(question["fen"]), move, int(right), _now()),
        )
    # Missed before the lesson is what the lesson is for. Missed after it comes back.
    if part == "after" and not right:
        practice.add_missed(
            connection, user_id, f"lesson:{lessons.board_of(question['fen'])}", question["fen"],
            question.get("line") or [question["best"]], courses.catalog()[key]["name"],
            accepted=question.get("keeps", ()),
        )
    asked = _tally(connection, run["id"], part)["asked"]
    if asked >= ASKED or not _next_question(connection, user_id, key):
        run = _to(connection, run, _following(key, part))
    return {**result, "state": state(connection, user_id, run)}


def judged(question: dict[str, Any], so_far: list[str], move: str) -> dict[str, Any]:
    """What is known about a move on a stored question. ``status`` is ``continue`` when a
    line goes on, with the reply. ``ValueError`` when the move is not legal."""

    board = chess.Board(question["fen"])
    for uci in so_far:
        board.push(board.parse_uci(uci))
    tried = board.parse_uci(move)
    after = board.copy()
    played_san = after.san(tried)
    after.push(tried)
    out = {"status": "done", "played_san": played_san}
    if "line" in question:
        return {**out, **_of_line(question["line"], so_far, board, tried, after)}
    cost = question.get("wrong", {}).get(tried.uci())
    reply = cost["reply"] if cost else question.get("replies", {}).get(tried.uci())
    best = chess.Move.from_uci(question["best"])
    return {
        **out, "correct": tried.uci() in question["keeps"], "result": question.get("result"),
        "best_uci": best.uci(), "best_san": board.san(best), "others": len(question["keeps"]) - 1,
        "reply_uci": reply, "reply_san": after.san(chess.Move.from_uci(reply)) if reply else None,
        "stalemate": after.is_stalemate(), "loss": cost["loss"] if cost else None, "plan": question.get("plan"),
    }


def _of_line(
    line: list[str], so_far: list[str], board: chess.Board, tried: chess.Move, after: chess.Board
) -> dict[str, Any]:
    at = len(so_far)
    if so_far != line[:at] or at >= len(line):
        raise ValueError("These moves do not belong to this board.")
    # Another mate is as good as the one that was stored.
    right = tried.uci() == line[at] or after.is_checkmate()
    if right and at + 2 < len(line) and not after.is_checkmate():
        reply = chess.Move.from_uci(line[at + 1])
        return {"status": "continue", "reply_uci": reply.uci(), "reply_san": after.san(reply)}
    rest, view = [], board.copy()
    for uci in line[at:]:
        move = chess.Move.from_uci(uci)
        rest.append(view.san(move))
        view.push(move)
    return {
        "correct": right, "best_uci": line[at], "best_san": rest[0], "rest": rest, "rest_uci": line[at:],
        "fen": board.fen(),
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

    drill = courses.drill(key)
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


def play_on(key: str, moves: list[str], analyzer: Analyzer) -> dict[str, Any]:
    """The same for a pawn structure, judged by Stockfish in winning chances.

    A move that costs more than an inaccuracy is a ``slip``. ``done`` after enough moves.
    """

    drill = courses.drill(key)
    board = chess.Board(drill["fen"])
    if len(moves) % 2 == 0:
        raise ValueError("It is not your move.")
    for uci in moves[:-1]:
        board.push(board.parse_uci(uci))
    tried = board.parse_uci(moves[-1])

    def best_at(fen: str) -> dict[str, Any]:
        try:
            top = analyzer(fen, depth=PLAY_DEPTH, multipv=1).get("top_moves", [])
        except (RuntimeError, OSError) as exc:
            logger.warning("Stockfish could not judge a plan", exc_info=True)
            raise NoJudge("Stockfish is needed to play this out, and it did not answer.") from exc
        if not top:
            raise NoJudge("Stockfish is needed to play this out, and it did not answer.")
        return top[0]

    best = best_at(board.fen())
    mine = (len(moves) + 1) // 2
    out: dict[str, Any] = {"source": "engine", "played_san": board.san(tried), "reply_uci": None, "moves": mine}
    before = board.copy()
    board.push(tried)
    if board.is_checkmate():
        return {**out, "status": "done", "fen": board.fen()}
    if board.is_game_over():
        then, after = None, 0.5
    else:
        then = best_at(board.fen())
        after = 1 - win_prob_cp(int(then["eval"]))
    loss = round(100 * (win_prob_cp(int(best["eval"])) - after))
    if then:
        reply = chess.Move.from_uci(then["move"])
        out.update(reply_uci=reply.uci(), reply_san=board.san(reply))
        board.push(reply)
    if loss > INACCURACY_MAX:
        return {
            **out, "status": "slip", "now": "worse", "loss": loss, "best_uci": best["move"],
            "best_san": before.san(chess.Move.from_uci(best["move"])),
        }
    done = mine >= drill["moves"] or board.is_game_over()
    return {**out, "status": "done" if done else "continue", "fen": board.fen()}


# --------------------------------------------------------------------------- #
# Which lesson, and what stayed                                                #
# --------------------------------------------------------------------------- #


def _done(connection: sqlite3.Connection, user_id: int) -> dict[str, sqlite3.Row]:
    """The last finished run of each lesson."""

    return {row["lesson"]: row for row in connection.execute(
        "SELECT * FROM lesson_runs WHERE user_id = ? AND finished_at IS NOT NULL ORDER BY id", (user_id,)
    ) if row["lesson"] in courses.catalog()}


def next_key(connection: sqlite3.Connection, user_id: int, focus: str) -> str | None:
    """The lesson to take now for a focus of ``server/chooser.py``: one that was begun, or
    the one the player's own games reach most, or the next in order. For structures and
    openings only what the player gets: the others can be opened from the list."""

    kinds = OF_FOCUS.get(focus, ())
    done = _done(connection, user_id)
    left = [key for kind in kinds for key in courses.of_kind(kind) if key not in done]
    begun = connection.execute(
        "SELECT lesson FROM lesson_runs WHERE user_id = ? AND finished_at IS NULL ORDER BY id DESC", (user_id,)
    ).fetchall()
    for row in begun:
        if row["lesson"] in left:
            return str(row["lesson"])
    if not left:
        return None
    if focus == "endgame":
        own = own_games(connection, user_id)
        return max(left, key=lambda key: (len(own.get(key, [])), -left.index(key)))
    matched = next((key for key in mine(connection, user_id) if key in left), None)
    return matched or (None if focus in ("quiet", "opening") else left[0])


def overview(connection: sqlite3.Connection, user_id: int) -> dict[str, Any]:
    """Every lesson, with the last result, and which belong to the player's openings."""

    done, own, matched = _done(connection, user_id), own_games(connection, user_id), mine(connection, user_id)
    begun = {row[0] for row in connection.execute(
        "SELECT lesson FROM lesson_runs WHERE user_id = ? AND finished_at IS NULL", (user_id,)
    )}
    drilled = {row["lesson"]: {"asked": row["n"], "right": row["r"]} for row in connection.execute(
        "SELECT lesson, COUNT(*) AS n, SUM(correct) AS r FROM lesson_drills WHERE user_id = ? GROUP BY lesson", (user_id,)
    )}
    none = {"asked": 0, "right": 0}
    out = []
    for key, lesson in courses.catalog().items():
        run = done.get(key)
        why = matched.get(key) or ({"games": len(own[key])} if own.get(key) else None)
        out.append({
            **{k: lesson.get(k) for k in ("key", "kind", "name", "goal", "about", "color", "fen")},
            "why": why, "begun": key in begun, "done": run is not None,
            "before": _tally(connection, run["id"], "before") if run else None,
            "after": _tally(connection, run["id"], "after") if run else None,
            "later": _later(connection, user_id, key) if run else none, "drilled": drilled.get(key, none),
        })
    return {"lessons": out, "mine": list(matched)}


def later_board(connection: sqlite3.Connection, user_id: int, skill: str = "endgame") -> dict[str, Any] | None:
    """A board of a lesson finished before last night, in the form of a new position
    (``server/followups.py``); of the lesson asked about least."""

    rested = [
        key for key, run in _done(connection, user_id).items()
        if run["finished_at"] <= _ago(REST) and courses.catalog()[key]["kind"] in OF_FOCUS.get(skill, ())
    ]
    lately = {row[0] for row in connection.execute(
        "SELECT ref FROM idea_followups WHERE user_id = ? AND source = 'lesson' AND created_at > ?",
        (user_id, _ago(EVERY)),
    )}
    waiting = [key for key in rested if f"lesson:{key}" not in lately]
    for key in sorted(waiting, key=lambda k: _later(connection, user_id, k)["asked"]):
        question = _next_question(connection, user_id, key)
        if question is not None:
            return {
                "source": "lesson", "ref": f"lesson:{key}", "fen": question["fen"],
                "line": " ".join(question.get("line") or [question["best"]]), "last_move": None, "rating": None,
            }
    return None


def name_of(ref: str) -> str | None:
    """The lesson a later board belongs to, by the ``ref`` it was kept under."""

    lesson = courses.catalog().get(str(ref).removeprefix("lesson:"))
    return lesson["name"] if lesson else None


__all__ = [
    "ASKED", "NoJudge", "answer", "go_on", "judged", "later_board", "mine", "name_of", "next_key", "open_run",
    "overview", "own_games", "own_openings", "play", "play_on", "run_of", "state", "unseen",
]
