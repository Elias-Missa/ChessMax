"""Attempt grading.

Tactical puzzles (`source = 'lichess_puzzle'`) are graded by **step-driven
exact solution match**. Each Lichess puzzle's `solution_moves` is a UCI
sequence alternating user-move / opponent-forced-response. The client tracks
`step` and submits one user move at a time; the server validates against
`solution_moves[step]` and either:

- returns ``status="continue"`` with the opponent's auto-reply if there are
  more user moves to play, or
- returns ``status="solved"`` (last user move matched, puzzle complete), or
- returns ``status="failed"`` (wrong move).

A correct tactical move never needs Stockfish to be graded. A move that is *not*
the listed one is checked before it is failed: any move that gives mate is
accepted, and so is a move the engine finds just as winning. Every finished
attempt then reports what the engine thinks of the move that was played, listed
or not: the eval before it, the eval after it, the loss in win-probability
points, the grade that loss earns, and the line that follows from it.

Quiet positions use one-shot Stockfish grading: ``status="graded"``,
``multipv=3`` so the response includes the top three candidate lines + evals.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

import chess

from core.evaluation import delta_w, win_prob_cp
from core.grading import GOOD_MAX, label_for_loss
from server.engine import MATE_SCORE_CP, analyze


logger = logging.getLogger(__name__)

TACTICAL_MISS_EVAL_LOSS = 999.0
QUIET_MULTIPV = 3
REFUTATION_DEPTH = 12
# An unlisted tactical move is "just as good" when the position is winning and
# stays within this much of the engine's best, in win-probability points. It was
# 2.0, the "excellent" cut-off; sensible second choices were failing. A PLACEHOLDER
# at the "good" cut-off until attempts show where sound alternatives really land.
EQUAL_WIN_MIN_CP = 200
EQUAL_WIN_MAX_LOSS = GOOD_MAX
EQUAL_WIN_DEPTH = 16
# The line played is shown this many plies deep, the move itself included.
PLAYED_LINE_PLIES = 5
# What a tactical miss is stored as when no engine could grade it.
TACTICAL_MISS_WIN_LOSS = 100.0

Status = Literal["continue", "solved", "failed", "graded"]
TERMINAL_STATUSES: tuple[Status, ...] = ("solved", "failed", "graded")

Analysis = dict[str, list[dict[str, Any]]]
AnalysisFn = Callable[..., Analysis]


@dataclass(frozen=True)
class AttemptOutcome:
    status: Status
    eval_loss: float
    grade: str
    best_move: str | None              # SAN, for display (terminal statuses only)
    best_move_uci: str | None          # UCI, for DB persistence on terminal
    best_eval: float
    solution_line: str | None          # SAN, for display
    actual_score: int                  # 1/0 — only meaningful on terminal
    can_play_out: bool
    solved: bool
    opponent_move_uci: str | None      # set when there's an auto-reply (continue or solved)
    opponent_move_san: str | None
    next_step: int | None              # set on continue
    top_lines: list[dict[str, Any]] | None  # quiet (graded) only
    refutation_uci: str | None         # engine's best response to a bad user move
    refutation_san: str | None
    win_loss: float | None = None
    alternative: bool = False          # solved with a move the puzzle does not list
    # The engine's view of the move played, from the solver's side, in centipawns.
    eval_before: float | None = None
    eval_after: float | None = None
    played_line: str | None = None     # SAN: the move and what follows it
    played_pv: tuple[str, ...] = ()    # the same line in UCI, for the board

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL_STATUSES


def evaluate_attempt(
    position: dict[str, Any],
    user_move: str,
    analyzer: AnalysisFn = analyze,
    step: int = 0,
) -> AttemptOutcome:
    """Grade an attempt. Tactical → solution match (no engine). Quiet → Stockfish."""

    start_board = chess.Board(str(position["fen"]))

    if position.get("classification") == "tactical":
        solution_uci = (position.get("solution_moves") or "").split()
        if not solution_uci:
            raise RuntimeError("Tactical position has no solution_moves")
        if step < 0 or step >= len(solution_uci):
            raise ValueError(f"step {step} out of range for solution length {len(solution_uci)}")

        # Replay solution prefix to get to the position where the user is moving.
        board = start_board.copy()
        for i in range(step):
            board.push(chess.Move.from_uci(solution_uci[i]))

        move = chess.Move.from_uci(user_move)
        if move not in board.legal_moves:
            raise ValueError(f"Illegal move for position: {user_move}")

        return grade_tactical(board, move, position, step, start_board, solution_uci, analyzer)

    move = chess.Move.from_uci(user_move)
    if move not in start_board.legal_moves:
        raise ValueError(f"Illegal move for position: {user_move}")
    return grade_quiet(start_board, move, position, analyzer)


def grade_tactical(
    board: chess.Board,
    user_move: chess.Move,
    position: dict[str, Any],
    step: int,
    start_board: chess.Board,
    solution_uci: list[str],
    analyzer: AnalysisFn,
) -> AttemptOutcome:
    expected = chess.Move.from_uci(solution_uci[step])
    expected_san = board.san(expected)
    best_eval = float(position.get("best_eval") or 0.0)
    full_solution_san = uci_line_to_san(start_board, solution_uci)

    # Wrong move — fail immediately. Ask the engine what it would play in
    # response so the UI can show "if you played that, the opponent plays X".
    if user_move != expected:
        after_user = board.copy()
        after_user.push(user_move)
        if after_user.is_checkmate():
            return _solved_differently(board, user_move, best_eval, analyzer)
        reply = _analyse_quietly(analyzer, after_user, REFUTATION_DEPTH)
        if _just_as_winning(board, user_move, reply, analyzer):
            return _solved_differently(board, user_move, best_eval, analyzer)
        refutation_uci, refutation_san = _refutation(after_user, reply)
        judged = _judge(board, user_move, analyzer)
        return AttemptOutcome(
            status="failed",
            eval_loss=TACTICAL_MISS_EVAL_LOSS if judged.eval_loss is None else judged.eval_loss,
            grade=judged.grade or "blunder",
            best_move=expected_san,
            best_move_uci=solution_uci[step],
            best_eval=best_eval,
            solution_line=full_solution_san,
            actual_score=0,
            can_play_out=not after_user.is_checkmate(),
            solved=False,
            opponent_move_uci=None,
            opponent_move_san=None,
            next_step=None,
            top_lines=None,
            refutation_uci=refutation_uci,
            refutation_san=refutation_san,
            win_loss=TACTICAL_MISS_WIN_LOSS if judged.win_loss is None else judged.win_loss,
            eval_before=judged.eval_before,
            eval_after=judged.eval_after,
            played_line=judged.played_line,
            played_pv=judged.played_pv,
        )

    # Match — push user move, then auto-reply if there's an opponent response.
    after_user = board.copy()
    after_user.push(user_move)

    has_opp_reply = step + 1 < len(solution_uci)
    if has_opp_reply:
        opp_uci = solution_uci[step + 1]
        opp_move = chess.Move.from_uci(opp_uci)
        opp_san = after_user.san(opp_move)
        after_opp = after_user.copy()
        after_opp.push(opp_move)
        next_step = step + 2
    else:
        opp_uci = None
        opp_san = None
        after_opp = after_user
        next_step = step + 1

    is_complete = next_step >= len(solution_uci)

    if is_complete:
        judged = _judge(board, user_move, analyzer)
        return AttemptOutcome(
            status="solved",
            eval_loss=0.0,
            grade="best",
            best_move=expected_san,
            best_move_uci=solution_uci[step],
            best_eval=best_eval,
            solution_line=full_solution_san,
            actual_score=1,
            can_play_out=not after_opp.is_checkmate(),
            solved=True,
            opponent_move_uci=opp_uci,
            opponent_move_san=opp_san,
            next_step=None,
            top_lines=None,
            refutation_uci=None,
            refutation_san=None,
            win_loss=0.0,
            eval_before=judged.eval_before,
            eval_after=judged.eval_after,
            played_line=judged.played_line,
            played_pv=judged.played_pv,
        )

    return AttemptOutcome(
        status="continue",
        eval_loss=0.0,
        grade="best",
        best_move=None,
        best_move_uci=None,
        best_eval=best_eval,
        solution_line=None,
        actual_score=0,
        can_play_out=False,
        solved=False,
        opponent_move_uci=opp_uci,
        opponent_move_san=opp_san,
        next_step=next_step,
        top_lines=None,
        refutation_uci=None,
        refutation_san=None,
    )


def grade_quiet(
    board: chess.Board,
    user_move: chess.Move,
    position: dict[str, Any],
    analyzer: AnalysisFn,
) -> AttemptOutcome:
    original_analysis = analyzer(board.fen(), depth=18, multipv=QUIET_MULTIPV)
    top_moves = original_analysis.get("top_moves", [])
    if not top_moves:
        raise RuntimeError("Engine returned no analysis for original position")

    top_lines = _describe_lines(board, top_moves)
    best = top_moves[0]
    best_eval = float(best["eval"])
    best_move_uci = str(best["move"])
    best_move_san = top_lines[0]["move_san"]

    played_san = board.san(user_move)
    board.push(user_move)
    resulting_moves: list[dict[str, Any]] = []
    if board.is_checkmate():
        user_eval_after = float(MATE_SCORE_CP)
    elif board.is_game_over(claim_draw=True):
        user_eval_after = 0.0  # same draw policy as Practice
    else:
        resulting_moves = analyzer(board.fen(), depth=18, multipv=1)["top_moves"]
        if not resulting_moves:
            raise RuntimeError("Engine returned no analysis for resulting position")
        user_eval_after = -float(resulting_moves[0]["eval"])
    eval_loss = max(0.0, best_eval - user_eval_after)
    if user_move.uci() == best_move_uci:
        # Two searches of one line differ a little; that is not the player's loss.
        eval_loss = 0.0
    best_played = user_move.uci() == best_move_uci or board.is_checkmate()
    loss = 0.0 if best_played else delta_w(win_prob_cp(best_eval), win_prob_cp(user_eval_after))
    grade = label_for_loss(loss, played_best=best_played)
    solved = loss <= GOOD_MAX

    solution_san = None
    if position.get("solution_moves"):
        solution_san = uci_line_to_san(
            chess.Board(str(position["fen"])),
            position["solution_moves"].split(),
        )

    refutation_uci, refutation_san = _refutation(
        board, resulting_moves[0] if resulting_moves and not solved else None
    )

    return AttemptOutcome(
        status="graded",
        win_loss=loss,
        eval_loss=eval_loss,
        grade=grade,
        best_move=best_move_san,
        best_move_uci=best_move_uci,
        best_eval=best_eval,
        solution_line=solution_san,
        actual_score=1 if solved else 0,
        can_play_out=not board.is_game_over(claim_draw=True),
        solved=solved,
        opponent_move_uci=None,
        opponent_move_san=None,
        next_step=None,
        top_lines=top_lines,
        refutation_uci=refutation_uci,
        refutation_san=refutation_san,
        eval_before=best_eval,
        eval_after=user_eval_after,
        played_line=_with_reply(board, played_san, resulting_moves),
        played_pv=(user_move.uci(), *_reply_pv(resulting_moves)),
    )


def reveal_answer(
    position: dict[str, Any], analyzer: AnalysisFn = analyze, step: int = 0
) -> AttemptOutcome:
    """The answer for somebody who gave up: a miss with nothing played."""

    start = chess.Board(str(position["fen"]))
    board = start.copy()
    solution = (position.get("solution_moves") or "").split()
    lines = None
    if position.get("classification") == "tactical" and step < len(solution):
        for uci in solution[:step]:
            board.push_uci(uci)
        best = chess.Move.from_uci(solution[step])
    else:
        top = analyzer(start.fen(), depth=18, multipv=QUIET_MULTIPV).get("top_moves", [])
        if not top:
            raise RuntimeError("Engine returned no analysis for this position")
        best = chess.Move.from_uci(str(top[0]["move"]))
        lines = _describe_lines(start, top)
    return AttemptOutcome(
        status="failed",
        eval_loss=TACTICAL_MISS_EVAL_LOSS,
        grade="revealed",
        best_move=board.san(best),
        best_move_uci=best.uci(),
        best_eval=float(position.get("best_eval") or 0.0),
        solution_line=uci_line_to_san(start, solution) if solution else None,
        actual_score=0,
        can_play_out=False,
        solved=False,
        opponent_move_uci=None,
        opponent_move_san=None,
        next_step=None,
        top_lines=lines,
        refutation_uci=None,
        refutation_san=None,
    )


def _describe_lines(board: chess.Board, top_moves: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for line in top_moves:
        uci = str(line["move"])
        pv = [str(m) for m in line.get("pv") or [uci]]
        out.append({
            "move_san": board.san(chess.Move.from_uci(uci)),
            "eval_cp": int(line["eval"]),
            "pv_san": uci_line_to_san(board, pv),
        })
    return out


def _analyse_quietly(
    analyzer: AnalysisFn, board: chess.Board, depth: int
) -> dict[str, Any] | None:
    """The engine's top line, or ``None``; a puzzle must not need an engine."""

    if board.is_game_over():
        return None
    try:
        top = analyzer(board.fen(), depth=depth, multipv=1).get("top_moves", [])
    except Exception:  # noqa: BLE001 — logged; the attempt is still graded
        logger.exception("puzzle follow-up analysis failed")
        return None
    return top[0] if top else None


def _just_as_winning(
    board: chess.Board,
    move: chess.Move,
    reply: dict[str, Any] | None,
    analyzer: AnalysisFn,
) -> bool:
    """Is an unlisted move as good as the engine's best in a won position?

    The shallow reply filters first, so the usual wrong move costs no extra
    search. A candidate that survives is compared with the best move at one
    depth, because two depths differ by more than the margin being tested.
    """

    if reply is None or -float(reply["eval"]) < EQUAL_WIN_MIN_CP:
        return False
    after = board.copy()
    after.push(move)
    best = _analyse_quietly(analyzer, board, EQUAL_WIN_DEPTH)
    answer = _analyse_quietly(analyzer, after, EQUAL_WIN_DEPTH)
    if best is None or answer is None:
        return False
    best_cp, played_cp = float(best["eval"]), -float(answer["eval"])
    if min(best_cp, played_cp) < EQUAL_WIN_MIN_CP:
        return False
    # Win probability is flat out at mate scores; a forced mate traded for a
    # merely winning position is a miss even though both round to 100%.
    if best_cp >= MATE_SCORE_CP / 2 > played_cp:
        return False
    return delta_w(win_prob_cp(best_cp), win_prob_cp(played_cp)) <= EQUAL_WIN_MAX_LOSS


@dataclass(frozen=True)
class Judgement:
    """What the engine makes of one move. Every field is ``None`` without an engine."""

    eval_before: float | None = None
    eval_after: float | None = None
    eval_loss: float | None = None
    win_loss: float | None = None
    grade: str | None = None
    played_line: str | None = None
    played_pv: tuple[str, ...] = ()


def _judge(board: chess.Board, move: chess.Move, analyzer: AnalysisFn) -> Judgement:
    """Grade ``move`` in ``board`` the way the review grades a move.

    The loss is measured against the engine's best at one depth, in
    win-probability points, and named by ``core.grading``. The engine's own first
    choice is ``best``. With no engine the move is still shown, ungraded.
    """

    played_san = board.san(move)
    after = board.copy()
    after.push(move)
    if after.is_checkmate():
        return Judgement(
            eval_after=float(MATE_SCORE_CP), win_loss=0.0, grade="best",
            played_line=played_san, played_pv=(move.uci(),),
        )
    try:
        before = analyzer(board.fen(), depth=EQUAL_WIN_DEPTH, multipv=1).get("top_moves", [])
        reply = (
            [] if after.is_game_over(claim_draw=True)
            else analyzer(after.fen(), depth=EQUAL_WIN_DEPTH, multipv=1).get("top_moves", [])
        )
    except Exception:  # noqa: BLE001 — logged; the attempt is still graded
        logger.exception("grading the move played failed")
        return Judgement(played_line=played_san, played_pv=(move.uci(),))
    if not before or (not reply and not after.is_game_over(claim_draw=True)):
        return Judgement(played_line=played_san, played_pv=(move.uci(),))

    eval_before = float(before[0]["eval"])
    eval_after = -float(reply[0]["eval"]) if reply else 0.0
    played_best = str(before[0]["move"]) == move.uci()
    loss = 0.0 if played_best else delta_w(win_prob_cp(eval_before), win_prob_cp(eval_after))
    return Judgement(
        eval_before=eval_before,
        eval_after=eval_after,
        eval_loss=0.0 if played_best else max(0.0, eval_before - eval_after),
        win_loss=loss,
        grade=label_for_loss(loss, played_best=played_best),
        played_line=_with_reply(after, played_san, reply),
        played_pv=(move.uci(), *_reply_pv(reply)),
    )


def _reply_pv(reply: list[dict[str, Any]] | dict[str, Any] | None) -> tuple[str, ...]:
    row = reply[0] if isinstance(reply, list) and reply else reply
    if not isinstance(row, dict):
        return ()
    pv = [str(m) for m in row.get("pv") or [row.get("move")]]
    return tuple(m for m in pv if m and m != "None")[: PLAYED_LINE_PLIES - 1]


def _with_reply(
    after: chess.Board, played_san: str, reply: list[dict[str, Any]] | dict[str, Any] | None
) -> str:
    rest = uci_line_to_san(after, list(_reply_pv(reply)))
    return f"{played_san} {rest}".strip()


def _solved_differently(
    board: chess.Board, move: chess.Move, best_eval: float, analyzer: AnalysisFn
) -> AttemptOutcome:
    after = board.copy()
    san = after.san(move)
    after.push(move)
    judged = _judge(board, move, analyzer)
    return AttemptOutcome(
        status="solved",
        eval_loss=0.0,
        grade=judged.grade or "best",
        best_move=san,
        best_move_uci=move.uci(),
        best_eval=best_eval,
        solution_line=san,
        actual_score=1,
        can_play_out=not after.is_game_over(),
        solved=True,
        opponent_move_uci=None,
        opponent_move_san=None,
        next_step=None,
        top_lines=None,
        refutation_uci=None,
        refutation_san=None,
        alternative=True,
        win_loss=judged.win_loss,
        eval_before=judged.eval_before,
        eval_after=judged.eval_after,
        played_line=judged.played_line or san,
        played_pv=judged.played_pv,
    )


def _refutation(
    board: chess.Board, reply: dict[str, Any] | None
) -> tuple[str | None, str | None]:
    """What the opponent does about a wrong move, as (uci, san)."""

    if reply is None:
        return None, None
    uci = str(reply["move"])
    try:
        return uci, board.san(chess.Move.from_uci(uci))
    except (ValueError, AssertionError):
        return None, None


def uci_line_to_san(board: chess.Board, uci_moves: list[str]) -> str:
    """Convert a UCI move sequence to a SAN string, playing on a board copy."""

    working = board.copy()
    sans: list[str] = []
    for uci in uci_moves:
        try:
            move = chess.Move.from_uci(uci)
        except ValueError:
            break
        if move not in working.legal_moves:
            break
        sans.append(working.san(move))
        working.push(move)
    return " ".join(sans)
