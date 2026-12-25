"""Middlegame plans (``/api/plans``)."""

from __future__ import annotations

import sqlite3
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Path
from pydantic import BaseModel, Field

from server import plans
from server.deps import current_user, get_connection


class GuessRequest(BaseModel):
    move: str = Field(min_length=4, max_length=5)


def build_plans_router() -> APIRouter:
    router = APIRouter(prefix="/api/plans")

    @router.get("")
    def overview(
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        return plans.overview(connection, int(user["id"]))

    @router.get("/next")
    def next_game(
        structure: str,
        side: Literal["with", "against"],
        color: Literal["white", "black"] | None = None,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        try:
            game = plans.next_game(connection, int(user["id"]), structure, side, color)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="There is no master game for this yet.") from exc
        return plans.opened(game)

    @router.post("/{game_id}/{number}")
    def guess(
        body: GuessRequest,
        game_id: str,
        number: int = Path(ge=0),
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        game = plans.master_games().get(game_id)
        if game is None or number >= len(game["questions"]):
            raise HTTPException(status_code=404, detail="That question is gone.")
        try:
            return plans.guess(connection, int(user["id"]), game, number, body.move)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="That move is not legal here.") from exc

    return router


__all__ = ["build_plans_router"]
