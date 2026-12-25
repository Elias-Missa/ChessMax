"""Endgame Arena — pick a mined endgame, play it out against Maia, grade it.

Positions come from two corpora in roughly equal measure, because each is weak
where the other is strong:

* **Your own reviewed games** (``review_moves``) — endgames you actually
  reached, already carrying a stored evaluation, so bucketing is a DB query
  rather than an engine pass. Worthless on a cold account with no reviews.
* **Lichess puzzle endgames** (``positions``, themes like ``rookEndgame``) —
  always available and rating-tagged, but they are tactical positions with a
  forced solution rather than the quiet holds and conversions the mode is for.

Mixing them means a new account still has something to play and a returning one
mostly drills its own endgames. The split is a target, not a quota: whichever
corpus can fill the gap does.

A game can be played **on the clock**: the player has a fixed time for all their
moves, as at the end of a real game, and the opponent has none. The server keeps
that clock, it runs only while the player is to move, and running out loses.
There are no takebacks then. Such games have their own line in the record.

The rules — what qualifies, who you face, whether a draw sticks — live in
:mod:`core.endgame` and are pure. This module is the database and session half.
"""

from __future__ import annotations

import json
import logging
import random
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import chess
import chess.pgn

from core.endgame import (
    BUCKETS,
    CLOCK_CHOICES,
    DRAWN,
    LOSING,
    WINNING,
    EndgameConstants,
    bucket_for_eval,
    draw_offer_verdict,
    grade_outcome,
    is_endgame,
    maia_rating_for,
)
from core.evaluation import to_mover, to_white

from server.opponent import MoveSelector, opponent_move
from server.position_bank import AnalysisFn, cached_eval, position_eval, random_positions

logger = logging.getLogger(__name__)

#: ``fen -> cp`` from White's point of view. Injected so tests never need Stockfish.
EvalFn = Callable[[str], int | None]

OWN_GAMES = "own_games"
PUZZLES = "puzzles"

STUDIES = "studies"

# Every Lichess endgame tag ("endgame", "rookEndgame", ...) contains this, and
# LIKE is case-insensitive in SQLite.
_ENDGAME_CLAUSE = "themes LIKE '%endgame%'"
# Which puzzles to look at first for each bucket. Lichess tags a puzzle by what
# the best line achieves, so this only saves engine time; the measured
# evaluation decides the bucket.
_THEME_HINTS: dict[str, tuple[str, ...]] = {
    DRAWN: ("equality", ""),
    WINNING: ("advantage", "crushing", ""),
    LOSING: ("advantage", "crushing", ""),
}
# Engine searches one deal may spend on positions nobody has evaluated yet.
_EVAL_BUDGET = 10

_RECENT_EXCLUDE = 40


@dataclass(frozen=True)
class ArenaPosition:
    fen: str
    bucket: str
    source: str
    source_ref: str | None
    user_color: str
    eval_cp: int
    """Evaluation from the **user's** point of view, in centipawns."""

    def as_dict(self) -> dict[str, Any]:
        return {
            "fen": self.fen,
            "bucket": self.bucket,
            "source": self.source,
            "source_ref": self.source_ref,
            "user_color": self.user_color,
            "eval_cp": self.eval_cp,
        }


# --------------------------------------------------------------------------- #
# Sourcing                                                                     #
# --------------------------------------------------------------------------- #


def _user_pov(eval_cp_white: int, user_color: str) -> int:
    return to_mover(eval_cp_white, chess.WHITE if user_color == "w" else chess.BLACK)


def _recent_fens(connection: sqlite3.Connection, user_id: int) -> set[str]:
    """Starting positions the user has seen lately, so the arena does not repeat."""

    rows = connection.execute(
        "SELECT initial_fen FROM endgame_sessions WHERE user_id = ? "
        "ORDER BY id DESC LIMIT ?",
        (user_id, _RECENT_EXCLUDE),
    ).fetchall()
    return {str(row["initial_fen"]) for row in rows}


def candidates_from_own_games(
    connection: sqlite3.Connection,
    user_id: int,
    *,
    buckets: tuple[str, ...] = BUCKETS,
    limit: int = 400,
    constants: EndgameConstants | None = None,
) -> list[ArenaPosition]:
    """Endgames out of the user's own reviewed games.

    ``review_moves.detail`` already carries ``fen_before`` and ``eval_cp`` for
    every ply, so this needs no engine — only a piece-count filter and a bucket.
    """

    constants = constants or EndgameConstants.load()
    try:
        rows = connection.execute(
            """
            SELECT rm.detail, r.user_color, r.game_id
            FROM review_moves rm
            JOIN best_reviews r ON r.review_id = rm.review_id
            WHERE r.user_id = ? AND rm.detail IS NOT NULL
            ORDER BY RANDOM() LIMIT ?
            """,
            (user_id, limit),
        ).fetchall()
    except sqlite3.Error:
        return []

    out: list[ArenaPosition] = []
    for row in rows:
        try:
            detail = json.loads(row["detail"])
        except (json.JSONDecodeError, TypeError):
            continue
        fen = detail.get("fen_before")
        eval_cp = detail.get("eval_cp")
        if not fen or eval_cp is None:
            continue
        try:
            board = chess.Board(fen)
        except ValueError:
            continue
        if not board.is_valid() or board.is_game_over():
            continue
        if not is_endgame(board, constants):
            continue

        # Stored `eval_cp` is side-to-move POV; normalise to White, then to the
        # user. Getting this wrong silently inverts every bucket.
        eval_white = to_white(eval_cp, board.turn)
        user_color = "w" if str(row["user_color"]) == "white" else "b"
        user_eval = _user_pov(int(eval_white), user_color)
        bucket = bucket_for_eval(user_eval, constants)
        if bucket is None or bucket not in buckets:
            continue
        # The user must be the one to move, or the exercise starts on someone
        # else's decision.
        if (board.turn == chess.WHITE) != (user_color == "w"):
            continue
        out.append(
            ArenaPosition(
                fen=fen,
                bucket=bucket,
                source=OWN_GAMES,
                source_ref=str(row["game_id"]),
                user_color=user_color,
                eval_cp=user_eval,
            )
        )
    return out


def _puzzle_candidate(
    row: sqlite3.Row, eval_cp: int, bucket: str, constants: EndgameConstants
) -> ArenaPosition | None:
    """The bank position as an exercise in ``bucket``, or ``None``.

    A puzzle is nearly always good for the solver, so a losing exercise is the
    same position from the other chair: the solution's first move is played and
    the user defends what is left.
    """

    board = chess.Board(str(row["fen"]))
    if bucket == LOSING and eval_cp > 0:
        first = str(row["solution_moves"] or row["best_move"] or "").split()[:1]
        try:
            move = chess.Move.from_uci(first[0])
        except (IndexError, ValueError):
            return None
        if move not in board.legal_moves:
            return None
        board.push(move)
        eval_cp = -eval_cp
    if not board.is_valid() or board.is_game_over() or not is_endgame(board, constants):
        return None
    if bucket_for_eval(eval_cp, constants) != bucket:
        return None
    return ArenaPosition(
        fen=board.fen(),
        bucket=bucket,
        source=PUZZLES,
        source_ref=str(row["id"]),
        user_color="w" if board.turn == chess.WHITE else "b",
        eval_cp=eval_cp,
    )


def candidates_from_puzzles(
    connection: sqlite3.Connection,
    *,
    analyzer: AnalysisFn | None = None,
    buckets: tuple[str, ...] = BUCKETS,
    limit: int = 6,
    constants: EndgameConstants | None = None,
    rng: random.Random | None = None,
) -> list[ArenaPosition]:
    """Endgames out of the imported Lichess puzzle set, with measured evals.

    The import carries no evaluation, so a position enters the pool only once
    the engine has scored it (cached in ``position_evals`` for every later
    deal). Without an engine only already-scored positions qualify.
    """

    constants = constants or EndgameConstants.load()
    out: list[ArenaPosition] = []
    budget = _EVAL_BUDGET
    for bucket in buckets:
        found = 0
        seen: set[int] = set()
        for hint in _THEME_HINTS[bucket]:
            where, params = _ENDGAME_CLAUSE, []
            if hint:
                where, params = f"{where} AND themes LIKE ?", [f"%{hint}%"]
            try:
                rows = random_positions(connection, where, params, limit=60, rng=rng)
            except sqlite3.Error:
                logger.exception("arena: could not read the position bank")
                return out
            for row in rows:
                if found >= limit:
                    break
                if int(row["id"]) in seen:
                    continue
                seen.add(int(row["id"]))
                try:
                    if not is_endgame(chess.Board(str(row["fen"])), constants):
                        continue
                except ValueError:
                    continue
                eval_cp = cached_eval(connection, int(row["id"]))
                if eval_cp is None and analyzer is not None and budget > 0 and not found:
                    budget -= 1
                    eval_cp = position_eval(connection, row, analyzer)
                if eval_cp is None:
                    continue
                candidate = _puzzle_candidate(row, eval_cp, bucket, constants)
                if candidate is not None:
                    out.append(candidate)
                    found += 1
    return out


_STUDIES_PATH = Path(__file__).resolve().parents[1] / "core" / "constants" / "endgame_studies.json"


def load_studies() -> list[dict[str, Any]]:
    """The named endgames (Lucena, Philidor, ...) that can be dealt on demand."""

    with open(_STUDIES_PATH, encoding="utf-8") as handle:
        return list(json.load(handle)["studies"])


def study_position(key: str) -> ArenaPosition | None:
    for study in load_studies():
        if study["key"] == key:
            return ArenaPosition(
                fen=str(study["fen"]),
                bucket=str(study["bucket"]),
                source=STUDIES,
                source_ref=key,
                user_color=str(study["fen"]).split()[1],
                eval_cp=int(study["eval_cp"]),
            )
    return None


def pick_position(
    connection: sqlite3.Connection,
    user_id: int,
    *,
    bucket: str | None = None,
    analyzer: AnalysisFn | None = None,
    rng: random.Random | None = None,
    constants: EndgameConstants | None = None,
) -> ArenaPosition | None:
    """One endgame to play, drawn ~50/50 from the two corpora.

    The split is a target rather than a quota: a cold account has no reviewed
    games and gets puzzles, and a DB with no puzzle import gets its own games.
    Whichever side can fill the gap does. The bucket is rolled first, so each
    kind of exercise comes up equally often however lopsided the corpora are.
    """

    constants = constants or EndgameConstants.load()
    rng = rng or random.Random()
    if bucket in BUCKETS:
        order = [bucket]
    else:
        order = list(BUCKETS)
        rng.shuffle(order)

    seen = _recent_fens(connection, user_id)
    own_all = candidates_from_own_games(connection, user_id, constants=constants)
    repeat: ArenaPosition | None = None
    for wanted in order:
        own = [p for p in own_all if p.bucket == wanted]
        own_first = rng.random() < 0.5
        # Prefer positions the user has not just seen, but only prefer: on a
        # small corpus the exclusion window swallows the whole pool, and
        # repeating an endgame beats refusing to deal one.
        fresh_own = [p for p in own if p.fen not in seen]
        if own_first and fresh_own:
            return rng.choice(fresh_own)
        puzzles = candidates_from_puzzles(
            connection, analyzer=analyzer, buckets=(wanted,), constants=constants, rng=rng
        )
        fresh = [p for p in puzzles if p.fen not in seen] or fresh_own
        if fresh:
            return rng.choice(fresh)
        if repeat is None and (own or puzzles):
            repeat = rng.choice(own or puzzles)
    return repeat


# --------------------------------------------------------------------------- #
# Session state                                                                #
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class ArenaState:
    session_id: int
    bucket: str
    source: str
    user_color: str
    maia_rating: int
    initial_fen: str
    fen: str
    moves: list[str]
    status: str
    result: str | None = None
    outcome: str | None = None
    passed: bool | None = None
    message: str | None = None
    start_eval_cp: int | None = None
    takebacks: int = 0
    last_move_uci: str | None = None
    maia_move_uci: str | None = None
    engine: str | None = None
    """What actually answered: ``maia``, or ``stockfish`` when lc0 is missing."""
    clock_seconds: int | None = None
    """The time the player began with, ``None`` without a clock."""
    clock_left: float | None = None
    """Seconds left now. It is running while the game is active."""

    def as_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "bucket": self.bucket,
            "source": self.source,
            "user_color": self.user_color,
            "maia_rating": self.maia_rating,
            "initial_fen": self.initial_fen,
            "fen": self.fen,
            "moves": list(self.moves),
            "status": self.status,
            "result": self.result,
            "outcome": self.outcome,
            "passed": self.passed,
            "message": self.message,
            "start_eval_cp": self.start_eval_cp,
            "takebacks": self.takebacks,
            "last_move_uci": self.last_move_uci,
            "maia_move_uci": self.maia_move_uci,
            "engine": self.engine,
            "clock_seconds": self.clock_seconds,
            "clock_left": self.clock_left,
        }


#: What the player may be over by before the game is lost: the last move was made
#: in time and spent this on the way here. PLACEHOLDER, about one slow request.
CLOCK_GRACE = 0.5


def _clock_left(row: sqlite3.Row) -> float | None:
    """Seconds on the player's clock at this moment, never below zero."""

    if row["clock_seconds"] is None:
        return None
    return max(0.0, float(row["clock_left"]) - max(0.0, time.time() - float(row["clock_since"])))


def _out_of_time(row: sqlite3.Row) -> bool:
    return row["clock_seconds"] is not None and (
        time.time() - float(row["clock_since"]) > float(row["clock_left"]) + CLOCK_GRACE
    )


def _flagged(
    connection: sqlite3.Connection, row: sqlite3.Row, board: chess.Board, moves: list[str]
) -> ArenaState:
    """The player's time is up. A draw when the opponent could never mate."""

    can_mate = not board.has_insufficient_material(
        chess.BLACK if str(row["user_color"]) == "w" else chess.WHITE
    )
    return _finish(
        connection, row, board, moves, "loss" if can_mate else "draw",
        message_override="Your time ran out. Spend it on the moves that decide the ending, and "
        "play the others at once." if can_mate
        else "Your time ran out, but your opponent has nothing left to mate with: a draw.",
        clock_left=0.0,
    )


def _decode(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        decoded = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return []
    return [m for m in decoded if isinstance(m, str)]


def _rebuild(initial_fen: str, moves: list[str]) -> chess.Board:
    board = chess.Board(initial_fen)
    for uci in moves:
        try:
            board.push(chess.Move.from_uci(uci))
        except (ValueError, AssertionError):
            break
    return board


def _load(connection: sqlite3.Connection, session_id: int, user_id: int) -> sqlite3.Row:
    row = connection.execute(
        "SELECT * FROM endgame_sessions WHERE id = ? AND user_id = ?",
        (session_id, user_id),
    ).fetchone()
    if row is None:
        raise ValueError("Arena session not found")
    if str(row["status"]) != "active":
        raise ValueError("This arena game is already finished")
    return row


def _result_for(board: chess.Board, user_color: str) -> str | None:
    """``win``/``draw``/``loss`` from the user's side, or ``None`` if unfinished."""

    if not board.is_game_over(claim_draw=True):
        return None
    outcome = board.outcome(claim_draw=True)
    if outcome is None or outcome.winner is None:
        return "draw"
    user_is_white = user_color == "w"
    return "win" if outcome.winner == user_is_white else "loss"


def _persist(
    connection: sqlite3.Connection,
    session_id: int,
    board: chess.Board,
    moves: list[str],
    **extra: Any,
) -> None:
    sets = ["fen = ?", "move_list = ?", "updated_at = CURRENT_TIMESTAMP"]
    params: list[Any] = [board.fen(), json.dumps(moves)]
    for key, value in extra.items():
        sets.append(f"{key} = ?")
        params.append(value)
    params.append(session_id)
    connection.execute(
        f"UPDATE endgame_sessions SET {', '.join(sets)} WHERE id = ?", params
    )
    connection.commit()


def _finish(
    connection: sqlite3.Connection,
    row: sqlite3.Row,
    board: chess.Board,
    moves: list[str],
    result: str,
    *,
    end_eval_cp: int | None = None,
    message_override: str | None = None,
    clock_left: float | None = None,
) -> ArenaState:
    """Close a session, grade it against the bucket it started in, and record it."""

    bucket = str(row["bucket"])
    outcome, passed, message = grade_outcome(bucket, result)
    session_id = int(row["id"])
    if clock_left is None:
        clock_left = _clock_left(row)

    _persist(connection, session_id, board, moves, status="finished", result=result)
    connection.execute(
        """
        INSERT INTO endgame_results (
            user_id, session_id, bucket, source, maia_rating, user_color,
            start_eval_cp, end_eval_cp, result, outcome, passed, plies,
            takebacks, initial_fen, pgn, clock_seconds, clock_left
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            int(row["user_id"]),
            session_id,
            bucket,
            str(row["source"]),
            int(row["maia_rating"]),
            str(row["user_color"]),
            row["start_eval_cp"],
            end_eval_cp,
            result,
            outcome,
            1 if passed else 0,
            len(moves),
            int(row["takebacks"] or 0),
            str(row["initial_fen"]),
            build_pgn(row, moves, result),
            row["clock_seconds"],
            clock_left,
        ),
    )
    connection.commit()

    return ArenaState(
        session_id=session_id,
        bucket=bucket,
        source=str(row["source"]),
        user_color=str(row["user_color"]),
        maia_rating=int(row["maia_rating"]),
        initial_fen=str(row["initial_fen"]),
        fen=board.fen(),
        moves=moves,
        status="finished",
        result=result,
        outcome=outcome,
        passed=passed,
        message=message_override or message,
        start_eval_cp=row["start_eval_cp"],
        takebacks=int(row["takebacks"] or 0),
        clock_seconds=row["clock_seconds"],
        clock_left=clock_left,
    )


def build_pgn(row: sqlite3.Row, moves: list[str], result: str) -> str:
    """A PGN for the finished game, so it can be handed to the full review."""

    board = chess.Board(str(row["initial_fen"]))
    game = chess.pgn.Game()
    game.setup(board)
    node: Any = game
    for uci in moves:
        try:
            move = chess.Move.from_uci(uci)
        except ValueError:
            break
        if move not in board.legal_moves:
            break
        node = node.add_variation(move)
        board.push(move)

    user_is_white = str(row["user_color"]) == "w"
    maia = f"Maia {int(row['maia_rating'])}"
    game.headers["Event"] = f"Endgame Arena ({row['bucket']})"
    game.headers["White"] = "You" if user_is_white else maia
    game.headers["Black"] = maia if user_is_white else "You"
    token = {"win": "1-0", "loss": "0-1", "draw": "1/2-1/2"}.get(result, "*")
    game.headers["Result"] = token if user_is_white else {
        "1-0": "0-1", "0-1": "1-0"
    }.get(token, token)
    game.headers["SetUp"] = "1"
    game.headers["FEN"] = str(row["initial_fen"])
    return str(game)


def start_session(
    connection: sqlite3.Connection,
    *,
    user_id: int,
    user_rating: int,
    bucket: str | None = None,
    study: str | None = None,
    analyzer: AnalysisFn | None = None,
    rng: random.Random | None = None,
    constants: EndgameConstants | None = None,
    clock_seconds: int | None = None,
) -> ArenaState | None:
    """Mine a position, pick the opponent off the ladder, and open a session."""

    if clock_seconds is not None and clock_seconds not in CLOCK_CHOICES:
        raise ValueError("no such clock")

    constants = constants or EndgameConstants.load()
    if study is not None:
        position = study_position(study)
    else:
        position = pick_position(
            connection, user_id, bucket=bucket, analyzer=analyzer, rng=rng,
            constants=constants,
        )
    if position is None:
        return None

    maia_rating = maia_rating_for(position.bucket, user_rating, constants)
    connection.execute(
        "UPDATE endgame_sessions SET status = 'abandoned' "
        "WHERE user_id = ? AND status = 'active'",
        (user_id,),
    )
    cursor = connection.execute(
        """
        INSERT INTO endgame_sessions (
            user_id, bucket, source, source_ref, user_color, maia_rating,
            user_rating, start_eval_cp, initial_fen, fen, move_list,
            clock_seconds, clock_left, clock_since
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '[]', ?, ?, ?)
        """,
        (
            user_id,
            position.bucket,
            position.source,
            position.source_ref,
            position.user_color,
            maia_rating,
            user_rating,
            position.eval_cp,
            position.fen,
            position.fen,
            clock_seconds,
            clock_seconds,
            time.time() if clock_seconds is not None else None,
        ),
    )
    connection.commit()
    session_id = int(cursor.lastrowid)

    return ArenaState(
        session_id=session_id,
        bucket=position.bucket,
        source=position.source,
        user_color=position.user_color,
        maia_rating=maia_rating,
        initial_fen=position.fen,
        fen=position.fen,
        moves=[],
        status="active",
        start_eval_cp=position.eval_cp,
        clock_seconds=clock_seconds,
        clock_left=clock_seconds,
    )


def play_move(
    connection: sqlite3.Connection,
    *,
    session_id: int,
    user_id: int,
    move_uci: str,
    move_selector: MoveSelector,
    eval_fn: EvalFn | None = None,
) -> ArenaState:
    """Apply the user's move, then the opponent's reply.

    Raises :class:`server.opponent.OpponentUnavailable` when no engine answers;
    nothing has been saved at that point, so the same move can be retried.
    """

    row = _load(connection, session_id, user_id)
    board = _rebuild(str(row["initial_fen"]), _decode(row["move_list"]))
    moves = _decode(row["move_list"])
    user_color = str(row["user_color"])
    user_turn = chess.WHITE if user_color == "w" else chess.BLACK

    if board.turn != user_turn:
        raise ValueError("It is not your turn")
    if _out_of_time(row):
        return _flagged(connection, row, board, moves)
    left = _clock_left(row)
    try:
        move = chess.Move.from_uci(move_uci)
    except ValueError as exc:
        raise ValueError(f"Unparseable move: {move_uci}") from exc
    if move not in board.legal_moves:
        raise ValueError(f"Illegal move: {move_uci}")

    moves.append(move.uci())
    board.push(move)

    result = _result_for(board, user_color)
    if result is not None:
        return _finish(connection, row, board, moves, result, clock_left=left,
                       end_eval_cp=_safe_eval(eval_fn, board, user_color))

    reply = opponent_move(move_selector, board, int(row["maia_rating"]))
    maia_uci = reply.uci
    moves.append(maia_uci)
    board.push(reply.move)

    result = _result_for(board, user_color)
    if result is not None:
        return _finish(connection, row, board, moves, result, clock_left=left,
                       end_eval_cp=_safe_eval(eval_fn, board, user_color))

    # The opponent thought on nobody's clock.
    clock = {} if left is None else {"clock_left": left, "clock_since": time.time()}
    _persist(connection, session_id, board, moves, **clock)
    return ArenaState(
        session_id=session_id,
        bucket=str(row["bucket"]),
        source=str(row["source"]),
        user_color=user_color,
        maia_rating=int(row["maia_rating"]),
        initial_fen=str(row["initial_fen"]),
        fen=board.fen(),
        moves=moves,
        status="active",
        start_eval_cp=row["start_eval_cp"],
        takebacks=int(row["takebacks"] or 0),
        last_move_uci=move.uci(),
        maia_move_uci=maia_uci,
        engine=reply.engine,
        clock_seconds=row["clock_seconds"],
        clock_left=left,
    )


def _safe_eval(
    eval_fn: EvalFn | None, board: chess.Board, user_color: str
) -> int | None:
    if eval_fn is None:
        return None
    try:
        white_cp = eval_fn(board.fen())
    except Exception:  # noqa: BLE001 — the game continues without an evaluation
        logger.exception("arena evaluation failed")
        return None
    if white_cp is None:
        return None
    return _user_pov(int(white_cp), user_color)


def takeback(
    connection: sqlite3.Connection, *, session_id: int, user_id: int
) -> ArenaState:
    """Undo back to the user's previous turn — both their move and Maia's reply.

    This is a learning mode, so takebacks are free and unlimited; they are
    counted and shown on the result so a game full of them reads honestly.
    """

    row = _load(connection, session_id, user_id)
    moves = _decode(row["move_list"])
    if row["clock_seconds"] is not None:
        raise ValueError("There are no takebacks on the clock")
    if not moves:
        raise ValueError("No moves to take back")

    user_color = str(row["user_color"])
    user_turn = chess.WHITE if user_color == "w" else chess.BLACK
    initial_fen = str(row["initial_fen"])

    trimmed = moves[:]
    while trimmed:
        trimmed.pop()
        board = _rebuild(initial_fen, trimmed)
        if board.turn == user_turn:
            break

    board = _rebuild(initial_fen, trimmed)
    takebacks = int(row["takebacks"] or 0) + 1
    _persist(connection, session_id, board, trimmed, takebacks=takebacks)
    return ArenaState(
        session_id=session_id,
        bucket=str(row["bucket"]),
        source=str(row["source"]),
        user_color=user_color,
        maia_rating=int(row["maia_rating"]),
        initial_fen=initial_fen,
        fen=board.fen(),
        moves=trimmed,
        status="active",
        start_eval_cp=row["start_eval_cp"],
        takebacks=takebacks,
    )


def offer_draw(
    connection: sqlite3.Connection,
    *,
    session_id: int,
    user_id: int,
    eval_fn: EvalFn | None = None,
    constants: EndgameConstants | None = None,
) -> ArenaState:
    """Offer a draw. Maia accepts only when it is not winning.

    This is the mode's teaching mechanism, so the decline path deliberately
    leaves the game running: a position you threw away is one you have to keep
    playing.
    """

    constants = constants or EndgameConstants.load()
    row = _load(connection, session_id, user_id)
    moves = _decode(row["move_list"])
    board = _rebuild(str(row["initial_fen"]), moves)
    user_color = str(row["user_color"])
    if _out_of_time(row):
        return _flagged(connection, row, board, moves)
    left = _clock_left(row)

    user_eval = _safe_eval(eval_fn, board, user_color)
    maia_eval = None if user_eval is None else -user_eval

    verdict = draw_offer_verdict(
        maia_eval_cp=maia_eval, plies_played=len(moves), constants=constants
    )
    connection.execute(
        # Deciding on the offer is not on the player's clock either.
        "UPDATE endgame_sessions SET draw_offers = draw_offers + 1, "
        "clock_left = ?, clock_since = ? WHERE id = ?",
        (left, None if left is None else time.time(), session_id),
    )
    connection.commit()

    if verdict.accepted:
        return _finish(
            connection, row, board, moves, "draw",
            end_eval_cp=user_eval, message_override=verdict.message, clock_left=left,
        )

    return ArenaState(
        session_id=session_id,
        bucket=str(row["bucket"]),
        source=str(row["source"]),
        user_color=user_color,
        maia_rating=int(row["maia_rating"]),
        initial_fen=str(row["initial_fen"]),
        fen=board.fen(),
        moves=moves,
        status="active",
        message=verdict.message,
        start_eval_cp=row["start_eval_cp"],
        takebacks=int(row["takebacks"] or 0),
        clock_seconds=row["clock_seconds"],
        clock_left=left,
    )


def flag(connection: sqlite3.Connection, *, session_id: int, user_id: int) -> ArenaState | None:
    """The page's clock reached zero. ``None`` when the server's has not yet."""

    row = _load(connection, session_id, user_id)
    moves = _decode(row["move_list"])
    # The grace is for a move on its way; nothing is on its way here.
    if row["clock_seconds"] is None or _clock_left(row):
        return None
    return _flagged(connection, row, _rebuild(str(row["initial_fen"]), moves), moves)


def resign(
    connection: sqlite3.Connection,
    *,
    session_id: int,
    user_id: int,
    eval_fn: EvalFn | None = None,
) -> ArenaState:
    row = _load(connection, session_id, user_id)
    moves = _decode(row["move_list"])
    board = _rebuild(str(row["initial_fen"]), moves)
    return _finish(
        connection, row, board, moves, "loss",
        end_eval_cp=_safe_eval(eval_fn, board, str(row["user_color"])),
    )


def active_session(
    connection: sqlite3.Connection, user_id: int
) -> ArenaState | None:
    row = connection.execute(
        "SELECT * FROM endgame_sessions WHERE user_id = ? AND status = 'active' "
        "ORDER BY id DESC LIMIT 1",
        (user_id,),
    ).fetchone()
    if row is None:
        return None
    moves = _decode(row["move_list"])
    return ArenaState(
        session_id=int(row["id"]),
        bucket=str(row["bucket"]),
        source=str(row["source"]),
        user_color=str(row["user_color"]),
        maia_rating=int(row["maia_rating"]),
        initial_fen=str(row["initial_fen"]),
        fen=str(row["fen"]),
        moves=moves,
        status="active",
        start_eval_cp=row["start_eval_cp"],
        takebacks=int(row["takebacks"] or 0),
        clock_seconds=row["clock_seconds"],
        clock_left=_clock_left(row),
    )


def summary(connection: sqlite3.Connection, user_id: int) -> dict[str, Any]:
    """Per-bucket record, so "I cannot convert rook endings" becomes visible."""

    rows = connection.execute(
        "SELECT bucket, result, outcome, passed, clock_seconds, clock_left "
        "FROM endgame_results WHERE user_id = ?",
        (user_id,),
    ).fetchall()
    timed = [r for r in rows if r["clock_seconds"] is not None]

    per_bucket: dict[str, dict[str, Any]] = {
        bucket: {"played": 0, "passed": 0, "win": 0, "draw": 0, "loss": 0}
        for bucket in BUCKETS
    }
    for row in rows:
        bucket = str(row["bucket"])
        if bucket not in per_bucket:
            continue
        entry = per_bucket[bucket]
        entry["played"] += 1
        entry["passed"] += 1 if row["passed"] else 0
        result = str(row["result"])
        if result in entry:
            entry[result] += 1

    for entry in per_bucket.values():
        entry["pass_rate"] = (
            round(entry["passed"] / entry["played"], 3) if entry["played"] else None
        )

    return {
        "played": len(rows),
        "passed": sum(1 for r in rows if r["passed"]),
        "buckets": per_bucket,
        "clock": {
            "played": len(timed),
            "passed": sum(1 for r in timed if r["passed"]),
            "ran_out": sum(1 for r in timed if not r["clock_left"] and r["result"] != "win"),
        },
    }


def recent_results(
    connection: sqlite3.Connection, user_id: int, limit: int = 10
) -> list[dict[str, Any]]:
    rows = connection.execute(
        "SELECT bucket, source, maia_rating, result, outcome, passed, plies, "
        "takebacks, start_eval_cp, end_eval_cp, created_at "
        "FROM endgame_results WHERE user_id = ? ORDER BY id DESC LIMIT ?",
        (user_id, limit),
    ).fetchall()
    return [dict(row) for row in rows]


__all__ = [
    "OWN_GAMES",
    "PUZZLES",
    "STUDIES",
    "ArenaPosition",
    "ArenaState",
    "active_session",
    "build_pgn",
    "candidates_from_own_games",
    "candidates_from_puzzles",
    "flag",
    "load_studies",
    "offer_draw",
    "pick_position",
    "play_move",
    "recent_results",
    "resign",
    "start_session",
    "summary",
    "takeback",
]
