"""What an opponent usually plays, and where it goes badly for them.

Read from their public games. No engine: how often they reach a line and how
they score in it against what the ratings predict is enough to pick one.
"""

from __future__ import annotations

import io
import math
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from statistics import fmean
from typing import Any

import chess.pgn

from pipeline import ingest
from server.insights_pro import expected_score, group_opening_names, user_points
from server.opening_prep import common_prefix, line_to_position
from server.replay import mainline
from server.reviews import opening_name

LOOKBACK_DAYS = 180
MAX_GAMES = 200
#: Fewer games than this in a line say what they play, not how well.
MIN_GAMES = 5
#: Spread of one game's score around its expectancy, draws included.
GAME_SPREAD = 0.45
MAX_LINES = 8
MAX_PLIES = 16


def _facts(games: ingest.Games) -> list[dict[str, Any]]:
    out = []
    for pgn, meta in games:
        headers = chess.pgn.read_headers(io.StringIO(pgn))
        line = mainline(pgn)
        color = str(meta.get("user_color") or "")
        points = user_points((headers or {}).get("Result") or meta.get("result"), color)
        if headers is None or line is None or not line.from_start or points is None:
            continue
        out.append({
            "user_color": color,
            "opening_full": opening_name(headers, meta) or "Unknown opening",
            "moves": line.moves[:MAX_PLIES],
            "points": points,
            "expected": expected_score(meta.get("user_rating"), meta.get("opponent_rating")),
        })
    group_opening_names(out)
    return out


def _line(name: str, games: list[dict[str, Any]], total: int) -> dict[str, Any]:
    score = fmean(g["points"] for g in games)
    rated = [g for g in games if g["expected"] is not None]
    expected = fmean(g["expected"] for g in rated) if rated else None
    short = 0.0 if expected is None else expected - fmean(g["points"] for g in rated)
    moves = common_prefix([g["moves"] for g in games])
    fen, sans = line_to_position(moves)
    sure = short * math.sqrt(len(rated)) / GAME_SPREAD if rated else 0.0
    return {
        "opening": name, "n": len(games), "share": len(games) / total,
        "score_pct": score, "expected_pct": expected,
        "moves": moves, "line_san": sans, "fen": fen,
        "weak": len(rated) >= MIN_GAMES and short > 0,
        # Two standard errors: it would be a rare run of luck.
        "clear": len(rated) >= MIN_GAMES and sure >= 2.0,
        "points_short": max(0.0, short) * len(games) / total,
    }


def scout(games: ingest.Games) -> dict[str, Any]:
    """Their lines with each colour, most played first, and the ones to aim for."""

    facts = _facts(games)
    sides = {}
    for color in ("white", "black"):
        mine = [f for f in facts if f["user_color"] == color]
        groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for fact in mine:
            groups[fact["opening_name"]].append(fact)
        lines = [_line(name, rows, len(mine)) for name, rows in groups.items()]
        lines.sort(key=lambda row: (-row["n"], row["opening"]))
        sides[color] = {
            "games": len(mine),
            "score_pct": fmean(f["points"] for f in mine) if mine else None,
            "lines": lines[:MAX_LINES],
            "targets": sorted(
                (row for row in lines if row["weak"]), key=lambda row: -row["points_short"]
            )[:3],
        }
    return {"games": len(facts), "min_games": MIN_GAMES, "sides": sides}


def fetch_and_scout(source: str, name: str, *, fetch_json: Any, fetch_text: Any) -> dict[str, Any]:
    since = datetime.now(timezone.utc) - timedelta(days=LOOKBACK_DAYS)
    games, _ = ingest.collect(
        source, name, since, max_games=MAX_GAMES, fetch_json=fetch_json, fetch_text=fetch_text
    )
    return {"source": source, "name": name, "days": LOOKBACK_DAYS, **scout(games)}


__all__ = ["fetch_and_scout", "scout"]
