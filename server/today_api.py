"""Today (``/api/today``): the focus, the session, and the calendar.

Routes that depend on the date take the player's own ``day``, because only the
browser knows it; :func:`server.daily.normalize_day` holds it to a sane one.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field

from server import chooser, daily, db, engine, game_sync, practice, rules, today
from server.deps import current_user, get_connection
from server.profile_api import load_settings, save_settings

logger = logging.getLogger("server.today")


class DayRequest(BaseModel):
    day: str | None = Field(default=None, max_length=32)


class NextRequest(DayRequest):
    #: The question just finished, and how long its answer was looked at.
    after: int | None = None
    seconds: float = Field(default=0, ge=0, le=3600)


class SecondsRequest(BaseModel):
    seconds: float = Field(default=0, ge=0, le=3600)


class MoveRequest(SecondsRequest):
    move: str = Field(min_length=4, max_length=5)


class FocusRequest(BaseModel):
    skill: str = Field(max_length=20)


class MinutesRequest(DayRequest):
    minutes: int


class SetupRequest(MinutesRequest):
    """The three questions a new player answers."""

    rating: int = Field(ge=100, le=3200)
    goal: str = Field(max_length=20)


def build_today_router(app: FastAPI) -> APIRouter:
    router = APIRouter(prefix="/api/today")
    measuring = threading.Lock()
    #: Players the human model gave nothing for. Asked again after a restart.
    unmeasured: set[int] = set()

    def _focus(connection: sqlite3.Connection, user: sqlite3.Row) -> sqlite3.Row:
        return chooser.current(connection, user, load_settings(user).get("goal"))

    def _open(connection: sqlite3.Connection, user: sqlite3.Row, day: str | None) -> sqlite3.Row:
        return today.open_day(
            connection, user, daily.normalize_day(day), _focus(connection, user)["skill"]
        )

    def _item(connection: sqlite3.Connection, user: sqlite3.Row, item_id: int) -> sqlite3.Row:
        row = today.item(connection, int(user["id"]), item_id)
        if row is None:
            raise HTTPException(status_code=404, detail="That question is gone.")
        return row

    def _length(minutes: int) -> int:
        if minutes not in today.LENGTHS:
            raise HTTPException(status_code=422, detail="Choose one of the lengths offered.")
        return minutes

    def _measure(user_id: int) -> None:
        """Ask the human model what is within reach, while nobody waits for it."""

        connection = None
        try:
            policy = app.state.human_policy_fn()
            if policy is None:
                unmeasured.add(user_id)
                return
            connection = db.connect(app.state.db_path)
            user = connection.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            with policy:
                if not chooser.measure_reach(connection, user, policy):
                    unmeasured.add(user_id)
        except Exception:  # noqa: BLE001 — a background job has nobody to tell but the log
            logger.exception("could not measure what is within reach")
            unmeasured.add(user_id)
        finally:
            if connection is not None:
                connection.close()
            measuring.release()

    def _measure_soon(connection: sqlite3.Connection, user: sqlite3.Row) -> None:
        user_id = int(user["id"])
        if user_id in unmeasured or not chooser.needs_reach(connection, user):
            return
        if not measuring.acquire(blocking=False):
            return
        try:
            threading.Thread(target=_measure, args=(user_id,), daemon=True).start()
        except RuntimeError:
            measuring.release()
            raise

    def _state(connection: sqlite3.Connection, user: sqlite3.Row, day: str | None) -> dict[str, Any]:
        user_id, resolved, settings = int(user["id"]), daily.normalize_day(day), load_settings(user)
        practice.sync_mistakes(connection, user_id)
        practice.sync_repertoire(connection, user_id)
        games = int(connection.execute(
            "SELECT COUNT(*) FROM best_reviews WHERE user_id = ?", (user_id,)
        ).fetchone()[0])
        known = "minutes" in settings or games or connection.execute(
            "SELECT 1 FROM daily_sessions WHERE user_id = ? LIMIT 1", (user_id,)
        ).fetchone()
        session = today.of_day(connection, user_id, resolved)
        look = today.look_back(connection, user_id)
        # The focus first: the rule is chosen to fit it.
        focus = chooser.payload(_focus(connection, user))
        return {
            "setup": None if known else {
                "goals": list(chooser.goals()), "lengths": list(today.LENGTHS),
                "minutes": practice.DEFAULT_MINUTES,
            },
            "day": resolved, "games": games,
            "focus": focus, "rule": rules.text(connection, user_id) or focus["rule"],
            "session": today.state(connection, session),
            "minutes": practice.minutes_a_day(user), "lengths": list(today.LENGTHS),
            "look": look, "queue": practice.summary(connection, user_id),
            "spent": today.since(connection, user_id),
            "streak": daily.streaks(connection, user_id, resolved),
            "accounts": bool(game_sync.linked(user)),
        }

    @router.get("")
    def get_today(
        day: str | None = None,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        state = _state(connection, user, day)
        _measure_soon(connection, user)
        return state

    @router.post("/setup")
    def post_setup(
        body: SetupRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        if body.goal not in chooser.AREAS:
            raise HTTPException(status_code=422, detail="Choose one of the goals offered.")
        with connection:
            connection.execute("UPDATE users SET rating = ? WHERE id = ?", (body.rating, user["id"]))
        user = save_settings(
            connection, user, {"minutes": _length(body.minutes), "goal": body.goal}
        )
        return _state(connection, user, body.day)

    @router.put("/focus")
    def put_focus(
        body: FocusRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        try:
            return chooser.payload(chooser.set_by_player(connection, user, body.skill))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Choose one of the kinds offered.") from exc

    @router.put("/minutes")
    def put_minutes(
        body: MinutesRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        user = save_settings(connection, user, {"minutes": _length(body.minutes)})
        today.set_minutes(connection, int(user["id"]), daily.normalize_day(body.day), body.minutes)
        return _state(connection, user, body.day)

    # -- the session --------------------------------------------------------

    @router.post("/next")
    def post_next(
        body: NextRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        """What comes now. ``question`` is null when today is done."""

        if body.after is not None:
            one = _item(connection, user, body.after)
            if one["kind"] in today.ELSEWHERE:
                today.finish(connection, one, seconds=body.seconds, correct=today.outcome(connection, one))
            else:
                today.add_time(connection, one, body.seconds)
        user_id = int(user["id"])
        practice.sync_mistakes(connection, user_id)
        practice.sync_repertoire(connection, user_id)
        session = _open(connection, user, body.day)
        analyzer = app.state.analyze_fn
        question = today.next_item(
            connection, user, session, analyzer,
            quiet=analyzer is not engine.analyze or engine.is_installed(),
        )
        session = today.of_day(connection, user_id, session["day"])
        focus = chooser.AREAS[session["focus"]]
        return {
            "question": question, "session": today.state(connection, session),
            "focus": {"skill": session["focus"], "name": focus.name},
            "ending": None if question else {
                **today.ending(connection, session),
                "streak": daily.streaks(connection, user_id, session["day"]),
            },
        }

    @router.post("/items/{item_id}/attempt")
    def post_attempt(
        item_id: int,
        body: MoveRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        one = _item(connection, user, item_id)
        try:
            return today.answer(
                connection, int(user["id"]), one, body.move, body.seconds, app.state.analyze_fn
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/items/{item_id}/skip")
    def post_skip(
        item_id: int,
        body: SecondsRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, bool]:
        today.skip(connection, int(user["id"]), _item(connection, user, item_id), body.seconds)
        return {"ok": True}

    @router.post("/more")
    def post_more(
        body: DayRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, bool]:
        today.more(connection, _open(connection, user, body.day))
        return {"ok": True}

    # -- the calendar -------------------------------------------------------

    @router.get("/calendar")
    def calendar(
        month: str | None = None,
        day: str | None = None,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        resolved = daily.normalize_day(day)
        return {
            **daily.month_days(connection, int(user["id"]), month), "today": resolved,
            "streak": daily.streaks(connection, int(user["id"]), resolved),
        }

    return router


__all__ = ["build_today_router"]
