"""Twins (``/api/twins``) and showing your thinking (``/api/thinking``)."""

from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field

from core.thinking import MOST_LISTED
from server import engine, followups, thinking, twins
from server.deps import current_user, get_connection


class TwinRequest(BaseModel):
    works: bool
    seconds: float | None = Field(default=None, ge=0, le=3600)


class ProofRequest(BaseModel):
    #: Left out by a player who wants to be shown.
    move: str | None = Field(default=None, min_length=4, max_length=5)


class ThinkingRequest(BaseModel):
    listed: list[str] = Field(min_length=1, max_length=MOST_LISTED)
    chosen: str = Field(min_length=4, max_length=5)
    #: Left out only when the move ends the game.
    reply: str | None = Field(default=None, min_length=4, max_length=5)
    sure: str = Field(max_length=10)
    seconds: float | None = Field(default=None, ge=0, le=3600)


def _found(row: sqlite3.Row | None) -> sqlite3.Row:
    if row is None:
        raise HTTPException(status_code=404, detail="That question is gone.")
    return row


def build_twins_router(app: FastAPI) -> APIRouter:
    router = APIRouter(prefix="/api/twins")

    def _analyzer() -> twins.AnalysisFn | None:
        found = app.state.analyze_fn
        return found if found is not engine.analyze or engine.is_installed() else None

    @router.get("/next")
    def next_twin(
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        user_id = int(user["id"])
        row = twins.pick(connection, user, _analyzer(), seen=followups.seen_boards(connection, user_id))
        return {
            "question": None if row is None else twins.asked(connection, row), "summary": twins.summary(connection, user_id),
        }

    @router.get("/{twin_id}")
    def one_twin(
        twin_id: int,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        user_id = int(user["id"])
        row = _found(twins.get(connection, user_id, twin_id))
        if row["side"] is None:
            raise HTTPException(status_code=404, detail="That question is gone.")
        return {"question": twins.asked(connection, row), "summary": twins.summary(connection, user_id)}

    @router.post("/{twin_id}")
    def answer(
        twin_id: int,
        body: TwinRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        row = _found(twins.get(connection, int(user["id"]), twin_id))
        if row["side"] is None:
            raise HTTPException(status_code=404, detail="That question is gone.")
        try:
            return twins.answer(connection, int(user["id"]), row, body.works, body.seconds)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.post("/{twin_id}/prove")
    def prove(
        twin_id: int,
        body: ProofRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        row = _found(twins.get(connection, int(user["id"]), twin_id))
        try:
            return twins.prove(connection, int(user["id"]), row, body.move, _analyzer())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    return router


def build_thinking_router() -> APIRouter:
    router = APIRouter(prefix="/api/thinking")

    @router.get("/next")
    def next_board(
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        user_id = int(user["id"])
        row = thinking.pick(connection, user, seen=followups.seen_boards(connection, user_id))
        return {
            "question": None if row is None else thinking.asked(row),
            "summary": thinking.summary(connection, user_id),
        }

    @router.get("/{board_id}")
    def one_board(
        board_id: int,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        user_id = int(user["id"])
        return {
            "question": thinking.asked(_found(thinking.get(connection, user_id, board_id))),
            "summary": thinking.summary(connection, user_id),
        }

    @router.post("/{board_id}")
    def answer(
        board_id: int,
        body: ThinkingRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        row = _found(thinking.get(connection, int(user["id"]), board_id))
        try:
            return thinking.answer(
                connection, int(user["id"]), row, listed=body.listed, chosen=body.chosen, reply=body.reply,
                sure=body.sure, seconds=body.seconds,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    return router


__all__ = ["build_thinking_router", "build_twins_router"]
