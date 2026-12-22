"""Recent games of one player from either site, through one door."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pipeline import chesscom, lichess

SOURCES = ("chesscom", "lichess")
SOURCE_NAMES = {"chesscom": "Chess.com", "lichess": "Lichess"}
#: Failures with a message meant for the player.
IngestError = (chesscom.ChesscomError, lichess.LichessError)

Games = list[tuple[str, dict[str, Any]]]


def collect(
    source: str,
    username: str,
    since: datetime,
    *,
    time_class: str | None = None,
    max_games: int = chesscom.MAX_GAMES,
    fetch_json: chesscom.FetchJson | None = None,
    fetch_text: lichess.FetchText | None = None,
) -> tuple[Games, bool]:
    """``(games, capped)``, newest first. ``time_class=None`` means all of them."""

    if source == "lichess":
        return lichess.collect_games(
            username, since, time_class=time_class, max_games=max_games, fetch_text=fetch_text
        )
    if source == "chesscom":
        return chesscom.collect_games(
            username, since, time_class=time_class, max_games=max_games, fetch_json=fetch_json
        )
    raise ValueError(f"unsupported source: {source!r}")


__all__ = ["Games", "IngestError", "SOURCES", "SOURCE_NAMES", "collect"]
