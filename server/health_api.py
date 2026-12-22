"""``/api/health``: which parts of ChessMax work on this machine."""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from chess_vol.engine import EngineNotFoundError
from server.deps import get_connection
from server.engine import resolve_engine_command
from server.maia import maia_capabilities


def build_health_router() -> APIRouter:
    router = APIRouter(prefix="/api")

    @router.get("/health")
    def health(connection: sqlite3.Connection = Depends(get_connection)) -> JSONResponse:
        """Unauthenticated, so it says what works and never where files are."""

        try:
            engine: str | None = resolve_engine_command()
        except EngineNotFoundError:
            engine = None
        maia = maia_capabilities()
        try:
            connection.execute("SELECT 1 FROM users LIMIT 1")
            database = True
        except sqlite3.Error:
            database = False
        stockfish = bool(engine and (shutil.which(engine) or Path(engine).is_file()))
        last = connection.execute(
            "SELECT MAX(fetched_at) FROM explorer_cache"
        ).fetchone()[0] if database else None
        body: dict[str, Any] = {
            "ok": database and stockfish,
            "database": database,
            "stockfish": stockfish,
            "maia": bool(maia["maia_available"]),
            "maia_ratings": maia["available_ratings"],
            "opening_explorer_last_answer": last,
        }
        return JSONResponse(body, status_code=200 if body["ok"] else 503)

    return router


__all__ = ["build_health_router"]
