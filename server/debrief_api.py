"""The look back after a game (``/api/debrief``)."""

from __future__ import annotations

import sqlite3
from typing import Any, Literal

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query
from pydantic import BaseModel, Field

from server import debrief
from server.deps import current_user, get_connection


class MoveRequest(BaseModel):
    #: Left out by a player who wants to be shown.
    move: str | None = Field(default=None, min_length=4, max_length=5)


class ReasonRequest(BaseModel):
    reason: Literal["unseen", "misjudged", "rushed", "no_plan", "unsure"]


def build_debrief_router(app: FastAPI) -> APIRouter:
    router = APIRouter(prefix="/api/debrief")

    def _moment(connection: sqlite3.Connection, user: sqlite3.Row, moment_id: int) -> sqlite3.Row:
        row = debrief.get(connection, int(user["id"]), moment_id)
        if row is None:
            raise HTTPException(status_code=404, detail="That moment is gone.")
        return row

    @router.get("")
    def overview(
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        user_id = int(user["id"])
        return {
            "waiting": debrief.waiting(connection, user_id),
            "tally": debrief.tally(connection, user_id),
            "reasons": debrief.REASONS,
        }

    @router.get("/game")
    def one_game(
        game: str = Query(min_length=1, max_length=200),
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        found = debrief.opened(connection, int(user["id"]), game)
        if found is None:
            raise HTTPException(status_code=404, detail="This game has not been reviewed yet.")
        return found

    @router.post("/{moment_id}/move")
    def move(
        moment_id: int,
        body: MoveRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        row = _moment(connection, user, moment_id)
        try:
            return debrief.try_move(
                connection, int(user["id"]), row, body.move, app.state.analyze_fn
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="That move is not legal here.") from exc
        except LookupError as exc:
            raise HTTPException(status_code=409, detail=str(exc.args[0])) from exc

    @router.post("/{moment_id}/reason")
    def reason(
        moment_id: int,
        body: ReasonRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        row = _moment(connection, user, moment_id)
        return debrief.give_reason(connection, int(user["id"]), row, body.reason)

    return router


__all__ = ["build_debrief_router"]
