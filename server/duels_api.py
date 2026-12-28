"""HTTP layer for the guessing duels; one router builder serves both games."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable
from datetime import datetime, timezone

from fastapi import APIRouter, BackgroundTasks, Depends, FastAPI, HTTPException
from pydantic import BaseModel

from server import duels
from server.deps import current_user, get_connection
from server.duels import DuelKind


class GuessRequest(BaseModel):
    duel_id: int
    guess: float


def _today() -> str:
    """One shared day for everybody, so the leaderboard compares like with like."""

    return datetime.now(timezone.utc).date().isoformat()


def build_duel_router(
    kind: DuelKind,
    *,
    ensure_pool: Callable[[sqlite3.Connection], None] | None = None,
    after_match: Callable[[], None] | None = None,
) -> APIRouter:
    router = APIRouter(prefix=f"/api/{kind.key}")

    def _ready(connection: sqlite3.Connection) -> None:
        if ensure_pool is not None:
            ensure_pool(connection)
        if duels.pool_size(connection, kind) == 0:
            raise HTTPException(status_code=503, detail=kind.empty_message)

    def _mine(connection: sqlite3.Connection, duel_id: int, user_id: int) -> sqlite3.Row:
        duel = duels.get(connection, kind, duel_id)
        if duel is None or duels.side_of(duel, user_id) is None:
            raise HTTPException(status_code=404, detail="Duel not found")
        return duels.resolve(connection, kind, duel, time.time())

    @router.post("/match")
    def match(
        background: BackgroundTasks,
        user: sqlite3.Row = Depends(current_user),
        connection: sqlite3.Connection = Depends(get_connection),
    ) -> dict[str, object]:
        _ready(connection)
        user_id = int(user["id"])
        duel = duels.find_match(connection, kind, user_id)
        if duel is None:
            return {"status": "searching"}
        if after_match is not None:
            background.add_task(after_match)
        return {"status": "matched", "duel": duels.public(connection, kind, duel, user_id)}

    @router.post("/leave")
    def leave(
        user: sqlite3.Row = Depends(current_user),
        connection: sqlite3.Connection = Depends(get_connection),
    ) -> dict[str, object]:
        duels.leave_queue(connection, kind, int(user["id"]))
        return {"status": "left"}

    @router.post("/solo")
    def solo(
        background: BackgroundTasks,
        user: sqlite3.Row = Depends(current_user),
        connection: sqlite3.Connection = Depends(get_connection),
    ) -> dict[str, object]:
        _ready(connection)
        user_id = int(user["id"])
        duel = duels.start_solo(connection, kind, user_id, time.time())
        if after_match is not None:
            background.add_task(after_match)
        return {"status": "matched", "duel": duels.public(connection, kind, duel, user_id)}

    @router.post("/daily")
    def daily(
        user: sqlite3.Row = Depends(current_user),
        connection: sqlite3.Connection = Depends(get_connection),
    ) -> dict[str, object]:
        _ready(connection)
        user_id = int(user["id"])
        duel = duels.start_daily(connection, kind, user_id, _today(), time.time())
        return {"status": "matched", "duel": duels.public(connection, kind, duel, user_id)}

    @router.get("/daily")
    def daily_board(
        user: sqlite3.Row = Depends(current_user),
        connection: sqlite3.Connection = Depends(get_connection),
    ) -> dict[str, object]:
        day = _today()
        board = duels.leaderboard(connection, kind, day, int(user["id"]))
        return {"day": day, "played": any(row["you"] for row in board), "leaderboard": board}

    @router.get("/active")
    def active(
        user: sqlite3.Row = Depends(current_user),
        connection: sqlite3.Connection = Depends(get_connection),
    ) -> dict[str, object]:
        user_id = int(user["id"])
        duel = duels.active_for(connection, kind, user_id, time.time())
        return {
            "duel": None if duel is None else duels.public(connection, kind, duel, user_id)
        }

    @router.get("/duel/{duel_id}")
    def duel_state(
        duel_id: int,
        user: sqlite3.Row = Depends(current_user),
        connection: sqlite3.Connection = Depends(get_connection),
    ) -> dict[str, object]:
        user_id = int(user["id"])
        return duels.public(connection, kind, _mine(connection, duel_id, user_id), user_id)

    @router.post("/guess")
    def guess(
        body: GuessRequest,
        user: sqlite3.Row = Depends(current_user),
        connection: sqlite3.Connection = Depends(get_connection),
    ) -> dict[str, object]:
        user_id = int(user["id"])
        duel = _mine(connection, body.duel_id, user_id)
        side = duels.side_of(duel, user_id)
        if duel["status"] == "active":
            if duel[f"guess_{side}"] is not None:
                raise HTTPException(status_code=409, detail="You already guessed")
            duel = duels.submit(connection, kind, duel, side, body.guess, time.time())
        return duels.public(connection, kind, duel, user_id)

    @router.get("/stats")
    def stats(
        user: sqlite3.Row = Depends(current_user),
        connection: sqlite3.Connection = Depends(get_connection),
    ) -> dict[str, object]:
        return duels.record(connection, kind, int(user["id"]))

    return router


def include_duel_routers(app: FastAPI) -> None:
    from server import guess_elo, guess_eval

    app.include_router(build_duel_router(guess_elo.KIND, ensure_pool=guess_elo.ensure_pool))
    app.include_router(
        build_duel_router(
            guess_eval.KIND,
            ensure_pool=guess_eval.ensure_pool,
            after_match=lambda: guess_eval.grow_pool_in_background(app),
        )
    )


__all__ = ["build_duel_router", "include_duel_routers"]
