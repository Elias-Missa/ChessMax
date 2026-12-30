"""The puzzle feed: next position, attempts, hints and showing the answer.

``/next`` and ``/hint`` answer in the same shape for tactical and quiet
positions: the player must not learn which kind it is before moving.
"""

from __future__ import annotations

import sqlite3

import chess
from fastapi import APIRouter, Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field

from server import focus, ideas, practice, puzzle_rating
from server.deps import current_user, get_connection
from server.grading import AttemptOutcome, evaluate_attempt, reveal_answer
from server.selection import select_next_position
from server.tries import note

HINT_DEPTH = 14
#: Stored as the move of an attempt that asked for the answer instead.
NO_MOVE = "0000"


class AttemptRequest(BaseModel):
    move: str = Field(min_length=4, max_length=5)
    step: int = Field(default=0, ge=0)
    practice: bool = False
    """From filtered practice, where the player knows the theme: never rated."""


class StepRequest(BaseModel):
    step: int = Field(default=0, ge=0)
    practice: bool = False


def build_puzzle_router(app: FastAPI) -> APIRouter:
    router = APIRouter(prefix="/api/puzzle")

    def _position(
        connection: sqlite3.Connection, user_id: int, position_id: int, step: int
    ) -> sqlite3.Row:
        position = connection.execute(
            "SELECT * FROM positions WHERE id = ?", (position_id,)
        ).fetchone()
        if position is None:
            raise HTTPException(status_code=404, detail="Position not found")
        # Starting over is always fine; jumping ahead is not.
        if step != 0 and step != puzzle_rating.expected_step(connection, user_id, position_id):
            raise HTTPException(
                status_code=409, detail="This puzzle is not at that move. Start it again."
            )
        return position

    def _finish(
        connection: sqlite3.Connection,
        user: sqlite3.Row,
        position: sqlite3.Row,
        outcome: AttemptOutcome,
        *,
        move: str,
        practising: bool,
    ) -> dict[str, object]:
        user_id, position_id = int(user["id"]), int(position["id"])
        rated = not practising and puzzle_rating.is_rated(connection, user_id, position_id)
        puzzle_rating.clear_progress(connection, user_id, position_id)
        before = after = int(user["rating"])
        if rated:
            after = puzzle_rating.record(connection, user, position, outcome.actual_score)
        connection.execute(
            """
            INSERT INTO attempts (
                user_id, position_id, user_move, eval_loss, grade,
                user_rating_before, user_rating_after, rated, solved, win_loss
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user_id, position_id, move, outcome.eval_loss, outcome.grade,
                before, after, int(rated), int(outcome.solved), outcome.win_loss,
            ),
        )
        if rated:
            quiet = position["classification"] == puzzle_rating.QUIET
            note(
                connection, user_id, skill="quiet" if quiet else "found", source="feed",
                fen=position["fen"], correct=outcome.solved, rating=int(position["rating"]),
            )
        connection.commit()
        if not outcome.solved:
            practice.add_failed_puzzle(connection, user_id, position, outcome.best_move_uci)
        idea = focus.idea_of_puzzle(position)
        return {
            "status": outcome.status,
            "grade": outcome.grade,
            "eval_loss": outcome.eval_loss,
            "win_loss": outcome.win_loss,
            "best_move": outcome.best_move,
            "solution_line": outcome.solution_line,
            "solved": outcome.solved,
            "user_rating_after": after,
            "position_classification": position["classification"],
            "position_rating": int(position["rating"]),
            "rated": rated,
            "alternative": outcome.alternative,
            "best_move_uci": outcome.best_move_uci,
            "solution_uci": (position["solution_moves"] or "").split(),
            "opening_tag": position["opening_tag"],
            "can_play_out": outcome.can_play_out,
            "opponent_move": outcome.opponent_move_san,
            "opponent_move_uci": outcome.opponent_move_uci,
            "top_lines": outcome.top_lines,
            "refutation": outcome.refutation_san,
            "refutation_uci": outcome.refutation_uci,
            # What the engine makes of the move played; null without an engine.
            "eval_before": outcome.eval_before,
            "eval_after": outcome.eval_after,
            "played_line": outcome.played_line,
            "played_pv": list(outcome.played_pv),
            "idea": ideas.IDEAS[idea].name if idea else None,
            # Why the feed shows it more often. Filtered practice chooses its own theme.
            "idea_in_games": 0 if practising or not idea else focus.in_games(connection, user_id, idea),
        }

    @router.get("/next")
    def next_puzzle(
        exclude: int | None = None,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, object]:
        position = select_next_position(
            connection,
            user["id"],
            user["rating"],
            ratings={k: round(v.rating) for k, v in puzzle_rating.load(connection, user).items()},
            exclude=exclude,
            focus=focus.of(connection, int(user["id"])),
        )
        if position is None:
            if exclude is not None:
                raise HTTPException(status_code=404, detail="No other positions in this set.")
            raise HTTPException(status_code=404, detail="No positions available")
        return {
            "position_id": position["id"],
            "replay": not puzzle_rating.is_rated(connection, int(user["id"]), position["id"]),
            "fen": position["fen"],
            "side_to_move": position["side_to_move"],
        }

    @router.post("/{position_id}/attempt")
    def submit_attempt(
        position_id: int,
        request: AttemptRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, object]:
        user_id = int(user["id"])
        position = _position(connection, user_id, position_id, request.step)
        try:
            outcome = evaluate_attempt(
                dict(position), request.move, app.state.analyze_fn, step=request.step
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        if outcome.is_terminal:
            return _finish(
                connection, user, position, outcome,
                move=request.move, practising=request.practice,
            )
        # 'continue': no rating delta and no attempts row, only the step.
        puzzle_rating.set_step(connection, user_id, position_id, outcome.next_step or 0)
        connection.commit()
        return {
            "status": outcome.status,
            "position_classification": position["classification"],
            "opponent_move": outcome.opponent_move_san,
            "opponent_move_uci": outcome.opponent_move_uci,
            "next_step": outcome.next_step,
            "solved": False,
            "user_rating_after": int(user["rating"]),
        }

    @router.post("/{position_id}/hint")
    def hint(
        position_id: int,
        request: StepRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, str]:
        """The square of the piece to move. The answer stops being rated."""

        user_id = int(user["id"])
        position = _position(connection, user_id, position_id, request.step)
        solution = (position["solution_moves"] or "").split()
        if position["classification"] == "tactical" and request.step < len(solution):
            move = solution[request.step]
        else:
            try:
                top = app.state.analyze_fn(position["fen"], depth=HINT_DEPTH, multipv=1)
                move = str(top["top_moves"][0]["move"])
            except (RuntimeError, LookupError) as exc:
                raise HTTPException(status_code=503, detail="No hint available.") from exc
        puzzle_rating.mark_hinted(connection, user_id, position_id)
        connection.commit()
        return {"square": move[:2]}

    @router.post("/{position_id}/reveal")
    def reveal(
        position_id: int,
        request: StepRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, object]:
        """Give up and see the answer. Counts as a miss."""

        position = _position(connection, int(user["id"]), position_id, request.step)
        try:
            outcome = reveal_answer(dict(position), app.state.analyze_fn, step=request.step)
        except (RuntimeError, chess.IllegalMoveError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return _finish(
            connection, user, position, outcome, move=NO_MOVE, practising=request.practice
        )

    return router


__all__ = ["build_puzzle_router"]
