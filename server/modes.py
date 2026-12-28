"""Training-mode logic: eval-hold, defense gym, guessing, forced lines.

All four modes are built on two shared utilities:

- :func:`server.replies.engine_reply` — the one engine-reply service
  (best / top-N sample / Maia).
- :func:`server.evalcheck.check_eval_drop` — the one eval-delta checker.

Eval-hold and the defense gym share a single "hold session" state machine
(:func:`start_hold_session` / :func:`play_hold_move`); they differ only in
how a candidate position is picked and in the per-move fail criterion:

- ``evalhold``: fail when a single move gives up more than ``threshold_win``
  points of win probability versus the engine's best move.
- ``defense``: start from a worse position (~ -1 to -2) and fail when the win
  probability falls more than ``threshold_win`` points below the start.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from typing import Any, Callable, Literal

import chess

from core.evaluation import to_white, win_prob_cp
from server.engine import analyze
from server.evalcheck import EvalCheck, check_eval_drop, position_eval_cp
from server.grading import uci_line_to_san
from server.opponent import opponent_move
from server.position_bank import position_eval, random_positions
from server.replies import engine_reply
from server.tries import note

HoldMode = Literal["evalhold", "defense"]
HOLD_MODES: tuple[HoldMode, ...] = ("evalhold", "defense")

DEFAULT_HOLD_MOVES = 5
DEFAULT_DEFENSE_MOVES = 6
# How much a move may cost, in win-probability points. PLACEHOLDER steps.
STRICTNESS: dict[str, float] = {"forgiving": 15.0, "normal": 10.0, "strict": 5.0}
DEFAULT_THRESHOLD_WIN = STRICTNESS["normal"]

# Defense gym eval band (mover POV): "roughly -1 to -2".
DEFENSE_BAND_CP = (-260, -75)
DEFENSE_SCAN_LIMIT = 10
# Positions kept scored in advance, so starting a session costs no search.
DEFENSE_POOL_TARGET = 12
DEFENSE_EVAL_DEPTH = 12

# Win-probability points a deviation from the forced line may cost. The
# opponent's replies are held tighter: they have to be near-best to count.
FORCED_TOLERANCE_WIN = 5.0
FORCED_OPPONENT_TOLERANCE_WIN = 3.0
FORCED_DEPTH = 12

GUESS_EVAL_CLAMP_CP = 800

Analysis = dict[str, list[dict[str, Any]]]
AnalysisFn = Callable[..., Analysis]
ReplyFn = Callable[..., tuple[str | None, str]]


# --------------------------------------------------------------------------- #
# Position picking                                                            #
# --------------------------------------------------------------------------- #


def pick_random_position(
    connection: sqlite3.Connection,
    *,
    classification: str | None = None,
) -> sqlite3.Row | None:
    if classification:
        rows = random_positions(connection, "classification = ?", (classification,))
    else:
        rows = random_positions(connection)
    return rows[0] if rows else None


def pick_quietish_position(connection: sqlite3.Connection) -> sqlite3.Row | None:
    """Quiet positions first; fall back to anything in the bank."""

    return (
        pick_random_position(connection, classification="quiet")
        or pick_random_position(connection)
    )


@dataclass(frozen=True)
class DefenseStart:
    position: sqlite3.Row
    fen: str
    eval_cp: int | None


def _defense_start(position: sqlite3.Row, eval_cp: int) -> DefenseStart | None:
    """This bank position as a defence exercise, or ``None``.

    Bank positions are mostly level or good for the side to move. One that is
    good for them is a fair defence for the *other* side once the best move has
    been played, so both chairs are considered.
    """

    low, high = DEFENSE_BAND_CP
    if low <= eval_cp <= high:
        return DefenseStart(position, str(position["fen"]), eval_cp)
    if not low <= -eval_cp <= high:
        return None
    board = chess.Board(str(position["fen"]))
    best = str(position["solution_moves"] or position["best_move"] or "").split()[:1]
    try:
        move = chess.Move.from_uci(best[0])
    except (IndexError, ValueError):
        return None
    if move not in board.legal_moves:
        return None
    board.push(move)
    if board.is_game_over():
        return None
    return DefenseStart(position, board.fen(), -eval_cp)


def pick_defense_position(
    connection: sqlite3.Connection,
    *,
    analyzer: AnalysisFn = analyze,
    scan_limit: int = DEFENSE_SCAN_LIMIT,
) -> DefenseStart | None:
    """A position the mover is worse in but not lost.

    Scored positions come first and cost no search (see
    :func:`warm_defense_pool`). Otherwise a few unscored ones are evaluated now;
    if none fits, the worst known position is used so the mode always starts.
    """

    low, high = DEFENSE_BAND_CP
    cached = connection.execute(
        """
        SELECT p.*, pe.eval_cp AS cached_eval
        FROM position_evals pe JOIN positions p ON p.id = pe.position_id
        WHERE pe.eval_cp BETWEEN ? AND ? OR -pe.eval_cp BETWEEN ? AND ?
        ORDER BY RANDOM() LIMIT 20
        """,
        (low, high, low, high),
    ).fetchall()
    for row in cached:
        start = _defense_start(row, int(row["cached_eval"]))
        if start is not None:
            return start

    for row in _unscored_positions(connection, scan_limit):
        eval_cp = position_eval(connection, row, analyzer, depth=DEFENSE_EVAL_DEPTH)
        start = None if eval_cp is None else _defense_start(row, eval_cp)
        if start is not None:
            return start

    worst = connection.execute(
        """
        SELECT p.*, pe.eval_cp AS cached_eval
        FROM position_evals pe JOIN positions p ON p.id = pe.position_id
        ORDER BY pe.eval_cp ASC LIMIT 1
        """,
    ).fetchone()
    if worst is not None:
        return DefenseStart(worst, str(worst["fen"]), int(worst["cached_eval"]))
    any_row = pick_random_position(connection)
    return None if any_row is None else DefenseStart(any_row, str(any_row["fen"]), None)


def _unscored_positions(connection: sqlite3.Connection, limit: int) -> list[sqlite3.Row]:
    return random_positions(
        connection,
        "NOT EXISTS (SELECT 1 FROM position_evals pe WHERE pe.position_id = positions.id)",
        limit=limit,
    )


def warm_defense_pool(
    connection: sqlite3.Connection, analyzer: AnalysisFn = analyze
) -> int:
    """Score a few more positions if the ready pool is short. Runs after a reply."""

    low, high = DEFENSE_BAND_CP
    ready = int(connection.execute(
        "SELECT COUNT(*) FROM position_evals "
        "WHERE eval_cp BETWEEN ? AND ? OR -eval_cp BETWEEN ? AND ?",
        (low, high, low, high),
    ).fetchone()[0])
    if ready >= DEFENSE_POOL_TARGET:
        return 0
    rows = _unscored_positions(connection, DEFENSE_SCAN_LIMIT)
    return sum(
        position_eval(connection, row, analyzer, depth=DEFENSE_EVAL_DEPTH) is not None
        for row in rows
    )


def pick_forced_position(
    connection: sqlite3.Connection,
    *,
    min_plies: int = 3,
) -> sqlite3.Row | None:
    """Tactical puzzle with a solution of at least ``min_plies`` plies."""

    tactical = "classification = 'tactical' AND solution_moves IS NOT NULL"
    long_enough = (
        f"{tactical} AND "
        "(LENGTH(solution_moves) - LENGTH(REPLACE(solution_moves, ' ', ''))) >= ?"
    )
    rows = random_positions(connection, long_enough, (min_plies - 1,)) or random_positions(
        connection, tactical
    )
    return rows[0] if rows else None


# --------------------------------------------------------------------------- #
# Hold sessions (eval-hold + defense gym)                                     #
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class HoldStartResult:
    session_id: int
    mode: HoldMode
    position_id: int
    fen: str
    user_color: str
    target_moves: int
    threshold_win: float
    baseline_eval_cp: int
    maia_rating: int
    streak: int


@dataclass(frozen=True)
class HoldMoveResult:
    status: str                      # active | passed | failed
    fen: str
    move_list: list[str]
    moves_survived: int
    target_moves: int
    threshold_win: float
    baseline_eval_cp: int
    min_eval_cp: int
    drop_cp: float
    win_loss: float
    played_eval_cp: float
    best_eval_cp: float
    best_move_uci: str | None
    best_move_san: str | None
    reply_uci: str | None
    reply_san: str | None
    engine: str
    detail: str | None
    streak: int


def current_streak(connection: sqlite3.Connection, user_id: int, mode: str) -> int:
    rows = connection.execute(
        "SELECT passed FROM hold_results WHERE user_id = ? AND mode = ? ORDER BY id DESC LIMIT 200",
        (user_id, mode),
    ).fetchall()
    streak = 0
    for row in rows:
        if not int(row["passed"]):
            break
        streak += 1
    return streak


def best_streak(connection: sqlite3.Connection, user_id: int, mode: str) -> int:
    rows = connection.execute(
        "SELECT passed FROM hold_results WHERE user_id = ? AND mode = ? ORDER BY id ASC",
        (user_id, mode),
    ).fetchall()
    best = run = 0
    for row in rows:
        run = run + 1 if int(row["passed"]) else 0
        best = max(best, run)
    return best


def start_hold_session(
    connection: sqlite3.Connection,
    *,
    user_id: int,
    mode: HoldMode,
    target_moves: int,
    threshold_win: float = DEFAULT_THRESHOLD_WIN,
    maia_rating: int,
    analyzer: AnalysisFn = analyze,
) -> HoldStartResult:
    if mode not in HOLD_MODES:
        raise ValueError(f"Unknown hold mode: {mode}")

    cached_eval: int | None = None
    if mode == "defense":
        start = pick_defense_position(connection, analyzer=analyzer)
        if start is None:
            raise ValueError("No positions available")
        position, fen, cached_eval = start.position, start.fen, start.eval_cp
    else:
        position = pick_quietish_position(connection)
        if position is None:
            raise ValueError("No positions available")
        fen = str(position["fen"])
    baseline = (
        cached_eval
        if cached_eval is not None
        else position_eval_cp(fen, analyzer=analyzer)
    )
    user_color = "w" if chess.Board(fen).turn == chess.WHITE else "b"

    _close_stale_hold_sessions(connection, user_id, mode)
    cursor = connection.execute(
        """
        INSERT INTO hold_sessions (
            user_id, mode, position_id, user_color, maia_rating, engine,
            fen, initial_fen, move_list, target_moves, threshold_cp, threshold_win,
            baseline_eval_cp, moves_survived, min_eval_cp, status
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, 'active')
        """,
        (
            user_id,
            mode,
            int(position["id"]),
            user_color,
            maia_rating,
            "stockfish",
            fen,
            fen,
            "[]",
            target_moves,
            threshold_win,
            int(baseline),
            0,
            int(baseline),
        ),
    )
    connection.commit()
    return HoldStartResult(
        session_id=int(cursor.lastrowid),
        mode=mode,
        position_id=int(position["id"]),
        fen=fen,
        user_color=user_color,
        target_moves=target_moves,
        threshold_win=threshold_win,
        baseline_eval_cp=int(baseline),
        maia_rating=maia_rating,
        streak=current_streak(connection, user_id, mode),
    )


def play_hold_move(
    connection: sqlite3.Connection,
    *,
    session_id: int,
    user_id: int,
    move_uci: str,
    analyzer: AnalysisFn = analyze,
    reply_fn: ReplyFn = engine_reply,
) -> HoldMoveResult:
    session = connection.execute(
        "SELECT * FROM hold_sessions WHERE id = ? AND user_id = ? AND status = 'active'",
        (session_id, user_id),
    ).fetchone()
    if session is None:
        raise ValueError("Active session not found")

    mode = str(session["mode"])
    fen = str(session["fen"])
    move_list = _decode_moves(session["move_list"])
    # Replayed so the board has a history; a bare FEN can never see a repetition.
    board = _replay(str(session["initial_fen"]), move_list)
    user_turn = chess.WHITE if str(session["user_color"]) == "w" else chess.BLACK
    if board.turn != user_turn:
        raise ValueError("It is not your turn in this session")

    threshold = float(session["threshold_win"] or DEFAULT_THRESHOLD_WIN)
    baseline = int(session["baseline_eval_cp"])
    target = int(session["target_moves"])

    check = check_eval_drop(fen, move_uci, analyzer=analyzer)
    best_move_san = _safe_san(board, check.best_move_uci)

    if mode == "defense":
        # Defense gym: fail only when the eval collapses below the baseline
        # floor; matching the (already bad) baseline is success.
        start_win = 100 * win_prob_cp(baseline)
        now_win = 100 * win_prob_cp(check.played_eval_cp)
        failed = now_win < start_win - threshold and not check.mate_delivered
        detail_fail = (
            f"Your chances fell from {start_win:.0f}% to {now_win:.0f}% "
            f"(the floor was {max(0.0, start_win - threshold):.0f}%)."
        )
    else:
        failed = check.win_loss > threshold
        detail_fail = (
            f"That move gave up {check.win_loss:.0f} points of winning chances "
            f"(the limit is {threshold:.0f})."
        )

    board.push(chess.Move.from_uci(move_uci))
    move_list.append(move_uci)
    min_eval = min(int(session["min_eval_cp"]), int(check.played_eval_cp))

    if failed:
        return _finish_hold(
            connection, session, board, move_list, check,
            best_move_san=best_move_san, status="failed", detail=detail_fail,
            moves_survived=int(session["moves_survived"]), min_eval=min_eval,
            reply_uci=None, reply_san=None, engine=str(session["engine"]),
        )

    moves_survived = int(session["moves_survived"]) + 1

    if check.game_over:
        passed_detail = (
            "Checkmate — you finished it off." if check.mate_delivered
            else "Drawn — you held the position."
        )
        return _finish_hold(
            connection, session, board, move_list, check,
            best_move_san=best_move_san, status="passed", detail=passed_detail,
            moves_survived=moves_survived, min_eval=min_eval,
            reply_uci=None, reply_san=None, engine=str(session["engine"]),
        )

    if moves_survived >= target:
        return _finish_hold(
            connection, session, board, move_list, check,
            best_move_san=best_move_san, status="passed",
            detail=f"Survived all {target} moves.",
            moves_survived=moves_survived, min_eval=min_eval,
            reply_uci=None, reply_san=None, engine=str(session["engine"]),
        )

    # Raises when no engine answers. Nothing has been committed for this move,
    # so the session keeps its previous position and the user can retry.
    reply = opponent_move(
        lambda at, rating: reply_fn(at, style="maia", maia_rating=rating),
        board,
        int(session["maia_rating"]),
    )
    reply_uci, engine_name = reply.uci, reply.engine
    reply_san = board.san(reply.move)
    board.push(reply.move)
    move_list.append(reply_uci)

    outcome = board.outcome(claim_draw=True)
    if outcome is not None:
        if outcome.winner is not None and outcome.winner != user_turn:
            return _finish_hold(
                connection, session, board, move_list, check,
                best_move_san=best_move_san, status="failed",
                detail="Checkmated by the opponent.",
                moves_survived=moves_survived, min_eval=min_eval,
                reply_uci=reply_uci, reply_san=reply_san, engine=engine_name,
            )
        return _finish_hold(
            connection, session, board, move_list, check,
            best_move_san=best_move_san, status="passed",
            detail="Game over — position held.",
            moves_survived=moves_survived, min_eval=min_eval,
            reply_uci=reply_uci, reply_san=reply_san, engine=engine_name,
        )

    connection.execute(
        """
        UPDATE hold_sessions
        SET fen = ?, move_list = ?, moves_survived = ?, min_eval_cp = ?,
            engine = ?, updated_at = CURRENT_TIMESTAMP
        WHERE id = ?
        """,
        (board.fen(), json.dumps(move_list), moves_survived, min_eval, engine_name, session_id),
    )
    connection.commit()
    return HoldMoveResult(
        status="active",
        fen=board.fen(),
        move_list=move_list,
        moves_survived=moves_survived,
        target_moves=target,
        threshold_win=threshold,
        baseline_eval_cp=baseline,
        min_eval_cp=min_eval,
        drop_cp=check.drop_cp,
        win_loss=round(check.win_loss, 1),
        played_eval_cp=check.played_eval_cp,
        best_eval_cp=check.best_eval_cp,
        best_move_uci=check.best_move_uci,
        best_move_san=best_move_san,
        reply_uci=reply_uci,
        reply_san=reply_san,
        engine=engine_name,
        detail=None,
        streak=current_streak(connection, user_id, mode),
    )


def end_hold_session(
    connection: sqlite3.Connection,
    *,
    session_id: int,
    user_id: int,
) -> dict[str, Any]:
    """Abandon an active session. Counts as a fail (streak resets)."""

    session = connection.execute(
        "SELECT * FROM hold_sessions WHERE id = ? AND user_id = ? AND status = 'active'",
        (session_id, user_id),
    ).fetchone()
    if session is None:
        raise ValueError("Active session not found")
    _record_hold_result(connection, session, passed=False, detail="Abandoned.",
                        moves_survived=int(session["moves_survived"]))
    connection.execute("DELETE FROM hold_sessions WHERE id = ?", (session_id,))
    connection.commit()
    mode = str(session["mode"])
    return {
        "status": "failed",
        "detail": "Abandoned.",
        "streak": current_streak(connection, user_id, mode),
    }


def hold_summary(connection: sqlite3.Connection, user_id: int, mode: str) -> dict[str, Any]:
    row = connection.execute(
        """
        SELECT COUNT(*) AS total, COALESCE(SUM(passed), 0) AS passed
        FROM hold_results WHERE user_id = ? AND mode = ?
        """,
        (user_id, mode),
    ).fetchone()
    return {
        "total": int(row["total"]),
        "passed": int(row["passed"]),
        "streak": current_streak(connection, user_id, mode),
        "best_streak": best_streak(connection, user_id, mode),
    }


def _finish_hold(
    connection: sqlite3.Connection,
    session: sqlite3.Row,
    board: chess.Board,
    move_list: list[str],
    check: EvalCheck,
    *,
    best_move_san: str | None,
    status: str,
    detail: str,
    moves_survived: int,
    min_eval: int,
    reply_uci: str | None,
    reply_san: str | None,
    engine: str,
) -> HoldMoveResult:
    user_id = int(session["user_id"])
    mode = str(session["mode"])
    _record_hold_result(
        connection, session, passed=status == "passed", detail=detail,
        moves_survived=moves_survived,
    )
    connection.execute("DELETE FROM hold_sessions WHERE id = ?", (int(session["id"]),))
    connection.commit()
    return HoldMoveResult(
        status=status,
        fen=board.fen(),
        move_list=move_list,
        moves_survived=moves_survived,
        target_moves=int(session["target_moves"]),
        threshold_win=float(session["threshold_win"] or DEFAULT_THRESHOLD_WIN),
        baseline_eval_cp=int(session["baseline_eval_cp"]),
        min_eval_cp=min_eval,
        drop_cp=check.drop_cp,
        win_loss=round(check.win_loss, 1),
        played_eval_cp=check.played_eval_cp,
        best_eval_cp=check.best_eval_cp,
        best_move_uci=check.best_move_uci,
        best_move_san=best_move_san,
        reply_uci=reply_uci,
        reply_san=reply_san,
        engine=engine,
        detail=detail,
        streak=current_streak(connection, user_id, mode),
    )


def _record_hold_result(
    connection: sqlite3.Connection,
    session: sqlite3.Row,
    *,
    passed: bool,
    detail: str,
    moves_survived: int,
) -> None:
    connection.execute(
        """
        INSERT INTO hold_results (
            user_id, mode, position_id, target_moves, threshold_cp,
            moves_survived, passed, detail
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            int(session["user_id"]),
            str(session["mode"]),
            int(session["position_id"]),
            int(session["target_moves"]),
            int(session["threshold_cp"]),
            moves_survived,
            1 if passed else 0,
            detail,
        ),
    )


def _close_stale_hold_sessions(
    connection: sqlite3.Connection, user_id: int, mode: str
) -> None:
    """Drop a session the player walked away from.

    Not recorded as a loss: opening a new session (or reloading the page) says
    nothing about whether they could have held the last one. Pressing End is
    still a fail.
    """

    connection.execute(
        "DELETE FROM hold_sessions WHERE user_id = ? AND mode = ? AND status = 'active'",
        (user_id, mode),
    )


# --------------------------------------------------------------------------- #
# Forced-depth puzzles                                                        #
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class ForcedVerdict:
    ply: int
    user_uci: str | None
    user_san: str | None
    expected_uci: str | None
    expected_san: str | None
    verdict: str  # match | acceptable | wrong | missing | not_reached
    note: str | None = None


@dataclass(frozen=True)
class ForcedOutcome:
    passed: bool
    matched_plies: int
    total_plies: int
    verdicts: list[ForcedVerdict] = field(default_factory=list)
    solution_san: str = ""
    solution_uci: list[str] = field(default_factory=list)


def validate_forced_line(
    fen: str,
    user_line: list[str],
    solution_line: list[str],
    *,
    analyzer: AnalysisFn = analyze,
    tolerance: float = FORCED_TOLERANCE_WIN,
    opponent_tolerance: float = FORCED_OPPONENT_TOLERANCE_WIN,
    depth: int = FORCED_DEPTH,
) -> ForcedOutcome:
    """Validate a full pre-entered line against the engine's principal play.

    Walks the user's line ply by ply. At each ply the user's move passes if
    it matches the stored solution / engine best move, or if its eval stays
    within ``tolerance`` win points of best (``opponent_tolerance`` for opponent
    replies, which must be near-best to count as "the opponent's best").
    Validation stops at the first wrong ply.

    Once an accepted alternative leaves the stored line, the rest of that line
    describes a game nobody is playing, so later plies are judged against the
    engine's best move in the position actually reached.
    """

    start_board = chess.Board(fen)
    solution_san = uci_line_to_san(start_board, solution_line)
    total = len(solution_line)
    board = start_board.copy()
    verdicts: list[ForcedVerdict] = []
    matched = 0
    failed = False
    diverged = False

    for ply in range(total):
        if diverged and not failed and board.is_game_over():
            total = ply  # the alternative finished the game sooner
            break
        expected_uci: str | None = solution_line[ply]
        if diverged:
            expected_uci = None if failed else _best_move(board, analyzer, depth)
        expected_san = _safe_san(board, expected_uci)
        user_uci = user_line[ply] if ply < len(user_line) else None

        if failed:
            verdicts.append(ForcedVerdict(
                ply=ply, user_uci=user_uci, user_san=None,
                expected_uci=expected_uci, expected_san=expected_san,
                verdict="not_reached",
            ))
            continue

        if user_uci is None:
            failed = True
            verdicts.append(ForcedVerdict(
                ply=ply, user_uci=None, user_san=None,
                expected_uci=expected_uci, expected_san=expected_san,
                verdict="missing", note="Line ended early.",
            ))
            continue

        try:
            user_move = chess.Move.from_uci(user_uci)
        except ValueError:
            user_move = None
        if user_move is None or user_move not in board.legal_moves:
            failed = True
            verdicts.append(ForcedVerdict(
                ply=ply, user_uci=user_uci, user_san=None,
                expected_uci=expected_uci, expected_san=expected_san,
                verdict="wrong", note="Illegal move at this point in the line.",
            ))
            continue

        user_san = board.san(user_move)

        if expected_uci is not None and user_uci == expected_uci:
            verdicts.append(ForcedVerdict(
                ply=ply, user_uci=user_uci, user_san=user_san,
                expected_uci=expected_uci, expected_san=expected_san,
                verdict="match",
            ))
            matched += 1
            board.push(user_move)
            continue

        # Deviation: ask the engine whether the move is close enough to best.
        is_user_ply = ply % 2 == 0
        allowed = tolerance if is_user_ply else opponent_tolerance
        try:
            check = check_eval_drop(
                board.fen(), user_uci, depth=depth, analyzer=analyzer,
            )
            within = check.win_loss <= allowed
        except (RuntimeError, ValueError):
            within = False

        if within:
            verdicts.append(ForcedVerdict(
                ply=ply, user_uci=user_uci, user_san=user_san,
                expected_uci=expected_uci, expected_san=expected_san,
                verdict="acceptable",
                note="Not the main line, but the eval holds.",
            ))
            matched += 1
            diverged = True
            board.push(user_move)
            continue

        failed = True
        verdicts.append(ForcedVerdict(
            ply=ply, user_uci=user_uci, user_san=user_san,
            expected_uci=expected_uci, expected_san=expected_san,
            verdict="wrong",
            note=(
                f"Expected {expected_san}." if expected_san
                else "This move loses the thread."
            ),
        ))

    return ForcedOutcome(
        passed=not failed and matched == total,
        matched_plies=matched,
        total_plies=total,
        verdicts=verdicts,
        solution_san=solution_san,
        solution_uci=list(solution_line),
    )


def _best_move(board: chess.Board, analyzer: AnalysisFn, depth: int) -> str | None:
    try:
        top = analyzer(board.fen(), depth=depth, multipv=1).get("top_moves", [])
    except RuntimeError:
        return None
    return str(top[0]["move"]) if top else None


def record_forced_attempt(
    connection: sqlite3.Connection,
    *,
    user_id: int,
    position_id: int,
    user_line: list[str],
    outcome: ForcedOutcome,
) -> None:
    before = connection.execute(
        "SELECT 1 FROM forced_attempts WHERE user_id = ? AND position_id = ? LIMIT 1",
        (user_id, position_id),
    ).fetchone()
    position = connection.execute(
        "SELECT fen, rating FROM positions WHERE id = ?", (position_id,)
    ).fetchone()
    if before is None and position is not None:
        note(
            connection, user_id, skill="found", source="forced", fen=position["fen"],
            correct=outcome.passed, rating=position["rating"],
        )
    connection.execute(
        """
        INSERT INTO forced_attempts (
            user_id, position_id, user_line, expected_line,
            matched_plies, total_plies, passed
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            user_id,
            position_id,
            " ".join(user_line),
            " ".join(outcome.solution_uci),
            outcome.matched_plies,
            outcome.total_plies,
            1 if outcome.passed else 0,
        ),
    )
    connection.commit()


def forced_summary(connection: sqlite3.Connection, user_id: int) -> dict[str, Any]:
    row = connection.execute(
        """
        SELECT COUNT(*) AS total, COALESCE(SUM(passed), 0) AS passed
        FROM forced_attempts WHERE user_id = ?
        """,
        (user_id,),
    ).fetchone()
    rows = connection.execute(
        "SELECT passed FROM forced_attempts WHERE user_id = ? ORDER BY id DESC LIMIT 200",
        (user_id,),
    ).fetchall()
    streak = 0
    for r in rows:
        if not int(r["passed"]):
            break
        streak += 1
    return {"total": int(row["total"]), "passed": int(row["passed"]), "streak": streak}


# --------------------------------------------------------------------------- #
# Eval + sharpness guessing                                                   #
# --------------------------------------------------------------------------- #


def default_guess_actuals(fen: str) -> dict[str, Any]:
    """Compute the actual eval (white POV) + sharpness for ``fen``.

    Reuses the volatility engine wholesale: one ``compute_volatility`` call
    yields both the best-move eval and the 0-100 sharpness score.
    """

    from chess_vol.server import ENGINE_FACTORY
    from chess_vol.volatility import compute_volatility

    board = chess.Board(fen)
    with ENGINE_FACTORY() as engine:
        result = compute_volatility(board, engine, depth=14, multipv=6)

    mover_eval = int(result.best_eval_cp)
    white_eval = to_white(mover_eval, board.turn)
    sharpness = float(result.score) if result.score is not None else 0.0
    return {
        "actual_eval_cp": white_eval,
        "actual_sharpness": round(sharpness, 1),
        "decided": bool(result.decided),
        "reason": result.reason,
    }


def score_guess(
    connection: sqlite3.Connection,
    *,
    user_id: int,
    position_id: int | None,
    fen: str,
    guessed_eval_cp: int,
    guessed_sharpness: float,
    actuals_fn: Callable[[str], dict[str, Any]] = default_guess_actuals,
) -> dict[str, Any]:
    actuals = actuals_fn(fen)
    actual_eval = int(actuals["actual_eval_cp"])
    actual_sharp = float(actuals["actual_sharpness"])

    clamped_actual = _clamp(actual_eval, -GUESS_EVAL_CLAMP_CP, GUESS_EVAL_CLAMP_CP)
    clamped_guess = _clamp(guessed_eval_cp, -GUESS_EVAL_CLAMP_CP, GUESS_EVAL_CLAMP_CP)
    eval_error = abs(clamped_guess - clamped_actual)
    sharp_error = abs(guessed_sharpness - actual_sharp)

    connection.execute(
        """
        INSERT INTO guess_attempts (
            user_id, position_id, fen, guessed_eval_cp, actual_eval_cp,
            guessed_sharpness, actual_sharpness
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            user_id, position_id, fen, int(guessed_eval_cp), actual_eval,
            float(guessed_sharpness), actual_sharp,
        ),
    )
    connection.commit()

    return {
        "actual_eval_cp": actual_eval,
        "actual_sharpness": actual_sharp,
        "guessed_eval_cp": int(guessed_eval_cp),
        "guessed_sharpness": float(guessed_sharpness),
        "eval_error_cp": eval_error,
        "sharpness_error": round(sharp_error, 1),
        "decided": actuals.get("decided", False),
        "reason": actuals.get("reason"),
    }


def guess_history(
    connection: sqlite3.Connection, user_id: int, limit: int = 200
) -> list[dict[str, Any]]:
    # Newest N attempts, returned oldest-first for charting. A plain ASC LIMIT
    # would forever return the first N attempts ever made.
    rows = connection.execute(
        """
        SELECT * FROM (
            SELECT id, guessed_eval_cp, actual_eval_cp, guessed_sharpness,
                   actual_sharpness, timestamp
            FROM guess_attempts WHERE user_id = ?
            ORDER BY id DESC LIMIT ?
        ) ORDER BY id ASC
        """,
        (user_id, limit),
    ).fetchall()
    return [
        {
            "id": int(r["id"]),
            "guessed_eval_cp": int(r["guessed_eval_cp"]),
            "actual_eval_cp": int(r["actual_eval_cp"]),
            "guessed_sharpness": float(r["guessed_sharpness"]),
            "actual_sharpness": float(r["actual_sharpness"]),
            "timestamp": r["timestamp"],
        }
        for r in rows
    ]


# --------------------------------------------------------------------------- #
# Small helpers                                                               #
# --------------------------------------------------------------------------- #


def _decode_moves(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return []
    return [str(m) for m in data if isinstance(m, str)] if isinstance(data, list) else []


def _replay(initial_fen: str, moves: list[str]) -> chess.Board:
    board = chess.Board(initial_fen)
    for uci in moves:
        board.push(chess.Move.from_uci(uci))
    return board


def _safe_san(board: chess.Board, uci: str | None) -> str | None:
    if not uci:
        return None
    try:
        move = chess.Move.from_uci(uci)
        if move not in board.legal_moves:
            return None
        return board.san(move)
    except ValueError:
        return None


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))
