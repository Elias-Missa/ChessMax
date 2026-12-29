"""Lessons and their drills (``/api/lessons``)."""

from __future__ import annotations

import sqlite3
from typing import Any, Literal

from fastapi import APIRouter, Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field

from core import courses
from server import lesson_drills, lessons, tablebase
from server.deps import current_user, get_connection


class AnswerRequest(BaseModel):
    move: str = Field(min_length=4, max_length=5)
    #: What was played on this board before it, when a whole line is asked.
    so_far: list[str] = Field(default_factory=list, max_length=12)


class StepRequest(BaseModel):
    done: Literal["idea", "game", "play"]
    slips: int | None = Field(default=None, ge=0, le=999)


class DrillRequest(AnswerRequest):
    fen: str = Field(min_length=10, max_length=100)


class PlayRequest(BaseModel):
    moves: list[str] = Field(min_length=1, max_length=400)


def build_lessons_router(app: FastAPI) -> APIRouter:
    router = APIRouter(prefix="/api/lessons")

    def _run(connection: sqlite3.Connection, user: sqlite3.Row, run_id: int) -> sqlite3.Row:
        row = lessons.run_of(connection, int(user["id"]), run_id)
        if row is None:
            raise HTTPException(status_code=404, detail="This lesson is gone. Open it again.")
        return row

    def _judge(fen: str) -> dict[str, Any] | None:
        """The exact tables, or Stockfish when they do not answer."""

        return app.state.tablebase_fn(fen) or tablebase.by_engine(fen, app.state.analyze_fn)

    @router.get("")
    def overview(
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        return lessons.overview(connection, int(user["id"]))

    @router.post("/{key}/open")
    def open_lesson(
        key: str,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        """Go on with this lesson, or begin it."""

        try:
            run = lessons.open_run(connection, int(user["id"]), key)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="There is no such lesson.") from exc
        return lessons.state(connection, int(user["id"]), run)

    @router.post("/runs/{run_id}/answer")
    def answer(
        run_id: int,
        body: AnswerRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        try:
            return lessons.answer(connection, int(user["id"]), _run(connection, user, run_id), body.move, body.so_far)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/runs/{run_id}/step")
    def step(
        run_id: int,
        body: StepRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        run = lessons.go_on(connection, _run(connection, user, run_id), body.done, body.slips)
        return lessons.state(connection, int(user["id"]), run)

    @router.post("/runs/{run_id}/play")
    def play(
        run_id: int,
        body: PlayRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        """One move of the exercise against best play."""

        run = _run(connection, user, run_id)
        try:
            if courses.catalog()[run["lesson"]]["kind"] == "ending":
                return lessons.play(run["lesson"], body.moves, _judge)
            return lessons.play_on(run["lesson"], body.moves, app.state.analyze_fn)
        except lessons.NoJudge as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/{key}/drill")
    def drill(
        key: str,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        """The next board of a drill. ``mine`` mixes what fits the player's openings."""

        try:
            board = lesson_drills.next_board(connection, int(user["id"]), key)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="There is no such lesson.") from exc
        lesson = courses.catalog().get(key)
        return {"board": board, "name": lesson["name"] if lesson else "Your openings"}

    @router.post("/{key}/drill")
    def drill_answer(
        key: str,
        body: DrillRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        try:
            return lesson_drills.answer(connection, int(user["id"]), key, body.fen, body.move, body.so_far)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="No lesson has this board.") from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    return router


__all__ = ["build_lessons_router"]
