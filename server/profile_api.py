"""The player's own settings: time zone and interface preferences."""

from __future__ import annotations

import json
import sqlite3
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from server.deps import current_user, get_connection

MAX_SETTINGS_BYTES = 8_000


class ProfileUpdate(BaseModel):
    timezone: str | None = Field(default=None, max_length=64)
    #: Merged into what is stored; a key set to null is removed.
    settings: dict[str, Any] | None = None


def load_settings(user: sqlite3.Row) -> dict[str, Any]:
    try:
        value = json.loads(user["settings"] or "{}")
    except (TypeError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def save_settings(
    connection: sqlite3.Connection, user: sqlite3.Row, changes: dict[str, Any]
) -> sqlite3.Row:
    """Merge ``changes`` into the stored settings and return the fresh user row."""

    merged = {**load_settings(user), **changes}
    text = json.dumps({k: v for k, v in merged.items() if v is not None})
    if len(text) > MAX_SETTINGS_BYTES:
        raise HTTPException(status_code=422, detail="Too many settings.")
    connection.execute("UPDATE users SET settings = ? WHERE id = ?", (text, user["id"]))
    connection.commit()
    return connection.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()


def _payload(user: sqlite3.Row) -> dict[str, Any]:
    return {
        "timezone": user["timezone"],
        "chesscom_username": user["chesscom_username"],
        "lichess_username": user["lichess_username"],
        "settings": load_settings(user),
    }


def build_profile_router() -> APIRouter:
    router = APIRouter(prefix="/api/profile")

    @router.get("")
    def get_profile(user: sqlite3.Row = Depends(current_user)) -> dict[str, Any]:
        return _payload(user)

    @router.patch("")
    def update_profile(
        body: ProfileUpdate,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        if body.timezone is not None:
            try:
                ZoneInfo(body.timezone)
            except (ZoneInfoNotFoundError, ValueError, OSError) as exc:
                raise HTTPException(status_code=422, detail="Unknown time zone.") from exc
            connection.execute(
                "UPDATE users SET timezone = ? WHERE id = ?", (body.timezone, user["id"])
            )
        if body.settings is not None:
            save_settings(connection, user, body.settings)
        connection.commit()
        return _payload(
            connection.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()
        )

    return router


__all__ = ["build_profile_router", "load_settings", "save_settings"]
