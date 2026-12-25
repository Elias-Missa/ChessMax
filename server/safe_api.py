"""Is this move safe? (``/api/safe``)"""

from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field

from server import safe_moves
from server.deps import current_user, get_connection


class AnswerRequest(BaseModel):
    safe: bool
    seconds: float | None = Field(default=None, ge=0, le=3600)


class ProofRequest(BaseModel):
    #: Left out by a player who wants to be shown.
    move: str | None = Field(default=None, min_length=4, max_length=5)


def build_safe_router(app: FastAPI) -> APIRouter:
    router = APIRouter(prefix="/api/safe")

    def _question(connection: sqlite3.Connection, user: sqlite3.Row, move_id: int) -> sqlite3.Row:
        row = safe_moves.get(connection, int(user["id"]), move_id)
        if row is None:
            raise HTTPException(status_code=404, detail="That question is gone.")
        return row

    @router.get("/next")
    def next_question(
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        user_id = int(user["id"])
        row = safe_moves.pick(connection, user_id, app.state.analyze_fn)
        return {
            "question": None if row is None else safe_moves.asked(row),
            "summary": safe_moves.summary(connection, user_id),
        }

    @router.post("/{move_id}")
    def answer(
        move_id: int,
        body: AnswerRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        row = _question(connection, user, move_id)
        return safe_moves.answer(connection, int(user["id"]), row, body.safe, body.seconds)

    @router.post("/{move_id}/prove")
    def prove(
        move_id: int,
        body: ProofRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        row = _question(connection, user, move_id)
        try:
            return safe_moves.prove(
                connection, int(user["id"]), row, body.move, app.state.analyze_fn
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="That move is not legal here.") from exc
        except (RuntimeError, OSError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    return router


__all__ = ["build_safe_router"]
