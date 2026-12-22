"""Routes for following a study plan. The plan itself comes with the report."""

from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from server import study_progress
from server.deps import current_user, get_connection
from server.insights_metrics import current_metrics
from server.study_plan import build_study_plan


class StartPlan(BaseModel):
    run_id: str
    hours_per_week: float = 5.0
    weeks: int = 4


class TickSession(BaseModel):
    week: int = Field(ge=1)
    session: int = Field(ge=1)
    done: bool = True


def build_study_router() -> APIRouter:
    router = APIRouter(prefix="/api/study-plan")

    def _current(connection: sqlite3.Connection, user: sqlite3.Row) -> dict[str, Any]:
        row = study_progress.active(connection, int(user["id"]))
        return {"active": None if row is None else study_progress.progress(connection, row)}

    @router.get("")
    def get_plan(
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        return _current(connection, user)

    @router.post("")
    def start_plan(
        body: StartPlan,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        run = connection.execute(
            "SELECT * FROM insight_runs WHERE run_id = ? AND user_id = ?",
            (body.run_id, user["id"]),
        ).fetchone()
        if run is None:
            raise HTTPException(status_code=404, detail="Insights run not found")
        plan = build_study_plan(
            current_metrics(connection, run), hours_per_week=body.hours_per_week, weeks=body.weeks
        )
        if not plan["available"]:
            raise HTTPException(status_code=409, detail=plan["reason"])
        study_progress.start(connection, int(user["id"]), body.run_id, plan)
        return _current(connection, user)

    @router.post("/session")
    def tick_session(
        body: TickSession,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        row = study_progress.active(connection, int(user["id"]))
        if row is None:
            raise HTTPException(status_code=404, detail="You are not following a plan.")
        try:
            study_progress.set_session(connection, row, body.week, body.session, body.done)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return _current(connection, user)

    @router.delete("")
    def stop_plan(
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        study_progress.stop(connection, int(user["id"]))
        return {"active": None}

    return router


__all__ = ["build_study_router"]
