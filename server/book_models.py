"""Master games that went through a position, from the Lichess masters database."""

from __future__ import annotations

import logging
import re
import sqlite3
import urllib.parse
import urllib.request
from typing import Any

from pipeline.lichess_explorer import BASE_URL, DEFAULT_USER_AGENT, _default_fetch_json, request_headers
from server import opening_cache, opening_import

logger = logging.getLogger(__name__)

SHOWN = 8


def top_games(connection: sqlite3.Connection, fen: str) -> list[dict[str, Any]] | None:
    """The best-known games from here. ``None`` when Lichess does not answer."""

    known = opening_cache.read_cache(connection, database="master_games", fen=fen, params="")
    if known and known[1]:
        return known[0]["games"]
    query = urllib.parse.urlencode({"fen": fen, "moves": 0, "topGames": SHOWN})
    try:
        payload = (opening_cache.FETCH_JSON or _default_fetch_json)(
            f"{BASE_URL}/masters?{query}", DEFAULT_USER_AGENT
        )
    except Exception:  # noqa: BLE001 - an injected fetcher may raise anything
        logger.info("no master games for a position", exc_info=True)
        return known[0]["games"] if known else None
    games = [
        {
            "id": str(g["id"]), "white": (g.get("white") or {}).get("name"),
            "black": (g.get("black") or {}).get("name"),
            "white_rating": (g.get("white") or {}).get("rating"),
            "black_rating": (g.get("black") or {}).get("rating"),
            "winner": g.get("winner"), "year": g.get("year"),
        }
        for g in payload.get("topGames") or [] if g.get("id")
    ]
    opening_cache.write_cache(
        connection, database="master_games", fen=fen, params="", payload={"games": games}
    )
    return games


def game_pgn(game_id: str) -> str | None:
    """One master game as PGN, or ``None`` when Lichess does not send it."""

    if not re.fullmatch(r"\w{8}", game_id):
        return None
    url = f"{BASE_URL}/masters/pgn/{game_id}"
    try:
        if opening_import.FETCH_TEXT is not None:
            return opening_import.FETCH_TEXT(url)
        request = urllib.request.Request(url, headers=request_headers(accept="application/x-chess-pgn"))
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.read(200_000).decode("utf-8", "replace")
    except OSError:
        logger.info("master game %s was not sent", game_id, exc_info=True)
        return None


__all__ = ["game_pgn", "top_games"]
