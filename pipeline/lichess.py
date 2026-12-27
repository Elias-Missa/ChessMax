"""Lichess public games export for Insights (ndjson, no auth)."""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
from collections import Counter
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

from pipeline import chesscom, http

MAX_GAMES = chesscom.MAX_GAMES
VALID_TIME_CLASSES = chesscom.VALID_TIME_CLASSES
DEFAULT_USER_AGENT = "ChessMax/1.0 (local personal trainer; +https://github.com/)"
GAMES_URL = "https://lichess.org/api/games/user/{username}"

# Lichess perfType ↔ our time_class
PERF_MAP = {
    "bullet": "bullet",
    "blitz": "blitz",
    "rapid": "rapid",
    "classical": "rapid",
    "correspondence": "daily",
}

FetchText = Callable[[str, str], str]


class LichessError(Exception):
    def __init__(self, message: str, *, kind: str = "error") -> None:
        super().__init__(message)
        self.kind = kind


class LichessNotFound(LichessError):
    def __init__(self, username: str) -> None:
        super().__init__(f"Lichess user {username!r} not found", kind="not_found")


def _default_fetch_text(url: str, user_agent: str) -> str:
    try:
        return http.get_text(
            url, {"User-Agent": user_agent, "Accept": "application/x-ndjson"}, timeout=120.0
        )
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise LichessNotFound(url) from exc
        raise LichessError(
            f"Lichess answered with an error ({exc.code}). Try again in a few minutes.",
            kind="unavailable",
        ) from exc
    except OSError as exc:
        raise LichessError(
            "Lichess could not be reached. Check the connection and try again.",
            kind="unavailable",
        ) from exc


def _time_control(clock: Any) -> str | None:
    """``{"initial": 180, "increment": 2}`` as the PGN tag writes it."""

    if not isinstance(clock, dict) or not isinstance(clock.get("initial"), int):
        return None
    increment = int(clock.get("increment") or 0)
    return f"{clock['initial']}+{increment}" if increment else str(clock["initial"])


def _result(winner: str | None, status: str | None) -> str | None:
    if status in ("draw", "stalemate"):
        return "1/2-1/2"
    if winner == "white":
        return "1-0"
    if winner == "black":
        return "0-1"
    return None


def _meta_from_game(game: dict[str, Any], username: str) -> dict[str, Any] | None:
    players = game.get("players") or {}
    white = players.get("white") or {}
    black = players.get("black") or {}
    wu = str((white.get("user") or {}).get("name") or white.get("userId") or "").lower()
    bu = str((black.get("user") or {}).get("name") or black.get("userId") or "").lower()
    target = username.lower()
    if target == wu:
        user_color, opponent = "white", (black.get("user") or {}).get("name")
        user_rating = white.get("rating")
        opp_rating = black.get("rating")
    elif target == bu:
        user_color, opponent = "black", (white.get("user") or {}).get("name")
        user_rating = black.get("rating")
        opp_rating = white.get("rating")
    else:
        return None

    perf = str(game.get("perf") or game.get("speed") or "").lower()
    time_class = PERF_MAP.get(perf)
    if time_class is None:
        return None

    ended = game.get("lastMoveAt") or game.get("createdAt")
    if not isinstance(ended, (int, float)):
        return None
    # Lichess timestamps are ms
    end_time = int(ended / 1000)
    date = datetime.fromtimestamp(end_time, tz=timezone.utc).date().isoformat()
    opening = game.get("opening") or {}
    return {
        "user_color": user_color,
        "opponent": opponent,
        "opponent_rating": opp_rating,
        "user_rating": user_rating,
        "url": f"https://lichess.org/{game.get('id')}",
        "game_id": str(game.get("id")),
        "date": date,
        "end_time": end_time,
        "time_class": time_class,
        "rated": bool(game.get("rated")),
        "white_username": (white.get("user") or {}).get("name"),
        "black_username": (black.get("user") or {}).get("name"),
        "white_rating": white.get("rating"),
        "black_rating": black.get("rating"),
        "white_result": "win" if game.get("winner") == "white" else game.get("status"),
        "black_result": "win" if game.get("winner") == "black" else game.get("status"),
        "time_control": _time_control(game.get("clock")),
        "eco": opening.get("eco"),
        "result": _result(game.get("winner"), game.get("status")),
    }


def collect_games(
    username: str,
    since: datetime | None = None,
    *,
    time_class: str | None = None,
    max_games: int = MAX_GAMES,
    fetch_text: FetchText | None = None,
    user_agent: str = DEFAULT_USER_AGENT,
    require_clocks: bool = True,
    rated_only: bool = False,
    skipped: Counter[str] | None = None,
) -> tuple[list[tuple[str, dict[str, Any]]], bool]:
    """Return ``(games, capped)`` newest-first for Insights."""

    if since is None:
        since = chesscom.default_since()
    if time_class is not None and time_class not in VALID_TIME_CLASSES:
        raise ValueError(f"invalid time_class: {time_class!r}")

    # Map our time_class to lichess perfType (may be comma-list)
    perf = None
    if time_class == "bullet":
        perf = "bullet"
    elif time_class == "blitz":
        perf = "blitz"
    elif time_class == "rapid":
        perf = "rapid,classical"
    elif time_class == "daily":
        perf = "correspondence"

    params: dict[str, Any] = {
        "since": int(since.timestamp() * 1000),
        "max": max_games + 1,
        "clocks": "true",
        "pgnInJson": "true",
        "opening": "true",
        "moves": "true",
        "sort": "dateDesc",
    }
    if perf:
        params["perfType"] = perf
    if rated_only:
        params["rated"] = "true"

    query = urllib.parse.urlencode(params)
    url = GAMES_URL.format(username=username.lower()) + "?" + query
    fetch = fetch_text or _default_fetch_text
    try:
        body = fetch(url, user_agent)
    except LichessNotFound as exc:
        raise LichessNotFound(username) from exc

    games: list[tuple[str, dict[str, Any]]] = []
    # Lichess applies its cap before we discard variants and games without
    # clocks. A full response may hide older eligible games even after filtering.
    received = 0
    for line in body.splitlines():
        line = line.strip()
        if not line:
            continue
        received += 1
        try:
            game = json.loads(line)
        except json.JSONDecodeError:
            continue
        pgn = game.get("pgn")
        if not pgn:
            continue
        if rated_only and not game.get("rated"):
            continue
        if require_clocks and "%clk" not in pgn:
            if skipped is not None:
                skipped["no_clock"] += 1
            continue
        meta = _meta_from_game(game, username)
        if meta is None:
            continue
        if time_class is not None and meta.get("time_class") != time_class:
            # classical mapped to rapid — already filtered by perfType mostly
            if not (time_class == "rapid" and meta.get("time_class") == "rapid"):
                continue
        games.append((str(pgn), meta))
        if len(games) > max_games:
            break

    capped = received > max_games
    if capped:
        games = games[:max_games]
    return games, capped
