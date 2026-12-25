"""Reminders on a phone or computer (``/api/reminders``)."""

from __future__ import annotations

import sqlite3
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from server import push, reminders
from server.deps import current_user, get_connection

MAX_DEVICES = 10


class SettingsRequest(BaseModel):
    daily_at: str | None = Field(default=None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    after_game: bool = False


class DeviceRequest(BaseModel):
    endpoint: str = Field(min_length=12, max_length=2000)
    p256dh: str = Field(min_length=40, max_length=200)
    auth: str = Field(min_length=10, max_length=100)
    label: str = Field(default="", max_length=60)


class ForgetRequest(BaseModel):
    endpoint: str = Field(min_length=12, max_length=2000)


def build_reminders_router() -> APIRouter:
    router = APIRouter(prefix="/api/reminders")

    def _payload(connection: sqlite3.Connection, user_id: int) -> dict[str, Any]:
        return {
            "public_key": push.public_key(connection),
            "settings": reminders.settings(connection, user_id),
            "devices": [
                {"id": int(d["id"]), "label": d["label"], "endpoint": d["endpoint"]}
                for d in reminders.devices(connection, user_id)
            ],
        }

    @router.get("")
    def get_state(
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        return _payload(connection, int(user["id"]))

    @router.put("")
    def put_settings(
        body: SettingsRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        reminders.save_settings(connection, int(user["id"]), body.daily_at, body.after_game)
        return _payload(connection, int(user["id"]))

    @router.post("/devices")
    def add_device(
        body: DeviceRequest,
        request: Request,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        user_id = int(user["id"])
        # Push services want to know which site is sending. The page's own
        # address says that, and nothing about the player.
        origin = urlsplit(request.headers.get("origin") or "")
        if origin.scheme != "https" and origin.hostname not in ("localhost", "127.0.0.1"):
            raise HTTPException(status_code=400, detail="Reminders need a secure (https) address.")
        known = {d["endpoint"] for d in reminders.devices(connection, user_id)}
        if body.endpoint not in known and len(known) >= MAX_DEVICES:
            raise HTTPException(status_code=400, detail="Remove a device before adding another one.")
        try:
            reminders.add_device(
                connection, user_id, endpoint=body.endpoint, p256dh=body.p256dh, auth=body.auth,
                origin=f"https://{origin.netloc}", label=body.label.strip() or "This device",
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return _payload(connection, user_id)

    @router.delete("/devices/{device_id}")
    def remove_device(
        device_id: int,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        with connection:
            connection.execute(
                "DELETE FROM push_devices WHERE id = ? AND user_id = ?", (device_id, int(user["id"]))
            )
        return _payload(connection, int(user["id"]))

    @router.post("/devices/forget")
    def forget_device(
        body: ForgetRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, bool]:
        """Signing out: this browser should stop showing the player's games."""

        with connection:
            connection.execute(
                "DELETE FROM push_devices WHERE endpoint = ? AND user_id = ?",
                (body.endpoint, int(user["id"])),
            )
        return {"ok": True}

    @router.post("/test")
    def send_test(
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, int]:
        return {"sent": reminders.send_to(connection, int(user["id"]), {
            "title": "Reminders work", "body": "This is what a reminder from ChessMax looks like.",
            "url": "/",
        })}

    return router


__all__ = ["build_reminders_router"]
