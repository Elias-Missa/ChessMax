"""Daily check-in API (``/api/daily/*``).

Every route takes the client's local ``day`` because only the browser knows the
player's timezone; :func:`server.daily.normalize_day` clamps it. The routes are
thin — the state machine lives in ``server/daily.py`` and the phases themselves
live in the modes they hand off to.

Engine-free: the one phase that needs data of its own (``review``) picks from
rows the reviews already stored.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Literal

from fastapi import APIRouter, Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field

from server import daily, study_progress
from server.deps import current_user, get_connection
from server.profile_api import load_settings, save_settings


class DayRequest(BaseModel):
    day: str | None = Field(default=None, max_length=32)


class HeartbeatRequest(DayRequest):
    seconds: float = Field(default=0.0, ge=0, le=3600)


class FinishRequest(HeartbeatRequest):
    status: Literal["done", "skipped"] = "done"


class PlanRequest(DayRequest):
    phases: list[str] = Field(min_length=1, max_length=20)
    minutes: int = daily.DEFAULT_LENGTH


class SourceRequest(DayRequest):
    study: bool


def build_daily_router(app: FastAPI) -> APIRouter:  # noqa: ARG001 — parity
    router = APIRouter(prefix="/api/daily")

    def _session(
        connection: sqlite3.Connection, user: sqlite3.Row, day: str | None
    ) -> tuple[sqlite3.Row, str]:
        resolved = daily.normalize_day(day)
        user_id, plan = int(user["id"]), load_settings(user).get("daily") or {}
        session = daily.get_or_create_session(connection, user_id, resolved, plan)
        session_id = int(session["id"])
        if daily.untouched(connection, session_id):
            _follow(connection, user_id, session_id, plan)
        return session, resolved

    def _follow(
        connection: sqlite3.Connection, user_id: int, session_id: int, plan: dict[str, Any]
    ) -> None:
        """Keep a day that has not begun in step with the study plan."""

        now = daily.study_of(connection, session_id)
        wanted = None
        if plan.get("study", True):
            wanted = study_progress.next_session(connection, user_id)
        keys = ("plan_id", "week", "session")
        if wanted is not None:
            if now is None or any(now[k] != wanted[k] for k in keys):
                daily.set_study(connection, session_id, wanted)
        elif now is not None:
            daily.leave_study(connection, session_id, *daily.clean_plan(plan))

    def _state(
        connection: sqlite3.Connection, user: sqlite3.Row, session: sqlite3.Row, day: str
    ) -> dict[str, Any]:
        payload = daily.session_payload(connection, session)
        payload["streak"] = daily.streaks(connection, int(user["id"]), day)
        settings = load_settings(user).get("daily") or {}
        payload["minutes"] = (
            round(payload["target_total"] / 60) if payload["study"] else daily.clean_plan(settings)[1]
        )
        payload["length"] = daily.clean_plan(settings)[1]
        # Following a plan at all, and whether the days come from it.
        payload["has_study_plan"] = study_progress.active(connection, int(user["id"])) is not None
        payload["from_study_plan"] = bool(settings.get("study", True))
        payload["all_phases"] = [{"key": p.key, "title": p.title} for p in daily.PHASES]
        return payload

    @router.get("/today")
    def today(
        day: str | None = None,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        session, resolved = _session(connection, user, day)
        return _state(connection, user, session, resolved)

    @router.put("/plan")
    def put_plan(
        request: PlanRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        """Choose the phases and the length, for today and from now on."""

        keys, minutes = daily.clean_plan(request.model_dump(include={"phases", "minutes"}))
        user = save_settings(
            connection, user, {"daily": {"phases": keys, "minutes": minutes, "study": False}}
        )
        session, resolved = _session(connection, user, request.day)
        daily.leave_study(connection, int(session["id"]), keys, minutes)
        return _state(connection, user, session, resolved)

    @router.put("/source")
    def put_source(
        request: SourceRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        """Take the days from the study plan, or from the player's own choice.

        A day that has begun keeps what it is; the change starts with the next.
        """

        settings = load_settings(user).get("daily") or {}
        user = save_settings(connection, user, {"daily": {**settings, "study": request.study}})
        session, resolved = _session(connection, user, request.day)
        return _state(connection, user, session, resolved)

    @router.post("/phase/{phase}/start")
    def start(
        phase: str,
        request: DayRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        _require_phase(phase)
        session, resolved = _session(connection, user, request.day)
        payload = None
        if phase == "review":
            # Picked once and stored on the phase row, so re-entering the phase
            # (or reloading mid-session) returns the same game rather than
            # silently swapping it for another one.
            session_id = int(session["id"])
            payload = _phase_payload(connection, session_id, phase)
            if payload is None:
                study = daily.study_of(connection, session_id)
                item = study["items"].get(phase) if study else None
                payload = (
                    {"game_id": item["game_id"], "ply": item["ply"], "label": item["label"]}
                    if item and item["game_id"] else daily.pick_loss(connection, int(user["id"]))
                )
        daily.start_phase(connection, int(session["id"]), phase, payload=payload)
        state = _state(connection, user, session, resolved)
        state["started"] = phase
        return state

    @router.post("/phase/{phase}/heartbeat")
    def heartbeat(
        phase: str,
        request: HeartbeatRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        _require_phase(phase)
        session, _ = _session(connection, user, request.day)
        seconds = daily.add_seconds(
            connection, int(session["id"]), phase, request.seconds
        )
        return {"phase": phase, "seconds_spent": seconds}

    @router.post("/phase/{phase}/finish")
    def finish(
        phase: str,
        request: FinishRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        _require_phase(phase)
        session, resolved = _session(connection, user, request.day)
        try:
            daily.finish_phase(
                connection,
                int(session["id"]),
                phase,
                status=request.status,
                seconds=request.seconds,
            )
        except daily.TooSoon as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return _state(connection, user, session, resolved)

    @router.post("/phase/{phase}/reopen")
    def reopen(
        phase: str,
        request: DayRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        _require_phase(phase)
        session, resolved = _session(connection, user, request.day)
        daily.reopen_phase(connection, int(session["id"]), phase)
        return _state(connection, user, session, resolved)

    @router.get("/calendar")
    def calendar(
        month: str | None = None,
        day: str | None = None,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        resolved = daily.normalize_day(day)
        payload = daily.month_days(connection, int(user["id"]), month)
        payload["today"] = resolved
        payload["streak"] = daily.streaks(connection, int(user["id"]), resolved)
        payload["phases"] = [
            {"key": p.key, "title": p.title, "mode": p.mode} for p in daily.PHASES
        ]
        return payload

    return router


def _require_phase(phase: str) -> None:
    if phase not in daily.PHASE_BY_KEY:
        raise HTTPException(status_code=404, detail=f"unknown phase: {phase!r}")


def _phase_payload(
    connection: sqlite3.Connection, session_id: int, phase: str
) -> dict[str, Any] | None:
    row = connection.execute(
        "SELECT payload FROM daily_phase_runs WHERE session_id = ? AND phase = ?",
        (int(session_id), phase),
    ).fetchone()
    if row is None or not row["payload"]:
        return None
    try:
        decoded = json.loads(row["payload"])
    except (json.JSONDecodeError, TypeError):
        return None
    return decoded if isinstance(decoded, dict) else None
