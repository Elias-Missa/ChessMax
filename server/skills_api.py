"""Did practice reach the player's games? See ``server/skills.py``."""

from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import APIRouter, Depends

from server import skills
from server.deps import current_user, get_connection


def build_skills_router() -> APIRouter:
    router = APIRouter(prefix="/api/skills")

    @router.get("")
    def report(
        speed: str | None = None,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        """The report, or ``left``: games still to read. Ask again until it is 0."""

        return skills.report(connection, int(user["id"]), speed)

    return router


__all__ = ["build_skills_router"]
