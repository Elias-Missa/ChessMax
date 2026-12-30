"""The rule for the next games (``/api/rule``). See ``server/rules.py``."""

from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from server import rules
from server.deps import current_user, get_connection


class RuleRequest(BaseModel):
    #: Left out, the next one is chosen.
    rule: str | None = Field(default=None, max_length=20)


def build_rules_router() -> APIRouter:
    router = APIRouter(prefix="/api/rule")

    @router.get("")
    def state(
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        return rules.state(connection, int(user["id"]))

    @router.put("")
    def change(
        body: RuleRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        user_id = int(user["id"])
        try:
            rules.change(connection, user_id, body.rule)
        except KeyError as exc:
            raise HTTPException(status_code=422, detail="There is no such rule.") from exc
        return rules.state(connection, user_id)

    @router.post("/keep")
    def keep(
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        """The same rule for some more games, after its result."""

        rules.keep(connection, int(user["id"]))
        return rules.state(connection, int(user["id"]))

    return router


__all__ = ["build_rules_router"]
