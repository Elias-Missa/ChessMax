"""Routes for the shared practice queue and filtered puzzle practice."""

from __future__ import annotations

import sqlite3
from typing import Any, Literal

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Response
from pydantic import BaseModel, Field

from server import followups, ideas, practice, threats
from server.deps import current_user, get_connection
from server.position_bank import random_positions

#: Enough rows to know which themes a bank holds without reading all of it.
THEME_SAMPLE = 20_000


class MoveRequest(BaseModel):
    move: str = Field(min_length=4, max_length=5)


class FlagRequest(BaseModel):
    """A position worth coming back to, usually from Game Review."""

    fen: str = Field(min_length=8, max_length=120)
    #: The engine's line. The card asks for the part of it that wins something.
    line: list[str] = Field(min_length=1, max_length=12)
    title: str = Field(default="", max_length=120)
    note: str = Field(default="", max_length=500)
    ref: str = Field(min_length=1, max_length=120)
    missed: bool = False


class CheckRequest(BaseModel):
    fen: str = Field(min_length=8, max_length=120)
    move: str = Field(min_length=4, max_length=5)
    best: str = Field(min_length=4, max_length=5)


def build_practice_router(app: FastAPI) -> APIRouter:
    router = APIRouter(prefix="/api")

    def _sync(connection: sqlite3.Connection, user_id: int) -> None:
        practice.sync_mistakes(connection, user_id)
        practice.sync_repertoire(connection, user_id)

    def _card(connection: sqlite3.Connection, user: sqlite3.Row, card_id: int) -> sqlite3.Row:
        card = practice.get_card(connection, int(user["id"]), card_id)
        if card is None:
            raise HTTPException(status_code=404, detail="Card not found")
        return card

    def _followup(connection: sqlite3.Connection, user: sqlite3.Row, followup_id: int) -> sqlite3.Row:
        row = followups.get(connection, int(user["id"]), followup_id)
        if row is None:
            raise HTTPException(status_code=404, detail="Position not found")
        return row

    @router.get("/practice/summary")
    def get_summary(
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        _sync(connection, int(user["id"]))
        return practice.summary(connection, int(user["id"]))

    @router.get("/practice/next")
    def get_next(
        kind: list[str] = Query(default=[]),
        tactics: Literal["allowed", "missed", "other"] | None = None,
        early: bool = False,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        user_id = int(user["id"])
        _sync(connection, user_id)
        if tactics is not None:
            threats.sort_some(connection, user_id, app.state.analyze_fn)
        card = practice.next_card(
            connection, user_id, kind or practice.KINDS, early=early, tactics=tactics
        )
        if card is None:
            return {"card": None, "summary": practice.summary(connection, user_id)}
        return {
            "card": practice.begin(connection, card, app.state.analyze_fn),
            "summary": practice.summary(connection, user_id),
        }

    @router.get("/practice/export")
    def get_export(
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> Response:
        """Every card as a text file Anki imports."""

        _sync(connection, int(user["id"]))
        return Response(
            practice.anki_text(connection, int(user["id"])),
            media_type="text/plain; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="chessmax-anki.txt"'},
        )

    @router.post("/practice/{card_id}/attempt")
    def post_attempt(
        card_id: int,
        body: MoveRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        card = _card(connection, user, card_id)
        try:
            result = practice.answer(
                connection, int(user["id"]), card, body.move, app.state.analyze_fn
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if card["kind"] == practice.MISTAKE and result["status"] != "continue":
            with connection:
                connection.execute(
                    "UPDATE mistake_puzzles SET attempts = attempts + 1, "
                    "solved = MAX(solved, ?) WHERE id = ? AND user_id = ?",
                    (int(result["status"] == "solved"), int(card["ref"]), int(user["id"])),
                )
        if result["status"] != "continue":
            idea = followups.idea_of_card(connection, card)[0]
            result["idea"] = ideas.IDEAS[idea].name if idea else None
            result["follow_up"] = (
                followups.offer(connection, user, card) if result["status"] == "solved" else None
            )
        return result

    @router.get("/practice/followup/{followup_id}")
    def get_followup(
        followup_id: int,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        return followups.begin(connection, _followup(connection, user, followup_id))

    @router.post("/practice/followup/{followup_id}/attempt")
    def post_followup(
        followup_id: int,
        body: MoveRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        row = _followup(connection, user, followup_id)
        try:
            return followups.answer(
                connection, int(user["id"]), row, body.move, app.state.analyze_fn
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/practice/{card_id}/skip")
    def post_skip(
        card_id: int,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, bool]:
        _card(connection, user, card_id)
        practice.skip(connection, int(user["id"]), card_id)
        return {"ok": True}

    @router.post("/practice/{card_id}/restore")
    def restore_card(
        card_id: int,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, bool]:
        card = _card(connection, user, card_id)
        with connection:
            practice.restore(connection, int(user["id"]), int(card["id"]))
        _sync(connection, int(user["id"]))
        return {"ok": True}

    @router.delete("/practice/{card_id}")
    def delete_card(
        card_id: int,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, bool]:
        _card(connection, user, card_id)
        return {"ok": practice.retire(connection, int(user["id"]), card_id)}

    @router.post("/practice")
    def post_flag(
        body: FlagRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        try:
            card_id = practice.add_card(
                connection, int(user["id"]), kind=practice.REVIEW, ref=body.ref,
                fen=body.fen, line=ideas.lesson_line(body.fen, body.line), title=body.title, note=body.note,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        # Saved again, or missed again: either way the page says it comes back.
        practice.restore(connection, int(user["id"]), card_id)
        if body.missed:
            practice.record(connection, int(user["id"]), card_id, remembered=False, source="review")
        connection.commit()
        return {"card_id": card_id}

    @router.post("/practice/check")
    def post_check(
        body: CheckRequest,
        user: sqlite3.Row = Depends(current_user),  # noqa: ARG001 — login required
    ) -> dict[str, Any]:
        """Grade one try at a position without creating a card."""

        try:
            if body.move == body.best:
                return {"solved": True, "best": True}
            close = practice.near_best(body.fen, body.move, app.state.analyze_fn)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"solved": bool(close), "best": False, "checked": close is not None}

    # -- filtered puzzles ---------------------------------------------------

    @router.get("/puzzle/practice/filters")
    def get_filters(
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),  # noqa: ARG001 — login required
    ) -> dict[str, Any]:
        """Themes and the rating range the bank holds, read once per process."""

        cached = getattr(app.state, "practice_filters", None)
        size = connection.execute("SELECT MAX(id) FROM positions").fetchone()[0]
        if cached is None or cached[0] != size:
            counts: dict[str, int] = {}
            for row in connection.execute(
                "SELECT themes FROM positions WHERE classification = 'tactical' LIMIT ?",
                (THEME_SAMPLE,),
            ):
                for theme in str(row["themes"] or "").split(","):
                    if theme.strip():
                        counts[theme.strip()] = counts.get(theme.strip(), 0) + 1
            low, high = connection.execute(
                "SELECT MIN(rating), MAX(rating) FROM positions "
                "WHERE classification = 'tactical'"
            ).fetchone()
            openings = [
                r[0] for r in connection.execute(
                    "SELECT DISTINCT opening_tag FROM positions "
                    "WHERE opening_tag IS NOT NULL ORDER BY opening_tag LIMIT 200"
                )
            ]
            cached = (size, {
                "themes": sorted(counts, key=lambda t: (-counts[t], t)),
                "openings": openings, "min_rating": low, "max_rating": high,
            })
            app.state.practice_filters = cached
        return cached[1]

    @router.get("/puzzle/practice/next")
    def get_practice_puzzle(
        exclude: int | None = None,
        theme: str | None = Query(default=None, max_length=40),
        opening: str | None = Query(default=None, max_length=80),
        min_rating: int = Query(default=0, ge=0, le=4000),
        max_rating: int = Query(default=4000, ge=0, le=4000),
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        """A tactical puzzle of a chosen kind.

        Separate from ``/puzzle/next`` on purpose: that feed never says what
        kind of position it is showing. Here the player asked, so the answer is
        no secret, and for the same reason these attempts are never rated.
        """

        where = ["classification = 'tactical'", "rating BETWEEN ? AND ?"]
        params: list[Any] = [min_rating, max_rating]
        if theme:
            where.append("(',' || REPLACE(themes, ' ', '') || ',') LIKE ? ESCAPE '\\'")
            safe = theme.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            params.append(f"%,{safe},%")
        if opening:
            where.append("opening_tag = ?")
            params.append(opening)
        if exclude is not None:
            where.append("id != ?")
            params.append(exclude)
        where.append(
            "id NOT IN (SELECT position_id FROM attempts WHERE user_id = ? "
            "AND timestamp > datetime('now', '-30 days'))"
        )
        params.append(int(user["id"]))
        rows = random_positions(connection, " AND ".join(where), params, classification="tactical")
        if not rows:
            rows = random_positions(
                connection, " AND ".join(where[:-1]), params[:-1], classification="tactical"
            )
        if not rows:
            raise HTTPException(status_code=404, detail="No puzzles match these filters.")
        row = rows[0]
        return {
            "position_id": row["id"], "fen": row["fen"],
            "side_to_move": row["side_to_move"], "practice": True,
        }

    return router


__all__ = ["build_practice_router"]
