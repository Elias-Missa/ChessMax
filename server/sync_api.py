"""Linked accounts and automatic game sync (``/api/sync``)."""

from __future__ import annotations

import logging
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field

from pipeline.ingest import IngestError
from server import db, game_sync
from server.deps import current_user, get_connection
from server.insights_metrics import practice_from_reviews

logger = logging.getLogger("server.sync")

#: Opening the app syncs on its own, but not more often than this.
AUTO_EVERY = timedelta(hours=3)


class LinkRequest(BaseModel):
    chesscom: str | None = Field(default=None, max_length=64)
    lichess: str | None = Field(default=None, max_length=64)


class SyncRequest(BaseModel):
    auto: bool = False


def build_sync_router(app: FastAPI) -> APIRouter:
    router = APIRouter(prefix="/api")
    running: set[int] = set()
    lock = threading.Lock()
    tried: dict[int, datetime] = {}

    def _payload(connection: sqlite3.Connection, user: sqlite3.Row) -> dict[str, Any]:
        return {
            "accounts": game_sync.state(connection, user),
            "running": int(user["id"]) in running,
        }

    @router.get("/sync")
    def get_sync(
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        return _payload(connection, user)

    @router.put("/sync/accounts")
    def put_accounts(
        body: LinkRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        """Link or, with an empty name, unlink. A field left out is unchanged."""

        with connection:
            for source, column in game_sync.HANDLE_COLUMN.items():
                value = getattr(body, source)
                if value is not None:
                    connection.execute(
                        f"UPDATE users SET {column} = ? WHERE id = ?",
                        (value.strip() or None, int(user["id"])),
                    )
        fresh = connection.execute(
            "SELECT * FROM users WHERE id = ?", (int(user["id"]),)
        ).fetchone()
        return _payload(connection, fresh)

    @router.post("/sync")
    def post_sync(
        body: SyncRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        user_id = int(user["id"])
        accounts = game_sync.linked(user)
        if not accounts:
            if body.auto:
                return {**_payload(connection, user), "started": False}
            raise HTTPException(
                status_code=400, detail="Link a Chess.com or Lichess account first."
            )
        if body.auto:
            accounts = _stale(connection, user, AUTO_EVERY)
        return {**_payload(connection, user), "started": bool(accounts) and _start(user_id, accounts)}

    def _stale(
        connection: sqlite3.Connection, user: sqlite3.Row, every: timedelta
    ) -> dict[str, str]:
        """The linked accounts not looked at for ``every``."""

        accounts = game_sync.linked(user)
        cutoff = datetime.now(timezone.utc) - every
        for one in game_sync.state(connection, user):
            last = one["last_synced_at"]
            if last and datetime.fromisoformat(last) > cutoff:
                accounts.pop(one["source"], None)
        return accounts

    def _start(user_id: int, accounts: dict[str, str]) -> bool:
        with lock:
            if user_id in running:
                return False
            running.add(user_id)
        try:
            threading.Thread(target=_work, args=(user_id, accounts), daemon=True).start()
        except RuntimeError:
            with lock:
                running.discard(user_id)
            raise
        return True

    def sync_user(user_id: int, every: timedelta) -> bool:
        """For the reminders: look for new games while nobody has the page open.

        Asked every minute, so a site that is down must not be tried every minute.
        """

        now = datetime.now(timezone.utc)
        if user_id in tried and now - tried[user_id] < every:
            return False
        tried[user_id] = now
        connection = db.connect(app.state.db_path)
        try:
            user = connection.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            accounts = {} if user is None else _stale(connection, user, every)
        finally:
            connection.close()
        return bool(accounts) and _start(user_id, accounts)

    app.state.sync_user = sync_user

    def _work(user_id: int, accounts: dict[str, str]) -> None:
        connection = None
        try:
            connection = db.connect(app.state.db_path)
            with _open_engine(app) as engine:
                for source, handle in accounts.items():
                    try:
                        result = game_sync.sync_account(
                            connection, user_id=user_id, source=source, handle=handle,
                            engine=engine,
                            fetch_json=getattr(app.state, "fetch_json", None),
                            fetch_text=getattr(app.state, "fetch_text", None),
                        )
                    except IngestError as exc:
                        logger.info("sync of a %s account failed: %s", source, exc.kind)
                        continue
                    practice_from_reviews(
                        connection, user_id=user_id, review_ids=result.new_ids,
                        username=handle, source=source,
                    )
        except Exception:  # noqa: BLE001 — a background job reports through its row
            logger.exception("game sync failed")
            if connection is not None:
                connection.rollback()
                with connection:
                    connection.execute(
                        "UPDATE sync_state SET status = 'error', detail = ? "
                        "WHERE user_id = ? AND status = 'running'",
                        ("Sync stopped. The server log has the reason.", user_id),
                    )
        finally:
            if connection is not None:
                connection.close()
            with lock:
                running.discard(user_id)

    return router


def _open_engine(app: FastAPI) -> Any:
    factory = getattr(app.state, "review_engine_factory", None)
    if factory is not None:
        return factory()
    from chess_vol.engine import Engine

    return Engine()


__all__ = ["build_sync_router"]
